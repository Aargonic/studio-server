"""
Enhance AI clips after they're made: sharper (AI upscaling) and smoother
(AI frame interpolation), using nodes that come with ComfyUI itself.

  upscale  "off"   - leave clips at the size Wan made them
           "fast"  - Real-ESRGAN (a small, fast upscaler, frame by frame)
           "best"  - SeedVR2 (a video restoration model: cleans up and adds
                     real detail, consistent from frame to frame; slower)
  smooth   True    - FILM frame interpolation triples 16 fps to 48 fps, so
                     motion is fluid (much better than ffmpeg's guesswork), and a
                     clip slowed down to fit a long scene is still above 30 fps

Clips are upscaled to 1920x1080. For a 4K video the assembler then enlarges
those to 3840x2160 (a straight AI upscale to 4K needs more than 32 GB of RAM).

Runs as a second pass after every clip has been generated, so ComfyUI loads
the big Wan model once and the enhancer once, instead of swapping them for
every scene. Originals are kept in media/_raw, so changing the setting later
re-enhances from the originals rather than enhancing twice.

Every model is free and allowed for commercial use:
  Real-ESRGAN x2plus / x4plus   BSD-3-Clause
  SeedVR2 3B / 7B               Apache-2.0
  FILM                          Apache-2.0
"""
from __future__ import annotations   # lets the server runner use Python 3.8+

import os
import json
import time
import shutil
import subprocess

try:
    import requests          # Studio on the PC; the server runner only uses build_graph/plan_from
except ImportError:          # so it can run with plain Python (no packages)
    requests = None

TARGET = (1920, 1080)
FILM_MULTIPLIER = 3        # 16 -> 48 fps: still >= 30 fps when the assembler slows a clip 1.5x
RAW_DIR = "_raw"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

ESRGAN_PREFS = ["RealESRGAN_x2plus.pth", "RealESRGAN_x2plus.safetensors",
                "RealESRGAN_x4plus.pth", "RealESRGAN_x4plus.safetensors"]
SEEDVR2_PREFS = ["seedvr2_3b_int8_convrot.safetensors", "seedvr2_3b_fp8_e4m3fn.safetensors",
                 "seedvr2_3b_fp16.safetensors", "seedvr2_7b_int8_convrot.safetensors",
                 "seedvr2_7b_fp8_e4m3fn.safetensors", "seedvr2_7b_sharp_fp16.safetensors",
                 "seedvr2_7b_fp16.safetensors"]
SEEDVR2_VAE = "seedvr2_ema_vae_fp16.safetensors"
FILM_PREFS = ["film_net_fp16.safetensors", "film_net_fp32.safetensors"]

DOWNLOADS = {
    "fast": ("models/upscale_models", "RealESRGAN_x2plus.pth",
             "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth"),
    "best": ("models/diffusion_models + models/vae",
             "seedvr2_3b_int8_convrot.safetensors + seedvr2_ema_vae_fp16.safetensors",
             "https://huggingface.co/Comfy-Org/SeedVR2"),
    "smooth": ("models/frame_interpolation", "film_net_fp16.safetensors",
               "https://huggingface.co/Comfy-Org/frame_interpolation/resolve/main/"
               "frame_interpolation/film_net_fp16.safetensors"),
}


# ------------------------------------------------------------ what's installed --

def _options(info: dict, node: str, name: str) -> list:
    """The choices ComfyUI offers for one input (handles old and new formats)."""
    try:
        spec = info[node]["input"]
        spec = spec.get("required", {}).get(name) or spec.get("optional", {}).get(name)
    except (KeyError, AttributeError, TypeError):
        return []
    if not spec:
        return []
    first = spec[0]
    if isinstance(first, list):
        return [str(x) for x in first]
    if len(spec) > 1 and isinstance(spec[1], dict) and isinstance(spec[1].get("options"), list):
        return [str(x) for x in spec[1]["options"]]
    return []


def _pick(prefs: list, have: list, contains: str = None) -> str | None:
    for p in prefs:
        if p in have:
            return p
    if contains:
        for h in have:
            if contains in h.lower():
                return h
    return None


def installed(comfyui_url: str) -> dict:
    """Which enhancer models ComfyUI can see right now."""
    return installed_from(fetch_info(comfyui_url))


ENHANCE_NODES = ("UpscaleModelLoader", "UNETLoader", "VAELoader", "FrameInterpolationModelLoader",
                 "SeedVR2Conditioning", "LoadVideo")


def fetch_info(comfyui_url: str) -> dict:
    info = {}
    for node in ("UpscaleModelLoader", "UNETLoader", "VAELoader", "FrameInterpolationModelLoader",
                 "SeedVR2Conditioning", "LoadVideo"):
        try:
            r = requests.get(f"{comfyui_url}/object_info/{node}", timeout=10)
            r.raise_for_status()
            info.update(r.json())
        except Exception:
            pass
    return info


def installed_from(info: dict) -> dict:
    """Same as installed(), from /object_info answers already fetched."""
    upscalers = _options(info, "UpscaleModelLoader", "model_name")
    unets = _options(info, "UNETLoader", "unet_name")
    vaes = _options(info, "VAELoader", "vae_name")
    films = _options(info, "FrameInterpolationModelLoader", "model_name")
    return {
        "reachable": bool(info),
        "video_nodes": "LoadVideo" in info,
        "esrgan": _pick(ESRGAN_PREFS, upscalers, "esrgan") or (upscalers[0] if upscalers else None),
        "esrgan_all": upscalers,
        "seedvr2": (_pick(SEEDVR2_PREFS, unets, "seedvr2") if "SeedVR2Conditioning" in info else None),
        "seedvr2_vae": _pick([SEEDVR2_VAE], vaes, "seedvr2"),
        "film": _pick(FILM_PREFS, films, "film") or (films[0] if films else None),
    }


def plan(comfyui_url: str, upscale: str, smooth: bool) -> dict:
    """What can actually be done, with a plain reason for anything that can't."""
    return plan_from(installed(comfyui_url), upscale, smooth)


def plan_from(have: dict, upscale: str, smooth: bool) -> dict:
    notes = []
    if not have["reachable"]:
        return {"upscale": "off", "film": None, "reachable": False,
                "notes": ["ComfyUI isn't running, so clips weren't enhanced."]}
    if not have["video_nodes"]:
        return {"upscale": "off", "film": None, "reachable": False,
                "notes": ["This ComfyUI is too old for video enhancing - update it."]}
    method = upscale if upscale in ("fast", "best") else "off"
    if method == "best" and not (have["seedvr2"] and have["seedvr2_vae"]):
        notes.append("SeedVR2 isn't installed (needs " + DOWNLOADS["best"][1] + "), "
                     "so the fast upscaler is used instead.")
        method = "fast"
    if method == "fast" and not have["esrgan"]:
        notes.append("No upscale model found (put " + DOWNLOADS["fast"][1] + " in ComfyUI\\"
                     "models\\upscale_models), so clips keep their size.")
        method = "off"
    film = have["film"] if smooth else None
    if smooth and not film:
        notes.append("FILM isn't installed (put film_net_fp16.safetensors in ComfyUI\\models\\"
                     "frame_interpolation), so the assembler smooths motion itself.")
    return {"upscale": method, "film": film, "esrgan": have["esrgan"],
            "seedvr2": have["seedvr2"], "seedvr2_vae": have["seedvr2_vae"], "notes": notes}


def key_for(p: dict) -> str:
    """Identifies what was done to a clip, so it isn't done again."""
    model = {"fast": p.get("esrgan"), "best": p.get("seedvr2")}.get(p["upscale"], "")
    film = f"{p['film']}x{FILM_MULTIPLIER}" if p.get("film") else ""
    return f"{p['upscale']}:{model}|film:{film}|{TARGET[0]}x{TARGET[1]}"


# ----------------------------------------------------------------- the graph --

def probe(path: str) -> tuple:
    """(width, height, fps, frames) of a clip."""
    ffprobe = shutil.which("ffprobe") or "ffprobe"
    out = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-count_frames",
                          "-show_entries", "stream=width,height,r_frame_rate,nb_read_frames",
                          "-of", "json", path], capture_output=True, text=True,
                         creationflags=NO_WINDOW)
    try:
        s = json.loads(out.stdout)["streams"][0]
        num, den = (s.get("r_frame_rate") or "16/1").split("/")
        return (int(s["width"]), int(s["height"]), float(num) / float(den or 1),
                int(s.get("nb_read_frames") or 0))
    except (ValueError, KeyError, IndexError, ZeroDivisionError):
        return (0, 0, 16.0, 0)


def build_graph(video_name: str, p: dict, size: tuple, fps: float, seed: int = 42,
                save: str = "mp4") -> dict:
    """ComfyUI API graph: load -> upscale -> interpolate -> save."""
    W, H = TARGET
    g = {
        "1": {"class_type": "LoadVideo", "inputs": {"file": video_name}},
        "2": {"class_type": "GetVideoComponents", "inputs": {"video": ["1", 0]}},
    }
    images = ["2", 0]
    if p["upscale"] == "fast":
        g["10"] = {"class_type": "UpscaleModelLoader", "inputs": {"model_name": p["esrgan"]}}
        g["11"] = {"class_type": "ImageUpscaleWithModel",
                   "inputs": {"upscale_model": ["10", 0], "image": images}}
        g["12"] = {"class_type": "ImageScale",
                   "inputs": {"image": ["11", 0], "upscale_method": "lanczos",
                              "width": W, "height": H, "crop": "center"}}
        images = ["12", 0]
    elif p["upscale"] == "best":
        # Same graph as ComfyUI's own "SeedVR2 video upscale" template: resize
        # to the target, pad, encode, one restoration step, decode, colour-match.
        g["20"] = {"class_type": "ImageScale",
                   "inputs": {"image": images, "upscale_method": "lanczos",
                              "width": W, "height": H, "crop": "center"}}
        g["21"] = {"class_type": "SeedVR2Preprocess", "inputs": {"resized_images": ["20", 0]}}
        g["22"] = {"class_type": "VAELoader", "inputs": {"vae_name": p["seedvr2_vae"]}}
        g["23"] = {"class_type": "UNETLoader",
                   "inputs": {"unet_name": p["seedvr2"], "weight_dtype": "default"}}
        g["24"] = {"class_type": "VAEEncodeTiled",
                   "inputs": {"pixels": ["21", 0], "vae": ["22", 0], "tile_size": 512,
                              "overlap": 128, "temporal_size": 64, "temporal_overlap": 8}}
        # Long clips are split into chunks that fit in VRAM ("auto" measures it)
        g["25"] = {"class_type": "SeedVR2TemporalChunk",
                   "inputs": {"latent": ["24", 0], "temporal_overlap": 1, "chunking_mode": "auto"}}
        g["26"] = {"class_type": "SeedVR2Conditioning",
                   "inputs": {"model": ["23", 0], "vae_conditioning": ["25", 0]}}
        g["27"] = {"class_type": "KSampler",
                   "inputs": {"model": ["23", 0], "seed": seed, "steps": 1, "cfg": 1.0,
                              "sampler_name": "euler", "scheduler": "simple",
                              "positive": ["26", 0], "negative": ["26", 1],
                              "latent_image": ["25", 0], "denoise": 1.0}}
        g["28"] = {"class_type": "SeedVR2TemporalMerge",
                   "inputs": {"latents": ["27", 0], "temporal_overlap": ["25", 1]}}
        g["29"] = {"class_type": "VAEDecodeTiled",
                   "inputs": {"samples": ["28", 0], "vae": ["22", 0], "tile_size": 512,
                              "overlap": 128, "temporal_size": 64, "temporal_overlap": 8}}
        g["30"] = {"class_type": "SeedVR2PostProcessing",
                   "inputs": {"images": ["29", 0], "original_resized_images": ["20", 0],
                              "color_correction_method": "lab"}}
        images = ["30", 0]
    out_fps = fps
    if p.get("film"):
        # Interpolate after upscaling: the in-between frames get the full detail
        g["40"] = {"class_type": "FrameInterpolationModelLoader", "inputs": {"model_name": p["film"]}}
        g["41"] = {"class_type": "FrameInterpolate",
                   "inputs": {"interp_model": ["40", 0], "images": images,
                              "multiplier": FILM_MULTIPLIER}}
        images = ["41", 0]
        out_fps = fps * FILM_MULTIPLIER
    if save == "webm":
        g["50"] = {"class_type": "SaveWEBM",
                   "inputs": {"images": images, "filename_prefix": "studio_enhanced/clip",
                              "codec": "vp9", "fps": round(out_fps, 3), "crf": 16.0}}
    else:
        g["50"] = {"class_type": "CreateVideo", "inputs": {"images": images, "fps": round(out_fps, 3)}}
        g["51"] = {"class_type": "SaveVideo",
                   "inputs": {"video": ["50", 0], "filename_prefix": "studio_enhanced/clip",
                              "format": "mp4", "format.codec": "h264",
                              "format.codec.encoding": "re-encode",
                              "format.codec.encoding.crf": 16.0}}
    return g


# ------------------------------------------------------------------ running --

def _upload(path: str, comfyui_url: str) -> str | None:
    try:
        with open(path, "rb") as f:
            r = requests.post(f"{comfyui_url}/upload/image",
                              files={"image": (os.path.basename(path), f)},
                              data={"overwrite": "true", "type": "input"}, timeout=120)
        r.raise_for_status()
        d = r.json()
        return f"{d['subfolder']}/{d['name']}" if d.get("subfolder") else d["name"]
    except Exception as e:
        print(f"[Enhance]   Couldn't upload the clip to ComfyUI: {e}", flush=True)
        return None


def _queue(graph: dict, comfyui_url: str) -> tuple:
    r = requests.post(f"{comfyui_url}/prompt", json={"prompt": graph}, timeout=60)
    if r.status_code != 200:
        try:
            err = r.json()
            detail = err.get("error", {}).get("message", "")
            for node in (err.get("node_errors") or {}).values():
                for e in node.get("errors", []):
                    detail += f" | {e.get('message', '')}: {e.get('details', '')}"
        except ValueError:
            detail = r.text[:300]
        return None, detail or f"HTTP {r.status_code}"
    return r.json().get("prompt_id"), None


def _wait(prompt_id: str, comfyui_url: str, out_path: str, timeout: int) -> str | None:
    waited = 0
    while waited < timeout:
        try:
            h = requests.get(f"{comfyui_url}/history/{prompt_id}", timeout=30).json()
        except Exception:
            h = {}
        if prompt_id in h:
            entry = h[prompt_id]
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                msg = ""
                for m in status.get("messages", []):
                    if m and m[0] == "execution_error":
                        msg = m[1].get("exception_message", "")
                print(f"[Enhance]   ComfyUI error: {msg.strip()[:300] or 'unknown'}", flush=True)
                return None
            # Only the saved result: LoadVideo also reports a preview of the
            # *input* clip (type "input"), which must never be taken by mistake.
            for node_out in entry.get("outputs", {}).values():
                for key in ("images", "videos", "gifs"):
                    for item in node_out.get(key, []):
                        name = item.get("filename", "")
                        ext = os.path.splitext(name)[1].lower()
                        if ext not in (".mp4", ".webm", ".mov", ".mkv") or \
                                item.get("type", "output") != "output":
                            continue
                        r = requests.get(f"{comfyui_url}/view", params={
                            "filename": name, "subfolder": item.get("subfolder", ""),
                            "type": item.get("type", "output")}, timeout=300)
                        r.raise_for_status()
                        final = os.path.splitext(out_path)[0] + ext
                        with open(final + ".part", "wb") as f:
                            f.write(r.content)
                        os.replace(final + ".part", final)
                        return final
            print("[Enhance]   Finished, but no video came back.", flush=True)
            return None
        time.sleep(3)
        waited += 3
    print(f"[Enhance]   Timed out after {timeout}s.", flush=True)
    return None


def enhance_clip(src: str, out_path: str, p: dict, comfyui_url: str,
                 timeout: int = 1800) -> str | None:
    """Enhance one clip. Returns the new file, or None (src is left untouched)."""
    w, h, fps, frames = probe(src)
    name = _upload(src, comfyui_url)
    if not name:
        return None
    for save in ("mp4", "webm"):     # SaveVideo first; SaveWEBM if this ComfyUI lacks it
        graph = build_graph(name, p, (w, h), fps or 16.0, save=save)
        prompt_id, err = _queue(graph, comfyui_url)
        if prompt_id:
            return _wait(prompt_id, comfyui_url, out_path, timeout)
        if save == "mp4" and ("SaveVideo" in err or "CreateVideo" in err or "format" in err):
            continue
        print(f"[Enhance]   ComfyUI refused the job: {err[:400]}", flush=True)
        return None
    return None


def _restore_originals(media_dir: str, manifest: dict, save_manifest=None):
    """Enhancing was switched off: use the original clips again."""
    changed = 0
    for k, e in manifest.items():
        raw = os.path.join(media_dir, e.get("raw") or "")
        if e.get("source") != "wan" or not e.get("enhanced") or not os.path.isfile(raw):
            continue
        stem = f"scene_{k}"
        for old in os.listdir(media_dir):
            full = os.path.join(media_dir, old)
            if old.startswith(stem + ".") and os.path.isfile(full):
                os.remove(full)
        dst = os.path.join(media_dir, stem + os.path.splitext(raw)[1])
        shutil.copy2(raw, dst)
        e["file"] = os.path.basename(dst)
        e.pop("enhanced", None)
        changed += 1
    if changed:
        print(f"[Enhance] Using the original clips again for {changed} scene(s).", flush=True)
        if save_manifest:
            save_manifest(media_dir, manifest)


def enhance_all(media_dir: str, manifest: dict, comfyui_url: str, upscale: str = "off",
                smooth: bool = True, save_manifest=None) -> int:
    """Enhance every AI clip in the manifest that isn't already enhanced this way."""
    if upscale not in ("fast", "best") and not smooth:
        _restore_originals(media_dir, manifest, save_manifest)
        return 0
    p = plan(comfyui_url, upscale, smooth)
    for n in p["notes"]:
        print(f"[Enhance] {n}", flush=True)
    if p["upscale"] == "off" and not p.get("film"):
        if p.get("reachable", True):        # nothing to do: go back to the originals
            _restore_originals(media_dir, manifest, save_manifest)
        return 0
    key = key_for(p)
    todo = [k for k, e in sorted(manifest.items())
            if e.get("source") == "wan" and e.get("enhanced") != key]
    if not todo:
        return 0
    what = {"fast": "Real-ESRGAN upscale", "best": "SeedVR2 upscale"}.get(p["upscale"])
    parts = [x for x in (what, "FILM smoothing" if p.get("film") else None) if x]
    print(f"[Enhance] Enhancing {len(todo)} clip(s): {' + '.join(parts)}", flush=True)
    raw_dir = os.path.join(media_dir, RAW_DIR)
    os.makedirs(raw_dir, exist_ok=True)
    done = 0
    for n, k in enumerate(todo, 1):
        e = manifest[k]
        stem = f"scene_{k}"
        # The original Wan clip: kept in _raw so later changes start from it
        raw = os.path.join(media_dir, e["raw"]) if e.get("raw") else None
        if not raw or not os.path.isfile(raw):
            current = os.path.join(media_dir, e.get("file", ""))
            if not os.path.isfile(current):
                continue
            raw = os.path.join(raw_dir, f"{stem}{os.path.splitext(current)[1]}")
            if os.path.exists(raw):
                os.remove(raw)                         # an older original of this scene
            shutil.move(current, raw)
            e["raw"] = os.path.relpath(raw, media_dir).replace("\\", "/")
            e["file"] = e["raw"]
            if save_manifest:
                save_manifest(media_dir, manifest)
        print(f"[Enhance] Scene {int(k)}: enhancing...", flush=True)
        t0 = time.time()
        made = enhance_clip(raw, os.path.join(media_dir, stem + ".mp4"), p, comfyui_url)
        if made:
            for old in os.listdir(media_dir):         # nothing else may shadow it
                full = os.path.join(media_dir, old)
                if old.startswith(stem + ".") and full != made and os.path.isfile(full):
                    os.remove(full)
            e["file"] = os.path.basename(made)
            e["enhanced"] = key
            done += 1
            print(f"[Enhance] Clip {n}/{len(todo)} done ({time.time() - t0:.0f}s)", flush=True)
        else:
            # Keep using the original clip for this scene
            shutil.copy2(raw, os.path.join(media_dir, stem + os.path.splitext(raw)[1]))
            e["file"] = stem + os.path.splitext(raw)[1]
            e.pop("enhanced", None)
            print(f"[Enhance] Clip {n}/{len(todo)} kept as it was", flush=True)
        if save_manifest:
            save_manifest(media_dir, manifest)
    print(f"[Enhance] Done: {done} of {len(todo)} clip(s) enhanced.", flush=True)
    return done
