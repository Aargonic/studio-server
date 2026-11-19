#!/usr/bin/env python3
"""
Studio server runner: makes every scene's AI clip on this server, then
(optionally) upscales and smooths it, and packs the results for Studio.

Needs only plain Python 3.8+ (no packages) and a running ComfyUI.
Normally started by run_server.sh, which starts ComfyUI for you if needed.

    python3 studio_server_run.py                       # ComfyUI on 127.0.0.1:8188
    python3 studio_server_run.py --server http://127.0.0.1:8190

Safe to run again: scenes that are already finished are skipped, so a job
that was stopped (time limit, lost connection) carries on where it left off.
Several copies can run at once on different GPUs (see studio_team.py): each scene
is made by whichever copy claims it first.
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import enhance  # noqa: E402  (shipped next to this file)
import studio_team  # noqa: E402  (several GPUs on one video)

VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv")
LOG = None


def log(msg=""):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    if LOG:
        LOG.write(line + "\n")
        LOG.flush()


# ------------------------------------------------------------------- HTTP --

def http(url, data=None, headers=None, timeout=60):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url, timeout=30):
    return json.loads(http(url, timeout=timeout) or b"{}")


def post_json(url, obj, timeout=300):
    try:
        return json.loads(http(url, json.dumps(obj).encode(), {"Content-Type": "application/json"},
                               timeout) or b"{}"), None
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            err = json.loads(body)
            msg = err.get("error", {}).get("message", "")
            for node_id, node in (err.get("node_errors") or {}).items():
                for x in node.get("errors", []):
                    msg += f"\n    node {node_id} ({node.get('class_type', '')}): " \
                           f"{x.get('message', '')} {x.get('details', '')}"
            return None, msg or body[:500]
        except ValueError:
            return None, body[:500]


def upload(server, path):
    boundary = uuid.uuid4().hex
    name = os.path.basename(path)
    with open(path, "rb") as f:
        content = f.read()
    parts = []
    for key, value in (("overwrite", "true"), ("type", "input")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
                 f'Content-Type: application/octet-stream\r\n\r\n'.encode() + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    d = json.loads(http(f"{server}/upload/image", b"".join(parts),
                        {"Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=300))
    return f"{d['subfolder']}/{d['name']}" if d.get("subfolder") else d["name"]


def wait_for_comfyui(server, seconds=900):
    t0 = time.time()
    while time.time() - t0 < seconds:
        try:
            get_json(f"{server}/system_stats", timeout=5)
            return True
        except Exception:
            time.sleep(3)
    return False


def run_prompt(server, graph, timeout):
    """Queue a graph and wait for it. Returns (outputs, None) or (None, error)."""
    resp, err = post_json(f"{server}/prompt", {"prompt": graph})
    if not resp:
        return None, err
    pid = resp.get("prompt_id")
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            h = get_json(f"{server}/history/{pid}")
        except Exception:
            h = {}
        if pid in h:
            entry = h[pid]
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                msg = "unknown error"
                for m in status.get("messages", []):
                    if m and m[0] == "execution_error":
                        msg = f"{m[1].get('node_type', '')}: {m[1].get('exception_message', '').strip()}"
                return None, msg
            return entry.get("outputs", {}), None
        time.sleep(3)
    cancel_prompt(server, pid)
    return None, f"timed out after {timeout} s"


def cancel_prompt(server, pid):
    """Take a prompt we gave up on out of ComfyUI, so it doesn't keep the GPU busy
    and make everything queued after it time out too."""
    try:
        running = any(e[1] == pid for e in get_json(f"{server}/queue").get("queue_running", []))
    except Exception:  # noqa: BLE001
        running = False
    try:
        post_json(f"{server}/queue", {"delete": [pid]}, timeout=30)
        if running:
            post_json(f"{server}/interrupt", {"prompt_id": pid}, timeout=30)
            log("  (stopped that step in ComfyUI so the next one can start)")
    except Exception as e:  # noqa: BLE001
        log(f"  (couldn't stop that step in ComfyUI: {e})")


def fetch_output(server, outputs, out_base, exts):
    """Download the first saved file (type output) with one of exts to out_base + ext."""
    for node_out in outputs.values():
        for key in ("images", "videos", "gifs", "audio"):
            for item in node_out.get(key, []) or []:
                fn = item.get("filename", "")
                ext = os.path.splitext(fn)[1].lower()
                if ext not in exts or item.get("type", "output") != "output":
                    continue
                q = urllib.parse.urlencode({"filename": fn, "subfolder": item.get("subfolder", ""),
                                            "type": "output"})
                data = http(f"{server}/view?{q}", timeout=600)
                final = out_base + ext
                with open(final + ".part", "wb") as f:
                    f.write(data)
                os.replace(final + ".part", final)
                return final
    return None


def output_text(outputs):
    """Text shown by a Preview as Text node."""
    for node_out in outputs.values():
        t = node_out.get("text")
        if t:
            return t[0] if isinstance(t, (list, tuple)) else str(t)
    return None


def run_graph(server, graph, out_base, timeout):
    """Queue a graph, wait, download its saved video to out_base + ext."""
    outputs, err = run_prompt(server, graph, timeout)
    if outputs is None:
        return None, err
    got = fetch_output(server, outputs, out_base, VIDEO_EXTS)
    if got:
        return got, None
    return None, "finished, but no video was saved (does the workflow end in a Save video node?)"


# ---------------------------------------------------------------- checks --

LOADERS = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name",
           "LoraLoaderModelOnly": "lora_name", "LoraLoader": "lora_name",
           "CheckpointLoaderSimple": "ckpt_name", "CLIPVisionLoader": "clip_name"}


def missing_models(server, workflow):
    """Model files the workflow names that this ComfyUI doesn't have."""
    missing = []
    cache = {}
    for node in workflow.values():
        ct = node.get("class_type")
        key = LOADERS.get(ct)
        if not key:
            continue
        want = node.get("inputs", {}).get(key)
        if not isinstance(want, str):
            continue
        if ct not in cache:
            try:
                info = get_json(f"{server}/object_info/{ct}")
                cache[ct] = enhance._options(info, ct, key) if ct in info else None
            except Exception:
                cache[ct] = None
        if cache[ct] is not None and want not in cache[ct]:
            missing.append(want)
    return sorted(set(missing))


# ------------------------------------------------------------------- main --

def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default=os.environ.get("COMFYUI_URL", "http://127.0.0.1:8188"))
    ap.add_argument("--timeout", type=int, default=4 * 3600,
                    help="Seconds allowed per ComfyUI step (a full-quality clip can take over an hour)")
    args = ap.parse_args()
    server = args.server.rstrip("/")

    with open(os.path.join(HERE, "settings.json"), encoding="utf-8") as f:
        settings = json.load(f)
    results = os.path.join(HERE, "results")
    raw_dir = os.path.join(results, "raw")
    os.makedirs(raw_dir, exist_ok=True)
    LOG = open(os.path.join(results, "run_log.txt"), "a", encoding="utf-8")

    log(f"Studio job: {settings.get('project', '')} - {len(settings.get('scenes') or [])} scene(s), "
        f"workflow {settings.get('workflow') or settings.get('mode')}")
    if not wait_for_comfyui(server, 900):
        log(f"ERROR: ComfyUI isn't answering at {server}.")
        return 1
    try:
        dev = get_json(f"{server}/system_stats").get("devices", [{}])[0]
        log(f"GPU: {dev.get('name', '?')}, {round(dev.get('vram_total', 0) / 2**30)} GB")
    except Exception:
        dev = {}
    if str(dev.get("type", "")).lower() == "cpu":
        log("ERROR: ComfyUI on this node is running without a GPU - stopping here, so this job doesn't hold "
            "up the video (any other GPUs on it carry on).")
        return 4

    if settings.get("mode") == "bench":         # fixed-prompt test runs (bench/ on the PC)
        import style_bench
        return style_bench.run(server, settings, results, args.timeout, log)
    if settings.get("mode") == "quality":
        import studio_quality
        return studio_quality.run(server, settings, results, args.timeout, log)

    jobs = [(s["index"], os.path.join(HERE, "jobs", s["job"])) for s in settings["scenes"]]
    with open(jobs[0][1], encoding="utf-8") as f:
        first = json.load(f)
    missing = missing_models(server, first)
    if missing:
        log("ERROR: this ComfyUI is missing these model files:")
        for m in missing:
            log(f"    {m}")
        log("Run:  bash download_models.sh   (then start this job again)")
        return 2

    # Enhancing: decided here, from what this server's ComfyUI actually has
    p = {"upscale": "off", "film": None}
    if settings.get("upscale", "off") != "off" or settings.get("smooth"):
        info = {}
        for node in enhance.ENHANCE_NODES:
            try:
                info.update(get_json(f"{server}/object_info/{node}"))
            except Exception:
                pass
        p = enhance.plan_from(enhance.installed_from(info), settings.get("upscale", "off"),
                              bool(settings.get("smooth")))
        for n in p.get("notes", []):
            log(f"Note: {n}")
    enhancing = p["upscale"] != "off" or p.get("film")
    if enhancing:
        what = {"fast": "Real-ESRGAN", "best": "SeedVR2"}.get(p["upscale"], "no upscale")
        log(f"Enhancing: {what}{' + FILM smoothing' if p.get('film') else ''}")

    # What each finished file was made from, so a changed script or setting
    # remakes that scene instead of reusing an old clip
    made = studio_team.Made(results)
    team = studio_team.Team(results, log)
    if not team.start():
        log(f"All {team.size} GPU place(s) for this video are taken - this job has nothing to do.")
        team.stop()
        return 0
    try:
        return make_scenes(server, settings, results, raw_dir, jobs, p, enhancing, args.timeout, made, team)
    finally:
        team.stop()


def make_scenes(server, settings, results, raw_dir, jobs, p, enhancing, timeout, made, team):
    enhance_key = enhance.key_for(p) if enhancing else "none"
    fast_guess = 900 if enhancing else 400          # seconds per scene until this run has measured it

    def remove(folder, stem):
        for f in os.listdir(folder):
            if f.startswith(stem + ".") and os.path.isfile(os.path.join(folder, f)):
                os.remove(os.path.join(folder, f))

    def report(text=""):
        left = sum(1 for i, _ in jobs if not team.stepped(f"scene/{i}")) * team.average("scene", fast_guess)
        team.report(len(jobs), left, text)

    def finished(i, text):
        new, n = team.step(f"scene/{i}")
        if new:
            log(f"Step {min(n, len(jobs))}/{len(jobs)}: {text}")
            report(text)

    if team.size > 1:
        log(f"Sharing the work between up to {team.size} GPUs (this is {team.me})")
    report("starting")
    t_all = time.time()
    told_waiting = False
    while True:
        waiting, worked = 0, False
        for n, (i, job_path) in enumerate(jobs, 1):
            stem = f"scene_{i:03d}"
            key = f"scene/{i}"
            if team.stepped(key):
                continue
            with open(job_path, "rb") as f:
                job_hash = hashlib.sha1(f.read()).hexdigest()[:16]
            final_hash = f"{job_hash}|{enhance_key}"

            def have(stem=stem, final_hash=final_hash):
                return bool([f for f in os.listdir(results) if f.startswith(stem + ".")]) \
                    and made.get(stem) == final_hash
            if have():
                finished(i, f"scene {i + 1}: already finished")
                continue
            if team.is_failed(key):
                team.step(key)
                continue
            if not team.claim(key):
                waiting += 1
                continue
            if have():
                team.release(key)
                finished(i, f"scene {i + 1}: already finished")
                continue
            worked = True
            t_scene = time.time()
            remove(results, stem)
            raws = [f for f in os.listdir(raw_dir) if f.startswith(stem + ".")]
            if raws and made.get("raw/" + stem) != job_hash:
                remove(raw_dir, stem)
                raws = []
            if raws:
                raw = os.path.join(raw_dir, raws[0])
            else:
                with open(job_path, encoding="utf-8") as f:
                    graph = json.load(f)
                log(f"Scene {i} ({n}/{len(jobs)}): generating...")
                t0 = time.time()
                raw, err = run_graph(server, graph, os.path.join(raw_dir, stem), timeout)
                if not raw:
                    log(f"Scene {i}: FAILED - {err}")
                    team.fail(key, i)
                    team.release(key)
                    finished(i, f"scene {i + 1}: failed")
                    continue
                log(f"Scene {i}: clip made in {time.time() - t0:.0f} s")
                made.set("raw/" + stem, job_hash)
            done_hash = final_hash
            enhanced = False
            if enhancing:
                t0 = time.time()
                try:
                    name = upload(server, raw)
                    fps = float(settings.get("fps") or 16)
                    made_file, err = None, None
                    for save in ("mp4", "webm"):
                        graph = enhance.build_graph(name, p, (0, 0), fps, save=save)
                        made_file, err = run_graph(server, graph, os.path.join(results, stem), timeout)
                        if made_file or not err or save == "webm" or not any(
                                k in err for k in ("SaveVideo", "CreateVideo", "format")):
                            break
                except Exception as e:
                    made_file, err = None, str(e)
                if made_file:
                    log(f"Scene {i}: enhanced in {time.time() - t0:.0f} s")
                    enhanced = True
                else:
                    log(f"Scene {i}: enhancing failed ({err}) - keeping the original clip")
                    done_hash = f"{job_hash}|none"
            if not enhanced:
                tmp = os.path.join(results, f".{stem}.part")
                shutil.copy2(raw, tmp)
                os.replace(tmp, os.path.join(results, stem + os.path.splitext(raw)[1]))
            made.set(stem, done_hash)
            team.timed("scene", time.time() - t_scene)
            team.release(key)
            finished(i, f"scene {i + 1}: clip ready")
        if not waiting:
            break
        if not worked:
            if not told_waiting:
                log("This GPU has no scene left to start - waiting for the other GPUs to finish theirs")
                told_waiting = True
            time.sleep(10)

    # Pack everything Studio needs into one file to download (one GPU does it; the others wait for it)
    failed = team.failed_scenes()
    zpath = os.path.join(HERE, "studio_results.zip")
    packed = False
    while not os.path.isfile(zpath):
        if not team.claim("pack"):
            time.sleep(5)
            continue
        with zipfile.ZipFile(zpath + ".part", "w", zipfile.ZIP_STORED) as z:
            for f in sorted(os.listdir(results)):
                full = os.path.join(results, f)
                if os.path.isfile(full) and (f.endswith(VIDEO_EXTS) or f == "run_log.txt"):
                    z.write(full, f)
            z.writestr("studio_job.json", json.dumps({"project": settings.get("project"),
                                                       "pack_id": settings.get("pack_id"),
                                                       "enhanced": bool(enhancing),
                                                       "failed": failed}))
        os.replace(zpath + ".part", zpath)
        packed = True
    team.report(len(jobs), 0, "all clips made")
    if not packed:
        log("This GPU's part is done (another GPU packed the results).")
        return 0 if not failed else 3
    mins = (time.time() - t_all) / 60
    log(f"Done in {mins:.1f} min. {len(jobs) - len(failed)} of {len(jobs)} scene(s) ready.")
    if failed:
        log(f"Failed scenes: {', '.join(str(x) for x in failed)} (run again to retry them)")
    log(f"Download this file with WinSCP:  {zpath}")
    return 0 if not failed else 3

if __name__ == "__main__":
    sys.exit(main())
