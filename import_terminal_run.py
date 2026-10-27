"""
Bring a video you started from the terminal (pipeline.py) into Studio, so
it shows up under "Unfinished videos" and can be continued there - without
making the clips that are already done all over again.

Usage (in your (.venv) terminal, inside the ai_video_pipeline folder):
    python import_terminal_run.py mary_celeste_clean.txt
    python import_terminal_run.py my_script.txt --media-dir media --name "Mary Celeste"
    python import_terminal_run.py mary_celeste_clean.txt --original "The Mary Celeste.txt"

--original is the script before it was cleaned up. Studio reads its music
directions ([MUSIC: ...], "Cinematic music playing." and so on) from it.

It copies (doesn't move) the script, its .visuals.json prompts and the
finished AI clips into a new folder under projects\\. Your original files
are left exactly as they are.
"""
import os
import sys
import json
import shutil
import argparse
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv")


def main():
    parser = argparse.ArgumentParser(description="Bring a terminal run into Studio")
    parser.add_argument("script", help="The script the run used, e.g. mary_celeste_clean.txt")
    parser.add_argument("--media-dir", default="media", help="Where that run saved its clips (default: media)")
    parser.add_argument("--name", default=None, help="Name to show in Studio (default: the script's name)")
    parser.add_argument("--original", default=None,
                        help="The script before cleaning, so its music directions can be used")
    args = parser.parse_args()

    script = os.path.abspath(args.script)
    media = os.path.abspath(args.media_dir)
    if not os.path.isfile(script):
        sys.exit(f"Couldn't find the script: {script}")
    if not os.path.isdir(media):
        sys.exit(f"Couldn't find the clips folder: {media}")

    with open(script, encoding="utf-8-sig") as f:
        text = f.read()
    scenes = [s.strip() for s in text.split("\n\n") if s.strip()]
    if not scenes:
        sys.exit("That script has no scenes in it.")

    # The same per-scene prompts the run used (prepare_script.py's sidecar)
    sidecar = os.path.splitext(script)[0] + ".visuals.json"
    prompts = None
    if os.path.isfile(sidecar):
        with open(sidecar, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list) and len(data) == len(scenes):
            prompts = data
    prompts = prompts or scenes  # without a sidecar, the narration was the prompt

    # Which clips are finished? Use the run's own record if it has one
    # (newer runs), otherwise any clip made after the script was saved.
    found = {}
    manifest_path = os.path.join(media, "_generated.json")
    if os.path.isfile(manifest_path):
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
        for key, entry in manifest.items():
            if isinstance(entry, dict) and entry.get("source") == "wan":
                path = os.path.join(media, entry.get("file", ""))
                if os.path.isfile(path) and os.path.getsize(path) > 10_000:
                    found[int(key)] = path
    else:
        script_saved = os.path.getmtime(script)
        for i in range(len(scenes)):
            for ext in VIDEO_EXTS:
                path = os.path.join(media, f"scene_{i:03d}{ext}")
                if os.path.isfile(path) and os.path.getsize(path) > 10_000 and \
                        os.path.getmtime(path) > script_saved:
                    found[i] = path
                    break

    if not found:
        sys.exit("No finished AI clips from this script were found in "
                 f"{media}, so there's nothing to continue. Just import the "
                 "script in Studio as a new video.")

    # Build the Studio project
    stem = os.path.splitext(os.path.basename(script))[0]
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in (args.name or stem)).strip() or "video"
    project = os.path.join(ROOT, "projects", f"{safe.replace(' ', '_')}_{datetime.now():%Y%m%d-%H%M%S}")
    new_media = os.path.join(project, "media")
    os.makedirs(new_media)
    shutil.copy2(script, os.path.join(project, "script.txt"))
    if prompts is not scenes:
        shutil.copy2(sidecar, os.path.join(project, "script.visuals.json"))

    new_manifest = {}
    for i, path in sorted(found.items()):
        name = os.path.basename(path)
        shutil.copy2(path, os.path.join(new_media, name))
        new_manifest[f"{i:03d}"] = {"source": "wan", "file": name, "prompt": prompts[i],
                                    "imported_from": path}
    with open(os.path.join(new_media, "_generated.json"), "w", encoding="utf-8") as f:
        json.dump(new_manifest, f, indent=1, ensure_ascii=False)

    if args.original:
        import music
        import script_tools
        raw = script_tools.read_script_file(args.original)
        cues = music.locate_cues(music.extract_cues(raw), scenes)
        music.save_cues(os.path.join(project, "script.txt"), cues)
        shutil.copy2(args.original, os.path.join(project, "original" + os.path.splitext(args.original)[1]))
        print(f"Found {len(cues)} music direction(s) in the original script.")

    missing = len(scenes) - len(found)
    print(f"Brought in {len(found)} of {len(scenes)} finished clips "
          f"({missing} still to make).")
    print(f"New Studio project: {project}")
    print("Open Studio -> Video Generator -> Unfinished videos -> Continue.")
    print("Your original script and clips were left untouched.")


if __name__ == "__main__":
    main()
