"""
Several GPUs on one video.

Studio can send the same job to the cluster more than once (one Slurm job per GPU,
up to 10). Every copy runs the same runner in the same job folder, and this module
keeps them out of each other's way using small files on the shared disk:

  results/made/           what each finished file was made from (one small file per item)
  results/team/<run>/     for this run only:
      alive/<worker>      touched every 20 s while that worker lives
      claims/<item>/      "I'm making this" (a folder: creating one is all-or-nothing)
      failed/<item>       this item failed - don't keep retrying it
      steps/<item>        one per finished step, for the shared progress count
      times/<stage>__*    how long finished pieces took, for the time estimate
  results/progress.json   steps done, steps in all, seconds left, GPUs working

A worker that stops answering (node died, time limit) loses its claims after STALE
seconds and another worker takes them over. With one GPU all of this still runs;
every claim simply succeeds.
Only Python's standard library is used here.
"""
import os
import re
import json
import time
import uuid
import shutil
import threading

STALE = int(os.environ.get("STUDIO_STALE") or 150)     # seconds without a heartbeat before a worker counts as gone
MAX_GPUS = 10


def _safe(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.\-]", "_", str(key).replace("/", "__"))


def _write(path: str, text: str):
    tmp = f"{path}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


class Made:
    """What each finished file was made from, so a changed script or setting remakes just that item.
    One small file per item: several workers can write at once without losing each other's notes."""

    def __init__(self, results: str):
        self.dir = os.path.join(results, "made")
        if not os.path.isdir(self.dir):
            os.makedirs(self.dir, exist_ok=True)
            try:        # carry over what an earlier version of Studio remembered in one file
                with open(os.path.join(results, "made_from.json"), encoding="utf-8") as f:
                    old = json.load(f)
            except (OSError, ValueError):
                old = {}
            for k, v in (old.items() if isinstance(old, dict) else []):
                if not os.path.isfile(self._path(k)):
                    self.set(k, v)

    def _path(self, key: str) -> str:
        return os.path.join(self.dir, _safe(key) + ".json")

    def get(self, key: str):
        try:
            with open(self._path(key), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def set(self, key: str, value):
        _write(self._path(key), json.dumps(value))


class Team:
    def __init__(self, results: str, log=print):
        job = os.environ.get("SLURM_JOB_ID") or str(os.getpid())
        try:
            self.size = max(1, min(MAX_GPUS, int(os.environ.get("STUDIO_GPUS") or 1)))
        except ValueError:
            self.size = 1
        self.run = _safe(os.environ.get("STUDIO_RUN") or f"solo{job}")
        self.me = _safe(os.environ.get("STUDIO_WORKER_ID") or job)
        self.results = results
        self.dir = os.path.join(results, "team", self.run)
        self.log = log
        self.t0 = time.time()
        self._stop = threading.Event()
        self._seat = None
        for d in ("alive", "claims", "failed", "steps", "times"):
            os.makedirs(os.path.join(self.dir, d), exist_ok=True)

    # ---------------------------------------------------------------- life --

    def start(self) -> bool:
        """Join the team. False if all its places are taken (more GPUs started than were asked for)."""
        self._beat()
        threading.Thread(target=self._heart, daemon=True).start()
        for k in range(self.size):
            if self.claim(f"seat{k}"):
                self._seat = f"seat{k}"
                return True
        return False

    def _beat(self):
        try:
            _write(os.path.join(self.dir, "alive", self.me), str(time.time()))
        except OSError:
            pass

    def _heart(self):
        while not self._stop.wait(min(20, STALE / 4)):
            self._beat()

    def stop(self):
        self._stop.set()
        if self._seat:
            self.release(self._seat)
        try:
            os.remove(os.path.join(self.dir, "alive", self.me))
        except OSError:
            pass

    def _is_alive(self, who: str) -> bool:
        try:
            return time.time() - os.path.getmtime(os.path.join(self.dir, "alive", who)) < STALE
        except OSError:
            return False

    def workers(self) -> int:
        """GPUs working on this video right now."""
        try:
            return max(1, sum(1 for w in os.listdir(os.path.join(self.dir, "alive"))
                              if not w.endswith(".tmp") and self._is_alive(w)))
        except OSError:
            return 1

    # -------------------------------------------------------------- claims --

    def claim(self, key: str) -> bool:
        """True if this worker may make the item (nobody else alive is making it)."""
        d = os.path.join(self.dir, "claims", _safe(key))
        for _ in range(2):
            try:
                os.mkdir(d)
            except FileExistsError:
                try:
                    with open(os.path.join(d, "owner"), encoding="utf-8") as f:
                        owner = f.read().strip()
                except OSError:
                    owner = ""
                if owner == self.me:
                    return True
                try:
                    age = time.time() - os.path.getmtime(d)
                except OSError:
                    continue                                  # it was just released: try again
                if (owner and self._is_alive(owner)) or (not owner and age < 60):
                    return False
                # Its owner is gone: take it over. Renaming is all-or-nothing, so only one worker wins.
                try:
                    os.rename(d, f"{d}.gone.{uuid.uuid4().hex[:6]}")
                except OSError:
                    return False
                self.log(f"  (taking over '{key}' from a GPU that stopped)")
                continue
            except OSError:
                return False
            try:
                _write(os.path.join(d, "owner"), self.me)
            except OSError:
                pass
            return True
        return False

    def release(self, key: str):
        shutil.rmtree(os.path.join(self.dir, "claims", _safe(key)), ignore_errors=True)

    def wait_turn(self, key: str, what: str = ""):
        """Blocks until this worker holds the claim (used for the part only one GPU can do at a time)."""
        told = False
        while not self.claim(key):
            if not told and what:
                self.log(what)
                told = True
            time.sleep(5)

    # ------------------------------------------------------------ failures --

    def fail(self, key: str, scene=None):
        try:
            _write(os.path.join(self.dir, "failed", _safe(key)), json.dumps({"scene": scene}))
        except OSError:
            pass

    def is_failed(self, key: str) -> bool:
        return os.path.isfile(os.path.join(self.dir, "failed", _safe(key)))

    def failed_scenes(self) -> list:
        out = set()
        d = os.path.join(self.dir, "failed")
        for f in os.listdir(d):
            try:
                with open(os.path.join(d, f), encoding="utf-8") as fh:
                    s = json.load(fh).get("scene")
                if s is not None:
                    out.add(int(s))
            except (OSError, ValueError, TypeError):
                pass
        return sorted(out)

    # ------------------------------------------------------------ progress --

    def step(self, key: str) -> tuple:
        """Marks a step finished. (True if this worker was the first to mark it, steps finished so far)."""
        path = os.path.join(self.dir, "steps", _safe(key))
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(self.me)
            new = True
        except FileExistsError:
            new = False
        except OSError:
            new = True
        return new, self.done()

    def done(self) -> int:
        try:
            return len(os.listdir(os.path.join(self.dir, "steps")))
        except OSError:
            return 0

    def stepped(self, key: str) -> bool:
        return os.path.isfile(os.path.join(self.dir, "steps", _safe(key)))

    def timed(self, stage: str, seconds: float):
        try:
            _write(os.path.join(self.dir, "times", f"{_safe(stage)}__{uuid.uuid4().hex[:8]}"), f"{seconds:.1f}")
        except OSError:
            pass

    def average(self, stage: str, default: float) -> float:
        """Typical seconds for one piece of this stage: measured in this run if any are done, else the guess."""
        vals = []
        d = os.path.join(self.dir, "times")
        try:
            for f in os.listdir(d):
                if f.startswith(_safe(stage) + "__") and not f.endswith(".tmp"):
                    with open(os.path.join(d, f), encoding="utf-8") as fh:
                        vals.append(float(fh.read().strip() or 0))
        except (OSError, ValueError):
            pass
        vals = [v for v in vals if v > 0]
        return sum(vals) / len(vals) if vals else float(default)

    def report(self, total: int, left_seconds, text: str = ""):
        """Writes results/progress.json for Studio (and the phone)."""
        n = self.workers()
        data = {"done": min(self.done(), total), "total": total, "gpus": n, "asked": self.size,
                "eta": None if left_seconds is None else int(max(0, left_seconds) / n),
                "t": int(time.time()), "text": text[:120]}
        try:
            _write(os.path.join(self.results, "progress.json"), json.dumps(data))
        except OSError:
            pass
        return data


def nice_time(seconds) -> str:
    seconds = int(max(0, seconds or 0))
    if seconds < 90:
        return "about a minute"
    if seconds < 3600:
        return f"about {round(seconds / 60)} min"
    h, m = divmod(round(seconds / 60), 60)
    return f"about {h} h {m:02d} min"
