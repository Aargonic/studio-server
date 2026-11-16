# AI Video Pipeline (Script → Voice → Media → Captions → Video)

A local pipeline: write a script, get a narrated, captioned video out the
other end — with media auto-fetched from stock/archive sources, your own
footage editable into YouTube-ready output, and preset photo filters.
Built for a machine like an RTX 4070 Ti Super (12GB VRAM) + Ryzen 7
5700X, which handles every step here comfortably, including Whisper
large-v3.


## This is the SERVER copy of Studio
This copy (`Documents\server`) makes the AI clips on your GPU server instead
of on this PC. Open it with `start_studio.bat` in this folder, or run
`create_desktop_shortcut.bat` once to get a **Studio Server** icon. It runs
next to the normal Studio on its own port (7880) and keeps its own projects.
It uses the Python environment of `Documents\ai_video_pipeline`.
The icon opens just the Studio Server window, with no black console, and its
own taskbar button. It does **not** start ComfyUI on this PC, since the clips
are made on the cluster. If you need it (style previews, AI thumbnails, or
Visuals: AI video), click the ComfyUI pill and press **Start ComfyUI**, or
switch on **Start ComfyUI when Studio opens** there.

**Easiest: let Studio send it.** On the start card choose **Visuals: Server**.
Under **Cluster**, fill in the address and your user name and pick the GPU
(bigbatch has an RTX 3090 with 24 GB; biggpu has 2 Quadro RTX 8000 cards with
48 GB each, but as of November 2026 ComfyUI isn't installed on biggpu, so use
bigbatch until the cluster admins add it). Press **Connect this PC**: a window
opens where you type your cluster password once (Studio never sees or stores
it; it adds a key for this PC, kept in the `cluster` folder). Then press
**Test**. After that, pressing go does everything:
- writes your script into the workflow, one JSON per scene;
- uploads it to `~/studio_jobs` on the cluster;
- fetches any missing models;
- runs `sbatch`, waits, and downloads the clips;
- adds the voice and puts the video together.

**Several GPUs on one video.** Under **Cluster**, **How many GPUs** (1 to 10)
shares one video's shots between that many GPUs, whichever GPU type you picked
and for both Best and Standard quality. Studio sends the job once per GPU; the
copies work in the same folder and each takes the next piece nobody else has
started, so nothing is made twice. If a GPU drops out, the others take over its
pieces. The plan for the shots is still written by one GPU first, so very short
videos gain little. The cluster may allow fewer at once than you ask for (at
the moment 6 jobs per person on bigbatch, 1 on biggpu); Studio then uses that
many and says so in the log. While a video runs, the queue and the phone show
**about how long is left and when it should be ready**. That estimate starts
once the shots are planned, begins from typical times and corrects itself as
pieces finish, so expect it to move in the first minutes.

**Show me the storyboard first** (Best quality, in the Cluster box). The
cluster plans the shots and draws every picture, then stops and frees its
GPUs. The video shows **Your turn** in the queue (and on the phone, with a
notification from the app). Press **Look at the storyboard**: you see every
scene with its pictures, and clicking one shows it large. For any picture you
don't like, change its description or press **Re-roll** for another version.
Then either:
- **Draw the changed pictures again**: only those are redrawn (a few minutes
  each, once a GPU is free) and the storyboard comes back for another look; or
- **Approve - animate it**: the video goes back to the cluster and the slow
  part starts. Pictures you changed but didn't have redrawn are drawn then,
  without you seeing them first.

Nothing is animated until you approve, so a bad picture costs minutes, not
the half hour or more its animation takes. Each round waits for a free GPU
again. Approving is done in Studio on the PC; the phone page only shows that
the video is waiting for you.

**Steady shots (less warping)** (Best quality, in the Cluster box, on unless
you switch it off). AI video bends things most when it moves the camera: rows
of panels, roof tiles and windows slide, melt and regrow. With steady shots
the AI is told to hold the camera still, and each clip has to end on the
picture it started from, so it cannot wander away from it. The push-in, pan or
tilt the planner asked for is then added on this PC as an exact, gentle crop
of the finished clip, which cannot bend anything. Movement inside the picture
(light, clouds, people) is gentler than without it. When the clips come back,
each one is also checked against its own first picture; one that still changed
shape badly is replaced in the video by that first picture with the camera
move (the log says how many). It takes the same time on the cluster. Switching
it on or off for a video that is already made animates its shots again but
keeps the same pictures. A finished Best-quality video made without it has a
**Make again with steady shots** button in the cluster queue: it does exactly
that, and first keeps the video as it is now as
`final_video_before_steady.mp4` next to the new one. Presenter shots, diagrams and stock footage are not
affected. Tested on cartoon-style shots of objects and landscapes; if a shot
with people walking looks odd (they have to end where they began), switch it
off for that video.

**Takes per shot** (Best quality, in the Cluster box: 1, 2 or 3). With 2 or 3,
every AI shot is animated that many times from the same picture. The planner
model then compares the takes two at a time, four frames of each side by side,
looking for the usual AI faults (warped faces and hands, melting or merging
objects, a scene that falls apart). Each pair is asked twice with the order
swapped, and a later take only replaces an earlier one if the model prefers it
both times. Only the kept take is upscaled and used; the log says which
("kept take 2 of 3"). Animating takes 2 or 3 times as long, so pair it with
more GPUs: the takes are made side by side. Presenter shots, diagrams and
stock footage are made once. The checker is a small AI model looking at a few
frames: it catches obvious faults, not every subtle one. If it sees no clear
difference, or can't judge, take 1 is used. Take 1 is the same clip a one-take video gets, so
turning takes on for a video you already made only adds the extra takes.

**Cluster queue.** Each go adds the video to the **Cluster queue** panel on the
Generate page and sends it to Slurm as its own job, with the job number shown.
Load the next script and press go again to stack more videos. Slurm runs them
as GPUs free up. Studio:
- downloads each video's clips as soon as its job ends;
- finishes the videos on this PC one at a time (voice, music, text, final video);
- tells you when each one is ready. **Open** shows the finished video.

A failed or cancelled video has a **Try again** button: it goes back to the
cluster and keeps whatever was already made there. If Slurm hands a job a node
whose graphics card has dropped out, the job stops at once, notes that node,
and Studio sends the video again to a different one by itself. The same goes for a node
without ComfyUI installed. On a video shared between several GPUs, Studio
replaces the jobs lost that way, so it gets back to the number you asked for.

The queue is saved, so if you close Studio, the cluster keeps working and
Studio carries on when you open it again. If a job uses up the cluster's time
limit (3 days on bigbatch and biggpu), Studio sends it again by itself, up to
3 times; each new job skips everything already made and carries on.

**Shot variety, diagrams and stock footage** (Best quality). The planner first
lists every subject the script talks about (for a solar film: the Sun, silicon,
electrons, an inverter, appliances, a battery, a home at night). Each scene's
shots must show what its narration names, and it avoids repeating the
subjects of the latest shots. With **Mix in diagrams and stock footage** on (in
the Cluster box, on by default), each shot is one of:
- **AI:** drawn and animated on the cluster, as before.
- **Diagram:** for "how it works" moments, drawn on this PC by `diagrams.py`:
  steps in a row with energy flowing (flow), steps going round (cycle), light
  freeing electrons in a crystal (particles), a stack of layers (layers), or
  one big number counting up (stat). Labels are the only words that appear,
  sharp and spelt right.
- **Stock:** real stock footage of everyday things (appliances, an inverter,
  power lines) from Pexels, then Pixabay. This needs a free Pexels key: enter
  it once under Stock photos and Studio remembers it.

Diagram and stock shots are made on this PC after the narration is recorded,
so they're cut to fit, and they take nothing from the cluster's GPU time.
Videos planned before this change keep their plans.

**Subtitles.** **Subtitle file for YouTube** (on by default) saves
`final_video.srt` next to the video. In YouTube Studio, open the video →
Subtitles → Add → Upload file. Whisper takes the timing from the narration,
but the words come from your script, so names and terms are spelt right.
**Burn in captions** still draws them onto the picture, if you want that.
**Animated captions** draws big words near the bottom instead, 1-3 at a time,
with the word being spoken lit up in gold, like Shorts and Reels.

**Edit shots** (cluster queue, on a finished Best video). Shows every scene's
narration with its shots. Click a shot to:
- change its picture or motion prompt, or **Re-roll** it (same prompt, new version);
- make it a **diagram** (choose the type and labels; **Preview** draws it first);
- make it **stock** footage (needs the Pexels key);
- use **My clip**: your own video or picture (a picture gets a slow push-in).

Then press the button at the top. If you changed AI shots, it reads **Remake
N shots on the cluster**: only those shots are made again (everything else is
kept on the cluster), and the video is finished here as usual. If you only
changed diagrams, stock or your own clips, it reads **Finish the video again**
and takes a few minutes on this PC. **Undo my changes in this scene** goes back
to how the cluster made it.

**Quick draft** (Visuals: Stock). Matching stock video clips from Pexels, with
a photo and a slow zoom where no clip fits, and never the same clip twice. It
takes minutes on this PC, so it's handy for checking a script's pacing before
the long cluster run. Needs a free Pexels key from pexels.com/api.

**On your phone.** Click the **Phone** pill at the top right of Studio and scan
the QR code with your phone (on the same Wi-Fi as this PC). The page shows the
cluster queue and any video being made on this PC, updating every 10 seconds.
The oldest video still going is shown in full (steps, percentage, time left);
tap **Show details** (or **Show its 4 jobs**) on any other one to open it the
same way, and **Show less** to close it. An opened video lists each of its
jobs on the cluster, one per GPU: what that GPU is working on right now, or
that it is still waiting in the line and why. Tap a job to see its own log. Add it to your home screen to open
it like an app: on iPhone, Share → **Add to Home Screen**; on Android, ⋮ →
**Add to Home screen**. It only shows progress, so nothing can be started or
cancelled from it, and it only opens with the secret link in the QR code.
**New link** makes a fresh code and stops old links working. It works while
Studio Server is open. The first time, Windows may ask whether Python may use
the network: allow it on **Private networks**. Times in the cluster log are UTC.

**Away from home (mobile data, other Wi-Fi).** Install Tailscale (free,
tailscale.com/download) on this PC only and sign in. Then under the **Phone**
pill switch on **Reach from anywhere**. The first time, Studio shows a link to
Tailscale's page where you allow it once ("Funnel"). After that the QR code
becomes one permanent `https://…ts.net` link that works on any network, at
home or away; scan it once. Nothing has to be installed on the phone. The page
is then reachable from the internet, but it is still view-only and only opens
with your secret link, so don't share the code; **New link** cancels it.
Switching **Reach from anywhere** off closes it again.

**Watch the finished video on the phone.** A finished video has a **Watch**
button on the phone page and in the app. It plays from this PC, so Studio has
to be open. Finished videos are big (often 1 GB or more), so the first time
you press Watch the PC makes a phone-size copy (720p, roughly a tenth of the
size or less; about a minute for a 5-minute video) and the page shows how far
that is. After that it starts at once. **Watch in full quality** plays the
original file instead, which is best kept for Wi-Fi. Turn the phone sideways
for a bigger picture. The copies live in `workspace\phone_copies` (the six
newest are kept). A video is watchable while it is still listed in the
cluster queue as Done, or for a few hours after it was made on this PC.

**Open Studio when Windows starts** (also under the **Phone** pill) puts a
Studio Server shortcut in your Windows Startup folder, so Studio comes back by
itself after the PC restarts, for example after a Windows update. It opens
once you are signed in to Windows. Switch it off to remove the shortcut.

When Studio starts ComfyUI on this PC it tells it not to open its own page in
your browser. Starting ComfyUI yourself with its `run_nvidia_gpu.bat` still
opens the browser as before.

**Android app.** On an Android phone, open the phone page and tap **Get the
Android app**. Open the downloaded `StudioServer.apk` and allow installing
from your browser when Android asks. Then go back to the phone page in your
browser and tap **Open in the Studio app**: the app opens already connected to
this PC, with nothing to scan or paste. (You can also open **Studio** and scan
the code under the Phone pill, or paste the link.) The app shows the same page and
sends a notification when a video is ready, fails, or starts on the GPU. It
checks about every 15 minutes, and only while the phone can reach this PC. The
app remembers all of this PC's addresses and uses whichever answers, so it
moves between home Wi-Fi and mobile data by itself once **Reach from
anywhere** is on (open the app once at home after switching that on). **App settings** at the bottom of the page turns
notifications off, scans a new code, or forgets this PC. The two big boxes
(**Open in the Studio app**, **Get the Android app**) only appear in the
phone's browser. Inside the app the bottom of the page stays empty, unless
this PC has a newer version of the app than the one on the phone: then one
box, **Update the Studio app**, appears. Tap it, let the browser download the
file, and open it to install over the old one. To rebuild the app
after changing it: raise `versionName` in `phone_app\app\build.gradle.kts`,
`cd phone_app`, then `gradlew.bat assembleDebug`, copy
`app\build\outputs\apk\debug\app-debug.apk` to `phone_app\StudioServer.apk`
and put the new version number (for example `1.5`) in
`phone_app\StudioServer.version`.

**Presenter.** With **Best** quality, the **Presenter** list on the start card
adds a person talking to the camera, lip-synced to the narration: for the first
scene, or the first and last. You can describe what the presenter looks like,
or save your own picture as `presenter.png` (or `.jpg`) in the Studio folder to
use that person; only use pictures of people who agreed to it. To have the
presenter speak any other scene, open **Edit shots** on the finished video,
pick a shot in that scene and choose **Presenter**: the presenter takes the
whole scene. Studio voices those scenes before sending the job, the cluster
makes the talking clip (Wan 2.2 S2V at its careful setting, because the quick one makes the lips
vague: about 20 minutes of GPU time per 5 seconds of narration at **Full**
speed, about 10 at **Faster**, then upscaling), and the PC plays it at its true speed so the
lips stay in time. If you change that scene's words or the voice afterwards,
the presenter has to be made again (**Edit shots** → **Re-roll**). Scenes
longer than about a minute hold the last frame for the rest.

**Chatterbox voice.** At the bottom of the **Voice** list is **Chatterbox**, a
more natural, expressive narrator than the Kokoro voices. It is slower (roughly
as long to make as the narration lasts, on this PC's graphics card) and uses
the `voice_env` folder, so don't delete that folder. To narrate in a voice of
your own, put a clean 10-20 second recording of it (`.wav` or `.mp3`, one
person talking, no music) in the `voices` folder; it then shows in the list as
**Chatterbox - <file name>**. Only use voices you have the right to use.
Changing one scene's text only re-voices that scene.

**How long Best takes.** Measured on bigbatch's RTX 3090 (November 2026), per
5-second shot:

| Speed | Animate | Upscale (SeedVR2 7B) | Total |
|---|---|---|---|
| Full (20 steps) | ~87 min | ~10-13 min | ~97 min |
| Faster (4 steps) | ~12.5 min | ~13 min | ~25 min |

So a 44-scene script (about 60 shots) takes about 4 days at Full and about
1 day at Faster. At 1080p the detail looks about the same. Faster moves more
and sometimes invents action (a hand reaching in, say), while Full is calmer
and more controlled. Diagram and stock shots take no cluster time. biggpu wouldn't be faster: its Quadro RTX 8000s are an older generation
than bigbatch's RTX 3090; they only have more memory. **Cancel** runs `scancel`. Scenes
whose text didn't change are reused, not made again.

**Quality: Best** (Cluster box). For each video, the cluster does:
1. **Prompt writer.** Qwen3.5 9B reads the whole script and writes a visual
   bible: characters, places, era and palette, so scenes stay consistent. It
   then turns each scene into 1–3 shots (wide, medium, close-up), depending on
   how long the narration is. Each shot gets a picture prompt and a camera or
   motion prompt.
2. **Stills.** Qwen-Image 2512 (Apache-2.0) draws a 16:9 still for every shot.
3. **Motion.** Wan 2.2 image-to-video 14B animates each still: 5 s at 720p,
   with the full 20 steps. **Faster** uses the 4-step Lightning versions.
4. **Upscale.** Uses the Upscale setting: SeedVR2 7B for **Best**, at 1080p, or
   true 4K when Size is 4K. FILM smooths motion to 48 fps (1080p only).
5. **Sound.** Stable Audio 3 Medium makes an ambience and effects track for
   each scene. Its licence is free for commercial use under $1M annual revenue.

The first Best run downloads roughly 100 GB of new models into `~/comfy/models`.
The stills and the shot plan come back too, in `projects\<project>\server\stills`
and `\plan`. They're useful for thumbnails, and to see exactly what each shot
asked for.

**Finish** (start card, any mode):
- **Colour grade:** one of your Studio looks, applied to the whole video.
- **Film grain:** fine, moving grain that makes separately made clips feel
  like one film.
- **Encode:** the finished video uses a slower, higher-quality setting
  (x264 slow, CRF 19, at most 25 Mbit/s at 1080p or 60 Mbit/s at 4K, 256 kbit/s
  audio). That's about 1 GB for a 5-minute video, and looks the same as an
  uncapped file once YouTube has processed it.
- **Music** already dips under the narration. Sound effects from the cluster
  are mixed the same way, at the volume chosen in the Cluster box.

**By hand instead (WinSCP + PuTTY):** choose **Visuals: Server**, then:
1. **Make server job**: Studio writes `projects\<project>\server\studio_<project>.zip`.
   The zip holds one ready-to-run ComfyUI API workflow per scene (prompt, seed
   and clip length filled in), the upscale and smoothing settings, and a small
   runner.
2. Copy the zip to the server with WinSCP. Then, in PuTTY:
   `unzip studio_….zip`, `cd studio_…`, `bash download_models.sh` (first time),
   `bash run_server.sh` (or `sbatch studio_job.sbatch` on Slurm).
   The runner uses a running ComfyUI or starts one itself. It skips scenes that
   are already finished, so you can run it again after a time limit or a
   dropped connection. Run it inside `screen` or `tmux` so closing PuTTY
   doesn't stop it.
3. Download `studio_results.zip` with WinSCP. In Studio, click
   **Import results…** and pick it.
4. Press go. The voice, music, on-screen text and final video are made on
   this PC.

## What's included

1. **`tts_kokoro.py`** — splits your script into scenes (blank-line
   separated) and voices each one with Kokoro TTS (or Chatterbox, through
   `tts_chatterbox.py`, which runs in its own Python environment `voice_env`).
2. **`captions_whisper.py`** — *(only used with `--captions`; off by default)* transcribes the narration with word-level
   timestamps using faster-whisper, outputs an `.srt` and JSON.
3. **`fetch_media.py`** — by default, AI-generates the visual for every
   scene with Wan2.1 (via a local ComfyUI server), seeded with a
   reference photo pulled from Pexels/Pixabay/Archive.org so the
   generation is grounded in something real. Falls back to using the
   reference photo directly if ComfyUI is unavailable. A legacy
   `--stock-primary` mode is also available, where stock/archive media
   is the visual itself and AI generation is only used to fill gaps.
4. **`assemble_video.py`** — matches each scene to a piece of media,
   applies a slow zoom to stills, exports the final `.mp4`. No captions
   unless you pass `--captions`.
5. **`prepare_script.py`** — cleans a documentary/shooting-style script
   (with `[VISUAL]` directions, `NARRATOR:` labels, `CHAPTER` headers)
   into plain scene-separated narration text the pipeline can use.
6. **`edit_my_video.py`** — takes your own footage and makes it
   YouTube-ready: trims, resizes to landscape/vertical/square, normalizes
   loudness, concatenates multiple clips, optional auto-captions.
7. **`filter_photos.py`** — applies one-click preset filters (vintage,
   black & white, cinematic, warm, cold, vibrant, moody) to a photo or a
   whole folder of photos.
8. **`pipeline.py`**: runs the full script → video pipeline (steps 1-4) in order.
9. **`app.py`** + **`web\`**: **Studio**, the point-and-click front end for
   all of the above (see below).
10. **`music.py`**: your music library and the music directions in scripts
    (which song plays where, how loud, and mixing it under the narration).
11. **`looks.py`** + **`presets\`**: preset files for the photo and video
    editors, including Lightroom `.xmp`/`.lrtemplate` and `.cube` LUT import.
12. **`thumbnail_tools.py`**: YouTube thumbnails (the Thumbnails tab). **`studio_app.py`** opens it as a desktop
   app; `create_desktop_shortcut.bat` gives it a desktop icon.

## A note on media sources

This intentionally does **not** scrape or download from news sites,
movie studios, or documentary distributors — that content is
copyrighted, and reusing it (especially in a monetized YouTube video) is
genuine infringement risk. The sources wired in here (Pexels, Pixabay,
Archive.org's public-domain collections) are all free and legal to
reuse. If you want to feature real historical footage, Archive.org is
the honest way to do it — it only surfaces items explicitly licensed as
public domain or Creative Commons.

## Studio: the point-and-click front end

Studio gives you the whole pipeline as a desktop app with four tabs
(Generate, Photos, Videos, Thumbnails): its
own window, with no browser tabs or address bar. It runs entirely on your
PC and doesn't accept connections from other computers.

### Set it up once
1. **For the proper app window**, in your `(.venv)` terminal run:
   ```
   pip install pywebview
   ```
   This uses Microsoft Edge WebView2, which is built into Windows 10/11.
   If you skip this, Studio still opens in its own Edge window (no tabs
   or address bar); it just looks slightly less like a native app.
2. **Double-click `create_desktop_shortcut.bat`.** It puts a **Studio**
   icon on your desktop and in the Start menu.

### Open it
Double-click **Studio** on your desktop. No black console window appears.

**ComfyUI starts by itself.** When Studio opens, it starts ComfyUI in the
background if it isn't already running. The pill at the top right says
**Starting ComfyUI…** (amber) for about a minute, then **ComfyUI online**.
When you close Studio, it stops ComfyUI again. If you started ComfyUI
yourself, Studio uses that copy and leaves it running.

- Studio finds your `ComfyUI_windows_portable` folder if it's next to
  `ai_video_pipeline`, or in Documents, Desktop, Downloads, C:\ or D:\.
  If it's somewhere else, click the pill, type the folder, and press
  **Start ComfyUI**. It's remembered from then on.
- Click the pill to start or stop ComfyUI yourself, or to switch off
  **Start ComfyUI when Studio opens** / **Stop it when Studio closes**.
- ComfyUI has no window of its own when Studio starts it. Its messages go
  to `workspace\comfyui.log`. If it fails to start, the pill turns red and
  shows the end of that log.
To keep it on your taskbar: while it's open, right-click its taskbar icon →
**Pin to taskbar**.

- **Closing:** Closing the window stops Studio. If a video is still
  generating, it asks first; finished clips are kept either way.
- **Only one copy:** Opening it again while it's already open just
  reminds you it's running.
- **Troubleshooting:** Double-click `start_studio.bat` instead. It opens the
  same window but keeps a console open so you can see what's happening.
  The desktop version writes the same messages to `workspace\studio.log`.
- **Old way:** `python app.py` still works and opens Studio in your normal
  browser.

### 1. Video Generator
1. Drop a script (`.txt`, `.md` or `.docx`) onto the Script box, or click it to browse.
2. Studio checks the formatting. If anything would be read out loud or make
   poor scenes (`[VISUAL]` directions, `NARRATOR:` labels, headings, bullets,
   notes in brackets, no scene breaks, over-long scenes), it lists the
   problems and asks whether to fix them. Press the tick to format it.
   Your original file isn't changed.
3. You see the first scenes and what the AI will draw for each, then
   **Start the video generation?** Pick a voice and the visuals:
   - **AI video**: Wan2.1 through ComfyUI. ComfyUI must be running (the
     pill at the top right shows its status), and your
     `wan_t2v_workflow.json` export must be in this folder.
   - **Stock** (quick draft): stock video clips from Pexels/Pixabay, photos where no clip fits. Needs a Pexels key.
   - **Quick test**: coloured placeholders, to check voice and timing fast.
   - **Style** (AI video only): press **Change** to pick how every clip
     is drawn. There are 36 looks in four groups (Drawing, Illustration,
     Painting, 3D & realistic), plus **Documentary**, the look written
     into your script's `[VISUAL]` directions (the default). Click a
     style, then **Preview on scene 1** to have ComfyUI draw one still
     frame of your first scene in that look. It takes about a minute.
     **Try another take** makes a fresh one. Press **Use ...** to choose
     it. The same style is used for the whole video.
   - When you continue an unfinished video, it keeps the style its clips
     were made in (marked **In use** in the picker). If you pick a
     different one, Studio warns you how many finished clips would be
     remade and roughly how long that adds.
   - **Music**: **From script** follows the music directions in your
     script (see *Music* below). **One song** plays a song from your
     library softly under the whole video. **None** has no music. The line
     under it says how many music directions were found and how many got
     a song. **Music library** opens your songs.
4. Press the round blue button. A loading scene appears: a cherry
   blossom tree that starts as a sapling and grows with the video. Its
   branches spread, then it blossoms, and petals fall near the end. It
   shows the percentage, the current step and **when the video will be
   ready** (for example "Ready around 02:14", plus time left). The finish
   time starts as an estimate and then uses the real pace of each AI
   clip on your PC. Press **Focus view** to fill the window with the
   scene (Esc to leave). The window title shows the percentage too, so
   you can check it from the taskbar. The ring and stage list show live
   progress and time left. You can cancel at any time; cancelling also
   stops ComfyUI's current clip. If you refresh the page, it picks the
   progress back up.
5. **Pausing:** Press **Pause** on the scene (or next to Cancel). Studio
   finishes the clip it's making, then waits, which frees your GPU for
   something else. Press **Resume** to carry on. The finish time and "worked
   for" clock stop while it's paused.
6. **Stopping and continuing later:** If a run is cancelled, fails, or
   Studio or the PC is closed mid-run, nothing already made is lost. Under
   **Unfinished videos** on the Video Generator tab, press **Continue**.
   It skips every clip that's already done and carries on. The finish time
   is worked out from the clips still left.
7. When it's done, play the video right there, open its folder or
   download it, or press **Make a thumbnail**. Each video gets its own
   folder under `projects\`.

### Text on screen (and why AI clips never show writing)
Video AI can't spell: any sign, letter or title it draws comes out as
squiggles. So Studio keeps writing out of the AI clips (it's added to the
negative prompt, quoted words and "title card"-type requests are removed
from what Wan2.1 is asked to draw, and shots of a logbook, map or letter are
framed with the writing soft and out of focus). Text you want people to
read is written in your script and drawn on top of the video, sharp, with a
soft fade:

| In your script | What appears |
|---|---|
| `ON SCREEN:` followed by lines (documentary style) | Those lines at the start of the next scene |
| `[TITLE: The Mary Celeste]` or `TITLE: The Mary Celeste` | A big centred title |
| `[TEXT: Genoa, Italy]`, `[DATE: 4 December 1872]`, `[LOCATION: ...]`, `[CAPTION: ...]` | A caption in the lower left |

Anything under `ON SCREEN:` inside an `[OPENING]` or `[ENDING]` block
becomes a title. These lines are never read out by the narrator.

### Smooth scenes
Under **Motion** on the start card:
- **Clip length:** 2 s (fastest), 3 s (default) or 5 s (smoothest, about
  twice the time per clip). Longer clips repeat less in long scenes.
- **Smooth motion** (on by default): Wan2.1 makes 16 fps clips. They're
  interpolated to fluid 30 fps, and a clip shorter than its scene is slowed
  slightly (up to 1.5x) instead of looping. If it still has to repeat, it
  plays forwards then backwards, with no jump back to the start.
- **Dissolve between scenes** (on by default): half-second crossfades
  instead of hard cuts. The narration stays in sync.
- Each scene now gets its own random seed, so clips don't all start from
  the same noise.

The final video is put together with ffmpeg (no MoviePy needed for this
step), using several CPU cores at once.

### Sharpness & size (AI upscaling, 1080p or 4K)
Under **Sharpness & size** on the start card:
- **Upscale: Off / Fast / Best.** After every clip is made, Studio sends
  each one back through ComfyUI once more:
  - **Fast** uses Real-ESRGAN (frame by frame, a few seconds per clip).
  - **Best** uses SeedVR2, a video restoration model that cleans up and adds
    real detail, steady from frame to frame (a minute or more per clip).
  Either way, clips come back at 1920x1080.
- With **Smooth motion** on and FILM installed, the same pass also triples
  16 fps to 48 fps with AI frame interpolation, which is much smoother than
  ffmpeg's guesswork, and faster to put together.
- **Size: 1080p or 4K.** For 4K, the 1080p clips are enlarged and sharpened
  to 3840x2160, and on-screen text is drawn sharp at 4K. A direct AI upscale
  to 4K needs more than 32 GB of RAM. Putting a 4K video together takes
  about 3–4x longer.
- The original clips are kept in `media\_raw`. Changing the setting later
  re-enhances them from the originals, and choosing Off puts the originals
  back.
- Anything that isn't installed is skipped with a note in the log; nothing
  fails. All these models are free, including for commercial use:
  Real-ESRGAN is BSD-3, and SeedVR2 and FILM are Apache-2.0.

### Music
**Your songs.** Press **Music library** (under Music on the start card) and
drop your songs in (MP3, WAV, M4A, AAC, OGG, FLAC, OPUS, WMA). They're
copied into the `music\` folder. Each song gets mood tags: guessed from its
file name, and changed with the sliders button next to it. The moods are
Cinematic, Dramatic, Tense, Dark, Mysterious, Sad, Calm, Uplifting, Action,
Romantic, Ambient and Historical. Press play to listen. Tag songs well: the
tags are how Studio picks them. Only use music you're allowed to use:
copyrighted songs get YouTube Content ID claims.

**Music directions in the script.** Put them on their own line, before the
part they belong to:

| In your script | What happens |
|---|---|
| `[MUSIC: soft, mysterious piano in the background]` | Plays softly under the narration until the next music direction. |
| `[Cinematic music swells - 8 seconds, no narration]` | The narration pauses and the song plays on its own at full volume for 8 seconds, then sinks under the narration that follows. |
| `Cinematic music playing.` inside an `[OPENING]` or `[VISUAL]` block | If that block has no narration, it plays on its own; if it has narration, it plays softly underneath. |
| `[MUSIC: "Ocean Waves"]` or `MUSIC: Ocean Waves` | Plays that exact song from your library. |
| `[Music fades out]` / `[Silence]` | Stops the music. |

The more detail, the better: moods (tense, eerie, sad, hopeful...),
instruments (piano, strings, drums, choir), loudness (softly, swells, loud)
and length ("for 10 seconds", "brief", "long") are all used. Songs are
measured and levelled against the voice first, so loud and quiet songs end
up at the same level. Background music sits about 20 dB under the voice,
and rises a little in pauses. Songs loop if they're shorter than their
part, and fade into each other when the music changes.

The Music library also lists every direction in the current script and
the song it gets. Studio keeps the original script in each new project.
For older projects (like one brought in with `import_terminal_run.py`),
press **Read the original script** there to pick up its directions.

### Presets (Photo and Video editors)
Both editors share the same preset files. The same preset gives the same
look on a photo and on a video.

- **Built in:** Classic (Vintage, B&W, Cinematic, Warm, Cold, Vibrant,
  Moody), Cinematic (Teal & Orange, Night City, Desert Heat, Documentary
  Clean), Film (Film Fade, Warm Film Stock, Pastel), Colour (Golden Hour,
  Nordic Blue, Forest Green), Black & white (Matte B&W, Noir) and LUTs
  (Bleach Bypass). They're in `presets\builtin\`.
- **Import:** press **Import** above the presets and choose one or more
  Lightroom / Camera Raw presets (`.xmp`, `.lrtemplate`), colour LUTs
  (`.cube`) or Studio presets (`.json`). They appear under **Your presets**
  in both editors. Lightroom settings are translated one by one: exposure,
  contrast, highlights, shadows, whites, blacks, temperature, tint,
  vibrance, saturation, clarity, texture, dehaze, sharpening, grain,
  vignette, split toning/colour grading, per-colour hue/saturation/
  luminance, tone curves, black & white. The result is close to
  Lightroom's but not identical. Lightroom's own processing isn't public,
  and settings that need raw files (lens profiles, masks, noise reduction)
  are skipped.
- **Save your own:** pick a preset, adjust the sliders, then press **Save as
  preset** and name it.
- **Delete:** hover over one of your presets and press **×**.
- **Preset packs:** import a `.zip` (how most Lightroom preset packs come)
  and every `.xmp`, `.lrtemplate`, `.cube` and `.json` inside is added in one
  go, grouped under the pack's name.
- **Manage** (next to Import, in either editor) opens the preset manager:
  rename or delete your presets, **Export Lightroom .xmp** (Lightroom
  Classic: Develop → Presets → + → Import Presets), Studio `.json` or LUT
  `.cube`, and **Export all mine** as one `.zip` for backups. Exports go to
  `saved\presets\`.
- Imported Lightroom files are kept exactly as they were (in
  `presets\user\originals\`), so exporting one gives back the identical
  file. Presets made in Studio are written out as new Lightroom presets with
  the same settings.
- Your presets are in `presets\user\`. Copy that folder to share them or
  back them up.

### 4. Thumbnails
1. Pick a background: choose one of your finished videos and press **Use
   its frames** (Studio picks the 8 sharpest, most colourful moments),
   **Import a video or picture**, or describe a picture and press **AI
   picture** (ComfyUI draws it in the chosen style; about a minute). Click
   any tile to use it.
2. Type the title. Put `*stars*` around words to colour them, e.g.
   `The *ghost* ship`. Add an optional tag (e.g. "Unsolved mystery").
3. Choose the layout (text on the left, in the centre or along the bottom),
   font, text size, colours, and a **Look** (any photo preset). Switches
   control capitals, the shade behind the text, outline and shadow,
   punchier colours and dark edges.
4. Save. Thumbnails are 1280 × 720 (YouTube's size), and JPGs are kept under
   YouTube's 2 MB limit. They go to `saved\thumbnails\`, plus a copy in the
   video's `output\` folder if it came from one of your videos.

Fonts: Studio finds bold Windows fonts (Impact, Arial Black, Segoe UI
Black, Bahnschrift...). To use your own, put a `.ttf` or `.otf` file in a
`fonts\` folder inside `ai_video_pipeline` and reopen the Thumbnails tab.

### 2. Photo Editor
Drop in a photo: JPG, PNG, HEIC (iPhone), WEBP, TIFF, PSD, AVIF, JPEG XL,
BMP, GIF and more, or a **camera RAW** file: Canon CR2/CR3/CRW, Nikon
NEF/NRW, Sony ARW/SRF/SR2, Adobe DNG, Fujifilm RAF, Olympus/OM ORF,
Panasonic RW2, Pentax PEF, Samsung SRW, Leica RWL, Sigma X3F, Hasselblad
3FR/FFF, Phase One IIQ, GoPro GPR and others. RAW files are developed with
the camera's own white balance (like a neutral starting point in
Lightroom), then you edit and save them like any photo. RAW and HEIC use the
`rawpy` and `pillow-heif` packages from `requirements.txt`. If one is
missing, Studio tells you the `pip install` line to run. Pick a preset (each tile shows a preview on your own photo; see
*Presets* below for importing your own), then
fine-tune strength, brightness, contrast and saturation. Hold
**Hold for original** to compare. A save prompt appears: type a file name,
choose the format (JPG, PNG, WEBP, TIFF, BMP, GIF, AVIF) and quality, and
save. Saved at full resolution to `saved\images\`. For iPhone `.heic`
photos, run `pip install pillow-heif` once.

### 3. Video Editor
Drop in a video (MP4, MOV, MKV, AVI, WEBM, WMV, FLV, MPG, 3GP, MTS and
more). Formats your browser can't play get a quick preview copy
automatically. Pick a preset (applied straight away), then optionally
adjust brightness, contrast and saturation, change the frame shape
(16:9 for YouTube, 9:16 for Shorts/TikTok/Reels, 1:1 for Instagram),
trim the start and end, and keep **YouTube-ready sound** on to even out
the volume. Press **Apply changes** after tweaks. Switch between
**Original** and **Edited** to compare. Then name it, pick the format (MP4,
MOV, MKV, WEBM, AVI or GIF) and save. It goes to `saved\videos\`. If you
press Save with changes you haven't applied, they're applied first.

### Where things go
- `projects\<script name>_<date-time>\`: each generated video, with its
  script, AI clips (`media\`) and final video (`output\`).
- `saved\images\`, `saved\videos\` and `saved\thumbnails\`: your edited
  photos, videos and thumbnails.
- `studio_settings.json`: your ComfyUI folder and start/stop choices.
- `music\`: your music library (`library.json` holds the mood tags).
- `presets\builtin\` and `presets\user\`: preset files.
- `workspace\`: temporary files. Studio clears anything older than two days.

## Setup

### 1. System dependencies
```bash
# ffmpeg (required by moviepy and edit_my_video.py)
sudo apt install ffmpeg

# espeak-ng (required by Kokoro's phonemizer)
sudo apt install espeak-ng

# ImageMagick (required by MoviePy's TextClip for captions)
sudo apt install imagemagick
```
On Windows: install ffmpeg and ImageMagick via their installers (add
ffmpeg's `bin` folder to your PATH, or a User-level `Path` variable if
you don't have admin rights), and `pip install espeakng-loader` as an
easier alternative to a system espeak-ng install.

### 2. Python environment
Kokoro currently requires Python 3.10–3.12 (not 3.13+). If you're on a
newer default Python, install 3.12 via the Python install manager
(`py install 3.12`) and build the venv with `py -3.12 -m venv .venv`.

```bash
python -m venv .venv
source .venv/bin/activate        # .venv\Scripts\activate on Windows
pip install -r requirements.txt
```

### 3. GPU acceleration (recommended)
Install a CUDA-enabled PyTorch build so Kokoro and faster-whisper both use
your GPU instead of falling back to CPU:
```bash
pip install torch --index-url https://download.pytorch.org/whl/cu121
pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
```
The second line installs the cuBLAS/cuDNN DLLs faster-whisper's CUDA
backend needs on Windows; `captions_whisper.py` automatically finds and
loads them from your venv, no manual PATH edit required. If GPU loading
still fails for any reason, it automatically falls back to CPU (int8) —
slower, but it won't crash your run.

### 4. Stock/archive media API keys (for `--auto-media`)
- Pexels (primary): sign up free at pexels.com/api — required for `--auto-media`.
- Pixabay (fallback): sign up free at pixabay.com/api/docs — optional.
- Archive.org: no key needed, used automatically as a further fallback.

Set them as environment variables (PowerShell):
```powershell
$env:PEXELS_API_KEY = "your_pexels_key"
$env:PIXABAY_API_KEY = "your_pixabay_key"
```
Use the **User variables** section of Windows' Environment Variables GUI
(not System variables) if you don't have admin rights — "New", not
"Edit" on Path, since it needs its own separate name/value entry.

## Usage

### Quick test (no media needed)
```bash
python pipeline.py example_script.txt --placeholder
```
Generates colored placeholder clips instead of real visuals, so you can
check voice quality and caption timing immediately.

### Full run with AI-generated visuals (default)
Wan2.1 is the actual visual for every scene, seeded with a matching
reference photo pulled from Pexels/Pixabay/Archive.org so the generation
is grounded in something real rather than a blind text prompt. Requires
ComfyUI running locally with Wan2.1 I2V set up, and a saved workflow
exported as API format at `wan_i2v_workflow.json`:
```bash
python pipeline.py my_script.txt --auto-media
```
If ComfyUI isn't running, or a generation fails, that one scene falls
back to using the reference photo itself rather than breaking the run —
stock media is never the *primary* visual in this mode, only a safety net.

To skip the reference photo and generate purely from the text prompt:
```bash
python pipeline.py my_script.txt --auto-media --no-reference --comfyui-workflow wan_t2v_workflow.json
```

### Legacy: stock/archive media as the visuals (no AI generation)
```bash
python pipeline.py my_script.txt --auto-media --stock-primary
```
Searches each scene's text against Pexels → Pixabay → Archive.org in
order and downloads the first match. Add `--media-type video` for stock
video clips instead of photos. Add `--comfyui-fallback` to AI-generate
only the scenes no stock source could match.

### Full run with your own media
1. Drop media into `media/`, named `scene_000.jpg`, `scene_001.mp4`, etc.
   (extension doesn't matter, order matters — matches scene order in
   your script top to bottom).
2. Run:
   ```bash
   python pipeline.py my_script.txt --media-dir media
   ```
   (no `--auto-media`, so nothing gets fetched or generated — your files
   in `media/` are used as-is).

### Moving a terminal run into Studio
If you started a video with `pipeline.py` and stopped it, bring it into
Studio once with:
```
python import_terminal_run.py mary_celeste_clean.txt
```
It copies the script, prompts and finished clips into a Studio project, and
leaves your originals alone. It then appears under **Unfinished videos**.

### Stopping and continuing a long run from the terminal
Runs started with `pipeline.py` can be continued too. Stop with **Ctrl+C**,
then later run **the exact same command** again: clips already made are
skipped (the log says `already made, skipping`). Don't re-run
`prepare_script.py` in between, because re-saving the script makes older
clips look out of date. To pause a terminal run without stopping it, create
an empty file named `PAUSE` in the `media` folder (in PowerShell:
`New-Item media\PAUSE`). It waits after the current clip until you delete
the file.

### Cleaning up a documentary/shooting script first
```bash
python prepare_script.py "My Raw Script.txt" --out clean_script.txt --lines-per-scene 2
python pipeline.py clean_script.txt --auto-media --no-reference --comfyui-workflow wan_t2v_workflow.json
```
This writes two files:
- `clean_script.txt`: the narration only, which is what gets voiced.
- `clean_script.visuals.json`: one Wan2.1 prompt per scene, built from the
  script's `[VISUAL]` directions, which is what gets drawn.

`fetch_media.py` picks up the `.visuals.json` automatically when it sits next
to the script with the matching name. Sound cues ("Sound of waves"), black
screens and on-screen text are left out, since a video model can't draw them.
When one direction block covers several scenes, the scenes take its shots in
turn with different camera angles. Open the `.visuals.json` in any text editor
to rewrite prompts before a long run. If you edit `clean_script.txt` itself,
re-run `prepare_script.py` so the two stay in step (a mismatch is detected, and
the narration is used as prompts instead). Change the look of every prompt
with `--style "..."`.

### Editing your own footage into a YouTube-ready video
```bash
python edit_my_video.py my_clip.mp4 --out output/youtube_ready.mp4
python edit_my_video.py clip1.mp4 clip2.mp4 --format vertical --captions
```
Trims (optional `--trim-start`/`--trim-end`), scales/pads to a standard
resolution without distorting aspect ratio, normalizes audio loudness to
YouTube's -14 LUFS target, concatenates multiple clips, and can
auto-transcribe + burn in captions.

### Applying filters to photos
```bash
python filter_photos.py photo.jpg --filter cinematic
python filter_photos.py my_photos/ --filter vintage --out filtered/
python filter_photos.py --list-filters
```
Filters: `vintage`, `bw`, `cinematic`, `warm`, `cold`, `vibrant`, `moody`.

### Useful pipeline.py flags
- `--voice chatterbox` — the Chatterbox voice (`chatterbox:<name>` copies `voices\<name>.wav`)
- `--voice af_bella` / `am_adam` / `am_michael` — different Kokoro voices
- Captions are **off by default** — no transcription runs and no text is
  burned into the video. Add `--captions` to turn them on for a run.
- `--whisper-model medium` — faster captions when `--captions` is on
- `--out-root output2` — keep multiple runs separate
- `--music script` (default) follows the script's music directions (from
  `<script>.music.json`, written by Studio or `prepare_script.py`);
  `--music one --music-track "Calm Piano.mp3"` plays one song softly
  throughout; `--music off` has no music. `--music-dir` picks another folder.
- `--clip-frames 49` - AI clip length in frames at 16 fps (33 = 2 s,
  49 = 3 s, 81 = 5 s). `--no-smooth` skips motion smoothing,
  `--crossfade 0` gives hard cuts.
- `--upscale fast|best` - AI-upscale every clip to 1080p in ComfyUI
  (Real-ESRGAN or SeedVR2). `--resolution 4k` makes a 3840x2160 video.
- `--style watercolour` — draw every AI clip in one look. Keys: `documentary`
  (default), `technical`, `pen`, `ink`, `sketch`, `charcoal`, `chalk`, `noir`,
  `felt_tip`, `marker`, `vector`, `flat`, `cartoon`, `graffiti`, `halftone`,
  `manga`, `anime`, `animated_3d`, `classic_animation`, `watercolour`, `oil`,
  `impressionism`, `expressionism`, `surrealism`, `brush`, `pointillism`,
  `pop_art`, `pixel`, `concept_art`, `render_3d`, `vfx`, `ultra_realistic`,
  `low_poly`, `high_poly`, `paper_cut`, `plasticine`, `clay`. Changing the
  style of a half-finished run remakes the clips made in the old style.

## Where to get free media manually
- [Pexels](https://pexels.com) and [Pixabay](https://pixabay.com) — free
  stock photos/video, no attribution required.
- [Archive.org](https://archive.org) — public-domain newsreels,
  historical footage, NASA footage.
- Generate your own with Wan2.1 — see below.

## Wan 2.2 14B (best free quality)
Studio ships two ready-made Wan 2.2 workflows. Pick one under **ComfyUI
workflow**:

| Workflow file | Picker label | Speed on a 16 GB card |
|---|---|---|
| `wan22_t2v_14B_fast_720p.json` | Wan 2.2 14B · 720p · best quality | slowest, sharpest |
| `wan22_t2v_14B_fast_480p.json` | Wan 2.2 14B · 480p · faster | about 2.5x quicker; pair it with an upscale |
| `wan_t2v_workflow.json` | Wan 2.1 1.3B · 480p · fastest | about 75 s per 2 s clip |

Both workflows use ComfyUI's own nodes and the official settings from
ComfyUI's Wan 2.2 template. Wan 2.2 has a high-noise expert and a
low-noise expert. The lightx2v "Lightning" LoRA lets each of them run in
2 steps, so the whole clip takes 4 steps at CFG 1, euler / simple, shift 5,
at 16 fps.

At CFG 1 the negative prompt has no effect, so keeping writing out of the
clips relies on Studio removing writing from the prompts, which it already
does.

**Files (about 37 GB in total).** They come from
[Comfy-Org/Wan_2.2_ComfyUI_Repackaged](https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged)
and go into `ComfyUI\models\...`:
- `diffusion_models\wan2.2_t2v_high_noise_14B_fp8_scaled.safetensors`
- `diffusion_models\wan2.2_t2v_low_noise_14B_fp8_scaled.safetensors`
- `loras\wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors`
- `loras\wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors`
- `text_encoders\umt5_xxl_fp8_e4m3fn_scaled.safetensors` and
  `vae\wan_2.1_vae.safetensors`. You already have these from Wan 2.1.

**Optional enhancers:**
- `upscale_models\RealESRGAN_x2plus.pth`, for Fast upscaling
- `diffusion_models\seedvr2_3b_int8_convrot.safetensors` and
  `vae\seedvr2_ema_vae_fp16.safetensors`, for Best upscaling
- `frame_interpolation\film_net_fp16.safetensors`, for AI motion smoothing

Wan 2.2 14B with 16 GB of VRAM and 32 GB of RAM works, but ComfyUI moves
the two experts in and out of memory. Leave the Windows page file on
"System managed", on a fast SSD with about 40 GB free.

## Running Wan2.1 1.3B locally (AI-generated visuals — the default mode)
Your GPU (12GB VRAM) is enough to run **Wan2.1 1.3B** locally through
ComfyUI. Since `fetch_media.py` defaults to seeding each generation with
a reference photo, you want the **image-to-video (I2V)** template, not
text-to-video — I2V takes a starting image input, which is exactly what
lets the reference photo ground the generation.

1. Install/update ComfyUI (`git pull origin master` if you already have it).
2. Download from `huggingface.co/Comfy-Org/Wan_2.1_ComfyUI_repackaged`:
   - The I2V diffusion model (e.g. `wan2.1_i2v_480p_14B_...` — check for
     a 1.3B I2V variant, or use the 1.3B T2V model with `--no-reference`
     if only T2V is available at 1.3B) → `ComfyUI/models/diffusion_models/`
   - `umt5_xxl_fp8_e4m3fn_scaled.safetensors` → `ComfyUI/models/text_encoders/`
   - `clip_vision_h.safetensors` → `ComfyUI/models/clip_vision/` (I2V needs this, T2V doesn't)
   - `wan_2.1_vae.safetensors` → `ComfyUI/models/vae/`
3. Launch ComfyUI, load the Wan2.1 I2V template (Workflow → Browse Templates).
4. Test it manually once with a sample image + prompt to confirm the
   workflow runs end to end.
5. Export the working workflow via ComfyUI's "Save (API Format)" option
   as `wan_i2v_workflow.json` in this project folder — `fetch_media.py`
   edits this JSON directly to inject each scene's prompt and reference image.

**If your GPU can only comfortably run the 1.3B T2V model** (I2V variants
tend to be larger), use `--no-reference` to skip image seeding and
generate from text prompts alone, with a `wan_t2v_workflow.json` export
instead — pass it via `--comfyui-workflow wan_t2v_workflow.json`.

Prompt descriptively with camera movement ("slow pan", "static shot"),
keep resolution at 480p to start, ~5 second clips (81 frames @ 16fps).
The 14B Wan2.1 variants need far more VRAM than 12GB comfortably gives —
check actual VRAM requirements for whichever specific model file you pick.

## Troubleshooting
- **TextClip errors about ImageMagick policy**: Ubuntu's ImageMagick
  ships with a security policy that blocks text rendering by default.
  Edit `/etc/ImageMagick-6/policy.xml` and comment out the line
  restricting `@` or `text` operations.
- **`cublas64_12.dll is not found`**: run
  `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` — `captions_whisper.py`
  auto-detects and loads them. Falls back to CPU automatically either way.
- **Kokoro `kokoro>=0.9.4` install fails / version mismatch errors**:
  Kokoro needs Python 3.10–3.12, not 3.13+. Rebuild your venv with
  `py -3.12 -m venv .venv` (Windows) after installing Python 3.12.
- **`TypeError: Cannot interpret 'torch.float32' as a data type`**:
  fixed in this version of `tts_kokoro.py` — Kokoro returns torch
  tensors, which get converted to numpy before use.
- **Kokoro voice sounds clipped between scenes**: increase the silence
  gap in `tts_kokoro.py` (`np.zeros(int(SAMPLE_RATE * 0.4), ...)`).
- **Out of VRAM on Whisper**: use `--whisper-model medium` or `small`
  instead of `large-v3`.
- **`--auto-media` rate-limited**: Pexels free tier is 200 requests/hour.
  A long script (many scenes) can approach this if rerun repeatedly in
  the same hour — wait and rerun; already-generated narration/captions
  are cached in `output/` so you won't redo that work.
