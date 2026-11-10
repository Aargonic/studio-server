"""
Step 1: Script -> Voice
Splits your script into scenes (separated by blank lines) and generates
one narration audio file per scene using Kokoro TTS, plus a single
concatenated narration.wav for the whole video.

Kokoro is tiny (82M params) and runs fast even on CPU, but will use your
GPU automatically if a CUDA-enabled torch is installed.

Voices: 'af_heart', 'af_bella', 'am_adam', 'am_michael', etc.
Run `python -c "from kokoro import KPipeline; print(KPipeline(lang_code='a').list_voices())"`
to see everything available for your language.
"""
import os
import sys
import json
import hashlib
import numpy as np
import subprocess
import soundfile as sf

import tts_chatterbox

SAMPLE_RATE = 24000


def load_scenes(script_path: str) -> list[str]:
    with open(script_path, "r", encoding="utf-8-sig") as f:
        raw = f.read()
    # Scenes are separated by one or more blank lines
    scenes = [s.strip() for s in raw.split("\n\n") if s.strip()]
    return scenes


GAP_SECONDS = 0.4  # short silence after each scene


def generate_narration(script_path: str, out_dir: str, voice: str = "af_heart",
                        lang_code: str = "a", pauses: dict = None, only=None):
    """pauses: {scene index: seconds of silence before it} - room for music
    to play on its own (index len(scenes) = after the last scene).
    only: voice just these scenes (for the presenter, ahead of the rest) and stop."""
    only = None if only is None else {int(x) for x in only}
    pauses = {int(k): float(v) for k, v in (pauses or {}).items() if float(v) > 0}
    os.makedirs(out_dir, exist_ok=True)
    scenes = load_scenes(script_path)
    if not scenes:
        raise ValueError(f"No scenes found in {script_path}. "
                          f"Separate scenes with a blank line.")

    pipeline = None           # loaded only if a scene needs voicing
    # Scenes voiced before with the same text and voice are reused, so the audio is
    # exactly the same (a presenter made on the cluster stays in sync) and quicker
    cache_path = os.path.join(out_dir, "tts_cache.json")
    try:
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}

    def key_for(text):
        k = f"{voice}|{lang_code}|{text}"
        if tts_chatterbox.is_chatterbox(voice) and tts_chatterbox.sample_path(voice):
            k += f"|{os.path.getmtime(tts_chatterbox.sample_path(voice))}"   # a new recording = a new voice
        return hashlib.sha1(k.encode("utf-8")).hexdigest()[:16]

    def save_cache():
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=1)

    if tts_chatterbox.is_chatterbox(voice):
        # Chatterbox runs as its own program (own Python environment), voicing every
        # scene that is new or changed in one go
        if not tts_chatterbox.available():
            raise RuntimeError("The Chatterbox voice isn't installed (the voice_env folder is missing). "
                               "Pick one of the other voices.")
        todo = []
        for i, scene_text in enumerate(scenes):
            path = os.path.join(out_dir, f"scene_{i:03d}.wav")
            if only is not None and i not in only:
                continue
            if not (cache.get(str(i)) == key_for(scene_text) and os.path.isfile(path)):
                todo.append({"i": i, "text": scene_text, "out": path, "label": f"{i + 1}/{len(scenes)}"})
        if todo:
            for job in todo:                      # so a half-finished run is never mistaken for done
                cache.pop(str(job["i"]), None)
            save_cache()
            jobs_path = os.path.join(out_dir, "chatterbox_jobs.json")
            with open(jobs_path, "w", encoding="utf-8") as f:
                json.dump({"voice": voice, "jobs": todo}, f)
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", TQDM_DISABLE="1")
            done = subprocess.run([tts_chatterbox.ENV_PYTHON, os.path.abspath(tts_chatterbox.__file__),
                                   jobs_path], env=env)
            for job in todo:
                if os.path.isfile(job["out"]):
                    cache[str(job["i"])] = key_for(job["text"])
            save_cache()
            if done.returncode != 0:
                raise RuntimeError("The Chatterbox voice stopped with an error (see the lines above).")

    scene_files = []
    scene_durations = []      # how long each scene's picture is on screen
    speech = []               # [start, end] of every scene's narration, in seconds
    full_audio_chunks = []
    clock = 0.0

    for i, scene_text in enumerate(scenes):
        if only is not None and i not in only:
            continue
        lead = pauses.get(i, 0.0)
        if lead:
            full_audio_chunks.append(np.zeros(int(SAMPLE_RATE * lead), dtype=np.float32))
        scene_path = os.path.join(out_dir, f"scene_{i:03d}.wav")
        key = key_for(scene_text)
        if cache.get(str(i)) == key and os.path.isfile(scene_path):
            print(f"[TTS] Scene {i + 1}/{len(scenes)}: already voiced, reusing it")
            scene_audio, _ = sf.read(scene_path, dtype="float32")
        else:
            print(f"[TTS] Scene {i + 1}/{len(scenes)}: {scene_text[:60]}...")
            if pipeline is None:
                from kokoro import KPipeline
                pipeline = KPipeline(lang_code=lang_code)
            chunks = []
            for _, _, audio in pipeline(scene_text, voice=voice):
                if hasattr(audio, "detach"):  # torch tensor -> numpy
                    audio = audio.detach().cpu().numpy()
                chunks.append(audio)
            scene_audio = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
            scene_audio = scene_audio.astype(np.float32)
            sf.write(scene_path, scene_audio, SAMPLE_RATE)
            cache[str(i)] = key
            save_cache()

        scene_files.append(scene_path)
        spoken = len(scene_audio) / SAMPLE_RATE
        lead = int(SAMPLE_RATE * lead) / SAMPLE_RATE
        gap = int(SAMPLE_RATE * GAP_SECONDS) / SAMPLE_RATE
        speech.append([round(clock + lead, 3), round(clock + lead + spoken, 3)])
        # the picture stays up for the pause, the words and the gap after them
        scene_durations.append(lead + spoken + gap)
        clock += lead + spoken + gap
        full_audio_chunks.append(scene_audio)
        # small silence gap between scenes
        full_audio_chunks.append(np.zeros(int(SAMPLE_RATE * GAP_SECONDS), dtype=np.float32))

    if only is not None:
        return {"scene_files": scene_files}

    tail = pauses.get(len(scenes), 0.0)
    if tail:  # music plays out over the last picture
        full_audio_chunks.append(np.zeros(int(SAMPLE_RATE * tail), dtype=np.float32))
        scene_durations[-1] += int(SAMPLE_RATE * tail) / SAMPLE_RATE

    full_audio = np.concatenate(full_audio_chunks)
    narration_path = os.path.join(out_dir, "narration.wav")
    sf.write(narration_path, full_audio, SAMPLE_RATE)

    print(f"[TTS] Done. Full narration: {narration_path} "
          f"({len(full_audio) / SAMPLE_RATE:.1f}s)")

    with open(os.path.join(out_dir, "scene_durations.json"), "w") as f:
        json.dump(scene_durations, f, indent=2)
    starts = [round(sum(scene_durations[:i]), 3) for i in range(len(scene_durations))]
    timeline = {"starts": starts, "pauses": pauses, "speech": speech,
                "total": round(len(full_audio) / SAMPLE_RATE, 3)}
    with open(os.path.join(out_dir, "timeline.json"), "w") as f:
        json.dump(timeline, f, indent=1)

    return {
        "narration_path": narration_path,
        "scene_files": scene_files,
        "scene_durations": scene_durations,
        "scene_texts": scenes,
        "timeline": timeline,
    }


if __name__ == "__main__":
    script_path = sys.argv[1] if len(sys.argv) > 1 else "example_script.txt"
    out_dir = sys.argv[2] if len(sys.argv) > 2 else "output/audio"
    # python tts_kokoro.py script.txt out_dir [voice] [scenes "0,7"]
    generate_narration(script_path, out_dir, voice=sys.argv[3] if len(sys.argv) > 3 else "af_heart",
                       only=[int(x) for x in sys.argv[4].split(",")] if len(sys.argv) > 4 else None)
