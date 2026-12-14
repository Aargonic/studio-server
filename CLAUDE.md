# Studio Server — notes for Claude Code

AI video pipeline (script → Kokoro voice → AI clips → music/text → final mp4) with a
point-and-click front end ("Studio"). This folder is the **server copy**: AI clips are
made on a Slurm GPU cluster, everything else is finished on this PC.
`docs/USER-GUIDE.md` is the user-facing manual (`README.md` is the project overview) — keep it in sync when behaviour changes.

## Layout
- `studio_app.py` opens the desktop window (pywebview/Edge) around `app.py` (HTTP server, port 7880, all API routes).
- `web\` — front end: `index.html`, `app.js`, `style.css`, `tree.js` (loading-scene animation).
- `cluster.py` — SSH/SCP to the cluster (key in `cluster\id_ed25519`, settings in `cluster\cluster.json`).
- `cluster_queue.py` — the cluster queue: one Slurm job per video, state saved in `cluster\queue.json`,
  downloads results and finishes videos locally one at a time. Survives Studio restarts.
- `phone.py` + `web\phone.html` — view-only phone progress page on port 7881 (all interfaces), secret key in
  `phone_settings.json` (gitignored); data from `app.phone_status()`. Must stay read-only: GET only.
  Watching a finished video is also GET: `/api/video/<id>` (ready? / % of the 720p copy `app.phone_video` makes in
  `workspace\phone_copies`) and `/video/<id>.mp4` (Range streaming; `?q=full` = the original).
  "Reach from anywhere" = `tailscale funnel --bg 7881` (Tailscale on the PC only, `phone.remote()`); `/api/status`
  lists every address in `links` and the app (`Studio.reach`) uses whichever answers.
- `shot_edits.py` — shot editor: edits in `server\plan_edits.json`, sent to the cluster as `plan_overrides`;
  shot kinds ai / diagram / stock / own (`pc_shots.py` makes the non-AI ones after narration).
- `phone_app\` — Android app (Kotlin, no AndroidX UI; WebView of the phone page + JobScheduler notifications,
  QR via Play services code scanner). Build: `gradlew.bat assembleDebug` (SDK from DailyStoic's local.properties,
  JDK 17), copy the APK to `phone_app\StudioServer.apk` — phone.py serves it at `/app.apk` — and write its
  versionName into `phone_app\StudioServer.version` (both gitignored). The app puts its version in the WebView
  user agent (`StudioServerApp/<version>`); the page shows "Update the Studio app" only inside an older app.
- Phone page: any video still going opens into the full card; `gpu_jobs` (from `cluster_queue._job_now`, one
  entry per active Slurm job: working/waiting, what on, its log tail) lists each GPU's job.
- Several GPUs on one video: `cluster.submit_jobs(..., gpus)` runs `sbatch` once per GPU (capped by the
  partition QOS `MaxJobsPU`), all in the same job folder with `STUDIO_RUN`/`STUDIO_GPUS`.
  `server_files\studio_team.py` shares the work out with claim folders, heartbeats and per-item
  `results/made/` notes, and writes `results/progress.json` (steps, seconds left, GPUs alive), which
  `cluster.status_many` reads and `cluster_queue._team_state` turns into progress + `eta` for Studio and phone.
- Storyboard first (opt `storyboard`, Best only): queue item `stage: "storyboard"` → jobs get `STUDIO_STOP=stills`
  (sbatch `--export`), `studio_quality` stops after the stills and packs `studio_storyboard.zip`;
  `status_many` reports `story`, the watcher imports it (`server_pack.import_storyboard`) and sets state `review`.
  The shot editor doubles as the storyboard view (`api_shots` → `review`); queue actions `redraw` / `approve`
  (`cluster_queue.review`) re-send with or without the stop.
- Takes (opt `takes` 1-3 → `settings["takes"]`): extra takes are `take/<stem>/<t>` pieces in `results/raw/takes/`,
  `judge_graph` (Qwen3.5 compares 4 frames of two takes, asked both ways round), `pick/<stem>` keeps the best (`<stem>.pick.json`).
- Steady shots (opt `steady` → `settings["steady"]` = "loop"; "lock" also exists): `studio_quality` strips the
  camera move from the motion prompt (`steady_motion`) and "loop" animates with `WanFirstLastFrameToVideo` (the still
  at both ends). Results `studio_job.json` carries `steady`; `server_pack.import_results` → `steady.note` writes
  `media/_steady.json` (per AI shot: camera move from the plan's motion, warp check `same_as_start` < `MIN_SAME`
  → `still`); `assemble_video.scene_piece` adds the move as a sub-pixel `perspective` crop (`steady.camera_filter`;
  zoompan rounded to whole pixels and trembled) or shows the first frame for `still`. `smooth_clip` blends
  48 -> 30 fps (`framerate`) instead of dropping frames, which made motion inside a clip step unevenly.
- `bench\` — fixed-prompt tests (style test, steady test): `styles_spec.json` (what each style must / must not
  look like), `shots.json` (12 fixed shots incl. face, hands, macro, landscape, sign, fast motion), `make_jobs.py`
  builds `runs\<run>\` (gitignored) with two job zips run by `server_files\style_bench.py` (settings `mode: bench`:
  an exact task list of stills / clips / Qwen judgements with fixed seeds, claims shared by several GPU jobs).
- `server_pack.py` — builds the per-project job zip (`projects\<p>\server\studio_<p>.zip`).
- `server_files\` — what runs ON the cluster: `studio_job.sbatch`, `run_server.sh`,
  `studio_server_run.py` (ComfyUI runner, skips finished scenes), `studio_quality.py` ("Best" mode:
  Qwen3.5 shot planner → Qwen-Image stills → Wan 2.2 I2V → SeedVR2 upscale → Stable Audio SFX).
- Presenter shots (kind `presenter`, one per scene): `server_pack._presenter_audio` voices those scenes at pack
  time and ships `audio/scene_NNN.wav` (+ optional `presenter_ref.*` from `presenter.png` in this folder);
  `studio_quality.s2v_graph` lip-syncs on the cluster; `pc_shots.fill` writes `media/_presenter.json` and
  `assemble_video.presenter_piece` places the clip unstretched. The TTS cache keeps the audio identical.
- `tts_chatterbox.py` — Chatterbox voice; runs under its own env `voice_env\` (gitignored, different torch),
  started by `tts_kokoro.py` as a subprocess. Voice ids `chatterbox` / `chatterbox:<name>` (sample in `voices\`).
- Local pipeline steps: `tts_kokoro.py`, `fetch_media.py`, `enhance.py`, `music.py`, `onscreen.py`,
  `looks.py`, `assemble_video.py`, `pipeline.py` (CLI), plus editors/thumbnail tools.
- `projects\`, `saved\`, `music\`, `workspace\` are user data — don't delete or rewrite them.

## Running
- Python env: `..\ai_video_pipeline\.venv` (Python 3.12). Launch with `start_studio.bat` (keeps a console)
  or the Studio Server desktop shortcut. Logs: `workspace\studio.log`.
- The user must fully close Studio (incl. the black console) and reopen it to pick up code changes.
- Sibling folder `..\ai_video_pipeline` is the older local-GPU Studio (port 7860); it is NOT this project.

## Cluster
- Host/user in `cluster\cluster.json`; partitions `bigbatch` (RTX 3090, 24 GB) and `biggpu`
  (2x Quadro RTX 8000, 48 GB each). As of Nov 2026 biggpu nodes have NO ComfyUI module/container, so
  Studio jobs only run on bigbatch until the admins install it there.
- Remote paths: jobs in `~/studio_jobs`, models in `~/comfy/models` (ComfyUI 0.39 on both sides).
- Never print or copy the private key; don't run `scancel`/destructive remote commands without asking.

## Working here
- Git repo on `main`; remote `origin` = github.com/Aargonic/studio-server (push after committing). `core.autocrlf=false` on purpose: files are LF and the
  `.sh`/`.sbatch` files must stay LF for the cluster. Commit after each working change. There are no automated tests. Test cluster changes against a simulated/stand-in cluster,
  and tell the user plainly what has not been run on the real cluster.
- The user is not a programmer: explain results in plain words, give exact steps to try them.
