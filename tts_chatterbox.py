"""
Chatterbox voice (a more natural, expressive narrator than Kokoro).

Chatterbox needs different library versions from the rest of Studio, so it lives in its
own Python environment (the `voice_env` folder) and is run from tts_kokoro.py as a
separate program:

    voice_env\\Scripts\\python.exe tts_chatterbox.py jobs.json

jobs.json: {"voice": "chatterbox" or "chatterbox:<name>", "jobs": [{"text": ..., "out": ...}]}
"chatterbox:<name>" copies the voice in voices\\<name>.wav (10-20 s of clear speech).
"""
import os
import re
import sys
import json

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_PYTHON = os.path.join(HERE, "voice_env", "Scripts", "python.exe")
VOICES_DIR = os.path.join(HERE, "voices")
SAMPLE_EXTS = (".wav", ".mp3", ".flac", ".m4a", ".ogg")
SAMPLE_RATE = 24000
MAX_CHARS = 280          # Chatterbox drifts on long passages, so it reads a few sentences at a time


def available() -> bool:
    return os.path.isfile(ENV_PYTHON)


def is_chatterbox(voice: str) -> bool:
    return (voice or "").startswith("chatterbox")


def sample_path(voice: str):
    """The recording a 'chatterbox:<name>' voice copies (None for the built-in voice)."""
    name = voice.partition(":")[2]
    if not name:
        return None
    for ext in SAMPLE_EXTS:
        p = os.path.join(VOICES_DIR, name + ext)
        if os.path.isfile(p):
            return p
    raise FileNotFoundError(f"The voice sample '{name}' is no longer in the voices folder.")


def list_voices() -> list:
    """[(id, label)] - the built-in voice plus one for each recording in voices\\."""
    if not available():
        return []
    out = [("chatterbox", "Chatterbox (natural, slower to make)")]
    if os.path.isdir(VOICES_DIR):
        for f in sorted(os.listdir(VOICES_DIR)):
            name, ext = os.path.splitext(f)
            if ext.lower() in SAMPLE_EXTS and re.fullmatch(r"[\w\- ]+", name):
                out.append((f"chatterbox:{name}", f"Chatterbox - {name} (your sample)"))
    return out


def split_text(text: str) -> list:
    """Whole sentences, grouped into pieces of at most MAX_CHARS."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?;:])\s+", " ".join(text.split())) if s.strip()]
    pieces, cur = [], ""
    for s in sentences:
        while len(s) > MAX_CHARS:                     # one very long sentence: break at a comma or space
            cut = max(s.rfind(", ", 0, MAX_CHARS), s.rfind(" ", 0, MAX_CHARS))
            cut = cut if cut > 40 else MAX_CHARS
            if cur:
                pieces.append(cur)
                cur = ""
            pieces.append(s[:cut + 1].strip())
            s = s[cut + 1:].strip()
        if cur and len(cur) + 1 + len(s) > MAX_CHARS:
            pieces.append(cur)
            cur = s
        else:
            cur = (cur + " " + s).strip()
    if cur:
        pieces.append(cur)
    return pieces


def main(jobs_path: str):
    import numpy as np
    import soundfile as sf
    import torch
    from chatterbox.tts import ChatterboxTTS

    with open(jobs_path, encoding="utf-8") as f:
        spec = json.load(f)
    sample = sample_path(spec["voice"])
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"[TTS] Loading Chatterbox ({'graphics card' if device == 'cuda' else 'processor - this is slow'})...",
          flush=True)
    model = ChatterboxTTS.from_pretrained(device=device)
    if sample:
        model.prepare_conditionals(sample, exaggeration=0.45)
    pause = np.zeros(int(SAMPLE_RATE * 0.18), dtype=np.float32)
    for n, job in enumerate(spec["jobs"]):
        print(f"[TTS] Scene {job.get('label', n + 1)}: {job['text'][:60]}...", flush=True)
        parts = []
        for piece in split_text(job["text"]):
            wav = model.generate(piece, exaggeration=0.45, cfg_weight=0.5)
            audio = wav.squeeze().detach().cpu().numpy().astype(np.float32)
            if model.sr != SAMPLE_RATE:
                import torchaudio
                audio = torchaudio.functional.resample(torch.from_numpy(audio), model.sr, SAMPLE_RATE).numpy()
            if parts:
                parts.append(pause)
            parts.append(audio)
        tmp = job["out"] + ".part.wav"
        sf.write(tmp, np.concatenate(parts), SAMPLE_RATE)
        os.replace(tmp, job["out"])


if __name__ == "__main__":
    main(sys.argv[1])
