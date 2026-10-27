"""
Step 0 (optional): Raw documentary/shooting script -> Clean pipeline script
                                                    + per-scene visual prompts

Scripts written for documentary narration often include formatting the
TTS should never speak out loud: [VISUAL] direction blocks, NARRATOR:
labels, CHAPTER headers, [PAUSE] markers, ON SCREEN: text, etc. This
keeps only the spoken narrator lines, grouped into scene-sized chunks
separated by blank lines - exactly the format tts_kokoro.py expects.

It also keeps the [VISUAL] directions instead of throwing them away.
Each scene is paired with a shot from the [VISUAL] block it sits under,
and those prompts are written to a sidecar file next to the clean script:

    clean_script.txt            <- what gets voiced
    clean_script.visuals.json   <- what Wan2.1 is asked to draw, one per scene

fetch_media.py picks the sidecar up automatically, so each scene is
voiced from its narration but generated from its visual direction. The
JSON is plain text - open it and rewrite any prompt you don't like
before starting a long run.

Scenes never straddle two [VISUAL] blocks (so a scene is never voiced in
one chapter but drawn from the next). When one block covers several
scenes, they take its shots in turn - "Fog." / "A sailing ship
drifting." / "Crew members looking through binoculars." - rather than
all repeating the same prompt.

Usage:
    python prepare_script.py "The Mary Celeste.txt" --out clean_script.txt
    python prepare_script.py raw.txt --out clean.txt --lines-per-scene 2
    python prepare_script.py raw.txt --out clean.txt --style "black and white archival film"
"""
import os
import re
import json
import argparse

# Bracket tags that START a non-narrated section (everything after these,
# until the next state-changing marker, is direction/on-screen text, not speech)
SKIP_SECTION_RE = re.compile(r"^\[\s*(VISUAL|OPENING|ENDING)\b.*\]$", re.IGNORECASE)
VISUAL_TAG_RE = re.compile(r"^\[\s*VISUAL\b.*\]$", re.IGNORECASE)

# Bracket tags that are just inline markers - remove the line, but don't
# change whether we're currently in a narrated section or not
NEUTRAL_BRACKET_RE = re.compile(r"^\[.*\]$")

NARRATOR_LABEL_RE = re.compile(r"^NARRATOR:?$", re.IGNORECASE)
ON_SCREEN_LABEL_RE = re.compile(r"^ON SCREEN:?$", re.IGNORECASE)
CHAPTER_HEADER_RE = re.compile(r"^CHAPTER\s+\d+\b.*$", re.IGNORECASE)
NUMBERED_LIST_RE = re.compile(r"^\d+\.\s")

DEFAULT_STYLE = ("cinematic historical documentary footage, 19th century, "
                 "realistic, natural lighting")

# Directions that aren't pictures - sound cues, black screens, on-screen text,
# route labels ("New York -> Genoa"). A video model would try to draw these
# literally, so they're left out of the prompts.
NON_VISUAL_RE = re.compile(
    r"\b(sound|sounds|music|audio|ambience|ambient|silence|silent|narrat\w*|"
    r"voice\w*|black screen|fade\w*|subscribe|caption\w*|title card|"
    r"on[- ]screen|names? appearing)\b|→|->",
    re.IGNORECASE)

# When a [VISUAL] block has fewer shots than the scenes under it, shots get
# reused - pairing each reuse with a different framing keeps the clips from
# looking identical.
CAMERA_VARIATIONS = [
    "wide establishing shot, slow pan",
    "medium shot, slow push-in",
    "close-up detail shot",
    "low angle shot, slow tilt up",
    "aerial view, slow drift",
    "over-the-shoulder shot, handheld",
]


def is_all_caps_heading(stripped: str) -> bool:
    if len(stripped.split()) > 8:
        return False
    return stripped == stripped.upper() and any(c.isalpha() for c in stripped) \
        and not any(c.islower() for c in stripped)


def clean_script(raw_text: str) -> tuple:
    """Returns (narration, visual_blocks):
      narration      - list of (spoken_line, block_index, music_cue_count); block_index
                       says which [VISUAL] block the line sits under
                       (-1 if there was no [VISUAL] block before it)
      visual_blocks  - list of lists of shot descriptions, one list per block
    """
    import music  # music cues are directions too - and a scene never runs across one
    import onscreen

    lines = raw_text.split("\n")
    narration = []
    visual_blocks = []
    state = "skip"  # start in 'skip' so any preamble before the first marker is dropped
    cue_seq = 0

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if music.is_cue_line(stripped, state == "narration"):
            cue_seq += 1
            continue
        if onscreen.is_text_line(stripped):
            continue   # on-screen text is drawn over the video, never spoken or AI-drawn

        if VISUAL_TAG_RE.match(stripped):
            visual_blocks.append([])
            state = "visual"
            # One-line form: [VISUAL: a lighthouse at dusk] - the text is the shot
            inline = re.sub(r"^\[\s*VISUAL\s*[:\-]?", "", stripped, flags=re.IGNORECASE)[:-1].strip()
            if inline and not NON_VISUAL_RE.search(inline):
                visual_blocks[-1].append(inline)
            continue
        if SKIP_SECTION_RE.match(stripped):
            state = "skip"
            continue
        if NARRATOR_LABEL_RE.match(stripped):
            state = "narration"
            continue
        if ON_SCREEN_LABEL_RE.match(stripped):
            state = "skip"
            continue
        if NEUTRAL_BRACKET_RE.match(stripped):
            continue  # e.g. [PAUSE], [FADE TO BLACK], [END] - remove line, keep current state
        if CHAPTER_HEADER_RE.match(stripped):
            continue
        if NUMBERED_LIST_RE.match(stripped):
            # In a [VISUAL] block, numbered items are shots worth keeping
            # ("1. Explosion / fumes"); anywhere else they're on-screen text.
            if state == "visual":
                visual_blocks[-1].append(NUMBERED_LIST_RE.sub("", stripped))
            continue
        if is_all_caps_heading(stripped):
            continue

        if state == "narration":
            narration.append((stripped, len(visual_blocks) - 1, cue_seq))
        elif state == "visual" and not NON_VISUAL_RE.search(stripped):
            visual_blocks[-1].append(stripped)

    return narration, visual_blocks


def group_into_scenes(narration: list, lines_per_scene: int = 4) -> list:
    """Group spoken lines into scenes of up to lines_per_scene lines, starting
    a new scene whenever the [VISUAL] block changes. Returns a list of
    (scene_text, block_index)."""
    scenes = []
    chunk, chunk_block, chunk_key = [], None, None
    for item in narration:
        text, block = item[0], item[1]
        key = tuple(item[1:])   # (block, music cue count): split when either changes
        if chunk and (len(chunk) >= lines_per_scene or key != chunk_key):
            scenes.append((" ".join(chunk), chunk_block))
            chunk = []
        if not chunk:
            chunk_block, chunk_key = block, key
        chunk.append(text)
    if chunk:
        scenes.append((" ".join(chunk), chunk_block))
    return scenes


def build_visual_prompts(scenes: list, visual_blocks: list, style: str) -> list:
    """One Wan2.1 prompt per scene. Scenes under the same [VISUAL] block take
    its shots in turn. Scenes with no [VISUAL] block fall back to their own
    narration text, so every scene still gets a prompt."""
    prompts = []
    position_in_block = {}
    last_shots = []
    for scene_text, block in scenes:
        shots = visual_blocks[block] if 0 <= block < len(visual_blocks) else []
        if not shots:
            # Block had only non-visual cues (e.g. "Black screen." / "Sound of
            # waves.") - reuse the previous block's shots so the look carries on.
            shots = last_shots
        else:
            last_shots = shots
        if shots:
            k = position_in_block.get(block, 0)
            position_in_block[block] = k + 1
            shot = shots[k % len(shots)].rstrip(". ")
            camera = CAMERA_VARIATIONS[k % len(CAMERA_VARIATIONS)]
            parts = [shot, camera, style]
        else:
            parts = [scene_text.rstrip(". "), style]  # nothing to go on - fall back to narration
        prompts.append(". ".join(p for p in parts if p))
    return prompts


def visuals_path_for(script_path: str) -> str:
    """clean_script.txt -> clean_script.visuals.json (shared with fetch_media.py)"""
    return os.path.splitext(script_path)[0] + ".visuals.json"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", help="Path to the raw documentary/shooting script")
    parser.add_argument("--out", default="clean_script.txt")
    parser.add_argument("--lines-per-scene", type=int, default=4,
                         help="Max spoken lines per scene (default 4). Use 2 for "
                              "Wan2.1, whose clips are only ~5 seconds long.")
    parser.add_argument("--style", default=DEFAULT_STYLE,
                         help="Look/style text added to every visual prompt. "
                              "Pass --style \"\" to add nothing.")
    args = parser.parse_args()

    with open(args.input, "r", encoding="utf-8-sig") as f:
        raw_text = f.read()

    narration, visual_blocks = clean_script(raw_text)
    scenes = group_into_scenes(narration, args.lines_per_scene)
    prompts = build_visual_prompts(scenes, visual_blocks, args.style)

    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n\n".join(text for text, _ in scenes))

    import music
    import onscreen
    cues = music.locate_cues(music.extract_cues(raw_text), [t for t, _ in scenes])
    music.save_cues(args.out, cues)
    onscreen.save(args.out, onscreen.locate(onscreen.extract_text_cues(raw_text), [t for t, _ in scenes]))

    visuals_path = visuals_path_for(args.out)
    with open(visuals_path, "w", encoding="utf-8") as f:
        json.dump(prompts, f, indent=2, ensure_ascii=False)

    from_directions = sum(1 for _, b in scenes if 0 <= b < len(visual_blocks)
                          and visual_blocks[b])
    print(f"[Prepare] Extracted {len(narration)} narration lines -> "
          f"{len(scenes)} scenes")
    print(f"[Prepare] Clean script written to {args.out}")
    print(f"[Prepare] Visual prompts written to {visuals_path} "
          f"({from_directions}/{len(scenes)} from [VISUAL] directions)")
    print(f"[Prepare] Music cues written to {music.cues_path_for(args.out)} "
          f"({len(cues)} found)")
    print(f"[Prepare] Review both before running the pipeline - you can edit "
          f"any prompt in the .visuals.json file by hand.")


if __name__ == "__main__":
    main()
