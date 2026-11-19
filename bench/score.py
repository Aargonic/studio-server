"""Scores the style test. Everything here is measured, nothing is my opinion:

 1. Recognition by two independent image models that know nothing about how the pictures were made:
    Google SigLIP 2 and OpenAI CLIP. Each picture is compared with the 37 style names ("<name>", from
    styles_spec.json); the best-matching name is what the model "sees". Gives a confusion table.
    Sanity check: the same models are first run on the public-domain reference artworks, so we know which
    style names they can recognise at all (a model that can't tell a real Seurat is pointillism can't judge ours).
 2. Closeness to the real thing: for styles with reference artworks, is a picture closer (SigLIP image
    embedding) to its own style's references than to the other styles' references?
 3. Measurements for styles with a measurable trait (styles_spec.json "measure"); thresholds are set from
    the Documentary pictures (photographs = the "no style" baseline): a trait counts when the picture is beyond
    what 95% of the photographs show.
 4. Qwen3.5's blind pick on the cluster (results/judge), if present.

usage: python bench/score.py <run folder with results> [--storyboards]   -> score.json + report lines
"""
import glob, json, os, re, sys
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import styles

SPEC = json.load(open(os.path.join(HERE, "styles_spec.json"), encoding="utf-8"))["styles"]
KEYS = list(SPEC)
LABEL = {k: styles.STYLES[k][0] for k in KEYS}
MODELS = {"siglip": "google/siglip2-so400m-patch14-384", "clip": "openai/clip-vit-large-patch14"}

# ---- pass rules (decided before seeing the results) -----------------------------------------------------
RULES = {
    "seen_top3": 0.5,       # the independent models put the style in their top 3 for at least half the pictures
    "qwen_top1": 0.4,       # Qwen names it first (out of 37) for at least 40% of the pictures
    "measure": 0.8,         # the style's measurable trait is there in at least 80% of the pictures
    "merge": 0.25,          # two styles mistaken for each other this often, both ways: candidates to merge
}


# ---------------------------------------------------------------- images --
def load(path, size=None):
    im = Image.open(path).convert("RGB")
    if size:
        im.thumbnail((size, size))
    return im


def colourfulness(a):
    """How much the colour varies across the picture (the spread part of Hasler & Suesstrunk's measure):
    0 = black and white, also on tinted paper (an even cream or sepia tone counts as no colour); photos ~20-50."""
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    rg, yb = r - g, 0.5 * (r + g) - b
    return float(np.sqrt(rg.std() ** 2 + yb.std() ** 2))


def dottiness(gray):
    """Small round blobs: density of strong local extremes of a difference-of-Gaussians at 2-4 px."""
    from PIL import ImageFilter
    from numpy.lib.stride_tricks import sliding_window_view
    im = Image.fromarray(gray.clip(0, 255).astype(np.uint8))
    d = (np.asarray(im.filter(ImageFilter.GaussianBlur(1.2)), np.float32)
         - np.asarray(im.filter(ImageFilter.GaussianBlur(3.0)), np.float32))[2:-2, 2:-2]
    win = sliding_window_view(np.pad(d, 2, mode="edge"), (5, 5))
    peak = (win.max(axis=(-1, -2)) == d) | (win.min(axis=(-1, -2)) == d)
    return float((peak & (np.abs(d) > 6)).mean() * 1000)


def pixel_grid(gray):
    """Edges lining up on a regular grid (pixel art): best over block sizes 4-24 px of
    (edge strength on the grid lines) / (edge strength elsewhere), both directions."""
    scores = []
    for axis in (0, 1):            # 0: edges between columns, 1: edges between rows
        diff = np.abs(np.diff(gray, axis=1 - axis)).mean(axis=axis)
        best = 1.0
        for k in range(4, 25):
            for ph in range(k):
                mask = np.zeros(len(diff), bool)
                mask[ph::k] = True
                best = max(best, diff[mask].mean() / (diff[~mask].mean() + 1e-6))
        scores.append(best)
    return float(min(scores))       # a real pixel grid shows in both directions


def flatness(a):
    """Share of the picture in 8x8 patches of one plain colour (std < 4 levels)."""
    h, w = (a.shape[0] // 8) * 8, (a.shape[1] // 8) * 8
    p = a[:h, :w].reshape(h // 8, 8, w // 8, 8, 3).std(axis=(1, 3)).max(-1)
    return float((p < 4).mean())


def darkness(a):
    return float(np.median(a.mean(-1)))


def measures(path):
    im = load(path, 1024)
    a = np.asarray(im, dtype=np.float32)
    g = a.mean(-1)
    return {"colour": colourfulness(a), "dots": dottiness(g), "grid": pixel_grid(g), "flat": flatness(a),
            "dark": darkness(a)}


# ------------------------------------------------------------ the models --
class Seer:
    def __init__(self, which):
        import torch
        from transformers import AutoModel, AutoProcessor
        self.torch = torch
        self.proc = AutoProcessor.from_pretrained(MODELS[which])
        self.model = AutoModel.from_pretrained(MODELS[which], torch_dtype=torch.float16).cuda().eval()
        self.which = which
        texts = [f"{SPEC[k]['name']}" for k in KEYS]
        with torch.no_grad():
            kw = {"padding": "max_length", "max_length": 64} if which == "siglip" else {"padding": True}
            t = self.proc(text=texts, return_tensors="pt", **kw).to("cuda")
            self.text = self._norm(self.model.get_text_features(**t))

    def _norm(self, x):
        x = x.pooler_output if hasattr(x, "pooler_output") else x
        x = x.float()
        return x / x.norm(dim=-1, keepdim=True)

    def embed(self, paths):
        out = []
        for i in range(0, len(paths), 16):
            ims = [load(p) for p in paths[i:i + 16]]
            with self.torch.no_grad():
                px = self.proc(images=ims, return_tensors="pt").to("cuda")
                px = {k: (v.half() if v.dtype == self.torch.float32 else v) for k, v in px.items()}
                out.append(self._norm(self.model.get_image_features(**px)).cpu())
        return self.torch.cat(out).numpy()

    def ranks(self, emb, centre=None):
        """For each picture, the 37 styles from most to least likely. Both models like some names for almost
        any AI picture ("a photoreal 3D render"), so each name's similarity is measured against `centre` (its
        average over all the test pictures) and its spread - a style counts only where a picture matches that
        name more than pictures usually do."""
        sims = emb @ self.text.cpu().numpy().T
        if centre is not None:
            sims = (sims - centre[0]) / centre[1]
        return np.argsort(-sims, axis=1), sims

    def centre_of(self, emb):
        sims = emb @ self.text.cpu().numpy().T
        return sims.mean(0), sims.std(0) + 1e-6


# ------------------------------------------------------------- the data ---
def pictures(run_dir, storyboards=False):
    """[(style, shot, try, path)]"""
    out = []
    if storyboards:            # the first storyboards: projects/Solar_1min_<style>_*/server/stills
        for k in KEYS:
            for p in sorted(glob.glob(os.path.join(ROOT, "projects", f"Solar_1min_{k}_2*", "server", "stills", "*.png"))):
                out.append((k, os.path.basename(p)[:-4], 0, p))
        return out
    for p in glob.glob(os.path.join(run_dir, "results", "stills", "*", "*", "*.png")):
        k, sid, t = p.replace("\\", "/").split("/")[-3:]
        out.append((k, sid, int(t[:-4]), p))
    return sorted(out)


def qwen_picks(run_dir):
    info = json.load(open(os.path.join(run_dir, "run.json"), encoding="utf-8"))
    menus = {j["id"]: j["menu"] for j in info["judges"]}
    by_label = {v: k for k, v in LABEL.items()}
    picks = {}
    for p in glob.glob(os.path.join(run_dir, "results", "judge", "*", "*", "*.txt")):
        k, sid, t = p.replace("\\", "/").split("/")[-3:]
        tid = f"{k}/{sid}/{t[:-4]}"
        m = re.search(r"\d+", open(p, encoding="utf-8").read())
        if m and tid in menus and 1 <= int(m.group()) <= len(menus[tid]):
            picks[tid] = by_label[menus[tid][int(m.group()) - 1]]
        else:
            picks[tid] = None
    return picks


def main():
    run_dir = sys.argv[1]
    sb = "--storyboards" in sys.argv
    pics = pictures(run_dir, sb)
    print(f"{len(pics)} pictures")
    refs = json.load(open(os.path.join(HERE, "refs", "refs.json"), encoding="utf-8"))
    ref_list = [(k, os.path.join(HERE, "refs", k, r["file"])) for k, rs in refs.items() if not k.startswith("_")
                for r in rs]

    # measurements
    from concurrent.futures import ThreadPoolExecutor
    meas = list(ThreadPoolExecutor(8).map(measures, [p for *_, p in pics]))
    ref_meas = list(ThreadPoolExecutor(8).map(measures, [p for _, p in ref_list]))
    base = [m for (k, *_), m in zip(pics, meas) if k == "documentary"]
    p95 = {f: float(np.percentile([m[f] for m in base], 95)) for f in ("dots", "grid", "flat")}
    p05 = {f: float(np.percentile([m[f] for m in base], 5)) for f in ("colour", "dark")}
    # Black and white: a fixed limit read off the pictures themselves - every technical drawing, pen, sketch and
    # noir picture of the first storyboards measured under 12, photographs from 11.5 up. (The museum scans can't set
    # it: their mounts, paper and frames carry colour.)
    mono_max = 12.0
    res_mono = {"mono_limit": mono_max, "mono_refs": [round(m["colour"], 1) for (k, _), m in zip(ref_list, ref_meas)
                                                      if "mono" in SPEC[k]["measure"]]}
    TRAIT = {"mono": lambda m: m["colour"] < mono_max,
             # "dots" is NOT used: tested on the real paintings it scores Van Gogh's brushwork (36-45) as high as
             # Seurat's dots (23-45) - it measures busy texture, not dots. Pointillism and halftone are judged by
             # the recognition models and Qwen only.
             "dots": None,
             "pixels": lambda m: m["grid"] > max(1.3, p95["grid"]),
             "flat": lambda m: m["flat"] > max(0.25, p95["flat"]),
             "dark_ground": lambda m: m["dark"] < 70}

    # independent models
    seen = {}
    ref_seen = {}
    emb_s = None
    for w in MODELS:
        s = Seer(w)
        emb = s.embed([p for *_, p in pics])
        centre = s.centre_of(emb)
        r, _ = s.ranks(emb, centre)
        seen[w] = r
        if ref_list:
            remb = s.embed([p for _, p in ref_list])
            rr, _ = s.ranks(remb, centre)
            ref_seen[w] = rr
            if w == "siglip":
                emb_s, remb_s = emb, remb
        del s
        import torch
        torch.cuda.empty_cache()

    qwen = {} if sb else qwen_picks(run_dir)
    res = {"rules": RULES, "baseline_photos": {"p95": p95, "p05": p05}, **res_mono, "styles": {}, "ref_check": {}}

    # reference sanity check: can each model recognise real works of the style?
    for w, rr in ref_seen.items():
        for (k, p), row in zip(ref_list, rr):
            d = res["ref_check"].setdefault(k, {})
            d.setdefault(w, []).append(int(KEYS.index(k) in row[:3]))
    for k, d in res["ref_check"].items():
        for w in list(d):
            d[w] = round(float(np.mean(d[w])), 2)

    conf = {w: np.zeros((len(KEYS), len(KEYS)), int) for w in MODELS}
    for i, (k, sid, t, p) in enumerate(pics):
        a = KEYS.index(k)
        for w in MODELS:
            conf[w][a, seen[w][i][0]] += 1
    for k in KEYS:
        idx = [i for i, x in enumerate(pics) if x[0] == k]
        if not idx:
            continue
        a = KEYS.index(k)
        st = {"pictures": len(idx)}
        for w in MODELS:
            st[f"{w}_top1"] = round(float(np.mean([seen[w][i][0] == a for i in idx])), 2)
            st[f"{w}_top3"] = round(float(np.mean([a in seen[w][i][:3] for i in idx])), 2)
            top = np.bincount([seen[w][i][0] for i in idx], minlength=len(KEYS))
            st[f"{w}_seen_as"] = [(KEYS[j], int(top[j])) for j in np.argsort(-top)[:3] if top[j]]
        st["seen_top3"] = round((st["siglip_top3"] + st["clip_top3"]) / 2, 2)
        traits = SPEC[k]["measure"]
        if traits:
            traits = [tr for tr in traits if TRAIT.get(tr)]
        if traits:
            ok = [all(TRAIT[tr](meas[i]) for tr in traits) for i in idx]
            st["measure"] = round(float(np.mean(ok)), 2)
            st["measure_values"] = {f: round(float(np.median([meas[i][f] for i in idx])), 3)
                                    for f in ("colour", "dots", "grid", "flat", "dark")}
        if qwen:
            got = [qwen.get(f"{k}/{pics[i][1]}/{pics[i][2]}") for i in idx]
            st["qwen_top1"] = round(float(np.mean([g == k for g in got])), 2)
            c = {}
            for g in got:
                c[g] = c.get(g, 0) + 1
            st["qwen_seen_as"] = sorted(c.items(), key=lambda x: -x[1])[:3]
        if emb_s is not None and refs.get(k):
            # of the styles that have reference artworks, is this style's set the closest one on average?
            ref_styles = sorted({rk for rk, _ in ref_list})
            sim = emb_s[idx] @ remb_s.T
            per = np.stack([sim[:, [j for j, (rk, _) in enumerate(ref_list) if rk == s_]].mean(1) for s_ in ref_styles], 1)
            st["closer_to_own_refs"] = round(float(np.mean(np.argmax(per, 1) == ref_styles.index(k))), 2)
            st["closest_refs"] = ref_styles[int(np.bincount(np.argmax(per, 1)).argmax())]
        # per shot (which hard cases break the style)
        st["by_shot"] = {}
        for sid in sorted({pics[i][1] for i in idx}):
            ii = [i for i in idx if pics[i][1] == sid]
            st["by_shot"][sid] = round(float(np.mean([a in seen["siglip"][i][:3] or a in seen["clip"][i][:3]
                                                      for i in ii])), 2)
        fails = []
        if st["seen_top3"] < RULES["seen_top3"]:
            fails.append(f"recognised in only {st['seen_top3']:.0%} of pictures")
        if "measure" in st and st["measure"] < RULES["measure"]:
            fails.append(f"trait ({', '.join(traits)}) in only {st['measure']:.0%}")
        if "qwen_top1" in st and st["qwen_top1"] < RULES["qwen_top1"]:
            fails.append(f"Qwen names it in only {st['qwen_top1']:.0%}")
        st["verdict"] = "FAIL" if fails else "PASS"
        st["why"] = fails
        res["styles"][k] = st
    # styles mistaken for each other both ways
    merge = []
    for w in MODELS:
        c = conf[w] / np.maximum(conf[w].sum(1, keepdims=True), 1)
        for a in range(len(KEYS)):
            for b in range(a + 1, len(KEYS)):
                if c[a, b] >= RULES["merge"] and c[b, a] >= RULES["merge"]:
                    merge.append((w, KEYS[a], KEYS[b], round(float(c[a, b]), 2), round(float(c[b, a]), 2)))
    res["merge_candidates"] = merge
    res["confusion"] = {w: conf[w].tolist() for w in MODELS}
    res["keys"] = KEYS
    out = os.path.join(run_dir, "score_storyboards.json" if sb else "score.json")
    json.dump(res, open(out, "w", encoding="utf-8"), indent=1)
    print("reference check (share of real works the model puts in the top 3):", res["ref_check"])
    for k, st in res["styles"].items():
        print(f"{LABEL[k]:20} {st['verdict']:4} seen top3 {st['seen_top3']:.2f} (siglip {st['siglip_top1']:.2f}/{st['siglip_top3']:.2f}, "
              f"clip {st['clip_top1']:.2f}/{st['clip_top3']:.2f}) "
              f"{'measure %.2f ' % st['measure'] if 'measure' in st else ''}"
              f"{'qwen %.2f ' % st['qwen_top1'] if 'qwen_top1' in st else ''}"
              f"{'refs %.2f ' % st['closer_to_own_refs'] if 'closer_to_own_refs' in st else ''}"
              f"seen as {st['siglip_seen_as'][:2]}")
    print("merge candidates:", merge)
    print("baseline from photos:", res["baseline_photos"], "black-and-white limit:", res_mono)


if __name__ == "__main__":
    main()
