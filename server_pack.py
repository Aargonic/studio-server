"""
Server mode: make the AI clips on a remote GPU server (reached with PuTTY /
WinSCP), then finish the video here.

  1. make_pack()       Studio writes one ready-to-run ComfyUI API workflow per
                       scene (prompt, seed and length filled in), plus a small
                       runner, into a zip: projects/<project>/server/studio_<id>.zip
  2. On the server     unzip, `bash download_models.sh` (first time), then
                       `bash run_server.sh` (or `sbatch studio_job.sbatch`)
                       -> studio_results.zip
  3. import_results()  Studio puts those clips into the project's media folder,
                       then adds the voice, music and text and assembles the video.
"""
import os
import json
import time
import shutil
import zipfile

import fetch_media as fm
import enhance

ROOT = os.path.dirname(os.path.abspath(__file__))
SERVER_FILES = os.path.join(ROOT, "server_files")
VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv")

_W22 = "https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files"
_W21 = "https://huggingface.co/Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files"
MODEL_URLS = {
    "wan2.2_t2v_high_noise_14B_fp8_scaled.safetensors": ("diffusion_models", f"{_W22}/diffusion_models/wan2.2_t2v_high_noise_14B_fp8_scaled.safetensors"),
    "wan2.2_t2v_low_noise_14B_fp8_scaled.safetensors": ("diffusion_models", f"{_W22}/diffusion_models/wan2.2_t2v_low_noise_14B_fp8_scaled.safetensors"),
    "wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors": ("loras", f"{_W22}/loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors"),
    "wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors": ("loras", f"{_W22}/loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors"),
    "wan2.1_t2v_1.3B_bf16.safetensors": ("diffusion_models", f"{_W21}/diffusion_models/wan2.1_t2v_1.3B_bf16.safetensors"),
    "wan2.1_t2v_14B_fp8_e4m3fn.safetensors": ("diffusion_models", f"{_W21}/diffusion_models/wan2.1_t2v_14B_fp8_e4m3fn.safetensors"),
    "umt5_xxl_fp8_e4m3fn_scaled.safetensors": ("text_encoders", f"{_W21}/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors"),
    "wan_2.1_vae.safetensors": ("vae", f"{_W21}/vae/wan_2.1_vae.safetensors"),
    "RealESRGAN_x2plus.pth": ("upscale_models", "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth"),
    "seedvr2_3b_int8_convrot.safetensors": ("diffusion_models", "https://huggingface.co/Comfy-Org/SeedVR2/resolve/main/diffusion_models/seedvr2_3b_int8_convrot.safetensors"),
    "seedvr2_7b_sharp_fp16.safetensors": ("diffusion_models", "https://huggingface.co/Comfy-Org/SeedVR2/resolve/main/diffusion_models/seedvr2_7b_sharp_fp16.safetensors"),
    "seedvr2_ema_vae_fp16.safetensors": ("vae", "https://huggingface.co/Comfy-Org/SeedVR2/resolve/main/vae/seedvr2_ema_vae_fp16.safetensors"),
    # Best quality mode
    "qwen3.5_9b_bf16.safetensors": ("text_encoders", "https://huggingface.co/Comfy-Org/Qwen3.5/resolve/main/text_encoders/qwen3.5_9b_bf16.safetensors"),
    "qwen_image_2512_fp8_e4m3fn.safetensors": ("diffusion_models", "https://huggingface.co/Comfy-Org/Qwen-Image_ComfyUI/resolve/main/split_files/diffusion_models/qwen_image_2512_fp8_e4m3fn.safetensors"),
    "qwen_2.5_vl_7b_fp8_scaled.safetensors": ("text_encoders", "https://huggingface.co/Comfy-Org/Qwen-Image_ComfyUI/resolve/main/split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors"),
    "qwen_image_vae.safetensors": ("vae", "https://huggingface.co/Comfy-Org/Qwen-Image_ComfyUI/resolve/main/split_files/vae/qwen_image_vae.safetensors"),
    "Qwen-Image-2512-Lightning-4steps-V1.0-fp32.safetensors": ("loras", "https://huggingface.co/lightx2v/Qwen-Image-2512-Lightning/resolve/main/Qwen-Image-2512-Lightning-4steps-V1.0-fp32.safetensors"),
    "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors": ("diffusion_models", f"{_W22}/diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors"),
    "wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors": ("diffusion_models", f"{_W22}/diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors"),
    "wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors": ("loras", f"{_W22}/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors"),
    "wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors": ("loras", f"{_W22}/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors"),
    "seedvr2_7b_fp16.safetensors": ("diffusion_models", "https://huggingface.co/Comfy-Org/SeedVR2/resolve/main/diffusion_models/seedvr2_7b_fp16.safetensors"),
    "stable_audio_3_medium.safetensors": ("checkpoints", "https://huggingface.co/Comfy-Org/stable-audio-3/resolve/main/checkpoints/stable_audio_3_medium.safetensors"),
    "t5gemma_b_b_ul2.safetensors": ("text_encoders", "https://huggingface.co/Comfy-Org/stable-audio-3/resolve/main/text_encoders/t5gemma_b_b_ul2.safetensors"),
    "wan2.2_s2v_14B_fp8_scaled.safetensors": ("diffusion_models", f"{_W22}/diffusion_models/wan2.2_s2v_14B_fp8_scaled.safetensors"),
    "wav2vec2_large_english_fp16.safetensors": ("audio_encoders", f"{_W22}/audio_encoders/wav2vec2_large_english_fp16.safetensors"),
    "film_net_fp16.safetensors": ("frame_interpolation", "https://huggingface.co/Comfy-Org/frame_interpolation/resolve/main/frame_interpolation/film_net_fp16.safetensors"),
}
LOADER_KEYS = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name",
               "LoraLoaderModelOnly": "lora_name", "LoraLoader": "lora_name",
               "CheckpointLoaderSimple": "ckpt_name"}


def server_dir(project_dir: str) -> str:
    return os.path.join(project_dir, "server")


def pack_info(project_dir: str) -> dict | None:
    try:
        with open(os.path.join(server_dir(project_dir), "pack.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _models_in(workflow: dict) -> list:
    out = []
    for node in workflow.values():
        key = LOADER_KEYS.get(node.get("class_type"))
        val = node.get("inputs", {}).get(key) if key else None
        if isinstance(val, str):
            out.append(val)
    return out


def _fps_of(workflow: dict) -> float:
    for node in workflow.values():
        if node.get("class_type") in ("SaveWEBM", "CreateVideo", "SaveAnimatedWEBP", "VHS_VideoCombine"):
            v = node.get("inputs", {}).get("fps") or node.get("inputs", {}).get("frame_rate")
            if isinstance(v, (int, float)):
                return float(v)
    return 16.0


def _download_script(models: list) -> str:
    lines = ['#!/usr/bin/env bash',
             '# Downloads the model files this job needs (skips ones you already have).',
             '# Run it once on the login node (it needs the internet):  bash download_models.sh',
             '# Models go to $HOME/comfy/models, where studio_job.sbatch reads them. Change with MODELS=...',
             'MODELS="${MODELS:-$HOME/comfy/models}"',
             'mkdir -p "$MODELS" || exit 1',
             'echo "Models folder: $MODELS"',
             '# Two videos sent at once share the models folder: one download at a time',
             'if command -v flock >/dev/null; then exec 9>"$MODELS/.studio_download.lock"; '
             'flock -n 9 || { echo "  waiting for another Studio model download to finish..."; flock 9; }; fi',
             'get() {',
             '  mkdir -p "$MODELS/$1"',
             '  local dest="$MODELS/$1/$(basename "$2")"',
             '  if [ -s "$dest" ]; then echo "  have  $1/$(basename "$2")"; return; fi',
             '  echo "  get   $1/$(basename "$2")"',
             '  # -c / -C -: a download that was stopped carries on where it left off',
             '  if command -v wget >/dev/null; then wget -c -q --show-progress --progress=dot:giga -O "$dest.part" "$2"',
             '  else curl -L --fail -C - -o "$dest.part" "$2"; fi',
             '  if [ $? -eq 0 ] && [ -s "$dest.part" ]; then mv "$dest.part" "$dest"',
             '  else echo "  FAILED: $(basename "$2") - check the server can reach the internet (run again to resume)"; FAILED=1; fi',
             '}',
             'FAILED=0']
    unknown = []
    for m in models:
        if m in MODEL_URLS:
            folder, url = MODEL_URLS[m]
            lines.append(f'get {folder} "{url}"')
        else:
            unknown.append(m)
    for m in unknown:
        lines.append(f'echo "  NOTE: {m} - Studio doesn\'t know where to download this one; copy it in yourself."')
    lines.append('if [ "$FAILED" = 1 ]; then echo "Some downloads failed - run this again."; exit 1; fi')
    lines.append('echo "Done - all model files are in place."')
    return "\n".join(lines) + "\n"


def _readme(n_scenes: int, folder: str) -> str:
    return f"""STUDIO SERVER JOB - {n_scenes} scene(s)

1. Copy this zip to the cluster with WinSCP (your home folder is fine).
2. In PuTTY:
       unzip {folder}.zip
       cd {folder}
       bash download_models.sh                  (first time only; skips files you have)
       sbatch studio_job.sbatch                 (24 GB GPU, partition bigbatch)
   or  sbatch --partition=biggpu studio_job.sbatch   (only once ComfyUI is installed on biggpu)
   No "unzip"? Use:  python3 -m zipfile -e {folder}.zip .
3. Watch it:  squeue -u $USER   and   tail -f studio_job_*.out
   (you can close PuTTY - the job keeps running)
4. When the job is finished, download  {folder}/studio_results.zip  with WinSCP.
5. In Studio: Import results... and pick studio_results.zip, then press the go button.

Job stopped part-way (time limit, error)? Just sbatch it again: finished
scenes are kept and skipped.
Not on Slurm? On a machine with the GPU and ComfyUI you can run
  bash run_server.sh   instead.
"""


QUALITY_SHOT_SECONDS = 7.0      # a 5 s clip covers up to ~7 s of narration; longer scenes get more shots


PRESENTER_TAIL = 1.5      # seconds of quiet after the words, so the presenter doesn't freeze at the cut


def presenter_portrait() -> str | None:
    """Your own presenter picture (presenter.png / .jpg in the Studio folder), if there is one."""
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        p = os.path.join(ROOT, "presenter" + ext)
        if os.path.isfile(p):
            return p
    return None


def _presenter_audio(project_dir: str, scenes: list, voice: str) -> dict:
    """The narration of the scenes the presenter speaks, voiced now so the cluster can lip-sync to it.
    Finishing the video reuses these exact recordings. Returns {scene: wav bytes}."""
    import io
    import sys
    import wave
    import subprocess
    audio_dir = os.path.join(project_dir, "output", "audio")
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        exe = os.path.join(os.path.dirname(exe), "python.exe")
    r = subprocess.run([exe, os.path.join(ROOT, "tts_kokoro.py"), os.path.join(project_dir, "script.txt"),
                        audio_dir, voice or "af_heart", ",".join(str(i) for i in scenes)],
                       capture_output=True, text=True, errors="replace", cwd=ROOT,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
    out = {}
    for i in scenes:
        path = os.path.join(audio_dir, f"scene_{i:03d}.wav")
        if r.returncode != 0 or not os.path.isfile(path):
            raise ValueError("The presenter's narration couldn't be made: "
                             + ((r.stderr or r.stdout or "").strip().splitlines() or ["unknown error"])[-1][:300])
        with wave.open(path, "rb") as w:
            params, frames = w.getparams(), w.readframes(w.getnframes())
        quiet = b"\x00" * (int(params.framerate * PRESENTER_TAIL) * params.sampwidth * params.nchannels)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setparams(params)
            w.writeframes(frames + quiet)
        out[i] = buf.getvalue()
    return out


def make_quality_pack(project_dir: str, style: str, upscale: str = "best", smooth: bool = True,
                      speed: str = "full", sfx: bool = True, resolution: str = "1080p",
                      mix: dict = None, presenter: dict = None, voice: str = None, takes: int = 1,
                      steady: str = "") -> dict:
    """Job zip for the cluster's "Best quality" pipeline (see server_files/studio_quality.py):
    the scene texts go in, the cluster plans, draws, animates, upscales and adds sound."""
    import math
    import hashlib
    import styles
    import script_tools as st
    script = os.path.join(project_dir, "script.txt")
    texts = fm.load_scenes(script)
    if not texts:
        raise ValueError("This script has no scenes.")
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        visual = fm.load_visual_prompts(script, len(texts))
    project = os.path.basename(project_dir.rstrip("/\\"))
    pack_id = time.strftime("%Y%m%d-%H%M%S")
    folder = f"studio_{project}"[:60]
    out = server_dir(project_dir)
    os.makedirs(out, exist_ok=True)
    zpath = os.path.join(out, folder + ".zip")
    scenes = []
    for i, t in enumerate(texts):
        secs = max(2.0, len(t.split()) / st.WORDS_PER_MINUTE * 60)
        text = t if not visual else f"{t}\n(Visual direction from the script: {visual[i]})"
        scenes.append({"index": i, "text": text, "seconds": round(secs, 1),
                       "shots": max(1, min(3, math.ceil(secs / QUALITY_SHOT_SECONDS)))})
    style_text = styles.style_prompt(style) or "cinematic documentary, photorealistic, natural light, film look"
    settings = {"project": project, "pack_id": pack_id, "mode": "quality", "workflow": "best quality",
                "style": style, "style_text": style_text, "speed": speed, "upscale": upscale,
                "smooth": bool(smooth), "sfx": bool(sfx), "resolution": resolution,
                "clip_frames": 81, "fps": 16, "scenes": scenes}
    if int(takes or 1) > 1:             # each AI shot animated 2 or 3 times, the best one kept
        settings["takes"] = max(1, min(3, int(takes)))
    if steady in ("lock", "loop"):      # steady shots: the AI holds the camera still (see studio_quality.py)
        settings["steady"] = steady
    if mix and any(mix.values()):       # diagrams / stock shots allowed (left out otherwise: same job as before)
        settings["mix"] = {k: bool(v) for k, v in mix.items()}
    import shot_edits
    edited = shot_edits.overrides(project_dir)
    if edited:                          # scenes changed in the shot editor: the cluster uses these as they are
        settings["plan_overrides"] = edited
    # Presenter: a person speaking a whole scene to camera, lip-synced to that scene's narration
    where = (presenter or {}).get("where") or "off"
    auto = [i for i in ({"intro": [0], "both": [0, len(scenes) - 1]}.get(where) or []) if str(i) not in edited]
    speaking = sorted(set(auto) | {int(k) for k, e in edited.items()
                                   if any(x.get("kind") == "presenter" for x in e.get("shots") or [])})
    speech, portrait = {}, None
    if speaking:
        speech = _presenter_audio(project_dir, speaking, voice)
        portrait = presenter_portrait()
        for i in auto:
            scenes[i]["shots"] = 1
        settings["presenter"] = {"scenes": sorted(set(auto)), "prompt": str((presenter or {}).get("look") or "").strip()[:700],
                                 "audio": {str(i): hashlib.sha1(b).hexdigest()[:16] for i, b in speech.items()}}
        if portrait:
            with open(portrait, "rb") as f:
                settings["presenter"]["own_picture"] = hashlib.sha1(f.read()).hexdigest()[:16]
    sig = hashlib.sha1(json.dumps({k: v for k, v in settings.items() if k != "pack_id"},
                                  sort_keys=True).encode("utf-8")).hexdigest()[:20]
    sys_path_added = False
    import sys
    if SERVER_FILES not in sys.path:
        sys.path.insert(0, SERVER_FILES)
        sys_path_added = True
    try:
        import studio_quality as q
    finally:
        if sys_path_added:
            sys.path.remove(SERVER_FILES)
    models = [q.M[k] for k in ("llm", "img_unet", "img_clip", "img_vae", "i2v_high", "i2v_low",
                               "wan_clip", "wan_vae")]
    if speed == "fast":
        models += [q.M["img_lora"], q.M["i2v_lora_high"], q.M["i2v_lora_low"]]
    if upscale == "best":
        models += ["seedvr2_7b_fp16.safetensors", "seedvr2_ema_vae_fp16.safetensors"]
    elif upscale == "fast":
        models += ["RealESRGAN_x2plus.pth"]
    if smooth and resolution != "4k":
        models += ["film_net_fp16.safetensors"]
    if sfx:
        models += [q.M["sfx_ckpt"], q.M["sfx_clip"]]
    if speaking:
        models += [q.M["s2v_unet"], q.M["s2v_audio"]]
        if not portrait:
            models += [q.M["img_lora"]] if speed == "fast" else []
    with zipfile.ZipFile(zpath + ".part", "w", zipfile.ZIP_DEFLATED) as z:
        for i, wav in speech.items():
            z.writestr(f"{folder}/audio/scene_{i:03d}.wav", wav)
        if speaking and portrait:
            z.write(portrait, f"{folder}/presenter_ref{os.path.splitext(portrait)[1].lower()}")
        z.writestr(f"{folder}/settings.json", json.dumps(settings, indent=1, ensure_ascii=False))
        z.writestr(f"{folder}/download_models.sh", _download_script(list(dict.fromkeys(models))))
        z.writestr(f"{folder}/README.txt", _readme(len(scenes), folder))
        for fname in ("studio_server_run.py", "studio_quality.py", "studio_team.py", "run_server.sh", "studio_job.sbatch"):
            with open(os.path.join(SERVER_FILES, fname), encoding="utf-8") as f:
                z.writestr(f"{folder}/{fname}", f.read().replace("\r\n", "\n"))
        with open(os.path.join(ROOT, "enhance.py"), encoding="utf-8") as f:
            z.writestr(f"{folder}/enhance.py", f.read().replace("\r\n", "\n"))
    os.replace(zpath + ".part", zpath)
    info = {"pack_id": pack_id, "zip": zpath, "folder": folder, "scenes": len(scenes),
            "shots": sum(x["shots"] for x in scenes), "workflow": "best quality", "mode": "quality",
            "style": style, "clip_frames": 81, "upscale": upscale, "smooth": bool(smooth),
            "speed": speed, "sfx": bool(sfx), "resolution": resolution, "models": models,
            "made": time.strftime("%Y-%m-%d %H:%M"), "signature": sig}
    save_pack_info(project_dir, info)
    return info


def make_pack(project_dir: str, workflow_path: str, style: str, clip_frames: int,
              upscale: str = "off", smooth: bool = True) -> dict:
    """Write the server job zip for a project. Returns details for the UI."""
    import io, contextlib
    script = os.path.join(project_dir, "script.txt")
    prompts = fm.final_prompts(script, style)
    if not prompts:
        raise ValueError("This script has no scenes.")
    project = os.path.basename(project_dir.rstrip("/\\"))
    pack_id = time.strftime("%Y%m%d-%H%M%S")
    folder = f"studio_{project}"[:60]
    out = server_dir(project_dir)
    os.makedirs(out, exist_ok=True)
    zpath = os.path.join(out, folder + ".zip")

    import hashlib
    sig = hashlib.sha1(f"{os.path.basename(workflow_path)}|{upscale}|{bool(smooth)}".encode())
    scenes, models, fps = [], [], 16.0
    with zipfile.ZipFile(zpath + ".part", "w", zipfile.ZIP_DEFLATED) as z:
        for i, prompt in enumerate(prompts):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                wf = fm.prepare_workflow(prompt, workflow_path, frames=clip_frames)
            if wf is None:
                raise ValueError(buf.getvalue().replace("[Media]", "").strip() or
                                 "The workflow couldn't be prepared.")
            if i == 0:
                models = _models_in(wf)
                fps = _fps_of(wf)
            name = f"scene_{i:03d}.json"
            text = json.dumps(wf, indent=1, ensure_ascii=False)
            sig.update(text.encode("utf-8"))
            z.writestr(f"{folder}/jobs/{name}", text)
            scenes.append({"index": i, "job": name, "prompt": prompt})
        extra = []
        if upscale == "fast":
            extra += ["RealESRGAN_x2plus.pth"]
        elif upscale == "best":
            extra += ["seedvr2_3b_int8_convrot.safetensors", "seedvr2_ema_vae_fp16.safetensors"]
        if smooth:
            extra += ["film_net_fp16.safetensors"]
        settings = {"project": project, "pack_id": pack_id, "workflow": os.path.basename(workflow_path),
                    "style": style, "clip_frames": clip_frames, "fps": fps,
                    "upscale": upscale, "smooth": bool(smooth), "scenes": scenes}
        z.writestr(f"{folder}/settings.json", json.dumps(settings, indent=1, ensure_ascii=False))
        z.writestr(f"{folder}/download_models.sh", _download_script(list(dict.fromkeys(models + extra))))
        z.writestr(f"{folder}/README.txt", _readme(len(scenes), folder))
        for fname in ("studio_server_run.py", "studio_team.py", "run_server.sh", "studio_job.sbatch"):
            with open(os.path.join(SERVER_FILES, fname), encoding="utf-8") as f:
                z.writestr(f"{folder}/{fname}", f.read().replace("\r\n", "\n"))   # Linux line endings
        with open(os.path.join(ROOT, "enhance.py"), encoding="utf-8") as f:
            z.writestr(f"{folder}/enhance.py", f.read().replace("\r\n", "\n"))
    os.replace(zpath + ".part", zpath)
    info = {"pack_id": pack_id, "zip": zpath, "folder": folder, "scenes": len(scenes),
            "workflow": os.path.basename(workflow_path), "style": style, "clip_frames": clip_frames,
            "upscale": upscale, "smooth": bool(smooth), "models": models + extra,
            "made": time.strftime("%Y-%m-%d %H:%M"), "signature": sig.hexdigest()[:20]}
    with open(os.path.join(out, "pack.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=1)
    return info


def save_pack_info(project_dir: str, info: dict):
    with open(os.path.join(server_dir(project_dir), "pack.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=1)


AUDIO_EXTS = (".flac", ".wav", ".mp3", ".opus", ".ogg")


def scene_media(media: str, i: int) -> list:
    """Scene i's clip(s): scene_000_s0.mp4, scene_000_s1.mp4 ... or scene_000.mp4."""
    try:
        files = sorted(os.listdir(media))
    except OSError:
        return []
    shots = [f for f in files if f.startswith(f"scene_{i:03d}_s") and f[len(f"scene_{i:03d}_s"):].split(".")[0].isdigit()
             and f.lower().endswith(VIDEO_EXTS)]
    if shots:
        return sorted(shots, key=lambda f: int(f[len(f"scene_{i:03d}_s"):].split(".")[0]))
    return [f for f in files if f.startswith(f"scene_{i:03d}.")]


def clips_match(project_dir: str, signature: str) -> bool:
    """Every scene already has its clip(s) made from exactly this job (same script/settings)."""
    media = os.path.join(project_dir, "media")
    manifest = fm.load_manifest(media)
    n = len(fm.load_scenes(os.path.join(project_dir, "script.txt")))
    for i in range(n):
        e = manifest.get(f"{i:03d}") or {}
        files = e.get("files") or ([e["file"]] if e.get("file") else [])
        if e.get("source") != "server" or e.get("signature") != signature or not files or \
                not all(os.path.isfile(os.path.join(media, f)) for f in files):
            return False
    return n > 0


def import_results(project_dir: str, zip_path: str, signature: str = None) -> dict:
    """Put the server's clips (one or more shots per scene), sound effects and
    stills into the project's media folder."""
    import re
    n_scenes = len(fm.load_scenes(os.path.join(project_dir, "script.txt")))
    media = os.path.join(project_dir, "media")
    os.makedirs(media, exist_ok=True)
    note = ""
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise ValueError("That isn't a zip file. Download studio_results.zip from the server.")
    with z:
        names = z.namelist()
        meta = {}
        if "studio_job.json" in names:
            meta = json.loads(z.read("studio_job.json") or b"{}")
        info = pack_info(project_dir) or {}
        if meta.get("project") and meta["project"] != os.path.basename(project_dir.rstrip("/\\")):
            raise ValueError(f"These results are for a different project ({meta['project']}).")
        if meta.get("pack_id") and info.get("pack_id") and meta["pack_id"] != info["pack_id"]:
            note = ("These clips come from an older job pack than the latest one you made. "
                    "They've been used anyway.")
        clips, sfx = {}, {}
        for n in names:
            if "/raw/" in n or n.startswith("raw/"):
                continue
            m = re.fullmatch(r"(?:.*/)?scene_(\d{3})(?:_s(\d+))?(\.[A-Za-z0-9]+)", n)
            if m and m.group(3).lower() in VIDEO_EXTS:
                clips.setdefault(int(m.group(1)), []).append((int(m.group(2) or 0), n, m.group(3).lower(),
                                                              m.group(2) is not None))
            m = re.fullmatch(r"(?:.*/)?scene_(\d{3})_sfx(\.[A-Za-z0-9]+)", n)
            if m and m.group(2).lower() in AUDIO_EXTS:
                sfx[int(m.group(1))] = (n, m.group(2).lower())
        if not clips:
            raise ValueError("No scene clips were found in that zip.")
        sig = signature if signature else (info.get("signature")
                                           if meta.get("pack_id") == info.get("pack_id") else None)
        manifest = fm.load_manifest(media)
        sfx_dir = os.path.join(media, "sfx")
        for i, items in sorted(clips.items()):
            if i >= n_scenes:
                continue
            for old in os.listdir(media):
                if (old.startswith(f"scene_{i:03d}.") or old.startswith(f"scene_{i:03d}_s")) and \
                        os.path.isfile(os.path.join(media, old)):
                    os.remove(os.path.join(media, old))
            files = []
            for j, n, ext, is_shot in sorted(items):
                dest = os.path.join(media, f"scene_{i:03d}_s{j}{ext}" if is_shot else f"scene_{i:03d}{ext}")
                with z.open(n) as src, open(dest + ".part", "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(dest + ".part", dest)
                files.append(os.path.basename(dest))
            manifest[f"{i:03d}"] = {"source": "server", "file": files[0], "files": files,
                                    "pack_id": meta.get("pack_id"), "signature": sig}
        if sfx:
            os.makedirs(sfx_dir, exist_ok=True)
            for old in os.listdir(sfx_dir):
                os.remove(os.path.join(sfx_dir, old))
            for i, (n, ext) in sfx.items():
                if i < n_scenes:
                    with z.open(n) as src, open(os.path.join(sfx_dir, f"scene_{i:03d}{ext}"), "wb") as dst:
                        shutil.copyfileobj(src, dst)
        # Stills and the cluster's shot plan - handy for thumbnails and for seeing what was asked for
        for n in names:
            if n.startswith(("stills/", "plan/")) and not n.endswith("/"):
                dest = os.path.join(server_dir(project_dir), n.replace("/", os.sep))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(n) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        fm.save_manifest(media, manifest)
        # Steady shots: note each one's camera move, and which clips failed the warp check (see steady.py)
        import steady as steady_
        st = steady_.note(media, os.path.join(server_dir(project_dir), "plan"),
                          [i for i in sorted(clips) if i < n_scenes], meta.get("steady") in ("lock", "loop"))
        if st["stills"]:
            print(f"[Steady] {st['stills']} of {st['shots']} clips changed shape too much - "
                  f"the video shows their picture with a camera move instead", flush=True)
        if "run_log.txt" in names:
            with open(os.path.join(server_dir(project_dir), "run_log.txt"), "wb") as f:
                f.write(z.read("run_log.txt"))
    have = [i for i in range(n_scenes) if scene_media(media, i)]
    missing = [i for i in range(n_scenes) if i not in have]
    return {"imported": len([i for i in clips if i < n_scenes]), "scenes": n_scenes,
            "shots": sum(len(v) for k, v in clips.items() if k < n_scenes), "sfx": len(sfx),
            "ready": len(have), "missing": [i + 1 for i in missing], "note": note}


def import_storyboard(project_dir: str, zip_path: str) -> dict:
    """Put the cluster's shot plan and stills (studio_storyboard.zip) into the project's server folder, where
    the shot editor reads them. Files that are already the same are left alone (their thumbnails stay)."""
    import zlib
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise ValueError("The storyboard download is damaged.")
    stills = new = 0
    with z:
        meta = json.loads(z.read("studio_job.json") or b"{}") if "studio_job.json" in z.namelist() else {}
        if meta.get("project") and meta["project"] != os.path.basename(project_dir.rstrip("/\\")):
            raise ValueError(f"This storyboard is for a different project ({meta['project']}).")
        for info in z.infolist():
            n = info.filename
            if not n.startswith(("stills/", "plan/")) or n.endswith("/") or ".." in n:
                continue
            dest = os.path.join(server_dir(project_dir), n.replace("/", os.sep))
            stills += n.startswith("stills/")
            if os.path.isfile(dest) and os.path.getsize(dest) == info.file_size:
                with open(dest, "rb") as f:
                    if zlib.crc32(f.read()) == info.CRC:
                        continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with z.open(n) as src, open(dest + ".part", "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(dest + ".part", dest)
            new += n.startswith("stills/")
    return {"stills": stills, "new": new, "failed": meta.get("failed") or []}


def clips_ready(project_dir: str) -> dict:
    media = os.path.join(project_dir, "media")
    try:
        n = len(fm.load_scenes(os.path.join(project_dir, "script.txt")))
    except OSError:
        return {"scenes": 0, "ready": 0}
    ready = sum(1 for i in range(n) if scene_media(media, i))
    return {"scenes": n, "ready": ready}
