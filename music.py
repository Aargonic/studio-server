"""
Music for generated videos.

You keep your own songs in the music\\ folder (Studio's Music library adds
them for you). Each song is tagged with moods - "cinematic", "tense",
"calm" and so on. Tags are guessed from the file name and can be changed
in Studio.

The script decides where music goes. Lines like these are music cues:

    [MUSIC: soft piano in the background]
    (Tense strings build)
    Cinematic music playing.            <- inside a [VISUAL]/[OPENING] block
    MUSIC: "Ocean Waves"                <- a specific song from your library
    [Music fades out]

Two kinds of cue:
  background - the song plays softly under the narration, from that point
               until the next music cue (or a "music stops" cue, or the end).
  featured   - there's no narration in that part of the script (or the cue
               says "no narration", "music swells", "for 8 seconds"...). The
               video pauses the narration and the song plays at full volume
               over the pictures, then sinks under the next narration.

The more a cue says, the better the pick: moods ("tense", "sad",
"uplifting"), instruments ("piano", "strings", "drums"), how loud ("softly",
"swells") and how long ("for 10 seconds") are all used. Naming a song from
your library in quotes plays exactly that song.

This module:
  extract_cues(raw_text)          - find music cues in a raw script
  locate_cues(cues, scenes)       - pin each cue to a scene of the clean script
  load_library(music_dir)         - your songs and their mood tags
  plan(cues, n_scenes, library)   - which song plays where, plus pauses to add
  timed_segments(...) / mix(...)  - build and mix the music into the video
"""
import os
import re
import json
import shutil
import subprocess

MUSIC_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".flac", ".opus", ".wma")
DEFAULT_MUSIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "music")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

# mood key -> (label, words that suggest it, in a cue or a song's file name)
MOODS = {
    "cinematic": ("Cinematic", ["cinematic", "epic", "orchestral", "orchestra", "trailer", "score",
                                "film", "movie", "choir", "heroic", "grand", "sweeping"]),
    "dramatic": ("Dramatic", ["dramatic", "drama", "intense", "powerful", "swell", "swells",
                              "climax", "climactic", "crescendo", "building", "builds"]),
    "tense": ("Tense", ["tense", "tension", "suspense", "suspenseful", "thriller", "nervous",
                        "anxious", "uneasy", "pulsing", "ticking", "urgent"]),
    "dark": ("Dark", ["dark", "eerie", "creepy", "haunting", "haunted", "sinister", "horror",
                      "spooky", "ominous", "menacing", "grim", "ghostly", "unsettling"]),
    "mysterious": ("Mysterious", ["mysterious", "mystery", "enigmatic", "curious", "intrigue",
                                  "puzzling", "unknown", "strange", "wonder"]),
    "sad": ("Sad", ["sad", "melancholy", "melancholic", "somber", "sombre", "emotional",
                    "tragic", "mournful", "grief", "sorrow", "reflective", "bittersweet",
                    "lament", "heartbreaking"]),
    "calm": ("Calm", ["calm", "soft", "gentle", "peaceful", "relaxing", "relaxed", "quiet",
                      "tranquil", "serene", "piano", "acoustic", "lofi", "lo-fi", "chill",
                      "soothing", "light"]),
    "uplifting": ("Uplifting", ["uplifting", "hopeful", "inspiring", "inspirational",
                                "triumphant", "happy", "upbeat", "cheerful", "bright",
                                "joyful", "positive", "victory", "celebration", "fun"]),
    "action": ("Action", ["action", "fast", "energetic", "driving", "chase", "battle",
                          "fight", "drums", "percussion", "adrenaline", "rock", "aggressive"]),
    "romantic": ("Romantic", ["romantic", "romance", "love", "tender", "intimate", "warm"]),
    "ambient": ("Ambient", ["ambient", "atmospheric", "atmosphere", "drone", "pad", "pads",
                            "texture", "soundscape", "synth", "background"]),
    "period": ("Historical", ["historical", "period", "classical", "baroque", "folk",
                              "shanty", "sea", "victorian", "medieval", "old", "antique",
                              "violin", "fiddle", "harp"]),
}

# How loud the music is, in dB relative to the narration's loudness (every
# song is measured first, so loud and quiet songs end up alike), while the
# narrator is speaking ("under") and while they aren't ("open").
LEVELS = {
    "background": {"under": -20.0, "open": -13.0},
    "featured": {"under": -18.0, "open": -1.0},
    "featured_soft": {"under": -20.0, "open": -7.0},
    # sound effects / ambience made on the cluster: present between lines, tucked under the voice
    "sfx": {"under": -21.0, "open": -11.0},
}
SFX_OFFSETS = {"low": -5.0, "medium": 0.0, "high": 4.0}
DEFAULT_INTERLUDE = 6.0

# ---------------------------------------------------------------- cues --

_STRONG_MUSIC = r"music|soundtrack|score|song|melody|tune|instrumental|orchestral|orchestra"
STRONG_MUSIC_RE = re.compile(rf"\b({_STRONG_MUSIC})\b", re.IGNORECASE)
ANY_MUSIC_RE = re.compile(
    rf"\b({_STRONG_MUSIC}|piano|strings|violins?|cello|choir|drums|percussion|synth|guitar|"
    r"theme|beat)\b", re.IGNORECASE)
MUSIC_LABEL_RE = re.compile(r"^\s*(music|song|track|soundtrack|score)\s*[:\-–]\s*(.*)$", re.IGNORECASE)
STOP_RE = re.compile(
    rf"\b({_STRONG_MUSIC}|piano|strings|theme)\b[^.\]\)]*?\b(stops?|ends?|fades?(?:\s+(?:out|away))?|"
    r"cuts?(?:\s+(?:out|off))?|dies(?:\s+(?:away|down))?|out)\b|^\W*(silence|no music|music out)\W*$",
    re.IGNORECASE)
FEATURED_RE = re.compile(
    r"\b(no narration|without narration|no voice ?over|music only|instrumental break|"
    r"swells?|rises?|crescendo|full volume|loud(?:ly)?|booming|blasts?|interlude|intro|outro|"
    r"title (?:music|theme)|opening (?:music|theme)|main theme|plays? (?:out|alone))\b"
    r"|\bfor\s+\d+(?:\.\d+)?\s*(?:s|sec|secs|seconds)\b",
    re.IGNORECASE)
SOFT_RE = re.compile(
    r"\b(background|softly|soft|quiet(?:ly)?|low|gentle|gently|subtle|subtly|faint(?:ly)?|"
    r"under(?:neath)?|lightly|barely|distant|muted)\b", re.IGNORECASE)
SECONDS_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:s|sec|secs|seconds)\b", re.IGNORECASE)
QUOTED_RE = re.compile(r"[\"“”'‘’]([^\"“”]{2,80})[\"“”'‘’]")


def detect_moods(text: str) -> list:
    words = set(re.findall(r"[a-z][a-z\-]+", (text or "").lower()))
    return [key for key, (_, kws) in MOODS.items() if words & set(kws)]


def _cue_body(line: str) -> str:
    s = line.strip()
    if (s.startswith("[") and s.endswith("]")) or (s.startswith("(") and s.endswith(")")):
        s = s[1:-1].strip()
    return s


def is_cue_line(line: str, in_narration: bool) -> bool:
    """Is this line a music direction? Narration lines only count when the
    whole line is in brackets, so a narrator saying "music" isn't a cue."""
    s = line.strip()
    if not s:
        return False
    bracketed = (s[0] == "[" and s[-1] == "]") or (s[0] == "(" and s[-1] == ")")
    if MUSIC_LABEL_RE.match(_cue_body(s)):
        return True
    if bracketed:
        return bool(ANY_MUSIC_RE.search(s)) or bool(re.fullmatch(r"\W*silence\W*", _cue_body(s), re.I))
    if in_narration:
        return False
    if STRONG_MUSIC_RE.search(s) or STOP_RE.search(s):
        return True
    # "Tense strings build." - an instrument plus a mood or a music verb
    return bool(ANY_MUSIC_RE.search(s)) and (bool(detect_moods(s)) or bool(re.search(
        r"\b(build|builds|plays?|playing|swells?|rises?|kicks? in|begins?|starts?|fades?)\b", s, re.I)))


def describe_cue(text: str) -> dict:
    """What a cue asks for: kind, moods, loudness, length, a named song."""
    body = _cue_body(text)
    m = MUSIC_LABEL_RE.match(body)
    detail = m.group(2) if m else body
    title = None
    q = QUOTED_RE.search(detail)
    if q:
        title = q.group(1).strip()
    elif m and detail and not detect_moods(detail) and not STOP_RE.search(detail) \
            and len(detail.split()) <= 8:
        title = detail.strip(" .")  # "MUSIC: Ocean Waves" names a song
    seconds = None
    s = SECONDS_RE.search(body)
    if s:
        seconds = max(2.0, min(60.0, float(s.group(1))))
    elif re.search(r"\b(brief(ly)?|short|quick|sting)\b", body, re.I):
        seconds = 4.0
    elif re.search(r"\b(long|extended|lingers?)\b", body, re.I):
        seconds = 10.0
    return {
        "text": text.strip(),
        "stop": bool(STOP_RE.search(body)) and not re.search(r"\b(starts?|begins?|plays?|kicks in)\b", body, re.I),
        "explicit_featured": bool(FEATURED_RE.search(body)),
        "soft": bool(SOFT_RE.search(body)),
        "moods": detect_moods(body),
        "seconds": seconds,
        "title": title,
    }


def extract_cues(raw_text: str) -> list:
    """Find every music cue in a raw script, in order. Each cue records the
    narration line that follows it (next_line), so it can be pinned to a
    scene of the formatted script, whatever way that was split up."""
    import prepare_script as ps

    lines = raw_text.replace("\r\n", "\n").split("\n")
    documentary = any(ps.NARRATOR_LABEL_RE.match(l.strip()) or ps.VISUAL_TAG_RE.match(l.strip())
                      for l in lines)
    narration = []       # (text, section)
    cues = []
    section = 0
    state = "skip" if documentary else "narration"

    for line in lines:
        s = line.strip()
        if not s:
            continue
        in_narr = state == "narration"
        if is_cue_line(s, in_narr):
            cue = describe_cue(s)
            cue.update(at=len(narration), section=section)
            cues.append(cue)
            continue
        if documentary:
            if ps.VISUAL_TAG_RE.match(s) or ps.SKIP_SECTION_RE.match(s):
                section += 1
                state = "visual" if ps.VISUAL_TAG_RE.match(s) else "skip"
                continue
            if ps.NARRATOR_LABEL_RE.match(s):
                state = "narration"
                continue
            if ps.ON_SCREEN_LABEL_RE.match(s):
                state = "skip"
                continue
            if ps.NEUTRAL_BRACKET_RE.match(s) or ps.NUMBERED_LIST_RE.match(s):
                continue
            if ps.CHAPTER_HEADER_RE.match(s) or ps.is_all_caps_heading(s):
                section += 1
                continue
            if state == "narration":
                narration.append((s, section))
        else:
            if re.match(r"^\s*#{1,6}\s+\S", s) or (s[0] in "[(" and s[-1] in "])"):
                if s.startswith("#"):
                    section += 1
                continue
            narration.append((re.sub(r"^\s*([-*•]|\d+[.)])\s+", "", s), section))

    out = []
    for cue in cues:
        at, sec = cue.pop("at"), cue.pop("section")
        next_line = narration[at][0] if at < len(narration) else None
        speaks_here = at < len(narration) and narration[at][1] == sec
        if cue["stop"]:
            kind = "stop"
        elif cue["explicit_featured"] or not speaks_here:
            kind = "featured"
        else:
            kind = "background"
        until_line = None
        if kind == "featured" and at < len(narration):
            # Plays out alone, then carries on under the next stretch of
            # narration (that section) and fades away at the one after.
            first_sec = narration[at][1]
            k = next((j for j in range(at, len(narration)) if narration[j][1] != first_sec), None)
            until_line = narration[k][0] if k is not None else None
            cue["until_end"] = k is None
        cue.pop("explicit_featured")
        cue.update(kind=kind, next_line=next_line, until_line=until_line)
        if kind == "featured" and cue["seconds"] is None:
            cue["seconds"] = DEFAULT_INTERLUDE
        out.append(cue)
    return out


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _find_scene(line: str, scenes_norm: list, start: int) -> int:
    """Index of the scene containing this narration line (searching forward)."""
    key = _norm(line)[:80]
    if not key:
        return -1
    for probe in (key, key[:40], key[:20]):
        for i in range(max(0, start), len(scenes_norm)):
            if probe and probe in scenes_norm[i]:
                return i
    return -1


def locate_cues(cues: list, scenes: list) -> list:
    """Pin cues to scenes of the clean script: scene = where the music starts
    (the scene holding the next narration line, or len(scenes) for the very
    end). Cues whose place can't be found are dropped."""
    scenes_norm = [_norm(s) for s in scenes]
    located, pos = [], 0
    for cue in cues:
        c = dict(cue)
        if c.get("next_line") is None:
            c["scene"] = len(scenes)
        else:
            i = _find_scene(c["next_line"], scenes_norm, pos)
            if i < 0:
                continue
            c["scene"] = pos = i
        if c["kind"] == "featured":
            if c.get("until_line"):
                j = _find_scene(c["until_line"], scenes_norm, c["scene"])
                c["until_scene"] = j if j > c["scene"] else len(scenes)
            else:
                c["until_scene"] = len(scenes) if c.get("until_end") else c["scene"]
        located.append({k: v for k, v in c.items() if k not in ("next_line", "until_line", "until_end")})
    return located


def cues_path_for(script_path: str) -> str:
    return os.path.splitext(script_path)[0] + ".music.json"


def save_cues(script_path: str, cues: list):
    with open(cues_path_for(script_path), "w", encoding="utf-8") as f:
        json.dump({"cues": cues}, f, indent=2, ensure_ascii=False)


def load_cues(script_path: str) -> list:
    try:
        with open(cues_path_for(script_path), encoding="utf-8") as f:
            return json.load(f).get("cues", [])
    except (OSError, ValueError, AttributeError):
        return []


# -------------------------------------------------------------- library --

def _ffprobe():
    return shutil.which("ffprobe") or "ffprobe"


def _ffmpeg():
    return shutil.which("ffmpeg") or "ffmpeg"


def audio_duration(path: str) -> float:
    try:
        out = subprocess.run([_ffprobe(), "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", path], capture_output=True, text=True,
                             timeout=30, creationflags=NO_WINDOW)
        return round(float(out.stdout.strip()), 2)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def loudness(path: str, start: float = None, length: float = None) -> float:
    """Integrated loudness (LUFS) of an audio or video file's sound."""
    args = [_ffmpeg(), "-hide_banner", "-nostats"]
    if start is not None:
        args += ["-ss", f"{start:.2f}"]
    if length is not None:
        args += ["-t", f"{length:.2f}"]
    args += ["-i", path, "-vn", "-af", "ebur128=framelog=quiet", "-f", "null", "-"]
    try:
        out = subprocess.run(args, capture_output=True, text=True, errors="replace",
                             timeout=600, creationflags=NO_WINDOW)
        found = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", out.stderr)
        value = float(found[-1]) if found else -23.0
        return value if value > -70 else -23.0
    except (OSError, ValueError, subprocess.SubprocessError):
        return -23.0


def title_from_file(name: str) -> str:
    stem = os.path.splitext(os.path.basename(name))[0]
    stem = re.sub(r"[_]+", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -")
    return stem or name


def load_library(music_dir: str = DEFAULT_MUSIC_DIR) -> list:
    """Every song in the music folder, with its saved (or guessed) moods."""
    os.makedirs(music_dir, exist_ok=True)
    meta_path = os.path.join(music_dir, "library.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        meta = {}
    tracks, changed = [], False
    for name in sorted(os.listdir(music_dir), key=str.lower):
        path = os.path.join(music_dir, name)
        if not os.path.isfile(path) or os.path.splitext(name)[1].lower() not in MUSIC_EXTS:
            continue
        m = meta.get(name) or {}
        mtime = int(os.path.getmtime(path))
        if not m or m.get("mtime") != mtime or not m.get("duration") or "lufs" not in m:
            m = {"title": m.get("title") or title_from_file(name),
                 "moods": m.get("moods") if "moods" in m else detect_moods(title_from_file(name)),
                 "duration": audio_duration(path), "lufs": loudness(path), "mtime": mtime}
            meta[name] = m
            changed = True
        tracks.append({"file": name, "path": path, "title": m["title"],
                       "moods": [x for x in m.get("moods", []) if x in MOODS],
                       "duration": m.get("duration", 0.0), "lufs": m.get("lufs", -14.0)})
    gone = set(meta) - {t["file"] for t in tracks}
    for g in gone:
        meta.pop(g)
        changed = True
    if changed:
        save_library_meta(music_dir, meta)
    return tracks


def save_library_meta(music_dir: str, meta: dict):
    path = os.path.join(music_dir, "library.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def update_track(music_dir: str, file: str, moods=None, title=None):
    load_library(music_dir)  # make sure it's listed
    with open(os.path.join(music_dir, "library.json"), encoding="utf-8") as f:
        meta = json.load(f)
    if file not in meta:
        raise ValueError("That song isn't in the music folder any more.")
    if moods is not None:
        meta[file]["moods"] = [m for m in moods if m in MOODS]
    if title is not None and title.strip():
        meta[file]["title"] = title.strip()[:120]
    save_library_meta(music_dir, meta)


# ------------------------------------------------------------ choosing --

def _title_match(cue: dict, track: dict) -> float:
    want = _norm(cue.get("title") or "")
    text = _norm(cue.get("text") or "")
    have = _norm(track["title"])
    stem = _norm(os.path.splitext(track["file"])[0])
    if want and (want == have or want == stem):
        return 1.0
    if have and len(have) >= 4 and (have in text or stem in text):
        return 0.9
    if want:
        a, b = set(want.split()), set(have.split()) | set(stem.split())
        if a and len(a & b) / len(a) >= 0.6:
            return 0.7
    return 0.0


def pick_track(cue: dict, library: list, used: dict):
    """The best song for a cue: a named song first, then the most shared
    moods. Returns (track, how) with how = "named" | "mood" | "closest"."""
    if not library:
        return None, None
    best, best_score, best_how = None, -1e9, None
    for i, t in enumerate(library):
        tm = _title_match(cue, t)
        shared = len(set(cue.get("moods", [])) & set(t["moods"]))
        score = tm * 100 + shared * 10
        # suit the kind of cue (a small nudge - asked-for moods count far more)
        prefer = ("cinematic", "dramatic") if cue["kind"] == "featured" else ("calm", "ambient")
        score += 3 * len(set(prefer) & set(t["moods"]))
        score -= used.get(t["file"], 0) * 2      # spread songs around
        score -= i * 0.001                       # stable order for ties
        if score > best_score:
            best, best_score = t, score
            best_how = "named" if tm >= 0.7 else ("mood" if shared else "closest")
    return best, best_how


def plan(cues: list, n_scenes: int, library: list, mode: str = "script",
         single_track: str = None) -> dict:
    """Decide which song plays where.
    mode "script": follow the script's cues; "one": one song softly under
    the whole video; "off": nothing.
    Returns {"segments": [...], "pauses": {scene: seconds}} where a pause
    is silence added to the narration before that scene (n_scenes = after
    the last scene) so a featured song can play on its own."""
    segments, pauses = [], {}
    if mode == "off" or n_scenes <= 0:
        return {"segments": [], "pauses": {}}
    if mode == "one":
        track = next((t for t in library if t["file"] == single_track), None) or \
            (library[0] if library and not single_track else None)
        if track:
            segments.append({"kind": "background", "start_scene": 0, "end_scene": n_scenes,
                             "file": track["file"], "path": track["path"], "title": track["title"],
                             "lufs": track.get("lufs", -14.0),
                             "cue": "One song for the whole video", "how": "chosen",
                             "soft": True, "interlude": 0.0})
        return {"segments": segments, "pauses": {}}

    ordered = sorted((c for c in cues if 0 <= c.get("scene", -1) <= n_scenes),
                     key=lambda c: c["scene"])
    used = {}
    for idx, cue in enumerate(ordered):
        if cue["kind"] == "stop":
            continue
        next_start = next((c["scene"] for c in ordered[idx + 1:] if c["scene"] > cue["scene"]),
                          n_scenes)
        # another cue at the same spot after this one (a stop, or a new song)
        same_spot = [c for c in ordered[idx + 1:] if c["scene"] == cue["scene"]]
        stop_here = any(c["kind"] != "featured" for c in same_spot) if cue["kind"] != "featured" \
            else any(c["kind"] in ("stop", "background") for c in same_spot)
        track, how = pick_track(cue, library, used)
        if not track:
            continue
        used[track["file"]] = used.get(track["file"], 0) + 1
        interlude = 0.0
        if cue["kind"] == "featured":
            interlude = float(cue.get("seconds") or DEFAULT_INTERLUDE)
            pauses[cue["scene"]] = max(pauses.get(cue["scene"], 0.0), interlude)
            end = min(cue.get("until_scene", cue["scene"]), next_start)
            if stop_here:
                end = cue["scene"]
        else:
            end = cue["scene"] if stop_here else next_start
        segments.append({"kind": cue["kind"], "start_scene": cue["scene"],
                         "end_scene": max(end, cue["scene"]),
                         "file": track["file"], "path": track["path"], "title": track["title"],
                         "lufs": track.get("lufs", -14.0),
                         "cue": cue["text"], "how": how, "soft": bool(cue.get("soft")),
                         "interlude": interlude})
    return {"segments": segments, "pauses": {int(k): v for k, v in pauses.items()}}


# --------------------------------------------------------------- mixing --

def merge_speech(speech: list, bridge: float = 1.6) -> list:
    """Join narration stretches separated by short gaps, so the music
    doesn't pump up and down between sentences."""
    merged = []
    for a, b in sorted(speech):
        if merged and a - merged[-1][1] <= bridge:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def timed_segments(segments: list, timeline: dict) -> list:
    """Turn scene-based segments into times (seconds) in the finished video.
    timeline = {"starts": [scene start times], "pauses": {scene: secs},
                "total": video length} as written by tts_kokoro."""
    starts = timeline["starts"]
    total = timeline["total"]
    n = len(starts)

    def t_at(scene):
        return starts[scene] if scene < n else total

    def pause_at(scene):
        p = timeline["pauses"]
        return float(p.get(str(scene), p.get(scene, 0.0)) or 0.0)

    out = []
    for i, seg in enumerate(segments):
        s = seg["start_scene"]
        pause = pause_at(s) if seg["kind"] == "featured" else 0.0
        if seg["kind"] == "background" and pause_at(s) and any(
                o["kind"] == "featured" and o["start_scene"] == s for o in segments):
            start_shift = pause_at(s)   # starts once the featured song has played
        else:
            start_shift = 0.0
        if s >= n:  # after the last scene: the tail pause
            start = total - pause
            end = total
        else:
            start = t_at(s) + start_shift
            end = t_at(seg["end_scene"]) if seg["end_scene"] > s else start + pause
        if seg["kind"] == "featured" and seg["end_scene"] <= s:
            end = start + pause + 1.5  # plays out, then fades under the voice
        # overlap the next song a little so changes crossfade
        nxt = segments[i + 1] if i + 1 < len(segments) else None
        if nxt and abs(t_at(nxt["start_scene"]) - end) < 0.05 and end < total:
            end += 1.5
        end = min(end, total)
        if end - start < 0.5:
            continue
        out.append(dict(seg, start=round(start, 3), end=round(end, 3)))
    return out


def _volume_expr(open_level: float, under_level: float, speech: list, start: float, end: float) -> str:
    """ffmpeg volume expression (in the segment's own time t): the song sits
    at under_level while narration plays and open_level when it doesn't,
    with smooth ramps either side."""
    terms = []
    for a, b in speech:
        if b < start - 1 or a > end + 1:
            continue
        a0, b0 = a - start, b - start
        terms.append(f"clip((t-({a0 - 0.6:.3f}))/0.6,0,1)*clip(({b0 + 0.9:.3f}-t)/0.9,0,1)")
    if not terms:
        return f"{open_level:.4f}"
    duck = terms[0]
    for term in terms[1:]:
        duck = f"max({duck},{term})"
    return f"{open_level:.4f}-({open_level - under_level:.4f})*({duck})"


def mix(video_path: str, segments: list, speech: list, out_path: str, proc_holder=None):
    """Mix the timed music segments under the video's narration and level the
    result to YouTube's loudness (-14 LUFS). The picture is copied as-is."""
    if not segments:
        return False
    speech = merge_speech(speech)
    voice_lufs = loudness(video_path) if speech else -20.0
    inputs = ["-i", video_path]
    chains = ["[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[voice]"]
    labels = []
    for k, seg in enumerate(segments, start=1):
        inputs += ["-stream_loop", "-1", "-i", seg["path"]]
        length = seg["end"] - seg["start"]
        if seg["kind"] == "sfx":
            off = SFX_OFFSETS.get(seg.get("level", "medium"), 0.0)
            lv = {"under": LEVELS["sfx"]["under"] + off, "open": LEVELS["sfx"]["open"] + off}
        else:
            lv = LEVELS["background"] if seg["kind"] == "background" else \
                LEVELS["featured_soft" if seg.get("soft") else "featured"]
        fade_in = min(2.0 if seg["kind"] in ("background", "sfx") else 1.2, length / 3)
        fade_out = min(2.5, length / 3)
        match = voice_lufs - float(seg.get("lufs", -14.0))    # dB to bring the song level with the voice
        open_g = 10 ** ((match + lv["open"]) / 20)
        under_g = 10 ** ((match + lv["under"]) / 20)
        expr = _volume_expr(open_g, under_g, speech, seg["start"], seg["end"])
        delay = int(round(seg["start"] * 1000))
        chains.append(
            f"[{k}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{length:.3f},asetpts=PTS-STARTPTS,"
            f"volume='{expr}':eval=frame,"
            f"afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={max(0.0, length - fade_out):.2f}:d={fade_out:.2f},"
            f"adelay={delay}|{delay}[m{k}]")
        labels.append(f"[m{k}]")
    n = len(labels) + 1
    chains.append(f"[voice]{''.join(labels)}amix=inputs={n}:duration=first:normalize=0:dropout_transition=0,"
                  f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    script = ";".join(chains)
    args = [_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", *inputs,
            "-filter_complex", script, "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out_path]
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            errors="replace", creationflags=NO_WINDOW)
    if proc_holder is not None:
        proc_holder["proc"] = proc
    _, err = proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError("Mixing the music failed: " + (err.strip()[-600:] or "unknown error"))
    return True


def describe_plan(segments: list) -> list:
    """Short human-readable lines for logs and the Studio preview."""
    lines = []
    for seg in segments:
        where = f"scene {seg['start_scene'] + 1}"
        what = "plays on its own" if seg["kind"] == "featured" else "softly under the narration"
        lines.append(f"{where}: \"{seg['title']}\" {what} ({seg['cue']})")
    return lines


if __name__ == "__main__":
    import sys
    text = open(sys.argv[1], encoding="utf-8-sig").read()
    for c in extract_cues(text):
        print(c)
