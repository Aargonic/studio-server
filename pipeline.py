"""
Full pipeline: script.txt -> narration -> final video

Captions are OFF by default - nothing is transcribed and no text is
burned into the video. Pass --captions if you ever want them back for a
particular run.

By default, visuals are AI-generated with Wan2.1 (via a local ComfyUI
server), seeded with a matching reference photo pulled from Pexels/
Pixabay/Archive.org so the generation is grounded in something real
rather than a blind text prompt. If ComfyUI isn't running or generation
fails for a scene, that scene falls back to using the reference photo
itself as the visual - stock media never gets used as the primary visual
unless you explicitly ask for the old behavior with --stock-primary.

Usage:
    python pipeline.py example_script.txt --placeholder       # no ComfyUI/media needed, tests the pipeline
    python pipeline.py my_script.txt --auto-media              # AI-generate visuals (default), image-seeded
    python pipeline.py my_script.txt --auto-media --no-reference   # AI-generate from text prompts only
    python pipeline.py my_script.txt --auto-media --stock-primary  # legacy: stock/archive media as visuals
    python pipeline.py my_script.txt --media-dir media          # use your own already-placed media
    python pipeline.py my_script.txt --captions                 # opt back in to burned-in captions for one run
    python pipeline.py my_script.txt --music script             # music from the script's cues (default)
    python pipeline.py my_script.txt --music one --music-track "Calm Piano.mp3"
    python pipeline.py my_script.txt --music off

Music: put your songs in the music folder (or use Studio's Music library).
Music cues in the script ([MUSIC: tense strings], "Cinematic music playing."
and so on) are saved next to the clean script as <script>.music.json by
Studio / prepare_script.py and are followed automatically.
"""
import argparse
import os

from tts_kokoro import generate_narration
from assemble_video import assemble, write_srt
import pc_shots
from fetch_media import fetch_all
import music
import onscreen


def run(script_path: str, out_root: str = "output", media_dir: str = "media",
        voice: str = "af_heart", whisper_model: str = "large-v3",
        placeholder: bool = False, auto_media: bool = False,
        media_type: str = "photo", pexels_api_key: str = None,
        pixabay_api_key: str = None, captions_on: bool = False,
        no_archive: bool = False, stock_primary: bool = False,
        no_reference: bool = False, comfyui_fallback: bool = False,
        comfyui_url: str = "http://127.0.0.1:8188",
        comfyui_workflow: str = "wan_i2v_workflow.json", style: str = "documentary",
        music_mode: str = "script", music_track: str = None,
        music_dir: str = music.DEFAULT_MUSIC_DIR, clip_frames: int = None,
        smooth: bool = True, crossfade: float = 0.5, upscale: str = "off",
        resolution: str = "1080p", grade: str = None, grain: float = 0.0,
        sfx_level: str = "medium", subtitles: bool = False, caption_style: str = "plain"):

    audio_dir = os.path.join(out_root, "audio")
    captions_dir = os.path.join(out_root, "captions")
    final_path = os.path.join(out_root, "final_video.mp4")

    if auto_media and not placeholder:
        mode = "stock/archive media" if stock_primary else "Wan AI generation"
        print(f"=== Fetching visuals ({mode}) ===")
        fetch_all(script_path, media_dir, pexels_api_key, media_type,
                  pixabay_api_key, use_archive=not no_archive,
                  ai_primary=not stock_primary, use_reference=not no_reference,
                  comfyui_fallback=comfyui_fallback, comfyui_url=comfyui_url,
                  comfyui_workflow=comfyui_workflow, style=style, clip_frames=clip_frames,
                  upscale=upscale, ai_smooth=smooth)
        print()

    # Decide the music first: songs that play on their own need a pause
    # in the narration, which has to be known before it's recorded.
    music_plan = {"segments": [], "pauses": {}}
    if music_mode != "off":
        with open(script_path, encoding="utf-8-sig") as f:
            n_scenes = len([s for s in f.read().split("\n\n") if s.strip()])
        library = music.load_library(music_dir)
        cues = music.load_cues(script_path)
        music_plan = music.plan(cues, n_scenes, library, music_mode, music_track)
        if music_plan["segments"]:
            print("=== Music ===")
            for line in music.describe_plan(music_plan["segments"]):
                print(f"[Music] {line}")
            print()
        elif music_mode == "script" and cues and not library:
            print("[Music] The script has music cues, but the music folder is empty - "
                  "add songs to use them.\n")
        elif music_mode == "one" and not library:
            print("[Music] No songs in the music folder, so no music this time.\n")

    print("=== Generating narration ===")
    tts_result = generate_narration(script_path, audio_dir, voice=voice,
                                    pauses=music_plan["pauses"])

    # Diagram and stock shots the cluster's planner left for this PC (Best quality)
    if os.path.isdir(pc_shots.plan_dir_for(media_dir)):
        made = pc_shots.fill(media_dir, tts_result["scene_durations"],
                             pexels_api_key or os.environ.get("PEXELS_API_KEY"),
                             pixabay_api_key or os.environ.get("PIXABAY_API_KEY"))
        if any(made.values()):
            missed = f", {made['failed']} not made" if made["failed"] else ""
            print(f"[PC shots] {made['diagram']} diagram(s), {made['stock']} stock clip(s), "
                  f"{made['own']} of your own{missed}")

    captions = []
    if captions_on or subtitles:
        # Only load Whisper when captions or a subtitle file are asked for, so
        # other runs never touch faster-whisper / CUDA libraries at all.
        from captions_whisper import generate_captions
        print("\n=== Generating captions ===")
        captions = generate_captions(tts_result["narration_path"], captions_dir,
                                      model_size=whisper_model,
                                      script_text=" ".join(tts_result["scene_texts"]))

    print("\n=== Assembling video ===")
    assemble(
        scene_durations=tts_result["scene_durations"],
        media_dir=media_dir,
        narration_path=tts_result["narration_path"],
        captions=captions,
        out_path=final_path,
        placeholder=placeholder,
        burn_captions=captions_on,
        smooth=smooth,
        crossfade=crossfade,
        text_cues=onscreen.load(script_path),
        resolution=resolution,
        grade=grade,
        grain=grain,
        caption_style=caption_style,
    )

    # Sound effects made on the cluster (media/sfx/scene_000.flac ...): one bed per
    # scene, starting with the scene, ducked under the narration like the music
    timeline = tts_result["timeline"]
    sfx_segments = []
    sfx_dir = os.path.join(media_dir, "sfx")
    if sfx_level != "off" and os.path.isdir(sfx_dir):
        durs = tts_result["scene_durations"]
        for i, start in enumerate(timeline.get("starts", [])):
            path = next((os.path.join(sfx_dir, f) for f in sorted(os.listdir(sfx_dir))
                         if f.startswith(f"scene_{i:03d}.")), None)
            if path and i < len(durs):
                try:
                    lufs = music.loudness(path)
                except Exception:  # noqa: BLE001
                    lufs = -20.0
                sfx_segments.append({"kind": "sfx", "path": path, "start": float(start),
                                     "end": float(start) + float(durs[i]) + 0.4,
                                     "lufs": lufs if lufs > -70 else -20.0, "level": sfx_level})
    timed = music.timed_segments(music_plan["segments"], timeline) if music_plan["segments"] else []
    if timed or sfx_segments:
        print("\n=== Adding music ===")
        mixed = final_path + ".music.mp4"
        music.mix(final_path, timed + sfx_segments, timeline["speech"], mixed)
        os.replace(mixed, final_path)
        bits = [f"{len(timed)} music part(s)"] if timed else []
        if sfx_segments:
            bits.append(f"{len(sfx_segments)} sound-effect bed(s)")
        print(f"[Music] Done. {' and '.join(bits)} mixed in.")

    if subtitles and captions:
        # A subtitle file to upload next to the video on YouTube (Subtitles -> Upload file)
        srt = os.path.splitext(final_path)[0] + ".srt"
        write_srt(captions, srt)
        print(f"[Captions] Subtitle file for YouTube: {srt}")

    print(f"\nDone! Final video: {final_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("script", help="Path to your script .txt file (scenes separated by blank lines)")
    parser.add_argument("--out-root", default="output")
    parser.add_argument("--media-dir", default="media")
    parser.add_argument("--voice", default="af_heart")
    parser.add_argument("--whisper-model", default="large-v3")
    parser.add_argument("--placeholder", action="store_true")
    parser.add_argument("--auto-media", action="store_true",
                         help="Automatically produce visuals for each scene "
                              "(Wan2.1 AI generation by default)")
    parser.add_argument("--media-type", choices=["photo", "video"], default="photo",
                         help="Only relevant with --stock-primary")
    parser.add_argument("--pexels-api-key", default=os.environ.get("PEXELS_API_KEY"),
                         help="Pexels API key (or set PEXELS_API_KEY env variable) - "
                              "used for reference-photo seeding and as a fallback")
    parser.add_argument("--pixabay-api-key", default=os.environ.get("PIXABAY_API_KEY"),
                         help="Optional Pixabay key (or set PIXABAY_API_KEY env variable)")
    parser.add_argument("--no-archive", action="store_true",
                         help="Disable the Archive.org public-domain source")
    parser.add_argument("--stock-primary", action="store_true",
                         help="Legacy mode: use stock/archive media as the visuals "
                              "instead of AI-generating them with Wan2.1")
    parser.add_argument("--no-reference", action="store_true",
                         help="AI generation mode only: generate from the text "
                              "prompt alone, skip seeding with a reference photo")
    parser.add_argument("--comfyui-fallback", action="store_true",
                         help="--stock-primary mode only: AI-generate scenes no "
                              "stock/archive source could match")
    parser.add_argument("--comfyui-url", default="http://127.0.0.1:8188")
    parser.add_argument("--comfyui-workflow", default="wan_i2v_workflow.json",
                         help="Exported ComfyUI API-format workflow JSON. Use a "
                              "T2V export if using --no-reference or --stock-primary.")
    parser.add_argument("--captions", action="store_true",
                         help="Transcribe the narration and burn captions into "
                              "the video (off by default)")
    parser.add_argument("--caption-style", choices=["plain", "animated"], default="plain",
                         help="With --captions: plain lines, or animated (1-3 words, the spoken word in gold)")
    parser.add_argument("--subtitles", action="store_true",
                         help="Save final_video.srt next to the video (for YouTube), "
                              "without burning captions in")
    parser.add_argument("--no-captions", action="store_true",
                         help=argparse.SUPPRESS)
    parser.add_argument("--style", default="documentary",
                         help="Look for the AI clips, e.g. watercolour, anime, noir "
                              "(see styles.py; default: documentary)")
    parser.add_argument("--music", choices=["script", "one", "off"], default="script",
                         help="script: follow the script's music cues (default); "
                              "one: one song softly under the whole video; off: no music")
    parser.add_argument("--music-track", default=None,
                         help="With --music one: the song's file name in the music folder")
    parser.add_argument("--music-dir", default=music.DEFAULT_MUSIC_DIR,
                         help="Folder with your songs (default: music)")
    parser.add_argument("--clip-frames", type=int, default=None,
                         help="Length of each AI clip in frames at 16 fps: 33 (2 s), 49 (3 s), "
                              "81 (5 s). Default: whatever your ComfyUI workflow uses")
    parser.add_argument("--no-smooth", action="store_true",
                         help="Skip motion smoothing (16 -> 30 fps interpolation)")
    parser.add_argument("--crossfade", type=float, default=0.5,
                         help="Seconds of dissolve between scenes (0 = hard cuts, default 0.5)")
    parser.add_argument("--upscale", choices=["off", "fast", "best"], default="off",
                         help="AI-upscale each clip to 1080p in ComfyUI: fast = Real-ESRGAN, "
                              "best = SeedVR2 (slower, cleaner)")
    parser.add_argument("--resolution", choices=["1080p", "4k"], default="1080p",
                         help="Size of the final video (default 1080p)")
    parser.add_argument("--grade", default=None, help="A Studio look over the whole video (preset key)")
    parser.add_argument("--grain", type=float, default=0, help="Film grain (0 = off, 4-8 subtle)")
    parser.add_argument("--sfx", choices=["off", "low", "medium", "high"], default="medium",
                         help="Volume of cluster-made sound effects")
    args = parser.parse_args()

    from styles import STYLES
    if args.style not in STYLES:
        print(f"ERROR: unknown style '{args.style}'. Choose one of: {', '.join(STYLES)}")
        raise SystemExit(1)

    # The Pexels key is required when stock photos ARE the visuals, or when
    # they seed the AI generation. With --no-reference it's only used for
    # backup photos if a generation fails, so it's optional there.
    needs_pexels = args.auto_media and not args.placeholder and \
        (args.stock_primary or not args.no_reference)
    if needs_pexels and not args.pexels_api_key:
        print("ERROR: this mode needs a Pexels API key (stock photos or reference "
              "seeding). Set PEXELS_API_KEY as an environment variable or pass "
              "--pexels-api-key YOUR_KEY.")
        raise SystemExit(1)
    if args.auto_media and not args.placeholder and not args.pexels_api_key:
        print("Note: no Pexels API key set - if an AI clip fails, that scene will "
              "try Archive.org and otherwise use a plain placeholder.")

    run(args.script, args.out_root, args.media_dir, args.voice,
        args.whisper_model, args.placeholder, args.auto_media,
        args.media_type, args.pexels_api_key, args.pixabay_api_key,
        args.captions and not args.no_captions, args.no_archive, args.stock_primary,
        args.no_reference, args.comfyui_fallback, args.comfyui_url,
        args.comfyui_workflow, args.style, args.music, args.music_track, args.music_dir,
        args.clip_frames, not args.no_smooth, args.crossfade, args.upscale, args.resolution,
        args.grade, args.grain, args.sfx, args.subtitles, args.caption_style)
