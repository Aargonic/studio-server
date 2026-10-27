"""
Image and video editing used by the Photo Editor and Video Editor tabs.

Images use Pillow and the presets from filter_photos.py. Videos use ffmpeg,
with presets tuned to match the photo ones (same names, similar looks).

Everything here is plain functions; app.py runs the slow ones (video
renders) in background jobs and passes an on_progress(fraction) callback.
"""
import os
import re
import json
import shutil
import subprocess

from PIL import Image, ImageEnhance, ImageOps, features

import filter_photos
import looks

# Optional extra image formats - used automatically if the packages are installed
# (they're in requirements.txt): pillow-heif for iPhone .heic, rawpy for camera
# RAW files, pillow-jxl-plugin for JPEG XL.
try:  # iPhone photos (.heic)
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIC_SUPPORTED = True
except Exception:
    HEIC_SUPPORTED = False
try:  # JPEG XL
    import pillow_jxl  # noqa: F401  (registers itself with Pillow)
    JXL_SUPPORTED = True
except Exception:
    JXL_SUPPORTED = False
try:  # camera RAW files (LibRaw)
    import rawpy
    RAW_SUPPORTED = True
except Exception:
    rawpy = None
    RAW_SUPPORTED = False

# Camera RAW formats LibRaw reads: Canon, Nikon, Sony, Fujifilm, Olympus/OM,
# Panasonic, Pentax, Samsung, Leica, Hasselblad, Phase One, Sigma, GoPro, DNG...
RAW_EXTS = [".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".dng",
            ".raf", ".orf", ".rw2", ".rwl", ".pef", ".ptx", ".srw", ".x3f", ".3fr",
            ".fff", ".iiq", ".mos", ".mef", ".mrw", ".erf", ".kdc", ".dcr", ".raw", ".gpr"]

PRESET_LABELS = {
    "none": "Original",
    "vintage": "Vintage",
    "bw": "B&W",
    "cinematic": "Cinematic",
    "warm": "Warm",
    "cold": "Cold",
    "vibrant": "Vibrant",
    "moody": "Moody",
}
PRESET_ORDER = list(PRESET_LABELS)

# ------------------------------------------------------------------ images --

IMAGE_IN_EXTS = [".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".tif", ".tiff",
                 ".gif", ".ico", ".tga", ".ppm", ".pgm", ".psd", ".dib"]
if features.check("avif"):
    IMAGE_IN_EXTS.append(".avif")
# Listed even if their package is missing, so importing one gives a clear
# "install this" message instead of "unsupported file".
IMAGE_IN_EXTS += [".heic", ".heif", ".jxl"] + RAW_EXTS


def is_raw(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in RAW_EXTS


def open_raw(path: str, half_size: bool = False) -> Image.Image:
    """Develop a camera RAW file into an RGB image, using the camera's own
    white balance, like a neutral starting point in Lightroom."""
    if not RAW_SUPPORTED:
        raise ValueError("Camera RAW files need one extra package. In your (.venv) PowerShell "
                         "run:  pip install rawpy  - then close and reopen Studio.")
    try:
        with rawpy.imread(path) as raw:
            rgb = raw.postprocess(use_camera_wb=True, no_auto_bright=False, output_bps=8,
                                  half_size=half_size)
    except Exception as e:
        name = type(e).__name__
        if "Unsupported" in name:
            raise ValueError("That RAW file is from a camera this version of LibRaw doesn't "
                             "know yet. Try: pip install --upgrade rawpy")
        raise ValueError(f"That RAW file couldn't be opened ({e}).")
    return Image.fromarray(rgb, "RGB")

# key -> (Pillow format, extension, supports transparency)
IMAGE_OUT_FORMATS = {
    "jpg": ("JPEG", ".jpg", False),
    "png": ("PNG", ".png", True),
    "webp": ("WEBP", ".webp", True),
    "tiff": ("TIFF", ".tiff", True),
    "bmp": ("BMP", ".bmp", False),
    "gif": ("GIF", ".gif", True),
}
if features.check("avif"):
    IMAGE_OUT_FORMATS["avif"] = ("AVIF", ".avif", True)


def open_image(path: str) -> Image.Image:
    """Open almost any image, upright (EXIF rotation applied), as RGB or RGBA.
    Animated images (GIF/WEBP) use their first frame; camera RAW files are
    developed with the camera's white balance."""
    ext = os.path.splitext(path)[1].lower()
    if ext in RAW_EXTS:
        return open_raw(path)
    if ext in (".heic", ".heif") and not HEIC_SUPPORTED:
        raise ValueError("iPhone .heic photos need one extra package. In your (.venv) "
                         "PowerShell run:  pip install pillow-heif  - then reopen Studio.")
    if ext == ".jxl" and not JXL_SUPPORTED:
        raise ValueError("JPEG XL photos need one extra package. In your (.venv) PowerShell "
                         "run:  pip install pillow-jxl-plugin  - then reopen Studio.")
    try:
        img = Image.open(path)
        img.seek(0)
        img = ImageOps.exif_transpose(img)
    except Exception as e:
        raise ValueError(f"That image couldn't be opened ({e}).")
    has_alpha = img.mode in ("RGBA", "LA", "PA") or \
        (img.mode == "P" and "transparency" in img.info)
    return img.convert("RGBA" if has_alpha else "RGB")


def fit(img: Image.Image, max_side: int) -> Image.Image:
    out = img.copy()
    out.thumbnail((max_side, max_side), Image.LANCZOS)
    return out


def apply_image_edits(img: Image.Image, preset: str = "none", strength: float = 1.0,
                      brightness: int = 0, contrast: int = 0, saturation: int = 0) -> Image.Image:
    """preset = a preset file's key (see looks.py) or 'none'; strength 0-1
    blends the preset with the original; brightness/contrast/saturation
    -100..100. Uses the same ffmpeg filters as the Video Editor."""
    return looks.apply_image(img, preset, strength, brightness, contrast, saturation)


def apply_classic_filter(img: Image.Image, preset: str = "none", strength: float = 1.0,
                         brightness: int = 0, contrast: int = 0, saturation: int = 0) -> Image.Image:
    """The original Pillow filters from filter_photos.py (kept for scripts)."""
    alpha = img.getchannel("A") if img.mode == "RGBA" else None
    rgb = img.convert("RGB")
    out = rgb
    if preset and preset != "none":
        if preset not in filter_photos.FILTERS:
            raise ValueError(f"Unknown preset '{preset}'.")
        filtered = filter_photos.FILTERS[preset](rgb)
        strength = max(0.0, min(1.0, float(strength)))
        out = Image.blend(rgb, filtered, strength) if strength < 1 else filtered
    for amount, enhancer in ((brightness, ImageEnhance.Brightness),
                             (contrast, ImageEnhance.Contrast),
                             (saturation, ImageEnhance.Color)):
        if amount:
            out = enhancer(out).enhance(1 + max(-100, min(100, int(amount))) / 100)
    if alpha is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha)
    return out


def image_preset_thumbnails(img: Image.Image, out_dir: str, size: int = 300, keys: list = None) -> dict:
    """Small preview of every preset, so the preset tiles show what they do."""
    return looks.image_thumbnails(flatten(img), out_dir, keys, size)


def flatten(img: Image.Image, background=(255, 255, 255)) -> Image.Image:
    """Drop transparency onto a solid background (for JPEG/BMP)."""
    if img.mode != "RGBA":
        return img.convert("RGB")
    bg = Image.new("RGB", img.size, background)
    bg.paste(img, mask=img.getchannel("A"))
    return bg


def save_image(img: Image.Image, path: str, fmt_key: str, quality: int = 92):
    if fmt_key not in IMAGE_OUT_FORMATS:
        raise ValueError(f"Unsupported output format '{fmt_key}'.")
    pil_fmt, _, keeps_alpha = IMAGE_OUT_FORMATS[fmt_key]
    out = img if keeps_alpha else flatten(img)
    kwargs = {}
    if pil_fmt in ("JPEG", "WEBP", "AVIF"):
        kwargs["quality"] = int(quality)
    if pil_fmt == "JPEG":
        kwargs["optimize"] = True
    if pil_fmt == "GIF":
        out = out.convert("RGBA").quantize(colors=256) if out.mode == "RGBA" \
            else out.convert("RGB").quantize(colors=256)
    if pil_fmt == "TIFF":
        kwargs["compression"] = "tiff_lzw"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    out.save(path, pil_fmt, **kwargs)


# ------------------------------------------------------------------ videos --

VIDEO_IN_EXTS = [".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm", ".wmv", ".flv",
                 ".mpg", ".mpeg", ".3gp", ".ts", ".mts", ".m2ts", ".ogv", ".gif", ".vob"]

# key -> (extension, label)
VIDEO_OUT_FORMATS = {
    "mp4": (".mp4", "MP4 (best for YouTube)"),
    "mov": (".mov", "MOV (QuickTime)"),
    "mkv": (".mkv", "MKV"),
    "webm": (".webm", "WEBM (web)"),
    "avi": (".avi", "AVI"),
    "gif": (".gif", "GIF (no sound)"),
}

# ffmpeg versions of the photo presets. Same names, similar looks.
VIDEO_PRESETS = {
    "none": "",
    "vintage": "eq=saturation=0.7:contrast=0.9:brightness=0.02,"
               "colorchannelmixer=rr=1.08:bb=0.88,vignette=PI/5",
    "bw": "hue=s=0,eq=contrast=1.2",
    "cinematic": "eq=contrast=1.15:saturation=0.85,"
                 "colorchannelmixer=rr=1.04:bb=1.06,vignette=PI/4.5",
    "warm": "colorchannelmixer=rr=1.12:gg=1.04:bb=0.90,eq=contrast=1.05",
    "cold": "colorchannelmixer=rr=0.92:bb=1.12,eq=contrast=1.05",
    "vibrant": "eq=saturation=1.5:contrast=1.15,unsharp=5:5:0.8",
    "moody": "eq=brightness=-0.08:contrast=1.25:saturation=0.75,vignette=PI/4",
}

ASPECTS = {
    "keep": None,
    "landscape": (1920, 1080),
    "vertical": (1080, 1920),
    "square": (1080, 1080),
}


class Cancelled(Exception):
    pass


# On Windows, stop every ffmpeg/ffprobe call from flashing up a console
# window (matters when Studio runs as a desktop app with no console).
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _ffmpeg():
    return shutil.which("ffmpeg") or "ffmpeg"


def _ffprobe():
    return shutil.which("ffprobe") or "ffprobe"


def probe_video(path: str) -> dict:
    try:
        out = subprocess.run(
            [_ffprobe(), "-v", "error", "-show_entries",
             "format=duration,format_name:stream=codec_type,codec_name,width,height,avg_frame_rate",
             "-of", "json", path],
            capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    except FileNotFoundError:
        raise ValueError("ffprobe wasn't found. It comes with ffmpeg - check ffmpeg's "
                         "bin folder is on your PATH.")
    if out.returncode != 0:
        raise ValueError("That file couldn't be read as a video.")
    data = json.loads(out.stdout or "{}")
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v:
        raise ValueError("That file has no video track.")
    try:
        duration = float(data.get("format", {}).get("duration") or 0)
    except ValueError:
        duration = 0.0
    if duration <= 0:
        raise ValueError("That file has no running time - is it a still image "
                         "rather than a video? Use the Photo Editor for images.")
    num, _, den = (v.get("avg_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den) if den and float(den) else 0.0
    return {
        "duration": duration,
        "width": v.get("width"),
        "height": v.get("height"),
        "fps": round(fps, 2),
        "video_codec": v.get("codec_name"),
        "audio_codec": a.get("codec_name") if a else None,
        "has_audio": a is not None,
        "container": data.get("format", {}).get("format_name", ""),
    }


def run_ffmpeg(args: list, duration: float = 0, on_progress=None, proc_holder=None):
    """Run ffmpeg, reporting progress 0-1 from its -progress output. Put the
    Popen in proc_holder["proc"] so another thread can cancel it."""
    cmd = [_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
           "-progress", "pipe:1", "-nostats", *args]
    try:  # run from the Studio folder so preset LUT paths (relative) resolve
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", creationflags=NO_WINDOW,
                                cwd=os.path.dirname(os.path.abspath(__file__)))
    except FileNotFoundError:
        raise RuntimeError("ffmpeg wasn't found - check its bin folder is on your PATH.")
    if proc_holder is not None:
        proc_holder["proc"] = proc
    for line in proc.stdout:
        key, _, value = line.strip().partition("=")
        if key in ("out_time_us", "out_time_ms") and duration > 0 and on_progress:
            try:
                on_progress(min(1.0, int(value) / 1_000_000 / duration))
            except ValueError:
                pass
    err = proc.stderr.read()
    proc.wait()
    if proc_holder is not None and proc_holder.get("cancelled"):
        raise Cancelled()
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {err.strip()[-800:] or 'unknown error'}")
    if on_progress:
        on_progress(1.0)


def browser_playable(info: dict, path: str) -> bool:
    """Can a browser <video> play this file directly (no preview copy needed)?"""
    ext = os.path.splitext(path)[1].lower()
    return (ext in (".mp4", ".m4v", ".mov") and info["video_codec"] == "h264"
            and info["audio_codec"] in (None, "aac", "mp3")) or \
           (ext == ".webm" and info["video_codec"] in ("vp8", "vp9", "av1")
            and info["audio_codec"] in (None, "opus", "vorbis"))


def make_preview_copy(src: str, dst: str, info: dict, on_progress=None, proc_holder=None):
    """Small browser-playable copy for formats the browser can't show (MKV, AVI...)."""
    args = ["-i", src, "-vf", "scale=-2:'min(540,ih)'", "-c:v", "libx264",
            "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p"]
    args += ["-c:a", "aac", "-b:a", "128k"] if info["has_audio"] else ["-an"]
    args += ["-movflags", "+faststart", dst]
    run_ffmpeg(args, info["duration"], on_progress, proc_holder)


def build_video_filter(preset: str = "none", brightness: int = 0, contrast: int = 0,
                       saturation: int = 0, aspect: str = "keep") -> str:
    """preset = a preset file's key (see looks.py), or one of the old
    VIDEO_PRESETS names (still accepted by edit_my_video.py)."""
    if aspect not in ASPECTS:
        raise ValueError(f"Unknown frame shape '{aspect}'.")
    parts = []
    if preset in VIDEO_PRESETS and not looks.exists(preset):
        if VIDEO_PRESETS[preset]:
            parts.append(VIDEO_PRESETS[preset])
        if brightness or contrast or saturation:
            parts.append(looks.filter_chain(None, brightness, contrast, saturation))
    else:
        chain = looks.filter_chain(looks.get_preset(preset), brightness, contrast, saturation)
        if chain:
            parts.append(chain)
    if ASPECTS[aspect]:
        w, h = ASPECTS[aspect]
        parts.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                     f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1")
    else:
        parts.append("scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1")  # x264 needs even sizes
    return ",".join(parts)


def video_preset_thumbnails(src: str, info: dict, out_dir: str, keys: list = None) -> dict:
    """Grab one frame and render every preset on it, using the exact ffmpeg
    filters the real render uses."""
    os.makedirs(out_dir, exist_ok=True)
    frame = os.path.join(out_dir, "frame.png")
    if not os.path.isfile(frame):
        t = min(1.0, info["duration"] / 3) if info["duration"] else 0
        run_ffmpeg(["-ss", f"{t:.2f}", "-i", src, "-frames:v", "1",
                    "-vf", "scale=360:-2", frame])
    return looks.image_thumbnails(Image.open(frame).convert("RGB"), out_dir, keys, 300)


def render_video(src: str, dst: str, info: dict, preset: str = "none",
                 brightness: int = 0, contrast: int = 0, saturation: int = 0,
                 aspect: str = "keep", trim_start: float = 0, trim_end: float = 0,
                 youtube_ready: bool = True, on_progress=None, proc_holder=None) -> float:
    """Apply the edits and write a high-quality H.264 MP4 (which the browser
    can preview, and which is what gets saved/converted). Returns duration."""
    duration = info["duration"]
    start = max(0.0, float(trim_start or 0))
    end = float(trim_end or 0)
    if end <= 0 or end > duration:
        end = duration
    if duration and end - start < 0.1:
        raise ValueError("The trim leaves less than a tenth of a second of video.")
    length = end - start
    args = []
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", src]
    if length < duration - 0.01:
        args += ["-t", f"{length:.3f}"]
    args += ["-vf", build_video_filter(preset, brightness, contrast, saturation, aspect),
             "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
    if info["has_audio"]:
        if youtube_ready:
            args += ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"]  # YouTube's loudness target
        args += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        args += ["-an"]
    args += ["-movflags", "+faststart", dst]
    run_ffmpeg(args, length, on_progress, proc_holder)
    return length


def export_video(src_mp4: str, dst: str, fmt_key: str, has_audio: bool,
                 duration: float, on_progress=None, proc_holder=None):
    """Turn the rendered MP4 into the chosen format."""
    if fmt_key not in VIDEO_OUT_FORMATS:
        raise ValueError(f"Unsupported output format '{fmt_key}'.")
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    if fmt_key == "mp4":
        shutil.copyfile(src_mp4, dst)
        if on_progress:
            on_progress(1.0)
        return
    if fmt_key in ("mov", "mkv"):  # same H.264/AAC streams, just a new container
        run_ffmpeg(["-i", src_mp4, "-c", "copy", dst], duration, on_progress, proc_holder)
        return
    if fmt_key == "webm":
        args = ["-i", src_mp4, "-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0",
                "-row-mt", "1", "-deadline", "good", "-cpu-used", "4"]
        args += ["-c:a", "libopus", "-b:a", "160k"] if has_audio else ["-an"]
        run_ffmpeg(args + [dst], duration, on_progress, proc_holder)
        return
    if fmt_key == "avi":
        args = ["-i", src_mp4, "-c:v", "mpeg4", "-q:v", "3", "-tag:v", "XVID"]
        args += ["-c:a", "libmp3lame", "-q:a", "2"] if has_audio else ["-an"]
        run_ffmpeg(args + [dst], duration, on_progress, proc_holder)
        return
    if fmt_key == "gif":
        vf = ("fps=12,scale='min(640,iw)':-2:flags=lanczos,split[a][b];"
              "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a")
        run_ffmpeg(["-i", src_mp4, "-vf", vf, "-an", dst], duration, on_progress, proc_holder)
        return


# ---------------------------------------------------------------- helpers --

_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_filename(name: str, default: str = "untitled") -> str:
    """Make a user-typed file name safe for Windows (no path parts, no
    reserved characters or names), without its extension."""
    name = os.path.splitext(os.path.basename(name or ""))[0] if "." in (name or "") \
        and os.path.splitext(name)[1].lower() in \
        ({v[1] for v in IMAGE_OUT_FORMATS.values()} |
         {v[0] for v in VIDEO_OUT_FORMATS.values()} | {".jpeg"}) \
        else os.path.basename(name or "")
    name = _BAD_NAME_CHARS.sub("_", name).strip(" .")
    if name.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                        *(f"LPT{i}" for i in range(1, 10))}:
        name = f"_{name}"
    return name[:120] or default


def unique_path(folder: str, stem: str, ext: str) -> str:
    """folder/stem.ext, or folder/stem (2).ext etc. if that already exists."""
    path = os.path.join(folder, stem + ext)
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{stem} ({n}){ext}")
        n += 1
    return path
