"""Builds the two cluster jobs of the style and steady tests (server_files/style_bench.py runs them).

  bench_stills  every style x the 12 fixed shots (shots.json) x 3 tries, then Qwen's blind style pick of each
  bench_motion  the 2 "animate" shots of every style (steady loop, like Best), and the steady test: 20 real
                shots from past videos, each animated again with the camera held still ("lock") and held still
                ending on its first picture ("loop"). Their old clips (the AI moved the camera) are the third way.

Run:  python bench/make_jobs.py            -> bench/runs/<run>/ with both zips and tasks.json for each
"""
import glob, hashlib, json, os, random, subprocess, sys, time, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "server_files"))
import styles
import server_pack
import studio_quality as Q

TRIES = 3
STEADY_PROJECTS = ["Solar_script_20261101-134103", "Solar_script_20261109-174529", "Solar_script_20261111-185931"]
STEADY_SHOTS = 20


def style_text(key):
    return styles.STYLES[key][2]


def still_prompt(image, key):
    st = style_text(key)
    return f"{image.strip()} {('Style: ' + st) if st else ''}".strip()      # exactly as studio_quality.py


def still_seed(prompt, t):
    hs = Q._h(prompt, False, Q.M["img_unet"])
    return hs, (Q._seed("img", hs) if t == 0 else Q._seed("img", hs, "take", t))


def clip_seed(hs, motion_text, steady):
    hv = Q._h(hs, motion_text, False, Q.M["i2v_high"], "steady", steady) if steady else \
        Q._h(hs, motion_text, False, Q.M["i2v_high"])
    return Q._seed("vid", hv)


def thumb(path, ss=None):
    args = ["ffmpeg", "-v", "error"] + (["-ss", str(ss)] if ss is not None else []) + \
           ["-i", path, "-frames:v", "1", "-vf", "scale=96:54,format=gray", "-f", "rawvideo", "-"]
    import numpy as np
    return np.frombuffer(subprocess.run(args, capture_output=True).stdout, np.uint8).astype(float)


def pick_steady_shots():
    """20 AI shots from past videos whose clip really starts from the still we have (not redrawn later)."""
    cands = []
    for p in STEADY_PROJECTS:
        pdir = os.path.join(ROOT, "projects", p)
        for m in sorted(glob.glob(os.path.join(pdir, "media", "scene_*_s*.mp4"))):
            stem = os.path.basename(m)[:-4]
            i, j = int(stem[6:9]), int(stem.split("_s")[1])
            still = os.path.join(pdir, "server", "stills", stem + ".png")
            try:
                with open(os.path.join(pdir, "server", "plan", f"scene_{i:03d}.json"), encoding="utf-8") as f:
                    shot = json.load(f)["shots"][j]
            except (OSError, ValueError, IndexError, KeyError):
                continue
            if os.path.isfile(still) and str(shot.get("kind") or "ai") == "ai" and shot.get("image"):
                cands.append({"project": p, "stem": stem, "still": still, "clip": m, "shot": shot})
    rng = random.Random(1119)
    rng.shuffle(cands)
    chosen, per = [], {}
    for c in cands:
        if len(chosen) == STEADY_SHOTS:
            break
        if per.get(c["project"], 0) >= 7:
            continue
        a, b = thumb(c["still"]), thumb(c["clip"], 0)
        if a.size != b.size or abs(a - b).mean() > 12:      # the clip doesn't start from this still
            continue
        per[c["project"]] = per.get(c["project"], 0) + 1
        chosen.append(c)
    return chosen


def write_zip(path, folder, settings, models, inputs=()):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{folder}/settings.json", json.dumps(settings, indent=1, ensure_ascii=False))
        z.writestr(f"{folder}/download_models.sh", server_pack._download_script(list(dict.fromkeys(models))))
        for fname in ("studio_server_run.py", "studio_quality.py", "studio_team.py", "style_bench.py",
                      "run_server.sh", "studio_job.sbatch"):
            with open(os.path.join(ROOT, "server_files", fname), encoding="utf-8") as f:
                z.writestr(f"{folder}/{fname}", f.read().replace("\r\n", "\n"))
        with open(os.path.join(ROOT, "enhance.py"), encoding="utf-8") as f:
            z.writestr(f"{folder}/enhance.py", f.read().replace("\r\n", "\n"))
        for name, src in inputs:
            z.write(src, f"{folder}/inputs/{name}")


def main():
    run = time.strftime("%Y%m%d-%H%M")
    out = os.path.join(HERE, "runs", run)
    os.makedirs(out)
    shots = json.load(open(os.path.join(HERE, "shots.json"), encoding="utf-8"))
    keys = [s["key"] for s in styles.styles_for_ui()]
    animate = shots["animate"]

    # --- pictures: the shots that get animated first (the motion job waits for them), then the rest
    order = sorted(((t, s["id"] not in animate, s["id"], k) for t in range(TRIES) for s in shots["shots"] for k in keys))
    by_id = {s["id"]: s for s in shots["shots"]}
    stills, judges, record = [], [], []
    labels = [styles.STYLES[k][0] for k in keys]
    rng = random.Random(7)
    for t, _, sid, k in order:
        prompt = still_prompt(by_id[sid]["image"], k)
        hs, seed = still_seed(prompt, t)
        tid = f"{k}/{sid}/{t}"
        stills.append({"id": tid, "kind": "still", "prompt": prompt, "seed": seed})
        record.append({"id": tid, "style": k, "shot": sid, "try": t, "prompt": prompt, "seed": seed})
        menu = labels[:]
        rng.shuffle(menu)           # a different order every time, so the list order can't steer the answer
        judges.append({"id": tid, "kind": "judge", "image": tid, "seed": 1,
                       "system": "You are an art historian and animation art director. You name the visual style "
                                 "of a picture from a list. Answer with the number only.",
                       "question": "Which ONE of these styles is this picture made in?\n" +
                                   "\n".join(f"{n + 1}. {lab}" for n, lab in enumerate(menu)) +
                                   "\nAnswer with the number only.",
                       "menu": menu})
    stills_settings = {"mode": "bench", "project": f"bench_stills_{run}", "tasks": stills + judges,
                       "enhance": False}
    models = [Q.M[k] for k in ("llm", "img_unet", "img_clip", "img_vae", "i2v_high", "i2v_low", "wan_clip", "wan_vae")]
    f_stills = f"bench_stills_{run}"
    write_zip(os.path.join(out, f"studio_{f_stills}.zip"), f"studio_{f_stills}", stills_settings, models)

    # --- motion: style clips (from try 0 of the pictures job) and the steady test
    clips, steady_rec = [], []
    for sid in animate:
        for k in keys:
            prompt = still_prompt(by_id[sid]["image"], k)
            hs, _ = still_seed(prompt, 0)
            image_text = prompt[-400:] if style_text(k) else prompt[:400]    # keeps the style words in
            motion = f"{Q.STEADY_CAMERA} Only this moves, gently: {Q.steady_motion(by_id[sid]['motion'])}. " \
                     f"{image_text}".strip()
            clips.append({"id": f"style/{k}/{sid}", "kind": "clip", "steady": "loop", "motion": by_id[sid]["motion"],
                          "image_text": image_text, "seed": clip_seed(hs, motion, "loop"),
                          "image": f"input:~/studio_jobs/studio_{f_stills}/results/stills/{k}/{sid}/0.png"})
    inputs = []
    for n, c in enumerate(pick_steady_shots()):
        name = f"{n:02d}_{c['project'][-15:]}_{c['stem']}.png"
        inputs.append((name, c["still"]))
        with open(c["still"], "rb") as f:
            hs = hashlib.sha1(f.read()).hexdigest()[:16]
        for mode in ("lock", "loop"):
            motion = f"{Q.STEADY_CAMERA} Only this moves, gently: {Q.steady_motion(c['shot'].get('motion'))}. " \
                     f"{c['shot']['image'][:400]}".strip()
            clips.append({"id": f"steady/{n:02d}/{mode}", "kind": "clip", "steady": mode,
                          "motion": c["shot"].get("motion", ""), "image_text": c["shot"]["image"][:400],
                          "seed": clip_seed(hs, motion, mode), "image": "input:" + name})
        steady_rec.append({"n": n, "project": c["project"], "stem": c["stem"], "input": name,
                           "motion": c["shot"].get("motion", ""), "old_clip": c["clip"]})
    # steady pairs first (lock+loop of the same shot together), style clips as their pictures arrive
    clips.sort(key=lambda c: 0 if c["id"].startswith("steady/") else 1)
    motion_settings = {"mode": "bench", "project": f"bench_motion_{run}", "tasks": clips, "enhance": True}
    models_m = models + ["seedvr2_7b_fp16.safetensors", "seedvr2_ema_vae_fp16.safetensors", "film_net_fp16.safetensors"]
    f_motion = f"bench_motion_{run}"
    write_zip(os.path.join(out, f"studio_{f_motion}.zip"), f"studio_{f_motion}", motion_settings, models_m, inputs)

    json.dump({"run": run, "folders": {"stills": f"studio_{f_stills}", "motion": f"studio_{f_motion}"},
               "stills": record, "judges": [{"id": j["id"], "menu": j["menu"]} for j in judges],
               "clips": [{k: v for k, v in c.items()} for c in clips], "steady": steady_rec},
              open(os.path.join(out, "run.json"), "w", encoding="utf-8"), indent=1)
    print(out)
    print(f"{len(stills)} pictures, {len(judges)} judgements, {len(clips)} clips "
          f"({sum(c['id'].startswith('steady/') for c in clips)} steady test), steady shots: {len(steady_rec)}")


if __name__ == "__main__":
    main()
