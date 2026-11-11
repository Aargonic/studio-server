"""
Starts ComfyUI for you when Studio opens, and stops it when Studio closes.

Studio looks for your ComfyUI_windows_portable folder (next to the
ai_video_pipeline folder, in Documents, on the Desktop, in Downloads, or on
C:\\ or D:\\). If it's somewhere else, set it once in Studio: click the
ComfyUI pill at the top right. The choice is saved in studio_settings.json.

ComfyUI runs without a window of its own; what it prints goes to
workspace\\comfyui.log (handy if it ever refuses to start).

If ComfyUI is already running when Studio opens (you started it yourself),
Studio just uses it and leaves it running when it closes.
"""
import os
import json
import time
import threading
import subprocess
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(ROOT, "studio_settings.json")
LOG = os.path.join(ROOT, "workspace", "comfyui.log")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0

# The server copy makes its clips on the cluster, so it doesn't start a local
# ComfyUI unless asked (the ComfyUI pill can still start it, or turn this on).
DEFAULTS = {"comfyui_folder": "", "comfyui_autostart": False, "comfyui_stop_on_close": True}

_lock = threading.Lock()
_state = {"proc": None, "started_at": None, "error": None, "folder": None}


# ------------------------------------------------------------- settings --

def load_settings() -> dict:
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
        return {**DEFAULTS, **(data if isinstance(data, dict) else {})}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_settings(**changes) -> dict:
    data = {**load_settings(), **changes}
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS)
    return data


# --------------------------------------------------------------- finding --

def is_comfy_folder(folder: str) -> bool:
    if not folder or not os.path.isdir(folder):
        return False
    return os.path.isfile(os.path.join(folder, "ComfyUI", "main.py")) and (
        os.path.isfile(os.path.join(folder, "run_nvidia_gpu.bat")) or
        os.path.isfile(os.path.join(folder, "python_embeded", "python.exe")))


def _candidates():
    home = os.path.expanduser("~")
    bases = [os.path.dirname(ROOT), os.path.join(home, "Documents"), os.path.join(home, "Desktop"),
             os.path.join(home, "Downloads"), os.path.join(home, "OneDrive", "Documents"),
             os.path.join(home, "OneDrive", "Desktop"), home, "C:\\", "D:\\", "E:\\"]
    for base in bases:
        if not os.path.isdir(base):
            continue
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            if name.lower().startswith("comfyui"):
                path = os.path.join(base, name)
                yield path
                yield os.path.join(path, name)            # zip unpacked into a same-named folder
                yield os.path.join(path, "ComfyUI_windows_portable")


def find_folder() -> str:
    """The ComfyUI_windows_portable folder, or '' if it can't be found."""
    saved = load_settings().get("comfyui_folder")
    if is_comfy_folder(saved):
        return saved
    env = os.environ.get("COMFYUI_FOLDER")
    if is_comfy_folder(env):
        return env
    for path in _candidates():
        if is_comfy_folder(path):
            return os.path.normpath(path)
    return ""


# ------------------------------------------------------------ running --

def is_online(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/system_stats", timeout=2):
            return True
    except Exception:
        return False


NO_BROWSER = "--disable-auto-launch"     # ComfyUI's own page must not pop up in the browser: Studio drives it


def _bat_line(bat: str) -> str:
    """The line of run_nvidia_gpu.bat that starts ComfyUI (so any options you added to it still apply)."""
    try:
        with open(bat, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if "main.py" in line and not line.lower().startswith(("rem ", "::", "echo ")):
                    return line
    except OSError:
        pass
    return ""


def _command(folder: str):
    bat = os.path.join(folder, "run_nvidia_gpu.bat")
    line = _bat_line(bat) if os.name == "nt" else ""
    if line:
        # Run the .bat's own start line, with "don't open the browser" added (a string: cmd reads it as typed)
        return "cmd.exe /c " + line + ("" if NO_BROWSER in line else " " + NO_BROWSER)
    py = os.path.join(folder, "python_embeded", "python.exe")
    return [py, "-s", os.path.join("ComfyUI", "main.py"), "--windows-standalone-build", NO_BROWSER]


def status(url: str) -> dict:
    """{"state": "online" | "starting" | "failed" | "offline", ...}"""
    online = is_online(url)
    with _lock:
        proc = _state["proc"]
        running = proc is not None and proc.poll() is None
        info = {"ours": running, "folder": _state["folder"] or "",
                "error": _state["error"], "log": LOG}
        if online:
            info["state"] = "online"
        elif running:
            info["state"] = "starting"
            info["since"] = round(time.time() - (_state["started_at"] or time.time()))
        elif _state["error"] and not _state["error"].startswith("Studio couldn't find"):
            info["state"] = "failed"
        else:
            info["state"] = "offline"
    return info


def _tail(path: str, lines: int = 12) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-lines:]).strip()
    except OSError:
        return ""


def start(url: str, folder: str = None) -> dict:
    """Start ComfyUI (if it isn't already running). Returns status()."""
    if is_online(url):
        return status(url)
    with _lock:
        proc = _state["proc"]
        if proc is not None and proc.poll() is None:
            return {"state": "starting"}
    folder = folder or find_folder()
    if not is_comfy_folder(folder):
        with _lock:
            _state["error"] = ("Studio couldn't find your ComfyUI folder. Click the ComfyUI pill "
                               "and choose the ComfyUI_windows_portable folder.")
        return status(url)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    log = open(LOG, "w", encoding="utf-8", errors="replace")
    log.write(f"Started by Studio at {time.strftime('%Y-%m-%d %H:%M:%S')} from {folder}\n")
    log.flush()
    try:
        proc = subprocess.Popen(_command(folder), cwd=folder, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=NO_WINDOW | NEW_GROUP)
    except OSError as e:
        log.close()
        with _lock:
            _state["error"] = f"ComfyUI couldn't be started: {e}"
        return status(url)
    with _lock:
        _state.update(proc=proc, started_at=time.time(), error=None, folder=folder)
    threading.Thread(target=_watch, args=(proc, log, url), daemon=True).start()
    return status(url)


def _watch(proc, log, url):
    """Notice if ComfyUI quits on its own (e.g. a missing model or driver)."""
    proc.wait()
    log.close()
    with _lock:
        if _state["proc"] is proc and not _state.get("stopping"):
            tail = _tail(LOG)
            if "already in use" in tail:
                _state["error"] = None  # another copy is running - fine
            else:
                _state["error"] = "ComfyUI stopped while starting. Last lines of its log:\n" + tail
        _state["proc"] = None
        _state["stopping"] = False


def stop():
    """Stop ComfyUI if Studio started it."""
    with _lock:
        proc = _state["proc"]
        if proc is None or proc.poll() is not None:
            return False
        _state["stopping"] = True
    if os.name == "nt":  # the .bat's cmd.exe plus the python.exe it started
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       capture_output=True, creationflags=NO_WINDOW)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    return True


def autostart(url: str):
    """Called when Studio opens."""
    if load_settings().get("comfyui_autostart", False):
        threading.Thread(target=start, args=(url,), daemon=True).start()


def on_studio_close():
    if load_settings().get("comfyui_stop_on_close", True):
        stop()
