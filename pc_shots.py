"""
The shots of a "Best quality" film that are made on this PC, not on the cluster.

The cluster's shot planner can mark a shot as
  "diagram"  an animated explainer (diagrams.py draws it), or
  "stock"    real stock footage of an everyday thing (Pexels, then Pixabay).
The cluster skips those, and after the narration is recorded (so each shot's
length is known) this puts them into media\\ as scene_000_s1.mp4 and so on,
next to the AI clips, where the video assembly picks them up.
"""
import os
import json
import glob
import hashlib
import subprocess

import diagrams
import shot_edits

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
SIDE = "_pc_shots.json"          # what each file was made from, so a re-run only redoes changes


def plan_dir_for(media_dir: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(media_dir)), "server", "plan")


def _stock_video(query: str, out: str, seconds: float, pexels_key: str, pixabay_key: str) -> bool:
    import fetch_media as fm
    url = None
    for key, search in ((pexels_key, fm.search_pexels_video), (pixabay_key, fm.search_pixabay_video)):
        if key and not url:
            try:
                url = search(query, key)
            except Exception as e:  # noqa: BLE001 - try the next source
                print(f"[PC shots] Stock search failed for '{query}': {e}", flush=True)
    if not url:
        return False
    raw = out + ".download"
    try:
        fm.download(url, raw)
        # Same size and frame rate as the AI clips; the assembly fits the length
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", raw, "-t", f"{seconds + 1:.2f}", "-an",
                        "-vf", "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,fps=30,format=yuv420p",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", out],
                       check=True, capture_output=True, creationflags=NO_WINDOW)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[PC shots] Stock clip for '{query}' couldn't be used: {e}", flush=True)
        return False
    finally:
        if os.path.exists(raw):
            os.remove(raw)


def _own_clip(src: str, out: str, seconds: float) -> bool:
    """Your own video (fitted to 1080p) or picture (a slow push-in)."""
    if not src or not os.path.isfile(src):
        return False
    is_image = os.path.splitext(src)[1].lower() in shot_edits.IMAGE_EXTS
    frames = int(round((seconds + 1) * 30))
    vf = ("scale=3840:2160:force_original_aspect_ratio=increase,crop=3840:2160,"
          f"zoompan=z='min(1.0+0.0006*on,1.15)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1920x1080:fps=30,"
          "format=yuv420p") if is_image else         "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,fps=30,format=yuv420p"
    cmd = ["ffmpeg", "-v", "error", "-y"] + (["-loop", "1"] if is_image else []) + ["-i", src,
           "-t", f"{seconds + 1:.2f}", "-an", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", out]
    try:
        subprocess.run(cmd, check=True, capture_output=True, creationflags=NO_WINDOW)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[PC shots] Couldn't use {os.path.basename(src)}: {e}", flush=True)
        return False


def fill(media_dir: str, scene_durations: list, pexels_key: str = None, pixabay_key: str = None) -> dict:
    """Makes every diagram/stock shot that's missing or out of date. Returns counts."""
    plan_dir = plan_dir_for(media_dir)
    done = {"diagram": 0, "stock": 0, "own": 0, "failed": 0}
    if not os.path.isdir(plan_dir):
        return done
    side_path = os.path.join(media_dir, SIDE)
    try:
        with open(side_path, encoding="utf-8") as f:
            made = json.load(f)
    except (OSError, ValueError):
        made = {}
    project_dir = os.path.dirname(os.path.abspath(media_dir))
    # Scenes a presenter speaks: the video is put together without stretching those clips (lip sync)
    speaking = [i for i in range(len(scene_durations))
                if [s.get("kind") for s in shot_edits.scene_plan(project_dir, i).get("shots") or []] == ["presenter"]]
    with open(os.path.join(media_dir, "_presenter.json"), "w", encoding="utf-8") as f:
        json.dump(speaking, f)
    for i in range(len(scene_durations)):
        shots = shot_edits.scene_plan(project_dir, i).get("shots") or []
        if not shots:
            continue
        share = scene_durations[i] / len(shots) + 0.6       # a little extra for the cross-fades
        for j, shot in enumerate(shots):
            kind = shot.get("kind", "ai")
            stem = f"scene_{i:03d}_s{j}"
            out = os.path.join(media_dir, stem + ".mp4")
            if kind not in ("diagram", "stock", "own"):
                if stem in made:          # was a diagram/stock/own shot, now AI again: drop the PC file
                    for old in glob.glob(os.path.join(media_dir, stem + ".*")):
                        os.remove(old)
                    made.pop(stem)
                continue
            what = {"diagram": shot.get("diagram"), "stock": shot.get("stock_query"),
                    "own": shot.get("file")}[kind]
            src = os.path.join(project_dir, what) if kind == "own" and what else None
            stamp = os.path.getmtime(src) if src and os.path.isfile(src) else 0
            key = hashlib.sha1(json.dumps([kind, what, round(share, 1), stamp], sort_keys=True).encode()).hexdigest()[:16]
            if made.get(stem) == key and os.path.isfile(out):
                continue
            for old in glob.glob(os.path.join(media_dir, stem + ".*")):
                os.remove(old)
            ok = False
            if kind == "diagram":
                try:
                    diagrams.render(what, out, share, seed=i)
                    ok = True
                    print(f"[PC shots] Scene {i + 1} shot {j + 1}: {what.get('type')} diagram drawn", flush=True)
                except Exception as e:  # noqa: BLE001
                    print(f"[PC shots] Scene {i + 1} shot {j + 1}: diagram failed ({e})", flush=True)
            elif kind == "own":
                ok = _own_clip(src, out, share)
                print(f"[PC shots] Scene {i + 1} shot {j + 1}: your "
                      f"{'clip' if ok else 'file could not be used'}", flush=True)
            else:
                ok = _stock_video(str(what), out, share, pexels_key, pixabay_key)
                print(f"[PC shots] Scene {i + 1} shot {j + 1}: stock '{what}' "
                      f"{'added' if ok else 'not found - the scene uses its other shots'}", flush=True)
            if ok:
                made[stem] = key
                done[kind] += 1
            else:
                made.pop(stem, None)
                done["failed"] += 1
    with open(side_path, "w", encoding="utf-8") as f:
        json.dump(made, f, indent=1)
    return done
