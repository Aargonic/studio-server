"""
Step 2: Narration audio -> Captions
Transcribes the narration with word-level timestamps using faster-whisper
(runs great on a 12GB GPU, even at large-v3) and writes an .srt file plus
a raw JSON of word timings for the assembly step to use.
"""
import os
import sys
import json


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


_add_nvidia_dll_dirs()

from faster_whisper import WhisperModel


def format_timestamp(seconds: float) -> str:
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    ms = int((seconds - int(seconds)) * 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def generate_captions(audio_path: str, out_dir: str, model_size: str = "large-v3",
                       device: str = "cuda", compute_type: str = "float16",
                       max_words_per_caption: int = 7):
    os.makedirs(out_dir, exist_ok=True)
    print(f"[Captions] Loading Whisper ({model_size}) on {device}...")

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

    # Group words into short caption chunks for on-screen readability
    captions = []
    for i in range(0, len(words), max_words_per_caption):
        chunk = words[i:i + max_words_per_caption]
        captions.append({
            "text": " ".join(w["word"] for w in chunk),
            "start": chunk[0]["start"],
            "end": chunk[-1]["end"],
        })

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
