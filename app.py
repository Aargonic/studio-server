"""
Studio - the front end for the AI video pipeline.

Run it with:   python app.py
It starts a small web server on your own PC (http://127.0.0.1:7860) and
opens it in your browser. Nothing is put online - the server only accepts
connections from this computer.

Three tabs:
  Video Generator - import a script, check/fix its formatting, generate a video
  Photo Editor    - import a photo, apply presets/adjustments, save in any format
  Video Editor    - import a video, apply presets/trim/reshape, save in any format

Uses only the Python standard library plus what the pipeline already needs
(Pillow, ffmpeg), so there's nothing extra to install.
"""
import os
import re
import sys
import json
import time
import uuid
import shutil
import socket
import argparse
import mimetypes
import threading
import subprocess
import webbrowser
import traceback
import urllib.request
import urllib.parse
from collections import deque
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

import editor_tools as et
import script_tools as st
import styles
import fetch_media as fm
import music
import looks
import server_pack
import cluster
import cluster_queue
import thumbnail_tools as tt
import comfy_launcher
import phone
import shot_edits
import tts_chatterbox
import onscreen

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(ROOT, "web")
WORKSPACE = os.path.join(ROOT, "workspace")      # scratch space, safe to delete
PROJECTS = os.path.join(ROOT, "projects")        # one folder per generated video
SAVED = os.path.join(ROOT, "saved")              # edited photos/videos you saved
SAVED_IMAGES = os.path.join(SAVED, "images")
SAVED_VIDEOS = os.path.join(SAVED, "videos")
SAVED_THUMBS = os.path.join(SAVED, "thumbnails")
MUSIC_DIR = music.DEFAULT_MUSIC_DIR              # your songs for the Music library
SERVABLE_ROOTS = (WORKSPACE, PROJECTS, SAVED, MUSIC_DIR)

COMFYUI_URL = os.environ.get("COMFYUI_URL", "http://127.0.0.1:8188")
# First guess at how long Wan2.1 takes per clip, before the real pace on
# this PC has been measured (it's measured from the first finished clip on).
SECONDS_PER_AI_CLIP = 110     # Wan2.1 1.3B, 33 frames, 16 GB card (measured 69-78 s + loading)


def seconds_per_clip(workflow: str, clip_frames: int) -> float:
    """Rough time for one AI clip, by model and size (refined live as clips finish)."""
    name = (workflow or "").lower()
    if "wan22" in name or "wan2.2" in name or "wan2_2" in name:
        base = 330 if "720" in name else 130          # 14B + 4-step LoRA, 81 frames (480p measured: 85 s for 49)
        return base * (clip_frames + 15) / 96
    return SECONDS_PER_AI_CLIP * (clip_frames + 15) / 48
PREVIEW_MAX_SIDE = 1600

mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/avif", ".avif")
mimetypes.add_type("text/javascript", ".js")

# Kokoro's American-English voices (the pipeline uses lang_code 'a')
VOICES = [
    ("af_heart", "Heart", "female"), ("af_bella", "Bella", "female"),
    ("af_nicole", "Nicole", "female"), ("af_sarah", "Sarah", "female"),
    ("af_sky", "Sky", "female"), ("af_nova", "Nova", "female"),
    ("af_river", "River", "female"), ("af_jessica", "Jessica", "female"),
    ("af_kore", "Kore", "female"), ("af_aoede", "Aoede", "female"),
    ("af_alloy", "Alloy", "female"),
    ("am_michael", "Michael", "male"), ("am_adam", "Adam", "male"),
    ("am_eric", "Eric", "male"), ("am_liam", "Liam", "male"),
    ("am_onyx", "Onyx", "male"), ("am_echo", "Echo", "male"),
    ("am_fenrir", "Fenrir", "male"), ("am_puck", "Puck", "male"),
]


def console_python() -> str:
    """The pipeline runs under python.exe with a hidden console, even when
    Studio itself was started with pythonw.exe. Its ffmpeg children then
    share that hidden console instead of each popping up a window."""
    exe = sys.executable
    if os.name == "nt" and os.path.basename(exe).lower() == "pythonw.exe":
        candidate = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(candidate):
            return candidate
    return exe


class UserError(Exception):
    """A problem to show the user as-is (bad input, missing file...)."""


# ------------------------------------------------------------------- jobs --

class Job:
    def __init__(self, kind: str, stages: list = None):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.status = "running"          # running | done | error | cancelled
        # stages: (key, label, weight) or (key, label, weight, estimated_seconds)
        self.stages = [{"key": st_[0], "label": st_[1], "weight": st_[2],
                        "estimate": st_[3] if len(st_) > 3 else None,
                        "state": "pending", "progress": 0.0, "detail": "",
                        "started": None, "m_time": None, "m_prog": 0.0, "m_paused": 0.0}
                       for st_ in (stages or [])]
        self.progress = 0.0
        self.detail = ""
        self.log = deque(maxlen=400)
        self.result = None
        self.error = None
        self.warnings = []
        self.started = time.time()
        self.finished = None
        self.proc_holder = {}            # ffmpeg / pipeline process, for cancelling
        self.cancel_requested = False
        self.pause_requested = False     # Pause pressed; waits for the current clip
        self.paused = False              # the pipeline is actually waiting
        self.paused_since = None
        self.paused_total = 0.0
        self.lock = threading.Lock()

    # stage helpers ------------------------------------------------------
    def set_stage(self, key: str, progress: float = None, detail: str = None):
        with self.lock:
            seen = False
            for s in self.stages:
                if s["key"] == key:
                    seen = True
                    if s["state"] != "active":
                        s["started"] = time.time()
                    s["state"] = "active"
                    if progress is not None:
                        s["progress"] = max(0.0, min(1.0, progress))
                    if detail is not None:
                        s["detail"] = detail
                elif not seen and s["state"] != "skipped":
                    s["state"], s["progress"] = "done", 1.0
            self._recompute()

    def paused_so_far(self, now=None) -> float:
        now = now or time.time()
        return self.paused_total + ((now - self.paused_since) if self.paused and self.paused_since else 0)

    def mark_measure(self, key: str):
        """Start timing this stage's pace from now (e.g. from the first clip
        actually being made, not ones skipped from an earlier run)."""
        with self.lock:
            for s in self.stages:
                if s["key"] == key and s["m_time"] is None:
                    s["m_time"], s["m_prog"], s["m_paused"] = time.time(), s["progress"], self.paused_so_far()

    def set_paused(self, paused: bool):
        with self.lock:
            now = time.time()
            if paused and not self.paused:
                self.paused, self.paused_since = True, now
            elif not paused and self.paused:
                self.paused_total += now - (self.paused_since or now)
                self.paused, self.paused_since = False, None
                self.pause_requested = False

    def finish_stages(self):
        with self.lock:
            for s in self.stages:
                if s["state"] != "skipped":
                    s["state"], s["progress"] = "done", 1.0
            self.progress = 1.0

    def _recompute(self):
        total = sum(s["weight"] for s in self.stages if s["state"] != "skipped") or 1
        self.progress = sum(s["weight"] * s["progress"] for s in self.stages
                            if s["state"] != "skipped") / total

    def simple_progress(self, fraction: float, detail: str = None):
        with self.lock:
            self.progress = max(0.0, min(1.0, fraction))
            if detail is not None:
                self.detail = detail

    def _stage_eta(self):
        """Time left, stage by stage: the running stage is timed from how fast
        it's actually going on this PC; stages not started yet use their
        estimate. Returns None if the stages don't have estimates."""
        if not self.stages or any(s["estimate"] is None for s in self.stages):
            return None
        if self.paused:
            return None  # nothing is moving - the page shows "Paused" instead
        now = time.time()
        remaining = 0.0
        for s in self.stages:
            if s["state"] in ("done", "skipped"):
                continue
            if s["state"] == "active":
                p = s["progress"]
                if s["m_time"] is not None:   # timed from a later starting point
                    ran = now - s["m_time"] - (self.paused_so_far(now) - s["m_paused"])
                    made = p - s["m_prog"]
                else:
                    ran = now - (s["started"] or now)
                    made = p
                if made > 0 and ran > 20:
                    remaining += ran / made * (1 - p)       # measured pace
                else:
                    remaining += max(s["estimate"] * (1 - p), s["estimate"] - ran, 0)
            else:
                remaining += s["estimate"]
        return remaining

    def to_dict(self) -> dict:
        with self.lock:
            end = self.finished or time.time()
            elapsed = end - self.started - self.paused_so_far(end)   # time spent working
            eta = None
            if self.status == "running":
                eta = self._stage_eta()
                if eta is None and 0.02 < self.progress < 1:
                    eta = elapsed / self.progress * (1 - self.progress)
            return {
                "id": self.id, "kind": self.kind, "status": self.status,
                "progress": round(self.progress, 4), "detail": self.detail,
                "stages": [dict(s) for s in self.stages],
                "log": list(self.log)[-200:], "result": self.result,
                "error": self.error, "warnings": list(self.warnings),
                "elapsed": round(elapsed), "eta": round(eta) if eta else None,
                "paused": self.paused, "pause_requested": self.pause_requested,
            }


JOBS = {}
JOBS_LOCK = threading.Lock()


def start_job(job: Job, target, *args):
    with JOBS_LOCK:
        JOBS[job.id] = job

    def runner():
        try:
            target(job, *args)
            with job.lock:
                if job.status == "running":
                    job.status = "done"
        except et.Cancelled:
            with job.lock:
                job.status = "cancelled"
        except (UserError, ValueError) as e:
            with job.lock:
                job.status = "cancelled" if job.cancel_requested else "error"
                job.error = str(e)
        except Exception as e:  # unexpected - keep details in the log
            with job.lock:
                job.status = "cancelled" if job.cancel_requested else "error"
                job.error = str(e) or e.__class__.__name__
                job.log.append(traceback.format_exc())
        finally:
            job.finished = time.time()
    threading.Thread(target=runner, daemon=True).start()
    return job


def kill_process_tree(proc):
    """Stop a process and anything it started (e.g. ffmpeg under the pipeline)."""
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       capture_output=True, creationflags=et.NO_WINDOW)
    else:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def remove_pause_flag(job: Job):
    flag = job.proc_holder.get("pause_flag")
    if flag and os.path.exists(flag):
        try:
            os.remove(flag)
        except OSError:
            pass


def pause_job(job: Job):
    with job.lock:
        if job.kind != "generate" or job.status != "running":
            raise UserError("There's no video being generated to pause.")
        visuals = next((s for s in job.stages if s["key"] == "visuals"), None)
        if not visuals or visuals["state"] != "active":
            raise UserError("Pausing works while the clips are being made. "
                            "The last steps only take a few minutes.")
        job.pause_requested = True
    with open(job.proc_holder["pause_flag"], "w") as f:
        f.write("Studio: remove this file to resume\n")


def resume_job(job: Job):
    remove_pause_flag(job)
    with job.lock:
        if not job.paused:          # pressed Resume before the pause took hold
            job.pause_requested = False


def cancel_job(job: Job):
    with job.lock:
        if job.status != "running":
            return
        job.cancel_requested = True
    job.proc_holder["cancelled"] = True
    kill_process_tree(job.proc_holder.get("proc"))
    remove_pause_flag(job)
    if job.kind == "generate" and job.proc_holder.get("uses_comfyui"):
        # Stop the clip ComfyUI is making right now and drop anything queued
        for path, body in (("/interrupt", {}), ("/queue", {"clear": True})):
            try:
                req = urllib.request.Request(COMFYUI_URL + path, data=json.dumps(body).encode(),
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=3).read()
            except Exception:
                pass


# -------------------------------------------------------------- utilities --

def now_stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def file_url(path: str) -> str:
    rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
    return "/files/" + urllib.parse.quote(rel) + f"?v={int(os.path.getmtime(path) * 1000)}"


def upload_path(upload_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{12}", upload_id or ""):
        raise UserError("Unknown upload - please import the file again.")
    folder = os.path.join(WORKSPACE, "uploads", upload_id)
    files = os.listdir(folder) if os.path.isdir(folder) else []
    if not files:
        raise UserError("That upload is gone - please import the file again.")
    return os.path.join(folder, files[0])


def workspace_dir(kind: str, item_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{12}", item_id or ""):
        raise UserError("Unknown item - please import the file again.")
    path = os.path.join(WORKSPACE, kind, item_id)
    if not os.path.isdir(path):
        raise UserError("That item is gone - please import the file again.")
    return path


def comfyui_status() -> dict:
    try:
        with urllib.request.urlopen(COMFYUI_URL + "/system_stats", timeout=2) as r:
            stats = json.loads(r.read() or b"{}")
        devices = stats.get("devices") or [{}]
        return {"online": True, "url": COMFYUI_URL, "gpu": devices[0].get("name", "")}
    except Exception:
        return {"online": False, "url": COMFYUI_URL}


def api_comfyui(_body=None):
    """ComfyUI's status for the pill, including whether Studio is starting it."""
    info = comfyui_status()
    launch = comfy_launcher.status(COMFYUI_URL)
    settings = comfy_launcher.load_settings()
    info.update(state=launch["state"], error=launch.get("error"), since=launch.get("since"),
                started_by_studio=launch["ours"], log=launch["log"],
                folder=launch["folder"] or comfy_launcher.find_folder(),
                autostart=settings["comfyui_autostart"],
                stop_on_close=settings["comfyui_stop_on_close"])
    return info


def _comfy_offline_msg(purpose: str) -> str:
    state = comfy_launcher.status(COMFYUI_URL)["state"]
    if state == "starting":
        return f"ComfyUI is still starting - give it a minute, then try again {purpose}."
    return (f"ComfyUI isn't running. Click the ComfyUI pill at the top right and press "
            f"Start ComfyUI, then try again {purpose}.")


def api_enhancers(_body=None):
    """Which upscalers / interpolators ComfyUI has installed, for the Generate page."""
    import enhance
    if not comfyui_status()["online"]:
        return {"online": False}
    have = enhance.installed(COMFYUI_URL)
    return {"online": True, "fast": bool(have["esrgan"]), "fast_model": have["esrgan"],
            "best": bool(have["seedvr2"] and have["seedvr2_vae"]), "best_model": have["seedvr2"],
            "film": bool(have["film"]), "video_nodes": have["video_nodes"]}


# ------------------------------------------------------------ server mode --

def start_cluster_finish(project_id: str, opts: dict) -> Job:
    """Narration + final video for a video whose clips came back from the cluster."""
    project_dir = _project_dir(project_id)
    with open(os.path.join(project_dir, "script.txt"), encoding="utf-8") as f:
        words = len(f.read().split())
    audio_s = words / st.WORDS_PER_MINUTE * 60
    stages = [("narration", "Narration", None, audio_s / 30 + 30)]
    if opts.get("captions") or opts.get("subtitles"):
        stages.append(("captions", "Captions", None, audio_s / 8 + 30))
    stages.append(("assemble", "Final video", None, audio_s * 0.5 + 60))
    if (opts.get("music_mode") or "off") != "off":
        stages.append(("music", "Music", None, audio_s * 0.08 + 10))
    total = sum(x[3] for x in stages)
    job = Job("cluster_finish", [(k, l, est / total, est) for k, l, _, est in stages])
    job.proc_holder["project_id"] = project_id
    o = dict(opts, visuals="server", auto_cluster=False)
    return start_job(job, run_generation, project_dir, o)


def api_cluster_queue(_body=None):
    return {"items": cluster_queue.items(), "connected": cluster.state()["connected"]}


def phone_status() -> dict:
    """What the phone page shows: the cluster queue and any video being made here."""
    queue = []
    for it in cluster_queue.items():
        on_gpu = it["state"] in ("running", "queued") and it.get("cluster_tail")
        row = {k: it.get(k) for k in ("id", "title", "state", "progress", "detail", "error", "job_id",
                                      "partition", "scenes", "shots", "quality", "added", "started", "gpus", "gpus_running", "eta",
                                      "stage", "takes",
                                      "submitted", "running_since", "updated", "continues")}
        row["tail"] = [l[:200] for l in ((it.get("cluster_tail") if on_gpu else it.get("log")) or [])[-12:]]
        # each Slurm job of the video (one per GPU) and what it's doing right now
        row["gpu_jobs"] = (it.get("gpu_jobs") or []) if it["state"] in ("running", "queued") else []
        row["final"] = os.path.basename(it["final"]) if it.get("final") else None
        if it["state"] == "done" and it.get("final") and os.path.isfile(it["final"]):
            row["watch"] = {"id": it["id"], "mb": round(os.path.getsize(it["final"]) / 1e6)}
        queue.append(row)
    with JOBS_LOCK:
        jobs = [j for j in JOBS.values() if j.kind == "generate"]
    local = []
    for j in jobs:
        if j.status != "running" and (j.finished or 0) < time.time() - 6 * 3600:
            continue
        d = j.to_dict()
        pid = j.proc_holder.get("project_id") or ""
        local.append({
            "id": d["id"], "title": re.sub(r"_\d{8}-\d{6}$", "", pid).replace("_", " ") or "Video",
            "status": d["status"], "progress": d["progress"], "detail": d["detail"], "error": d["error"],
            "elapsed": d["elapsed"], "eta": d["eta"], "paused": d["paused"],
            "watch": {"id": "job_" + d["id"], "mb": round(os.path.getsize(j.result["path"]) / 1e6)}
            if j.status == "done" and isinstance(j.result, dict) and os.path.isfile(j.result.get("path") or "")
            else None,
            "stages": [{"label": x["label"], "state": x["state"], "progress": round(x["progress"], 3)}
                       for x in d["stages"]]})
    return {"time": time.time(), "connected": cluster.state()["connected"], "queue": queue, "jobs": local}


PHONE_COPIES = os.path.join(WORKSPACE, "phone_copies")
PHONE_SMALL_ENOUGH = 60e6       # a video under 60 MB is sent as it is
_phone_copies = {}              # copy path -> {"pct": 0-100, "error": str | None} while it's being made
_phone_copies_lock = threading.Lock()


def _make_phone_copy(src: str, out: str, state: dict):
    """720p, about 2.5 Mbit/s: a tenth or less of a finished video's size, fine on a phone screen."""
    tmp = out + ".part.mp4"
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", src],
                           capture_output=True, text=True, timeout=120, creationflags=et.NO_WINDOW)
        total = float((r.stdout or "0").strip() or 0)
        p = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-vf", "scale=-2:720",
                              "-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-maxrate", "2500k",
                              "-bufsize", "5000k", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                              "-movflags", "+faststart", "-progress", "pipe:1", tmp],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, creationflags=et.NO_WINDOW)
        for line in p.stdout:
            if line.startswith("out_time_ms=") and total > 0:
                try:
                    state["pct"] = max(state["pct"], min(99, int(int(line.split("=")[1]) / 1e6 / total * 100)))
                except ValueError:
                    pass
        if p.wait() != 0 or not os.path.isfile(tmp):
            raise RuntimeError("ffmpeg couldn't make the phone-size copy")
        os.replace(tmp, out)
        # keep the 6 newest copies
        olds = sorted((os.path.join(PHONE_COPIES, f) for f in os.listdir(PHONE_COPIES) if f.endswith(".mp4")
                       and not f.endswith(".part.mp4")), key=os.path.getmtime, reverse=True)
        for f in olds[6:]:
            try:
                os.remove(f)
            except OSError:
                pass
    except Exception as e:  # noqa: BLE001 - shown on the phone
        state["error"] = str(e)[:200]
        try:
            os.remove(tmp)
        except OSError:
            pass
    finally:
        if not state.get("error"):
            with _phone_copies_lock:
                _phone_copies.pop(out, None)


def phone_video(vid: str, full: bool = False) -> dict | None:
    """What the phone needs to watch a finished video: {"path": file}, or {"pct": n} while a phone-size copy
    is being made (started by the first request), or {"error": ...}; None if there's no such video."""
    src = _phone_video_file(vid)
    if not src:
        return None
    if full or os.path.getsize(src) <= PHONE_SMALL_ENOUGH:
        return {"path": src}
    import hashlib
    os.makedirs(PHONE_COPIES, exist_ok=True)
    out = os.path.join(PHONE_COPIES, hashlib.sha1(f"{src}|{os.path.getmtime(src)}|{os.path.getsize(src)}"
                                                  .encode("utf-8")).hexdigest()[:16] + ".mp4")
    if os.path.isfile(out):
        return {"path": out}
    with _phone_copies_lock:
        state = _phone_copies.get(out)
        if state and state.get("error"):
            _phone_copies.pop(out)                     # show the error once; asking again tries again
            return {"error": state["error"]}
        if not state:
            state = _phone_copies[out] = {"pct": 0, "error": None}
            threading.Thread(target=_make_phone_copy, args=(src, out, state), daemon=True).start()
    return {"pct": state["pct"]}


def _phone_video_file(vid: str) -> str | None:
    """The finished video the phone asks to watch: a cluster-queue entry's id, or "job_<id>" for one made here."""
    if vid.startswith("job_"):
        with JOBS_LOCK:
            j = JOBS.get(vid[4:])
        path = (j.result or {}).get("path") if j is not None and j.kind == "generate" and j.status == "done" \
            and isinstance(j.result, dict) else None
    else:
        with cluster_queue.LOCK:
            it = next((x for x in cluster_queue._load() if x["id"] == vid), None)
        path = it.get("final") if it and it["state"] == "done" else None
    return path if path and path.lower().endswith(".mp4") and os.path.isfile(path) else None


# Opening Studio when Windows starts: a normal shortcut in your Startup folder (same as the desktop one)
STARTUP_LINK = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs",
                            "Startup", "Studio Server.lnk")


def startup_enabled() -> bool:
    return os.path.isfile(STARTUP_LINK)


def set_startup(on: bool):
    if not on:
        if os.path.isfile(STARTUP_LINK):
            os.remove(STARTUP_LINK)
        return
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pythonw):
        pythonw = sys.executable
    env = dict(os.environ, ST_LINK=STARTUP_LINK, ST_EXE=pythonw, ST_DIR=ROOT,
               ST_ARGS=f'"{os.path.join(ROOT, "studio_app.py")}"', ST_ICON=os.path.join(ROOT, "web", "studio.ico") + ",0")
    script = ("$l=(New-Object -ComObject WScript.Shell).CreateShortcut($env:ST_LINK);"
              "$l.TargetPath=$env:ST_EXE;$l.Arguments=$env:ST_ARGS;$l.WorkingDirectory=$env:ST_DIR;"
              "$l.IconLocation=$env:ST_ICON;$l.Description='Studio Server (opens when Windows starts)';$l.Save()")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env=env,
                       capture_output=True, text=True, timeout=60, creationflags=et.NO_WINDOW)
    if not os.path.isfile(STARTUP_LINK):
        raise UserError("Windows wouldn't add Studio to your Startup folder. " + (r.stderr or "").strip()[:200])


def api_phone(_body=None):
    info = phone.links()
    info["startup"] = startup_enabled()
    main_link = info["remote"] or info["home"] or info["tailscale"]   # the anywhere link also works at home
    info["qr"] = phone.qr_svg(main_link) if main_link and info["running"] else ""
    info["qr_tailscale"] = phone.qr_svg(info["tailscale"]) if info["tailscale"] and info["running"] else ""
    return info


def api_phone_action(body):
    action = body.get("action")
    if action in ("on", "off"):
        phone.set_enabled(action == "on")
    elif action in ("startup_on", "startup_off"):
        set_startup(action == "startup_on")
    elif action in ("remote_on", "remote_off"):
        phone.set_remote(action == "remote_on")
    elif action == "new_key":
        phone.new_key()
    else:
        raise ValueError("Unknown action.")
    return api_phone()


# ------------------------------------------------------------ shot editor --

def _editable_project(body) -> str:
    project_dir = _project_dir(body.get("project_id", ""))
    if not shot_edits.has_plan(project_dir):
        raise UserError("This video has no shot plan to edit. The shot editor works on Best-quality "
                        "videos made on the cluster.")
    return project_dir


def _last_opts(project_id: str) -> dict | None:
    """The settings this video was last made with (from the cluster queue)."""
    with cluster_queue.LOCK:
        items_ = cluster_queue._load()
    it = next((x for x in reversed(items_) if x["project_id"] == project_id and x.get("opts")), None)
    return dict(it["opts"]) if it else None


def api_shots(body):
    project_dir = _editable_project(body)
    scenes = fm.load_scenes(os.path.join(project_dir, "script.txt"))
    out = shot_edits.overview(project_dir, scenes)
    for sc in out:
        for sh in sc["shots"]:
            sh["thumb"] = file_url(sh["thumb"]) if sh.get("thumb") else None
            sh["still"] = file_url(sh["still"]) if sh.get("still") else None
            if sh.get("file"):
                sh["file_name"] = os.path.basename(sh["file"])
    todo = shot_edits.needs_cluster(project_dir)
    final = os.path.join(project_dir, "output", "final_video.mp4")
    with cluster_queue.LOCK:        # is this video waiting for its storyboard to be approved?
        rev = next((x for x in cluster_queue._load()
                    if x["project_id"] == body["project_id"] and x["state"] == "review"), None)
    return {"project_id": body["project_id"], "scenes": out, "cluster_shots": len(todo),
            "review": {"id": rev["id"], "redraw": len(shot_edits.stills_to_redraw(project_dir)),
                       "takes": rev.get("takes") or 1, "gpus": rev.get("gpus") or 1} if rev else None,
            "edited_scenes": len(shot_edits.load_edits(project_dir)),
            "has_opts": _last_opts(body["project_id"]) is not None,
            "final": file_url(final) if os.path.isfile(final) else None,
            "stock_ok": bool(os.environ.get("PEXELS_API_KEY") or comfy_launcher.load_settings().get("pexels_key"))}


def api_shots_edit(body):
    project_dir = _editable_project(body)
    own = upload_path(body["upload_id"]) if body.get("upload_id") else None
    try:
        shot_edits.edit_shot(project_dir, int(body.get("scene", -1)), int(body.get("shot", -1)),
                             body.get("change") or {}, own_file=own)
    except ValueError as e:
        raise UserError(str(e))
    return api_shots(body)


def api_shots_revert(body):
    project_dir = _editable_project(body)
    shot_edits.revert_scene(project_dir, int(body.get("scene", -1)))
    return api_shots(body)


def api_shots_preview(body):
    """A short preview of a diagram, before using it."""
    import diagrams
    spec = body.get("diagram") or {}
    try:
        spec = shot_edits._clean_diagram(spec)
    except ValueError as e:
        raise UserError(str(e))
    out = os.path.join(WORKSPACE, "previews", f"diagram_{uuid.uuid4().hex[:8]}.mp4")
    diagrams.render(spec, out, 4.0)
    return {"url": file_url(out)}


def api_shots_apply(body):
    """Remakes what changed: AI shots on the cluster (then finished here), or just finishes here."""
    project_id = body.get("project_id", "")
    project_dir = _editable_project(body)
    opts = _last_opts(project_id)
    if not opts:
        raise UserError("Studio doesn't know this video's settings (voice, grade...). "
                        "Make it again from the start card instead.")
    if shot_edits.needs_cluster(project_dir):
        if not cluster.state()["connected"]:
            raise UserError("Some changed shots need the cluster. Connect Studio to the cluster first.")
        title = re.sub(r"_\d{8}-\d{6}$", "", project_id).replace("_", " ")
        opts["storyboard"] = False       # you've just looked at these shots: make them straight away
        try:
            it = cluster_queue.add(project_id, project_dir, f"{title}: edited shots", opts)
        except ValueError as e:
            raise UserError(str(e))
        return {"queued": {k: it[k] for k in ("id", "state", "detail", "title")}}
    with JOBS_LOCK:
        busy = [j for j in JOBS.values() if j.kind in ("generate", "cluster_finish") and j.status == "running"]
    if busy:
        raise UserError("Studio is already making a video. Try again when it's done.")
    job = start_cluster_finish(project_id, opts)
    return {"job": job.id}


def api_cluster_queue_action(body):
    action, iid = body.get("action"), body.get("id", "")
    try:
        if action == "cancel":
            cluster_queue.cancel(iid)
        elif action == "retry":
            cluster_queue.retry(iid)
        elif action == "steady":
            cluster_queue.remake_steady(iid)
        elif action in ("approve", "redraw"):
            cluster_queue.review(iid, action == "approve")
        elif action == "remove":
            cluster_queue.remove(iid)
        elif action == "clear":
            cluster_queue.clear_finished()
        elif action == "open":
            it = next((x for x in cluster_queue.items() if x["id"] == iid), None)
            if not it or not it.get("final") or not os.path.isfile(it["final"]):
                raise UserError("That video isn't there any more.")
            open_in_file_manager(it["final"])
        else:
            raise UserError("Unknown action.")
    except ValueError as e:
        raise UserError(str(e))
    return api_cluster_queue()


def api_cluster_state(_body=None):
    return cluster.state()


def api_cluster_nodes(body):
    """How busy each GPU group is and how many jobs you may run at once (asked from the cluster, kept a minute)."""
    try:
        data = cluster.nodes(0 if (body or {}).get("refresh") else 60)
    except cluster.ClusterError as e:
        raise UserError(str(e))
    return {"nodes": data, "max_gpus": cluster.MAX_GPUS, "checked": time.time()}


def api_cluster_save(body):
    try:
        cluster.save_config(host=body.get("host"), user=body.get("user"),
                            partition=body.get("partition"), port=body.get("port"))
    except cluster.ClusterError as e:
        raise UserError(str(e))
    return cluster.state()


def api_cluster_connect(body):
    api_cluster_save(body)
    try:
        r = cluster.open_connect_window()
    except cluster.ClusterError as e:
        raise UserError(str(e))
    return dict(cluster.state(), **r)


def api_cluster_test(body):
    if body:
        api_cluster_save(body)
    try:
        r = cluster.test()
    except cluster.ClusterError as e:
        raise UserError(str(e))
    return dict(cluster.state(), test=r)


def api_server_pack(body):
    """Write the job pack (one ready-to-run workflow per scene) for the GPU server."""
    project_dir = _project_dir(body.get("project_id", ""))
    workflow = body.get("workflow") or ""
    if workflow not in list_workflows():
        raise UserError("Choose the ComfyUI workflow the server should run.")
    style = body.get("style") or styles.DEFAULT_STYLE
    if style not in styles.STYLES:
        raise UserError("Unknown style.")
    clip_frames = int(body.get("clip_frames") or 49)
    if clip_frames not in (33, 49, 81):
        raise UserError("Unknown clip length.")
    upscale = body.get("upscale") or "off"
    if upscale not in ("off", "fast", "best"):
        raise UserError("Unknown upscale option.")
    try:
        info = server_pack.make_pack(project_dir, os.path.join(ROOT, workflow), style, clip_frames,
                                     upscale, bool(body.get("smooth", True)))
    except ValueError as e:
        raise UserError(str(e))
    with open(os.path.join(project_dir, "style.json"), "w", encoding="utf-8") as f:
        json.dump({"style": style}, f)
    if body.get("show", True):
        try:
            open_in_file_manager(info["zip"])
        except Exception:
            pass
    return dict(info, ready=server_pack.clips_ready(project_dir))


def api_server_import(body):
    project_dir = _project_dir(body.get("project_id", ""))
    path = upload_path(body.get("upload_id"))
    try:
        r = server_pack.import_results(project_dir, path)
    except ValueError as e:
        raise UserError(str(e))
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    return r


def api_server_status(body):
    project_dir = _project_dir(body.get("project_id", ""))
    return {"pack": server_pack.pack_info(project_dir), "ready": server_pack.clips_ready(project_dir)}


def api_server_show(body):
    project_dir = _project_dir(body.get("project_id", ""))
    info = server_pack.pack_info(project_dir)
    if not info or not os.path.isfile(info.get("zip", "")):
        raise UserError("Make the server job first.")
    open_in_file_manager(info["zip"])
    return {"ok": True}


def api_comfyui_start(body):
    folder = (body.get("folder") or "").strip().strip('"')
    if folder:
        if not comfy_launcher.is_comfy_folder(folder):
            raise UserError("That folder doesn't look like ComfyUI. Choose the "
                            "ComfyUI_windows_portable folder - the one with run_nvidia_gpu.bat in it.")
        comfy_launcher.save_settings(comfyui_folder=os.path.normpath(folder))
    comfy_launcher.start(COMFYUI_URL, folder or None)
    return api_comfyui()


def api_comfyui_stop(_body):
    if generation_running():
        raise UserError("A video is being generated. Pause or cancel it before stopping ComfyUI.")
    if not comfy_launcher.stop():
        raise UserError("ComfyUI wasn't started by Studio, so close its own window to stop it.")
    return api_comfyui()


def api_comfyui_settings(body):
    changes = {}
    if "autostart" in body:
        changes["comfyui_autostart"] = bool(body["autostart"])
    if "stop_on_close" in body:
        changes["comfyui_stop_on_close"] = bool(body["stop_on_close"])
    comfy_launcher.save_settings(**changes)
    return api_comfyui()


def is_api_workflow(path: str) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return False
    return isinstance(data, dict) and bool(data) and "nodes" not in data and \
        all(isinstance(n, dict) and "class_type" in n for n in data.values())


def list_workflows() -> list:
    found = [f for f in sorted(os.listdir(ROOT))
             if f.lower().endswith(".json") and not f.endswith(".visuals.json")
             and is_api_workflow(os.path.join(ROOT, f))]
    # Put the T2V export first - that's the one this setup uses
    found.sort(key=lambda f: (0 if "t2v" in f.lower() else 1, f))
    return found


def cleanup_workspace(max_age_hours: float = 48):
    """Remove scratch files from earlier sessions (not projects or saved files)."""
    cutoff = time.time() - max_age_hours * 3600
    for kind in ("uploads", "image", "video", "thumb"):
        base = os.path.join(WORKSPACE, kind)
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            path = os.path.join(base, name)
            try:
                if os.path.getmtime(path) < cutoff:
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:
                pass


def open_in_file_manager(path: str):
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if os.name == "nt":
        if os.path.isfile(path):
            # Explorer wants /select,"path" as one argument to highlight the file
            subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
        else:
            os.startfile(folder)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", folder])
    else:
        subprocess.Popen(["xdg-open", folder])


# ------------------------------------------------------ video generator --

def run_server_generation(job: Job, project_dir: str, opts: dict):
    """Server mode with a connected cluster: write the per-scene workflows,
    send them, sbatch, wait, download the clips - then finish here as usual."""
    def say(line):
        job.log.append(line)

    previous = server_pack.pack_info(project_dir) or {}
    job.set_stage("cluster_send", 0.05, "Writing your script into the workflows")
    try:
        info = server_pack.make_pack(project_dir, os.path.join(ROOT, opts["workflow"]), opts["style"],
                                     opts["clip_frames"], opts.get("upscale", "off"),
                                     opts.get("smooth", True))
    except ValueError as e:
        raise UserError(str(e))
    sig = info["signature"]
    say(f"[Cluster] Job pack: {info['scenes']} scene(s), {info['workflow']}")

    if server_pack.clips_match(project_dir, sig):
        say("[Cluster] Every clip for this script and these settings is already here - "
            "skipping the cluster.")
        for key in ("cluster_send", "cluster_wait", "cluster_run", "cluster_get"):
            job.set_stage(key, 1.0, "Already done")
        return run_generation(job, project_dir, opts)

    cfg = cluster.load_config()
    partition = opts.get("partition") or cfg.get("partition") or "bigbatch"
    job_id = None
    if previous.get("signature") == sig and previous.get("job_id"):
        try:
            st0 = cluster.status(previous["job_id"], info["folder"])
            if st0["active"] or st0["results"]:
                job_id = previous["job_id"]
                say(f"[Cluster] Picking up job {job_id} that's already on the cluster ({st0['state']}).")
        except cluster.ClusterError:
            pass
    if not job_id:
        job.set_stage("cluster_send", 0.2, "Uploading to the cluster")
        try:
            job_id = cluster.submit(info["zip"], info["folder"], partition, on_line=say)
        except cluster.ClusterError as e:
            raise UserError(str(e))
        say(f"[Cluster] Submitted job {job_id} on {partition}")
    info.update(job_id=job_id, partition=partition, submitted=time.strftime("%Y-%m-%d %H:%M"))
    server_pack.save_pack_info(project_dir, info)
    job.proc_holder["cluster_job"] = job_id
    job.set_stage("cluster_send", 1.0, f"Job {job_id} on {partition}")

    seen, misses, wait_started = set(), 0, time.time()
    while True:
        if job.proc_holder.get("cancelled"):
            cluster.cancel(job_id)
            say(f"[Cluster] Cancelled job {job_id}")
            raise et.Cancelled()
        try:
            st_ = cluster.status(job_id, info["folder"])
            misses = 0
        except cluster.ClusterError as e:
            misses += 1
            say(f"[Cluster] (couldn't check the job: {e})")
            if misses >= 20:
                raise UserError(f"Lost touch with the cluster. Job {job_id} keeps running there - "
                                f"press go again later to pick it up.")
            time.sleep(15)
            continue
        for line in st_["log"]:
            if line not in seen:
                seen.add(line)
                say(line)
        if st_["state"] == "PENDING":
            mins = (time.time() - wait_started) / 60
            job.set_stage("cluster_wait", min(0.9, mins / 30),
                          f"Job {job_id} is queued for a GPU ({mins:.0f} min so far)")
        elif st_["active"]:
            done_n, total = 0, info["scenes"]
            for line in st_["log"]:
                m = re.search(r"Scene \d+ \((\d+)/(\d+)\)", line)
                if m:
                    done_n, total = int(m.group(1)) - 1, int(m.group(2))
                if "Done in" in line:
                    done_n = total
            job.set_stage("cluster_run", done_n / max(1, total),
                          f"Clip {min(done_n + 1, total)} of {total} on the cluster")
            job.mark_measure("cluster_run")
        else:
            break
        time.sleep(15)

    if not st_["results"]:
        tail = " | ".join(st_["log"][-4:]) or st_["state"]
        raise UserError(f"The cluster job {job_id} ended ({st_['state']}) without clips. "
                        f"Last lines: {tail}")
    job.set_stage("cluster_get", 0.2, "Downloading the clips")
    dest = os.path.join(server_pack.server_dir(project_dir), "studio_results.zip")
    try:
        cluster.fetch(info["folder"], dest)
        r = server_pack.import_results(project_dir, dest, signature=sig)
    except (cluster.ClusterError, ValueError) as e:
        raise UserError(str(e))
    if r["missing"]:
        job.warnings.append(f"The cluster didn't make scene(s) {', '.join(map(str, r['missing']))}; "
                            "they get a plain background. Press go again to retry them.")
    job.set_stage("cluster_get", 1.0, f"{r['imported']} clip(s) downloaded")
    say(f"[Cluster] Imported {r['imported']} clip(s)")
    return run_generation(job, project_dir, opts)


def run_generation(job: Job, project_dir: str, opts: dict):
    script_path = os.path.join(project_dir, "script.txt")
    out_root = os.path.join(project_dir, "output")
    media_dir = os.path.join(project_dir, "media")
    os.makedirs(media_dir, exist_ok=True)
    job.proc_holder["pause_flag"] = os.path.join(media_dir, "PAUSE")
    remove_pause_flag(job)  # never start paused because of an old flag
    with open(script_path, encoding="utf-8") as f:
        total_scenes = len([s for s in f.read().split("\n\n") if s.strip()])

    # STUDIO_PIPELINE_SCRIPT lets tests swap in a stand-in pipeline
    pipeline_script = os.environ.get("STUDIO_PIPELINE_SCRIPT") or os.path.join(ROOT, "pipeline.py")
    cmd = [console_python(), "-u", pipeline_script, script_path,
           "--out-root", out_root, "--media-dir", media_dir, "--voice", opts["voice"]]
    mode = opts["visuals"]
    if mode == "ai":
        cmd += ["--auto-media", "--no-reference",
                "--comfyui-workflow", os.path.join(ROOT, opts["workflow"]),
                "--comfyui-url", COMFYUI_URL]
        job.proc_holder["uses_comfyui"] = True
    elif mode == "stock":
        cmd += ["--auto-media", "--stock-primary"]
        if opts.get("stock_video"):          # quick draft: moving stock clips instead of photos
            cmd += ["--media-type", "video"]
    elif mode == "server":
        pass    # the clips are already in media\ (made on the GPU server and imported)
    else:
        cmd += ["--placeholder"]
    if opts.get("captions"):
        cmd += ["--captions", "--caption-style", "animated" if opts.get("caption_style") == "animated" else "plain"]
    if opts.get("subtitles"):
        cmd += ["--subtitles"]
    if mode == "ai" and opts.get("style"):
        cmd += ["--style", opts["style"]]
    cmd += ["--music", opts.get("music_mode") or "off", "--music-dir", MUSIC_DIR]
    if mode == "ai" and opts.get("clip_frames"):
        cmd += ["--clip-frames", str(opts["clip_frames"])]
    if not opts.get("smooth", True):
        cmd += ["--no-smooth"]
    if mode == "ai" and opts.get("upscale", "off") != "off":
        cmd += ["--upscale", opts["upscale"]]
    cmd += ["--resolution", opts.get("resolution") or "1080p"]
    if opts.get("grade") and opts["grade"] != "none":
        cmd += ["--grade", opts["grade"]]
    if opts.get("grain"):
        cmd += ["--grain", str(opts["grain"])]
    cmd += ["--sfx", opts.get("sfx_level") or "medium"]
    cmd += ["--crossfade", str(opts.get("crossfade", 0.5))]
    if opts.get("music_track"):
        cmd += ["--music-track", opts["music_track"]]

    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    if opts.get("pexels_key") or comfy_launcher.load_settings().get("pexels_key"):
        env["PEXELS_API_KEY"] = opts.get("pexels_key") or comfy_launcher.load_settings()["pexels_key"]
    if opts.get("pixabay_key"):
        env["PIXABAY_API_KEY"] = opts["pixabay_key"]

    job.log.append("$ " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
    proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", bufsize=1, creationflags=et.NO_WINDOW)
    job.proc_holder["proc"] = proc

    final_path = None
    fallbacks = 0
    for raw in proc.stdout:  # text mode turns MoviePy's \r progress into lines too
        line = raw.rstrip()
        if not line:
            continue
        m = re.search(r"frame_index:\s*(\d+)%", line)
        if m:  # MoviePy's frame progress - too chatty for the log
            job.set_stage("assemble", int(m.group(1)) / 100, f"Rendering frames {m.group(1)}%")
            continue
        if re.search(r"^\s*(chunk|t):\s*\d+%", line):
            continue
        job.log.append(line)

        if (m := re.match(r"\[Media\] Scene (\d+):", line)):
            i = int(m.group(1))
            if "already made" in line:   # kept from an earlier, stopped run
                job.set_stage("visuals", (i + 1) / total_scenes,
                              f"Reusing clips already made ({i + 1} of {total_scenes})")
            else:
                job.set_stage("visuals", i / total_scenes, f"Scene {i + 1} of {total_scenes}")
                job.mark_measure("visuals")
        elif line.startswith("[Media] Paused"):
            job.set_paused(True)
        elif line.startswith("[Media] Resumed"):
            job.set_paused(False)
        elif "Wan generation failed" in line or "ComfyUI generation skipped" in line:
            fallbacks += 1
        elif line.startswith("[Media] Done fetching media"):
            job.set_stage("visuals", 1.0, f"{total_scenes} scenes ready")
        elif (m := re.match(r"\[Enhance\] Enhancing (\d+) clip", line)):
            enhance_total = int(m.group(1))
            job.set_stage("enhance", 0.0, f"Enhancing clip 1 of {enhance_total}")
            job.mark_measure("enhance")
        elif (m := re.match(r"\[Enhance\] Clip (\d+)/(\d+)", line)):
            k, n = int(m.group(1)), int(m.group(2))
            job.set_stage("enhance", k / n, f"Enhancing clip {min(k + 1, n)} of {n}" if k < n
                          else "All clips enhanced")
        elif line.startswith("[Enhance] Done"):
            job.set_stage("enhance", 1.0, "Clips enhanced")
        elif (m := re.match(r"\[TTS\] Scene (\d+)/(\d+)", line)):
            i, n = int(m.group(1)), int(m.group(2))
            job.set_stage("narration", (i - 1) / n, f"Voicing scene {i} of {n}")
        elif line.startswith("[TTS] Done"):
            job.set_stage("narration", 1.0, "Narration recorded")
        elif "Generating captions" in line:
            job.set_stage("captions", 0.1, "Transcribing narration")
        elif line.startswith("[Captions] Done"):
            job.set_stage("captions", 1.0, "Captions ready")
        elif "=== Assembling video" in line:
            job.set_stage("assemble", 0.0, "Putting clips, voice and music together")
        elif (m := re.match(r"\[Assemble\] Scene (\d+)/(\d+) ready", line)):
            job.set_stage("assemble", int(m.group(1)) / int(m.group(2)) * 0.8,
                          f"Smoothing and preparing scene {m.group(1)} of {m.group(2)}")
        elif line.startswith("[Assemble] Scenes joined"):
            job.set_stage("assemble", 0.85, "Adding on-screen text and the narration")
        elif "=== Adding music" in line:
            job.set_stage("music", 0.2, "Mixing in the music")
        elif line.startswith("[Music] Done"):
            job.set_stage("music", 1.0, "Music mixed in")
        elif (m := re.match(r"Done! Final video: (.+)", line)):
            final_path = m.group(1).strip()

    proc.wait()
    if job.proc_holder.get("cancelled"):
        raise et.Cancelled()
    if proc.returncode != 0 or not final_path:
        tail = [l for l in list(job.log)[-15:] if l.strip()]
        hint = next((l for l in reversed(tail) if "Error" in l or "error" in l), None)
        raise UserError("Video generation stopped with an error." +
                        (f" Last message: {hint.strip()}" if hint else
                         " See the log below for details."))

    if not os.path.isabs(final_path):
        final_path = os.path.join(ROOT, final_path)
    if fallbacks:
        job.warnings.append(
            f"{fallbacks} scene(s) couldn't be AI-generated and used a stock photo "
            f"or placeholder instead. Check ComfyUI is running and try again for "
            f"all-AI visuals.")
    job.finish_stages()
    job.result = {"video_url": file_url(final_path), "path": final_path,
                  "project_id": os.path.basename(project_dir),
                  "folder": os.path.dirname(final_path),
                  "size_mb": round(os.path.getsize(final_path) / 1e6, 1)}


# ---------------------------------------------------------- video editor --

def run_video_open(job: Job, upload: str):
    video_id = uuid.uuid4().hex[:12]
    folder = os.path.join(WORKSPACE, "video", video_id)
    os.makedirs(folder)
    job.simple_progress(0.02, "Reading the video")
    info = et.probe_video(upload)
    if et.browser_playable(info, upload):
        preview = upload
        job.simple_progress(0.5, "Making preset previews")
    else:
        preview = os.path.join(folder, "preview.mp4")
        job.simple_progress(0.03, "Making a preview copy your browser can play")
        et.make_preview_copy(upload, preview, info,
                             lambda p: job.simple_progress(0.03 + p * 0.85),
                             job.proc_holder)
        job.simple_progress(0.9, "Making preset previews")
    thumbs = et.video_preset_thumbnails(upload, info, os.path.join(folder, "thumbs"))
    with open(os.path.join(folder, "meta.json"), "w") as f:
        json.dump({"source": upload, "info": info}, f)
    job.simple_progress(1.0, "Ready")
    job.result = {
        "video_id": video_id, "name": os.path.basename(upload),
        "preview_url": file_url(preview), "info": info,
        "thumbs": {k: file_url(v) for k, v in thumbs.items()},
    }


def load_video_meta(video_id: str) -> tuple:
    folder = workspace_dir("video", video_id)
    with open(os.path.join(folder, "meta.json")) as f:
        return folder, json.load(f)


def run_video_apply(job: Job, video_id: str, params: dict):
    folder, meta = load_video_meta(video_id)
    out = os.path.join(folder, f"render_{uuid.uuid4().hex[:6]}.mp4")
    job.simple_progress(0.0, "Applying your edits")
    length = et.render_video(meta["source"], out, meta["info"],
                             on_progress=lambda p: job.simple_progress(p, "Applying your edits"),
                             proc_holder=job.proc_holder, **params)
    for old in os.listdir(folder):  # keep only the newest render
        if old.startswith("render_") and os.path.join(folder, old) != out:
            try:
                os.remove(os.path.join(folder, old))
            except OSError:
                pass
    meta["render"] = {"path": out, "duration": length, "params": params}
    with open(os.path.join(folder, "meta.json"), "w") as f:
        json.dump(meta, f)
    job.simple_progress(1.0, "Done")
    job.result = {"preview_url": file_url(out), "duration": round(length, 2)}


def run_video_save(job: Job, video_id: str, filename: str, fmt: str):
    folder, meta = load_video_meta(video_id)
    render = meta.get("render")
    if not render or not os.path.isfile(render["path"]):
        raise UserError("Apply a preset or edit first, then save.")
    ext = et.VIDEO_OUT_FORMATS[fmt][0]
    stem = et.safe_filename(filename, os.path.splitext(os.path.basename(meta["source"]))[0] or "video")
    dst = et.unique_path(SAVED_VIDEOS, stem, ext)
    job.simple_progress(0.0, f"Saving as {fmt.upper()}")
    et.export_video(render["path"], dst, fmt, meta["info"]["has_audio"], render["duration"],
                    on_progress=lambda p: job.simple_progress(p, f"Saving as {fmt.upper()}"),
                    proc_holder=job.proc_holder)
    job.result = {"path": dst, "name": os.path.basename(dst), "folder": SAVED_VIDEOS,
                  "url": file_url(dst),
                  "size_mb": round(os.path.getsize(dst) / 1e6, 2)}


# ------------------------------------------------------------ API handlers --

def api_info(_body):
    return {
        "app": "studio-server",
        "voices": [{"id": v, "label": f"{n} ({g})"} for v, n, g in VOICES]
                  + [{"id": v, "label": label} for v, label in tts_chatterbox.list_voices()],
        "voices_folder": tts_chatterbox.VOICES_DIR,
        "presets": looks.list_presets(),
        "preset_exts": list(looks.IMPORT_EXTS), "presets_folder": looks.USER_DIR,
        "image_in_exts": et.IMAGE_IN_EXTS,
        "image_out_formats": list(et.IMAGE_OUT_FORMATS),
        "video_in_exts": et.VIDEO_IN_EXTS,
        "video_out_formats": [{"key": k, "label": v[1]} for k, v in et.VIDEO_OUT_FORMATS.items()],
        "script_exts": list(st.SUPPORTED_SCRIPT_EXTS),
        "workflows": list_workflows(),
        "styles": styles.styles_for_ui(),
        "moods": [{"key": k, "label": v[0]} for k, v in music.MOODS.items()],
        "music_exts": list(music.MUSIC_EXTS), "music_folder": MUSIC_DIR,
        "pexels_key_set": bool(os.environ.get("PEXELS_API_KEY") or comfy_launcher.load_settings().get("pexels_key")),
        "saved_images": SAVED_IMAGES, "saved_videos": SAVED_VIDEOS, "projects": PROJECTS,
        "saved_thumbs": SAVED_THUMBS,
    }


def api_script_check(body):
    path = upload_path(body.get("upload_id"))
    text = st.read_script_file(path)
    analysis = st.analyse_script(text)
    analysis["name"] = os.path.basename(path)
    analysis["preview"] = text.strip()[:1500]
    return analysis


def api_script_prepare(body):
    path = upload_path(body.get("upload_id"))
    text = st.read_script_file(path)
    lines_per_scene = int(body.get("lines_per_scene") or 2)
    if body.get("format"):
        analysis = st.analyse_script(text)
        if not analysis["can_format"]:
            raise UserError(" ".join(analysis["issues"]))
        formatted = st.format_script(text, lines_per_scene=lines_per_scene)
        clean, prompts, scenes = formatted["text"], formatted["prompts"], formatted["scenes"]
        cues = formatted["music_cues"]
        text_cues = formatted["text_cues"]
    else:
        scenes = [s.strip() for s in re.split(r"\n\s*\n", text.strip()) if s.strip()]
        clean, prompts, cues, text_cues = "\n\n".join(scenes), None, [], []
    if not scenes:
        raise UserError("There's no narration left to turn into a video.")

    stem = et.safe_filename(os.path.splitext(os.path.basename(path))[0], "video")
    project_id = f"{stem}_{now_stamp()}"
    project_dir = os.path.join(PROJECTS, project_id)
    os.makedirs(project_dir)
    with open(os.path.join(project_dir, "script.txt"), "w", encoding="utf-8") as f:
        f.write(clean)
    if prompts:
        with open(os.path.join(project_dir, "script.visuals.json"), "w", encoding="utf-8") as f:
            json.dump(prompts, f, indent=2, ensure_ascii=False)
    music.save_cues(os.path.join(project_dir, "script.txt"), cues)
    onscreen.save(os.path.join(project_dir, "script.txt"), text_cues)
    shutil.copy2(path, os.path.join(project_dir, "original" + os.path.splitext(path)[1]))
    words = len(clean.split())
    return {
        "project_id": project_id, "folder": project_dir,
        "scene_count": len(scenes), "est_minutes": round(words / st.WORDS_PER_MINUTE, 1),
        "has_visual_prompts": bool(prompts), "music_cues": len(cues),
        "preview": [{"n": i + 1, "text": s, "prompt": prompts[i] if prompts else None}
                    for i, s in enumerate(scenes[:6])],
    }


def project_style(project_dir: str) -> str:
    """The style this project's clips were last made in (documentary if never set)."""
    try:
        with open(os.path.join(project_dir, "style.json"), encoding="utf-8") as f:
            key = json.load(f).get("style")
        return key if key in styles.STYLES else styles.DEFAULT_STYLE
    except (OSError, ValueError, AttributeError):
        return styles.DEFAULT_STYLE


def count_finished_clips(project_dir: str, style: str = None) -> int:
    """AI clips already made for this project (by a run that was stopped).
    With a style, only clips made with exactly that style's prompts count -
    the ones a run in that style would keep rather than remake."""
    media = os.path.join(project_dir, "media")
    try:
        with open(os.path.join(media, "_generated.json"), encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, ValueError):
        return 0
    prompts = None
    if style is not None:
        try:
            prompts = fm.final_prompts(os.path.join(project_dir, "script.txt"), style)
        except (OSError, ValueError):
            return 0
    count = 0
    for key, e in manifest.items():
        if not (isinstance(e, dict) and e.get("source") == "wan"
                and os.path.isfile(os.path.join(media, e.get("file", "")))):
            continue
        if prompts is not None:
            try:
                if e.get("prompt") != prompts[int(key)]:
                    continue
            except (ValueError, IndexError):
                continue
        count += 1
    return count


def project_summary(project_id: str) -> dict:
    project_dir = os.path.join(PROJECTS, project_id)
    with open(os.path.join(project_dir, "script.txt"), encoding="utf-8") as f:
        clean = f.read()
    scenes = [s.strip() for s in clean.split("\n\n") if s.strip()]
    prompts = None
    vp = os.path.join(project_dir, "script.visuals.json")
    if os.path.isfile(vp):
        try:
            with open(vp, encoding="utf-8") as f:
                prompts = json.load(f)
            if len(prompts) != len(scenes):
                prompts = None
        except (OSError, ValueError):
            prompts = None
    name, _, stamp = project_id.rpartition("_")
    return {
        "project_id": project_id, "folder": project_dir, "name": (name or project_id).replace("_", " "),
        "created": os.path.getctime(project_dir),
        "scene_count": len(scenes), "est_minutes": round(len(clean.split()) / st.WORDS_PER_MINUTE, 1),
        "has_visual_prompts": bool(prompts), "style": project_style(project_dir),
        "music_cues": len(music.load_cues(os.path.join(project_dir, "script.txt"))),
        "clips_done": count_finished_clips(project_dir, project_style(project_dir)),
        "finished": os.path.isfile(os.path.join(project_dir, "output", "final_video.mp4")),
        "preview": [{"n": i + 1, "text": s, "prompt": prompts[i] if prompts else None}
                    for i, s in enumerate(scenes[:6])],
    }


def api_projects(_body=None):
    """Videos that were started but never finished, newest first."""
    items = []
    if os.path.isdir(PROJECTS):
        for pid in os.listdir(PROJECTS):
            if not os.path.isfile(os.path.join(PROJECTS, pid, "script.txt")):
                continue
            try:
                info = project_summary(pid)
            except (OSError, ValueError):
                continue
            if info["finished"] or info["clips_done"] == 0:
                continue  # done, or nothing made yet (nothing to continue)
            info.pop("preview")
            items.append(info)
    items.sort(key=lambda x: x["created"], reverse=True)
    with JOBS_LOCK:
        running = {j.proc_holder.get("project_id") for j in JOBS.values()
                   if j.kind == "generate" and j.status == "running"}
    return {"projects": [dict(p, running=p["project_id"] in running) for p in items[:8]]}


def api_project_open(body):
    project_id = body.get("project_id", "")
    if not re.fullmatch(r"[\w\-. ]+", project_id or "") or \
            not os.path.isfile(os.path.join(PROJECTS, project_id, "script.txt")):
        raise UserError("That video's project folder is missing.")
    return project_summary(project_id)


def _project_dir(project_id: str) -> str:
    if not re.fullmatch(r"[\w\-. ]+", project_id or "") or \
            not os.path.isfile(os.path.join(PROJECTS, project_id, "script.txt")):
        raise UserError("That video's project folder is missing.")
    return os.path.join(PROJECTS, project_id)


def api_style_impact(body):
    """How many finished clips a run in this style would keep (the rest get remade)."""
    project_dir = _project_dir(body.get("project_id"))
    style = body.get("style") or styles.DEFAULT_STYLE
    if style not in styles.STYLES:
        raise UserError("Unknown style.")
    return {"style": style, "kept": count_finished_clips(project_dir, style),
            "made": count_finished_clips(project_dir)}


def run_style_preview(job: Job, project_dir: str, style: str, workflow: str, scene: int, fresh: bool):
    script = os.path.join(project_dir, "script.txt")
    prompts = fm.final_prompts(script, style)
    scene = max(0, min(scene, len(prompts) - 1))
    prompt = prompts[scene]
    folder = os.path.join(project_dir, "previews")
    os.makedirs(folder, exist_ok=True)
    image = os.path.join(folder, f"{style}_{scene:03d}.jpg")
    note = os.path.join(folder, f"{style}_{scene:03d}.txt")
    if not fresh and os.path.isfile(image) and os.path.isfile(note):
        with open(note, encoding="utf-8") as f:
            if f.read() == prompt:  # same style and scene as last time - reuse it
                job.result = {"image_url": file_url(image), "style": style, "scene": scene + 1,
                              "prompt": prompt, "cached": True}
                return
    job.simple_progress(0.1, "Asking ComfyUI for a single still frame")
    clip = os.path.join(folder, f"{style}_{scene:03d}_clip.mp4")
    made = fm.generate_with_comfyui(prompt, clip, COMFYUI_URL, os.path.join(ROOT, workflow),
                                    timeout=420, single_frame=True)
    if not made:
        raise UserError("ComfyUI couldn't make the preview. Check it's running, and see "
                        "its window for errors.")
    job.simple_progress(0.9, "Almost there")
    et.run_ffmpeg(["-i", made, "-frames:v", "1", "-q:v", "2", image])
    with open(note, "w", encoding="utf-8") as f:
        f.write(prompt)
    try:
        os.remove(made)
    except OSError:
        pass
    job.result = {"image_url": file_url(image), "style": style, "scene": scene + 1,
                  "prompt": prompt, "cached": False}


def api_style_preview(body):
    project_dir = _project_dir(body.get("project_id"))
    style = body.get("style") or styles.DEFAULT_STYLE
    if style not in styles.STYLES:
        raise UserError("Unknown style.")
    workflow = body.get("workflow") or ""
    if workflow not in list_workflows():
        raise UserError("Previews use your ComfyUI workflow. Export it with Workflow > "
                        "Export (API) into the ai_video_pipeline folder first.")
    if not comfyui_status()["online"]:
        raise UserError(_comfy_offline_msg("to preview styles"))
    with JOBS_LOCK:
        busy = [j for j in JOBS.values() if j.status == "running" and
                (j.kind == "style_preview" or (j.kind == "generate" and not j.paused))]
    if busy:
        raise UserError("ComfyUI is busy making clips. Pause the video (or wait for the "
                        "current preview) and try again.")
    job = start_job(Job("style_preview"), run_style_preview, project_dir, style, workflow,
                    int(body.get("scene") or 0), bool(body.get("fresh")))
    return {"job_id": job.id}


def api_generate(body):
    project_id = body.get("project_id", "")
    if not re.fullmatch(r"[\w\-. ]+", project_id or ""):
        raise UserError("Unknown project.")
    project_dir = os.path.join(PROJECTS, project_id)
    if not os.path.isfile(os.path.join(project_dir, "script.txt")):
        raise UserError("That project's script is missing - import the script again.")
    voice = body.get("voice") or "af_heart"
    if voice not in {v[0] for v in VOICES} | {v[0] for v in tts_chatterbox.list_voices()}:
        raise UserError("Unknown voice.")
    visuals = body.get("visuals", "ai")
    if visuals not in ("ai", "stock", "test", "server"):
        raise UserError("Unknown visuals option.")
    auto_cluster = False
    if visuals == "server":
        auto_cluster = cluster.state()["connected"] and body.get("cluster", True)
        if not auto_cluster and not server_pack.clips_ready(project_dir)["ready"]:
            raise UserError("Connect Studio to the cluster first (Cluster: Connect, then Test) - "
                            "or make the job by hand and import its results.")
        if auto_cluster and body.get("quality") != "best" and (body.get("workflow") or "") not in list_workflows():
            raise UserError("Choose the ComfyUI workflow the cluster should run.")
    workflow = body.get("workflow") or ""
    style = body.get("style") or styles.DEFAULT_STYLE
    if style not in styles.STYLES:
        raise UserError("Unknown style.")
    clip_frames = int(body.get("clip_frames") or 49)
    if clip_frames not in (33, 49, 81):
        raise UserError("Unknown clip length.")
    smooth = bool(body.get("smooth", True))
    upscale = body.get("upscale") or "off"
    if upscale not in ("off", "fast", "best"):
        raise UserError("Unknown upscale option.")
    grade = body.get("grade") or "none"
    if grade != "none" and not looks.exists(grade):
        raise UserError("That colour grade (look) no longer exists.")
    grain = max(0.0, min(20.0, float(body.get("grain") or 0)))
    quality = body.get("quality") or "standard"
    if quality not in ("standard", "best"):
        raise UserError("Unknown quality option.")
    speed = body.get("speed") or "full"
    if speed not in ("full", "fast"):
        raise UserError("Unknown speed option.")
    sfx_level = body.get("sfx_level") or "medium"
    if sfx_level not in ("off", "low", "medium", "high"):
        raise UserError("Unknown sound effects option.")
    resolution = body.get("resolution") or "1080p"
    if resolution not in ("1080p", "4k"):
        raise UserError("Unknown output size.")
    crossfade = 0.5 if body.get("crossfade", True) else 0.0
    pexels = (body.get("pexels_key") or "").strip() or os.environ.get("PEXELS_API_KEY", "")         or comfy_launcher.load_settings().get("pexels_key", "")
    if (body.get("pexels_key") or "").strip():   # remembered for stock shots in queued videos
        comfy_launcher.save_settings(pexels_key=body["pexels_key"].strip())
    mix = bool(body.get("mix", True))
    if visuals == "ai":
        if workflow not in list_workflows():
            raise UserError("No ComfyUI workflow selected. Export your Wan workflow from "
                            "ComfyUI with Workflow > Export (API) into the ai_video_pipeline "
                            "folder, then refresh this page.")
        if not comfyui_status()["online"]:
            raise UserError(_comfy_offline_msg("to make AI video"))
    if visuals == "stock" and not pexels:
        raise UserError("Stock photos need a Pexels API key. Paste it into the key box "
                        "(or set PEXELS_API_KEY) and try again.")
    with JOBS_LOCK:
        busy = [j for j in JOBS.values() if j.kind == "generate" and j.status == "running"]
    if busy:
        raise UserError("A video is already being generated. Wait for it to finish "
                        "or cancel it first.")

    # Rough time each stage takes, used to weight the progress bar (so it
    # moves in step with real time) and for the finish-time estimate until
    # a stage's real pace on this PC can be measured.
    with open(os.path.join(project_dir, "script.txt"), encoding="utf-8") as f:
        script_text = f.read()
    n_scenes = len([s for s in script_text.split("\n\n") if s.strip()]) or 1
    audio_s = len(script_text.split()) / st.WORDS_PER_MINUTE * 60   # narration length
    clips_done = count_finished_clips(project_dir, style) if visuals == "ai" else 0
    stages = []
    if visuals == "ai":
        per_clip = seconds_per_clip(workflow, clip_frames)
        stages.append(("visuals", "AI visuals (Wan)", None,
                       max(n_scenes - clips_done, 0) * per_clip + clips_done * 0.2 + 5))
        if upscale != "off" or smooth:
            per = {"off": 0, "fast": 15, "best": 150}[upscale] * (clip_frames + 15) / 64   # best: measured ~170 s/3 s clip
            per += 10 if smooth else 0
            stages.append(("enhance", "Upscale & smooth clips", None, n_scenes * per + 20))
    elif visuals == "stock":
        stages.append(("visuals", "Stock visuals", None, n_scenes * 4 + 10))
    elif visuals == "server" and auto_cluster:
        stages.append(("cluster_send", "Send to the cluster", None, 60))
        stages.append(("cluster_wait", "Waiting for a GPU", None, 120))
        per = seconds_per_clip(workflow, clip_frames) * 0.5 + \
            ({"off": 0, "fast": 15, "best": 120}[upscale] + (10 if smooth else 0)) * (clip_frames + 15) / 64
        stages.append(("cluster_run", "Clips on the cluster", None, n_scenes * per + 90))
        stages.append(("cluster_get", "Download the clips", None, 30))
    music_mode = body.get("music_mode") or "off"
    if music_mode not in ("script", "one", "off"):
        raise UserError("Unknown music option.")
    music_track = body.get("music_track") or None
    if music_mode == "one" and not music_track:
        raise UserError("Choose the song to play under the video.")
    if music_mode == "one":
        _music_file(music_track)
    stages.append(("narration", "Narration", None, audio_s / 30 + 30))
    if body.get("captions") or body.get("subtitles"):
        stages.append(("captions", "Captions", None, audio_s / 8 + 30))
    big = resolution == "4k"
    workers = max(1, min(3 if big else 6, (os.cpu_count() or 2) // 2))
    stages.append(("assemble", "Final video", None,
                   n_scenes * ((9 if smooth and visuals not in ("test", "server") else 2) + 3) * (4 if big else 1) / workers
                   + audio_s * (1.2 if big else 0.3) + 30))
    if music_mode != "off":
        stages.append(("music", "Music", None, audio_s * 0.08 + 10))
    total_est = sum(s[3] for s in stages)
    stages = [(k, l, est / total_est, est) for k, l, _, est in stages]

    if visuals == "ai":  # remember the look, so continuing keeps it
        with open(os.path.join(project_dir, "style.json"), "w", encoding="utf-8") as f:
            json.dump({"style": style}, f)
    job = Job("generate", stages)
    job.proc_holder["project_id"] = project_id
    opts = {"voice": voice, "visuals": visuals, "workflow": workflow, "style": style,
            "captions": bool(body.get("captions")), "subtitles": bool(body.get("subtitles")),
            "caption_style": "animated" if body.get("caption_style") == "animated" else "plain",
            "stock_video": bool(body.get("stock_video", True)),
            "pexels_key": pexels,
            "music_mode": music_mode, "music_track": music_track,
            "clip_frames": clip_frames, "smooth": smooth, "crossfade": crossfade,
            "upscale": upscale, "resolution": resolution, "auto_cluster": auto_cluster,
            "grade": grade, "grain": grain, "quality": quality, "speed": speed,
            "mix_diagrams": mix, "mix_stock": mix and bool(pexels),
            "presenter": body.get("presenter") if quality == "best" and body.get("presenter") in ("intro", "both")
            else "off",
            "presenter_look": str(body.get("presenter_look") or "").strip()[:700],
            "gpus": max(1, min(cluster.MAX_GPUS, int(body.get("gpus") or 1))),
            "takes": max(1, min(3, int(body.get("takes") or 1))) if quality == "best" else 1,
            "storyboard": bool(body.get("storyboard")) and quality == "best",
            "steady": "loop" if body.get("steady") and quality == "best" else "",
            "sfx": sfx_level != "off", "sfx_level": sfx_level,
            "pixabay_key": (body.get("pixabay_key") or "").strip()}
    if auto_cluster:
        # Into the cluster queue: sent with sbatch now, finished here when its clips are back
        opts["workflow_path"] = os.path.join(ROOT, workflow)
        first = next((l.strip() for l in script_text.splitlines() if l.strip()), "")
        title = re.sub(r"_\d{8}-\d{6}$", "", project_id).replace("_", " ")
        words = " ".join(first.split()[:8])
        try:
            it = cluster_queue.add(project_id, project_dir, f"{title}: {words}" if words else title, opts)
        except ValueError as e:
            raise UserError(str(e))
        return {"queued": {k: it[k] for k in ("id", "state", "detail", "title")}}
    start_job(job, run_generation, project_dir, opts)
    return {"job_id": job.id}


def api_image_open(body):
    path = upload_path(body.get("upload_id"))
    img = et.open_image(path)
    image_id = uuid.uuid4().hex[:12]
    folder = os.path.join(WORKSPACE, "image", image_id)
    os.makedirs(folder)
    source = path
    if et.is_raw(path) or os.path.splitext(path)[1].lower() in (".heic", ".heif", ".jxl"):
        # Develop RAW/HEIC once and keep the full-size result, so saving
        # doesn't have to develop it again.
        source = os.path.join(folder, "source.png")
        img.save(source, compress_level=1)
    preview = et.fit(img, PREVIEW_MAX_SIDE)
    preview_path = os.path.join(folder, "original.png")
    preview.save(preview_path)
    thumbs = et.image_preset_thumbnails(img, os.path.join(folder, "thumbs"))
    with open(os.path.join(folder, "meta.json"), "w") as f:
        json.dump({"source": source, "name": os.path.basename(path), "params": {}}, f)
    ext = os.path.splitext(path)[1].lower()
    return {
        "image_id": image_id, "name": os.path.basename(path),
        "kind": f"RAW ({ext[1:].upper()})" if et.is_raw(path) else "",
        "width": img.width, "height": img.height, "has_alpha": img.mode == "RGBA",
        "preview_url": file_url(preview_path),
        "thumbs": {k: file_url(v) for k, v in thumbs.items()},
    }


def _image_params(body) -> dict:
    preset = body.get("preset") or "none"
    if not looks.exists(preset):
        raise UserError("That preset isn't there any more - it may have been deleted.")
    return {"preset": preset,
            "strength": float(body.get("strength", 1.0)),
            "brightness": int(body.get("brightness", 0)),
            "contrast": int(body.get("contrast", 0)),
            "saturation": int(body.get("saturation", 0))}


def api_image_apply(body):
    folder = workspace_dir("image", body.get("image_id"))
    params = _image_params(body)
    preview = et.open_image(os.path.join(folder, "original.png"))
    edited = et.apply_image_edits(preview, **params)
    out = os.path.join(folder, "edited.png")
    edited.save(out)
    with open(os.path.join(folder, "meta.json")) as f:
        meta = json.load(f)
    meta["params"] = params
    with open(os.path.join(folder, "meta.json"), "w") as f:
        json.dump(meta, f)
    return {"preview_url": file_url(out)}


def api_image_save(body):
    folder = workspace_dir("image", body.get("image_id"))
    with open(os.path.join(folder, "meta.json")) as f:
        meta = json.load(f)
    fmt = body.get("format", "jpg")
    if fmt not in et.IMAGE_OUT_FORMATS:
        raise UserError("Unsupported format.")
    params = meta.get("params") or {}
    full = et.apply_image_edits(et.open_image(meta["source"]), **params) if params \
        else et.open_image(meta["source"])
    stem = et.safe_filename(body.get("filename"),
                            os.path.splitext(meta.get("name") or os.path.basename(meta["source"]))[0])
    dst = et.unique_path(SAVED_IMAGES, stem, et.IMAGE_OUT_FORMATS[fmt][1])
    et.save_image(full, dst, fmt, int(body.get("quality", 92)))
    note = None
    if full.mode == "RGBA" and not et.IMAGE_OUT_FORMATS[fmt][2]:
        note = f"{fmt.upper()} can't store transparency, so see-through areas were filled with white."
    return {"path": dst, "name": os.path.basename(dst), "folder": SAVED_IMAGES,
            "url": file_url(dst), "size_kb": round(os.path.getsize(dst) / 1024), "note": note}


def api_video_open(body):
    path = upload_path(body.get("upload_id"))
    job = start_job(Job("video_open"), run_video_open, path)
    return {"job_id": job.id}


def api_video_apply(body):
    video_id = body.get("video_id")
    load_video_meta(video_id)  # validates
    preset = body.get("preset") or "none"
    aspect = body.get("aspect") or "keep"
    if not looks.exists(preset) or aspect not in et.ASPECTS:
        raise UserError("Unknown preset or frame shape.")
    params = {"preset": preset, "aspect": aspect,
              "brightness": int(body.get("brightness", 0)),
              "contrast": int(body.get("contrast", 0)),
              "saturation": int(body.get("saturation", 0)),
              "trim_start": float(body.get("trim_start") or 0),
              "trim_end": float(body.get("trim_end") or 0),
              "youtube_ready": bool(body.get("youtube_ready", True))}
    job = start_job(Job("video_apply"), run_video_apply, video_id, params)
    return {"job_id": job.id}


def api_video_save(body):
    video_id = body.get("video_id")
    load_video_meta(video_id)
    fmt = body.get("format", "mp4")
    if fmt not in et.VIDEO_OUT_FORMATS:
        raise UserError("Unsupported format.")
    job = start_job(Job("video_save"), run_video_save, video_id, body.get("filename", ""), fmt)
    return {"job_id": job.id}


# ------------------------------------------------------------------ music --

def _track_dict(t: dict) -> dict:
    return {"file": t["file"], "title": t["title"], "moods": t["moods"],
            "duration": t["duration"], "url": file_url(t["path"])}


def api_music(_body=None):
    return {"tracks": [_track_dict(t) for t in music.load_library(MUSIC_DIR)],
            "folder": MUSIC_DIR}


def api_music_add(body):
    src = upload_path(body.get("upload_id"))
    name = os.path.basename(src)
    stem, ext = os.path.splitext(name)
    if ext.lower() not in music.MUSIC_EXTS:
        raise UserError("That isn't a music file.")
    os.makedirs(MUSIC_DIR, exist_ok=True)
    dst = et.unique_path(MUSIC_DIR, stem, ext.lower())
    shutil.move(src, dst)
    shutil.rmtree(os.path.dirname(src), ignore_errors=True)
    tracks = music.load_library(MUSIC_DIR)
    added = next((t for t in tracks if t["file"] == os.path.basename(dst)), None)
    return {"track": _track_dict(added) if added else None, **api_music()}


def _music_file(name: str) -> str:
    name = os.path.basename(name or "")
    path = os.path.join(MUSIC_DIR, name)
    if not name or not os.path.isfile(path):
        raise UserError("That song isn't in the music folder any more.")
    return name


def api_music_update(body):
    name = _music_file(body.get("file"))
    music.update_track(MUSIC_DIR, name, moods=body.get("moods"), title=body.get("title"))
    return api_music()


def api_music_delete(body):
    name = _music_file(body.get("file"))
    os.remove(os.path.join(MUSIC_DIR, name))
    return api_music()


def api_music_plan(body):
    """What the music will do for this video: each cue and the song it gets."""
    project_dir = _project_dir(body.get("project_id"))
    script = os.path.join(project_dir, "script.txt")
    with open(script, encoding="utf-8") as f:
        n_scenes = len([x for x in f.read().split("\n\n") if x.strip()])
    cues = music.load_cues(script)
    library = music.load_library(MUSIC_DIR)
    mode = body.get("mode") or "script"
    result = music.plan(cues, n_scenes, library, mode, body.get("track"))
    seg_by_start = {}
    for seg in result["segments"]:
        seg_by_start.setdefault((seg["start_scene"], seg["cue"]), seg)
    rows = []
    for c in sorted(cues, key=lambda c: c["scene"]):
        seg = seg_by_start.get((c["scene"], c["text"]))
        rows.append({"scene": c["scene"] + 1, "at_end": c["scene"] >= n_scenes, "kind": c["kind"],
                     "text": c["text"], "moods": c["moods"], "seconds": c.get("seconds"),
                     "track": seg["title"] if seg else None, "file": seg["file"] if seg else None,
                     "how": seg["how"] if seg else None})
    extra = sum(result["pauses"].values())
    return {"cues": rows, "segments": len(result["segments"]), "extra_seconds": round(extra, 1),
            "library_size": len(library), "has_original": any(
                f.startswith("original.") for f in os.listdir(project_dir))}


def api_music_cues_from(body):
    """Read music cues from the original script (for videos made before
    Studio kept them, like a terminal run brought in with import_terminal_run)."""
    project_dir = _project_dir(body.get("project_id"))
    src = upload_path(body.get("upload_id")) if body.get("upload_id") else next(
        (os.path.join(project_dir, f) for f in os.listdir(project_dir) if f.startswith("original.")), None)
    if not src:
        raise UserError("Import the original script first.")
    text = st.read_script_file(src)
    script = os.path.join(project_dir, "script.txt")
    with open(script, encoding="utf-8") as f:
        scenes = [x.strip() for x in f.read().split("\n\n") if x.strip()]
    found = music.extract_cues(text)
    cues = music.locate_cues(found, scenes)
    if found and not cues:
        raise UserError("That script's music directions don't line up with this video's "
                        "narration - is it the same script?")
    music.save_cues(script, cues)
    if body.get("upload_id") and not any(f.startswith("original.") for f in os.listdir(project_dir)):
        shutil.copy2(src, os.path.join(project_dir, "original" + os.path.splitext(src)[1]))
    return {"found": len(found), "placed": len(cues)}


# ---------------------------------------------------------------- presets --

def _thumbs_for(body, keys=None) -> dict:
    """Fresh preset previews for the photo and/or video that's open."""
    out = {"thumbs_image": {}, "thumbs_video": {}}
    try:
        if body.get("image_id"):
            folder = workspace_dir("image", body["image_id"])
            img = et.open_image(os.path.join(folder, "original.png"))
            out["thumbs_image"] = {k: file_url(v) for k, v in et.image_preset_thumbnails(
                img, os.path.join(folder, "thumbs"), keys=keys).items()}
        if body.get("video_id"):
            folder, meta = load_video_meta(body["video_id"])
            out["thumbs_video"] = {k: file_url(v) for k, v in et.video_preset_thumbnails(
                meta["source"], meta["info"], os.path.join(folder, "thumbs"), keys=keys).items()}
    except UserError:
        pass   # the photo/video was closed - no previews needed
    out["thumbs"] = out["thumbs_image"] or out["thumbs_video"]
    return out


def api_presets(_body=None):
    return {"presets": looks.list_presets(), "folder": looks.USER_DIR}


def api_preset_import(body):
    src = upload_path(body.get("upload_id"))
    try:
        keys, problems = looks.import_any(src, body.get("name") or os.path.basename(src))
    finally:
        shutil.rmtree(os.path.dirname(src), ignore_errors=True)
    return {"key": keys[-1], "keys": keys, "problems": [f"{n}: {r}" for n, r in problems],
            **api_presets(), **_thumbs_for(body, keys)}


SAVED_PRESETS = os.path.join(SAVED, "presets")


def api_preset_rename(body):
    looks.rename_user(body.get("key") or "", body.get("name") or "")
    return api_presets()


def api_preset_export(body):
    path = looks.export_preset(body.get("key") or "", body.get("format") or "xmp", SAVED_PRESETS)
    return {"path": path, "name": os.path.basename(path), "folder": SAVED_PRESETS,
            "url": file_url(path), "size_kb": max(1, round(os.path.getsize(path) / 1024))}


def api_preset_export_all(_body):
    os.makedirs(SAVED_PRESETS, exist_ok=True)
    path = et.unique_path(SAVED_PRESETS, f"My Studio presets {datetime.now():%Y-%m-%d}", ".zip")
    count = looks.export_all(path)
    return {"path": path, "name": os.path.basename(path), "folder": SAVED_PRESETS, "count": count,
            "url": file_url(path), "size_kb": max(1, round(os.path.getsize(path) / 1024))}


def api_preset_save(body):
    key = looks.save_from_edit(body.get("name"), body.get("base") or "none",
                               float(body.get("strength", 1.0)), int(body.get("brightness", 0)),
                               int(body.get("contrast", 0)), int(body.get("saturation", 0)))
    return {"key": key, **api_presets(), **_thumbs_for(body, [key])}


def api_preset_delete(body):
    looks.delete_user(body.get("key") or "")
    return api_presets()


# -------------------------------------------------------------- thumbnails --

def _thumb_session(thumb_id: str = None) -> tuple:
    """(folder, meta) for a thumbnail session; a new one if thumb_id is empty."""
    if not thumb_id:
        thumb_id = uuid.uuid4().hex[:12]
        folder = os.path.join(WORKSPACE, "thumb", thumb_id)
        os.makedirs(os.path.join(folder, "frames"))
        meta = {"id": thumb_id, "frames": [], "project_id": None}
        _save_thumb_meta(folder, meta)
        return folder, meta
    folder = workspace_dir("thumb", thumb_id)
    with open(os.path.join(folder, "meta.json"), encoding="utf-8") as f:
        return folder, json.load(f)


def _save_thumb_meta(folder, meta):
    with open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)


def _thumb_result(folder, meta, extra=None) -> dict:
    frames = [{"id": fr["id"], "label": fr["label"], "url": file_url(fr["path"])}
              for fr in meta["frames"] if os.path.isfile(fr["path"])]
    return {"thumb_id": meta["id"], "frames": frames, **(extra or {})}


def finished_videos() -> list:
    items = []
    if os.path.isdir(PROJECTS):
        for pid in os.listdir(PROJECTS):
            video = os.path.join(PROJECTS, pid, "output", "final_video.mp4")
            if os.path.isfile(video):
                name, _, _ = pid.rpartition("_")
                items.append({"project_id": pid, "name": (name or pid).replace("_", " "),
                              "created": os.path.getmtime(video)})
    items.sort(key=lambda x: x["created"], reverse=True)
    return items


def api_thumb_info(_body=None):
    return {"videos": finished_videos(), "fonts": [{"key": f["key"], "label": f["label"]}
                                                   for f in tt.list_fonts()],
            "colors": tt.COLORS, "folder": SAVED_THUMBS}


def _project_hints(project_id: str) -> dict:
    project_dir = _project_dir(project_id)
    name = project_id.rpartition("_")[0].replace("_", " ") or project_id
    prompt = ""
    try:
        prompts = fm.final_prompts(os.path.join(project_dir, "script.txt"), project_style(project_dir))
        prompt = prompts[0] if prompts else ""
    except Exception:
        pass
    return {"title_hint": name, "prompt_hint": prompt, "style": project_style(project_dir)}


def run_thumb_add(job: Job, folder: str, meta: dict, source: str, label: str, is_video: bool):
    frames_dir = os.path.join(folder, "frames")
    if is_video:
        job.simple_progress(0.02, "Finding the best frames")
        paths = tt.extract_frames(source, frames_dir, 8,
                                  lambda p: job.simple_progress(0.02 + p * 0.95, "Finding the best frames"))
        for i, path in enumerate(paths):
            meta["frames"].append({"id": uuid.uuid4().hex[:8], "path": path, "label": f"{label} · frame {i + 1}"})
    else:
        path = tt.add_image(source, frames_dir, f"img_{uuid.uuid4().hex[:8]}.jpg")
        meta["frames"].append({"id": uuid.uuid4().hex[:8], "path": path, "label": label})
    _save_thumb_meta(folder, meta)
    job.simple_progress(1.0, "Ready")
    extra = _project_hints(meta["project_id"]) if meta.get("project_id") else {}
    job.result = _thumb_result(folder, meta, extra)


def api_thumb_add(body):
    folder, meta = _thumb_session(body.get("thumb_id"))
    if body.get("project_id"):
        project_dir = _project_dir(body["project_id"])
        source = os.path.join(project_dir, "output", "final_video.mp4")
        if not os.path.isfile(source):
            raise UserError("That video hasn't been finished yet.")
        meta["project_id"] = body["project_id"]
        label, is_video = body["project_id"].rpartition("_")[0].replace("_", " "), True
    else:
        source = upload_path(body.get("upload_id"))
        ext = os.path.splitext(source)[1].lower()
        is_video = ext in et.VIDEO_IN_EXTS and ext != ".gif"
        if not is_video and ext not in et.IMAGE_IN_EXTS:
            raise UserError("Use a video or an image for the background.")
        label = os.path.splitext(os.path.basename(source))[0]
    _save_thumb_meta(folder, meta)
    job = start_job(Job("thumb_add"), run_thumb_add, folder, meta, source, label, is_video)
    return {"job_id": job.id, "thumb_id": meta["id"]}


def run_thumb_ai(job: Job, folder: str, meta: dict, prompt: str, workflow: str):
    job.simple_progress(0.1, "Asking ComfyUI for a picture")
    tmp = os.path.join(folder, f"ai_{uuid.uuid4().hex[:6]}.mp4")
    made = fm.generate_with_comfyui(prompt, tmp, COMFYUI_URL, os.path.join(ROOT, workflow),
                                    timeout=420, single_frame=True)
    if not made:
        raise UserError("ComfyUI couldn't make the picture. Check it's running, and see its window for errors.")
    job.simple_progress(0.85, "Sharpening it up")
    still = os.path.join(folder, "ai_still.png")
    et.run_ffmpeg(["-i", made, "-frames:v", "1", still])
    dst = os.path.join(folder, "frames", f"ai_{uuid.uuid4().hex[:8]}.jpg")
    tt.upscale_ai_frame(still, dst)
    for tmpfile in (made, still):
        try:
            os.remove(tmpfile)
        except OSError:
            pass
    meta["frames"].append({"id": uuid.uuid4().hex[:8], "path": dst, "label": "AI picture"})
    _save_thumb_meta(folder, meta)
    job.result = _thumb_result(folder, meta)


def api_thumb_ai(body):
    folder, meta = _thumb_session(body.get("thumb_id"))
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        raise UserError("Describe the picture you want first.")
    style = body.get("style") or styles.DEFAULT_STYLE
    if style not in styles.STYLES:
        raise UserError("Unknown style.")
    workflow = body.get("workflow") or ""
    if workflow not in list_workflows():
        raise UserError("AI pictures use your ComfyUI workflow. Export it with Workflow > "
                        "Export (API) into the ai_video_pipeline folder first.")
    if not comfyui_status()["online"]:
        raise UserError(_comfy_offline_msg("to make AI pictures"))
    with JOBS_LOCK:
        busy = [j for j in JOBS.values() if j.status == "running" and
                (j.kind in ("style_preview", "thumb_ai") or (j.kind == "generate" and not j.paused))]
    if busy:
        raise UserError("ComfyUI is busy. Pause the video that's generating (or wait) and try again.")
    job = start_job(Job("thumb_ai"), run_thumb_ai, folder, meta,
                    styles.apply_style(prompt + ", dramatic composition, eye-catching", style), workflow)
    return {"job_id": job.id, "thumb_id": meta["id"]}


def _thumb_frame(meta: dict, frame_id: str) -> str:
    fr = next((f for f in meta["frames"] if f["id"] == frame_id), None)
    if not fr or not os.path.isfile(fr["path"]):
        raise UserError("Pick a background picture first.")
    return fr["path"]


def _thumb_opts(body) -> dict:
    o = body.get("opts") or {}
    look = o.get("look") or "none"
    if not looks.exists(look):
        look = "none"
    return {"title": str(o.get("title", ""))[:120], "subtitle": str(o.get("subtitle", ""))[:60],
            "layout": o.get("layout") if o.get("layout") in ("left", "center", "bottom", "none") else "left",
            "font": str(o.get("font") or ""), "size": float(o.get("size") or 100),
            "color": str(o.get("color") or "white"), "accent": str(o.get("accent") or "yellow"),
            "caps": bool(o.get("caps", True)), "shade": bool(o.get("shade", True)),
            "outline": bool(o.get("outline", True)), "pop": bool(o.get("pop", True)),
            "vignette": bool(o.get("vignette", True)), "look": look}


def api_thumb_render(body):
    folder, meta = _thumb_session(body.get("thumb_id"))
    frame = _thumb_frame(meta, body.get("frame"))
    img = tt.render(frame, _thumb_opts(body))
    out = os.path.join(folder, f"preview_{uuid.uuid4().hex[:6]}.jpg")
    img.save(out, "JPEG", quality=88)
    for old in os.listdir(folder):
        if old.startswith("preview_") and os.path.join(folder, old) != out:
            try:
                os.remove(os.path.join(folder, old))
            except OSError:
                pass
    return {"preview_url": file_url(out)}


def api_thumb_save(body):
    folder, meta = _thumb_session(body.get("thumb_id"))
    frame = _thumb_frame(meta, body.get("frame"))
    fmt = body.get("format") if body.get("format") in ("jpg", "png") else "jpg"
    img = tt.render(frame, _thumb_opts(body))
    stem = et.safe_filename(body.get("filename"), "thumbnail")
    os.makedirs(SAVED_THUMBS, exist_ok=True)
    dst = et.unique_path(SAVED_THUMBS, stem, "." + fmt)
    tt.save(img, dst, fmt)
    extra_note = None
    if meta.get("project_id"):
        try:
            out_dir = os.path.join(_project_dir(meta["project_id"]), "output")
            shutil.copy2(dst, os.path.join(out_dir, "thumbnail." + fmt))
            extra_note = "A copy is also next to the video, in its project's output folder."
        except (UserError, OSError):
            pass
    return {"path": dst, "name": os.path.basename(dst), "folder": SAVED_THUMBS, "url": file_url(dst),
            "size_kb": round(os.path.getsize(dst) / 1024), "note": extra_note}


def api_open_folder(body):
    path = os.path.abspath(body.get("path") or "")
    if not any(path == r or path.startswith(r + os.sep) for r in (SAVED, PROJECTS, MUSIC_DIR, looks.PRESETS_DIR)):
        raise UserError("Only folders inside 'saved', 'projects', 'music' or 'presets' can be opened.")
    if not os.path.exists(path):
        raise UserError("That file or folder no longer exists.")
    open_in_file_manager(path)
    return {"ok": True}


POST_ROUTES = {
    "/api/script/check": api_script_check,
    "/api/script/prepare": api_script_prepare,
    "/api/generate": api_generate,
    "/api/image/open": api_image_open,
    "/api/image/apply": api_image_apply,
    "/api/image/save": api_image_save,
    "/api/video/open": api_video_open,
    "/api/video/apply": api_video_apply,
    "/api/video/save": api_video_save,
    "/api/open-folder": api_open_folder,
    "/api/projects/open": api_project_open,
    "/api/style/impact": api_style_impact,
    "/api/style/preview": api_style_preview,
    "/api/music/add": api_music_add,
    "/api/music/update": api_music_update,
    "/api/music/delete": api_music_delete,
    "/api/music/plan": api_music_plan,
    "/api/music/cues-from": api_music_cues_from,
    "/api/presets/import": api_preset_import,
    "/api/presets/save": api_preset_save,
    "/api/presets/delete": api_preset_delete,
    "/api/presets/rename": api_preset_rename,
    "/api/presets/export": api_preset_export,
    "/api/presets/export-all": api_preset_export_all,
    "/api/comfyui/start": api_comfyui_start,
    "/api/server/pack": api_server_pack,
    "/api/cluster/state": api_cluster_state,
    "/api/cluster/queue": api_cluster_queue_action,
    "/api/shots": api_shots,
    "/api/shots/edit": api_shots_edit,
    "/api/shots/revert": api_shots_revert,
    "/api/shots/preview": api_shots_preview,
    "/api/shots/apply": api_shots_apply,
    "/api/phone": api_phone_action,
    "/api/cluster/save": api_cluster_save,
    "/api/cluster/nodes": api_cluster_nodes,
    "/api/cluster/connect": api_cluster_connect,
    "/api/cluster/test": api_cluster_test,
    "/api/server/import": api_server_import,
    "/api/server/status": api_server_status,
    "/api/server/show": api_server_show,
    "/api/comfyui/stop": api_comfyui_stop,
    "/api/comfyui/settings": api_comfyui_settings,
    "/api/thumb/add": api_thumb_add,
    "/api/thumb/ai": api_thumb_ai,
    "/api/thumb/render": api_thumb_render,
    "/api/thumb/save": api_thumb_save,
}

UPLOAD_KINDS = {
    "script": lambda: list(st.SUPPORTED_SCRIPT_EXTS),
    "image": lambda: et.IMAGE_IN_EXTS,
    "video": lambda: et.VIDEO_IN_EXTS,
    "music": lambda: list(music.MUSIC_EXTS),
    "preset": lambda: list(looks.IMPORT_EXTS),
    "thumb": lambda: et.IMAGE_IN_EXTS + et.VIDEO_IN_EXTS,
    "results": lambda: [".zip"],
}


# ------------------------------------------------------------ HTTP server --

class Handler(BaseHTTPRequestHandler):
    server_version = "Studio/1.0"

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    # responses ----------------------------------------------------------
    def send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, message, status=400):
        self.send_json({"error": message}, status)

    def send_file(self, path, cache=False):
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        status = 200
        if rng and (m := re.match(r"bytes=(\d*)-(\d*)", rng)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            elif m.group(2):  # suffix range: last N bytes
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-cache")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = f.read(min(1 << 20, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # browser stopped reading (normal when seeking a video)

    # routing ------------------------------------------------------------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(url.path)
        try:
            if path in ("/", "/index.html"):
                return self.send_file(os.path.join(WEB_DIR, "index.html"))
            if path.startswith("/web/"):
                target = os.path.abspath(os.path.join(WEB_DIR, path[len("/web/"):]))
                if target.startswith(WEB_DIR + os.sep) and os.path.isfile(target):
                    return self.send_file(target)
                return self.send_error_json("Not found", 404)
            if path.startswith("/files/"):
                target = os.path.abspath(os.path.join(ROOT, path[len("/files/"):]))
                if any(target.startswith(r + os.sep) for r in SERVABLE_ROOTS) and \
                        os.path.isfile(target):
                    return self.send_file(target)
                return self.send_error_json("Not found", 404)
            if path.startswith("/download/"):
                target = os.path.abspath(os.path.join(ROOT, path[len("/download/"):]))
                if any(target.startswith(r + os.sep) for r in (SAVED, PROJECTS)) and \
                        os.path.isfile(target):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(os.path.getsize(target)))
                    self.send_header("Content-Disposition",
                                     f"attachment; filename*=UTF-8''{urllib.parse.quote(os.path.basename(target))}")
                    self.end_headers()
                    with open(target, "rb") as f:
                        shutil.copyfileobj(f, self.wfile, 1 << 20)
                    return
                return self.send_error_json("Not found", 404)
            if path == "/api/info":
                return self.send_json(api_info(None))
            if path == "/api/comfyui":
                return self.send_json(api_comfyui())
            if path == "/api/enhancers":
                return self.send_json(api_enhancers())
            if path == "/api/cluster/state":
                return self.send_json(api_cluster_state())
            if path == "/api/cluster/queue":
                return self.send_json(api_cluster_queue())
            if path == "/api/phone":
                return self.send_json(api_phone())
            if path == "/api/projects":
                return self.send_json(api_projects())
            if path == "/api/music":
                return self.send_json(api_music())
            if path == "/api/presets":
                return self.send_json(api_presets())
            if path == "/api/thumb/info":
                return self.send_json(api_thumb_info())
            if (m := re.fullmatch(r"/api/jobs/([0-9a-f]{12})", path)):
                job = JOBS.get(m.group(1))
                return self.send_json(job.to_dict()) if job else \
                    self.send_error_json("Unknown job", 404)
            self.send_error_json("Not found", 404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        path = url.path
        try:
            if path == "/api/upload":
                return self.handle_upload(urllib.parse.parse_qs(url.query))
            if (m := re.fullmatch(r"/api/jobs/([0-9a-f]{12})/(cancel|pause|resume)", path)):
                job = JOBS.get(m.group(1))
                if not job:
                    return self.send_error_json("Unknown job", 404)
                {"cancel": cancel_job, "pause": pause_job, "resume": resume_job}[m.group(2)](job)
                return self.send_json({"ok": True})
            handler = POST_ROUTES.get(path)
            if not handler:
                return self.send_error_json("Not found", 404)
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            self.send_json(handler(body))
        except (UserError, ValueError) as e:
            self.send_error_json(str(e), 400)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.send_error_json(f"Something went wrong: {e}", 500)

    def handle_upload(self, query):
        kind = (query.get("kind") or [""])[0]
        name = os.path.basename((query.get("name") or [""])[0]).strip()
        if kind not in UPLOAD_KINDS:
            return self.send_error_json("Unknown upload type.")
        ext = os.path.splitext(name)[1].lower()
        allowed = UPLOAD_KINDS[kind]()
        if ext not in allowed:
            return self.send_error_json(
                f"'{ext or name}' files aren't supported here. Supported: "
                f"{', '.join(e.lstrip('.') for e in allowed)}.")
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return self.send_error_json("The file is empty.")
        upload_id = uuid.uuid4().hex[:12]
        folder = os.path.join(WORKSPACE, "uploads", upload_id)
        os.makedirs(folder)
        safe = et.safe_filename(os.path.splitext(name)[0], "upload") + ext
        dest = os.path.join(folder, safe)
        remaining = length
        with open(dest, "wb") as f:
            while remaining > 0:
                chunk = self.rfile.read(min(1 << 20, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        if remaining > 0:
            shutil.rmtree(folder, ignore_errors=True)
            return self.send_error_json("The upload was interrupted - please try again.")
        self.send_json({"upload_id": upload_id, "name": safe, "size": length})


def find_free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("No free port found between %d and %d" % (preferred, preferred + 19))


def prepare_folders():
    for d in (WORKSPACE, PROJECTS, SAVED_IMAGES, SAVED_VIDEOS, SAVED_THUMBS, MUSIC_DIR, looks.USER_DIR):
        os.makedirs(d, exist_ok=True)
    cleanup_workspace()


def create_server(preferred_port: int = 7860):
    """Build the local server on the first free port. Returns (server, url);
    call server.serve_forever() (usually in a thread) to start answering."""
    prepare_folders()
    port = find_free_port(preferred_port)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    if urllib.parse.urlparse(COMFYUI_URL).hostname in ("127.0.0.1", "localhost") and \
            not os.environ.get("STUDIO_NO_COMFY_AUTOSTART"):
        comfy_launcher.autostart(COMFYUI_URL)   # starts ComfyUI if it isn't running yet
    # Cluster queue: keeps checking the cluster and finishing videos as they come back
    cluster_queue.start(PROJECTS, start_cluster_finish, JOBS, cancel_job)
    phone.start(phone_status, phone_video)      # view-only progress page for your phone (port 7881)
    return server, f"http://127.0.0.1:{port}"


def generation_running() -> bool:
    with JOBS_LOCK:
        return any(j.kind == "generate" and j.status == "running" for j in JOBS.values())


def shutdown(server):
    """Stop every running job (and anything they started), then the server."""
    cluster_queue.stop()      # a video being finished picks up again next time
    phone.stop()
    with JOBS_LOCK:
        jobs = list(JOBS.values())
    for job in jobs:
        cancel_job(job)
    comfy_launcher.on_studio_close()   # stops ComfyUI if Studio started it
    server.shutdown()
    server.server_close()


def main():
    parser = argparse.ArgumentParser(description="Studio - front end for the AI video pipeline")
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--no-browser", action="store_true", help="Don't open the browser automatically")
    args = parser.parse_args()

    server, url = create_server(args.port)
    print(f"Studio is running at {url}")
    print("Keep this window open while you use it. Press Ctrl+C to stop.")
    print("(For Studio in its own app window instead, run studio_app.py or use the desktop shortcut.)")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            thread.join(0.5)
    except KeyboardInterrupt:
        print("\nStopping Studio...")
        shutdown(server)


if __name__ == "__main__":
    main()
