"""
Send a Studio server job straight to the Slurm cluster - no WinSCP or PuTTY.

Uses Windows' own SSH tools (ssh.exe / scp.exe / ssh-keygen.exe, part of
Windows 10/11), so nothing extra is installed and Studio never sees or
stores your password:

  connect   Studio makes a key for this PC (cluster\\id_ed25519) and opens an
            SSH window once; you type your cluster password there and the
            key is added to ~/.ssh/authorized_keys on the cluster.
  submit    uploads the job zip to ~/studio_jobs, unzips it, fetches any
            missing models (login node), then  sbatch --parsable  it
  status    squeue / sacct, plus the last lines of the job's log
  fetch     downloads studio_results.zip when the job is done
  cancel    scancel

Settings live in cluster\\cluster.json (host, user, partition).
"""
import os
import re
import json
import time
import shutil
import subprocess

ROOT = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(ROOT, "cluster")
CONFIG = os.path.join(DIR, "cluster.json")
KEY = os.path.join(DIR, "id_ed25519")
KNOWN = os.path.join(DIR, "known_hosts")
REMOTE_BASE = "studio_jobs"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if os.name == "nt" else 0

PARTITIONS = [  # from the cluster's own sbatch notes
    {"key": "bigbatch", "label": "bigbatch · 24 GB GPU"},
    {"key": "biggpu", "label": "biggpu · 2x 48 GB (no ComfyUI installed yet)"},
    {"key": "batch", "label": "batch · 12 GB GPU (Wan 2.1 only)"},
]
DEFAULTS = {"host": "", "user": "", "port": 22, "partition": "bigbatch"}


class ClusterError(Exception):
    pass


# ----------------------------------------------------------------- settings --

def load_config() -> dict:
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return dict(DEFAULTS, **json.load(f))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_config(**changes) -> dict:
    cfg = load_config()
    before = (cfg.get("host"), cfg.get("user"), cfg.get("port"))
    for k, v in changes.items():
        if k in DEFAULTS and v is not None:
            cfg[k] = int(v) if k == "port" else str(v).strip()
    if (cfg.get("host"), cfg.get("user"), cfg.get("port")) != before:
        cfg["verified"] = False          # a different login has to be tested again
    if not re.fullmatch(r"[A-Za-z0-9.\-]*", cfg["host"]):
        raise ClusterError("That doesn't look like a server address.")
    if not re.fullmatch(r"[A-Za-z0-9._\-]*", cfg["user"]):
        raise ClusterError("That doesn't look like a user name.")
    if cfg["partition"] not in {p["key"] for p in PARTITIONS} and \
            not re.fullmatch(r"[A-Za-z0-9_\-]+", cfg["partition"]):
        raise ClusterError("Unknown partition.")
    os.makedirs(DIR, exist_ok=True)
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    return cfg


def _tool(name: str) -> str:
    exe = name + (".exe" if os.name == "nt" else "")
    found = shutil.which(exe)
    if not found and os.name == "nt":
        cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "OpenSSH", exe)
        found = cand if os.path.isfile(cand) else None
    if not found:
        raise ClusterError("Windows' SSH tools aren't installed. Open Settings > System > Optional "
                           "features > Add a feature, add 'OpenSSH Client', then try again.")
    return found


def state() -> dict:
    cfg = load_config()
    return dict(cfg, has_key=os.path.isfile(KEY), connected=bool(cfg.get("verified")) and os.path.isfile(KEY),
                partitions=PARTITIONS, fake=bool(os.environ.get("STUDIO_FAKE_CLUSTER")))


# ---------------------------------------------------------------- transport --

class Transport:
    """Real cluster over ssh.exe/scp.exe with this PC's key (never a password)."""

    def __init__(self, cfg: dict):
        if not cfg.get("host") or not cfg.get("user"):
            raise ClusterError("Fill in the cluster address and your user name first.")
        if not os.path.isfile(KEY):
            raise ClusterError("Connect this PC to the cluster first (Connect button).")
        self.cfg = cfg
        self.target = f"{cfg['user']}@{cfg['host']}"

    def _opts(self, port_flag="-p"):
        return ["-i", KEY, port_flag, str(self.cfg.get("port") or 22),
                "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                "-o", f"UserKnownHostsFile={KNOWN}", "-o", "StrictHostKeyChecking=accept-new",
                "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30"]

    def run(self, script: str, on_line=None, timeout: int = 120) -> tuple:
        """Run a bash script on the cluster (sent on stdin, so no quoting trouble)."""
        cmd = [_tool("ssh"), *self._opts(), self.target, "bash -s"]
        return _run(cmd, script, on_line, timeout)

    def put(self, local: str, remote: str, timeout: int = 3600):
        code, out = _run([_tool("scp"), *self._opts("-P"), local, f"{self.target}:{remote}"],
                         None, None, timeout)
        if code != 0:
            raise ClusterError("Upload failed: " + _last(out))

    def get(self, remote: str, local: str, timeout: int = 3600):
        code, out = _run([_tool("scp"), *self._opts("-P"), f"{self.target}:{remote}", local],
                         None, None, timeout)
        if code != 0:
            raise ClusterError("Download failed: " + _last(out))


class FakeTransport:
    """Stand-in cluster for testing: STUDIO_FAKE_CLUSTER=<folder used as $HOME>."""

    def __init__(self, cfg: dict):
        self.home = os.environ["STUDIO_FAKE_CLUSTER"]
        self.cfg = cfg

    def _path(self, remote):
        return os.path.join(self.home, remote[2:] if remote.startswith("~/") else remote)

    def run(self, script, on_line=None, timeout=120):
        env = dict(os.environ, HOME=self.home)
        env["PATH"] = os.path.join(self.home, "bin") + os.pathsep + env.get("PATH", "")
        return _run(["bash", "-s"], script, on_line, timeout, env=env, cwd=self.home)

    def put(self, local, remote, timeout=3600):
        shutil.copy2(local, self._path(remote))

    def get(self, remote, local, timeout=3600):
        if not os.path.isfile(self._path(remote)):
            raise ClusterError("Download failed: no such file")
        shutil.copy2(self._path(remote), local)


def transport(cfg: dict = None):
    cfg = cfg or load_config()
    return FakeTransport(cfg) if os.environ.get("STUDIO_FAKE_CLUSTER") else Transport(cfg)


def _run(cmd, stdin_text, on_line, timeout, env=None, cwd=None) -> tuple:
    # Binary pipes: in text mode Windows turns every "\n" sent to the cluster
    # into "\r\n", and bash on the cluster then chokes on the stray "\r".
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, creationflags=NO_WINDOW, env=env, cwd=cwd)
    except OSError as e:
        raise ClusterError(f"Couldn't start {os.path.basename(cmd[0])}: {e}")
    if stdin_text is not None:
        try:
            proc.stdin.write(stdin_text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8"))
        except OSError:
            pass
    try:
        proc.stdin.close()
    except OSError:
        pass
    lines, t0 = [], time.time()
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        lines.append(line)
        if on_line:
            on_line(line)
        if time.time() - t0 > timeout:
            proc.kill()
            raise ClusterError("The cluster took too long to answer.")
    proc.wait()
    return proc.returncode, "\n".join(lines)


def _last(out: str) -> str:
    lines = [l for l in out.splitlines() if l.strip()]
    msg = lines[-1] if lines else "no answer"
    if "Permission denied" in out:
        msg = "the cluster didn't accept this PC's key - press Connect and type your password again."
    elif "Could not resolve" in out or "timed out" in out.lower() or "Connection refused" in out:
        msg = "can't reach the cluster - check the address, and that you're on the right network/VPN."
    return msg


# ------------------------------------------------------------------ connect --

def open_connect_window() -> dict:
    """Make this PC's key (once) and open an SSH window where the user types
    their cluster password, which installs the key on the cluster."""
    cfg = load_config()
    if not cfg.get("host") or not cfg.get("user"):
        raise ClusterError("Fill in the cluster address and your user name first.")
    os.makedirs(DIR, exist_ok=True)
    if os.environ.get("STUDIO_FAKE_CLUSTER"):
        with open(KEY, "w") as f:
            f.write("fake key")
        return {"opened": False}
    if not os.path.isfile(KEY):
        code, out = _run([_tool("ssh-keygen"), "-t", "ed25519", "-N", "", "-C", "studio",
                          "-f", KEY, "-q"], None, None, 60)
        if code != 0 or not os.path.isfile(KEY + ".pub"):
            raise ClusterError("Couldn't make a key for this PC: " + _last(out))
    port = str(cfg.get("port") or 22)
    bat = os.path.join(DIR, "connect_once.bat")
    lines = [
        "@echo off",
        "title Connect Studio to the cluster",
        "echo.",
        f"echo Connecting to {cfg['user']}@{cfg['host']} ...",
        "echo Type your cluster password when asked (nothing shows while you type), then press Enter.",
        "echo.",
        # No quotes inside the remote command, so cmd.exe can't misread it
        f'type "{KEY}.pub" | "{_tool("ssh")}" -p {port} -o UserKnownHostsFile="{KNOWN}" '
        f'-o StrictHostKeyChecking=accept-new {cfg["user"]}@{cfg["host"]} '
        '"umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys; echo; echo Done - Studio can now reach the cluster."',
        "echo.",
        "echo You can close this window and press Test in Studio.",
        "pause",
    ]
    with open(bat, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(lines) + "\n")
    subprocess.Popen(["cmd", "/c", bat], creationflags=NEW_CONSOLE)
    return {"opened": True}


def test() -> dict:
    cfg = load_config()
    t = transport(cfg)
    code, out = t.run("echo STUDIO_OK; echo H:$(hostname); command -v sbatch >/dev/null && echo HAS_SBATCH; "
                      "sinfo -h -o 'P:%P' 2>/dev/null | head -30", timeout=60)
    if "STUDIO_OK" not in out:
        raise ClusterError("Can't log in with this PC's key: " + _last(out))
    lines = out.splitlines()
    host = next((l[2:] for l in lines if l.startswith("H:")), "")
    parts = sorted({l[2:].rstrip("*") for l in lines if l.startswith("P:")})
    cfg["verified"] = True
    os.makedirs(DIR, exist_ok=True)
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    return {"ok": True, "host": host, "sbatch": "HAS_SBATCH" in lines, "partitions": parts}


# ------------------------------------------------------------------ nodes --

_nodes = {"at": 0.0, "data": None}


def nodes(max_age: float = 60) -> dict:
    """How busy each GPU group (partition) is, and how many jobs one person may run there at once:
    {partition: {free, busy, out, total, limit (None = no limit known), mine, mine_waiting}}.
    One SSH call, remembered for max_age seconds."""
    if _nodes["data"] is not None and time.time() - _nodes["at"] < max_age:
        return _nodes["data"]
    script = """sinfo -h -o 'N|%R|%t|%D' 2>/dev/null
for p in $(sinfo -h -o '%R' 2>/dev/null | sort -u); do
  qos=$(scontrol show partition "$p" 2>/dev/null | tr ' ' '\n' | sed -n 's/^QoS=//p' | head -1)
  echo "L|$p|$(sacctmgr -n -P show qos "$qos" format=maxjobspu 2>/dev/null | head -1)"
done
squeue -h -u "$USER" -o 'J|%P|%T' 2>/dev/null
echo STUDIO_NODES_OK
"""
    code, out = transport().run(script, timeout=90)
    if "STUDIO_NODES_OK" not in out:
        raise ClusterError("Couldn't ask the cluster how busy it is: " + _last(out))
    data = {}

    def row(p):
        return data.setdefault(p, {"free": 0, "busy": 0, "out": 0, "total": 0, "limit": None,
                                   "mine": 0, "mine_waiting": 0})
    for line in out.splitlines():
        parts = line.strip().split("|")
        if parts[0] == "N" and len(parts) == 4 and parts[3].isdigit():
            state, n = parts[2].rstrip("*~#$@+").lower(), int(parts[3])
            r = row(parts[1])
            # idle = free now; allocated/mixed/finishing = someone's job is on it; anything else is out of order
            kind = "free" if state == "idle" else \
                "busy" if state in ("alloc", "allocated", "mix", "mixed", "comp", "completing") else "out"
            r[kind] += n
            r["total"] += n
        elif parts[0] == "L" and len(parts) == 3:
            row(parts[1])["limit"] = int(parts[2]) if parts[2].isdigit() and int(parts[2]) > 0 else None
        elif parts[0] == "J" and len(parts) == 3:
            row(parts[1])["mine_waiting" if parts[2].upper() == "PENDING" else "mine"] += 1
    _nodes.update(at=time.time(), data=data)
    return data


# ------------------------------------------------------------------- jobs --

def remote_folder(folder: str) -> str:
    return f"{REMOTE_BASE}/{folder}"


MAX_GPUS = 10
RUNS = {}       # job folder -> the run name its latest jobs share (STUDIO_RUN), for adding GPUs later
# Nodes where a Studio job found no working GPU (or no ComfyUI) in the last day: ask Slurm to leave them out
_EXCLUDE = """bad=$(awk -v now="$(date +%s)" 'now - $1 < 86400 && $2 ~ /^[A-Za-z0-9_-]+$/ {print $2}' ../bad_nodes.txt 2>/dev/null | sort -u | paste -sd, -)
ex=""
if [ -n "$bad" ]; then
  ex="--exclude=$bad"
  echo "[Cluster] Leaving out node(s) that can't run it: $bad"
fi
"""


def submit(zip_path: str, folder: str, partition: str, on_line=None) -> str:
    """Upload, unzip, fetch missing models, sbatch on one GPU. Returns the Slurm job id."""
    return submit_jobs(zip_path, folder, partition, on_line, 1)[0]


def _stop_export(stop: str) -> str:
    """The sbatch --export part that makes a job stop early ("stills" = storyboard first)."""
    if stop not in ("", "stills"):
        raise ClusterError("Bad stop point.")
    return f",STUDIO_STOP={stop}" if stop else ""


def submit_jobs(zip_path: str, folder: str, partition: str, on_line=None, gpus: int = 1, stop: str = "") -> list:
    """Upload, unzip, fetch missing models, then sbatch once per GPU (the copies share the job folder and
    split the work - server_files/studio_team.py). Returns the Slurm job ids; fewer than asked if the
    cluster doesn't let one person run that many at once. stop="stills": only the plan and the stills
    are made (storyboard first), packed as studio_storyboard.zip."""
    gpus = max(1, min(MAX_GPUS, int(gpus or 1)))
    stop_x = _stop_export(stop or "")
    t = transport()
    if not re.fullmatch(r"[A-Za-z0-9_\-.]+", folder) or not re.fullmatch(r"[A-Za-z0-9_\-]+", partition):
        raise ClusterError("Bad job name or partition.")
    code, out = t.run(f"mkdir -p ~/{REMOTE_BASE} && echo OK", timeout=60)
    if "OK" not in out:
        raise ClusterError("Couldn't reach the cluster: " + _last(out))
    if on_line:
        on_line(f"[Cluster] Uploading {os.path.basename(zip_path)}")
    t.put(zip_path, f"{REMOTE_BASE}/{folder}.zip")   # relative = inside the home folder
    script = f"""fail() {{ echo "STUDIO_FAIL: $1"; exit 1; }}
cd ~/{REMOTE_BASE} || fail "no ~/{REMOTE_BASE} folder"
[ -f {folder}.zip ] || fail "the upload didn't arrive ({folder}.zip missing)"
python3 -m zipfile -e {folder}.zip . || fail "couldn't unzip {folder}.zip"
cd {folder} || fail "unzipped folder {folder} missing"
rm -f studio_results.zip studio_storyboard.zip results/progress.json
echo "[Cluster] Checking the model files (downloads any that are missing - can take a while the first time)"
# The download runs on the cluster by itself (setsid), so closing Studio or losing
# the connection doesn't stop it; pressing go again just follows it.
if [ -f download.pid ] && kill -0 "$(cat download.pid)" 2>/dev/null; then
  echo "[Cluster] A model download for this video is already running - following it"
else
  rm -f download.log
  setsid bash -c 'bash download_models.sh > download.log 2>&1; echo "STUDIO_DL_EXIT=$?" >> download.log' \
    < /dev/null > /dev/null 2>&1 &
  echo $! > download.pid
  sleep 1
fi
tail -n +1 -f download.log --pid="$(cat download.pid)" 2>/dev/null
grep -q "STUDIO_DL_EXIT=0" download.log || fail "some model files couldn't be downloaded (see above) - press go again to resume"
want={gpus}
jobs=$want
# How many jobs one person may run at once on this partition (asking for more would only leave them waiting)
qos=$(scontrol show partition {partition} 2>/dev/null | tr ' ' '\n' | sed -n 's/^QoS=//p' | head -1)
lim=$(sacctmgr -n -P show qos "$qos" format=maxjobspu 2>/dev/null | head -1)
if [[ "$lim" =~ ^[0-9]+$ ]] && (( lim > 0 && jobs > lim )); then
  echo "[Cluster] This cluster lets one person run $lim job(s) at once on {partition}: using $lim GPU job(s) instead of $want"
  jobs=$lim
fi
{_EXCLUDE}echo "[Cluster] Submitting to partition {partition} ($jobs GPU job(s))"
run="r$(date +%s)"
echo "STUDIO_RUN=$run"
n=0
for k in $(seq 1 $jobs); do
  jid=$(sbatch --parsable --partition={partition} $ex --export=ALL,STUDIO_GPUS=$want,STUDIO_RUN=$run{stop_x} studio_job.sbatch) || break
  echo "STUDIO_JOB=${{jid%%;*}}"
  n=$((n + 1))
done
[ "$n" -ge 1 ] || fail "sbatch refused the job"
"""
    code, out = t.run(script, on_line=on_line, timeout=6 * 3600)
    ids = re.findall(r"STUDIO_JOB=(\d+)", out)
    if code != 0 or not ids:
        why = re.search(r"STUDIO_FAIL: (.*)", out)
        raise ClusterError("Submitting the job failed: " + (why.group(1) if why else _last(out)))
    m = re.search(r"STUDIO_RUN=(r\d+)", out)
    RUNS[folder] = m.group(1) if m else None
    return ids


def submit_more(folder: str, partition: str, count: int, gpus: int, run: str, stop: str = "") -> list:
    """Adds GPU jobs to a video that is already running (same job folder, same run name, so they join the
    others) - used to replace jobs that landed on a node that couldn't work. Returns the new job ids."""
    count, gpus = max(1, min(MAX_GPUS, int(count))), max(1, min(MAX_GPUS, int(gpus)))
    if not re.fullmatch(r"[A-Za-z0-9_\-.]+", folder) or not re.fullmatch(r"[A-Za-z0-9_\-]+", partition) \
            or not re.fullmatch(r"r\d+", str(run or "")):
        raise ClusterError("Bad job name, partition or run.")
    stop_x = _stop_export(stop or "")
    script = f"""cd ~/{REMOTE_BASE}/{folder} || exit 1
{_EXCLUDE}for k in $(seq 1 {count}); do
  jid=$(sbatch --parsable --partition={partition} $ex --export=ALL,STUDIO_GPUS={gpus},STUDIO_RUN={run}{stop_x} studio_job.sbatch) || break
  echo "STUDIO_JOB=${{jid%%;*}}"
done
"""
    code, out = transport().run(script, timeout=120)
    return re.findall(r"STUDIO_JOB=(\d+)", out)


def status(job_id: str, folder: str) -> dict:
    """{'state': PENDING/RUNNING/COMPLETED/FAILED/..., 'log': [...], 'results': bool}"""
    if not re.fullmatch(r"\d+", str(job_id)):
        raise ClusterError("Bad job id.")
    t = transport()
    script = f"""cd ~/{REMOTE_BASE}/{folder} 2>/dev/null || exit 0
echo "Q=$(squeue -h -j {job_id} -o %T 2>/dev/null | head -1)"
echo "A=$(sacct -n -X -P -j {job_id} -o State 2>/dev/null | head -1)"
[ -f studio_results.zip ] && echo "R=yes"
echo "---"
tail -n 12 studio_job_{job_id}.out 2>/dev/null
"""
    code, out = t.run(script, timeout=90)
    if "Q=" not in out:
        raise ClusterError("Couldn't check the job: " + _last(out))
    head, _, log = out.partition("---")
    q = re.search(r"^Q=(.*)$", head, re.M).group(1).strip()
    a = (re.search(r"^A=(.*)$", head, re.M) or [None, ""])[1].strip()
    st = q or (a.split()[0] if a else "") or "FINISHED"
    return {"state": st.upper(), "active": bool(q), "results": "R=yes" in head,
            "log": [l for l in log.splitlines() if l.strip()]}


def status_many(jobs: list) -> dict:
    """Every queued Studio job in one SSH call: {job_id: {state, active, reason, results, story (the
    storyboard is packed), last, tail,
    progress (the job folder's results/progress.json, or None), now (the cluster's clock)}}."""
    jobs = [(str(j), f) for j, f in jobs if re.fullmatch(r"\d+", str(j)) and re.fullmatch(r"[A-Za-z0-9_\-.]+", f)]
    if not jobs:
        return {}
    lines = ['echo "NOW|$(date +%s)"']
    for j, f in jobs:
        d = f"~/{REMOTE_BASE}/{f}"
        lines.append(f'echo "PROG|{j}|$(tr -d "\\n" < {d}/results/progress.json 2>/dev/null)"')
        lines.append(
            f'q=$(squeue -h -j {j} -o "%T;%r" 2>/dev/null | head -1); '
            f'a=$(sacct -n -X -P -j {j} -o State 2>/dev/null | head -1); '
            f'r=no; [ -f {d}/studio_storyboard.zip ] && r=story; [ -f {d}/studio_results.zip ] && r=yes; '
            f'l=$(grep -E "Step [0-9]+/[0-9]+|Scene [0-9]+ \\(|Done in|ERROR|FAILED" {d}/studio_job_{j}.out 2>/dev/null | tail -1); '
            f'echo "JOB|{j}|$q|$a|$r|$l"; '
            f'tail -n 12 {d}/studio_job_{j}.out 2>/dev/null | sed "s/^/TAIL|{j}|/"')
    code, out = transport().run("\n".join(lines) + "\n", timeout=120)
    res = {}
    tails = {}
    progress = {}
    now = None
    for line in out.splitlines():
        if line.startswith("NOW|"):
            now = int(line[4:]) if line[4:].strip().isdigit() else None
        elif line.startswith("PROG|"):
            _, j, rest = line.split("|", 2)
            try:
                progress[j] = json.loads(rest) if rest.strip() else None
            except ValueError:
                progress[j] = None
    for line in out.splitlines():
        if line.startswith("TAIL|"):
            _, j, rest = line.split("|", 2)
            tails.setdefault(j, []).append(rest)
    for line in out.splitlines():
        if not line.startswith("JOB|"):
            continue
        parts = line.split("|", 5)
        while len(parts) < 6:
            parts.append("")
        _, j, q, acct, results, last = parts
        qstate, _, reason = q.strip().partition(";")
        st = qstate or (acct.split()[0] if acct.strip() else "FINISHED")
        res[j] = {"state": st.upper(), "active": bool(qstate), "reason": reason.strip(),
                  "results": results.strip() == "yes", "story": results.strip() == "story",
                  "last": last.strip(), "tail": tails.get(j, []),
                  "progress": progress.get(j), "now": now}
    if not res and code != 0:
        raise ClusterError(_last(out))
    return res


def fetch(folder: str, dest: str, name: str = "studio_results.zip"):
    if name not in ("studio_results.zip", "studio_storyboard.zip"):
        raise ClusterError("Bad file name.")
    transport().get(f"{REMOTE_BASE}/{folder}/{name}", dest)


def cancel(job_id):
    """Cancels one job id, or a list of them (a video on several GPUs)."""
    ids = [str(j) for j in (job_id if isinstance(job_id, (list, tuple)) else [job_id])
           if re.fullmatch(r"\d+", str(j))]
    if ids:
        try:
            transport().run(f"scancel {' '.join(ids)}", timeout=60)
        except ClusterError:
            pass
