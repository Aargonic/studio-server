"""
On-screen text: titles, dates, places and names that should be READ on screen.

AI video models can't spell, so writing never comes from Wan2.1 (it's kept
out of the clips). Instead, write the text in your script and Studio draws it
on top of the video, sharp and readable, with a soft fade in and out:

    ON SCREEN:                       <- documentary style: the lines under it
    The Atlantic Ocean, 1872            are shown at the start of the next scene
    [TITLE: The Mary Celeste]        <- a big centred title
    [TEXT: Genoa, Italy]             <- a caption in the lower left
    [DATE: 4 December 1872]          <- same as TEXT
    TITLE: The Mary Celeste          <- label style works too

Titles (TITLE, or anything in an [OPENING]/[ENDING] block) are big and
centred; everything else is a lower-third caption.

  extract_text_cues(raw)        - find on-screen text in a raw script
  locate / save / load          - pin it to scenes of the clean script
  render_png(...)               - draw one overlay as a transparent PNG
"""
import os
import re
import json

from PIL import Image, ImageDraw, ImageFilter, ImageFont

LABELS = r"ON[- ]SCREEN|TEXT|TITLE|CAPTION|LOWER[- ]THIRD|SUPER|DATE|LOCATION|PLACE|CHYRON"
BRACKET_RE = re.compile(rf"^\s*[\[(]\s*({LABELS})\s*[:\-–]\s*(.+?)\s*[\])]\s*$", re.IGNORECASE)
INLINE_RE = re.compile(rf"^\s*({LABELS})\s*:\s*(\S.*)$", re.IGNORECASE)
TITLE_KINDS = ("TITLE",)


def is_text_line(line: str) -> bool:
    """A line that's on-screen text (so it must never be narrated or drawn by the AI)."""
    s = line.strip()
    return bool(BRACKET_RE.match(s) or INLINE_RE.match(s))


def _clean(text: str) -> str:
    text = re.sub(r"^\s*\d+[.)]\s*", "", text.strip())     # "1. Explosion" -> "Explosion"
    return text.strip(" \"'“”*")


def extract_text_cues(raw_text: str) -> list:
    """Every piece of on-screen text in the raw script, in order, each with the
    narration line that follows it (so it can be pinned to a scene)."""
    import prepare_script as ps
    import music

    lines = raw_text.replace("\r\n", "\n").split("\n")
    documentary = any(ps.NARRATOR_LABEL_RE.match(l.strip()) or ps.VISUAL_TAG_RE.match(l.strip())
                      for l in lines)
    narration, cues = [], []
    state = "skip" if documentary else "narration"
    section = "body"
    current = None

    def close():
        nonlocal current
        if current and current["lines"]:
            cues.append(current)
        current = None

    for line in lines:
        s = line.strip()
        if not s:
            if current is not None and current["lines"]:
                close()
            continue
        m = BRACKET_RE.match(s) or INLINE_RE.match(s)
        if m:
            label, text = m.group(1).upper().replace("-", " "), _clean(m.group(2))
            if label in ("ON SCREEN", "ON-SCREEN") and not text:
                continue
            close()
            kind = "title" if label in TITLE_KINDS or section in ("opening", "ending") else "lower"
            if text:
                cues.append({"kind": kind, "lines": [text], "at": len(narration)})
            continue
        if documentary and ps.ON_SCREEN_LABEL_RE.match(s):
            close()
            current = {"kind": "title" if section in ("opening", "ending") else "lower",
                       "lines": [], "at": len(narration)}
            state = "onscreen"
            continue
        if music.is_cue_line(s, state == "narration"):
            continue
        if documentary:
            if ps.VISUAL_TAG_RE.match(s) or ps.SKIP_SECTION_RE.match(s):
                close()
                up = s.upper()
                section = "opening" if "OPENING" in up else "ending" if "ENDING" in up else "body"
                state = "visual" if ps.VISUAL_TAG_RE.match(s) else "skip"
                continue
            if ps.NARRATOR_LABEL_RE.match(s):
                close()
                state = "narration"
                continue
            if ps.NEUTRAL_BRACKET_RE.match(s):
                continue
            if state == "onscreen":
                if current is not None and len(current["lines"]) < 4:
                    text = _clean(s)
                    if text:
                        current["lines"].append(text)
                continue
            if ps.CHAPTER_HEADER_RE.match(s) or ps.is_all_caps_heading(s):
                continue
            if state == "narration":
                narration.append(s)
        else:
            if s.startswith("#") or (s[0] in "[(" and s[-1] in "])"):
                continue
            narration.append(s)
    close()
    for c in cues:
        at = c.pop("at")
        c["next_line"] = narration[at] if at < len(narration) else None
    return cues


def locate(cues: list, scenes: list) -> list:
    import music
    norm = [music._norm(s) for s in scenes]
    out, pos = [], 0
    for c in cues:
        if c.get("next_line") is None:
            scene = len(scenes) - 1
        else:
            scene = music._find_scene(c["next_line"], norm, pos)
            if scene < 0:
                continue
            pos = scene
        out.append({"scene": max(0, scene), "kind": c["kind"], "lines": c["lines"][:4],
                     "at_end": c.get("next_line") is None})
    return out


def path_for(script_path: str) -> str:
    return os.path.splitext(script_path)[0] + ".text.json"


def save(script_path: str, cues: list):
    with open(path_for(script_path), "w", encoding="utf-8") as f:
        json.dump({"text": cues}, f, indent=2, ensure_ascii=False)


def load(script_path: str) -> list:
    try:
        with open(path_for(script_path), encoding="utf-8") as f:
            return json.load(f).get("text", [])
    except (OSError, ValueError, AttributeError):
        return []


# ------------------------------------------------------------- drawing --

def _font(kind: str, size: int):
    import thumbnail_tools as tt
    fonts = {f["key"]: f["path"] for f in tt.list_fonts()}
    order = (["Georgia Bold", "Times Bold", "Segoe UI Black", "Arial Bold"] if kind == "title"
             else ["Segoe UI Bold", "Bahnschrift Bold", "Arial Bold", "Verdana Bold"])
    for name in order + list(fonts):
        if name in fonts:
            try:
                return ImageFont.truetype(fonts[name], size)
            except OSError:
                continue
    return ImageFont.load_default(size)


def render_png(lines: list, kind: str, out_path: str, size=(1920, 1080)) -> str:
    """Draw on-screen text on a transparent frame: a centred title, or a
    lower-third caption on a soft dark band."""
    W, H = size
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    lines = [l for l in lines if l][:4]
    if kind == "title":
        fsize = 92 if len(" ".join(lines)) < 40 else 70
        font = _font("title", fsize)
        sub = _font("title", int(fsize * 0.5))
        draw = ImageDraw.Draw(img)
        fonts = [font] + [sub] * (len(lines) - 1)
        texts = [lines[0].upper()] + lines[1:]
        heights = [draw.textbbox((0, 0), t, font=f)[3] - draw.textbbox((0, 0), t, font=f)[1]
                   for t, f in zip(texts, fonts)]
        gap = int(fsize * 0.35)
        y = (H - (sum(heights) + gap * (len(texts) - 1))) // 2
        shadow = Image.new("RGBA", size, (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        pos = []
        for t, f, h in zip(texts, fonts, heights):
            w = draw.textlength(t, font=f)
            bbox = draw.textbbox((0, 0), t, font=f)
            pos.append(((W - w) / 2, y - bbox[1], t, f))
            y += h + gap
        for x, yy, t, f in pos:
            sd.text((x, yy + 4), t, font=f, fill=(0, 0, 0, 200))
        shadow = shadow.filter(ImageFilter.GaussianBlur(10))
        img = Image.alpha_composite(img, shadow)
        draw = ImageDraw.Draw(img)
        for i, (x, yy, t, f) in enumerate(pos):
            draw.text((x, yy), t, font=f, fill=(255, 255, 255, 255) if i == 0 else (235, 228, 210, 255))
        if len(pos) == 1:   # a thin rule under a single-line title
            x, yy, t, f = pos[0]
            w = draw.textlength(t, font=f)
            ry = int(yy + f.size * 1.25)
            draw.line([(W / 2 - w * 0.18, ry), (W / 2 + w * 0.18, ry)], fill=(235, 228, 210, 200), width=3)
    else:
        font = _font("lower", 46)
        small = _font("lower", 34)
        draw = ImageDraw.Draw(img)
        fonts = [font] + [small] * (len(lines) - 1)
        widths = [draw.textlength(t, font=f) for t, f in zip(lines, fonts)]
        line_h = [int(f.size * 1.3) for f in fonts]
        pad_x, pad_y, left, bottom = 34, 22, 110, 120
        box_w = max(widths) + pad_x * 2
        box_h = sum(line_h) + pad_y * 2
        top = H - bottom - box_h
        band = Image.new("RGBA", size, (0, 0, 0, 0))
        bd = ImageDraw.Draw(band)
        bd.rounded_rectangle([left, top, left + box_w, top + box_h], radius=10, fill=(10, 10, 16, 165))
        bd.rectangle([left, top, left + 6, top + box_h], fill=(235, 190, 90, 235))   # accent bar
        img = Image.alpha_composite(img, band)
        draw = ImageDraw.Draw(img)
        y = top + pad_y
        for t, f, lh in zip(lines, fonts, line_h):
            bbox = draw.textbbox((0, 0), t, font=f)
            draw.text((left + pad_x, y + (lh - (bbox[3] - bbox[1])) / 2 - bbox[1]), t, font=f,
                      fill=(255, 255, 255, 255) if f is font else (220, 220, 225, 255))
            y += lh
    img.save(out_path)
    return out_path
