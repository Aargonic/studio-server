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
              With "takes" 2 or 3 every shot is animated that many times and
              Qwen3.5 compares frames of the takes and keeps the best one.
  4. Enhance  SeedVR2 7B restores each clip at 1080p (or 4K), FILM makes it
              48 fps (1080p only - at 4K the PC smooths it).
  5. Sound    Stable Audio 3 makes an ambience/effects bed for each scene.

"Storyboard first" (the job is started with STUDIO_STOP=stills) stops after step 2
and packs the stills as studio_storyboard.zip; Studio shows them, and the job is
sent again to redraw changed stills or to carry on with steps 3-5.

Everything is remembered in results/made/, so a stopped job (time limit) or an
edited script only redoes what changed. Several GPUs can work on one video at
once (one Slurm job each): see studio_team.py. The plan is written by one of
them; stills, motion, upscaling and sound are shared out piece by piece.
Only Python's standard library is used here.
"""
import os
import re
import json
import time
import hashlib
import zipfile

import studio_server_run as R
import studio_team as T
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


# Steady shots (settings["steady"]): the video model warps most when it has to move the camera - fine
# repeated detail (rows of panels, roof tiles, windows) slides and regrows. So the camera is held still here
# and only the things in the picture move; the PC adds the push-in or pan afterwards as an exact crop.
#   "lock" - still camera.   "loop" - still camera, and the clip must also END on the picture it started
#   from (first-and-last-frame), so it cannot drift further and further away from the still.
STEADY_MODES = ("lock", "loop")
STEADY_CAMERA = ("Static camera, locked-off tripod shot. The camera does not move at all: no zoom, no pan, no tilt, "
                 "no push-in, no drift. The framing stays exactly the same and every object keeps its exact shape "
                 "and place for the whole shot.")
STEADY_NEG = "镜头移动，镜头推进，镜头拉远，变焦，摇镜头，画面抖动，物体变形，"       # camera moves, zoom, shake, warping
_CAMERA_WORDS = re.compile(r"\b(camera|pans?|panning|tilts?|tilting|push(es|ing)?[- ]?(in|forward)|pull(s|ing)?[- ]?back|"
                           r"zoom(s|ing)?|crane|dolly|aerial|tracking|handheld|tripod|orbit(s|ing)?|framing|focus)\b"
                           r"|^(revealing|following|keeping|maintaining|creating|showing)\b", re.I)


def steady_motion(motion: str) -> str:
    """What moves IN the picture, with the planner's camera move taken out:
    "Slow crane up revealing more panels while the sun slowly crests the horizon" -> "the sun slowly crests the horizon"."""
    parts = re.split(r"[.;,]|\bwhile\b|\bas\b(?! if)", str(motion or ""))
    parts = [re.sub(r"^(and|with)\s+", "", p.strip(), flags=re.I) for p in parts]
    keep = [p for p in parts if len(p.split()) >= 2 and not _CAMERA_WORDS.search(p)]
    return ", ".join(keep)[:300] or "light, air and small details move gently and naturally"


def i2v_graph(image_name: str, prompt: str, seed: int, fast: bool, prefix: str, save: str = "mp4",
              steady: str = "") -> dict:
    steps, cfg = (4, 1.0) if fast else (20, 3.5)
    g = {
        "30": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "31": {"class_type": "UNETLoader", "inputs": {"unet_name": M["i2v_high"], "weight_dtype": "default"}},
        "32": {"class_type": "UNETLoader", "inputs": {"unet_name": M["i2v_low"], "weight_dtype": "default"}},
        "37": {"class_type": "CLIPLoader", "inputs": {"clip_name": M["wan_clip"], "type": "wan", "device": "default"}},
        "38": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["37", 0], "text": prompt}},
        "39": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["37", 0],
                                                          "text": (STEADY_NEG if steady else "") + WAN_NEG}},
        "40": {"class_type": "VAELoader", "inputs": {"vae_name": M["wan_vae"]}},
        "41": {"class_type": "WanImageToVideo",
               "inputs": {"positive": ["38", 0], "negative": ["39", 0], "vae": ["40", 0],
                          "width": VID_W, "height": VID_H, "length": VID_FRAMES, "batch_size": 1,
                          "start_image": ["30", 0]}},
        "44": {"class_type": "VAEDecode", "inputs": {"samples": ["43", 0], "vae": ["40", 0]}},
    }
    if steady == "loop":         # the same picture at both ends
        g["41"] = {"class_type": "WanFirstLastFrameToVideo",
                   "inputs": dict(g["41"]["inputs"], end_image=["30", 0])}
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


JUDGE_VERSION = "judge-v2"
JUDGE_FRAMES = (6, 28, 52, 76)          # of a clip's 81 frames
# Marking each take on its own was tried first: the model gave nearly every clip full marks. Asked to
# compare two takes it has to choose, and each pair is asked twice with the order swapped, so a take only
# wins when the model prefers it both ways round (otherwise the earlier take stays).
JUDGE_SYSTEM = """You are a strict quality checker for AI-generated video. You get 8 frames: frames 1-4 are from
clip A and frames 5-8 are from clip B, each in time order. Both clips were animated from the same starting
picture, so they look alike; your job is to find which one came out better. Compare them for the typical
faults of AI video:
- faces that melt, smear or change; wrong eyes or teeth
- hands and bodies: wrong number of fingers, fused or extra limbs
- objects that bend, melt, merge into each other, appear, vanish or change shape between frames
- the scene or subject losing its identity; smearing, heavy blur, flicker, a picture that falls apart
- motion that is frozen (all four frames the same) or wild
Prefer the clip that stays solid and detailed while clearly moving. Answer "same" only if you truly cannot
see a difference. Return ONLY JSON, no other text:
{"a_faults": "a few words", "b_faults": "a few words", "better": "A" or "B" or "same"}"""


def judge_graph(video_a: str, video_b: str, wanted: str, seed: int) -> dict:
    """The planner model (it can see) compares two takes from 4 frames of each."""
    g = {
        "1": {"class_type": "LoadVideo", "inputs": {"file": video_a}},
        "2": {"class_type": "GetVideoComponents", "inputs": {"video": ["1", 0]}},
        "3": {"class_type": "LoadVideo", "inputs": {"file": video_b}},
        "4": {"class_type": "GetVideoComponents", "inputs": {"video": ["3", 0]}},
        "20": {"class_type": "CLIPLoader", "inputs": {"clip_name": M["llm"], "type": "stable_diffusion",
                                                      "device": "default"}},
        "21": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": JUDGE_SYSTEM}},
    }
    frames = None
    for src in ("2", "4"):
        for k in JUDGE_FRAMES:
            n = f"f{src}_{k}"
            g[n] = {"class_type": "ImageFromBatch", "inputs": {"image": [src, 0], "batch_index": k, "length": 1}}
            if frames is None:
                frames = [n, 0]
            else:
                g["b" + n] = {"class_type": "ImageBatch", "inputs": {"image1": frames, "image2": [n, 0]}}
                frames = ["b" + n, 0]
    g["10"] = {"class_type": "ImageScale", "inputs": {"image": frames, "upscale_method": "area", "width": 768,
                                                      "height": 432, "crop": "disabled"}}
    g["22"] = {"class_type": "TextGenerate",
               "inputs": {"clip": ["20", 0], "image": ["10", 0], "max_length": 200,
                          "prompt": f"Both clips should show: {str(wanted).strip()[:300]}\n"
                                    f"Which clip is better, A (frames 1-4) or B (frames 5-8)?",
                          "sampling_mode": "on", "sampling_mode.temperature": 0.2,
                          "sampling_mode.top_k": 40, "sampling_mode.top_p": 0.9,
                          "sampling_mode.min_p": 0.05, "sampling_mode.repetition_penalty": 1.0,
                          "sampling_mode.seed": seed, "thinking": False,
                          "use_default_template": True, "system_prompt": ["21", 0]}}
    g["23"] = {"class_type": "PreviewAny", "inputs": {"source": ["22", 0]}}
    return g


def _judge_answer(data) -> dict | None:
    """The judge's answer as {"better": "A" | "B" | "same", "a": faults, "b": faults}; None if unusable."""
    if not isinstance(data, dict):
        return None
    better = str(data.get("better") or "").strip().upper()[:4]
    better = "A" if better == "A" else "B" if better == "B" else "same" if better.startswith("SAME") else None
    if not better:
        return None
    return {"better": better, "a": str(data.get("a_faults") or "")[:100], "b": str(data.get("b_faults") or "")[:100]}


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


# Rough seconds per piece on a 24 GB GPU (Faster, Full), used for the time estimate until this run has
# measured its own. "s2v" is per 5-second piece of presenter speech.
EST = {"still": (45, 240), "raw": (600, 2700), "final": (600, 600), "sfx": (60, 60), "s2v": (600, 1260),
       "pick": (90, 90)}
IMG_EXTS = (".png", ".jpg", ".webp")
SFX_EXTS = (".flac", ".wav", ".mp3", ".opus")


def run(server, settings, results, timeout, log, team=None, made=None) -> int:
    team = team or T.Team(results, log)
    made = made or T.Made(results)
    if not team.start():
        log(f"All {team.size} GPU place(s) for this video are taken - this job has nothing to do.")
        team.stop()
        return 0
    try:
        return _run(server, settings, results, timeout, log, team, made)
    finally:
        team.stop()


def _run(server, settings, results, timeout, log, team, made) -> int:
    t_all = time.time()
    scenes = settings["scenes"]
    fast = settings.get("speed") == "fast"
    style = settings.get("style_text") or ""
    target = (3840, 2160) if settings.get("resolution") == "4k" else (1920, 1080)
    want_sfx = bool(settings.get("sfx"))
    try:
        takes = max(1, min(3, int(settings.get("takes") or 1)))      # times each AI shot is animated
    except (TypeError, ValueError):
        takes = 1
    only_stills = (os.environ.get("STUDIO_STOP") or "").strip() == "stills"     # storyboard first
    steady = settings.get("steady") if settings.get("steady") in STEADY_MODES else ""
    takes_dir = os.path.join(results, "raw", "takes")
    for d in ("plan", "stills", "raw", os.path.join("raw", "takes")):
        os.makedirs(os.path.join(results, d), exist_ok=True)
    told = {"judge": False}

    def extra_keys(stem, shot):
        """The steps of a shot's extra takes and of choosing between them."""
        if takes < 2 or shot.get("kind", "ai") != "ai":
            return []
        return [f"take/{stem}/{t}" for t in range(1, takes)] + [f"pick/{stem}"]

    def remember(key, value):
        made.set(key, value)

    def fresh(key, h, path):
        return bool(path) and os.path.isfile(path) and made.get(key) == h

    def find(folder, stem, exts):
        for e in exts:
            p = os.path.join(folder, stem + e)
            if os.path.isfile(p):
                return p
        return None

    total_shots = sum(int(s.get("shots") or 1) for s in scenes)
    units = [len(scenes) + 1 + total_shots] if only_stills else \
        [len(scenes) + 1 + total_shots * (3 + (takes if takes > 1 else 0)) + (len(scenes) if want_sfx else 0)]
    expected = []       # (step, stage, size) for every piece of work, known once the shots are planned

    def left():
        """Seconds of GPU work still to do (for one GPU), or None before the plan exists."""
        if not expected:
            return None
        avg = {st: team.average(st, EST[st][0 if fast else 1]) for st in EST}
        return sum(avg[st] * size for key, st, size in expected if size and not team.stepped(key))

    def progress(text=""):
        team.report(units[0], left(), text)

    def step(key, text=None):
        """A piece is finished (or skipped). Counted once for the whole team, whoever reports it."""
        if only_stills and key.split("/")[0] not in ("bible", "plan", "still"):
            return                      # a storyboard run counts (and makes) only the plan and the stills
        new, n = team.step(key)
        if new and text:
            log(f"Step {min(n, units[0])}/{units[0]}: {text}")
            progress(text)

    def doing(text):           # progress line for something that takes a while
        log(f"Step {min(team.done(), units[0])}/{units[0]}: {text}")
        progress(text)

    def mine(key, have):
        """Whose piece is this? 'done' (already made), 'failed', 'busy' (another GPU is on it) or 'mine'."""
        if have():
            return "done"
        if team.is_failed(key):
            return "failed"
        if not team.claim(key):
            return "busy"
        if have():                 # finished by another GPU just before we claimed it
            team.release(key)
            return "done"
        return "mine"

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

    log(f"Best quality: {len(scenes)} scene(s), {total_shots} shot(s), "
        f"{'4-step' if fast else 'full 20-step'} Wan 2.2, {target[0]}x{target[1]}"
        f"{', sound effects' if want_sfx else ''}"
        f"{f', {takes} takes per shot (the best is kept)' if takes > 1 else ''}"
        f"{' - STORYBOARD FIRST: only the pictures are drawn now' if only_stills else ''}"
        f"{f' - sharing the work between up to {team.size} GPUs (this is {team.me})' if team.size > 1 else ''}")
    progress("starting")

    # 1. Plan ---------------------------------------------------------------
    # One GPU writes the plan; the others wait here, then read the same plan from the shared folder.
    team.wait_turn("plan", "Waiting while another GPU plans the shots")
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
    step("bible", "visual bible written")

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
        step(f"plan/{i}", f"scene {i + 1} planned ({len(plan['shots'])} shot(s){extra})")

    team.release("plan")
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

    # Every piece of work there is, for the progress count and the time estimate
    def _chunks(i):
        audio = os.path.join(HERE, "audio", f"scene_{i:03d}.wav")
        secs = _wav_seconds(audio) if os.path.isfile(audio) else 8.0
        return secs, max(1, min(S2V_MAX_CHUNKS, -(-int(secs * VID_FPS + 1) // S2V_CHUNK)))

    expected.append(("bible", "still", 0))
    for s in scenes:
        i = s["index"]
        expected.append((f"plan/{i}", "still", 0))
        for j, shot in enumerate(plans[i]["shots"]):
            stem = f"scene_{i:03d}_s{j}"
            kind = shot.get("kind", "ai")
            if kind == "presenter":
                n_ = _chunks(i)[1]
                sizes = (("still", 0.3), ("s2v", n_), ("final", n_ * S2V_CHUNK / float(VID_FRAMES)))
            elif kind == "ai":
                sizes = (("still", 1), ("raw", 1), ("final", 1))
            else:
                sizes = (("still", 0), ("raw", 0), ("final", 0))
            for part, (stage, size) in zip(("still", "raw", "final"), sizes):
                expected.append((f"{part}/{stem}", stage, size))
            for k_ in extra_keys(stem, shot):
                expected.append((k_, "pick" if k_.startswith("pick/") else "raw", 1))
        if want_sfx:
            expected.append((f"sfx/scene_{i:03d}_sfx", "sfx", 1))
    if only_stills:
        expected[:] = [e for e in expected if e[0].split("/")[0] in ("bible", "plan", "still")]
    units[0] = len(expected)
    progress("shots planned")

    # How clips get upscaled (decided once, from what this ComfyUI has)
    enhance.TARGET = target
    info = {}
    for node in enhance.ENHANCE_NODES:
        try:
            info.update(R.get_json(f"{server}/object_info/{node}"))
        except Exception:
            pass
    have_nodes = enhance.installed_from(info)
    unets = enhance._options(info, "UNETLoader", "unet_name")
    big = next((m for m in ("seedvr2_7b_fp16.safetensors", "seedvr2_7b_sharp_fp16.safetensors",
                            "seedvr2_7b_fp8_e4m3fn.safetensors") if m in unets), None)
    if big:
        have_nodes["seedvr2"] = big
    p = enhance.plan_from(have_nodes, settings.get("upscale", "best"), bool(settings.get("smooth", True)))
    if target[0] > 1920:
        p["film"] = None        # at 4K the frames are too big to triple here; the PC smooths them
    for n_ in p.get("notes", []):
        log(f"Note: {n_}")
    ek = enhance.key_for(p)
    stills_dir, raw_dir = os.path.join(results, "stills"), os.path.join(results, "raw")
    told_waiting = False

    # Stage by stage (so each big model is loaded once), and round after round: a piece another GPU is
    # making is skipped for now and looked at again next round, until nothing is left.
    while True:
        waiting = 0          # pieces another GPU is busy with
        worked = False

        # 2. Stills ----------------------------------------------------------
        stills = {}
        for s in scenes:
            i = s["index"]
            for j, shot in enumerate(plans[i]["shots"]):
                stem = f"scene_{i:03d}_s{j}"
                k_s, k_r, k_f = f"still/{stem}", f"raw/{stem}", f"final/{stem}"
                kind = shot.get("kind", "ai")
                if kind not in ("ai", "presenter"):
                    step(k_s, f"scene {i + 1} shot {j + 1}: {kind} - made on your PC")
                    step(k_r)
                    step(k_f)
                    continue
                if kind == "presenter":
                    # One portrait for the whole film: your own picture if the job has one, else drawn once
                    own = find(HERE, "presenter_ref", (".png", ".jpg", ".jpeg", ".webp"))
                    look = str(presenter.get("prompt") or "").strip() or PRESENTER_LOOK
                    hs = _h("own portrait", _file_hash(own)) if own else \
                        _h(look, fast, M["img_unet"], int(presenter.get("take") or 0))

                    def have(hs=hs, own=own):
                        if own:
                            return own
                        f_ = find(stills_dir, "presenter", IMG_EXTS)
                        return f_ if fresh("still/presenter", hs, f_) else None
                    key, prompt, out_base = "still/presenter", look, os.path.join(stills_dir, "presenter")
                    label, prefix = "the presenter", "studio_q/presenter"
                else:
                    prompt = f"{shot['image'].strip()} {('Style: ' + style) if style else ''}".strip()
                    # A re-roll ("take") from the shot editor makes a new still; take 0 keeps the old hash
                    hs = _h(prompt, fast, M["img_unet"], shot["take"]) if shot.get("take") \
                        else _h(prompt, fast, M["img_unet"])

                    def have(hs=hs, stem=stem, k_s=k_s):
                        f_ = find(stills_dir, stem, IMG_EXTS)
                        return f_ if fresh(k_s, hs, f_) else None
                    key, out_base = k_s, os.path.join(stills_dir, stem)
                    label, prefix = f"scene {i + 1} shot {j + 1}", f"studio_q/{stem}"
                who = mine(key, have)
                if who == "busy":
                    waiting += 1
                    continue
                if who == "failed":
                    team.fail(k_s, i)
                    step(k_s)
                    continue
                if who == "mine":
                    worked = True
                    doing(f"drawing {label}")
                    t0 = time.time()
                    try:
                        out, err = R.run_prompt(server, image_graph(prompt, _seed("img", hs), fast, prefix), timeout)
                        path = R.fetch_output(server, out, out_base, IMG_EXTS) if out else None
                    except Exception as e:  # noqa: BLE001
                        path, err = None, str(e)
                    if not path:
                        log(f"Scene {i} shot {j + 1}: still FAILED - {err or 'no image saved'}")
                        team.fail(key, i)
                        team.fail(k_s, i)
                        team.release(key)
                        step(k_s, f"{label}: still failed")
                        continue
                    remember(key, hs)
                    team.timed("still", time.time() - t0)
                    team.release(key)
                stills[stem] = (have(), hs)
                step(k_s, f"scene {i + 1}: presenter picture ready" if kind == "presenter"
                     else f"scene {i + 1} shot {j + 1}: still drawn")

        if only_stills:          # storyboard first: nothing is animated until you've seen the pictures
            if not waiting:
                break
            if not worked:
                time.sleep(10)
            continue

        # 3. Motion ------------------------------------------------------------
        raws = {}
        cands = {}           # shots animated more than once: stem -> ({take: (file, hash)}, shot, scene, shot no.)
        for s in scenes:
            i = s["index"]
            for j, shot in enumerate(plans[i]["shots"]):
                stem = f"scene_{i:03d}_s{j}"
                k_s, k_r, k_f = f"still/{stem}", f"raw/{stem}", f"final/{stem}"
                if stem not in stills:
                    if team.is_failed(k_s):             # no still, so no clip
                        step(k_r, f"scene {i + 1} shot {j + 1}: skipped (no still)")
                        for k_ in extra_keys(stem, shot):
                            step(k_)
                        step(k_f)
                    continue
                still, hs = stills[stem]
                if shot.get("kind") == "presenter":
                    audio = os.path.join(HERE, "audio", f"scene_{i:03d}.wav")
                    if not os.path.isfile(audio):
                        if not team.stepped(k_r):
                            log(f"Scene {i}: the presenter has no narration to speak "
                                f"(audio/scene_{i:03d}.wav is missing)")
                        team.fail(k_r, i)
                        step(k_r, f"scene {i + 1}: presenter skipped")
                        step(k_f)
                        continue
                    secs, chunks = _chunks(i)
                    hv = _h(hs, _file_hash(audio), "s2v", M["s2v_unet"], S2V_W, S2V_H, chunks,
                            S2V_STEPS[bool(fast)], int(shot.get("take") or 0))

                    def have(hv=hv, stem=stem, k_r=k_r):
                        f_ = find(raw_dir, stem, R.VIDEO_EXTS)
                        return f_ if fresh(k_r, hv, f_) else None
                    who = mine(k_r, have)
                    if who == "busy":
                        waiting += 1
                        continue
                    if who == "failed":
                        step(k_r)
                        step(k_f)
                        continue
                    if who == "mine":
                        worked = True
                        t0 = time.time()
                        path, err = None, None
                        try:
                            doing(f"presenter speaking scene {i + 1} ({secs:.0f} s of narration, {chunks} piece(s))")
                            out, err = R.run_prompt(server, s2v_graph(R.upload(server, still), R.upload(server, audio),
                                                                      PRESENTER_MOTION, _seed("s2v", hv), chunks,
                                                                      f"studio_q/{stem}", fast),
                                                    max(timeout, chunks * 45 * 60))   # long scenes take hours
                            if out:
                                path = R.fetch_output(server, out, os.path.join(raw_dir, stem), R.VIDEO_EXTS)
                        except Exception as e:  # noqa: BLE001
                            err = str(e)
                        if not path:
                            log(f"Scene {i} shot {j + 1}: the presenter FAILED - {err or 'no video saved'}")
                            team.fail(k_r, i)
                            team.release(k_r)
                            step(k_r, f"scene {i + 1} shot {j + 1}: animation failed")
                            step(k_f)
                            continue
                        remember(k_r, hv)
                        team.timed("s2v", (time.time() - t0) / chunks)
                        team.release(k_r)
                        log(f"Scene {i} shot {j + 1}: presenter made in {time.time() - t0:.0f} s")
                    raws[stem] = (have(), hv, chunks * S2V_CHUNK / float(VID_FRAMES))
                    step(k_r, f"scene {i + 1}: presenter speaking")
                    continue

                # An AI shot: animated once, or `takes` times with different seeds (the best one is kept below).
                # Take 1 is the same clip a one-take video gets, so adding takes later redoes nothing.
                if steady:
                    motion = f"{STEADY_CAMERA} Only this moves, gently: {steady_motion(shot.get('motion'))}. " \
                             f"{shot['image'][:400]}".strip()
                    hv = _h(hs, motion, fast, M["i2v_high"], "steady", steady)
                else:
                    motion = f"{shot.get('motion', '')} {shot['image'][:400]}".strip()
                    hv = _h(hs, motion, fast, M["i2v_high"])
                got, pending = {}, False
                for t in range(takes):
                    key = k_r if t == 0 else f"take/{stem}/{t}"
                    ht = hv if t == 0 else _h(hv, "take", t)
                    folder_, name_ = (raw_dir, stem) if t == 0 else (takes_dir, f"{stem}_t{t}")
                    which = f" (take {t + 1} of {takes})" if takes > 1 else ""

                    def have(ht=ht, key=key, folder_=folder_, name_=name_):
                        f_ = find(folder_, name_, R.VIDEO_EXTS)
                        return f_ if fresh(key, ht, f_) else None
                    who = mine(key, have)
                    if who == "busy":
                        waiting += 1
                        pending = True
                        continue
                    if who == "failed":
                        step(key)
                        continue
                    if who == "mine":
                        worked = True
                        t0 = time.time()
                        path, err = None, None
                        try:
                            doing(f"animating scene {i + 1} shot {j + 1}{which}")
                            name = R.upload(server, still)
                            seed = _seed("vid", hv) if t == 0 else _seed("vid", hv, "take", t)
                            for save in ("mp4", "webm"):
                                out, err = R.run_prompt(server, i2v_graph(name, motion, seed, fast,
                                                                          f"studio_q/{name_}", save, steady), timeout)
                                if out:
                                    path = R.fetch_output(server, out, os.path.join(folder_, name_), R.VIDEO_EXTS)
                                    break
                                if save == "mp4" and not any(k in (err or "")
                                                             for k in ("SaveVideo", "CreateVideo", "format")):
                                    break
                        except Exception as e:  # noqa: BLE001
                            err = str(e)
                        if not path:
                            log(f"Scene {i} shot {j + 1}: animation{which} FAILED - {err or 'no video saved'}")
                            team.fail(key, i if takes == 1 else None)
                            team.release(key)
                            step(key, f"scene {i + 1} shot {j + 1}: animation{which} failed")
                            continue
                        remember(key, ht)
                        team.timed("raw", time.time() - t0)
                        team.release(key)
                        log(f"Scene {i} shot {j + 1}: animated{which} in {time.time() - t0:.0f} s")
                    got[t] = (have(), ht)
                    step(key, f"scene {i + 1} shot {j + 1}: animated{which}")
                if pending:              # another GPU is still on one of its takes: look again next round
                    continue
                got = {t: v for t, v in got.items() if v[0]}
                if not got:
                    if takes > 1:
                        team.fail(f"pick/{stem}", i)        # every take failed: the scene has no clip
                        step(f"pick/{stem}")
                    step(k_f)
                elif takes == 1:
                    raws[stem] = (got[0][0], hv, 1.0)
                else:
                    cands[stem] = (got, shot, i, j)

        # 3b. Best take ----------------------------------------------------------
        # The planner model compares frames of the takes; the best one goes on to be upscaled.
        for stem, (got, shot, i, j) in sorted(cands.items()):
            k_p = f"pick/{stem}"
            pick_path = os.path.join(takes_dir, stem + ".pick.json")
            hp_ = _h(JUDGE_VERSION, M["llm"], *[f"{t}:{h}" for t, (_, h) in sorted(got.items())])

            def have(hp_=hp_, k_p=k_p, pick_path=pick_path):
                return pick_path if fresh(k_p, hp_, pick_path) else None
            who = mine(k_p, have)
            if who == "busy":
                waiting += 1
                continue
            if who == "mine":
                worked = True
                t0 = time.time()
                duels = []
                best = min(got)
                if len(got) > 1:
                    doing(f"choosing the best take of scene {i + 1} shot {j + 1}")
                    wanted = shot.get("subject") or shot.get("image", "")[:200]
                    names = {}
                    for t in sorted(got)[1:]:           # the take kept so far against the next one
                        said = []
                        for first, second in ((best, t), (t, best)):       # asked both ways round
                            ans, err = None, None
                            try:
                                for t_ in (first, second):
                                    if t_ not in names:
                                        names[t_] = R.upload(server, got[t_][0])
                                out, err = R.run_prompt(server, judge_graph(names[first], names[second], wanted,
                                                                            _seed("judge", got[first][1], got[second][1])),
                                                        timeout)
                                ans = _judge_answer(_json_from(R.output_text(out) if out else ""))
                            except Exception as e:  # noqa: BLE001
                                err = str(e)
                            if ans is None and not told["judge"]:
                                log(f"Note: the checker couldn't compare two takes ({err or 'no clear answer'}) - "
                                    f"when that happens the earlier take is kept")
                                told["judge"] = True
                            # which take this answer prefers (None = no difference seen / no answer)
                            said.append(None if not ans or ans["better"] == "same"
                                        else first if ans["better"] == "A" else second)
                            duels.append({"a": first, "b": second, "answer": ans})
                        if said[0] == t and said[1] == t:       # preferred whichever side it was shown on
                            best = t
                tmp = pick_path + f".{os.getpid()}.part"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"take": best, "takes": sorted(got), "duels": duels}, f)
                os.replace(tmp, pick_path)
                remember(k_p, hp_)
                if len(got) > 1:
                    team.timed("pick", time.time() - t0)
                    log(f"Scene {i} shot {j + 1}: kept take {best + 1} of {takes} "
                        + ("(the checker preferred it both ways round)" if best != min(got)
                           else "(no later take was clearly better)"))
                team.release(k_p)
            try:
                with open(pick_path, encoding="utf-8") as f:
                    best = int(json.load(f).get("take"))
            except (OSError, ValueError, TypeError):
                best = min(got)
            if best not in got:
                best = min(got)
            raws[stem] = (got[best][0], got[best][1], 1.0)
            step(k_p, f"scene {i + 1} shot {j + 1}: best take kept (take {best + 1} of {takes})")

        # 4. Enhance -----------------------------------------------------------
        for stem, (raw, hv, size) in sorted(raws.items()):
            k_f = f"final/{stem}"
            if team.stepped(k_f) or not raw:
                continue
            he = _h(hv, ek)

            def have(he=he, stem=stem, k_f=k_f):
                f_ = find(results, stem, R.VIDEO_EXTS)
                return f_ if fresh(k_f, he, f_) else None
            who = mine(k_f, have)
            if who == "busy":
                waiting += 1
                continue
            if who == "done":
                step(k_f, f"{stem.replace('scene_', 'scene ')}: already enhanced")
                continue
            if who == "failed":
                step(k_f)
                continue
            worked = True
            for f_ in os.listdir(results):
                if f_.startswith(stem + ".") and os.path.isfile(os.path.join(results, f_)):
                    os.remove(os.path.join(results, f_))
            made_ok, err = None, None
            t0 = time.time()
            if p["upscale"] != "off" or p.get("film"):
                sc, sh = stem[len("scene_"):].split("_s")
                doing(f"upscaling scene {int(sc) + 1} shot {int(sh) + 1}")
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
                    team.timed("final", (time.time() - t0) / max(size, 0.1))
                else:
                    log(f"{stem}: enhancing failed ({err}) - keeping the original clip")
            if not made_ok:
                import shutil
                tmp = os.path.join(results, f".{stem}.part")
                shutil.copy2(raw, tmp)
                os.replace(tmp, os.path.join(results, stem + os.path.splitext(raw)[1]))
                he = _h(hv, "none")
            remember(k_f, he)
            team.release(k_f)
            step(k_f, f"{stem}: enhanced")

        # 5. Sound -------------------------------------------------------------
        if want_sfx:
            for s in scenes:
                i = s["index"]
                stem = f"scene_{i:03d}_sfx"
                k_x = f"sfx/{stem}"
                if team.stepped(k_x):
                    continue
                secs = min(120.0, max(4.0, float(s.get("seconds") or 8) + 1.5))
                prompt = (f"{str(plans[i].get('sfx', '')).strip().rstrip('.')}. No music, no voices. "
                          f"Length: {int(round(secs))} seconds")
                hs = _h(prompt, secs, M["sfx_ckpt"])

                def have(hs=hs, stem=stem, k_x=k_x):
                    f_ = find(results, stem, SFX_EXTS)
                    return f_ if fresh(k_x, hs, f_) else None
                who = mine(k_x, have)
                if who == "busy":
                    waiting += 1
                    continue
                if who == "mine":
                    worked = True
                    t0 = time.time()
                    try:
                        out, err = R.run_prompt(server, sfx_graph(prompt, secs, _seed("sfx", hs), f"studio_q/{stem}"),
                                                timeout)
                        path = R.fetch_output(server, out, os.path.join(results, stem), SFX_EXTS) if out else None
                    except Exception as e:  # noqa: BLE001
                        path, err = None, str(e)
                    if not path:
                        log(f"Scene {i}: sound effects failed ({err or 'no audio'}) - the scene just has no effects")
                        team.fail(k_x)
                        team.release(k_x)
                        step(k_x, f"scene {i + 1} sound skipped")
                        continue
                    remember(k_x, hs)
                    team.timed("sfx", time.time() - t0)
                    team.release(k_x)
                step(k_x, f"scene {i + 1}: sound effects made" if who != "failed" else None)

        if not waiting:
            break
        if not worked:
            if not told_waiting:
                log("This GPU has no piece left to start - waiting for the other GPUs to finish theirs")
                told_waiting = True
            time.sleep(10)

    prompts = {f"scene_{i:03d}": plans[i] for i in plans}
    with open(os.path.join(results, "plan", f".prompts.{os.getpid()}.part"), "w", encoding="utf-8") as f:
        json.dump({"bible": bible, "scenes": prompts}, f, indent=1, ensure_ascii=False)
    os.replace(os.path.join(results, "plan", f".prompts.{os.getpid()}.part"), os.path.join(results, "plan", "prompts.json"))

    if only_stills:
        # The storyboard: the plan and this plan's stills, for Studio to show. One GPU packs it.
        spath = os.path.join(HERE, "studio_storyboard.zip")
        wanted = {f"scene_{i:03d}_s{j}" for i in plans for j, x in enumerate(plans[i]["shots"])} | {"presenter"}
        drawn = [f_ for f_ in sorted(os.listdir(stills_dir))
                 if os.path.splitext(f_)[0] in wanted and f_.lower().endswith(IMG_EXTS)]
        while not os.path.isfile(spath):
            if not team.claim("storyboard"):
                time.sleep(5)
                continue
            with zipfile.ZipFile(spath + ".part", "w", zipfile.ZIP_STORED) as z:
                for f_ in drawn:
                    z.write(os.path.join(stills_dir, f_), f"stills/{f_}")
                for f_ in sorted(os.listdir(os.path.join(results, "plan"))):
                    if f_.endswith(".json"):
                        z.write(os.path.join(results, "plan", f_), f"plan/{f_}")
                z.writestr("studio_job.json", json.dumps({"project": settings.get("project"),
                                                           "pack_id": settings.get("pack_id"), "mode": "storyboard",
                                                           "failed": team.failed_scenes()}))
            os.replace(spath + ".part", spath)
            log(f"Storyboard ready in {(time.time() - t_all) / 60:.1f} min: {len(drawn)} picture(s). "
                f"Nothing is animated until you approve it in Studio.")
        team.report(units[0], 0, "storyboard ready")
        return 0

    # Pack (by one GPU; the others wait until the file is there) ---------------------
    failed = team.failed_scenes()
    pc_shots = sum(1 for pl in plans.values() for x in pl["shots"]
                   if x.get("kind", "ai") not in ("ai", "presenter"))
    zpath = os.path.join(HERE, "studio_results.zip")
    packed = False
    while not os.path.isfile(zpath):
        if not team.claim("pack"):
            time.sleep(5)
            continue
        if takes > 1:           # which take of each shot was kept, and the marks (for the curious)
            kept = {}
            for f_ in sorted(os.listdir(takes_dir)):
                if f_.endswith(".pick.json"):
                    try:
                        with open(os.path.join(takes_dir, f_), encoding="utf-8") as f:
                            kept[f_[:-len(".pick.json")]] = json.load(f)
                    except (OSError, ValueError):
                        pass
            with open(os.path.join(results, "plan", "takes.json"), "w", encoding="utf-8") as f:
                json.dump(kept, f, indent=1)
        with zipfile.ZipFile(zpath + ".part", "w", zipfile.ZIP_STORED) as z:
            for f_ in sorted(os.listdir(results)):
                full = os.path.join(results, f_)
                if os.path.isfile(full) and re.match(r"scene_\d{3}_(s\d+|sfx)\.", f_):
                    z.write(full, f_)
            for sub in ("stills", "plan"):
                for f_ in sorted(os.listdir(os.path.join(results, sub))):
                    if not f_.endswith(".part"):
                        z.write(os.path.join(results, sub, f_), f"{sub}/{f_}")
            if os.path.isfile(os.path.join(results, "run_log.txt")):
                z.write(os.path.join(results, "run_log.txt"), "run_log.txt")
            z.writestr("studio_job.json", json.dumps({"project": settings.get("project"),
                                                       "pack_id": settings.get("pack_id"), "mode": "quality",
                                                       "steady": settings.get("steady") or "",
                                                       "failed": failed}))
        os.replace(zpath + ".part", zpath)
        packed = True
    team.report(units[0], 0, "all clips made")
    if packed:
        made_n = sum(1 for v in raws.values() if v[0])
        log(f"Done in {(time.time() - t_all) / 60:.1f} min. "
            f"{made_n} of {sum(1 for key, stage, size in expected if key.startswith('raw/') and size)} AI shot(s) made{', some failed' if failed else ''}"
            f"{f' ({pc_shots} diagram/stock shot(s) are made on your PC)' if pc_shots else ''}.")
        log(f"Download this file with WinSCP:  {zpath}")
    else:
        log("This GPU's part is done (another GPU packed the results).")
    return 0 if not failed else 3
