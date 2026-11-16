"""Steady shots: the camera move is worked out here instead of by the video model.

On the cluster a steady shot is animated with the camera held still (see STEADY_* in
server_files/studio_quality.py), because the model warps fine detail whenever it moves the camera.
This file puts the planned push-in / pan / tilt back as an exact, gentle crop of the finished clip:
nothing in the picture can bend, it only gets framed differently over time.
"""
import re
import subprocess

from editor_tools import NO_WINDOW

ZOOM = 1.10          # how far a push-in goes, and how much spare picture a pan or tilt has to travel in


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
    return "in"


def _frames(src: str) -> tuple:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                        "stream=nb_read_packets,r_frame_rate,width,height", "-of", "csv=p=0", src],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    w, h, rate, n = r.stdout.strip().split(",")[:4]
    a, _, b = rate.partition("/")
    return int(w), int(h), float(a) / float(b or 1), int(n)


def camera_filter(move: str, frames: int, width: int, height: int, fps: float) -> str:
    """The ffmpeg filter for one move over `frames` frames. The clip is enlarged first so the
    crop glides instead of stepping from pixel to pixel."""
    n = max(2, frames)
    p = f"(1-cos(PI*on/{n - 1}))/2"                 # 0 -> 1, easing in and out
    cx, cy = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
    z, x, y = f"{ZOOM}", cx, cy
    if move == "in":
        z = f"1+{ZOOM - 1:.3f}*{p}"
    elif move == "out":
        z = f"{ZOOM}-{ZOOM - 1:.3f}*{p}"
    elif move in ("left", "right"):
        x = f"(iw-iw/zoom)*{p if move == 'right' else f'(1-{p})'}"
    elif move in ("up", "down"):
        y = f"(ih-ih/zoom)*{p if move == 'down' else f'(1-{p})'}"
    return (f"scale={width * 2}:{height * 2}:flags=lanczos,"
            f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={width}x{height}:fps={fps:g}")


def add_camera(src: str, dst: str, move: str, enc: list = None):
    """Writes `dst`: the clip `src` with the camera move added."""
    w, h, fps, n = _frames(src)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-an", "-vf", camera_filter(move, n, w, h, fps),
           *(enc or ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p"]), dst]
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(f"Couldn't add the camera move: {r.stderr.strip()[-300:]}")
