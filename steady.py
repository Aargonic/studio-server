"""Steady shots: the camera move is worked out here instead of by the video model.

On the cluster a steady shot is animated with the camera held still (see STEADY_* in
server_files/studio_quality.py), because the model warps fine detail whenever it moves the camera.
This file puts the planned push-in / pan / tilt back as an exact, gentle crop of the finished clip:
nothing in the picture can bend, it only gets framed differently over time.
"""
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

from editor_tools import NO_WINDOW

ZOOM = 1.10          # how far a push-in goes, and how much spare picture a pan or tilt has to travel in
NOTE = "_steady.json"   # in the media folder: {"scene_003_s0": {"move": "up", "still": false, "same": 0.83}, ...}
# The warp check. With the camera held still, a good clip stays close to its first picture the whole way
# (measured on real clips: 0.82-0.97 alike). A clip that falls below this has bent or regrown its subject
# (warped clips measure 0.24-0.53), so the video shows its first picture with the camera move instead.
MIN_SAME = 0.55


def move_from(motion: str) -> str:
    """The camera move the planner asked for, as one of: in, out, left, right, up, down."""
    t = str(motion or "").lower()
    for move, pattern in (
            ("out", r"zoom(s|ing)? out|pull(s|ing)?[- ]back|pulls? away|widen"),
            ("right", r"(pan|drift|track|slid)\w*[^.,;]{0,40}\bright\b|left to right"),
            ("left", r"(pan|drift|track|slid)\w*[^.,;]{0,40}\bleft\b|right to left"),
            ("up", r"(tilt|crane|ris)\w*[^.,;]{0,30}\bup(ward)?\b"),
            ("down", r"(tilt|crane|descend)\w*[^.,;]{0,30}\bdown(ward)?\b"),
    ):
        if re.search(pattern, t):
            return move
    return ""


def same_as_start(src: str) -> float:
    """How alike the clip stays to its own first picture: the lowest match of any moment, 1.0 = identical."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", src, "-an", "-filter_complex",
                        "[0:v]fps=3,scale=480:270,format=gray,split[a][b];"
                        "[b]trim=end_frame=1,loop=loop=-1:size=1:start=0[f];[a][f]ssim=shortest=1:stats_file=-",
                        "-f", "null", "-"], capture_output=True, text=True, creationflags=NO_WINDOW)
    scores = [float(x) for x in re.findall(r"All:([0-9.]+)", r.stdout)]
    if r.returncode != 0 or len(scores) < 3:
        raise RuntimeError(r.stderr.strip()[-200:] or "no frames")
    return min(scores[1:])


def load(media_dir: str) -> dict:
    try:
        with open(os.path.join(media_dir, NOTE), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def note(media_dir: str, plan_dir: str, scenes: list, on: bool) -> dict:
    """After the cluster's clips arrive: writes down, for every steady AI shot of these scenes, which camera
    move the video gets and whether the clip passed the warp check. Returns {"shots": n, "stills": n}."""
    notes = load(media_dir)
    todo = []
    for i in scenes:
        for k in [k for k in notes if k.startswith(f"scene_{i:03d}_")]:
            notes.pop(k)
        if not on:
            continue
        try:
            with open(os.path.join(plan_dir, f"scene_{i:03d}.json"), encoding="utf-8") as f:
                shots = json.load(f).get("shots") or []
        except (OSError, ValueError):
            continue
        for j, shot in enumerate(shots):
            stem = f"scene_{i:03d}_s{j}"
            path = os.path.join(media_dir, stem + ".mp4")
            if str(shot.get("kind") or "ai") != "ai" or not os.path.isfile(path):
                continue
            # no camera move asked for: push in and pull back in turn, so the film doesn't feel the same throughout
            move = move_from(shot.get("motion")) or ("in" if (i + j) % 2 == 0 else "out")
            todo.append((stem, path, move))

    def check(t):
        try:
            return round(same_as_start(t[1]), 3)
        except Exception:  # noqa: BLE001 - a clip that can't be measured is used as it is
            return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        for (stem, _, move), same in zip(todo, pool.map(check, todo)):
            notes[stem] = {"move": move, "still": same is not None and same < MIN_SAME, "same": same}
    if notes or os.path.isfile(os.path.join(media_dir, NOTE)):
        with open(os.path.join(media_dir, NOTE), "w", encoding="utf-8") as f:
            json.dump(notes, f, indent=1)
    return {"shots": len(todo), "stills": sum(1 for s, _, _ in todo if notes[s]["still"])}


def _frames(src: str) -> tuple:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                        "stream=nb_read_packets,r_frame_rate,width,height", "-of", "csv=p=0", src],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    w, h, rate, n = r.stdout.strip().split(",")[:4]
    a, _, b = rate.partition("/")
    return int(w), int(h), float(a) / float(b or 1), int(n)


def camera_filter(move: str, frames: int, width: int, height: int, fps: float, big: int = 2) -> str:
    """The ffmpeg filter for one move over `frames` frames. The picture window is placed with sub-pixel
    precision (perspective, cubic), so it glides: zoompan rounds every frame to whole pixels, which made the
    moves tremble. The output has the size of the input. (`width`, `height`, `fps`, `big`: kept for callers.)"""
    n = max(2, frames)
    p = f"(1-cos(PI*in/{n - 1}))/2"                 # 0 -> 1, easing in and out
    z = {"in": f"(1+{ZOOM - 1:.3f}*{p})", "out": f"({ZOOM}-{ZOOM - 1:.3f}*{p})"}.get(move, f"{ZOOM}")
    w, h = f"(W/{z})", f"(H/{z})"                    # the window of the picture that fills the frame
    x, y = f"((W-{w})/2)", f"((H-{h})/2)"
    if move in ("left", "right"):
        x = f"((W-{w})*{p if move == 'right' else f'(1-{p})'})"
    elif move in ("up", "down"):
        y = f"((H-{h})*{p if move == 'down' else f'(1-{p})'})"
    corners = {"x0": x, "y0": y, "x1": f"({x}+{w})", "y1": y,
               "x2": x, "y2": f"({y}+{h})", "x3": f"({x}+{w})", "y3": f"({y}+{h})"}
    return ("perspective=" + ":".join(f"{k}='{v}'" for k, v in corners.items())
            + ":interpolation=cubic:sense=source:eval=frame")


def add_camera(src: str, dst: str, move: str, enc: list = None):
    """Writes `dst`: the clip `src` with the camera move added."""
    w, h, fps, n = _frames(src)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-an", "-vf", camera_filter(move or "in", n, w, h, fps),
           *(enc or ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p"]), dst]
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(f"Couldn't add the camera move: {r.stderr.strip()[-300:]}")
