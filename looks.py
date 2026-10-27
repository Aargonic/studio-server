"""
Preset files ("looks") for the Photo Editor and Video Editor.

Every preset is a small file in the presets folder:

    presets\\builtin\\   the presets that come with Studio (updated with it)
    presets\\user\\      presets you imported or saved yourself

A preset describes a look with Lightroom-style settings - exposure,
contrast, highlights, shadows, whites, blacks, temperature, tint, vibrance,
saturation, clarity, texture, dehaze, split toning, per-colour hue/
saturation/luminance, tone curves, grain, vignette, black & white - and/or
a 3D LUT (.cube). The same preset gives the same look on photos and videos,
because both are rendered with the same ffmpeg filters.

You can import:
    .xmp         Lightroom / Adobe Camera Raw presets
    .lrtemplate  older Lightroom presets
    .cube        colour LUTs (common for video "presets")
    .json        Studio presets (e.g. shared by someone else)

Lightroom presets are translated setting by setting. The result is close
to Lightroom's, not identical - Lightroom's own processing isn't public.
"""
import os
import re
import json
import math
import shutil
import colorsys
import html
import tempfile
import subprocess
from concurrent.futures import ThreadPoolExecutor

from PIL import Image

ROOT = os.path.dirname(os.path.abspath(__file__))
PRESETS_DIR = os.path.join(ROOT, "presets")
BUILTIN_DIR = os.path.join(PRESETS_DIR, "builtin")
USER_DIR = os.path.join(PRESETS_DIR, "user")
IMPORT_EXTS = (".xmp", ".lrtemplate", ".cube", ".json", ".zip")
ORIGINALS_DIR = os.path.join(USER_DIR, "originals")   # the Lightroom files exactly as imported
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

COLORS = ["red", "orange", "yellow", "green", "aqua", "blue", "purple", "magenta"]
# Lightroom colour -> ffmpeg huesaturation colour flags (and a strength scale)
HSL_TARGETS = {"red": ("r", 1.0), "orange": ("r+y", 0.6), "yellow": ("y", 1.0),
               "green": ("g", 1.0), "aqua": ("c", 1.0), "blue": ("b", 1.0),
               "purple": ("b+m", 0.6), "magenta": ("m", 1.0)}

PARAM_KEYS = ["exposure", "contrast", "highlights", "shadows", "whites", "blacks",
              "temperature", "tint", "vibrance", "saturation", "clarity", "texture",
              "dehaze", "sharpness", "grain", "vignette", "fade",
              "split_shadow_hue", "split_shadow_sat", "split_highlight_hue",
              "split_highlight_sat", "mid_hue", "mid_sat"]


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:60] or "preset"


# ----------------------------------------------------------- listing --

def _read(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def list_presets() -> list:
    """Original first, then your presets, then the built-in ones by group."""
    items = [{"key": "none", "label": "Original", "group": "", "source": "none", "order": -1}]
    for source, folder, prefix in (("user", USER_DIR, "u-"), ("builtin", BUILTIN_DIR, "b-")):
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".json"):
                continue
            data = _read(os.path.join(folder, name))
            if not data:
                continue
            items.append({
                "key": prefix + name[:-5],
                "label": data.get("name") or name[:-5],
                "group": ("Your presets" + (f" · {data['group']}" if data.get("group") else ""))
                if source == "user" else data.get("group", "More"),
                "source": source,
                "order": data.get("order", 50) if source == "builtin" else 0,
                "from": data.get("imported_from", ""),
                "has_original": bool(data.get("original")),
                "is_lut": bool(data.get("lut")),
                "formats": ["cube"] if data.get("lut") else
                ["xmp"] + (["lrtemplate"] if str(data.get("original", "")).endswith(".lrtemplate") else [])
                + ["json"],
            })
    items.sort(key=lambda p: (p["order"] if p["source"] != "user" else -0.5,
                              p["group"].lower() if p["source"] == "user" else "",
                              p["label"].lower() if p["source"] == "user" else ""))
    return [{k: v for k, v in p.items() if k != "order"} for p in items]


def preset_path(key: str) -> str:
    if not re.fullmatch(r"[ub]-[a-z0-9\-]{1,60}", key or ""):
        return ""
    folder = USER_DIR if key.startswith("u-") else BUILTIN_DIR
    path = os.path.join(folder, key[2:] + ".json")
    return path if os.path.isfile(path) else ""


def get_preset(key: str) -> dict:
    """The preset's data, or None for 'none'. Raises ValueError if unknown."""
    if not key or key == "none":
        return None
    path = preset_path(key)
    data = _read(path) if path else None
    if not data:
        raise ValueError("That preset isn't there any more - it may have been deleted.")
    data["_dir"] = os.path.dirname(path)
    return data


def exists(key: str) -> bool:
    return key == "none" or bool(preset_path(key))


# ----------------------------------------------------- filter building --

def _bump(x, center, width):
    return math.exp(-((x - center) / width) ** 2)


def _smooth(x):
    return x * x * (3 - 2 * x)


def _interp(points, x):
    """Piecewise-linear through tone curve points (0-255 on both axes)."""
    pts = sorted((float(a) / 255, float(b) / 255) for a, b in points)
    if not pts:
        return x
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * ((x - x0) / (x1 - x0) if x1 > x0 else 0)
    return pts[-1][1]


def _is_identity(points):
    return not points or all(abs(float(a) - float(b)) < 1 for a, b in points)


def _tone_points(p: dict, extra_contrast: float = 0.0) -> str:
    ev = float(p.get("exposure", 0))
    hi, sh = float(p.get("highlights", 0)) / 100, float(p.get("shadows", 0)) / 100
    wh, bl = float(p.get("whites", 0)) / 100, float(p.get("blacks", 0)) / 100
    con = (float(p.get("contrast", 0)) + 0.3 * float(p.get("dehaze", 0))) / 100 + extra_contrast
    fade = float(p.get("fade", 0)) / 100
    curve = p.get("curve") or []
    if not any([ev, hi, sh, wh, bl, con, fade]) and _is_identity(curve):
        return ""
    gain = 2 ** (ev / 2.2)
    pts, last = [], 0.0
    for i in range(17):
        x = i / 16
        # brighter: lift everything but roll the top off smoothly so white stays white
        y = x * gain / (1 + (gain - 1) * x * x) if gain > 1 else x * gain
        y += 0.10 * sh * _bump(y, 0.25, 0.2) + 0.10 * hi * _bump(y, 0.75, 0.2)
        y += 0.07 * bl * _bump(y, 0.03, 0.12) + 0.07 * wh * _bump(y, 0.97, 0.12)
        y = min(1.0, max(0.0, y))
        y = y + con * 0.55 * (_smooth(y) - y)
        y = fade * 0.14 + y * (1 - fade * 0.17)
        y = min(1.0, max(0.0, y))
        if curve and not _is_identity(curve):
            y = _interp(curve, y)
        y = max(y, last)  # never let the curve fold back on itself
        last = y
        pts.append(f"{x:.4f}/{y:.4f}")
    return " ".join(pts)


def _channel_points(points) -> str:
    if _is_identity(points):
        return ""
    pts = sorted((float(a) / 255, float(b) / 255) for a, b in points)
    return " ".join(f"{a:.4f}/{b:.4f}" for a, b in pts)


def _tone_vec(hue: float, sat: float, scale: float):
    """Colour offset (r, g, b) for split toning a given hue/saturation."""
    if not sat:
        return (0.0, 0.0, 0.0)
    r, g, b = colorsys.hsv_to_rgb((float(hue) % 360) / 360, 1, 1)
    m = (r + g + b) / 3
    amt = float(sat) / 100 * scale
    return tuple(max(-1.0, min(1.0, (c - m) * amt)) for c in (r, g, b))


def _lut_ref(preset: dict, name: str) -> str:
    """LUT path relative to the Studio folder (ffmpeg runs from there, so the
    path needs no drive letter - drive-letter colons break ffmpeg filters)."""
    path = os.path.join(preset["_dir"], "luts", os.path.basename(name))
    if not os.path.isfile(path):
        raise ValueError(f"The preset's LUT file ({name}) is missing.")
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def filter_chain(preset: dict, brightness: int = 0, contrast: int = 0, saturation: int = 0,
                 video: bool = True) -> str:
    """The ffmpeg filters for a preset plus the Brightness/Contrast/
    Saturation sliders (-100..100). Empty string = no change."""
    parts = []
    p = (preset or {}).get("params", {}) if preset else {}
    if preset and preset.get("lut"):
        kind = "lut1d" if preset.get("lut_kind") == "1d" else "lut3d"
        parts.append(f"{kind}=file={_lut_ref(preset, preset['lut'])}")

    t, tint = float(p.get("temperature", 0)) / 100, float(p.get("tint", 0)) / 100
    if t or tint:
        parts.append("colorchannelmixer=rr={:.4f}:gg={:.4f}:bb={:.4f}".format(
            1 + 0.10 * t + 0.03 * tint, 1 - 0.08 * tint, 1 - 0.10 * t + 0.03 * tint))

    master = _tone_points(p)
    chans = {c: _channel_points(p.get(f"curve_{c}") or []) for c in ("r", "g", "b")}
    if master or any(chans.values()):
        opts = []
        if master:
            opts.append(f"master='{master}'")
        opts += [f"{c}='{v}'" for c, v in chans.items() if v]
        parts.append("curves=" + ":".join(opts))

    sh = _tone_vec(p.get("split_shadow_hue", 0), p.get("split_shadow_sat", 0), 0.45)
    hl = _tone_vec(p.get("split_highlight_hue", 0), p.get("split_highlight_sat", 0), 0.35)
    md = _tone_vec(p.get("mid_hue", 0), p.get("mid_sat", 0), 0.3)
    if any(sh + hl + md):
        parts.append("colorbalance=rs={:.3f}:gs={:.3f}:bs={:.3f}:rm={:.3f}:gm={:.3f}:bm={:.3f}:"
                     "rh={:.3f}:gh={:.3f}:bh={:.3f}".format(*sh, *md, *hl))

    for color, adj in (p.get("hsl") or {}).items():
        if color not in HSL_TARGETS or not isinstance(adj, dict):
            continue
        flags, scale = HSL_TARGETS[color]
        h = float(adj.get("h", 0)) * 0.3 * scale
        s = float(adj.get("s", 0)) / 100 * 0.8 * scale
        l = float(adj.get("l", 0)) / 100 * 0.25 * scale
        if h or s or l:
            parts.append(f"huesaturation=hue={h:.2f}:saturation={s:.3f}:intensity={l:.3f}:colors={flags}")

    vib = float(p.get("vibrance", 0)) / 100
    if vib:
        parts.append(f"vibrance=intensity={max(-2, min(2, vib * 0.7)):.3f}")

    sat = (1 + float(p.get("saturation", 0)) / 100 + 0.2 * float(p.get("dehaze", 0)) / 100) * \
        (1 + max(-100, min(100, saturation)) / 100)
    bri = max(-100, min(100, brightness)) / 100 * 0.3
    con = 1 + max(-100, min(100, contrast)) / 100
    if abs(sat - 1) > 1e-3 or bri or abs(con - 1) > 1e-3:
        parts.append(f"eq=brightness={bri:.3f}:contrast={con:.3f}:saturation={max(0.0, min(3.0, sat)):.3f}")

    if p.get("grayscale"):
        parts.append("hue=s=0")

    clar, tex = float(p.get("clarity", 0)) / 100, float(p.get("texture", 0)) / 100
    sharp = float(p.get("sharpness", 0)) / 100
    if clar:
        parts.append(f"unsharp=lx=13:ly=13:la={max(-1.5, min(3, clar * 0.9)):.3f}")
    if tex:
        parts.append(f"unsharp=lx=5:ly=5:la={max(-1.5, min(3, tex * 0.6)):.3f}")
    if sharp > 0:
        parts.append(f"unsharp=lx=3:ly=3:la={min(3, sharp * 1.2):.3f}")

    vig = float(p.get("vignette", 0))
    if vig < 0:
        parts.append(f"vignette=angle={0.2 + 0.9 * min(100, -vig) / 100:.3f}")

    grain = float(p.get("grain", 0))
    if grain > 0:
        parts.append(f"noise=alls={min(40, grain * 0.2):.1f}:allf=t")

    chain = ",".join(parts)
    amount = float((preset or {}).get("amount", 1.0))
    if chain and amount < 0.999:
        a = max(0.0, amount)
        chain = (f"split[lk_a][lk_b];[lk_b]{chain}[lk_c];"
                 f"[lk_a][lk_c]blend=all_expr='A*{1 - a:.3f}+B*{a:.3f}'")
    return chain


def _ffmpeg():
    return shutil.which("ffmpeg") or "ffmpeg"


def render_image(img: Image.Image, chain: str) -> Image.Image:
    """Run a filter chain on a still image through ffmpeg."""
    if not chain:
        return img.copy()
    alpha = img.getchannel("A") if img.mode == "RGBA" else None
    rgb = img.convert("RGB")
    tmp = tempfile.mkdtemp(prefix="look_")
    try:
        src, dst = os.path.join(tmp, "in.png"), os.path.join(tmp, "out.png")
        rgb.save(src, compress_level=1)
        out = subprocess.run([_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", src,
                              "-vf", "format=rgb24," + chain + ",format=rgb24", "-frames:v", "1", dst],
                             capture_output=True, text=True, errors="replace", cwd=ROOT,
                             timeout=300, creationflags=NO_WINDOW)
        if out.returncode != 0 or not os.path.isfile(dst):
            raise ValueError("The preset couldn't be applied: " + (out.stderr.strip()[-300:] or "ffmpeg error"))
        result = Image.open(dst).convert("RGB")
        result.load()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if result.size != img.size:
        result = result.resize(img.size, Image.LANCZOS)
    if alpha is not None:
        result = result.convert("RGBA")
        result.putalpha(alpha)
    return result


def apply_image(img: Image.Image, key: str = "none", strength: float = 1.0,
                brightness: int = 0, contrast: int = 0, saturation: int = 0) -> Image.Image:
    preset = get_preset(key)
    strength = max(0.0, min(1.0, float(strength)))
    out = img
    if preset:
        styled = render_image(img, filter_chain(preset, video=False))
        if strength < 1:
            base = img.convert(styled.mode)
            out = Image.blend(base, styled, strength)
        else:
            out = styled
    if brightness or contrast or saturation:
        out = render_image(out, filter_chain(None, brightness, contrast, saturation, video=False))
    return out


def image_thumbnails(img: Image.Image, out_dir: str, keys: list = None, size: int = 300) -> dict:
    """A small preview of each preset on this image (made in parallel)."""
    os.makedirs(out_dir, exist_ok=True)
    base = img.copy()
    base.thumbnail((size, size), Image.LANCZOS)
    base = base.convert("RGB")
    keys = keys or [p["key"] for p in list_presets()]

    def one(key):
        path = os.path.join(out_dir, f"thumb_{key}.jpg")
        try:
            apply_image(base, key).convert("RGB").save(path, "JPEG", quality=84)
        except Exception:
            base.save(path, "JPEG", quality=84)
        return key, path

    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(one, keys))


# ---------------------------------------------------------- importing --

_XMP_MAP = {
    "Exposure2012": ("exposure", 1), "Exposure": ("exposure", 1),
    "Contrast2012": ("contrast", 1), "Highlights2012": ("highlights", 1),
    "Shadows2012": ("shadows", 1), "Whites2012": ("whites", 1), "Blacks2012": ("blacks", 1),
    "IncrementalTemperature": ("temperature", 1), "IncrementalTint": ("tint", 1 / 1.5),
    "Vibrance": ("vibrance", 1), "Saturation": ("saturation", 1),
    "Clarity2012": ("clarity", 1), "Clarity": ("clarity", 1), "Texture": ("texture", 1),
    "Dehaze": ("dehaze", 1), "Sharpness": ("sharpness", 1 / 1.5),
    "GrainAmount": ("grain", 1), "PostCropVignetteAmount": ("vignette", 1),
    "SplitToningShadowHue": ("split_shadow_hue", 1), "SplitToningShadowSaturation": ("split_shadow_sat", 1),
    "SplitToningHighlightHue": ("split_highlight_hue", 1),
    "SplitToningHighlightSaturation": ("split_highlight_sat", 1),
    "ColorGradeMidtoneHue": ("mid_hue", 1), "ColorGradeMidtoneSat": ("mid_sat", 1),
}
_CURVES = {"ToneCurvePV2012": "curve", "ToneCurvePV2012Red": "curve_r",
           "ToneCurvePV2012Green": "curve_g", "ToneCurvePV2012Blue": "curve_b"}


def _num(v):
    try:
        return float(str(v).replace("+", ""))
    except (TypeError, ValueError):
        return None


def _settings_to_params(settings: dict, curves: dict) -> dict:
    params = {}
    for lr_key, (key, scale) in _XMP_MAP.items():
        if key in params:
            continue
        v = _num(settings.get(lr_key))
        if v is not None and v != 0:
            params[key] = round(v * scale, 3)
    # Absolute white balance (raw presets): turn it into a warm/cool shift
    if "temperature" not in params and _num(settings.get("Temperature")) and \
            str(settings.get("WhiteBalance", "")).lower() == "custom":
        params["temperature"] = round(max(-100, min(100, (_num(settings["Temperature"]) - 5500) / 30)), 1)
    if str(settings.get("ConvertToGrayscale", "")).lower() == "true":
        params["grayscale"] = True
    hsl = {}
    for color in COLORS:
        cap = color.capitalize()
        adj = {k: _num(settings.get(f"{name}Adjustment{cap}")) or 0
               for k, name in (("h", "Hue"), ("s", "Saturation"), ("l", "Luminance"))}
        if any(adj.values()):
            hsl[color] = adj
    if hsl:
        params["hsl"] = hsl
    for lr_key, key in _CURVES.items():
        pts = curves.get(lr_key)
        if pts and not _is_identity(pts):
            params[key] = pts
    return params


def parse_xmp(text: str) -> tuple:
    settings = dict(re.findall(r'crs:(\w+)="([^"]*)"', text))
    for k, v in re.findall(r"<crs:(\w+)>([^<]*)</crs:\1>", text):
        settings.setdefault(k, v)
    curves = {}
    for key in _CURVES:
        m = re.search(rf"<crs:{key}>\s*<rdf:Seq>(.*?)</rdf:Seq>", text, re.S)
        if m:
            curves[key] = [[int(a), int(b)] for a, b in
                           re.findall(r"<rdf:li>\s*(\d+)\s*,\s*(\d+)\s*</rdf:li>", m.group(1))]
    name = None
    m = re.search(r"<crs:Name>.*?<rdf:li[^>]*>([^<]+)</rdf:li>", text, re.S)
    if m:
        name = html.unescape(m.group(1).strip())
    if not settings and not curves:
        raise ValueError("That .xmp file has no Lightroom/Camera Raw settings in it.")
    params = _settings_to_params(settings, curves)
    if not params:
        kind = settings.get("PresetType", "")
        raise ValueError("That preset only uses Lightroom features Studio can't reproduce "
                         f"({'a camera/creative profile' if kind == 'Look' or 'RGBTable' in text else 'e.g. masks or lens corrections'}).")
    return name, params


def xmp_group(text: str) -> str:
    m = re.search(r"<crs:Group>.*?<rdf:li[^>]*>([^<]*)</rdf:li>", text, re.S)
    g = html.unescape(m.group(1).strip()) if m else ""
    return re.sub(r"^\d+\s*-\s*", "", g)[:40]   # "03 - Cinematic" -> "Cinematic"


def parse_lrtemplate(text: str) -> tuple:
    settings = {k: v.strip('"') for k, v in
                re.findall(r"\b(\w+)\s*=\s*(-?\d+(?:\.\d+)?|true|false|\"[^\"]*\")\s*,", text)}
    curves = {}
    for key in _CURVES:
        m = re.search(rf"\b{key}\s*=\s*\{{([^}}]*)\}}", text)
        if m:
            nums = [int(float(n)) for n in re.findall(r"-?\d+(?:\.\d+)?", m.group(1))]
            curves[key] = [nums[i:i + 2] for i in range(0, len(nums) - 1, 2)]
    m = re.search(r'\btitle\s*=\s*"([^"]+)"', text) or re.search(r'\bname\s*=\s*"([^"]+)"', text)
    name = m.group(1) if m else None
    params = _settings_to_params(settings, curves)
    if not params:
        raise ValueError("That .lrtemplate file has no develop settings Studio can use.")
    return name, params


def _check_cube(text: str) -> str:
    if re.search(r"^\s*LUT_3D_SIZE\s+(\d+)", text, re.M):
        size = int(re.search(r"^\s*LUT_3D_SIZE\s+(\d+)", text, re.M).group(1))
        if not 2 <= size <= 128:
            raise ValueError("That LUT's size isn't supported.")
        return "3d"
    if re.search(r"^\s*LUT_1D_SIZE\s+\d+", text, re.M):
        return "1d"
    raise ValueError("That .cube file isn't a LUT (no LUT_3D_SIZE line).")


def _unique_stem(name: str) -> str:
    os.makedirs(USER_DIR, exist_ok=True)
    stem, n = _slug(name), 2
    base = stem
    while os.path.exists(os.path.join(USER_DIR, stem + ".json")):
        stem = f"{base}-{n}"
        n += 1
    return stem


def _write_user(stem: str, data: dict) -> str:
    os.makedirs(USER_DIR, exist_ok=True)
    data.setdefault("format", "studio-preset")
    data.setdefault("version", 1)
    with open(os.path.join(USER_DIR, stem + ".json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return "u-" + stem


def import_file(path: str, display_name: str = None) -> str:
    """Import a preset file into your presets. Returns its key."""
    ext = os.path.splitext(path)[1].lower()
    file_stem = os.path.splitext(display_name or os.path.basename(path))[0]
    raw = open(path, "rb").read()
    text = raw.decode("utf-8-sig", errors="replace")
    if ext in (".xmp", ".lrtemplate"):
        name, params = parse_xmp(text) if ext == ".xmp" else parse_lrtemplate(text)
        name = name or file_stem
        stem = _unique_stem(name)
        os.makedirs(ORIGINALS_DIR, exist_ok=True)
        with open(os.path.join(ORIGINALS_DIR, stem + ext), "wb") as f:
            f.write(raw)   # kept as-is, so it can go back into Lightroom unchanged
        data = {"name": name, "params": params, "original": stem + ext,
                "imported_from": os.path.basename(display_name or path)}
        group = xmp_group(text) if ext == ".xmp" else ""
        if group and group.lower() != name.lower():
            data["group"] = group
        return _write_user(stem, data)
    if ext == ".cube":
        kind = _check_cube(text)
        m = re.search(r'^\s*TITLE\s+"([^"]+)"', text, re.M)
        name = (m.group(1) if m else file_stem).strip() or file_stem
        stem = _unique_stem(name)
        os.makedirs(os.path.join(USER_DIR, "luts"), exist_ok=True)
        with open(os.path.join(USER_DIR, "luts", stem + ".cube"), "wb") as f:
            f.write(raw)
        return _write_user(stem, {"name": name, "lut": stem + ".cube", "lut_kind": kind,
                                  "params": {}, "imported_from": os.path.basename(display_name or path)})
    if ext == ".json":
        try:
            data = json.loads(text)
        except ValueError:
            raise ValueError("That .json file isn't a Studio preset.")
        if not isinstance(data, dict) or not isinstance(data.get("params"), dict):
            raise ValueError("That .json file isn't a Studio preset (it has no \"params\").")
        name = str(data.get("name") or file_stem)
        clean = {"name": name, "params": data["params"],
                 "amount": float(data.get("amount", 1.0)),
                 "imported_from": os.path.basename(display_name or path)}
        return _write_user(_unique_stem(name), clean)
    raise ValueError(f"'{ext}' presets can't be imported. Use .xmp, .lrtemplate, .cube, .json "
                     f"or a .zip of them.")


def import_any(path: str, display_name: str = None) -> tuple:
    """Import a preset file, or every preset inside a .zip preset pack.
    Returns (keys imported, [(file name, reason)] for any that couldn't be)."""
    import zipfile
    import tempfile
    if os.path.splitext(display_name or path)[1].lower() != ".zip":
        return [import_file(path, display_name)], []
    keys, problems = [], []
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ValueError("That .zip file couldn't be opened.")
    with z, tempfile.TemporaryDirectory(prefix="presets_") as tmp:
        members = [m for m in z.infolist() if not m.is_dir()
                   and "__MACOSX" not in m.filename
                   and not os.path.basename(m.filename).startswith(".")
                   and os.path.splitext(m.filename)[1].lower() in IMPORT_EXTS
                   and os.path.splitext(m.filename)[1].lower() != ".zip"]
        if not members:
            raise ValueError("No presets (.xmp, .lrtemplate, .cube or .json) were found in that .zip.")
        for m in members[:500]:
            base = os.path.basename(m.filename)
            if m.file_size > 30 * 1024 * 1024:
                problems.append((base, "too big"))
                continue
            dst = os.path.join(tmp, f"{len(keys)}_{_slug(os.path.splitext(base)[0])}{os.path.splitext(base)[1].lower()}")
            with z.open(m) as src, open(dst, "wb") as out:
                out.write(src.read())
            try:
                keys.append(import_file(dst, base))
            except Exception as e:
                problems.append((base, str(e)))
    if not keys:
        raise ValueError("None of the presets in that .zip could be used. " +
                         "; ".join(f"{n}: {r}" for n, r in problems[:3]))
    return keys, problems


def rename_user(key: str, name: str):
    name = (name or "").strip()[:60]
    if not name:
        raise ValueError("Type a name for the preset.")
    if not key.startswith("u-"):
        raise ValueError("Built-in presets can't be renamed. Save a copy with Save as preset.")
    path = preset_path(key)
    data = _read(path) if path else None
    if not data:
        raise ValueError("That preset isn't there any more.")
    data["name"] = name
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# ------------------------------------------------------------- exporting --

_EXPORT_MAP = [  # Studio setting -> (Lightroom setting, scale, decimals)
    ("exposure", "Exposure2012", 1, 2), ("contrast", "Contrast2012", 1, 0),
    ("highlights", "Highlights2012", 1, 0), ("shadows", "Shadows2012", 1, 0),
    ("whites", "Whites2012", 1, 0), ("blacks", "Blacks2012", 1, 0),
    ("temperature", "IncrementalTemperature", 1, 0), ("tint", "IncrementalTint", 1.5, 0),
    ("vibrance", "Vibrance", 1, 0), ("saturation", "Saturation", 1, 0),
    ("clarity", "Clarity2012", 1, 0), ("texture", "Texture", 1, 0), ("dehaze", "Dehaze", 1, 0),
    ("sharpness", "Sharpness", 1.5, 0), ("grain", "GrainAmount", 1, 0),
    ("vignette", "PostCropVignetteAmount", 1, 0),
    ("split_shadow_sat", "SplitToningShadowSaturation", 1, 0),
    ("split_highlight_sat", "SplitToningHighlightSaturation", 1, 0),
    ("mid_sat", "ColorGradeMidtoneSat", 1, 0),
]
_HUE_MAP = [("split_shadow_hue", "SplitToningShadowHue"), ("split_highlight_hue", "SplitToningHighlightHue"),
            ("mid_hue", "ColorGradeMidtoneHue")]


def _fmt(v: float, decimals: int) -> str:
    v = round(v, decimals)
    if decimals == 0:
        v = int(round(v))
    s = f"{v:.{decimals}f}" if decimals else str(v)
    return ("+" + s) if v > 0 else s


def _xml_escape(t: str) -> str:
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def to_xmp(name: str, params: dict, amount: float = 1.0, group: str = "Studio") -> str:
    """A Lightroom Classic / Camera Raw preset (.xmp) with the same settings.
    Studio-only settings are translated where Lightroom has an equivalent
    (fade becomes a lifted tone curve). A preset's strength scales its sliders."""
    import uuid as _uuid
    a = max(0.0, min(1.0, float(amount)))
    attrs = {}
    for key, lr, scale, dec in _EXPORT_MAP:
        v = float(params.get(key, 0) or 0) * scale * a
        if v:
            attrs[lr] = _fmt(v, dec)
    for key, lr in _HUE_MAP:
        if params.get(key):
            attrs[lr] = str(int(round(float(params[key]) % 360)))
    if "GrainAmount" in attrs:
        attrs.update(GrainSize="25", GrainFrequency="50")
    if "PostCropVignetteAmount" in attrs:
        attrs.update(PostCropVignetteMidpoint="50", PostCropVignetteFeather="50",
                     PostCropVignetteRoundness="0", PostCropVignetteStyle="1")
    if params.get("grayscale"):
        attrs["ConvertToGrayscale"] = "True"
    for color, adj in (params.get("hsl") or {}).items():
        if color in COLORS and isinstance(adj, dict):
            cap = color.capitalize()
            for k, lr in (("h", "Hue"), ("s", "Saturation"), ("l", "Luminance")):
                v = float(adj.get(k, 0) or 0) * a
                if v:
                    attrs[f"{lr}Adjustment{cap}"] = _fmt(v, 0)
    curve = [list(map(int, pt)) for pt in (params.get("curve") or [])]
    fade = float(params.get("fade", 0) or 0) * a
    if fade and not curve:
        curve = [[0, int(round(fade / 100 * 0.14 * 255))], [255, int(round(255 - fade / 100 * 0.03 * 255))]]
    lines = [f'   crs:{k}="{_xml_escape(v)}"' for k, v in attrs.items()]
    seqs = []
    for key, lr in (("curve", "ToneCurvePV2012"), ("curve_r", "ToneCurvePV2012Red"),
                    ("curve_g", "ToneCurvePV2012Green"), ("curve_b", "ToneCurvePV2012Blue")):
        pts = curve if key == "curve" else [list(map(int, pt)) for pt in (params.get(key) or [])]
        if not pts or _is_identity(pts):
            pts = [[0, 0], [255, 255]]
        elif key == "curve":
            attrs["ToneCurveName2012"] = "Custom"
            lines.append('   crs:ToneCurveName2012="Custom"')
        lis = "\n".join(f"     <rdf:li>{x}, {y}</rdf:li>" for x, y in sorted(pts))
        seqs.append(f"   <crs:{lr}>\n    <rdf:Seq>\n{lis}\n    </rdf:Seq>\n   </crs:{lr}>")
    head = "\n".join([
        '<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="Studio">',
        ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">',
        '  <rdf:Description rdf:about=""',
        '    xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"',
        '   crs:PresetType="Normal"',
        f'   crs:UUID="{_uuid.uuid4().hex.upper()}"',
        '   crs:SupportsAmount="False"', '   crs:SupportsColor="True"',
        '   crs:SupportsMonochrome="True"', '   crs:SupportsHighDynamicRange="True"',
        '   crs:SupportsNormalDynamicRange="True"', '   crs:SupportsSceneReferred="True"',
        '   crs:SupportsOutputReferred="True"', '   crs:CameraModelRestriction=""',
        '   crs:Copyright=""', '   crs:ContactInfo=""',
        '   crs:Version="15.0"', '   crs:ProcessVersion="11.0"',
        *lines,
        '   crs:HasSettings="True">',
        '   <crs:Name>', '    <rdf:Alt>', f'     <rdf:li xml:lang="x-default">{_xml_escape(name)}</rdf:li>',
        '    </rdf:Alt>', '   </crs:Name>',
        '   <crs:Group>', '    <rdf:Alt>', f'     <rdf:li xml:lang="x-default">{_xml_escape(group)}</rdf:li>',
        '    </rdf:Alt>', '   </crs:Group>',
    ])
    tail = "\n".join(['  </rdf:Description>', ' </rdf:RDF>', '</x:xmpmeta>', ''])
    return head + "\n" + "\n".join(seqs) + "\n" + tail


def export_formats(key: str) -> list:
    """Which formats this preset can be exported as."""
    data = get_preset(key)
    if not data:
        return []
    if data.get("lut"):
        return ["cube"]
    fmts = ["xmp", "json"]
    if str(data.get("original", "")).endswith(".lrtemplate"):
        fmts.insert(1, "lrtemplate")
    return fmts


def export_preset(key: str, fmt: str, out_dir: str) -> str:
    """Write a preset to out_dir as .xmp (Lightroom), .lrtemplate (only for
    ones imported that way), .json (Studio) or .cube (LUT presets)."""
    data = get_preset(key)
    if not data:
        raise ValueError("Pick a preset to export.")
    if fmt not in export_formats(key):
        raise ValueError(f"This preset can't be exported as .{fmt}." +
                         (" It's a LUT - export it as .cube." if data.get("lut") else ""))
    os.makedirs(out_dir, exist_ok=True)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", data.get("name") or "").strip(" .") or "preset"
    out, n = os.path.join(out_dir, f"{stem}.{fmt}"), 2
    while os.path.exists(out):
        out, n = os.path.join(out_dir, f"{stem} ({n}).{fmt}"), n + 1
    original = data.get("original")
    if fmt in ("xmp", "lrtemplate") and original and original.endswith("." + fmt) and \
            os.path.isfile(os.path.join(ORIGINALS_DIR, original)):
        shutil.copy2(os.path.join(ORIGINALS_DIR, original), out)   # exactly as it came in
    elif fmt == "xmp":
        with open(out, "w", encoding="utf-8") as f:
            f.write(to_xmp(data.get("name", stem), data.get("params", {}),
                           float(data.get("amount", 1.0)), data.get("group") or "Studio"))
    elif fmt == "json":
        clean = {"format": "studio-preset", "version": 1, "name": data.get("name"),
                 "params": data.get("params", {}), "amount": data.get("amount", 1.0)}
        with open(out, "w", encoding="utf-8") as f:
            json.dump(clean, f, indent=2, ensure_ascii=False)
    elif fmt == "cube":
        shutil.copy2(os.path.join(data["_dir"], "luts", data["lut"]), out)
    return out


def export_all(out_zip: str) -> int:
    """Every one of your presets in one .zip (Lightroom .xmp where possible,
    plus Studio .json, and .cube for LUTs). Returns how many presets."""
    import zipfile
    import tempfile
    mine = [p for p in list_presets() if p["source"] == "user"]
    if not mine:
        raise ValueError("You don't have any presets of your own yet.")
    with tempfile.TemporaryDirectory(prefix="export_") as tmp, \
            zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for p in mine:
            for fmt in export_formats(p["key"]):
                sub = {"xmp": "Lightroom (xmp)", "lrtemplate": "Lightroom (lrtemplate)",
                       "json": "Studio (json)", "cube": "LUTs (cube)"}[fmt]
                path = export_preset(p["key"], fmt, os.path.join(tmp, sub))
                z.write(path, os.path.join(sub, os.path.basename(path)))
    return len(mine)


def save_from_edit(name: str, base_key: str, strength: float = 1.0, brightness: int = 0,
                   contrast: int = 0, saturation: int = 0) -> str:
    """Save what's on screen (a preset plus the sliders) as a new preset."""
    name = (name or "").strip()[:60]
    if not name:
        raise ValueError("Give the preset a name.")
    base = get_preset(base_key) if base_key and base_key != "none" else None
    params = dict((base or {}).get("params", {}))
    if contrast:
        params["contrast"] = round(float(params.get("contrast", 0)) + contrast * 0.8, 1)
    if saturation:
        params["saturation"] = round(float(params.get("saturation", 0)) + saturation, 1)
    if brightness:
        params["exposure"] = round(float(params.get("exposure", 0)) + brightness / 100 * 0.9, 3)
    data = {"name": name, "params": params,
            "amount": round(max(0.0, min(1.0, strength)) * float((base or {}).get("amount", 1.0)), 3)}
    stem = _unique_stem(name)
    if base and base.get("lut"):
        os.makedirs(os.path.join(USER_DIR, "luts"), exist_ok=True)
        shutil.copy2(os.path.join(base["_dir"], "luts", base["lut"]),
                     os.path.join(USER_DIR, "luts", stem + ".cube"))
        data["lut"], data["lut_kind"] = stem + ".cube", base.get("lut_kind", "3d")
    if not params and not data.get("lut"):
        raise ValueError("Pick a preset or move a slider first - there's nothing to save yet.")
    return _write_user(stem, data)


def delete_user(key: str):
    if not key.startswith("u-"):
        raise ValueError("Only your own presets can be deleted.")
    path = preset_path(key)
    if not path:
        raise ValueError("That preset is already gone.")
    data = _read(path) or {}
    os.remove(path)
    if data.get("original"):
        try:
            os.remove(os.path.join(ORIGINALS_DIR, os.path.basename(data["original"])))
        except OSError:
            pass
    if data.get("lut"):
        try:
            os.remove(os.path.join(USER_DIR, "luts", os.path.basename(data["lut"])))
        except OSError:
            pass
