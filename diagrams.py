"""
Animated diagrams for "how it works" moments, drawn on this PC.

AI video can't explain a mechanism (and can't spell), so when the shot planner
marks a shot as a diagram, Studio draws it here instead: clean shapes, sharp
labels and moving energy, in the same dark, warm palette as the films.

  flow       2-5 boxes left to right, energy flowing along the arrows
             {"type": "flow", "labels": ["Sunlight", "Solar panel", "Inverter", "Your home"]}
  cycle      3-5 steps round a circle, going round and round
             {"type": "cycle", "labels": ["Sunlight", "Electricity", "Battery", "Night"]}
  particles  light knocking electrons loose in a crystal, which drift as a current
             {"type": "particles", "labels": ["Sunlight", "Silicon", "Electric current"]}
  layers     a stack of layers, top to bottom, built up one by one
             {"type": "layers", "labels": ["Glass", "N-type silicon", "Junction", "P-type silicon"]}
  stat       one big number or fact
             {"type": "stat", "value": "10,000x", "text": "more solar energy than we use"}

    python diagrams.py out.mp4 '{"type": "flow", "labels": ["A", "B", "C"]}' --seconds 5
"""
import os
import re
import sys
import json
import math
import random
import subprocess

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H, FPS = 1920, 1080, 30
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
TYPES = ("flow", "cycle", "particles", "layers", "stat")

BG_TOP, BG_BOTTOM = (13, 16, 34), (31, 26, 66)
GOLD, AMBER, CYAN, BLUE = (255, 200, 87), (255, 150, 60), (90, 209, 255), (120, 140, 255)
TEXT, MUTED, LINE = (240, 238, 255), (170, 166, 210), (200, 196, 240)


# ------------------------------------------------------------------ helpers --

def _font(size: int, bold: bool = True):
    names = (["segoeuib.ttf", "bahnschrift.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold
             else ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"])
    for n in names:
        for base in (os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts"), ""):
            try:
                return ImageFont.truetype(os.path.join(base, n) if base else n, size)
            except OSError:
                continue
    return ImageFont.load_default(size)


def _clean(label, limit=26) -> str:
    text = re.sub(r"\s+", " ", str(label or "")).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _mix(a, b, t):
    return tuple(int(a[k] + (b[k] - a[k]) * t) for k in range(3))


def _ease(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def _background(seed: int) -> Image.Image:
    """Deep gradient, soft vignette and a faint dot grid, drawn once."""
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        d.line([(0, y), (W, y)], fill=_mix(BG_TOP, BG_BOTTOM, y / H))
    grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    g = ImageDraw.Draw(grid)
    for y in range(40, H, 60):
        for x in range(40, W, 60):
            g.ellipse([x - 1.5, y - 1.5, x + 1.5, y + 1.5], fill=(255, 255, 255, 14))
    img = Image.alpha_composite(img.convert("RGBA"), grid)
    glow = Image.new("RGBA", (W // 4, H // 4), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([W // 8 - 180, -60, W // 8 + 180, 160], fill=(255, 190, 90, 40))
    glow = glow.filter(ImageFilter.GaussianBlur(40)).resize((W, H), Image.BILINEAR)
    return Image.alpha_composite(img, glow)


def _glow_layer(draw_fn, blur=18) -> Image.Image:
    """Draws shapes twice: blurred underneath for a glow, sharp on top."""
    sharp = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(sharp))
    soft = sharp.filter(ImageFilter.GaussianBlur(blur))
    return Image.alpha_composite(Image.alpha_composite(Image.new("RGBA", (W, H), (0, 0, 0, 0)), soft), sharp)


class Sprite:
    """A pre-drawn piece that fades (and slides) in at a given time."""
    def __init__(self, img: Image.Image, appear: float, slide=(0, 0), fade=0.5):
        box = img.getbbox() or (0, 0, 1, 1)
        self.img, self.pos = img.crop(box), (box[0], box[1])
        self.appear, self.slide, self.fade = appear, slide, fade
        self._alpha = self.img.getchannel("A")

    def paste(self, frame: Image.Image, t: float):
        a = _ease((t - self.appear) / self.fade)
        if a <= 0:
            return
        x = int(self.pos[0] + self.slide[0] * (1 - a))
        y = int(self.pos[1] + self.slide[1] * (1 - a))
        if a >= 1:
            frame.alpha_composite(self.img, (x, y))
        else:
            img = self.img.copy()
            img.putalpha(self._alpha.point(lambda v: int(v * a)))
            frame.alpha_composite(img, (x, y))


def _dot(d: ImageDraw.ImageDraw, x, y, r, color, alpha=255):
    d.ellipse([x - r * 2.6, y - r * 2.6, x + r * 2.6, y + r * 2.6], fill=color + (int(alpha * 0.18),))
    d.ellipse([x - r * 1.6, y - r * 1.6, x + r * 1.6, y + r * 1.6], fill=color + (int(alpha * 0.35),))
    d.ellipse([x - r, y - r, x + r, y + r], fill=color + (alpha,))


def _arrow(d, a, b, color, width=6, head=22):
    d.line([a, b], fill=color, width=width)
    ang = math.atan2(b[1] - a[1], b[0] - a[0])
    p1 = (b[0] - head * math.cos(ang - 0.45), b[1] - head * math.sin(ang - 0.45))
    p2 = (b[0] - head * math.cos(ang + 0.45), b[1] - head * math.sin(ang + 0.45))
    d.polygon([b, p1, p2], fill=color)


def _label(d, text, center, size=46, color=TEXT, anchor="mm"):
    d.text(center, text, font=_font(size), fill=color, anchor=anchor)


def _wrap(text: str, font, width: int) -> list:
    words, lines, cur = text.split(), [], ""
    for w in words:
        test = (cur + " " + w).strip()
        if font.getlength(test) <= width or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = w
    return lines + ([cur] if cur else [])


def _title(spec) -> list:
    t = _clean(spec.get("title"), 48)
    if not t:
        return []
    return [Sprite(_glow_layer(lambda d: _label(d, t, (W // 2, 110), 54, TEXT), blur=10), 0.0, (0, -20))]


# --------------------------------------------------------------- diagrams --

def _flow(spec, seconds):
    labels = [_clean(x) for x in (spec.get("labels") or [])][:5] or ["Sunlight", "Panel", "Home"]
    n = len(labels)
    xs = [int(W * (k + 1) / (n + 1)) for k in range(n)]
    y, r = 540, 92 if n <= 4 else 78
    colors = [_mix(GOLD, CYAN, k / max(1, n - 1)) for k in range(n)]
    sprites = _title(spec)
    step = min(0.55, (seconds * 0.45) / max(1, n))
    for k in range(n):
        def node(d, k=k):
            d.ellipse([xs[k] - r, y - r, xs[k] + r, y + r], outline=colors[k] + (255,), width=7)
            d.ellipse([xs[k] - r + 20, y - r + 20, xs[k] + r - 20, y + r - 20], fill=colors[k] + (40,))
            d.text((xs[k], y), str(k + 1), font=_font(64), fill=colors[k] + (255,), anchor="mm")
        sprites.append(Sprite(_glow_layer(node), 0.2 + k * step, (0, 30)))
        sprites.append(Sprite(_glow_layer(lambda d, k=k: _label(d, labels[k], (xs[k], y + r + 62), 44 if n <= 4 else 38),
                                          blur=8), 0.35 + k * step, (0, 20)))
        if k + 1 < n:
            a, b = (xs[k] + r + 18, y), (xs[k + 1] - r - 18, y)
            sprites.append(Sprite(_glow_layer(lambda d, a=a, b=b: _arrow(d, a, b, LINE + (150,), 5), blur=6),
                                  0.45 + k * step, (-30, 0)))
    links = [((xs[k] + r + 18, y), (xs[k + 1] - r - 30, y), colors[k], colors[k + 1]) for k in range(n - 1)]
    start = 0.45 + (n - 1) * step

    def moving(d, t):
        if t < start:
            return
        for li, (a, b, ca, cb) in enumerate(links):
            for p in range(4):
                u = ((t - start) * 0.55 + p / 4 + li * 0.13) % 1.0
                _dot(d, a[0] + (b[0] - a[0]) * u, a[1] + math.sin(u * math.pi * 2) * 6, 7, _mix(ca, cb, u))
    return sprites, moving


def _cycle(spec, seconds):
    labels = [_clean(x) for x in (spec.get("labels") or [])][:5] or ["Day", "Battery", "Night"]
    n = len(labels)
    # With a title, the ring sits lower and smaller so the top step's label clears it
    cx, cy, R, r = (W // 2, 610, 290, 66) if spec.get("title") else (W // 2, 550, 330, 70)
    angs = [-math.pi / 2 + 2 * math.pi * k / n for k in range(n)]
    pts = [(cx + R * math.cos(a), cy + R * math.sin(a)) for a in angs]
    colors = [_mix(GOLD, CYAN, k / max(1, n - 1)) for k in range(n)]
    sprites = _title(spec)
    step = min(0.5, seconds * 0.4 / n)
    gap = math.asin(min(0.9, (r + 26) / R)) * 2

    def ring(d):
        for k in range(n):
            a0, a1 = math.degrees(angs[k] + gap / 2), math.degrees(angs[k] + 2 * math.pi / n - gap / 2)
            d.arc([cx - R, cy - R, cx + R, cy + R], a0, a1, fill=LINE + (130,), width=5)
            e = angs[k] + 2 * math.pi / n - gap / 2
            tip = (cx + R * math.cos(e), cy + R * math.sin(e))
            back = (cx + R * math.cos(e - 0.06), cy + R * math.sin(e - 0.06))
            _arrow(d, back, tip, LINE + (170,), 5, 24)
    sprites.append(Sprite(_glow_layer(ring, blur=6), 0.2, fade=0.8))
    for k in range(n):
        x, y = pts[k]

        def node(d, k=k, x=x, y=y):
            d.ellipse([x - r, y - r, x + r, y + r], fill=BG_BOTTOM + (255,), outline=colors[k] + (255,), width=7)
            d.text((x, y), str(k + 1), font=_font(54), fill=colors[k] + (255,), anchor="mm")
        sprites.append(Sprite(_glow_layer(node), 0.3 + k * step, (0, 20)))
        side = math.cos(angs[k])
        if abs(side) < 0.3:     # top or bottom: label above/below
            pos, anc = (x, y - r - 40) if y < cy else (x, y + r + 44), "mm"
        else:
            pos, anc = ((x + r + 30, y), "lm") if side > 0 else ((x - r - 30, y), "rm")
        sprites.append(Sprite(_glow_layer(lambda d, k=k, pos=pos, anc=anc: _label(d, labels[k], pos, 42, TEXT, anc),
                                          blur=8), 0.45 + k * step, (0, 16)))

    def moving(d, t):
        for p in range(n * 2):
            u = (t * 0.12 + p / (n * 2)) % 1.0
            a = -math.pi / 2 + 2 * math.pi * u
            if min(abs((a - na + math.pi) % (2 * math.pi) - math.pi) for na in angs) < gap / 2:
                continue                                   # passing behind a step's circle
            seg = int(u * n) % n
            _dot(d, cx + R * math.cos(a), cy + R * math.sin(a), 7, _mix(colors[seg], colors[(seg + 1) % n], (u * n) % 1))
    return sprites, moving


def _particles(spec, seconds):
    labels = [_clean(x) for x in (spec.get("labels") or [])][:3]
    rnd = random.Random(7)
    top, left, right, bottom = 380, 160, W - 480, 960
    atoms = [(x, y) for y in range(top, bottom, 90) for x in range(left, right, 90)]

    def lattice(d):
        for (x, y) in atoms:
            if x + 90 < right:
                d.line([(x, y), (x + 90, y)], fill=BLUE + (60,), width=3)
            if y + 90 < bottom:
                d.line([(x, y), (x, y + 90)], fill=BLUE + (60,), width=3)
        for (x, y) in atoms:
            d.ellipse([x - 14, y - 14, x + 14, y + 14], fill=(70, 80, 150, 255), outline=BLUE + (200,), width=3)
    sprites = _title(spec) + [Sprite(_glow_layer(lattice, blur=8), 0.1, (0, 30), fade=0.8)]
    if labels:
        sprites.append(Sprite(_glow_layer(lambda d: _label(d, labels[0], (left, 250), 44, GOLD, "lm"), 8), 0.6, (0, 15)))
    if len(labels) > 1:
        sprites.append(Sprite(_glow_layer(lambda d: _label(d, labels[1], (left, bottom + 20), 38, MUTED, "lm"), 6),
                              0.8, (0, 15)))
    if len(labels) > 2:
        def current(d):
            _arrow(d, (right + 30, (top + bottom) // 2), (right + 200, (top + bottom) // 2), CYAN + (230,), 7, 30)
            _label(d, labels[2], (right + 140, (top + bottom) // 2 + 80), 38, CYAN, "mm")
        sprites.append(Sprite(_glow_layer(current, 10), 1.4, (-30, 0)))
    photons = [(rnd.uniform(left, right - 120), rnd.uniform(0, 4.0), rnd.choice(atoms[len(atoms) // 3:])) for _ in range(26)]

    def moving(d, t):
        for (x0, t0, hit) in photons:
            u = ((t - 0.6 - t0) % 4.0) / 4.0
            if t < 0.6 + t0:
                continue
            fall = min(1.0, u * 3.0)                       # photon falls in, then an electron drifts away
            if fall < 1.0:
                px = x0 + (hit[0] - x0) * fall
                py = 120 + (hit[1] - 120) * fall
                d.line([(px - (hit[0] - x0) * 0.06, py - 60), (px, py)], fill=GOLD + (200,), width=5)
                _dot(d, px, py, 6, GOLD)
            else:
                v = (u - 1 / 3) * 1.5
                ex = hit[0] + v * (right - hit[0] + 10)
                ey = hit[1] + math.sin(v * 12 + x0) * 14
                if ex < right + 10:
                    _dot(d, ex, ey, 8, CYAN, int(255 * (1 - max(0, v - 0.8) * 5)))
    return sprites, moving


def _layers(spec, seconds):
    labels = [_clean(x, 30) for x in (spec.get("labels") or [])][:6] or ["Glass", "Silicon", "Back contact"]
    n = len(labels)
    x0, x1, top = 360, 1180, 260 if spec.get("title") else 200
    hgt = min(120, (H - top - 140) // n)
    colors = [_mix((150, 200, 255), (60, 70, 140), k / max(1, n - 1)) for k in range(n)]
    sprites = _title(spec)
    step = min(0.6, seconds * 0.5 / n)
    for k in range(n):
        y = top + k * (hgt + 14)

        def slab(d, k=k, y=y):
            d.rounded_rectangle([x0, y, x1, y + hgt], 18, fill=colors[k] + (210,), outline=(255, 255, 255, 90), width=3)
            d.line([(x1 + 20, y + hgt // 2), (x1 + 80, y + hgt // 2)], fill=LINE + (150,), width=4)
            d.text((x1 + 100, y + hgt // 2), labels[k], font=_font(44), fill=TEXT + (255,), anchor="lm")
        sprites.append(Sprite(_glow_layer(slab, blur=10), 0.2 + k * step, (-60, 0)))
    bottom = top + n * (hgt + 14)
    start = 0.4 + n * step

    def moving(d, t):
        if t < start:
            return
        for p in range(5):
            u = ((t - start) * 0.4 + p / 5) % 1.0
            x = x0 + 80 + p * (x1 - x0 - 160) / 4
            y = top - 120 + (bottom - top + 120) * u
            d.line([(x, y - 50), (x, y)], fill=GOLD + (int(220 * (1 - u)),), width=5)
            _dot(d, x, y, 6, GOLD, int(255 * (1 - u)))
    return sprites, moving


def _stat(spec, seconds):
    value = _clean(spec.get("value") or spec.get("labels", [""])[0], 18) or "100%"
    text = _clean(spec.get("text") or " ".join(spec.get("labels", [])[1:2]), 70)
    m = re.match(r"^([^\d]*)([\d,]+(?:\.\d+)?)(.*)$", value)
    big = _font(190)
    sprites = _title(spec)
    if text:
        f = _font(52, bold=False)
        lines = _wrap(text, f, 1300)

        def caption(d):
            for k, line in enumerate(lines[:2]):
                d.text((W // 2, 700 + k * 70), line, font=f, fill=MUTED + (255,), anchor="mm")
        sprites.append(Sprite(_glow_layer(caption, 6), 0.9, (0, 20)))
    rnd = random.Random(3)
    motes = [(rnd.uniform(0, W), rnd.uniform(0, H), rnd.uniform(0.2, 1.0)) for _ in range(60)]

    def moving(d, t):
        for (x, y, s) in motes:
            _dot(d, x, (y - t * 30 * s) % H, 2.5 * s + 1, GOLD, 90)
        u = _ease(min(1.0, t / 1.6))
        shown = value
        if m:
            num = float(m.group(2).replace(",", ""))
            decimals = len(m.group(2).split(".")[1]) if "." in m.group(2) else 0
            cur = num * u
            body = f"{cur:,.{decimals}f}" if "," in m.group(2) else f"{cur:.{decimals}f}"
            shown = m.group(1) + body + m.group(3)
        d.text((W // 2, 470), shown, font=big, fill=GOLD + (int(255 * min(1, t * 2)),), anchor="mm")
    return sprites, moving


BUILDERS = {"flow": _flow, "cycle": _cycle, "particles": _particles, "layers": _layers, "stat": _stat}


def valid(spec) -> bool:
    return isinstance(spec, dict) and spec.get("type") in BUILDERS


def render(spec: dict, out_path: str, seconds: float = 5.0, seed: int = 0) -> str:
    """Draws the diagram and saves it as a silent 1080p 30 fps mp4."""
    if not valid(spec):
        raise ValueError(f"Unknown diagram: {spec!r}")
    seconds = max(1.5, min(30.0, float(seconds)))
    bg = _background(seed)
    sprites, moving = BUILDERS[spec["type"]](spec, seconds)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    tmp = out_path + ".part.mp4"
    proc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
         "-i", "-", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", tmp],
        stdin=subprocess.PIPE, creationflags=NO_WINDOW)
    try:
        for f in range(int(round(seconds * FPS))):
            t = f / FPS
            frame = bg.copy()
            for s in sprites:
                s.paste(frame, t)
            top = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            moving(ImageDraw.Draw(top), t)
            frame.alpha_composite(top)
            proc.stdin.write(frame.convert("RGB").tobytes())
    finally:
        proc.stdin.close()
        proc.wait()
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg couldn't write the diagram video")
    os.replace(tmp, out_path)
    return out_path


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Render one animated diagram")
    ap.add_argument("out")
    ap.add_argument("spec", help='JSON, e.g. {"type": "flow", "labels": ["A", "B"]}')
    ap.add_argument("--seconds", type=float, default=5.0)
    a = ap.parse_args()
    print(render(json.loads(a.spec), a.out, a.seconds))
