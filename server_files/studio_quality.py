"""
"Best quality" cluster pipeline (Studio Server, Visuals: Server, Quality: Best).

For every video, on the cluster's GPU, in this order (so each big model is
loaded once, not once per scene):

  1. Plan     Qwen3.5 reads the whole script and writes a "visual bible"
              (characters, places, era, palette), then turns each scene's
              narration into 1-3 cinematic shots (a picture prompt and a
              camera/motion prompt each) plus a sound-effects prompt.
  2. Stills   Qwen-Image 2512 draws a still for every shot (16:9).
  3. Motion   Wan 2.2 image-to-video 14B animates each still (5 s, 720p,
              full 20 steps - or 4 steps with the Lightning LoRAs if "faster").
  4. Enhance  SeedVR2 7B restores each clip at 1080p (or 4K), FILM makes it
              48 fps (1080p only - at 4K the PC smooths it).
  5. Sound    Stable Audio 3 makes an ambience/effects bed for each scene.

Everything is remembered in results/made_from.json, so a stopped job (time
limit) or an edited script only redoes what changed.
Only Python's standard library is used here.
"""
import os
import re
import json
import time
import hashlib
import zipfile

import studio_server_run as R
import enhance

HERE = os.path.dirname(os.path.abspath(__file__))

M = {   # model files (all fetched by download_models.sh)
    "llm": "qwen3.5_9b_bf16.safetensors",
    "img_unet": "qwen_image_2512_fp8_e4m3fn.safetensors",
    "img_clip": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
    "img_vae": "qwen_image_vae.safetensors",
    "img_lora": "Qwen-Image-2512-Lightning-4steps-V1.0-fp32.safetensors",
    "i2v_high": "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
    "i2v_low": "wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors",
    "i2v_lora_high": "wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors",
    "i2v_lora_low": "wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors",
    "wan_clip": "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
    "wan_vae": "wan_2.1_vae.safetensors",
    "sfx_ckpt": "stable_audio_3_medium.safetensors",
    "sfx_clip": "t5gemma_b_b_ul2.safetensors",
    "s2v_unet": "wan2.2_s2v_14B_fp8_scaled.safetensors",          # presenter: lip-synced talking head
    "s2v_audio": "wav2vec2_large_english_fp16.safetensors",
}
S2V_W, S2V_H, S2V_CHUNK = 832, 480, 77      # the presenter is made in pieces of 77 frames (4.8 s)
S2V_STEPS = {False: (20, 6.0), True: (10, 4.0)}   # (steps, cfg) at Full / Faster speed. No 4-step speed-up
                                            # LoRA here: it was tested and makes the lips vague.
S2V_MAX_CHUNKS = 14                         # about 67 s; longer scenes hold the last frame
PRESENTER_LOOK = ("Photorealistic medium shot of a friendly female science presenter in her mid thirties, dark "
                  "shoulder-length hair, navy blazer over a white top, standing in a modern TV studio with soft warm "
                  "key light and a softly blurred background of glowing screens, looking straight into the camera "
                  "with a warm natural smile, 50mm lens, shallow depth of field")
PRESENTER_MOTION = ("A presenter talks to the camera, natural head movement and small hand gestures, warm "
                    "expression, steady camera")
IMG_W, IMG_H = 1664, 928          # Qwen-Image's own 16:9 size
VID_W, VID_H, VID_FRAMES, VID_FPS = 1280, 720, 81, 16

QWEN_NEG = ("低分辨率，低画质，肢体畸形，手指畸形，画面过饱和，蜡像感，人脸无细节，过度光滑，画面具有AI感。构图混乱。文字模糊，扭曲, "
            "text, letters, words, writing, caption, subtitles, watermark, logo, signage, numbers")
WAN_NEG = ("色调艳丽，过曝，静态，细节模糊不清，字幕，风格，作品，画作，画面，静止，整体发灰，最差质量，低质量，JPEG压缩残留，丑陋的，"
           "残缺的，多余的手指，画得不好的手部，画得不好的脸部，畸形的，毁容的，形态畸形的肢体，手指融合，静止不动的画面，杂乱的背景，"
           "三条腿，背景人很多，倒着走, text, letters, writing, subtitles, watermark")

BIBLE_SYSTEM = """You are the production designer of a documentary-style video. Read the whole narration script and
write a short visual bible so every shot of the film looks consistent.
Return ONLY JSON, no other text, in exactly this shape:
{"setting": "...", "era": "...", "palette": "...", "lighting": "...",
 "characters": [{"name": "...", "look": "age, build, face, hair, clothing - concrete and visual"}],
 "places": [{"name": "...", "look": "concrete visual description"}],
 "recurring_objects": [{"name": "...", "look": "..."}],
 "subjects": [{"name": "...", "look": "..."}]}
"subjects" lists the distinct things, places or ideas the narration talks about, in script order (for a film
about solar power: the Sun in space, silicon crystal, electrons, an inverter, household appliances, the power
grid, a home battery, a house at night...): at most 16, each "look" at most 15 words. Keep the whole answer
short, so the film can show each subject when it's mentioned instead of repeating one.
Keep every description concrete and visual (what a camera would see). Never include any written words,
signs, captions or lettering. If the script has no people, use an empty list."""

SHOT_SYSTEM = """You are a film director and prompt writer for AI image and video models.
You get the film's visual bible, the visual style, the narration of ONE scene (with the scenes around it for
context) and how many shots this scene needs. Design that many shots that illustrate the narration
like a high-end documentary: vary the framing (establishing wide, medium, close-up detail), keep characters,
places and objects exactly as described in the bible, and make the shots flow in order.
For each shot write:
- "image": one dense paragraph (60-110 words) describing the still frame: subject, action, composition,
  camera angle and lens (e.g. 35mm wide, 85mm close-up), lighting, atmosphere, colours, materials, era details,
  in the given visual style. Describe what is SEEN, not the story. Never ask for text, signs, letters, captions,
  numbers or logos - describe objects that carry writing as blank or blurred.
- "motion": one or two sentences for the video model: what moves in the frame and the camera move
  (slow push-in, gentle pan left, handheld drift, static tripod, slow crane up...). Keep motion natural and subtle.
- "subject": 2-5 words naming the main thing in the shot (e.g. "inverter on garage wall").
VARIETY - this matters most: show what THIS scene's narration is about. If it mentions an inverter, show the
inverter; appliances, show appliances; night, show a home at night. When a scene has several shots, each shot
shows a DIFFERENT subject or a clearly different view (e.g. the appliance, then the hand switching it on, then
the house). You also get the subjects of the most recent shots and the ones already overused: do NOT repeat
them unless this narration is clearly about them again, and then change the angle, scale and setting.
Also write "sfx": one sentence describing the ambience / sound effects of this scene (no music, no voices),
e.g. "Creaking wooden hull and rigging in strong wind, waves slapping the bow, distant gulls".
Return ONLY JSON, no other text:
{"shots": [{"subject": "...", "image": "...", "motion": "..."}], "sfx": "..."}"""

# Extra rules when the film may mix in diagrams and stock footage (added to the user message)
MIX_DIAGRAM = """DIAGRAM: also add "diagram" to the JSON. If this scene's narration EXPLAINS how something works
(steps of a process, a cycle, light freeing electrons, layers of something) or gives a striking number, an
animated diagram explains it better than a picture: give
"diagram": {"type": "flow" | "cycle" | "particles" | "layers" | "stat", "labels": ["2-3 words", ...], "title": "",
"value": "", "text": ""}
 - flow: 2-5 steps in a row, e.g. labels ["Sunlight", "Solar panel", "Inverter", "Your home"]
 - cycle: 3-5 steps that repeat, e.g. ["Sunlight", "Electricity", "Battery", "Power at night"]
 - particles: light freeing electrons in a material, labels [light, material, result]
 - layers: a stack, top to bottom, e.g. ["Glass", "N-type silicon", "Junction", "P-type silicon"]
 - stat: one big number: "value": "10,000x", "text": "more solar energy reaches Earth than we use"
Labels are the ONLY place words may appear. Use a diagram whenever the narration describes steps, a cause
and effect or how something works inside; otherwise "diagram": null."""
MIX_STOCK = """STOCK: for each shot showing an everyday real-world object or place that real stock footage shows
better than AI (household appliances, an inverter on a wall, power lines, a fridge, a city street), add
"stock": "2-4 plain search words" (e.g. "solar inverter installation"); otherwise leave it out."""
DIAGRAM_TYPES = ("flow", "cycle", "particles", "layers", "stat")
MIN_SCENES_BETWEEN_DIAGRAMS = 2


def _h(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def _seed(*parts) -> int:
    return int(_h(*parts), 16) % (2 ** 48)


def _json_from(text: str):
    """The first JSON object in a model's answer (it may wrap it in ``` or add words)."""
    if not text:
        return None
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = text.replace("```json", "```")
    if "```" in text:
        parts = text.split("```")
        text = max(parts, key=lambda p: p.count("{"))
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        return json.loads(text[a:b + 1])
    except ValueError:
        # common slip: trailing commas
        try:
            return json.loads(re.sub(r",\s*([}\]])", r"\1", text[a:b + 1]))
        except ValueError:
            return None


# ------------------------------------------------------------------ graphs --

def llm_graph(system: str, prompt: str, seed: int, max_len: int = 1500) -> dict:
    return {
        "1": {"class_type": "CLIPLoader", "inputs": {"clip_name": M["llm"], "type": "stable_diffusion",
                                                     "device": "default"}},
        "2": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": system}},
        "3": {"class_type": "TextGenerate",
              "inputs": {"clip": ["1", 0], "prompt": prompt, "max_length": max_len,
                         "sampling_mode": "on", "sampling_mode.temperature": 0.6,
                         "sampling_mode.top_k": 40, "sampling_mode.top_p": 0.9,
                         "sampling_mode.min_p": 0.05, "sampling_mode.repetition_penalty": 1.05,
                         "sampling_mode.seed": seed, "thinking": False,
                         "use_default_template": True, "system_prompt": ["2", 0]}},
        "4": {"class_type": "PreviewAny", "inputs": {"source": ["3", 0]}},
    }


def image_graph(prompt: str, seed: int, fast: bool, prefix: str) -> dict:
    g = {
        "10": {"class_type": "UNETLoader", "inputs": {"unet_name": M["img_unet"], "weight_dtype": "default"}},
        "13": {"class_type": "CLIPLoader", "inputs": {"clip_name": M["img_clip"], "type": "qwen_image",
                                                      "device": "default"}},
        "14": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["13", 0], "text": prompt}},
        "15": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["13", 0], "text": QWEN_NEG}},
        "16": {"class_type": "EmptySD3LatentImage", "inputs": {"width": IMG_W, "height": IMG_H, "batch_size": 1}},
        "18": {"class_type": "VAELoader", "inputs": {"vae_name": M["img_vae"]}},
        "19": {"class_type": "VAEDecode", "inputs": {"samples": ["17", 0], "vae": ["18", 0]}},
        "20": {"class_type": "SaveImage", "inputs": {"images": ["19", 0], "filename_prefix": prefix}},
    }
    model = ["10", 0]
    if fast:
        g["11"] = {"class_type": "LoraLoaderModelOnly",
                   "inputs": {"model": model, "lora_name": M["img_lora"], "strength_model": 1.0}}
        model = ["11", 0]
    g["12"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model, "shift": 3.1}}
    g["17"] = {"class_type": "KSampler",
               "inputs": {"model": ["12", 0], "seed": seed, "steps": 4 if fast else 50,
                          "cfg": 1.0 if fast else 4.0, "sampler_name": "euler", "scheduler": "simple",
                          "positive": ["14", 0], "negative": ["15", 0], "latent_image": ["16", 0],
                          "denoise": 1.0}}
    return g


def i2v_graph(image_name: str, prompt: str, seed: int, fast: bool, prefix: str, save: str = "mp4") -> dict:
    steps, cfg = (4, 1.0) if fast else (20, 3.5)
    g = {
        "30": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "31": {"class_type": "UNETLoader", "inputs": {"unet_name": M["i2v_high"], "weight_dtype": "default"}},
        "32": {"class_type": "UNETLoader", "inputs": {"unet_name": M["i2v_low"], "weight_dtype": "default"}},
        "37": {"class_type": "CLIPLoader", "inputs": {"clip_name": M["wan_clip"], "type": "wan", "device": "default"}},
        "38": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["37", 0], "text": prompt}},
        "39": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["37", 0], "text": WAN_NEG}},
        "40": {"class_type": "VAELoader", "inputs": {"vae_name": M["wan_vae"]}},
        "41": {"class_type": "WanImageToVideo",
               "inputs": {"positive": ["38", 0], "negative": ["39", 0], "vae": ["40", 0],
                          "width": VID_W, "height": VID_H, "length": VID_FRAMES, "batch_size": 1,
                          "start_image": ["30", 0]}},
        "44": {"class_type": "VAEDecode", "inputs": {"samples": ["43", 0], "vae": ["40", 0]}},
    }
    hi, lo = ["31", 0], ["32", 0]
    if fast:
        g["33"] = {"class_type": "LoraLoaderModelOnly",
                   "inputs": {"model": hi, "lora_name": M["i2v_lora_high"], "strength_model": 1.0}}
        g["34"] = {"class_type": "LoraLoaderModelOnly",
                   "inputs": {"model": lo, "lora_name": M["i2v_lora_low"], "strength_model": 1.0}}
        hi, lo = ["33", 0], ["34", 0]
    g["35"] = {"class_type": "ModelSamplingSD3", "inputs": {"model": hi, "shift": 5.0}}
    g["36"] = {"class_type": "ModelSamplingSD3", "inputs": {"model": lo, "shift": 5.0}}
    common = {"steps": steps, "cfg": cfg, "sampler_name": "euler", "scheduler": "simple",
              "positive": ["41", 0], "negative": ["41", 1]}
    g["42"] = {"class_type": "KSamplerAdvanced",
               "inputs": dict(common, model=["35", 0], add_noise="enable", noise_seed=seed,
                              latent_image=["41", 2], start_at_step=0, end_at_step=steps // 2,
                              return_with_leftover_noise="enable")}
    g["43"] = {"class_type": "KSamplerAdvanced",
               "inputs": dict(common, model=["36", 0], add_noise="disable", noise_seed=0,
                              latent_image=["42", 0], start_at_step=steps // 2, end_at_step=10000,
                              return_with_leftover_noise="disable")}
    if save == "webm":
        g["46"] = {"class_type": "SaveWEBM", "inputs": {"images": ["44", 0], "filename_prefix": prefix,
                                                         "codec": "vp9", "fps": float(VID_FPS), "crf": 12.0}}
    else:
        g["45"] = {"class_type": "CreateVideo", "inputs": {"images": ["44", 0], "fps": float(VID_FPS)}}
        g["46"] = {"class_type": "SaveVideo",
                   "inputs": {"video": ["45", 0], "filename_prefix": prefix, "format": "mp4",
                              "format.codec": "h264", "format.codec.encoding": "re-encode",
                              "format.codec.encoding.crf": 12.0}}
    return g


def s2v_graph(image_name: str, audio_name: str, prompt: str, seed: int, chunks: int, prefix: str,
              fast: bool = False) -> dict:
    """Wan 2.2 S2V: the picture of a person speaks the audio (lip-synced), `chunks` x 77 frames.
    Same wiring as ComfyUI's video_wan2_2_14B_s2v template, with as many extend pieces as needed."""
    g = {
        "37": {"class_type": "UNETLoader", "inputs": {"unet_name": M["s2v_unet"], "weight_dtype": "default"}},
        "38": {"class_type": "CLIPLoader", "inputs": {"clip_name": M["wan_clip"], "type": "wan", "device": "default"}},
        "39": {"class_type": "VAELoader", "inputs": {"vae_name": M["wan_vae"]}},
        "57": {"class_type": "AudioEncoderLoader", "inputs": {"audio_encoder_name": M["s2v_audio"]}},
        "54": {"class_type": "ModelSamplingSD3", "inputs": {"shift": 8, "model": ["37", 0]}},
        "52": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "58": {"class_type": "LoadAudio", "inputs": {"audio": audio_name}},
        "56": {"class_type": "AudioEncoderEncode", "inputs": {"audio_encoder": ["57", 0], "audio": ["58", 0]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["38", 0]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": WAN_NEG, "clip": ["38", 0]}},
        "93": {"class_type": "WanSoundImageToVideo", "inputs": {
            "width": S2V_W, "height": S2V_H, "length": S2V_CHUNK, "batch_size": 1, "positive": ["6", 0],
            "negative": ["7", 0], "vae": ["39", 0], "audio_encoder_output": ["56", 0], "ref_image": ["52", 0]}},
    }

    steps, cfg = S2V_STEPS[bool(fast)]

    def sampler(src, k):
        return {"class_type": "KSampler", "inputs": {
            "seed": (seed + k) % (2 ** 48), "steps": steps, "cfg": cfg, "sampler_name": "uni_pc", "scheduler": "simple",
            "denoise": 1, "model": ["54", 0], "positive": [src, 0], "negative": [src, 1], "latent_image": [src, 2]}}

    g["3"] = sampler("93", 0)
    so_far = ["3", 0]
    for k in range(1, max(1, int(chunks))):
        g[f"x{k}"] = {"class_type": "WanSoundImageToVideoExtend", "inputs": {
            "length": S2V_CHUNK, "positive": ["6", 0], "negative": ["7", 0], "vae": ["39", 0],
            "video_latent": so_far, "audio_encoder_output": ["56", 0], "ref_image": ["52", 0]}}
        g[f"k{k}"] = sampler(f"x{k}", k)
        g[f"c{k}"] = {"class_type": "LatentConcat", "inputs": {"dim": "t", "samples1": so_far, "samples2": [f"k{k}", 0]}}
        so_far = [f"c{k}", 0]
    g.update({
        "94": {"class_type": "LatentCut", "inputs": {"dim": "t", "index": 0, "amount": 1, "samples": so_far}},
        "95": {"class_type": "LatentConcat", "inputs": {"dim": "t", "samples1": ["94", 0], "samples2": so_far}},
        "80": {"class_type": "VAEDecode", "inputs": {"samples": ["95", 0], "vae": ["39", 0]}},
        "96": {"class_type": "ImageFromBatch", "inputs": {"batch_index": 3, "length": 4096, "image": ["80", 0]}},
        "82": {"class_type": "CreateVideo", "inputs": {"fps": float(VID_FPS), "images": ["96", 0]}},
        "113": {"class_type": "SaveVideo", "inputs": {"filename_prefix": prefix, "format": "auto", "codec": "auto",
                                                      "video": ["82", 0]}},
    })
    return g


def _file_hash(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()[:16]


def _wav_seconds(path: str) -> float:
    import wave
    with wave.open(path, "rb") as w:
        return w.getnframes() / float(w.getframerate() or 1)


def sfx_graph(prompt: str, seconds: float, seed: int, prefix: str) -> dict:
    return {
        "50": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": M["sfx_ckpt"]}},
        "51": {"class_type": "CLIPLoader", "inputs": {"clip_name": M["sfx_clip"], "type": "stable_audio",
                                                      "device": "default"}},
        "52": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["51", 0], "text": prompt}},
        "53": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["51", 0], "text": ""}},
        "54": {"class_type": "EmptyLatentAudio", "inputs": {"seconds": round(seconds, 1), "batch_size": 1}},
        "55": {"class_type": "KSampler",
               "inputs": {"model": ["50", 0], "seed": seed, "steps": 8, "cfg": 1.0, "sampler_name": "lcm",
                          "scheduler": "simple", "positive": ["52", 0], "negative": ["53", 0],
                          "latent_image": ["54", 0], "denoise": 1.0}},
        "56": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["55", 0], "vae": ["50", 2]}},
        "57": {"class_type": "SaveAudio", "inputs": {"audio": ["56", 0], "filename_prefix": prefix}},
    }


# --------------------------------------------------------------- the run --

def _same_subject(a, b) -> bool:
    """Roughly the same shot subject ("sunlight particles on silicon" ~ "sunlight hitting silicon particles")."""
    wa = {w for w in re.findall(r"[a-z]+", str(a or "").lower()) if len(w) > 2}
    wb = {w for w in re.findall(r"[a-z]+", str(b or "").lower()) if len(w) > 2}
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= 0.6


def _tidy_diagram(d) -> dict | None:
    """A usable diagram spec from the planner's answer, or None."""
    if not isinstance(d, dict) or str(d.get("type", "")).lower() not in DIAGRAM_TYPES:
        return None
    out = {"type": str(d["type"]).lower(),
           "labels": [str(v).strip()[:30] for v in (d.get("labels") or []) if str(v).strip()][:6]}
    for k in ("title", "value", "text"):
        if str(d.get(k) or "").strip():
            out[k] = str(d[k]).strip()[:70]
    if out["type"] == "stat" and not out.get("value"):
        return None
    if out["type"] != "stat" and len(out["labels"]) < 2:
        return None
    return out


def _tidy_shot(x: dict, mix: dict, narration: str) -> dict:
    """An AI shot, or a stock shot if the film allows stock and the planner gave search words."""
    out = {"kind": "ai", "subject": str(x.get("subject") or "")[:80],
           "image": str(x.get("image") or ""), "motion": str(x.get("motion") or "")}
    q = str(x.get("stock") or x.get("stock_query") or "").strip()
    if mix.get("stock") and q:
        out.update(kind="stock", stock_query=q[:60])
    if not out["image"]:
        out["image"] = out["subject"] or narration
    if not out["motion"]:
        out["motion"] = "slow cinematic push-in, subtle natural motion"
    return out


def run(server, settings, results, timeout, log) -> int:
    t_all = time.time()
    scenes = settings["scenes"]
    fast = settings.get("speed") == "fast"
    style = settings.get("style_text") or ""
    target = (3840, 2160) if settings.get("resolution") == "4k" else (1920, 1080)
    want_sfx = bool(settings.get("sfx"))
    for d in ("plan", "stills", "raw"):
        os.makedirs(os.path.join(results, d), exist_ok=True)
    made_path = os.path.join(results, "made_from.json")
    try:
        with open(made_path, encoding="utf-8") as f:
            made = json.load(f)
    except (OSError, ValueError):
        made = {}

    def remember(key, value):
        made[key] = value
        with open(made_path, "w", encoding="utf-8") as f:
            json.dump(made, f, indent=1)

    def fresh(key, h, path):
        return made.get(key) == h and path and os.path.isfile(path)

    def find(folder, stem, exts):
        for e in exts:
            p = os.path.join(folder, stem + e)
            if os.path.isfile(p):
                return p
        return None

    total_shots = sum(int(s.get("shots") or 1) for s in scenes)
    units = len(scenes) + 1 + total_shots * 3 + (len(scenes) if want_sfx else 0)
    done_units = [0]

    def step(text):
        done_units[0] += 1
        log(f"Step {min(done_units[0], units)}/{units}: {text}")

    def doing(text):           # progress line for something that takes a while
        log(f"Step {min(done_units[0], units)}/{units}: {text}")

    # Every model file this needs, checked before anything starts
    need = {**llm_graph("", "", 0), **image_graph("", 0, fast, "x"), **i2v_graph("x", "", 0, fast, "x")}
    if want_sfx:
        need.update(sfx_graph("", 5, 0, "x"))
    missing = R.missing_models(server, need)
    if missing:
        log("ERROR: this ComfyUI is missing these model files:")
        for m in missing:
            log(f"    {m}")
        log("Run:  bash download_models.sh   (then start this job again)")
        return 2

    failed = []
    log(f"Best quality: {len(scenes)} scene(s), {total_shots} shot(s), "
        f"{'4-step' if fast else 'full 20-step'} Wan 2.2, {target[0]}x{target[1]}"
        f"{', sound effects' if want_sfx else ''}")

    # 1. Plan ---------------------------------------------------------------
    script = "\n\n".join(f"[Scene {s['index'] + 1}] {s['text']}" for s in scenes)
    bible_path = os.path.join(results, "plan", "bible.json")
    hb = _h(script[:20000], style)
    bible = None
    if fresh("bible", hb, bible_path):
        with open(bible_path, encoding="utf-8") as f:
            bible = json.load(f)
    else:
        for attempt in range(2):
            out, err = R.run_prompt(server, llm_graph(
                BIBLE_SYSTEM, f"Visual style of the film: {style or 'cinematic documentary'}\n\nScript:\n{script[:20000]}",
                _seed("bible", hb, attempt), max_len=3000), timeout)
            bible = _json_from(R.output_text(out) if out else "") or {}
            if bible:
                break
        if not bible:
            log(f"Note: the visual bible couldn't be written ({err or 'no JSON'}) - carrying on without it")
        with open(bible_path, "w", encoding="utf-8") as f:
            json.dump(bible, f, indent=1, ensure_ascii=False)
        remember("bible", hb)
    step("visual bible written")

    mix = settings.get("mix") or {}
    rules = "\n".join([MIX_DIAGRAM] * bool(mix.get("diagrams")) + [MIX_STOCK] * bool(mix.get("stock")))
    presenter = settings.get("presenter") or {}
    presenter_scenes = {int(x) for x in presenter.get("scenes") or []}
    recent = []                 # subjects of the latest shots, so the next scene shows something else
    last_diagram = -99          # scene of the latest diagram, to space them out
    plans = {}
    for k, s in enumerate(scenes):
        i, n = s["index"], int(s.get("shots") or 1)
        path = os.path.join(results, "plan", f"scene_{i:03d}.json")
        prev = scenes[k - 1]["text"] if k > 0 else ""
        nxt = scenes[k + 1]["text"] if k + 1 < len(scenes) else ""
        hp_v1 = _h(hb, s["text"], prev, nxt, n, style, json.dumps(bible, sort_keys=True))
        counts = {}
        for r_ in recent:
            counts[r_.lower()] = counts.get(r_.lower(), 0) + 1
        overused = [r_ for r_, c in counts.items() if c >= 2]
        diagram_ok = bool(mix.get("diagrams")) and k - last_diagram > MIN_SCENES_BETWEEN_DIAGRAMS
        hp = _h(hp_v1, "plan-v3", rules, recent[-10:], overused, diagram_ok) if mix else hp_v1
        plan = None
        override = (settings.get("plan_overrides") or {}).get(str(i))
        if not override and i in presenter_scenes:      # the presenter speaks this whole scene to camera
            override = {"shots": [{"kind": "presenter", "subject": "presenter", "image": "", "motion": ""}],
                        "sfx": "quiet studio room tone"}
        if fresh(f"plan/{i}", hp_v1, path):     # planned by an earlier version: keep it, don't redo the film
            hp = hp_v1
        if override and isinstance(override.get("shots"), list) and override["shots"]:
            # Edited in Studio's shot editor: use it as it is (only changed shots get remade)
            plan = {"shots": [dict(x, kind=str(x.get("kind") or "ai")) for x in override["shots"]],
                    "sfx": str(override.get("sfx") or "quiet natural ambience")}
            with open(path, "w", encoding="utf-8") as f:
                json.dump(plan, f, indent=1, ensure_ascii=False)
            remember(f"plan/{i}", _h(hp, "edited", json.dumps(plan, sort_keys=True)))
        elif fresh(f"plan/{i}", hp, path):
            with open(path, encoding="utf-8") as f:
                plan = json.load(f)
        else:
            user = (f"Visual bible:\n{json.dumps(bible, ensure_ascii=False)}\n\n"
                    f"Visual style: {style or 'cinematic documentary, photorealistic'}\n\n"
                    f"Previous scene: {prev or '(start of film)'}\nTHIS SCENE: {s['text']}\n"
                    f"Next scene: {nxt or '(end of film)'}\n\n"
                    f"Subjects of the most recent shots (don't repeat them): {'; '.join(recent[-10:]) or '(none yet)'}\n"
                    f"Already overused, avoid: {'; '.join(overused) or '(none)'}\n\n"
                    f"{rules if diagram_ok else rules.replace(MIX_DIAGRAM, '')}\n\nNumber of shots: {n}")
            banned = overused + recent[-4:]
            feedback = ""
            for attempt in range(3):
                out, err = R.run_prompt(server, llm_graph(SHOT_SYSTEM, user + feedback, _seed("plan", hp, attempt)),
                                        timeout)
                plan = _json_from(R.output_text(out) if out else "")
                if not (plan and isinstance(plan.get("shots"), list) and plan["shots"]):
                    continue
                # The model tends to ignore "don't repeat": check, and ask again once or twice
                repeats = [str(x.get("subject")) for x in plan["shots"] if isinstance(x, dict)
                           and any(_same_subject(x.get("subject"), b_) for b_ in banned)]
                if not mix or not repeats or attempt == 2:
                    break
                feedback = (f"\n\nYOUR LAST ANSWER REPEATED: {'; '.join(repeats)}. The film has already shown that. "
                            f"Pick different subjects from this scene's narration"
                            f"{' - or, since it explains how something works, add a diagram' if diagram_ok else ''}.")
            if not plan or not plan.get("shots"):
                log(f"Scene {i}: the prompt writer didn't answer clearly - using the narration as the prompt")
                plan = {"shots": [{"image": s["text"], "motion": "slow cinematic push-in, subtle natural motion"}],
                        "sfx": "quiet natural ambience"}
            shots = [x for x in plan["shots"] if isinstance(x, dict) and x.get("image")][:n] or \
                [{"image": s["text"], "motion": "slow cinematic push-in"}]
            while len(shots) < n:
                shots.append(dict(shots[-1], motion=(shots[-1].get("motion", "") + ", different angle").strip(", ")))
            diagram = _tidy_diagram(plan.get("diagram")) if diagram_ok else None
            plan = {"shots": [_tidy_shot(x, mix, s["text"]) for x in shots],
                    "sfx": str(plan.get("sfx") or "quiet natural ambience")}
            if all(x["kind"] == "stock" for x in plan["shots"]):      # stock search can fail: keep one AI shot
                plan["shots"][0].update(kind="ai")
                plan["shots"][0].pop("stock_query", None)
            if diagram:          # the diagram takes the last shot, or joins a one-shot scene
                d_shot = {"kind": "diagram", "subject": f"{diagram['type']} diagram", "image": "", "motion": "",
                          "diagram": diagram}
                if len(plan["shots"]) > 1:
                    plan["shots"][-1] = d_shot
                else:
                    plan["shots"].append(d_shot)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(plan, f, indent=1, ensure_ascii=False)
            remember(f"plan/{i}", hp)
        plans[i] = plan
        recent += [str(x.get("subject") or x.get("image", "")[:60]) for x in plan["shots"]
                   if x.get("kind") not in ("diagram", "presenter")]
        if any(x.get("kind") == "diagram" for x in plan["shots"]):
            last_diagram = k
        kinds = [x.get("kind", "ai") for x in plan["shots"]]
        extra = "" if set(kinds) <= {"ai"} else " - " + ", ".join(kinds)
        step(f"scene {i + 1} planned ({len(plan['shots'])} shot(s){extra})")

    if settings.get("plan_only"):        # tests: just the shot plan
        log(f"Plan only: {sum(len(p['shots']) for p in plans.values())} shot(s) planned")
        return 0

    if any(x.get("kind") == "presenter" for pl in plans.values() for x in pl["shots"]):
        missing = R.missing_models(server, s2v_graph("x", "x", "", 0, 1, "x"))
        if missing:
            log("ERROR: the presenter needs these model files, which this ComfyUI doesn't have:")
            for m in missing:
                log(f"    {m}")
            log("Run:  bash download_models.sh   (then start this job again)")
            return 2

    # 2. Stills --------------------------------------------------------------
    stills = {}
    for s in scenes:
        i = s["index"]
        for j, shot in enumerate(plans[i]["shots"]):
            stem = f"scene_{i:03d}_s{j}"
            if shot.get("kind") == "presenter":
                # One portrait for the whole film: your own picture if the job has one, else drawn once
                path = find(HERE, "presenter_ref", (".png", ".jpg", ".jpeg", ".webp"))
                if path:
                    hs = _h("own portrait", _file_hash(path))
                else:
                    look = str(presenter.get("prompt") or "").strip() or PRESENTER_LOOK
                    hs = _h(look, fast, M["img_unet"], int(presenter.get("take") or 0))
                    path = find(os.path.join(results, "stills"), "presenter", (".png", ".jpg", ".webp"))
                    if not fresh("still/presenter", hs, path):
                        doing("drawing the presenter")
                        out, err = R.run_prompt(server, image_graph(look, _seed("img", hs), fast, "studio_q/presenter"),
                                                timeout)
                        path = R.fetch_output(server, out, os.path.join(results, "stills", "presenter"),
                                              (".png", ".jpg", ".webp")) if out else None
                        if not path:
                            log(f"Scene {i}: the presenter's picture FAILED - {err or 'no image saved'}")
                            failed.append(i)
                            step(f"scene {i + 1}: presenter picture failed")
                            continue
                        remember("still/presenter", hs)
                stills[stem] = (path, hs)
                step(f"scene {i + 1}: presenter picture ready")
                continue
            if shot.get("kind", "ai") != "ai":
                step(f"scene {i + 1} shot {j + 1}: {shot['kind']} - made on your PC")
                continue
            prompt = f"{shot['image'].strip()} {('Style: ' + style) if style else ''}".strip()
            # A re-roll ("take") from the shot editor makes a new still; take 0 keeps the old hash
            hs = _h(prompt, fast, M["img_unet"], shot["take"]) if shot.get("take") else _h(prompt, fast, M["img_unet"])
            path = find(os.path.join(results, "stills"), stem, (".png", ".jpg", ".webp"))
            if not fresh(f"still/{stem}", hs, path):
                doing(f"drawing scene {i + 1} shot {j + 1}")
                out, err = R.run_prompt(server, image_graph(prompt, _seed("img", hs), fast, f"studio_q/{stem}"), timeout)
                path = R.fetch_output(server, out, os.path.join(results, "stills", stem), (".png", ".jpg", ".webp")) \
                    if out else None
                if not path:
                    log(f"Scene {i} shot {j + 1}: still FAILED - {err or 'no image saved'}")
                    failed.append(i)
                    step(f"scene {i + 1} shot {j + 1} still failed")
                    continue
                remember(f"still/{stem}", hs)
            stills[stem] = (path, hs)
            step(f"scene {i + 1} shot {j + 1}: still drawn")

    # 3. Motion ----------------------------------------------------------------
    raws = {}
    for s in scenes:
        i = s["index"]
        for j, shot in enumerate(plans[i]["shots"]):
            stem = f"scene_{i:03d}_s{j}"
            if stem not in stills:
                step(f"scene {i + 1} shot {j + 1}: " +
                     ("made on your PC" if shot.get("kind", "ai") != "ai" else "skipped (no still)"))
                continue
            still, hs = stills[stem]
            if shot.get("kind") == "presenter":
                audio = os.path.join(HERE, "audio", f"scene_{i:03d}.wav")
                if not os.path.isfile(audio):
                    log(f"Scene {i}: the presenter has no narration to speak (audio/scene_{i:03d}.wav is missing)")
                    failed.append(i)
                    step(f"scene {i + 1}: presenter skipped")
                    continue
                secs = _wav_seconds(audio)
                chunks = max(1, min(S2V_MAX_CHUNKS, -(-int(secs * VID_FPS + 1) // S2V_CHUNK)))
                hv = _h(hs, _file_hash(audio), "s2v", M["s2v_unet"], S2V_W, S2V_H, chunks, S2V_STEPS[bool(fast)],
                        int(shot.get("take") or 0))
                path = find(os.path.join(results, "raw"), stem, R.VIDEO_EXTS)
                if not fresh(f"raw/{stem}", hv, path):
                    doing(f"presenter speaking scene {i + 1} ({secs:.0f} s of narration, {chunks} piece(s))")
                    t0 = time.time()
                    path, err = None, None
                    try:
                        out, err = R.run_prompt(server, s2v_graph(R.upload(server, still), R.upload(server, audio),
                                                                  PRESENTER_MOTION, _seed("s2v", hv), chunks,
                                                                  f"studio_q/{stem}", fast),
                                                max(timeout, chunks * 45 * 60))   # long scenes take hours
                        if out:
                            path = R.fetch_output(server, out, os.path.join(results, "raw", stem), R.VIDEO_EXTS)
                    except Exception as e:  # noqa: BLE001
                        err = str(e)
                    if not path:
                        log(f"Scene {i}: the presenter FAILED - {err or 'no video saved'}")
                        failed.append(i)
                        step(f"scene {i + 1}: presenter failed")
                        continue
                    remember(f"raw/{stem}", hv)
                    log(f"Scene {i}: presenter made in {time.time() - t0:.0f} s")
                raws[stem] = (path, hv)
                step(f"scene {i + 1}: presenter speaking")
                continue
            motion = f"{shot.get('motion', '')} {shot['image'][:400]}".strip()
            hv = _h(hs, motion, fast, M["i2v_high"])
            path = find(os.path.join(results, "raw"), stem, R.VIDEO_EXTS)
            if not fresh(f"raw/{stem}", hv, path):
                doing(f"animating scene {i + 1} shot {j + 1}")
                t0 = time.time()
                try:
                    name = R.upload(server, still)
                except Exception as e:  # noqa: BLE001
                    name, err = None, str(e)
                path = None
                if name:
                    for save in ("mp4", "webm"):
                        out, err = R.run_prompt(server, i2v_graph(name, motion, _seed("vid", hv), fast,
                                                                  f"studio_q/{stem}", save), timeout)
                        if out:
                            path = R.fetch_output(server, out, os.path.join(results, "raw", stem), R.VIDEO_EXTS)
                            break
                        if save == "mp4" and not any(k in (err or "") for k in ("SaveVideo", "CreateVideo", "format")):
                            break
                if not path:
                    log(f"Scene {i} shot {j + 1}: animation FAILED - {err or 'no video saved'}")
                    failed.append(i)
                    step(f"scene {i + 1} shot {j + 1} animation failed")
                    continue
                remember(f"raw/{stem}", hv)
                log(f"Scene {i} shot {j + 1}: animated in {time.time() - t0:.0f} s")
            raws[stem] = (path, hv)
            step(f"scene {i + 1} shot {j + 1}: animated")

    # 4. Enhance ---------------------------------------------------------------
    enhance.TARGET = target
    info = {}
    for node in enhance.ENHANCE_NODES:
        try:
            info.update(R.get_json(f"{server}/object_info/{node}"))
        except Exception:
            pass
    have = enhance.installed_from(info)
    unets = enhance._options(info, "UNETLoader", "unet_name")
    big = next((m for m in ("seedvr2_7b_fp16.safetensors", "seedvr2_7b_sharp_fp16.safetensors",
                            "seedvr2_7b_fp8_e4m3fn.safetensors") if m in unets), None)
    if big:
        have["seedvr2"] = big
    p = enhance.plan_from(have, settings.get("upscale", "best"), bool(settings.get("smooth", True)))
    if target[0] > 1920:
        p["film"] = None        # at 4K the frames are too big to triple here; the PC smooths them
    for n_ in p.get("notes", []):
        log(f"Note: {n_}")
    ek = enhance.key_for(p)
    pc_shots = sum(1 for pl in plans.values() for x in pl["shots"]
                   if x.get("kind", "ai") not in ("ai", "presenter"))
    for _ in range(pc_shots):
        step("diagram/stock shot: nothing to upscale")
    for stem, (raw, hv) in sorted(raws.items()):
        final = find(results, stem, R.VIDEO_EXTS)
        he = _h(hv, ek)
        if fresh(f"final/{stem}", he, final):
            step(f"{stem.replace('scene_', 'scene ')}: already enhanced")
            continue
        for f_ in os.listdir(results):
            if f_.startswith(stem + ".") and os.path.isfile(os.path.join(results, f_)):
                os.remove(os.path.join(results, f_))
        made_ok = None
        if p["upscale"] != "off" or p.get("film"):
            sc, sh = stem[len("scene_"):].split("_s")
            doing(f"upscaling scene {int(sc) + 1} shot {int(sh) + 1}")
            t0 = time.time()
            try:
                name = R.upload(server, raw)
                for save in ("mp4", "webm"):
                    out, err = R.run_prompt(server, enhance.build_graph(name, p, (0, 0), float(VID_FPS), save=save),
                                            timeout)
                    if out:
                        made_ok = R.fetch_output(server, out, os.path.join(results, stem), R.VIDEO_EXTS)
                        break
                    if save == "mp4" and not any(k in (err or "") for k in ("SaveVideo", "CreateVideo", "format")):
                        break
            except Exception as e:  # noqa: BLE001
                err = str(e)
            if made_ok:
                log(f"{stem}: enhanced in {time.time() - t0:.0f} s")
            else:
                log(f"{stem}: enhancing failed ({err}) - keeping the original clip")
        if not made_ok:
            import shutil
            shutil.copy2(raw, os.path.join(results, stem + os.path.splitext(raw)[1]))
            he = _h(hv, "none")
        remember(f"final/{stem}", he)
        step(f"{stem}: enhanced")

    # 5. Sound -----------------------------------------------------------------
    if want_sfx:
        for s in scenes:
            i = s["index"]
            stem = f"scene_{i:03d}_sfx"
            secs = min(120.0, max(4.0, float(s.get("seconds") or 8) + 1.5))
            prompt = f"{str(plans[i].get('sfx', '')).strip().rstrip('.')}. No music, no voices. Length: {int(round(secs))} seconds"
            hs = _h(prompt, secs, M["sfx_ckpt"])
            path = find(results, stem, (".flac", ".wav", ".mp3", ".opus"))
            if not fresh(f"sfx/{stem}", hs, path):
                out, err = R.run_prompt(server, sfx_graph(prompt, secs, _seed("sfx", hs), f"studio_q/{stem}"), timeout)
                path = R.fetch_output(server, out, os.path.join(results, stem), (".flac", ".wav", ".mp3", ".opus")) \
                    if out else None
                if not path:
                    log(f"Scene {i}: sound effects failed ({err or 'no audio'}) - the scene just has no effects")
                    step(f"scene {i + 1} sound skipped")
                    continue
                remember(f"sfx/{stem}", hs)
            step(f"scene {i + 1}: sound effects made")

    # Pack -----------------------------------------------------------------------
    prompts = {f"scene_{i:03d}": plans[i] for i in plans}
    with open(os.path.join(results, "plan", "prompts.json"), "w", encoding="utf-8") as f:
        json.dump({"bible": bible, "scenes": prompts}, f, indent=1, ensure_ascii=False)
    zpath = os.path.join(HERE, "studio_results.zip")
    with zipfile.ZipFile(zpath + ".part", "w", zipfile.ZIP_STORED) as z:
        for f_ in sorted(os.listdir(results)):
            full = os.path.join(results, f_)
            if os.path.isfile(full) and re.match(r"scene_\d{3}_(s\d|sfx)\.", f_):
                z.write(full, f_)
        for sub in ("stills", "plan"):
            for f_ in sorted(os.listdir(os.path.join(results, sub))):
                z.write(os.path.join(results, sub, f_), f"{sub}/{f_}")
        if os.path.isfile(os.path.join(results, "run_log.txt")):
            z.write(os.path.join(results, "run_log.txt"), "run_log.txt")
        z.writestr("studio_job.json", json.dumps({"project": settings.get("project"),
                                                   "pack_id": settings.get("pack_id"), "mode": "quality",
                                                   "failed": sorted(set(failed))}))
    os.replace(zpath + ".part", zpath)
    log(f"Done in {(time.time() - t_all) / 60:.1f} min. "
        f"{len(raws)} of {total_shots - pc_shots} AI shot(s) made{', some failed' if failed else ''}"
        f"{f' ({pc_shots} diagram/stock shot(s) are made on your PC)' if pc_shots else ''}.")
    log(f"Download this file with WinSCP:  {zpath}")
    return 0 if not failed else 3
