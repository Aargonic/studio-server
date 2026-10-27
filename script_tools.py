"""
Script checking and formatting for the Video Generator tab.

The pipeline expects plain narration, one scene per paragraph, separated by
blank lines. Scripts rarely arrive like that, so this module:

  read_script_file()  - reads .txt / .md / .docx into plain text
  analyse_script()    - lists what's wrong with the formatting (if anything)
  format_script()     - fixes it, returning pipeline-ready text plus, for
                        documentary scripts, one visual prompt per scene

Two kinds of script are handled:
  documentary - has [VISUAL] / NARRATOR: / CHAPTER markup (like the Mary
                Celeste script). Formatted with prepare_script.py, which keeps
                the [VISUAL] directions as the prompts Wan2.1 draws from.
  plain       - ordinary prose. Stray headings, bullets and bracketed notes
                are removed, and long passages are split into short scenes.
"""
import os
import re
import zipfile
import xml.etree.ElementTree as ET

import prepare_script

# About how many words fit a ~5 second Wan2.1 clip before the clip has to
# loop. Narration runs roughly 150 words a minute, so 5s is ~12 words, but a
# scene of 2 sentences (~25-40 words) with one loop looks fine.
MAX_SCENE_WORDS = 45
WORDS_PER_MINUTE = 150

DOC_MARKER_RE = re.compile(
    r"^\s*(\[\s*(VISUAL|OPENING|ENDING|PAUSE|FADE[^\]]*|END|MUSIC[^\]]*|SFX[^\]]*)\b[^\]]*\]"
    r"|NARRATOR:?|ON SCREEN:?|CHAPTER\s+\d+\b.*)\s*$",
    re.IGNORECASE | re.MULTILINE)
NARRATOR_RE = re.compile(r"^\s*NARRATOR:?\s*$", re.IGNORECASE | re.MULTILINE)
HEADING_RE = re.compile(r"^\s*#{1,6}\s+\S")
BULLET_RE = re.compile(r"^\s*([-*•]|\d+[.)])\s+")
BRACKET_LINE_RE = re.compile(r"^\s*[\[(].*[\])]\s*$")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])[\"”’)\]]*\s+(?=[\"“‘(\[]?[A-Z0-9])")

SUPPORTED_SCRIPT_EXTS = (".txt", ".md", ".text", ".docx")


# ---------------------------------------------------------------- reading --

def read_script_file(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        return _read_docx(path)
    if ext not in SUPPORTED_SCRIPT_EXTS:
        raise ValueError(f"Unsupported script type '{ext}'. Use .txt, .md or .docx.")
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc).replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError:
            continue
    raise ValueError("Couldn't read the file's text encoding.")


def _read_docx(path: str) -> str:
    """Pull paragraph text out of a Word file using only the standard library.
    Each Word paragraph becomes one line; empty paragraphs become blank lines."""
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError):
        raise ValueError("That .docx file couldn't be opened - is it a real Word document?")
    root = ET.fromstring(xml)
    lines = []
    for p in root.iter(f"{ns}p"):
        parts = []
        for node in p.iter():
            if node.tag == f"{ns}t" and node.text:
                parts.append(node.text)
            elif node.tag == f"{ns}tab":
                parts.append(" ")
            elif node.tag in (f"{ns}br", f"{ns}cr"):
                parts.append("\n")
        lines.append("".join(parts))
    return "\n".join(lines)


# -------------------------------------------------------------- analysis --

def _split_sentences(paragraph: str) -> list:
    text = " ".join(paragraph.split())
    return [s.strip() for s in SENTENCE_SPLIT_RE.split(text) if s.strip()]


def is_documentary(text: str) -> bool:
    return bool(NARRATOR_RE.search(text)) or len(DOC_MARKER_RE.findall(text)) >= 2


def analyse_script(text: str) -> dict:
    """Describe the script and list formatting problems. needs_format is True
    when the script would voice the wrong things or make poor scenes as-is."""
    stripped = text.strip()
    words = len(stripped.split())
    result = {
        "kind": "documentary" if is_documentary(text) else "plain",
        "issues": [],
        "needs_format": False,
        "can_format": True,
        "word_count": words,
        "est_minutes": round(words / WORDS_PER_MINUTE, 1),
        "scene_count": 0,
    }
    if not stripped:
        result["issues"].append("The file is empty - there's nothing to narrate.")
        result["can_format"] = False
        return result

    if result["kind"] == "documentary":
        n_markers = len(DOC_MARKER_RE.findall(text))
        result["issues"].append(
            f"It contains {n_markers} documentary directions ([VISUAL], NARRATOR:, "
            f"CHAPTER headings and so on) that would be read out loud.")
        narration, blocks = prepare_script.clean_script(text)
        if not narration:
            result["issues"].append(
                "No narration was found under a NARRATOR: label, so formatting "
                "would leave nothing to voice.")
            result["can_format"] = False
        else:
            result["scene_count"] = len(prepare_script.group_into_scenes(narration, 2))
            n_shots = sum(len(b) for b in blocks)
            if n_shots:
                result["notes"] = (f"Its {len(blocks)} [VISUAL] blocks ({n_shots} shots) "
                                   f"will be kept as the prompts for the AI visuals.")
        result["needs_format"] = True
        _note_music(text, result)
        return result

    lines = text.split("\n")
    headings = sum(1 for l in lines if HEADING_RE.match(l))
    bullets = sum(1 for l in lines if BULLET_RE.match(l))
    brackets = sum(1 for l in lines if l.strip() and BRACKET_LINE_RE.match(l))
    if headings:
        result["issues"].append(f"{headings} heading line(s) (starting with #) would be read out loud.")
    if bullets:
        result["issues"].append(f"{bullets} bullet or numbered line(s) would be read out with their markers.")
    if brackets:
        result["issues"].append(f"{brackets} line(s) in brackets look like notes and would be read out loud.")

    scenes = [s for s in re.split(r"\n\s*\n", stripped) if s.strip()]
    result["scene_count"] = len(scenes)
    if len(scenes) == 1 and len(_split_sentences(scenes[0])) > 3:
        result["issues"].append(
            "There are no blank lines between scenes, so the whole script would "
            "become one scene with one clip looping the entire time.")
    else:
        long_scenes = [s for s in scenes if len(s.split()) > MAX_SCENE_WORDS]
        if long_scenes:
            result["issues"].append(
                f"{len(long_scenes)} of {len(scenes)} scenes are longer than "
                f"{MAX_SCENE_WORDS} words. Each AI clip is only ~5 seconds, so "
                f"those clips would loop several times.")

    result["needs_format"] = bool(result["issues"])
    _note_music(text, result)
    return result


def _note_music(text: str, result: dict):
    import music
    import onscreen
    shown = onscreen.extract_text_cues(text)
    if shown:
        result["notes"] = (result.get("notes", "") + f" {len(shown)} piece{'s' if len(shown) != 1 else ''} "
                           f"of on-screen text (titles, dates, places) will be drawn over the video, "
                           f"sharp and readable.").strip()
    cues = music.extract_cues(text)
    if not cues:
        return
    featured = sum(1 for c in cues if c["kind"] == "featured")
    msg = (f"{len(cues)} music direction{'s' if len(cues) != 1 else ''} will be followed with songs "
           f"from your Music library" + (f" ({featured} where the music plays on its own)." if featured else "."))
    result["notes"] = (result.get("notes", "") + " " + msg).strip()


# ------------------------------------------------------------- formatting --

def _format_plain(text: str, max_sentences: int = 2) -> list:
    """Clean a plain script and split it into short scenes. Paragraph breaks
    are respected (a scene never runs across two paragraphs)."""
    import music
    import onscreen
    kept = []
    for line in text.split("\n"):
        if HEADING_RE.match(line) or (line.strip() and BRACKET_LINE_RE.match(line)) or \
                music.is_cue_line(line, True) or onscreen.is_text_line(line):
            kept.append("")  # titles and notes aren't narration - and scenes break there
            continue
        kept.append(BULLET_RE.sub("", line))
    paragraphs = [p for p in re.split(r"\n\s*\n", "\n".join(kept)) if p.strip()]

    scenes = []
    for para in paragraphs:
        chunk = []
        for sentence in _split_sentences(para):
            if chunk and (len(chunk) >= max_sentences or
                          len(" ".join(chunk + [sentence]).split()) > MAX_SCENE_WORDS):
                scenes.append(" ".join(chunk))
                chunk = []
            chunk.append(sentence)
        if chunk:
            scenes.append(" ".join(chunk))
    return scenes


def format_script(text: str, lines_per_scene: int = 2,
                  style: str = prepare_script.DEFAULT_STYLE) -> dict:
    """Returns {"text": pipeline-ready script, "prompts": list or None,
    "scenes": [...], "kind": ...}. prompts is a per-scene visual prompt list
    for documentary scripts, None for plain ones (their narration is used)."""
    if is_documentary(text):
        narration, blocks = prepare_script.clean_script(text)
        grouped = prepare_script.group_into_scenes(narration, lines_per_scene)
        scenes = [t for t, _ in grouped]
        prompts = prepare_script.build_visual_prompts(grouped, blocks, style)
        kind = "documentary"
    else:
        scenes = _format_plain(text, max_sentences=lines_per_scene)
        prompts = None
        kind = "plain"
    import music
    import onscreen
    cues = music.locate_cues(music.extract_cues(text), scenes)
    text_cues = onscreen.locate(onscreen.extract_text_cues(text), scenes)
    return {"text": "\n\n".join(scenes), "prompts": prompts, "scenes": scenes, "kind": kind,
            "music_cues": cues, "text_cues": text_cues}
