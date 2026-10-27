"""
YouTube thumbnails for the Thumbnails tab.

A thumbnail is a background picture (a frame from your video, your own
image, or an AI picture from ComfyUI) plus big, bold text. Everything is
drawn with Pillow at 1280 x 720, YouTube's recommended size, and JPGs are
kept under YouTube's 2 MB limit.

Fonts: common bold Windows fonts are found automatically. Drop any .ttf or
.otf into the fonts folder next to Studio to add your own.
"""
import os
import re
import io
import json
import shutil
import subprocess

from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageEnhance, ImageStat, ImageOps

import looks

ROOT = os.path.dirname(os.path.abspath(__file__))
FONTS_DIR = os.path.join(ROOT, "fonts")
SIZE = (1280, 720)
MAX_JPG_BYTES = 2 * 1024 * 1024 - 20_000
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_WIN = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
FONT_CANDIDATES = [
    ("Impact", [os.path.join(_WIN, "impact.ttf")]),
    ("Arial Black", [os.path.join(_WIN, "ariblk.ttf")]),
    ("Segoe UI Black", [os.path.join(_WIN, "seguibl.ttf")]),
    ("Bahnschrift Bold", [os.path.join(_WIN, "bahnschrift.ttf")]),
    ("Arial Bold", [os.path.join(_WIN, "arialbd.ttf"), "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]),
    ("Segoe UI Bold", [os.path.join(_WIN, "segoeuib.ttf")]),
    ("Verdana Bold", [os.path.join(_WIN, "verdanab.ttf"), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]),
    ("Trebuchet Bold", [os.path.join(_WIN, "trebucbd.ttf")]),
    ("Georgia Bold", [os.path.join(_WIN, "georgiab.ttf"), "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"]),
    ("Times Bold", [os.path.join(_WIN, "timesbd.ttf"), "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf"]),
    ("Poppins Bold", ["/usr/share/fonts/truetype/google-fonts/Poppins-Bold.ttf"]),
    ("Comic Sans Bold", [os.path.join(_WIN, "comicbd.ttf")]),
]

COLORS = {"white": "#ffffff", "yellow": "#ffd400", "red": "#ff3b3b", "orange": "#ff8a00",
          "cyan": "#29e3ff", "green": "#5dff5d", "pink": "#ff4fb4", "black": "#111111"}


def list_fonts() -> list:
    """[{key, label}] of the bold fonts available on this PC (+ the fonts folder)."""
    found, seen = [], set()
    for label, paths in FONT_CANDIDATES:
        for p in paths:
            if os.path.isfile(p) and p not in seen:
                found.append({"key": label, "label": label, "path": p})
                seen.add(p)
                break
    if os.path.isdir(FONTS_DIR):
        for name in sorted(os.listdir(FONTS_DIR)):
            if name.lower().endswith((".ttf", ".otf")):
                label = os.path.splitext(name)[0].replace("_", " ").replace("-", " ")
                found.append({"key": "file:" + name, "label": label + " (your font)",
                              "path": os.path.join(FONTS_DIR, name)})
    return found


def _font_path(key: str) -> str:
    fonts = list_fonts()
    for f in fonts:
        if f["key"] == key:
            return f["path"]
    return fonts[0]["path"] if fonts else ""


def _font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size) if path else ImageFont.load_default(size)
    except OSError:
        return ImageFont.load_default(size)


def _hex(color: str, default="#ffffff") -> tuple:
    c = COLORS.get(color, color) if color else default
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", c or ""):
        c = default
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


# --------------------------------------------------------- backgrounds --

def _ffmpeg():
    return shutil.which("ffmpeg") or "ffmpeg"


def _ffprobe():
    return shutil.which("ffprobe") or "ffprobe"


def cover(img: Image.Image, size=SIZE) -> Image.Image:
    """Scale and centre-crop to fill the frame (like CSS object-fit: cover)."""
    return ImageOps.fit(img.convert("RGB"), size, Image.LANCZOS, centering=(0.5, 0.45))


def _score(img: Image.Image) -> float:
    """Rough 'good thumbnail frame' score: sharp, colourful, not too dark."""
    small = img.convert("RGB").resize((160, 90))
    edges = small.convert("L").filter(ImageFilter.FIND_EDGES)
    sharp = ImageStat.Stat(edges).mean[0]
    r, g, b = ImageStat.Stat(small).stddev
    colour = (r + g + b) / 3
    bright = ImageStat.Stat(small.convert("L")).mean[0]
    penalty = 30 if bright < 35 or bright > 225 else 0
    return sharp * 1.5 + colour - penalty


def video_duration(path: str) -> float:
    out = subprocess.run([_ffprobe(), "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", path], capture_output=True, text=True,
                         timeout=60, creationflags=NO_WINDOW)
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise ValueError("That video couldn't be read.")


def extract_frames(video: str, out_dir: str, count: int = 8, on_progress=None) -> list:
    """Pick the best-looking frames from across the video. Returns paths."""
    os.makedirs(out_dir, exist_ok=True)
    dur = video_duration(video)
    samples = max(count, min(24, count * 2))
    cands = []
    for i in range(samples):
        t = dur * (0.03 + 0.94 * (i + 0.5) / samples)
        path = os.path.join(out_dir, f"cand_{i:02d}.jpg")
        subprocess.run([_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}",
                        "-i", video, "-frames:v", "1", "-q:v", "2", path],
                       capture_output=True, timeout=120, creationflags=NO_WINDOW)
        if os.path.isfile(path):
            try:
                with Image.open(path) as im:
                    cands.append((_score(im), t, path))
            except OSError:
                pass
        if on_progress:
            on_progress((i + 1) / samples)
    if not cands:
        raise ValueError("No frames could be read from that video.")
    best = sorted(cands, reverse=True)[:count]
    best.sort(key=lambda c: c[1])  # back into time order
    keep = {c[2] for c in best}
    out = []
    for n, (_, t, path) in enumerate(best):
        dst = os.path.join(out_dir, f"frame_{int(t * 1000):09d}.jpg")
        cover(Image.open(path)).save(dst, "JPEG", quality=92)
        out.append(dst)
    for _, _, path in cands:
        try:
            os.remove(path)
        except OSError:
            pass
    return out


def add_image(src: str, out_dir: str, name: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    import editor_tools  # handles RAW, HEIC and EXIF rotation
    img = editor_tools.open_image(src)
    dst = os.path.join(out_dir, name)
    cover(img).save(dst, "JPEG", quality=94)
    return dst


def upscale_ai_frame(src: str, dst: str):
    """AI stills come out small (832x480) - scale up and crisp them a bit."""
    img = cover(Image.open(src))
    img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=70, threshold=2))
    img.save(dst, "JPEG", quality=94)


# ------------------------------------------------------------ drawing --

def _parse_words(title: str) -> list:
    """'The *Ghost* Ship?' -> words, each a list of (text, highlighted) runs,
    so punctuation right after a highlight stays attached ('Ship*?')."""
    words, runs, buf, hl = [], [], "", False

    def flush_run():
        nonlocal buf
        if buf:
            runs.append((buf, hl))
            buf = ""

    for ch in title or "":
        if ch == "*":
            flush_run()
            hl = not hl
        elif ch.isspace():
            flush_run()
            if runs:
                words.append(runs)
                runs = []
        else:
            buf += ch
    flush_run()
    if runs:
        words.append(runs)
    return words


def _word_w(runs, font, draw):
    return sum(draw.textlength(t, font=font) for t, _ in runs)


def _wrap(words, font, max_w, draw, space):
    lines, line, width = [], [], 0
    for runs in words:
        ww = _word_w(runs, font, draw)
        if line and width + space + ww > max_w:
            lines.append(line)
            line, width = [], 0
        line.append((runs, ww))
        width += (space if len(line) > 1 else 0) + ww
    if line:
        lines.append(line)
    return lines


def _line_width(line, space):
    return sum(w for _, w in line) + space * (len(line) - 1)


def _scrim(img: Image.Image, layout: str, strength: float) -> Image.Image:
    """Darken behind the text so it reads on any picture."""
    w, h = img.size
    sw, sh = 128, 72
    small = Image.new("L", (sw, sh))
    sp = small.load()
    for y in range(sh):
        for x in range(sw):
            if layout == "left":
                a = max(0.0, 1 - x / (sw * 0.68)) ** 1.3
            elif layout == "bottom":
                a = max(0.0, (y - sh * 0.38) / (sh * 0.62)) ** 1.2
            else:
                d = (((x - sw / 2) / (sw / 2)) ** 2 + ((y - sh / 2) / (sh / 2)) ** 2) ** 0.5
                a = 0.55 + 0.25 * max(0.0, 1 - d)
            sp[x, y] = int(255 * strength * a)
    mask = small.resize((w, h), Image.BILINEAR)
    return Image.composite(Image.new("RGB", (w, h), (0, 0, 0)), img, mask)


def _vignette(img: Image.Image, amount: float = 0.45) -> Image.Image:
    w, h = img.size
    small = Image.new("L", (64, 36))
    sp = small.load()
    for y in range(36):
        for x in range(64):
            d = (((x - 31.5) / 32) ** 2 + ((y - 17.5) / 18) ** 2) ** 0.5
            sp[x, y] = int(255 * amount * min(1, max(0, (d - 0.55) / 0.6)) ** 1.5)
    mask = small.resize((w, h), Image.BILINEAR)
    return Image.composite(Image.new("RGB", (w, h), (0, 0, 0)), img, mask)


_bg_cache = {}


def prepared_background(frame: str, look: str = "none", pop: bool = True) -> Image.Image:
    """The background with its look/colour boost applied (cached, so typing
    the title doesn't re-run the look every time)."""
    key = (frame, os.path.getmtime(frame), look, pop)
    if key in _bg_cache:
        return _bg_cache[key].copy()
    img = cover(Image.open(frame))
    if look and look != "none":
        img = looks.apply_image(img, look)
    if pop:
        img = ImageEnhance.Contrast(img).enhance(1.12)
        img = ImageEnhance.Color(img).enhance(1.22)
        img = img.filter(ImageFilter.UnsharpMask(radius=1.6, percent=60, threshold=2))
    if len(_bg_cache) > 12:
        _bg_cache.clear()
    _bg_cache[key] = img
    return img.copy()


def render(frame: str, opts: dict) -> Image.Image:
    """Draw the thumbnail. opts: title, subtitle, layout (left|center|bottom|none),
    font, size (50-160, %), color, accent, caps, shade, outline, pop, look, vignette."""
    img = prepared_background(frame, opts.get("look") or "none", bool(opts.get("pop", True)))
    layout = opts.get("layout") or "left"
    title = (opts.get("title") or "").strip()
    sub = (opts.get("subtitle") or "").strip()
    if opts.get("caps", True):
        title, sub = title.upper(), sub.upper()
    if opts.get("vignette", True):
        img = _vignette(img)
    if layout == "none" or (not title and not sub):
        return img
    if opts.get("shade", True):
        img = _scrim(img, layout, 0.78 if layout != "center" else 0.6)

    W, H = img.size
    draw = ImageDraw.Draw(img)
    font_path = _font_path(opts.get("font") or "")
    color, accent = _hex(opts.get("color"), "#ffffff"), _hex(opts.get("accent"), "#ffd400")
    scale = max(0.5, min(1.6, float(opts.get("size", 100)) / 100))
    margin = int(W * 0.055)
    max_w = {"left": W * 0.60, "center": W * 0.86, "bottom": W * 0.88}.get(layout, W * 0.6)
    max_h = H * (0.62 if layout != "bottom" else 0.42)
    words = _parse_words(title)

    size = int(150 * scale)
    lines, font = [], None
    while size > 28:
        font = _font(font_path, size)
        space = draw.textlength(" ", font=font)
        lines = _wrap(words, font, max_w, draw, space) if words else []
        line_h = int(size * 1.02)
        too_wide = any(_line_width(l, space) > max_w for l in lines)
        if lines and len(lines) <= 4 and len(lines) * line_h <= max_h and not too_wide:
            break
        if not lines:
            break
        size -= 6
    font = font or _font(font_path, size)
    space = draw.textlength(" ", font=font)
    line_h = int(size * 1.02)
    stroke = max(2, int(size * 0.06)) if opts.get("outline", True) else 0

    sub_font = _font(font_path, max(22, int(size * 0.34)))
    sub_h = int(max(22, int(size * 0.34)) * 1.9) if sub else 0
    gap = int(size * 0.25) if sub and lines else 0
    block_h = len(lines) * line_h + gap + sub_h

    if layout == "left":
        y = (H - block_h) // 2
    elif layout == "bottom":
        y = H - margin - block_h
    else:
        y = (H - block_h) // 2

    def x_for(width):
        return margin if layout == "left" else int((W - width) / 2)

    # soft drop shadow first, then the text with its outline
    if stroke:
        shadow = Image.new("L", (W, H), 0)
        sd = ImageDraw.Draw(shadow)
        yy = y
        for line in lines:
            x = x_for(_line_width(line, space))
            for runs, ww in line:
                rx = x
                for t, _ in runs:
                    sd.text((rx + stroke, yy + stroke * 1.4), t, font=font, fill=210,
                            stroke_width=stroke, stroke_fill=210)
                    rx += draw.textlength(t, font=font)
                x += ww + space
            yy += line_h
        shadow = shadow.filter(ImageFilter.GaussianBlur(max(3, stroke * 1.4)))
        img.paste((0, 0, 0), (0, 0), shadow)
        draw = ImageDraw.Draw(img)

    for line in lines:
        x = x_for(_line_width(line, space))
        for runs, ww in line:
            rx = x
            for t, hl in runs:
                draw.text((rx, y), t, font=font, fill=accent if hl else color,
                          stroke_width=stroke, stroke_fill=(0, 0, 0))
                rx += draw.textlength(t, font=font)
            x += ww + space
        y += line_h

    if sub:
        y += gap
        tw = draw.textlength(sub, font=sub_font)
        pad_x, pad_y = int(sub_h * 0.45), int(sub_h * 0.18)
        bw = tw + pad_x * 2
        x = x_for(bw)
        fg = (17, 17, 17) if sum(accent) > 380 else (255, 255, 255)
        draw.rounded_rectangle([x, y, x + bw, y + sub_h - pad_y], radius=int(sub_h * 0.22), fill=accent)
        bbox = draw.textbbox((0, 0), sub, font=sub_font)
        ty = y + (sub_h - pad_y - (bbox[3] - bbox[1])) / 2 - bbox[1]
        draw.text((x + pad_x, ty), sub, font=sub_font, fill=fg)
    return img


def save(img: Image.Image, path: str, fmt: str = "jpg"):
    img = img.convert("RGB")
    if fmt == "png":
        img.save(path, "PNG", optimize=True)
        return
    for q in (95, 92, 88, 84, 80, 75, 70):  # YouTube's thumbnail limit is 2 MB
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=q, optimize=True, progressive=True)
        if buf.tell() <= MAX_JPG_BYTES:
            break
    with open(path, "wb") as f:
        f.write(buf.getvalue())
