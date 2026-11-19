"""
Step 3: Media + Narration (+ on-screen text, captions) -> Final video

Builds the video with ffmpeg:

  1. Each scene becomes a 1920x1080 (or 3840x2160 for 4K), 30 fps piece exactly as long as its
     narration (so picture and voice stay in sync):
       - AI/stock video clips are motion-smoothed: Wan makes 16 fps clips,
         so frames are interpolated up to 30 fps (skipped when ComfyUI's
         FILM interpolation already made the clip 48 fps), and a clip shorter than its
         scene is slowed down a little (at most 1.5x) instead of looping.
         If it still has to repeat, it plays forwards then backwards
         ("ping-pong") instead of jumping back to the start.
       - Photos get a slow Ken Burns zoom.
  2. Scenes dissolve into each other (crossfade) instead of hard cuts.
  3. On-screen text from the script (titles, dates, places) is drawn on top,
     sharp and readable, fading in and out. Captions are burned in only if
     asked for.
  4. The narration is added.

If you don't have per-scene media yet, run with --placeholder to use
coloured backgrounds and test the pipeline end to end.
"""
import os
import re
import sys
import glob
import json
import shutil
import argparse
import subprocess
from concurrent.futures import ThreadPoolExecutor

W, H, FPS = 1920, 1080, 30
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p",
       "-r", str(FPS), "-video_track_timescale", "15360"]
MAX_SLOWDOWN = 1.5
STEADY = {}     # steady shots of the video being put together (media/_steady.json): their computed camera moves
# The finished video gets a slower, higher-quality encode than the working pieces.
# The bitrate cap keeps film grain (random every frame) from ballooning the file:
# 25 Mbit/s at 1080p looks the same as 90+ and is still twice what YouTube asks for.
MASTER_ENC = ["-c:v", "libx264", "-preset", "slow", "-crf", "19", "-tune", "film", "-profile:v", "high",
              "-maxrate", "25M", "-bufsize", "50M",
              "-pix_fmt", "yuv420p", "-r", str(FPS), "-g", str(FPS * 2), "-bf", "3"]
SMOOTH_FILTER = "minterpolate=fps=30:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
RESOLUTIONS = {"1080p": (1920, 1080), "4k": (3840, 2160)}


def _fit():
    sharpen = ",unsharp=5:5:0.35" if W > 1920 else ""     # crisp edges after a 2x enlarge
    return (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={W}:{H}{sharpen},setsar=1")


def set_resolution(name: str = "1080p"):
    """Output size for everything that follows: "1080p" or "4k"."""
    global W, H
    W, H = RESOLUTIONS.get(str(name).lower(), RESOLUTIONS["1080p"])


def _ffmpeg():
    return shutil.which("ffmpeg") or "ffmpeg"


def _ffprobe():
    return shutil.which("ffprobe") or "ffprobe"


def run(args, cwd=None):
    out = subprocess.run([_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", *args],
                         capture_output=True, text=True, errors="replace", cwd=cwd,
                         creationflags=NO_WINDOW)
    if out.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + (out.stderr.strip()[-700:] or "unknown error"))


def fps_of(path: str) -> float:
    out = subprocess.run([_ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=avg_frame_rate", "-of", "default=nw=1:nk=1", path],
                         capture_output=True, text=True, creationflags=NO_WINDOW)
    try:
        num, den = out.stdout.strip().split("/")
        return float(num) / float(den)
    except (ValueError, ZeroDivisionError):
        return 0.0


def duration_of(path: str) -> float:
    out = subprocess.run([_ffprobe(), "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", path], capture_output=True, text=True,
                         creationflags=NO_WINDOW)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


# --------------------------------------------------------------- scenes --

def smooth_clip(src: str, need: float, cache_dir: str, smooth: bool = True) -> tuple:
    """A 30 fps version of a clip, slowed down a little if it's shorter than
    the scene needs. Cached, so re-assembling is quick. Returns (path, length)."""
    length = duration_of(src) or 2.0
    factor = min(MAX_SLOWDOWN, max(1.0, need / length))
    factor = round(factor * 20) / 20       # steps of 0.05, so the cache gets reused
    os.makedirs(cache_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(src))[0]
    tag = f"{int(os.path.getmtime(src))}_{factor:.2f}_{'s' if smooth else 'p'}b"
    out = os.path.join(cache_dir, f"{stem}_{tag}.mp4")
    if not os.path.isfile(out):
        for old in glob.glob(os.path.join(cache_dir, f"{stem}_*.mp4")):
            os.remove(old)
        # Already fluid (e.g. 48 fps from FILM, even slowed 1.5x): a plain frame-rate change is enough, and
        # much faster than minterpolate. Neighbouring frames are blended rather than dropped: dropping 48 -> 30
        # keeps 1, then 2, then 1 frames... so motion in the clip moves in uneven steps (measured on all 61 Solar
        # clips: the most trembly shot 0.13 -> 0.09 px, average -21%).
        fluid = fps_of(src) / factor >= FPS - 1
        vf = f"setpts={factor:.3f}*PTS," + (SMOOTH_FILTER if smooth and not fluid else f"framerate=fps={FPS}")
        part = out[:-4] + ".part.mp4"       # a stopped run can't leave a broken cache file
        try:
            run(["-i", src, "-an", "-vf", vf, *ENC, part])
        except RuntimeError:
            run(["-i", src, "-an", "-vf", f"setpts={factor:.3f}*PTS,fps={FPS}", *ENC, part])
        os.replace(part, out)
    return out, duration_of(out)


def scene_piece(i: int, media: str, length: float, out: str, cache_dir: str,
                smooth: bool = True):
    """Render scene i as a W x H piece of exactly `length` seconds."""
    t = f"{length:.3f}"
    if media is None:  # placeholder colour
        colors = ["0x1e1e3c", "0x3c1e1e", "0x1e3c1e", "0x3c3c1e"]
        run(["-f", "lavfi", "-i", f"color=c={colors[i % len(colors)]}:s={W}x{H}:r={FPS}",
             "-t", t, *ENC, out])
        return
    ext = os.path.splitext(media)[1].lower()
    # A steady shot: the AI held the camera still, the planned push-in / pan is added here as an exact crop
    st = STEADY.get(os.path.splitext(os.path.basename(media))[0]) if ext in VIDEO_EXTS else None
    cam = ""
    if st:
        import steady
        cam = "," + steady.camera_filter(st.get("move") or "in", max(2, int(round(length * FPS))), W, H, FPS,
                                         2 if W <= 1920 else 1)
        if st.get("still"):         # failed the warp check: its first picture, with the camera move
            os.makedirs(cache_dir, exist_ok=True)
            still = os.path.join(cache_dir, f"_still_{i:03d}_{os.path.basename(media)}.png")
            run(["-i", media, "-frames:v", "1", "-update", "1", still])
            run(["-loop", "1", "-framerate", str(FPS), "-t", t, "-i", still, "-vf", _fit() + cam + ",setsar=1",
                 "-an", *ENC, out])
            os.remove(still)
            return
    if ext in VIDEO_EXTS:
        clip, clip_len = smooth_clip(media, length, cache_dir, smooth)
        if clip_len + 0.05 >= length:
            run(["-i", clip, "-t", t, "-vf", _fit() + cam, "-an", *ENC, out])
        else:
            # Ping-pong: forwards, then backwards, repeated - no jump back to the start
            run(["-stream_loop", "-1", "-i", clip, "-filter_complex",
                 f"[0:v]trim=duration={clip_len:.3f},setpts=PTS-STARTPTS,split[f][r];"
                 f"[r]reverse[b];[f][b]concat=n=2:v=1,{_fit()}[v]",
                 "-map", "[v]", "-an", *ENC, os.path.join(cache_dir, f"_pp_{i:03d}.mp4")])
            run(["-stream_loop", "-1", "-i", os.path.join(cache_dir, f"_pp_{i:03d}.mp4"),
                 "-t", t, *(["-vf", cam[1:]] if cam else []), "-an", *ENC, out])
            os.remove(os.path.join(cache_dir, f"_pp_{i:03d}.mp4"))
        return
    # A still photo: slow Ken Burns push-in (rendered big first so it isn't jittery)
    frames = max(1, int(round(length * FPS)))
    run(["-loop", "1", "-framerate", str(FPS), "-t", t, "-i", media, "-vf",
         f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},"
         f"zoompan=z='1+0.08*on/{frames}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
         f":d=1:s={W}x{H}:fps={FPS},setsar=1",
         "-frames:v", str(frames), *ENC, out])


def presenter_piece(media: str, length: float, out: str, lead: float):
    """A presenter speaking the narration: played at its own speed (never slowed or looped, or the lips
    would drift), starting `lead` seconds in - the first frame is held until then, the last one after."""
    run(["-i", media, "-an", "-vf",
         f"fps={FPS},tpad=start_mode=clone:start_duration={max(0.0, lead):.3f}:stop_mode=clone:stop_duration=60,{_fit()}",
         "-t", f"{length:.3f}", *ENC, out])


def find_media(media_dir: str, i: int):
    """Scene i's media: a list of shots (scene_000_s0.mp4, scene_000_s1.mp4 ...)
    when the cluster made several, otherwise the single scene_000.* file."""
    shots = []
    for path in glob.glob(os.path.join(media_dir, f"scene_{i:03d}_s*.*")):
        tail = os.path.basename(path)[len(f"scene_{i:03d}_s"):].split(".")[0]
        if tail.isdigit() and os.path.splitext(path)[1].lower() in VIDEO_EXTS:
            shots.append((int(tail), path))
    if shots:
        return [p for _, p in sorted(shots)]
    matches = sorted(glob.glob(os.path.join(media_dir, f"scene_{i:03d}.*")))
    return matches[0] if matches else None


def multi_shot_piece(i: int, shots: list, length: float, out: str, cache_dir: str, smooth: bool):
    """A scene made of several shots: each gets an equal share of the scene,
    joined with straight cuts like an edited film."""
    total = max(len(shots), int(round(length * FPS)))
    share = [total // len(shots)] * len(shots)
    share[-1] += total - sum(share)
    parts = []
    for k, (shot, frames) in enumerate(zip(shots, share)):
        part = out[:-4] + f"_part{k}.mp4"
        scene_piece(i, shot, (frames + 2) / FPS, part, cache_dir, smooth)
        parts.append((part, frames))
    inputs, chain = [], []
    for k, (part, frames) in enumerate(parts):
        inputs += ["-i", part]
        chain.append(f"[{k}:v]trim=start_frame=0:end_frame={frames},setpts=PTS-STARTPTS[p{k}]")
    chain.append("".join(f"[p{k}]" for k in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0[v]")
    run([*inputs, "-filter_complex", ";".join(chain), "-map", "[v]", "-an", *ENC, out])
    for part, _ in parts:
        try:
            os.remove(part)
        except OSError:
            pass


# ---------------------------------------------------------- on-screen text --

def schedule_text(cues: list, starts: list, durations: list, speech: list = None) -> list:
    """When each piece of on-screen text shows: from just after its scene
    starts, for long enough to read (never past the scene), one at a time."""
    timed = []
    by_scene = {}
    for c in cues:
        by_scene.setdefault(c["scene"], []).append(c)
    for scene, items in sorted(by_scene.items()):
        if scene >= len(starts):
            continue
        t = starts[scene] + 0.4
        end_scene = starts[scene] + durations[scene] - 0.3
        items = sorted(items, key=lambda c: 0 if c["kind"] == "title" else 1)
        share = (end_scene - t) / len(items) - 0.3        # split the scene if it's busy
        for c in items:
            words = len(" ".join(c["lines"]).split())
            want = min(max(2.5, min(6.0, 1.8 + 0.32 * words)), max(1.8, share))
            if t + 1.5 > end_scene:
                break
            timed.append(dict(c, start=round(t, 3), end=round(min(t + want, end_scene), 3)))
            t += want + 0.3
    return timed


def _srt_time(t: float) -> str:
    h, rem = divmod(max(0.0, t), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s % 1) * 1000)):03d}"


def _ass_time(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def write_ass(captions: list, path: str, width: int = 1920, height: int = 1080):
    """Animated captions: 1-3 words at a time, big and bold near the bottom, the word
    being spoken in gold (like Shorts/CapCut captions)."""
    words = [w for c in captions for w in (c.get("words") or [])]
    if not words:      # no word timings: one event per caption line
        words = [{"word": c["text"], "start": c["start"], "end": c["end"]} for c in captions]
    groups, cur = [], []
    for k, w in enumerate(words):
        cur.append(w)
        nxt = words[k + 1] if k + 1 < len(words) else None
        if (nxt is None or len(cur) >= 3 or w["word"].endswith((".", "?", "!", ",", ":", ";"))
                or len(" ".join(x["word"] for x in cur)) > 18 or nxt["start"] - w["end"] > 0.6):
            groups.append(cur)
            cur = []
    size = int(round(height * 0.072))
    esc = lambda s: s.replace("\\", "\\\\").replace("{", "(").replace("}", ")")  # noqa: E731
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
             "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
             "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
             "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
             "Alignment, MarginL, MarginR, MarginV, Encoding",
             f"Style: Pop,Arial Black,{size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H96000000,-1,0,0,0,100,100,1,0,1,"
             f"{max(3, size // 14)},{max(2, size // 22)},2,120,120,{int(height * 0.13)},1", "",
             "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for g in groups:
        end_g = g[-1]["end"] + 0.15
        for k, w in enumerate(g):
            start = w["start"]
            end = g[k + 1]["start"] if k + 1 < len(g) else end_g
            if end - start < 0.05:
                continue
            text = " ".join(("{\\c&H0057C8FF&\\fscx108\\fscy108}" + esc(x["word"]) + "{\\r}") if n == k else esc(x["word"])
                            for n, x in enumerate(g))
            pop = "{\\fad(60,0)}" if k == 0 else ""
            lines.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Pop,,0,0,0,,{pop}{text}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def write_srt(captions: list, path: str):
    with open(path, "w", encoding="utf-8") as f:
        for n, c in enumerate(captions, 1):
            f.write(f"{n}\n{_srt_time(c['start'])} --> {_srt_time(c['end'])}\n{c['text'].strip()}\n\n")


# ------------------------------------------------------------- assembly --

def assemble(scene_durations: list, media_dir: str, narration_path: str,
             captions: list, out_path: str, placeholder: bool = False,
             burn_captions: bool = False, smooth: bool = True, crossfade: float = 0.5,
             text_cues: list = None, workers: int = None, resolution: str = "1080p",
             grade: str = None, grain: float = 0.0, caption_style: str = "plain"):
    set_resolution(resolution)
    n = len(scene_durations)
    if n == 0:
        raise ValueError("There are no scenes to put together.")
    out_dir = os.path.dirname(out_path) or "."
    work = os.path.join(out_dir, "_assemble")
    cache = os.path.join(media_dir, "_smooth")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)

    # Everything is placed on one frame grid, so the picture can't drift away
    # from the narration however many scenes there are. Each scene's piece
    # runs half a crossfade into its neighbours, so the dissolves don't
    # shorten the video.
    d = max(0.0, min(float(crossfade or 0), min(scene_durations) * 0.8, 1.5)) if n > 1 else 0.0
    hf = int(round(d / 2 * FPS))                      # half a dissolve, in frames
    grid = [int(round(sum(scene_durations[:i]) * FPS)) for i in range(n + 1)]
    base = [grid[i] - (hf if i > 0 else 0) for i in range(n)]        # piece i's first frame
    last = [grid[i + 1] + (hf if i < n - 1 else 0) for i in range(n)]
    lengths = [(last[i] - base[i] + 2) / FPS for i in range(n)]      # +2 frames of margin
    pieces = [os.path.join(work, f"scene_{i:03d}.mp4") for i in range(n)]

    import steady
    STEADY.clear()
    if not placeholder:
        STEADY.update(steady.load(media_dir))
    speaking, lead_in = set(), {}
    try:     # presenter scenes (pc_shots.fill lists them) and when their words start
        with open(os.path.join(media_dir, "_presenter.json"), encoding="utf-8") as f:
            speaking = {int(x) for x in json.load(f)}
        with open(os.path.join(os.path.dirname(narration_path), "timeline.json"), encoding="utf-8") as f:
            tl = json.load(f)
        lead_in = {i: max(0.0, tl["speech"][i][0] - tl["starts"][i]) for i in range(min(n, len(tl["speech"])))}
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        pass

    def make(i):
        media = None if placeholder else find_media(media_dir, i)
        if i in speaking and isinstance(media, list) and media:
            presenter_piece(media[0], lengths[i], pieces[i], (grid[i] - base[i]) / FPS + lead_in.get(i, 0.0))
            return i
        if media is None and not placeholder:
            print(f"[Assemble] No media found for scene {i}, using a placeholder.", flush=True)
        if isinstance(media, list):
            if len(media) > 1:
                multi_shot_piece(i, media, lengths[i], pieces[i], cache, smooth)
                return i
            media = media[0]
        scene_piece(i, media, lengths[i], pieces[i], cache, smooth)
        return i

    workers = workers or max(1, min(6 if W <= 1920 else 3, (os.cpu_count() or 2) // 2))
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for _ in pool.map(make, range(n)):
            done += 1
            print(f"[Assemble] Scene {done}/{n} ready", flush=True)

    def cut(src, first_frame, frames, dst):
        run(["-i", src, "-vf", f"trim=start_frame={first_frame}:end_frame={first_frame + frames},"
             f"setpts=PTS-STARTPTS", "-an", *ENC, dst])

    parts = []
    for i in range(n):
        g0 = grid[i] + (hf if i > 0 else 0)
        g1 = grid[i + 1] - (hf if i < n - 1 else 0)
        if i > 0 and hf:
            xf = os.path.join(work, f"xf_{i:03d}.mp4")
            a0 = grid[i] - hf - base[i - 1]
            run(["-i", pieces[i - 1], "-i", pieces[i], "-filter_complex",
                 f"[0:v]trim=start_frame={a0}:end_frame={a0 + 2 * hf},setpts=PTS-STARTPTS[a];"
                 f"[1:v]trim=start_frame=0:end_frame={2 * hf},setpts=PTS-STARTPTS[b];"
                 f"[a][b]xfade=transition=fade:duration={(2 * hf - 1) / FPS:.4f}:offset=0[v]",
                 "-map", "[v]", "-frames:v", str(2 * hf), "-an", *ENC, xf])
            parts.append(xf)
        if g1 > g0:
            body = os.path.join(work, f"body_{i:03d}.mp4")
            cut(pieces[i], g0 - base[i], g1 - g0, body)
            parts.append(body)
    with open(os.path.join(work, "list.txt"), "w", encoding="utf-8") as f:
        for p in parts:
            f.write(f"file '{os.path.basename(p)}'\n")
    joined = os.path.join(work, "joined.mp4")
    run(["-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", "joined.mp4"], cwd=work)
    print("[Assemble] Scenes joined", flush=True)

    # One colour grade (a Studio look) and fine film grain over the whole film,
    # so clips made separately feel like one piece. Runs from the Studio folder
    # because LUT files are referenced relative to it.
    picture = "joined.mp4"
    looks_chain = ""
    if grade and grade != "none":
        try:
            import looks
            looks_chain = looks.filter_chain(looks.get_preset(grade))
            looks_root = looks.ROOT
        except Exception as e:  # noqa: BLE001 - a missing preset shouldn't stop the video
            print(f"[Assemble] Colour grade '{grade}' skipped: {e}", flush=True)
            looks_chain = ""
    grain_chain = f"noise=alls={max(1, min(20, int(round(grain))))}:allf=t" if grain else ""
    if looks_chain or grain_chain:
        vf = ",".join(x for x in (looks_chain, grain_chain, "format=yuv420p") if x)
        graded = os.path.join(work, "graded.mp4")
        run(["-i", os.path.abspath(joined), "-vf", vf, "-an",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p",
             "-r", str(FPS), os.path.abspath(graded)], cwd=looks_root if looks_chain else None)
        picture = "graded.mp4"
        print("[Assemble] Colour grade applied" + (" with film grain" if grain_chain else ""), flush=True)

    # Final pass: on-screen text, captions, narration
    starts = [sum(scene_durations[:i]) for i in range(n)]
    timed = schedule_text(text_cues or [], starts, scene_durations)
    inputs = ["-i", picture, "-i", os.path.abspath(narration_path)]
    chain, last = [], "[0:v]"
    import onscreen
    for k, c in enumerate(timed):
        png = os.path.join(work, f"text_{k:02d}.png")
        onscreen.render_png(c["lines"], c["kind"], png)
        inputs += ["-loop", "1", "-framerate", str(FPS), "-i", os.path.basename(png)]
        idx = k + 2
        dur = c["end"] - c["start"]
        size = f"scale={W}:{H}:flags=lanczos," if W != 1920 else ""   # text is drawn at 1080p
        chain.append(f"[{idx}:v]format=rgba,{size}trim=duration={dur:.3f},"
                     f"fade=t=in:st=0:d=0.5:alpha=1,fade=t=out:st={max(0.0, dur - 0.6):.3f}:d=0.6:alpha=1,"
                     f"setpts=PTS-STARTPTS+{c['start']:.3f}/TB[t{k}]")
        chain.append(f"{last}[t{k}]overlay=0:0:eof_action=pass[v{k}]")
        last = f"[v{k}]"
    if captions and burn_captions and caption_style == "animated":
        write_ass(captions, os.path.join(work, "captions.ass"), W, H)
        chain.append(f"{last}ass=captions.ass[vc]")
        last = "[vc]"
    elif captions and burn_captions:
        write_srt(captions, os.path.join(work, "captions.srt"))
        chain.append(f"{last}subtitles=captions.srt:force_style='Fontsize=22,Outline=2,"
                     f"MarginV=40'[vc]")
        last = "[vc]"
    args = list(inputs)
    master = list(MASTER_ENC)
    if W > 1920:
        master[master.index("slow")] = "medium"      # 4K: 'slow' would take hours on a PC
        master[master.index("25M")], master[master.index("50M")] = "60M", "120M"
    if grain_chain:
        master[master.index("film")] = "grain"       # keeps the grain instead of smoothing it away
    if chain:
        args += ["-filter_complex", ";".join(chain), "-map", last, *master]
    else:
        args += ["-map", "0:v", *master]
    args += ["-map", "1:a", "-c:a", "aac", "-b:a", "256k", "-shortest",
             "-movflags", "+faststart", os.path.abspath(out_path)]
    os.makedirs(out_dir, exist_ok=True)
    run(args, cwd=work)
    shutil.rmtree(work, ignore_errors=True)
    if timed:
        print(f"[Assemble] Added {len(timed)} piece(s) of on-screen text", flush=True)
    print(f"[Assemble] Final video written to {out_path} ({W}x{H})", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio-dir", default="output/audio")
    parser.add_argument("--captions-dir", default="output/captions")
    parser.add_argument("--media-dir", default="media")
    parser.add_argument("--out", default="output/final_video.mp4")
    parser.add_argument("--script", default=None, help="The clean script (for its on-screen text)")
    parser.add_argument("--placeholder", action="store_true",
                        help="Use color placeholders instead of real media")
    parser.add_argument("--captions", action="store_true",
                        help="Burn in captions from captions.json (off by default)")
    parser.add_argument("--no-captions", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-smooth", action="store_true", help="Skip motion smoothing")
    parser.add_argument("--crossfade", type=float, default=0.5,
                        help="Seconds of dissolve between scenes (0 = hard cuts)")
    parser.add_argument("--resolution", choices=list(RESOLUTIONS), default="1080p")
    parser.add_argument("--grade", default=None, help="A Studio look (preset key) over the whole video")
    parser.add_argument("--grain", type=float, default=0, help="Film grain strength (0 = none, 4-8 subtle)")
    args = parser.parse_args()

    with open(os.path.join(args.audio_dir, "scene_durations.json")) as f:
        scene_durations = json.load(f)
    captions = []
    if args.captions:
        with open(os.path.join(args.captions_dir, "captions.json")) as f:
            captions = json.load(f)
    text_cues = []
    if args.script:
        import onscreen
        text_cues = onscreen.load(args.script)
    assemble(scene_durations, args.media_dir, os.path.join(args.audio_dir, "narration.wav"),
             captions, args.out, args.placeholder, args.captions,
             smooth=not args.no_smooth, crossfade=args.crossfade, text_cues=text_cues,
             resolution=args.resolution, grade=args.grade, grain=args.grain)
