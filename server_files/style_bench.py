"""
Benchmark runner (settings.json "mode": "bench"): makes an exact list of pictures, clips and judgements with the
same models and graphs as "Best quality" (studio_quality.py), but from fixed prompts and fixed seeds, so a test
changes only one thing at a time. Used for the style test and the steady-shot test (bench/ on the PC).

settings["tasks"] is a list, worked through in order (so each big model is loaded once per stretch):
  {"id": "s/cartoon/03/1", "kind": "still", "prompt": "...", "seed": 123}
      -> results/stills/<id>.png
  {"id": "c/cartoon/03", "kind": "clip", "image": "<still id>" | "input:<file in inputs/>", "motion": "...",
   "seed": 123, "steady": "" | "lock" | "loop"}
      -> results/raw/<id>.mp4, then (if settings["enhance"]) results/final/<id>.mp4 (SeedVR2 [+ FILM], as Best)
  {"id": "j/cartoon/03/1", "kind": "judge", "image": "<still id>" | "input:<file>", "question": "...",
   "system": "...", "seed": 1}
      -> results/judge/<id>.txt (the model's answer)
Ids use "/" for folders. Several GPU jobs can share one folder: each piece is claimed (claims/<id>), the
claim is kept fresh while it's being made and taken over if its job died. Only the standard library is used.
"""
import os
import time
import threading

import studio_server_run as R
import studio_quality as Q
import enhance

STALE = 15 * 60          # a claim nobody has touched for this long belongs to a job that died
TRIES = 2


def _path(results, kind, tid):
    sub, ext = {"still": ("stills", ".png"), "raw": ("raw", ".mp4"), "final": ("final", ".mp4"),
                "judge": ("judge", ".txt")}[kind]
    return os.path.join(results, sub, *tid.split("/")) + ext


def judge_graph(image_name: str, system: str, question: str, seed: int) -> dict:
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": "ImageScale", "inputs": {"image": ["1", 0], "upscale_method": "area", "width": 1024,
                                                     "height": 576, "crop": "disabled"}},
        "20": {"class_type": "CLIPLoader", "inputs": {"clip_name": Q.M["llm"], "type": "stable_diffusion",
                                                      "device": "default"}},
        "21": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": system}},
        "22": {"class_type": "TextGenerate",
               "inputs": {"clip": ["20", 0], "image": ["2", 0], "max_length": 120, "prompt": question,
                          "sampling_mode": "on", "sampling_mode.temperature": 0.1,
                          "sampling_mode.top_k": 40, "sampling_mode.top_p": 0.9,
                          "sampling_mode.min_p": 0.05, "sampling_mode.repetition_penalty": 1.0,
                          "sampling_mode.seed": seed, "thinking": False,
                          "use_default_template": True, "system_prompt": ["21", 0]}},
        "23": {"class_type": "PreviewAny", "inputs": {"source": ["22", 0]}},
    }


class Claims:
    def __init__(self, results, me):
        self.dir = os.path.join(results, "claims")
        self.me = me
        os.makedirs(self.dir, exist_ok=True)
        self.held = None
        threading.Thread(target=self._beat, daemon=True).start()

    def _file(self, key):
        return os.path.join(self.dir, key.replace("/", "~"))

    def take(self, key) -> bool:
        f = self._file(key)
        try:
            os.mkdir(f)
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(f) < STALE:
                    return False
                os.rename(f, f"{f}.dead.{self.me}.{int(time.time())}")    # only one job wins the takeover
                os.mkdir(f)
            except OSError:
                return False
        self.held = f
        return True

    def drop(self):
        f, self.held = self.held, None
        if f:
            try:
                os.rmdir(f)
            except OSError:
                pass

    def _beat(self):
        while True:
            time.sleep(60)
            f = self.held
            if f:
                try:
                    os.utime(f)
                except OSError:
                    pass


def run(server, settings, results, timeout, log) -> int:
    tasks = settings["tasks"]
    me = os.environ.get("STUDIO_WORKER_ID") or str(os.getpid())
    claims = Claims(results, me)
    inputs = os.path.join(os.path.dirname(os.path.abspath(results)), "inputs")
    failed_dir = os.path.join(results, "failed")
    os.makedirs(failed_dir, exist_ok=True)
    want_enhance = bool(settings.get("enhance"))

    need = {**Q.image_graph("", 0, False, "x"), **Q.i2v_graph("x", "", 0, False, "x"), **Q.llm_graph("", "", 0)}
    missing = R.missing_models(server, need)
    if missing:
        log("ERROR: missing model files: " + ", ".join(missing))
        return 2
    p = None
    if want_enhance:
        enhance.TARGET = (1920, 1080)
        info = {}
        for node in enhance.ENHANCE_NODES:
            try:
                info.update(R.get_json(f"{server}/object_info/{node}"))
            except Exception:
                pass
        have = enhance.installed_from(info)
        unets = enhance._options(info, "UNETLoader", "unet_name")
        big = next((m for m in ("seedvr2_7b_fp16.safetensors", "seedvr2_7b_sharp_fp16.safetensors",
                                "seedvr2_7b_fp8_e4m3fn.safetensors") if m in unets), None)
        if big:
            have["seedvr2"] = big
        p = enhance.plan_from(have, "best", True)

    def image_of(ref):
        if ref.startswith("input:"):        # a file sent with the job, or (~/...) one another bench job makes
            f = os.path.join(inputs, os.path.expanduser(ref[6:]))
        else:
            f = _path(results, "still", ref)
        return f if os.path.isfile(f) else None

    def fails(key):
        f = os.path.join(failed_dir, key.replace("/", "~"))
        try:
            with open(f, encoding="utf-8") as fh:
                return len(fh.read().splitlines())
        except OSError:
            return 0

    def failed(key, why):
        with open(os.path.join(failed_dir, key.replace("/", "~")), "a", encoding="utf-8") as fh:
            fh.write(f"{me} {time.strftime('%H:%M:%S')} {str(why)[:300]}\n")

    def save_to(out, dst, exts):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        return R.fetch_output(server, out, os.path.splitext(dst)[0], (os.path.splitext(dst)[1],))

    log(f"Bench: {len(tasks)} piece(s){', clips enhanced like Best' if want_enhance else ''}; this is {me}")
    t_all = time.time()
    while True:
        did, waiting = False, 0
        for t in tasks:
            tid, kind = t["id"], t["kind"]
            steps = [("raw", "clip"), ("final", "clip")] if kind == "clip" else [(kind, kind)]
            if kind == "clip" and not want_enhance:
                steps = steps[:1]
            for out_kind, _ in steps:
                dst = _path(results, out_kind, tid)
                key = f"{out_kind}/{tid}"
                if os.path.isfile(dst) or fails(key) >= TRIES:
                    continue
                # what this piece is made from
                if out_kind == "final":
                    src = _path(results, "raw", tid)
                elif kind in ("clip", "judge"):
                    src = image_of(t["image"])
                else:
                    src = ""
                if src is None or (src and not os.path.isfile(src)):
                    if out_kind != "final" and t["image"].startswith("input:") and not t["image"].startswith("input:~"):
                        if not fails(key):
                            failed(key, f"input picture {t['image'][6:]} is missing")
                    elif not fails("still/" + t["image"] if out_kind != "final" else "raw/" + tid):
                        waiting += 1           # its picture or clip is still being made
                    continue
                if not claims.take(key):
                    waiting += 1
                    continue
                if os.path.isfile(dst):
                    claims.drop()
                    continue
                did = True
                t0 = time.time()
                try:
                    if out_kind == "still":
                        out, err = R.run_prompt(server, Q.image_graph(t["prompt"], int(t["seed"]), False,
                                                                      "bench/" + tid.replace("/", "_")), timeout)
                        got = save_to(out, dst, Q.IMG_EXTS) if out else None
                    elif out_kind == "raw":
                        name = R.upload(server, src)
                        steady = t.get("steady") or ""
                        if steady:
                            motion = f"{Q.STEADY_CAMERA} Only this moves, gently: {Q.steady_motion(t.get('motion'))}. " \
                                     f"{t.get('image_text', '')[:400]}".strip()
                        else:
                            motion = f"{t.get('motion', '')} {t.get('image_text', '')[:400]}".strip()
                        out, err = R.run_prompt(server, Q.i2v_graph(name, motion, int(t["seed"]), False,
                                                                    "bench/" + tid.replace("/", "_"), "mp4", steady),
                                                timeout)
                        got = save_to(out, dst, R.VIDEO_EXTS) if out else None
                    elif out_kind == "final":
                        name = R.upload(server, src)
                        out, err = R.run_prompt(server, enhance.build_graph(name, p, (0, 0), float(Q.VID_FPS),
                                                                            save="mp4"), timeout)
                        got = save_to(out, dst, R.VIDEO_EXTS) if out else None
                    else:   # judge
                        name = R.upload(server, src)
                        out, err = R.run_prompt(server, judge_graph(name, t.get("system", ""), t["question"],
                                                                    int(t.get("seed", 1))), timeout)
                        text = R.output_text(out) if out else None
                        got = None
                        if text is not None:
                            os.makedirs(os.path.dirname(dst), exist_ok=True)
                            with open(dst + ".part", "w", encoding="utf-8") as fh:
                                fh.write(text.strip())
                            os.replace(dst + ".part", dst)
                            got = dst
                    if not got or not os.path.isfile(dst):
                        failed(key, err or "nothing saved")
                        log(f"{key}: FAILED - {err or 'nothing saved'}")
                    else:
                        log(f"{key}: made in {time.time() - t0:.0f} s")
                except Exception as e:  # noqa: BLE001
                    failed(key, e)
                    log(f"{key}: FAILED - {e}")
                finally:
                    claims.drop()
                break
            if did:     # start again from the top: a piece left behind by a job that died is picked up soon
                break
        if not did and not waiting:
            break
        if not did:
            time.sleep(20)
    log(f"Bench: nothing left for this job ({(time.time() - t_all) / 3600:.1f} h)")
    return 0
