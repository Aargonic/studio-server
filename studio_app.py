"""
Studio as a desktop app - its own window and taskbar icon, no browser.

Start it by double-clicking the "Studio" shortcut on your desktop (make it
once with create_desktop_shortcut.bat), or run:  pythonw studio_app.py

How the window is made, in order of preference:
  1. pywebview - a real app window using Microsoft Edge WebView2, which is
     built into Windows 10/11. Needs one install:  pip install pywebview
  2. Edge (or Chrome) "app mode" - a plain window with no tabs or address
     bar. Works with nothing extra installed.
  3. Your normal browser, as a last resort.

Closing the window stops Studio and anything it's doing. If a video is
still being generated, you're asked first.
"""
import os
import sys
import json
import time
import shutil
import argparse
import threading
import subprocess
import webbrowser
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))

# Started with pythonw (no console window)? Then print() goes nowhere, so keep
# a log file for troubleshooting instead.
if sys.stdout is None or os.path.basename(sys.executable).lower().startswith("pythonw"):
    _log_dir = os.path.join(ROOT, "workspace")
    os.makedirs(_log_dir, exist_ok=True)
    _log = open(os.path.join(_log_dir, "studio.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = _log
    print(f"\n--- Studio started {time.strftime('%Y-%m-%d %H:%M:%S')} ---")

import app  # noqa: E402  (after the log redirect so its output is captured)

PREFERRED_PORT = 7880          # the server copy of Studio, so it can run next to the normal one
WINDOW_TITLE = "Studio Server"
WINDOW_SIZE = (1440, 920)
MIN_SIZE = (1100, 700)
BACKGROUND = "#221e41"


# ------------------------------------------------------------------ helpers --

def message_box(title: str, text: str, yes_no: bool = False) -> bool:
    """Native Windows pop-up (works even when no window or console exists).
    Returns True for OK/Yes. Elsewhere it just prints and returns True."""
    if os.name == "nt":
        import ctypes
        MB_OK, MB_YESNO, MB_ICONINFO, MB_ICONWARN, MB_TOPMOST = 0x0, 0x4, 0x40, 0x30, 0x40000
        flags = (MB_YESNO | MB_ICONWARN if yes_no else MB_OK | MB_ICONINFO) | MB_TOPMOST
        result = ctypes.windll.user32.MessageBoxW(0, text, title, flags)
        return result in (1, 6)  # IDOK, IDYES
    print(f"[{title}] {text}")
    return True


def find_running_studio() -> str | None:
    """If Studio is already running (e.g. the shortcut was double-clicked
    twice), return its address so we don't start a second copy."""
    for port in range(PREFERRED_PORT, PREFERRED_PORT + 20):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/info", timeout=0.5) as r:
                if json.loads(r.read()).get("app") == "studio-server":
                    return f"http://127.0.0.1:{port}"
        except Exception:
            continue
    return None


def wait_until_up(url: str, timeout: float = 10) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url + "/api/info", timeout=1).read()
            return True
        except Exception:
            time.sleep(0.1)
    return False


def set_taskbar_identity():
    """Without this, Windows groups Studio under Python and shows Python's
    icon on the taskbar."""
    if os.name == "nt":
        try:
            import ctypes
            # Its own ID, so it gets its own taskbar button next to the normal Studio
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Studio.AIVideoPipeline.Server")
        except Exception:
            pass


def apply_window_icon(title: str = WINDOW_TITLE, attempts: int = 50):
    """Put Studio's icon on its window and taskbar button (Windows)."""
    if os.name != "nt":
        return
    import ctypes
    icon_path = os.path.join(ROOT, "web", "studio.ico")
    if not os.path.isfile(icon_path):
        return
    user32 = ctypes.windll.user32
    IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x80
    for _ in range(attempts):  # the window takes a moment to appear
        hwnd = user32.FindWindowW(None, title)
        if hwnd:
            big = user32.LoadImageW(None, icon_path, IMAGE_ICON, 256, 256, LR_LOADFROMFILE)
            small = user32.LoadImageW(None, icon_path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            if big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, big)
            if small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, small)
            return
        time.sleep(0.2)


def confirm_close() -> bool:
    """Ask before closing while a video is being generated."""
    if not app.generation_running():
        return True
    return message_box(
        "Stop the video?",
        "A video is still being generated.\n\nClosing Studio will stop it. "
        "Clips that are already finished are kept.\n\nClose anyway?",
        yes_no=True)


# ------------------------------------------------------------ window types --

def open_with_pywebview(url: str) -> bool:
    try:
        import webview
    except ImportError:
        print("pywebview isn't installed - trying an Edge app window instead.")
        return False
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True  # let the Download buttons work
    except Exception:
        pass
    window = webview.create_window(
        WINDOW_TITLE, url, width=WINDOW_SIZE[0], height=WINDOW_SIZE[1],
        min_size=MIN_SIZE, background_color=BACKGROUND, text_select=True)

    def on_closing():
        return confirm_close()  # returning False keeps the window open
    try:
        window.events.closing += on_closing
    except Exception:
        pass
    storage = os.path.join(app.WORKSPACE, "window-data")  # remembers tab/voice choices
    try:
        webview.start(apply_window_icon, private_mode=False, storage_path=storage)
    except TypeError:  # older pywebview without these options
        webview.start(apply_window_icon)
    return True


def find_app_mode_browser() -> str | None:
    candidates = []
    for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"),
                 os.environ.get("LOCALAPPDATA")):
        if base:
            candidates += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                           os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    for path in candidates:
        if os.path.isfile(path):
            return path
    for name in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def open_with_app_window(url: str) -> bool:
    exe = find_app_mode_browser()
    if not exe:
        print("No Edge or Chrome found - opening in your default browser.")
        return False
    # A separate profile makes this window its own process, so we can tell
    # when it's closed (and it doesn't touch your normal browser profile).
    profile = os.path.join(app.WORKSPACE, "window-profile")
    cmd = [exe, f"--app={url}", f"--user-data-dir={profile}",
           f"--window-size={WINDOW_SIZE[0]},{WINDOW_SIZE[1]}",
           "--no-first-run", "--no-default-browser-check", "--disable-features=Translate"]
    print("Opening app window:", " ".join(cmd))
    try:
        proc = subprocess.Popen(cmd)
    except OSError as e:
        print("Couldn't open the app window:", e)
        return False
    started = time.time()
    proc.wait()
    if time.time() - started < 3:
        # The window handed itself to another process and returned at once -
        # fall back to asking when to stop, so Studio doesn't vanish.
        message_box(WINDOW_TITLE, "Studio is open in its window.\n\nPress OK here when "
                                  "you've finished, to stop Studio.")
    return True


def open_in_browser(url: str) -> bool:
    webbrowser.open(url)
    if sys.stdout is not None and sys.stdin is not None and sys.stdin.isatty():
        print(f"Studio is open in your browser at {url}. Press Ctrl+C here to stop it.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return True
    message_box(WINDOW_TITLE, f"Studio is open in your browser at {url}.\n\n"
                              f"Press OK here when you've finished, to stop Studio.")
    return True


# -------------------------------------------------------------------- main --

def main():
    parser = argparse.ArgumentParser(description="Studio desktop app")
    parser.add_argument("--window", choices=["auto", "webview", "app", "browser"], default="auto",
                        help="Force a window type (default: best available)")
    args = parser.parse_args()

    existing = find_running_studio()
    if existing:
        message_box(WINDOW_TITLE, "Studio is already open.\n\nLook for its window on your "
                                  "taskbar.")
        return

    set_taskbar_identity()
    server, url = app.create_server(PREFERRED_PORT)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("Studio server at", url)
    if not wait_until_up(url):
        message_box(WINDOW_TITLE, "Studio's engine didn't start. See workspace\\studio.log.")
        app.shutdown(server)
        return

    openers = {"webview": [open_with_pywebview], "app": [open_with_app_window],
               "browser": [open_in_browser]}.get(
        args.window, [open_with_pywebview, open_with_app_window, open_in_browser])
    try:
        for opener in openers:
            if opener(url):
                break
    finally:
        print("Window closed - stopping Studio.")
        app.shutdown(server)


if __name__ == "__main__":
    main()
