# Studio: an AI video studio that turns a script into a finished video

You paste in a script and press go. Studio plans the shots, narrates the script, generates
the AI video clips on a remote GPU cluster, then adds music, on-screen text and a voice and
renders a finished MP4. It's a point-and-click desktop app, so you don't need the command
line. A phone app shows progress and plays the finished video.

I designed, built and use it for my own videos. This repo is the "server" version: the heavy
AI work runs on a shared Slurm GPU cluster, and everything else runs on my Windows PC.
Started 27 Oct 2026 (this repo; it grew out of an earlier local-only version); 43 commits.

## What happens when you press go
```mermaid
flowchart LR
  s[Script] --> v[Narration<br/>Kokoro or Chatterbox voice]
  s --> p[Shot plan<br/>Qwen 3.5]
  subgraph GPU[GPU cluster, one Slurm job per GPU]
    p --> st[Stills<br/>Qwen-Image]
    st --> an[Animate<br/>Wan 2.2 image-to-video]
    an --> up[Upscale<br/>SeedVR2]
  end
  up --> fin[Finish on the PC<br/>music, text, camera moves, FFmpeg]
  v --> fin
  fin --> mp4[Final MP4]
```

## Features
- **One button, many GPUs.** Studio packs the job, uploads it over SSH, submits it to Slurm,
  watches it, downloads the clips and finishes the video. One video can be shared across up
  to 10 GPUs. The copies claim work from a shared folder with heartbeats, so nothing is made
  twice, and if a GPU drops out the others take over its pieces.
- **A queue that survives restarts.** Each video's state is saved, so closing Studio or
  rebooting the PC doesn't lose a job that's running on the cluster.
- **Live time estimate.** Progress and "ready at about …" start from typical step times and
  correct themselves as pieces finish.
- **Storyboard review before the expensive part.** The cluster draws every shot as a still,
  then frees its GPUs. You re-roll or rewrite the shots you don't like, then approve
  animation. This saves hours of GPU time per video.
- **AI judge for multiple takes.** It makes up to 3 takes of a shot, and a vision model
  compares them both ways round and keeps the best.
- **Steady shots.** It removes the AI's camera shake and adds a smooth, sub-pixel camera move
  afterwards. It also blends frame rates (48 → 30 fps) instead of dropping frames, which had
  made motion stutter.
- **Talking presenter.** An optional on-screen presenter is lip-synced to the narration.
- **Shot editor.** Swap any shot for an AI clip, a diagram, stock footage or your own video.
- **Phone access.** A read-only progress page and a small Android app (Kotlin) with
  notifications, QR-code pairing and streaming of finished videos. Remote access uses
  Tailscale.
- **Extras.** Photo and video editors with Lightroom preset and LUT import, and YouTube
  thumbnails.

## Measured
- **Time per 5-second shot on an RTX 3090:** about 97 min at full quality and about 25 min in
  fast mode. A 60-shot video goes from about 4 days to about 1 day, with similar detail at
  1080p.
- **A repeatable quality bench** (`bench/`) runs 12 fixed shots against 37 visual-style
  definitions with fixed seeds. It scores them automatically (SigLIP 2 and CLIP style
  recognition, image measurements calibrated on real photos, and blind picks by a vision
  model), so a style change can be compared like for like.

## Tech
Python · ComfyUI · Wan 2.2 · Qwen 3.5 / Qwen-Image · SeedVR2 · Stable Audio · Kokoro and
Chatterbox TTS · faster-whisper · FFmpeg / MoviePy · Slurm · SSH / SCP · pywebview · HTML / CSS /
JavaScript · Kotlin (Android) · Tailscale

## Repo map
| Path | What's there |
|---|---|
| `docs/USER-GUIDE.md` | The full user manual |
| `studio_app.py`, `app.py`, `web/` | Desktop app and its local web server and UI |
| `cluster.py`, `cluster_queue.py` | SSH/Slurm connection and the job queue |
| `server_pack.py`, `server_files/` | The job package and what runs on the cluster |
| `assemble_video.py`, `steady.py`, `music.py`, `onscreen.py` | Finishing the video on the PC |
| `phone.py`, `phone_app/` | Phone progress page and Android app |
| `bench/` | The fixed-prompt quality bench |

To try it, see `docs/USER-GUIDE.md`. Copy `cluster/cluster.example.json` to
`cluster/cluster.json` and fill in your own cluster, or enter it in Studio's Cluster box.

## How it was built
I set the goals, made the design decisions, tested everything on the real cluster and judged
the output. Claude Code was my coding partner for writing and changing the code.
