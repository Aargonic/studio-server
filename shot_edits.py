"""
The shot editor: change single shots of a Best-quality video, then remake only those.

Each scene's shots come from the cluster's plan (projects\\<p>\\server\\plan\\scene_000.json).
Your changes are kept apart in server\\plan_edits.json, so a new download from the cluster
never wipes them. A shot can become:
  ai       a new picture prompt and/or motion, or a re-roll ("take") - remade on the cluster
  diagram  an animated diagram (diagrams.py)                      - made on this PC
  stock    stock footage for a search                             - made on this PC
  own      your own video or picture                              - used as it is
  presenter  a person speaking the scene's narration to camera    - made on the cluster (the whole scene)
The cluster gets the edited scenes as "plan_overrides" and remakes only shots whose prompt or
take changed (everything else is cached there). PC-only changes just need the video finished again.
"""
import os
import json
import shutil
import subprocess

import diagrams

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
KINDS = ("ai", "diagram", "stock", "own", "presenter")
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def _server(project_dir):
    return os.path.join(project_dir, "server")


def _edits_path(project_dir):
    return os.path.join(_server(project_dir), "plan_edits.json")


def load_edits(project_dir) -> dict:
    try:
        with open(_edits_path(project_dir), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_edits(project_dir, edits: dict):
    os.makedirs(_server(project_dir), exist_ok=True)
    tmp = _edits_path(project_dir) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(edits, f, indent=1, ensure_ascii=False)
    os.replace(tmp, _edits_path(project_dir))


def cluster_plan(project_dir, i: int) -> dict:
    try:
        with open(os.path.join(_server(project_dir), "plan", f"scene_{i:03d}.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def scene_plan(project_dir, i: int) -> dict:
    """The plan for scene i with your edits on top."""
    base = cluster_plan(project_dir, i)
    edit = load_edits(project_dir).get(str(i))
    if not edit:
        return base
    return {"shots": edit["shots"], "sfx": edit.get("sfx") or base.get("sfx", "")}


def has_plan(project_dir) -> bool:
    return os.path.isdir(os.path.join(_server(project_dir), "plan"))


def _find(folder, stem, exts):
    for e in exts:
        p = os.path.join(folder, stem + e)
        if os.path.isfile(p):
            return p
    return None


def thumbnail(project_dir, i: int, j: int) -> str | None:
    """A still from the shot's clip (or its cluster still), cached as a small jpg."""
    stem = f"scene_{i:03d}_s{j}"
    media = os.path.join(project_dir, "media")
    clip = _find(media, stem, VIDEO_EXTS)
    out_dir = os.path.join(_server(project_dir), "thumbs")
    out = os.path.join(out_dir, stem + ".jpg")
    still = _find(os.path.join(_server(project_dir), "stills"), stem, IMAGE_EXTS)
    if clip and still and os.path.getmtime(still) > os.path.getmtime(clip):
        clip = None             # the still was drawn again since that clip was made: show the new picture
    src = clip or still
    if not src:
        return None
    if os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(src):
        return out
    os.makedirs(out_dir, exist_ok=True)
    seek = ["-ss", "1.5"] if clip else []
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", *seek, "-i", src, "-frames:v", "1",
                        "-vf", "scale=480:-2", "-q:v", "4", out],
                       check=True, capture_output=True, creationflags=NO_WINDOW, timeout=60)
        return out
    except Exception:  # noqa: BLE001
        return None


def overview(project_dir, scene_texts: list) -> list:
    """Every scene with its shots, for the editor."""
    edits = load_edits(project_dir)
    out = []
    for i, text in enumerate(scene_texts):
        plan = scene_plan(project_dir, i)
        base = cluster_plan(project_dir, i).get("shots") or []
        shots = []
        for j, sh in enumerate(plan.get("shots") or []):
            b = base[j] if j < len(base) else {}
            changed = str(i) in edits and sh != b
            shots.append({**sh, "index": j, "kind": sh.get("kind", "ai"), "changed": changed,
                          "thumb": thumbnail(project_dir, i, j),
                          "still": _find(os.path.join(_server(project_dir), "stills"), f"scene_{i:03d}_s{j}",
                                         IMAGE_EXTS)})
        out.append({"index": i, "text": text, "shots": shots, "edited": str(i) in edits})
    return out


def _clean_diagram(d) -> dict:
    if not diagrams.valid(d):
        raise ValueError("Pick a diagram type (flow, cycle, particles, layers or stat).")
    out = {"type": d["type"], "labels": [str(x).strip()[:30] for x in (d.get("labels") or []) if str(x).strip()][:6]}
    for k in ("title", "value", "text"):
        if str(d.get(k) or "").strip():
            out[k] = str(d[k]).strip()[:70]
    if out["type"] == "stat" and not out.get("value"):
        raise ValueError("A stat diagram needs its big number, e.g. 10,000x.")
    if out["type"] != "stat" and len(out["labels"]) < 2:
        raise ValueError("Give the diagram at least two labels.")
    return out


def edit_shot(project_dir, i: int, j: int, change: dict, own_file: str = None) -> dict:
    """Changes shot j of scene i. change: {kind, image, motion, reroll, diagram, stock_query}."""
    plan = scene_plan(project_dir, i)
    shots = [dict(s) for s in (plan.get("shots") or [])]
    if not (0 <= j < len(shots)):
        raise ValueError("That shot doesn't exist.")
    old = shots[j]
    kind = change.get("kind") or old.get("kind", "ai")
    if kind not in KINDS:
        raise ValueError("Unknown shot type.")
    new = {"kind": kind, "subject": str(change.get("subject") or old.get("subject") or "")[:80]}
    if kind == "presenter":
        # The presenter speaks the whole scene, so the scene becomes this one shot
        take = int(old.get("take") or 0) if old.get("kind") == "presenter" else 0
        new = {"kind": "presenter", "subject": "presenter", "image": "", "motion": ""}
        if change.get("reroll"):
            new["take"] = take + 1
        elif take:
            new["take"] = take
        shots, j = [new], 0
    elif kind == "ai":
        new["image"] = str(change.get("image") if change.get("image") is not None else old.get("image", "")).strip()
        new["motion"] = str(change.get("motion") if change.get("motion") is not None else old.get("motion", "")).strip()
        if not new["image"]:
            raise ValueError("Describe the picture for this shot.")
        take = int(old.get("take") or 0) if old.get("kind", "ai") == "ai" else 0
        new["take"] = take + 1 if change.get("reroll") else take
        if not new["take"]:
            new.pop("take")
    elif kind == "diagram":
        new["diagram"] = _clean_diagram(change.get("diagram") or {})
        new["image"], new["motion"] = old.get("image", ""), old.get("motion", "")
    elif kind == "stock":
        q = str(change.get("stock_query") or "").strip()
        if not q:
            raise ValueError("Type what the stock footage should show, e.g. 'solar inverter installation'.")
        new["stock_query"] = q[:60]
        new["image"], new["motion"] = old.get("image", ""), old.get("motion", "")
    else:  # own
        if own_file:
            ext = os.path.splitext(own_file)[1].lower()
            if ext not in VIDEO_EXTS + IMAGE_EXTS:
                raise ValueError("Use a video (mp4, mov, mkv, webm) or a picture (png, jpg, webp).")
            own_dir = os.path.join(_server(project_dir), "own")
            os.makedirs(own_dir, exist_ok=True)
            dest = os.path.join(own_dir, f"scene_{i:03d}_s{j}{ext}")
            shutil.copy2(own_file, dest)
            new["file"] = os.path.relpath(dest, project_dir)
        elif old.get("kind") == "own" and old.get("file"):
            new["file"] = old["file"]
        else:
            raise ValueError("Choose the video or picture to use.")
        new["image"], new["motion"] = old.get("image", ""), old.get("motion", "")
    shots[j] = new
    edits = load_edits(project_dir)
    edits[str(i)] = {"shots": shots, "sfx": plan.get("sfx", "")}
    if shots == (cluster_plan(project_dir, i).get("shots") or []):
        edits.pop(str(i), None)                  # back to how the cluster made it
    _save_edits(project_dir, edits)
    return new


def revert_scene(project_dir, i: int):
    edits = load_edits(project_dir)
    if edits.pop(str(i), None) is not None:
        _save_edits(project_dir, edits)


def _ai_key(sh: dict) -> tuple:
    return (sh.get("kind", "ai"), sh.get("image", "").strip(), sh.get("motion", "").strip(), int(sh.get("take") or 0))


def needs_cluster(project_dir) -> list:
    """Edited AI shots the cluster has to (re)make: [(scene, shot)]."""
    out = []
    try:   # shots this PC made (diagram/stock/own) - an AI shot in their place still needs the cluster
        with open(os.path.join(project_dir, "media", "_pc_shots.json"), encoding="utf-8") as f:
            pc_made = json.load(f)
    except (OSError, ValueError):
        pc_made = {}
    for key, edit in load_edits(project_dir).items():
        i = int(key)
        base = cluster_plan(project_dir, i).get("shots") or []
        for j, sh in enumerate(edit.get("shots") or []):
            if sh.get("kind", "ai") not in ("ai", "presenter"):
                continue
            b = base[j] if j < len(base) else {}
            stem = f"scene_{i:03d}_s{j}"
            if _ai_key(sh) != _ai_key(b) or stem in pc_made or not os.path.isfile(
                    os.path.join(project_dir, "media", stem + ".mp4")):
                out.append((i, j))
    return out


def stills_to_redraw(project_dir) -> list:
    """While looking at a storyboard: the shots whose picture you changed (new description or "another
    version"), so the cluster has to draw them again: [(scene, shot)]."""
    out = []
    for key, edit in load_edits(project_dir).items():
        i = int(key)
        base = cluster_plan(project_dir, i).get("shots") or []
        for j, sh in enumerate(edit.get("shots") or []):
            if sh.get("kind", "ai") != "ai":
                continue
            b = base[j] if j < len(base) else {}
            if b.get("kind", "ai") != "ai" or sh.get("image", "").strip() != b.get("image", "").strip() \
                    or int(sh.get("take") or 0) != int(b.get("take") or 0):
                out.append((i, j))
    return out


def overrides(project_dir) -> dict:
    """Edited scenes for the cluster, as it plans them: {"12": {"shots": [...], "sfx": "..."}}.
    "own" shots go as "stock"-like PC shots so the cluster skips them."""
    out = {}
    for key, edit in load_edits(project_dir).items():
        shots = []
        for sh in edit.get("shots") or []:
            s = {k: v for k, v in sh.items() if k in ("kind", "subject", "image", "motion", "take",
                                                      "diagram", "stock_query")}
            if s.get("kind") == "own":
                s["kind"] = "pc"
            shots.append(s)
        out[key] = {"shots": shots, "sfx": edit.get("sfx", "")}
    return out
