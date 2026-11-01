"""
Studio on your phone: a small, view-only progress page.

Studio's main server only answers this PC. This one listens on your home
network too (port 7881), so your phone can open a page that shows the
cluster queue and any video being made. It can't start, cancel or change
anything, and it only answers links that carry the secret key below. Open the
link once (Studio shows it as a QR code under the Phone pill) and add the page
to your home screen; it then opens like an app.

The key, port and on/off switch are kept in phone_settings.json. Making a new
key (the "New link" button) stops old links from working.
"""
import io
import os
import json
import hmac
import socket
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(ROOT, "phone_settings.json")
PAGE = os.path.join(ROOT, "web", "phone.html")
ICON = os.path.join(ROOT, "web", "studio.ico")
APK = os.path.join(ROOT, "phone_app", "StudioServer.apk")   # the Android app (built from phone_app\)
COOKIE = "studio_phone"
DEFAULTS = {"enabled": True, "port": 7881, "token": ""}

_state = {"server": None, "error": None, "status": None}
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


def links() -> dict:
    st = load_settings()
    port, key = st["port"], st["token"]
    found = addresses()
    home = next((ip for k, ip in found if k == "home"), None)
    tail = next((ip for k, ip in found if k == "tailscale"), None)
    url = lambda ip: f"http://{ip}:{port}/?k={key}"  # noqa: E731
    return {"enabled": st["enabled"], "running": _state["server"] is not None, "error": _state["error"],
            "port": port, "home": url(home) if home else None, "tailscale": url(tail) if tail else None}


def qr_svg(text: str) -> str:
    try:
        import segno
    except ImportError:
        return ""
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2, dark="#221e41", light="#ffffff",
                                     xmldecl=False, svgns=True)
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
                return self._send(200, json.dumps(data).encode(), "application/json", extra)
            if path == "/app.apk" and os.path.isfile(APK):
                with open(APK, "rb") as f:
                    return self._send(200, f.read(), "application/vnd.android.package-archive",
                                      {"Content-Disposition": 'attachment; filename="StudioServer.apk"'})
            return self._send(404, b"Not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


def start(status_fn):
    """Start the phone server (if switched on). status_fn() returns what the page shows."""
    _state["status"] = status_fn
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
