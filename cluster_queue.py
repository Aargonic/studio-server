"""
The cluster queue: several videos on the Slurm cluster at once.

Pressing go (Visuals: Server) adds the video here. Studio then, on its own:

  sending      uploads the job and runs sbatch (one upload at a time)
  queued       Slurm has it (job number shown), waiting for a free GPU
  running      the clips are being made on the cluster
  review       "storyboard first": the pictures are drawn and downloaded, nothing is animated
               until you approve them (or change some and have those drawn again)
  downloading  fetching studio_results.zip
  waiting      clips are here, waiting for this PC to be free
  finishing    narration + final video on this PC (one video at a time)
  done         the video is ready          (or failed / cancelled)

The queue is saved in cluster\\queue.json, so closing Studio doesn't lose it:
the cluster keeps working and Studio carries on when it's opened again.
"""
import os
import re
import json
import shutil
import time
import uuid
import threading

import cluster
import server_pack

QUEUE_FILE = os.path.join(cluster.DIR, "queue.json")
LOCK = threading.RLock()
ACTIVE = ("new", "sending", "queued", "running", "review", "downloading", "waiting", "finishing")
MAX_CONTINUES = 3                 # automatic re-sends after a job hits the cluster's time limit
_stopping = threading.Event()
_hooks = {}            # set by app.start(): finish(project_dir, opts) -> Job, jobs -> dict
_threads = {}
_wake = threading.Event()        # new item for the sender
_poke = threading.Event()        # something for the watcher


# ------------------------------------------------------------------ storage --

def _load() -> list:
    try:
        with open(QUEUE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(items: list):
    os.makedirs(cluster.DIR, exist_ok=True)
    tmp = QUEUE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=1)
    os.replace(tmp, QUEUE_FILE)


def _update(item_id: str, **changes):
    with LOCK:
        items = _load()
        for it in items:
            if it["id"] == item_id:
                it.update(changes, updated=time.time())
        _save(items)


def items() -> list:
    """The queue for the UI, newest first, with live progress of local finishing."""
    with LOCK:
        out = _load()
    jobs = _hooks.get("jobs", {})
    for it in out:
        job = jobs.get(it.get("finish_job") or "")
        if it["state"] == "finishing" and job is not None:
            it["progress"] = round(job.progress, 3)
            act = next((s for s in job.stages if s["state"] == "active"), None)
            it["detail"] = (act or {}).get("detail") or (act or {}).get("label") or it.get("detail", "")
        it.pop("opts", None)          # (has the voice etc. - not needed by the page)
    return list(reversed(out))


# -------------------------------------------------------------------- add --

def _make_pack(project_dir: str, opts: dict) -> dict:
    if opts.get("quality") == "best":
        return server_pack.make_quality_pack(project_dir, opts["style"], opts.get("upscale", "best"),
                                             opts.get("smooth", True), opts.get("speed", "full"),
                                             opts.get("sfx", True), opts.get("resolution", "1080p"),
                                             {"diagrams": opts.get("mix_diagrams", False),
                                              "stock": opts.get("mix_stock", False)},
                                             {"where": opts.get("presenter", "off"),
                                              "look": opts.get("presenter_look", "")},
                                             opts.get("voice"), _takes(opts), _steady(opts))
    return server_pack.make_pack(project_dir, opts["workflow_path"], opts["style"], opts["clip_frames"],
                                 opts.get("upscale", "off"), opts.get("smooth", True))


def _ids(it: dict) -> list:
    """The Slurm job ids of a queue entry (one per GPU)."""
    return [str(j) for j in (it.get("job_ids") or [it.get("job_id")]) if j]


def _gpus(opts: dict) -> int:
    try:
        return max(1, min(cluster.MAX_GPUS, int((opts or {}).get("gpus") or 1)))
    except (TypeError, ValueError):
        return 1


def _takes(opts: dict) -> int:
    try:
        return max(1, min(3, int((opts or {}).get("takes") or 1)))
    except (TypeError, ValueError):
        return 1


def _steady(opts: dict) -> str:
    """Steady shots: "loop" (camera held still, clip ends on its first picture), "lock" or "" (off)."""
    v = (opts or {}).get("steady")
    return v if v in ("lock", "loop") else ("loop" if v is True else "")


def _stop(it: dict) -> str:
    """Where this entry's cluster jobs stop: "stills" while its storyboard hasn't been approved."""
    return "stills" if it.get("stage") == "storyboard" else ""


def add(project_id: str, project_dir: str, title: str, opts: dict) -> dict:
    with LOCK:
        items_ = _load()
        if any(it["project_id"] == project_id and it["state"] in ACTIVE for it in items_):
            raise ValueError("This video is already in the cluster queue.")
    info = _make_pack(project_dir, opts)
    partition = cluster.load_config().get("partition") or "bigbatch"
    skip = server_pack.clips_match(project_dir, info["signature"])
    it = {"id": uuid.uuid4().hex[:8], "project_id": project_id, "title": title,
          "scenes": info["scenes"], "shots": info.get("shots"), "workflow": info["workflow"],
          "models_total": len(dict.fromkeys(info.get("models") or [])),
          "quality": opts.get("quality", "standard"), "partition": partition, "gpus": _gpus(opts),
          "folder": info["folder"], "zip": info["zip"], "signature": info["signature"],
          "takes": _takes(opts) if opts.get("quality") == "best" else 1,
          "steady": bool(_steady(opts)) and opts.get("quality") == "best",
          "stage": "storyboard" if opts.get("storyboard") and opts.get("quality") == "best" and not skip else None,
          "job_id": None, "state": "waiting" if skip else "new",
          "detail": "Clips already made - waiting to finish here" if skip else "Waiting to upload",
          "progress": 0.0, "added": time.time(), "updated": time.time(),
          "opts": {k: v for k, v in opts.items() if k not in ("pexels_key", "pixabay_key")},
          "error": None, "final": None, "finish_job": None, "log": []}
    with LOCK:
        items_ = _load()
        items_.append(it)
        _save(items_)
    _wake.set()
    _poke.set()
    return it


def cancel(item_id: str) -> dict:
    with LOCK:
        it = next((x for x in _load() if x["id"] == item_id), None)
    if not it:
        raise ValueError("That video isn't in the queue any more.")
    if it["state"] in ("queued", "running") and _ids(it):
        cluster.cancel(_ids(it))
    if it["state"] == "finishing":
        job = _hooks.get("jobs", {}).get(it.get("finish_job") or "")
        if job is not None and _hooks.get("cancel"):
            _hooks["cancel"](job)
    if it["state"] in ACTIVE:
        _update(item_id, state="cancelled", detail="Cancelled")
    return it


def retry(item_id: str) -> dict:
    """Sends a failed or cancelled video to the cluster again (everything already made there is kept)."""
    with LOCK:
        items_ = _load()
        it = next((x for x in items_ if x["id"] == item_id), None)
        if not it:
            raise ValueError("That video isn't in the queue any more.")
        if it["state"] not in ("failed", "cancelled"):
            raise ValueError("Only a failed or cancelled video can be sent again.")
        if not it.get("opts"):
            raise ValueError("This entry is too old to send again - load its script and press go.")
        if any(x["project_id"] == it["project_id"] and x["state"] in ACTIVE for x in items_):
            raise ValueError("This video is already in the cluster queue.")
        it.update(state="new", error=None, detail="Waiting to upload", progress=0.0, job_id=None, job_ids=[],
                  gpus_running=0, eta=None, bad_nodes=0, continues=0, running_since=None, final=None,
                  finish_job=None, updated=time.time())
        _save(items_)
    _wake.set()
    _poke.set()
    return it


def remake_steady(item_id: str) -> dict:
    """Makes a finished Best-quality video again with steady shots: the same pictures, animated again with the
    camera held still. The video as it is now is kept next to the new one as final_video_before_steady.mp4."""
    with LOCK:
        items_ = _load()
        it = next((x for x in items_ if x["id"] == item_id), None)
        if not it:
            raise ValueError("That video isn't in the queue any more.")
        if it["state"] != "done" or it.get("quality") != "best" or not it.get("opts"):
            raise ValueError("Only a finished Best-quality video can be made again with steady shots.")
        if it.get("steady"):
            raise ValueError("This video was already made with steady shots.")
        if any(x["project_id"] == it["project_id"] and x["state"] in ACTIVE for x in items_):
            raise ValueError("This video is already in the cluster queue.")
        old = it.get("final")
        if old and os.path.isfile(old):
            keep = os.path.join(os.path.dirname(old), "final_video_before_steady" + os.path.splitext(old)[1])
            if not os.path.isfile(keep):
                shutil.copy2(old, keep)
        it["opts"] = dict(it["opts"], steady="loop", storyboard=False)
        it.update(state="new", steady=True, stage=None, error=None, detail="Waiting to upload", progress=0.0,
                  job_id=None, job_ids=[], gpus_running=0, eta=None, bad_nodes=0, continues=0, running_since=None,
                  final=None, finish_job=None, updated=time.time())
        _save(items_)
    _wake.set()
    _poke.set()
    return it


def review(item_id: str, approve: bool) -> dict:
    """After looking at the storyboard: approve=True sends the video on to be animated; False has the
    pictures you changed drawn again (and shows you the storyboard again)."""
    with LOCK:
        items_ = _load()
        it = next((x for x in items_ if x["id"] == item_id), None)
        if not it:
            raise ValueError("That video isn't in the queue any more.")
        if it["state"] != "review":
            raise ValueError("This video isn't waiting for you to look at its storyboard.")
        it.update(state="new", error=None, progress=0.0, job_id=None, job_ids=[], gpus_running=0, eta=None,
                  bad_nodes=0, continues=0, running_since=None, updated=time.time(),
                  stage=None if approve else "storyboard",
                  detail="Storyboard approved - sending it to be animated" if approve
                  else "Sending your changes - the changed pictures are drawn again")
        _save(items_)
    _wake.set()
    _poke.set()
    return it


def remove(item_id: str):
    with LOCK:
        items_ = _load()
        it = next((x for x in items_ if x["id"] == item_id), None)
        if it and it["state"] in ACTIVE and it["state"] not in ("new",):
            raise ValueError("Cancel it first - it's still on the cluster or being finished.")
        _save([x for x in items_ if x["id"] != item_id])


def clear_finished():
    with LOCK:
        _save([x for x in _load() if x["state"] in ACTIVE])


# ---------------------------------------------------------------- workers --

_live = {}          # per item, while sending: model counter, last write time
_DOT = re.compile(r"^\s*\d+[KMG]\s+[.\s]+?(\d+)%\s+(\S+)\s+(\S+)\s*$")
_GET = re.compile(r"^\s*(have|get)\s+(\S+)")


def _log(item_id: str, line: str):
    """A line from the cluster while a job is being sent. Turned into a readable
    status ("Downloading model 3 of 12: ... 45%, 4m left") and a short log."""
    live = _live.setdefault(item_id, {"n": 0, "file": "", "t": 0.0, "pct": 0})
    line = line.rstrip()
    if not line.strip():
        return
    changes, add = {}, True
    dot = _DOT.match(line)
    with LOCK:
        it = next((x for x in _load() if x["id"] == item_id), None)
    if not it:
        return
    if not it.get("models_total") and "total" not in live:
        info = server_pack.pack_info(os.path.join(_hooks.get("projects", ""), it["project_id"])) or {}
        live["total"] = len(dict.fromkeys(info.get("models") or [])) or 1
    total = max(1, int(it.get("models_total") or live.get("total") or 1))
    if dot:
        add = False
        pct, speed, eta = int(dot.group(1)), dot.group(2), dot.group(3)
        if time.time() - live["t"] < 2.0 and pct == live["pct"]:
            return                                    # don't rewrite the queue file for every line
        live["pct"] = pct
        changes["detail"] = (f"Downloading model {live['n']} of {total}: {live['file']} - "
                             f"{pct}%, {speed}/s, {eta} left")
        changes["progress"] = min(0.99, ((live["n"] - 1) + pct / 100) / total)
    elif (m := _GET.match(line)):
        live["n"] += 1
        live["file"] = os.path.basename(m.group(2))
        live["pct"] = 0
        if m.group(1) == "get":
            changes["detail"] = f"Downloading model {live['n']} of {total}: {live['file']}"
        else:
            changes["detail"] = f"Checking models: {live['n']} of {total} already on the cluster"
        changes["progress"] = min(0.99, live["n"] / total if m.group(1) == "have" else (live["n"] - 1) / total)
    elif line.startswith("[Cluster] Uploading"):
        changes["detail"], changes["progress"] = "Uploading the job to the cluster", 0.0
    elif "Checking the model files" in line:
        changes["detail"] = "Checking the model files on the cluster"
    elif line.startswith("[Cluster] Submitting"):
        changes["detail"], changes["progress"] = "Submitting to Slurm", 1.0
    elif "FAILED" in line:
        changes["detail"] = line.strip()
    live["t"] = time.time()
    with LOCK:
        items_ = _load()
        for x in items_:
            if x["id"] == item_id:
                if add:
                    x.setdefault("log", []).append(line[:300])
                    x["log"] = x["log"][-40:]
                x.update(changes)
                x["updated"] = time.time()
        _save(items_)


def _sender():
    """Uploads and sbatch-es new entries, one at a time (in the order they were added)."""
    while True:
        with LOCK:
            nxt = next((x for x in _load() if x["state"] == "new"), None)
        if not nxt:
            _wake.wait(5)
            _wake.clear()
            continue
        iid = nxt["id"]
        _live.pop(iid, None)
        _update(iid, state="sending", detail="Uploading to the cluster", progress=0.0, started=time.time())
        # Re-pack just before sending, so it always carries this Studio's latest
        # cluster scripts (same script + settings = same job, nothing is redone)
        if nxt.get("opts"):
            try:
                info = _make_pack(os.path.join(_hooks["projects"], nxt["project_id"]), nxt["opts"])
                nxt.update(zip=info["zip"], folder=info["folder"], signature=info["signature"])
                _update(iid, zip=info["zip"], folder=info["folder"], signature=info["signature"],
                        models_total=len(dict.fromkeys(info.get("models") or [])))
            except Exception as e:  # noqa: BLE001 - keep the pack made when it was added
                _log(iid, f"(couldn't re-pack, sending the original: {e})")
        try:
            ids = cluster.submit_jobs(nxt["zip"], nxt["folder"], nxt["partition"],
                                      on_line=lambda l, i=iid: _log(i, l), gpus=_gpus(nxt.get("opts")),
                                      stop=_stop(nxt))
            job_id = ids[0]
        except cluster.ClusterError as e:
            _update(iid, state="failed", error=str(e), detail="Couldn't send it to the cluster")
            continue
        with LOCK:
            cur = next((x for x in _load() if x["id"] == iid), {})
        if cur.get("state") == "cancelled":          # cancelled while uploading
            cluster.cancel(ids)
            continue
        _update(iid, state="queued", job_id=job_id, job_ids=ids, gpus=len(ids), gpus_running=0, eta=None,
                jobs_want=len(ids), run=cluster.RUNS.get(nxt["folder"]), topups=0,
                detail=(f"Job {job_id} is queued for a GPU" if len(ids) == 1
                        else f"{len(ids)} jobs are queued, one per GPU"),
                submitted=time.time(), progress=0.0)
        _poke.set()
        info = server_pack.pack_info(os.path.join(_hooks["projects"], nxt["project_id"])) or {}
        if info.get("signature") == nxt["signature"]:
            info.update(job_id=job_id, partition=nxt["partition"])
            server_pack.save_pack_info(os.path.join(_hooks["projects"], nxt["project_id"]), info)


def _progress(log_line: str, scenes: int) -> tuple:
    st = re.search(r"Step (\d+)/(\d+): (.*)", log_line or "")
    if st:
        n, total = int(st.group(1)), int(st.group(2))
        return n / max(1, total), st.group(3).strip()[:80]
    m = re.search(r"Scene \d+ \((\d+)/(\d+)\)", log_line or "")
    if "Done in" in (log_line or ""):
        return 1.0, "All clips made"
    if m:
        n, total = int(m.group(1)), int(m.group(2))
        return (n - 1) / max(1, total), f"Clip {n} of {total} on the cluster"
    return 0.0, "Starting ComfyUI on the cluster"


MAX_TOPUPS = 6           # times lost GPU jobs of one video are replaced
MAX_BAD_NODES = 5        # times a video is re-sent because Slurm gave it a node with a broken GPU
FINISH_BASE, FINISH_PER_SCENE = 90, 25      # rough seconds this PC needs after the clips are back


def _bad_node(s: dict) -> bool:
    """The job stopped because of the node Slurm gave it (broken GPU, or ComfyUI not installed there)."""
    last = s.get("last") or ""
    return "no working GPU" in last or "doesn't have the ComfyUI module" in last


def _top_up(x: dict, st: dict):
    """A video on several GPUs lost job(s) to nodes that couldn't work: send replacements, so it gets
    back to the number of GPUs asked for. (The bad nodes are left out from now on.)"""
    want = int(x.get("jobs_want") or 0)
    alive = st["alive_ids"]
    if not (st["bad_ids"] and x.get("run") and 0 < len(alive) < want and x.get("topups", 0) < MAX_TOPUPS):
        return
    try:
        new = cluster.submit_more(x["folder"], x["partition"], want - len(alive), _gpus(x.get("opts")), x["run"],
                                  _stop(x))
    except cluster.ClusterError:
        return
    ids = alive + new
    _log(x["id"], f"[Cluster] {len(st['bad_ids'])} job(s) landed on a node that couldn't run it - "
                  f"sent {len(new)} more to other nodes ({', '.join(new) or 'none accepted'})")
    _update(x["id"], job_ids=ids, job_id=ids[0], gpus=len(ids), topups=x.get("topups", 0) + 1)


WAIT_WHY = {"Priority": "others are ahead in the line", "Resources": "every GPU is busy",
            "QOSMaxJobsPerUserLimit": "you already have as many jobs running as the cluster allows",
            "QOSMaxGRESPerUser": "you already have as many GPUs as the cluster allows"}


def _job_now(job_id: str, s: dict) -> dict:
    """One Slurm job of a video (one GPU), for the phone: is it working or waiting, and on what."""
    if s["state"] == "PENDING":
        why = WAIT_WHY.get(s.get("reason") or "", "")
        return {"id": job_id, "state": "waiting", "doing": "Waiting for a GPU" + (f" - {why}" if why else ""),
                "tail": []}
    m = re.search(r"Step \d+/\d+: (.*)", s.get("last") or "")
    doing = m.group(1) if m else re.sub(r"^\[[\d:]+\]\s*", "", s.get("last") or "") or "starting up"
    return {"id": job_id, "state": "working", "doing": doing[:120],
            "tail": [l[:200] for l in (s.get("tail") or [])[-8:]]}


def _team_state(x: dict, states: dict):
    """One picture of a video that may be running as several Slurm jobs (one per GPU)."""
    ids = _ids(x)
    sts = [(j, states[j]) for j in ids if j in states]
    if not sts:
        return None
    running = [s for _, s in sts if s["active"] and s["state"] != "PENDING"]
    waiting = [(j, s) for j, s in sts if s["active"] and s["state"] == "PENDING"]
    ended = [s for _, s in sts if not s["active"]]
    out = {"jobs": len(ids), "running": len(running), "waiting_ids": [j for j, _ in waiting],
           "active": bool(running or waiting), "results": any(s["results"] for _, s in sts),
           "story": _stop(x) == "stills" and any(s.get("story") for _, s in sts),
           "reason": waiting[0][1].get("reason") if waiting else "", "eta": None, "p": 0.0, "d": ""}
    # The state that explains a video that stopped: time limit first (it gets sent again)
    out["state"] = next((s["state"] for s in ended if s["state"].startswith("TIMEOUT")),
                        ended[-1]["state"] if ended else (running or [w for _, w in waiting])[0]["state"])
    bad = [j for j, s in sts if not s["active"] and _bad_node(s)]
    out["bad_node"] = bool(bad)
    out["bad_ids"] = bad
    out["alive_ids"] = [j for j, s in sts if s["active"]]
    out["now"] = [_job_now(j, s) for j, s in sts if s["active"]]
    lasts = [s.get("last", "") for s in running + ended if s.get("last")]
    out["last"] = max(lasts, key=lambda l: l[:10]) if lasts else ""
    lines = [l for s in running for l in s.get("tail", [])]
    out["tail"] = sorted(lines, key=lambda l: l[:10]) if len(running) > 1 else lines
    prog = next((s["progress"] for _, s in sts if isinstance(s.get("progress"), dict)), None)
    if prog and prog.get("total"):
        out["p"] = max(0.0, min(1.0, float(prog.get("done") or 0) / float(prog["total"])))
        out["d"] = str(prog.get("text") or "")[:80] or "working"
        if running and prog.get("gpus"):     # GPUs really working (a job on a broken node is running but idle)
            out["running"] = max(1, min(len(running), int(prog["gpus"])))
        now = next((s.get("now") for _, s in sts if s.get("now")), None)
        if prog.get("eta") is not None and running:
            age = max(0, (now or prog.get("t") or 0) - (prog.get("t") or 0))
            left = max(0, float(prog["eta"]) - age)
            out["eta"] = time.time() + left + (0 if _stop(x) else
                                               FINISH_BASE + FINISH_PER_SCENE * int(x.get("scenes") or 0))
    else:
        out["p"], out["d"] = _progress(out["last"], x["scenes"])
    return out


def _watcher():
    """Checks every job on the cluster in one go, downloads finished ones, and
    finishes them on this PC one at a time."""
    misses = 0
    while True:
        with LOCK:
            items_ = _load()
        on_cluster = [x for x in items_ if x["state"] in ("queued", "running") and _ids(x)]
        if on_cluster:
            try:
                states = cluster.status_many([(j, x["folder"]) for x in on_cluster for j in _ids(x)])
                misses = 0
            except cluster.ClusterError as e:
                misses += 1
                states = {}
                if misses in (3, 20):
                    for x in on_cluster:
                        _update(x["id"], detail=f"Can't reach the cluster right now ({e}) - still trying")
            for x in on_cluster:
                st = _team_state(x, states)
                if not st:
                    continue
                if st["results"] or st["story"]:
                    if st["waiting_ids"]:        # GPUs that never got a turn: nothing left for them to do
                        cluster.cancel(st["waiting_ids"])
                elif st["active"]:
                    _top_up(x, st)
                    if not st["running"]:
                        why = f" ({st['reason']})" if st.get("reason") and st["reason"] != "None" else ""
                        _update(x["id"], state="queued", gpus_running=0, eta=None, gpu_jobs=st["now"],
                                detail=(f"Job {x['job_id']} is queued for a GPU{why}" if st["jobs"] == 1
                                        else f"{st['jobs']} jobs are queued, one per GPU{why}"))
                    else:
                        p, d = st["p"], st["d"]
                        extra = {} if x.get("running_since") else {"running_since": time.time()}
                        who = f"Job {x['job_id']}" if st["jobs"] == 1 else \
                            f"{st['running']} of {st['jobs']} GPUs working"
                        _update(x["id"], state="running", progress=p, detail=f"{who}: {d}",
                                gpus_running=st["running"], eta=st["eta"], gpu_jobs=st["now"],
                                cluster_tail=st.get("tail", [])[-12:], **extra)
                    continue
                if st["story"] and not st["results"]:
                    # Storyboard first: fetch the pictures and wait for you to look at them
                    _update(x["id"], state="downloading", progress=1.0, detail="Downloading the storyboard",
                            gpus_running=0, eta=None)
                    project_dir = os.path.join(_hooks["projects"], x["project_id"])
                    dest = os.path.join(server_pack.server_dir(project_dir), "studio_storyboard.zip")
                    try:
                        cluster.fetch(x["folder"], dest, "studio_storyboard.zip")
                        r = server_pack.import_storyboard(project_dir, dest)
                        n = int(x.get("rounds") or 0) + 1
                        bad = f" ({len(r['failed'])} scene(s) have a picture that failed)" if r["failed"] else ""
                        _update(x["id"], state="review", progress=1.0, rounds=n, review_since=time.time(),
                                detail=(f"Storyboard ready: {r['stills']} pictures{bad} - look at them and approve"
                                        if n == 1 else
                                        f"Storyboard updated: {r['new']} new picture(s){bad} - look and approve"))
                    except (cluster.ClusterError, ValueError) as e:
                        _update(x["id"], state="failed", error=str(e), detail="Downloading the storyboard failed")
                elif st["results"]:
                    _update(x["id"], state="downloading", progress=1.0, detail="Downloading the clips",
                            gpus_running=0, eta=None)
                    project_dir = os.path.join(_hooks["projects"], x["project_id"])
                    dest = os.path.join(server_pack.server_dir(project_dir), "studio_results.zip")
                    try:
                        cluster.fetch(x["folder"], dest)
                        r = server_pack.import_results(project_dir, dest, signature=x["signature"])
                        miss = f" (no clip for scene {', '.join(map(str, r['missing']))})" if r["missing"] else ""
                        got = f"{r.get('shots', r['imported'])} shots" + (f" + {r['sfx']} sound beds" if r.get("sfx") else "")
                        _update(x["id"], state="waiting", progress=0.0,
                                detail=f"{got} downloaded{miss} - waiting to finish here")
                    except (cluster.ClusterError, ValueError) as e:
                        _update(x["id"], state="failed", error=str(e), detail="Download failed")
                elif st["state"].startswith("TIMEOUT") and x.get("continues", 0) < MAX_CONTINUES:
                    # Out of cluster time (long videos in Best quality take days). Send it
                    # again: the new job skips everything already made and carries on.
                    n = x.get("continues", 0) + 1
                    _log(x["id"], f"[Cluster] Job {x['job_id']} used up its time limit - sending it again "
                                  f"to carry on ({n} of {MAX_CONTINUES})")
                    _update(x["id"], state="new", continues=n, running_since=None, error=None,
                            detail=f"Job {x['job_id']} ran out of cluster time - sending it again to carry on")
                    _wake.set()
                elif st.get("bad_node") and x.get("bad_nodes", 0) < MAX_BAD_NODES:
                    # It was given a node whose graphics card has dropped out. The job noted that node on
                    # the cluster; sending it again makes Slurm pick a different one.
                    n = x.get("bad_nodes", 0) + 1
                    _log(x["id"], f"[Cluster] Job {x['job_id']} landed on a node with no working GPU - "
                                  f"sending it again to a different node ({n} of {MAX_BAD_NODES})")
                    _update(x["id"], state="new", bad_nodes=n, running_since=None, error=None,
                            detail="The cluster gave it a node with a broken GPU - sending it to another one")
                    _wake.set()
                else:
                    tail = st.get("last") or st["state"]
                    _update(x["id"], state="failed", detail=f"Job {x['job_id']} ended ({st['state']}) without clips",
                            error=f"Last line on the cluster: {tail}")

        # Finish one video at a time on this PC
        jobs = _hooks.get("jobs", {})
        with LOCK:
            items_ = _load()
        fin = next((x for x in items_ if x["state"] == "finishing"), None)
        if _stopping.is_set():
            return
        if fin:
            job = jobs.get(fin.get("finish_job") or "")
            if job is None:                         # Studio was restarted mid-way
                _update(fin["id"], state="waiting", detail="Starting again")
            elif job.status != "running":
                if job.status == "done":
                    _update(fin["id"], state="done", progress=1.0, final=(job.result or {}).get("path"),
                            detail="Your video is ready")
                elif job.status == "cancelled":
                    _update(fin["id"], state="cancelled", detail="Cancelled")
                else:
                    _update(fin["id"], state="failed", error=job.error, detail="Finishing failed")
        else:
            nxt = next((x for x in items_ if x["state"] == "waiting"), None)
            if nxt and _hooks.get("finish"):
                try:
                    job = _hooks["finish"](nxt["project_id"], nxt["opts"])
                    _update(nxt["id"], state="finishing", finish_job=job.id, progress=0.0,
                            detail="Narration and final video on this PC")
                except Exception as e:  # noqa: BLE001 - shown to the user
                    _update(nxt["id"], state="failed", error=str(e), detail="Couldn't start finishing")
        busy = any(x["state"] in ("finishing", "downloading", "waiting") for x in items_)
        _poke.wait(5 if busy else 20)
        _poke.clear()


def stop():
    _stopping.set()


def start(projects_dir: str, finish, jobs: dict, cancel_job):
    """Called once when Studio starts."""
    _hooks.update(projects=projects_dir, finish=finish, jobs=jobs, cancel=cancel_job)
    # Anything that was mid-upload or mid-finish when Studio closed starts that step again
    with LOCK:
        items_ = _load()
        for it in items_:
            if it["state"] == "sending":
                it["state"], it["detail"] = "new", "Waiting to upload (again)"
            elif it["state"] in ("finishing", "downloading"):
                it["state"] = "waiting" if it["state"] == "finishing" else "running"
        _save(items_)
    for name, fn in (("sender", _sender), ("watcher", _watcher)):
        if name not in _threads or not _threads[name].is_alive():
            _threads[name] = threading.Thread(target=fn, daemon=True, name=f"cluster-{name}")
            _threads[name].start()
