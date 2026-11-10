"""
Step 2: Narration audio -> Captions
Transcribes the narration with word-level timestamps using faster-whisper
(runs great on a 12GB GPU, even at large-v3) and writes an .srt file plus
a raw JSON of word timings for the assembly step to use.
"""
import os
import re
import sys
import json
import difflib


def _add_nvidia_dll_dirs():
    """On Windows, faster-whisper's CUDA backend (ctranslate2) needs
    cuBLAS/cuDNN DLLs that pip installs into site-packages rather than
    system-wide. Point Python at them directly instead of requiring a
    manual PATH edit. Run `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`
    first for this to have anything to find."""
    if sys.platform != "win32":
        return
    try:
        import nvidia
        # 'nvidia' is a namespace package (no __file__) since multiple
        # nvidia-*-cu12 packages share it - iterate all its locations.
        search_roots = list(getattr(nvidia, "__path__", []))
        for root in search_roots:
            for sub in ("cublas", "cudnn"):
                bin_dir = os.path.join(root, sub, "bin")
                if os.path.isdir(bin_dir):
                    os.add_dll_directory(bin_dir)
    except ImportError:
        pass  # nvidia-cublas-cu12 / nvidia-cudnn-cu12 not installed yet
    # PyTorch's CUDA build ships the same cuBLAS/cuDNN DLLs - use those if they're there
    import importlib.util
    spec = importlib.util.find_spec("torch")
    if spec and spec.submodule_search_locations:
        lib = os.path.join(list(spec.submodule_search_locations)[0], "lib")
        if os.path.isfile(os.path.join(lib, "cublas64_12.dll")):
            os.add_dll_directory(lib)
            os.environ["PATH"] = lib + os.pathsep + os.environ.get("PATH", "")


_add_nvidia_dll_dirs()

from faster_whisper import WhisperModel


def format_timestamp(seconds: float) -> str:
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    ms = int((seconds - int(seconds)) * 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def _load_audio(path: str):
    """16 kHz mono samples via ffmpeg. faster-whisper's own decoder (PyAV) breaks
    when PyAV is newer than it expects, so it gets the samples ready-made."""
    import subprocess
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True, check=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def _norm(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


def use_script_words(words: list, script_text: str) -> list:
    """Whisper's timing with the script's exact words: fixes misheard or misspelt
    words (and invented ones at the end) without losing the sync."""
    script = [w for w in script_text.split() if _norm(w)]
    if not words or not script:
        return words
    a = [_norm(w["word"]) for w in words]
    b = [_norm(w) for w in script]
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "delete":
            continue                                  # heard, but not in the script
        if op == "equal":
            out += [dict(words[i1 + k], word=script[j1 + k]) for k in range(i2 - i1)]
            continue
        # replace / insert: spread the script's words over the time Whisper gives them
        start = words[i1]["start"] if i1 < len(words) else words[-1]["end"]
        end = words[i2 - 1]["end"] if i2 > i1 else (words[i1]["start"] if i1 < len(words) else start + 0.4)
        if op == "insert" and out:
            start = out[-1]["end"]
        n = j2 - j1
        step = max(0.0, end - start) / n
        out += [{"word": script[j1 + k], "start": start + k * step, "end": start + (k + 1) * step}
                for k in range(n)]
    return out


def generate_captions(audio_path: str, out_dir: str, model_size: str = "large-v3",
                       device: str = "cuda", compute_type: str = "float16",
                       max_words_per_caption: int = 7, script_text: str = None):
    os.makedirs(out_dir, exist_ok=True)
    print(f"[Captions] Loading Whisper ({model_size}) on {device}...")
    audio_path = _load_audio(audio_path)

    try:
        model = WhisperModel(model_size, device=device, compute_type=compute_type)
        segments, info = model.transcribe(audio_path, word_timestamps=True)
        segments = list(segments)  # force evaluation to trigger any GPU errors now
    except Exception as e:
        print(f"[Captions] GPU run failed ({e}), falling back to CPU int8.")
        model = WhisperModel(model_size, device="cpu", compute_type="int8")
        segments, info = model.transcribe(audio_path, word_timestamps=True)
        segments = list(segments)

    words = []
    for seg in segments:
        for w in seg.words:
            words.append({"word": w.word.strip(), "start": w.start, "end": w.end})

    if script_text:
        words = use_script_words(words, script_text)

    # Group words into short caption chunks for on-screen readability,
    # starting a new one after the end of a sentence
    captions, chunk = [], []
    for k, w in enumerate(words):
        chunk.append(w)
        nxt = words[k + 1] if k + 1 < len(words) else None
        if (nxt is None or len(chunk) >= max_words_per_caption
                or w["word"].endswith((".", "?", "!", ":"))
                or len(" ".join(x["word"] for x in chunk)) > 38
                or nxt["start"] - w["end"] > 0.8):    # a pause in the narration
            captions.append({"text": " ".join(x["word"] for x in chunk),
                             "start": chunk[0]["start"], "end": chunk[-1]["end"],
                             "words": chunk})          # word timings, for animated captions
            chunk = []

    srt_path = os.path.join(out_dir, "captions.srt")
    with open(srt_path, "w", encoding="utf-8") as f:
        for i, c in enumerate(captions, 1):
            f.write(f"{i}\n")
            f.write(f"{format_timestamp(c['start'])} --> {format_timestamp(c['end'])}\n")
            f.write(f"{c['text']}\n\n")

    json_path = os.path.join(out_dir, "captions.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(captions, f, indent=2)

    print(f"[Captions] Done. {len(captions)} caption lines -> {srt_path}")
    return captions


if __name__ == "__main__":
    audio_path = sys.argv[1] if len(sys.argv) > 1 else "output/audio/narration.wav"
    out_dir = sys.argv[2] if len(sys.argv) > 2 else "output/captions"
    generate_captions(audio_path, out_dir)
