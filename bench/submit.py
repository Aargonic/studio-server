"""Sends a bench run's two jobs to the cluster.  python bench/submit.py <run> [picture GPUs] [motion GPUs]"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.chdir(ROOT)
import cluster

run = sys.argv[1]
gpus = {"stills": int(sys.argv[2]) if len(sys.argv) > 2 else 3, "motion": int(sys.argv[3]) if len(sys.argv) > 3 else 2}
rdir = os.path.join(HERE, "runs", run)
info = json.load(open(os.path.join(rdir, "run.json"), encoding="utf-8"))
jobs = {}
for k, folder in info["folders"].items():
    ids = cluster.submit_jobs(os.path.join(rdir, folder + ".zip"), folder, "bigbatch", on_line=print, gpus=gpus[k])
    jobs[k] = {"folder": folder, "jobs": ids, "run": cluster.RUNS.get(folder)}
    print(k, "->", ids)
json.dump(jobs, open(os.path.join(rdir, "submitted.json"), "w"), indent=1)
