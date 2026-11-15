"""
Studio on your phone: a small, view-only progress page.

Studio's main server only answers this PC. This one listens on your home
network too (port 7881), so your phone can open a page that shows the
cluster queue and any video being made. It can't start, cancel or change
anything, and it only answers links that carry the secret key below. Open the
link once (Studio shows it as a QR code under the Phone pill) and add the page
to your home screen; it then opens like an app.

Away from home: with Tailscale installed and signed in on this PC, the "Reach from
anywhere" switch asks Tailscale (its Funnel feature) to give this page one permanent
https address that works on any network. The page stays view-only and still needs the key.

The key, port and on/off switches are kept in phone_settings.json. Making a new
key (the "New link" button) stops old links from working.
"""
import io
import os
import re
import json
import hmac
import time
import shutil
import socket
import secrets
import threading
import subprocess
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(ROOT, "phone_settings.json")
PAGE = os.path.join(ROOT, "web", "phone.html")
ICON = os.path.join(ROOT, "web", "studio.ico")
APK = os.path.join(ROOT, "phone_app", "StudioServer.apk")   # the Android app (built from phone_app\)
APK_VERSION = os.path.join(ROOT, "phone_app", "StudioServer.version")   # its version, e.g. 1.5 (written when built)


def _apk_version() -> str:
    """The version of the app this PC hands out; the page offers an update to an app that is older."""
    try:
        with open(APK_VERSION, encoding="utf-8") as f:
            v = f.read().strip()
        return v if re.fullmatch(r"\d+(\.\d+){0,3}", v) else ""
    except OSError:
        return ""
COOKIE = "studio_phone"
DEFAULTS = {"enabled": True, "port": 7881, "token": "", "remote": False}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_state = {"server": None, "error": None, "status": None}
_remote = {"info": {"state": "off", "url": None, "setup_url": None, "detail": ""}, "at": 0.0, "busy": False}
_remote_lock = threading.Lock()
_icons = {}


# ------------------------------------------------------------- settings --

def load_settings() -> dict:
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
        data = {**DEFAULTS, **(data if isinstance(data, dict) else {})}
    except (OSError, ValueError):
        data = dict(DEFAULTS)
    if len(data.get("token") or "") < 20:
        data["token"] = secrets.token_urlsafe(24)
        save_settings(**data)
    return data


def save_settings(**changes) -> dict:
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = dict(DEFAULTS)
    data.update(changes)
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS)
    return data


# -------------------------------------------------------------- addresses --

def addresses() -> list:
    """This PC's addresses a phone can reach: [(kind, ip)], home network first.
    'tailscale' is a 100.64-127.x address (Tailscale), which also works away from home."""
    ips = []
    try:  # the address used for the internet connection (no data is sent)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        ips += [a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    out = []
    for ip in dict.fromkeys(ips):
        parts = [int(p) for p in ip.split(".")]
        if parts[0] == 127 or parts[:2] == [169, 254]:
            continue
        kind = "tailscale" if parts[0] == 100 and 64 <= parts[1] <= 127 else "home"
        out.append((kind, ip))
    out.sort(key=lambda x: x[0] != "home")
    return out


# ------------------------------------------------- away from home (Tailscale) --

def tailscale_exe():
    for p in (shutil.which("tailscale"), r"C:\Program Files\Tailscale\tailscale.exe",
              r"C:\Program Files (x86)\Tailscale\tailscale.exe"):
        if p and os.path.isfile(p):
            return p
    return None


def _ts(args: list, timeout: int = 12) -> tuple:
    """Runs the tailscale program: (exit code or None if it didn't finish, what it printed)."""
    try:
        r = subprocess.run([tailscale_exe()] + args, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as e:
        out = b"".join(x if isinstance(x, bytes) else (x or "").encode() for x in (e.stdout, e.stderr) if x)
        return None, out.decode("utf-8", "replace")
    except (OSError, TypeError) as e:
        return 1, str(e)


def _funnel_serves(text: str, port: int) -> bool:
    """True if `tailscale funnel status --json` shows this page's port open to the internet."""
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return False
    if not isinstance(data, dict) or not any((data.get("AllowFunnel") or {}).values()):
        return False
    return any(str(h.get("Proxy", "")).endswith(f":{port}")
               for site in (data.get("Web") or {}).values() for h in (site.get("Handlers") or {}).values())


def _remote_check(start: bool) -> dict:
    """Where the away-from-home link stands; with start=True also switches Funnel on if it isn't."""
    st = load_settings()
    port = int(st["port"])
    if not st.get("remote"):
        return {"state": "off", "url": None, "setup_url": None, "detail": ""}
    if not tailscale_exe():
        return {"state": "missing", "url": None, "setup_url": "https://tailscale.com/download/windows",
                "detail": "Tailscale isn't installed on this PC yet."}
    code, out = _ts(["status", "--json"])
    try:
        info = json.loads(out)
    except ValueError:
        info = {}
    name = str((info.get("Self") or {}).get("DNSName") or "").rstrip(".")
    if info.get("BackendState") != "Running" or not name:
        return {"state": "signed_out", "url": None, "setup_url": None,
                "detail": "Tailscale is installed but not signed in. Click its icon by the clock and sign in."}
    url = f"https://{name}"
    code, out = _ts(["funnel", "status", "--json"])
    if _funnel_serves(out, port):
        return {"state": "on", "url": url, "setup_url": None, "detail": ""}
    if not start:
        return {"state": "starting", "url": None, "setup_url": None, "detail": "Switching it on..."}
    code, out = _ts(["funnel", "--bg", str(port)], timeout=20)
    m = re.search(r"https://login\.tailscale\.com/\S+", out)
    if m:       # Tailscale wants Funnel (or https) allowed for this account first - a one-time click
        return {"state": "setup", "url": None, "setup_url": m.group(0).rstrip(".,)"),
                "detail": "One more step: Tailscale needs you to allow this once."}
    c2, o2 = _ts(["funnel", "status", "--json"])
    if _funnel_serves(o2, port):
        return {"state": "on", "url": url, "setup_url": None, "detail": ""}
    return {"state": "error", "url": None, "setup_url": None,
            "detail": ("Tailscale couldn't open the link: " + " ".join(out.split())[:300]) if out.strip()
            else "Tailscale didn't answer. Try the switch again."}


def remote(refresh: bool = False) -> dict:
    """The away-from-home link's state (looked up in the background, so this never waits)."""
    def work():
        try:
            info = _remote_check(start=True)
        except Exception as e:  # noqa: BLE001 - shown in the Phone pop-up
            info = {"state": "error", "url": None, "setup_url": None, "detail": str(e)}
        with _remote_lock:
            _remote.update(info=info, at=time.time(), busy=False)

    if not load_settings().get("remote"):
        return {"state": "off", "url": None, "setup_url": None, "detail": ""}
    with _remote_lock:
        info, age, busy = _remote["info"], time.time() - _remote["at"], _remote["busy"]
        stale = age > (60 if info["state"] == "on" else 8)
        if (refresh or stale) and not busy:
            _remote["busy"] = True
            threading.Thread(target=work, daemon=True).start()
        if info["state"] == "off":
            return {"state": "starting", "url": None, "setup_url": None, "detail": "Switching it on..."}
        return dict(info)


def set_remote(on: bool):
    save_settings(remote=bool(on))
    with _remote_lock:
        _remote.update(info={"state": "off", "url": None, "setup_url": None, "detail": ""}, at=0.0)
    if on:
        remote(refresh=True)
    elif tailscale_exe():
        threading.Thread(target=_ts, args=(["funnel", "--https=443", "off"],), daemon=True).start()


def bases() -> list:
    """Every address the phone app may try, without the key: home network first, then away from home."""
    port = load_settings()["port"]
    out = [f"http://{ip}:{port}" for _, ip in addresses()]
    r = remote()
    if r["url"]:
        out.append(r["url"])
    return out


def links() -> dict:
    st = load_settings()
    port, key = st["port"], st["token"]
    found = addresses()
    home = next((ip for k, ip in found if k == "home"), None)
    tail = next((ip for k, ip in found if k == "tailscale"), None)
    url = lambda ip: f"http://{ip}:{port}/?k={key}"  # noqa: E731
    r = remote()
    return {"enabled": st["enabled"], "running": _state["server"] is not None, "error": _state["error"],
            "port": port, "home": url(home) if home else None, "tailscale": url(tail) if tail else None,
            "remote_on": bool(st.get("remote")), "remote_state": r["state"], "remote_detail": r["detail"],
            "remote_setup": r["setup_url"], "remote": f"{r['url']}/?k={key}" if r["url"] else None}


def qr_svg(text: str) -> str:
    try:
        import segno
    except ImportError:
        return ""
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2, dark="#221e41", light="#ffffff",
                                     xmldecl=False, svgns=True, omitsize=True)   # viewBox: scales to its box
    return buf.getvalue().decode("utf-8")


# ----------------------------------------------------------------- server --

def _icon_png(size: int) -> bytes:
    if size not in _icons:
        try:
            from PIL import Image
            img = Image.open(ICON)
            img = img.convert("RGBA").resize((size, size), Image.LANCZOS)
            bg = Image.new("RGBA", (size, size), (34, 30, 65, 255))   # no see-through corners on phones
            bg.alpha_composite(img)
            buf = io.BytesIO()
            bg.convert("RGB").save(buf, "PNG")
            _icons[size] = buf.getvalue()
        except Exception:  # noqa: BLE001
            _icons[size] = b""
    return _icons[size]


class Handler(BaseHTTPRequestHandler):
    server_version = "StudioPhone"

    def log_message(self, *args):  # keep the log quiet
        pass

    def _send(self, code, body: bytes, ctype: str, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _key_ok(self, given: str) -> bool:
        return bool(given) and hmac.compare_digest(given.encode(), load_settings()["token"].encode())

    def do_HEAD(self):
        self.do_GET()

    def _video(self, vid: str, full: bool):
        """Streams a finished video, whole or the part the player asks for (Range), so seeking works."""
        fn = _state.get("video")
        info = fn(vid, full) if fn and re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", vid or "") else None
        path = (info or {}).get("path")
        if not path or not os.path.isfile(path):
            return self._send(404, b"That video isn't there any more.", "text/plain")
        size = os.path.getsize(path)
        start, end, code = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", (self.headers.get("Range") or "").strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(size - 1, int(m.group(2))) if m.group(2) else size - 1
            else:                                   # "bytes=-500": the last 500 bytes
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "private, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command == "HEAD":
            return
        left = end - start + 1
        with open(path, "rb") as f:
            f.seek(start)
            while left > 0:
                chunk = f.read(min(256 * 1024, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        path = url.path
        given = urllib.parse.parse_qs(url.query).get("k", [""])[0]
        cookie = ""
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                cookie = value
        try:
            # Icons and the app manifest carry nothing private, and phones fetch them without cookies
            if path in ("/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"):
                return self._send(200, _icon_png(512 if "512" in path else 192), "image/png",
                                  {"Cache-Control": "max-age=86400"})
            if path == "/manifest.webmanifest":
                k = given if self._key_ok(given) else (cookie if self._key_ok(cookie) else "")
                return self._send(200, json.dumps({
                    "name": "Studio Server", "short_name": "Studio",
                    "start_url": f"/?k={k}" if k else "/", "scope": "/", "display": "standalone",
                    "background_color": "#221e41", "theme_color": "#221e41",
                    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}],
                }).encode(), "application/manifest+json")
            if not (self._key_ok(given) or self._key_ok(cookie)):
                return self._send(403, "<!doctype html><meta name=viewport content='width=device-width'>"
                                       "<body style='font-family:sans-serif;background:#221e41;color:#eceaff;"
                                       "padding:24px'><h2>Studio Server</h2><p>This link isn't valid any more. "
                                       "Scan the QR code again: in Studio on your PC, click the "
                                       "<b>Phone</b> pill at the top right.</p>".encode(), "text/html; charset=utf-8")
            extra = {}
            if self._key_ok(given):   # remember the key, so the page keeps working without it in the address
                extra["Set-Cookie"] = f"{COOKIE}={given}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Strict"
            if path in ("/", "/index.html"):
                with open(PAGE, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8", extra)
            if path == "/api/status":
                data = _state["status"]() if _state["status"] else {}
                data["apk"] = os.path.isfile(APK)
                data["apk_version"] = _apk_version() if data["apk"] else ""
                data["links"] = bases()      # the app remembers these and uses whichever one answers
                return self._send(200, json.dumps(data).encode(), "application/json", extra)
            # Watching a finished video (still view-only: GET, with the key). ?q=full = the original file;
            # otherwise a phone-size copy, which the PC makes the first time it's asked for.
            full = urllib.parse.parse_qs(url.query).get("q", [""])[0] == "full"
            if path.startswith("/api/video/"):
                vid = path[len("/api/video/"):]
                fn = _state.get("video")
                info = fn(vid, full) if fn and re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", vid) else None
                if not info:
                    return self._send(404, b'{"error": "That video isn\'t there any more."}', "application/json")
                out = {k: v for k, v in info.items() if k != "path"}
                out["ready"] = bool(info.get("path"))
                if info.get("path"):
                    out["mb"] = round(os.path.getsize(info["path"]) / 1e6)
                return self._send(200, json.dumps(out).encode(), "application/json", extra)
            if path.startswith("/video/"):
                return self._video(path[len("/video/"):].rsplit(".", 1)[0], full)
            if path == "/app.apk" and os.path.isfile(APK):
                with open(APK, "rb") as f:
                    return self._send(200, f.read(), "application/vnd.android.package-archive",
                                      {"Content-Disposition": 'attachment; filename="StudioServer.apk"'})
            return self._send(404, b"Not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


def start(status_fn, video_fn=None):
    """Start the phone server (if switched on). status_fn() returns what the page shows;
    video_fn(id, full) returns {"path": file} for a finished video, {"pct": n} while its phone-size copy is
    being made, {"error": "..."} or None."""
    _state["status"] = status_fn
    if video_fn:
        _state["video"] = video_fn
    st = load_settings()
    if not st["enabled"] or _state["server"]:
        return
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", int(st["port"])), Handler)
    except OSError as e:
        _state["error"] = f"Couldn't open port {st['port']} for the phone page: {e}"
        print(_state["error"])
        return
    srv.daemon_threads = True
    _state.update(server=srv, error=None)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"Phone page on port {st['port']}")
    if st.get("remote"):
        remote(refresh=True)


def stop():
    srv = _state["server"]
    if srv:
        _state["server"] = None
        srv.shutdown()
        srv.server_close()


def set_enabled(on: bool):
    save_settings(enabled=bool(on))
    if on:
        start(_state["status"])
    else:
        stop()


def new_key():
    save_settings(token=secrets.token_urlsafe(24))
