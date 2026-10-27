"""
Take your own video footage and turn it into a YouTube-ready file:
trims, resizes/pads to a standard resolution (landscape or vertical),
normalizes audio loudness to YouTube's broadcast standard, concatenates
multiple clips if you give more than one, and optionally burns in
auto-generated captions.

Requires ffmpeg on PATH (same one you already installed for the main
pipeline). Uses faster-whisper for captions if --captions is passed.

Usage:
    python edit_my_video.py clip.mp4 --out output/youtube_ready.mp4
    python edit_my_video.py clip1.mp4 clip2.mp4 --format vertical --captions
    python edit_my_video.py clip.mp4 --trim-start 3 --trim-end 5
"""
import os
import sys
import argparse
import subprocess
import tempfile

FORMATS = {
    "landscape": (1920, 1080),
    "vertical": (1080, 1920),   # YouTube Shorts / TikTok / Reels
    "square": (1080, 1080),
}


def run_ffmpeg(args: list, description: str):
    print(f"[Edit] {description}...")
    result = subprocess.run(["ffmpeg", "-y", *args], capture_output=True, text=True)
    if result.returncode != 0:
        print(result.stderr[-3000:])  # tail of ffmpeg's log, usually has the real error
        raise RuntimeError(f"ffmpeg failed during: {description}")


def trim_and_normalize_clip(in_path: str, out_path: str, width: int, height: int,
                             trim_start: float = 0, trim_end: float = None, fps: int = 30):
    """Trim (optional), scale+pad to target resolution without distorting
    aspect ratio, and re-encode to consistent settings so multiple clips
    can be concatenated cleanly."""
    filter_str = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}"
    )
    args = []
    if trim_start:
        args += ["-ss", str(trim_start)]
    args += ["-i", in_path]
    if trim_end:
        duration = trim_end - trim_start if trim_start else trim_end
        args += ["-t", str(duration)]
    args += [
        "-vf", filter_str,
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-c:a", "aac", "-ar", "48000", "-ac", "2",
        out_path,
    ]
    run_ffmpeg(args, f"Processing {os.path.basename(in_path)}")


def concat_clips(clip_paths: list, out_path: str, list_file: str):
    with open(list_file, "w", encoding="utf-8") as f:
        for p in clip_paths:
            # ffmpeg's concat demuxer needs forward slashes / escaped paths
            f.write(f"file '{os.path.abspath(p).replace(chr(92), '/')}'\n")
    run_ffmpeg(["-f", "concat", "-safe", "0", "-i", list_file, "-c", "copy", out_path],
               "Concatenating clips")


def finalize(in_path: str, out_path: str, srt_path: str = None):
    """Final pass: normalize loudness to -14 LUFS (YouTube's target),
    optionally burn in captions, and ensure the file is web/YouTube ready
    (yuv420p, faststart moov atom)."""
    audio_filter = "loudnorm=I=-14:TP=-1.5:LRA=11"

    args = ["-i", in_path]
    if srt_path:
        # ffmpeg's subtitles filter needs forward slashes and escaped colons on Windows
        srt_escaped = os.path.abspath(srt_path).replace("\\", "/").replace(":", "\\:")
        video_filter = f"subtitles='{srt_escaped}':force_style='FontSize=20,Outline=2'"
        args += ["-vf", video_filter, "-af", audio_filter,
                 "-c:v", "libx264", "-preset", "medium", "-crf", "18"]
    else:
        args += ["-af", audio_filter, "-c:v", "libx264", "-preset", "medium", "-crf", "18"]

    args += ["-c:a", "aac", "-ar", "48000", "-pix_fmt", "yuv420p",
              "-movflags", "+faststart", out_path]
    run_ffmpeg(args, "Normalizing audio and finalizing" + (" with captions" if srt_path else ""))


def edit_video(input_paths: list, out_path: str, video_format: str = "landscape",
                trim_start: float = 0, trim_end: float = None,
                captions: bool = False, whisper_model: str = "large-v3"):
    width, height = FORMATS[video_format]
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        processed = []
        for i, path in enumerate(input_paths):
            temp_out = os.path.join(tmp, f"clip_{i:03d}.mp4")
            trim_and_normalize_clip(path, temp_out, width, height, trim_start, trim_end)
            processed.append(temp_out)

        if len(processed) > 1:
            concatenated = os.path.join(tmp, "concatenated.mp4")
            list_file = os.path.join(tmp, "list.txt")
            concat_clips(processed, concatenated, list_file)
        else:
            concatenated = processed[0]

        srt_path = None
        if captions:
            print("[Edit] Extracting audio for caption generation...")
            audio_path = os.path.join(tmp, "audio.wav")
            run_ffmpeg(["-i", concatenated, "-vn", "-ar", "16000", "-ac", "1", audio_path],
                       "Extracting audio")
            from captions_whisper import generate_captions
            generate_captions(audio_path, tmp, model_size=whisper_model)
            srt_path = os.path.join(tmp, "captions.srt")

        finalize(concatenated, out_path, srt_path)

    print(f"[Edit] Done! YouTube-ready video: {out_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("inputs", nargs="+", help="One or more video files to edit/combine")
    parser.add_argument("--out", default="output/youtube_ready.mp4")
    parser.add_argument("--format", choices=list(FORMATS.keys()), default="landscape")
    parser.add_argument("--trim-start", type=float, default=0,
                         help="Seconds to trim off the start of each clip")
    parser.add_argument("--trim-end", type=float, default=None,
                         help="Total seconds to keep from trim-start onward (not absolute end time)")
    parser.add_argument("--captions", action="store_true",
                         help="Auto-transcribe and burn in captions")
    parser.add_argument("--whisper-model", default="large-v3")
    args = parser.parse_args()

    edit_video(args.inputs, args.out, args.format, args.trim_start,
               args.trim_end, args.captions, args.whisper_model)
