"""
Step (optional, before assembly): Script -> Visuals for each scene

Default mode (AI-primary): Wan2.1, running on a local ComfyUI server, is
the actual visual for every scene. To ground each generation in something
real rather than a blind text prompt, this first pulls a quick reference
photo matching the scene from Pexels -> Pixabay -> Archive.org (in that
order), uploads it to ComfyUI, and feeds it in as the image-to-video
starting frame. Only if ComfyUI can't be reached, or the workflow errors,
does it fall back to using the fetched stock/archive photo directly as
the scene's visual - so you always get a real video, just not always an
AI-generated one.

Legacy mode (--stock-primary): the old behavior - Pexels/Pixabay/Archive.org
stock media is the actual visual, and Wan2.1 only fills in scenes where
none of those sources had a match (pass --comfyui-fallback to enable it
in this mode).

Saves everything into media/ with the correct scene_XXX naming.

Note on sources: this deliberately does NOT scrape news sites, movie
studios, or documentary distributors - that content is copyrighted and
reusing it (especially in monetized video) is real infringement risk,
not a gray area. Archive.org is included because it specifically hosts
genuinely public-domain material, and here it's only ever used either as
a seed image Wan2.1 reinterprets, or as a last-resort fallback.

Setup:
1. ComfyUI running locally with Wan2.1 already set up (the I2V workflow
   for AI-primary mode, since it takes a starting image; T2V works too
   if you skip reference seeding with --no-reference). Export your
   working workflow via ComfyUI's "Save (API Format)" option as
   wan_i2v_workflow.json (or pass --comfyui-workflow).
2. Pexels: sign up free at https://www.pexels.com/api/
3. Pixabay (optional second source): sign up free at https://pixabay.com/api/docs/
4. Archive.org needs no API key.
Set keys as environment variables:
     Windows (PowerShell):
       $env:PEXELS_API_KEY = "your_pexels_key"
       $env:PIXABAY_API_KEY = "your_pixabay_key"
     Mac/Linux:
       export PEXELS_API_KEY="your_pexels_key"
       export PIXABAY_API_KEY="your_pixabay_key"
   (or pass --api-key / --pixabay-api-key on the command line)

Usage:
    python fetch_media.py example_script.txt                  # AI-primary (default), image-seeded Wan2.1
    python fetch_media.py example_script.txt --no-reference    # AI-primary, blind text-to-video (no seed image)
    python fetch_media.py example_script.txt --stock-primary   # legacy: stock media is the visual, no AI generation
    python fetch_media.py example_script.txt --stock-primary --comfyui-fallback  # legacy + AI fills the gaps
"""
import os
import sys
import glob
import re
import time
import argparse
import requests

from styles import apply_style, DEFAULT_STYLE


def load_scenes(script_path: str) -> list:
    """Same scene split as tts_kokoro.py (paragraphs separated by blank lines).
    Kept here so this module doesn't need to load the TTS model to import."""
    with open(script_path, "r", encoding="utf-8-sig") as f:
        raw = f.read()
    return [s.strip() for s in raw.split("\n\n") if s.strip()]

PEXELS_PHOTO_URL = "https://api.pexels.com/v1/search"
PEXELS_VIDEO_URL = "https://api.pexels.com/videos/search"
PIXABAY_PHOTO_URL = "https://pixabay.com/api/"
PIXABAY_VIDEO_URL = "https://pixabay.com/api/videos/"
ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
ARCHIVE_METADATA_URL = "https://archive.org/metadata/{identifier}"

# Small stopword list so the search query focuses on meaningful words
STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "at",
    "is", "are", "was", "were", "be", "been", "being", "it", "its",
    "this", "that", "these", "those", "with", "for", "as", "by", "from",
    "have", "has", "had", "do", "does", "did", "will", "would", "could",
    "should", "can", "you", "your", "we", "our", "i", "he", "she", "they",
    "each", "into", "out", "up", "down", "not", "no", "so", "if", "then",
    "just", "how", "what", "when", "where", "why", "ever", "wondered",
}


def extract_query(text: str, max_words: int = 5) -> str:
    """Pull the most meaningful words out of a scene's narration text
    to use as an image/video search query."""
    words = [w.strip(".,!?;:\"'").lower() for w in text.split()]
    keywords = [w for w in words if w and w not in STOPWORDS and len(w) > 2]
    if not keywords:
        keywords = words
    return " ".join(keywords[:max_words])


# Stock items already used in this run, so a video never shows the same clip twice
USED = set()


def _fresh(results: list, key) -> dict | None:
    for r in results:
        if key(r) not in USED:
            USED.add(key(r))
            return r
    return results[0] if results else None


def search_pexels_photo(query: str, api_key: str) -> str | None:
    resp = requests.get(
        PEXELS_PHOTO_URL,
        headers={"Authorization": api_key},
        params={"query": query, "per_page": 10, "orientation": "landscape"},
    )
    resp.raise_for_status()
    hit = _fresh(resp.json().get("photos", []), lambda r: ("pexels-photo", r.get("id")))
    return hit["src"]["large2x"] if hit else None


def search_pexels_video(query: str, api_key: str) -> str | None:
    resp = requests.get(
        PEXELS_VIDEO_URL,
        headers={"Authorization": api_key},
        params={"query": query, "per_page": 10, "orientation": "landscape"},
    )
    resp.raise_for_status()
    hit = _fresh(resp.json().get("videos", []), lambda r: ("pexels-video", r.get("id")))
    if not hit:
        return None
    # pick a reasonably sized file (avoid 4K to keep downloads/processing fast)
    files = sorted(hit["video_files"], key=lambda f: f.get("width", 0))
    for f in files:
        if f.get("width", 0) >= 1280:
            return f["link"]
    return files[-1]["link"] if files else None


def search_pixabay_photo(query: str, api_key: str) -> str | None:
    resp = requests.get(
        PIXABAY_PHOTO_URL,
        params={"key": api_key, "q": query, "per_page": 10,
                "image_type": "photo", "orientation": "horizontal", "safesearch": "true"},
    )
    resp.raise_for_status()
    hit = _fresh(resp.json().get("hits", []), lambda r: ("pixabay-photo", r.get("id")))
    return hit["largeImageURL"] if hit else None


def search_pixabay_video(query: str, api_key: str) -> str | None:
    resp = requests.get(
        PIXABAY_VIDEO_URL,
        params={"key": api_key, "q": query, "per_page": 10, "safesearch": "true"},
    )
    resp.raise_for_status()
    hit = _fresh(resp.json().get("hits", []), lambda r: ("pixabay-video", r.get("id")))
    if not hit:
        return None
    videos = hit["videos"]
    # prefer 'large', fall back through the available sizes
    for size in ("large", "medium", "small", "tiny"):
        if size in videos and videos[size].get("url"):
            return videos[size]["url"]
    return None


def search_archive_org(query: str, media_type: str) -> str | None:
    """Search Archive.org for public-domain footage/images. Restricted to
    items explicitly marked as public domain or Creative Commons licensed
    to stay on the safe, legally-reusable side."""
    mediatype_filter = "movies" if media_type == "video" else "image"
    resp = requests.get(
        ARCHIVE_SEARCH_URL,
        params={
            "q": f'{query} AND mediatype:{mediatype_filter} '
                 f'AND (licenseurl:*publicdomain* OR licenseurl:*creativecommons*)',
            "fl[]": "identifier",
            "rows": 3,
            "output": "json",
        },
    )
    resp.raise_for_status()
    docs = resp.json().get("response", {}).get("docs", [])
    if not docs:
        return None

    identifier = docs[0]["identifier"]
    meta_resp = requests.get(ARCHIVE_METADATA_URL.format(identifier=identifier))
    meta_resp.raise_for_status()
    files = meta_resp.json().get("files", [])

    wanted_exts = (".mp4", ".ogv") if media_type == "video" else (".jpg", ".jpeg", ".png")
    candidates = [f for f in files if f.get("name", "").lower().endswith(wanted_exts)]
    if not candidates:
        return None
    # prefer the largest file (usually best quality) among reasonable-sized ones
    candidates.sort(key=lambda f: int(f.get("size", 0) or 0), reverse=True)
    best = candidates[0]
    return f"https://archive.org/download/{identifier}/{best['name']}"


def download(url: str, out_path: str):
    resp = requests.get(url, stream=True)
    resp.raise_for_status()
    with open(out_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            f.write(chunk)


def fetch_reference_photo(query: str, api_key: str, pixabay_api_key: str,
                           use_archive: bool, out_path: str) -> tuple:
    """Try Pexels -> Pixabay -> Archive.org for a single reference photo
    (not the final visual - just something real to ground the AI
    generation in). Returns (out_path, source_name) or (None, None)."""
    url, source = None, None

    if api_key:
        try:
            url = search_pexels_photo(query, api_key)
            if url:
                source = "Pexels"
            if url is None:
                broader = " ".join(query.split()[:2])
                url = search_pexels_photo(broader, api_key)
                if url:
                    source = "Pexels (broader query)"
        except requests.HTTPError:
            pass

    if url is None and pixabay_api_key:
        try:
            url = search_pixabay_photo(query, pixabay_api_key)
            if url:
                source = "Pixabay"
        except requests.HTTPError:
            pass

    if url is None and use_archive:
        try:
            url = search_archive_org(query, "photo")
            if url:
                source = "Archive.org (public domain)"
        except requests.HTTPError:
            pass

    if url is None:
        return None, None

    try:
        download(url, out_path)
        return out_path, source
    except requests.HTTPError:
        return None, None


def upload_image_to_comfyui(image_path: str, comfyui_url: str) -> str | None:
    """Upload a local image to ComfyUI's input folder so a LoadImage node
    can reference it by filename."""
    try:
        with open(image_path, "rb") as f:
            resp = requests.post(f"{comfyui_url}/upload/image",
                                  files={"image": f}, data={"overwrite": "true"})
        resp.raise_for_status()
        return resp.json()["name"]
    except Exception as e:
        print(f"[Media]   Failed to upload reference image to ComfyUI: {e}")
        return None


# Video models can't spell: any writing they draw comes out as squiggles. So
# writing is pushed out of every clip (real text is added afterwards by the
# assembler, crisp and readable - see on-screen text in assemble_video.py).
NO_TEXT_NEGATIVE = ("text, letters, words, writing, handwriting, captions, subtitles, title, "
                    "typography, signage, sign with text, logo, watermark, numbers, "
                    "newspaper headline, gibberish text, scribbles")

_QUOTED = re.compile(r"""["“”‘’][^"“”‘’]{1,80}["“”‘’]|(?<!\w)'[^']{1,80}'(?!\w)""")
_ALL_CAPS = re.compile(r"\b[A-Z][A-Z0-9'&-]{2,}(?:\s+[A-Z0-9][A-Z0-9'&-]*)*\b")
_TEXT_WORDS = re.compile(
    r"\b(?:that (?:says|reads)|reading|with the words?|the words?|labell?ed|titled|entitled|"
    r"inscribed(?: with)?|spelling out|captioned|title cards?|text overlay|on-?screen text|"
    r"lower thirds?|subtitles?|captions?|lettering|typography|headlines?)\b", re.IGNORECASE)
_WRITING_OBJECTS = re.compile(
    r"\b(log ?book|letter|letters|newspaper|book|books|map|maps|document|documents|page|pages|"
    r"note|notes|diary|journal|sign|signs|poster|posters|ledger|manifest|telegram|chart|"
    r"handwriting|ink|scroll|certificate|label|plaque|gravestone|headstone)\b", re.IGNORECASE)


def clean_prompt_for_video(prompt: str) -> str:
    """What's actually sent to Wan2.1: asks for writing are removed, and shots
    of things that carry writing (a logbook, a letter, a map) are framed so
    the writing stays soft and out of focus instead of turning into squiggles."""
    cleaned = _QUOTED.sub("", prompt or "")
    cleaned = _ALL_CAPS.sub("", cleaned)          # "THE MARY CELESTE" is a title, not a picture
    cleaned = _TEXT_WORDS.sub("", cleaned)
    cleaned = re.sub(r"\b(with|of|and|a|an|the)\s*(?=[,.;]|$)", "", cleaned)   # dangling words
    cleaned = re.sub(r"\s+([,.;])", r"\1", re.sub(r"\s{2,}", " ", cleaned))
    cleaned = re.sub(r"([,.;])\s*(?=[,.;])", "", cleaned).strip(" ,;.")
    if _WRITING_OBJECTS.search(cleaned):
        cleaned += ", writing too small and blurry to read, shallow depth of field, soft focus on the page"
    return cleaned or prompt


def _scene_seed(prompt: str) -> int:
    """A different but repeatable seed per scene (the workflow's own seed is
    fixed, which made every clip start from the same noise)."""
    import hashlib
    return int(hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:12], 16)


def prepare_workflow(prompt: str, workflow_path: str, single_frame: bool = False,
                     frames: int = None) -> dict | None:
    """The API workflow for one scene, ready to queue: the scene's prompt (with
    writing removed), a per-scene seed, the no-text negative and the clip length.
    Used for local ComfyUI and for server job packs alike."""
    if not os.path.isfile(workflow_path):
        print(f"[Media]   ComfyUI generation skipped: workflow file not found "
              f"at {workflow_path}. Export your Wan2.1 workflow as API format "
              f"and save it there to enable this.")
        return None

    import json
    with open(workflow_path, "r", encoding="utf-8") as f:
        workflow = json.load(f)

    # A plain "Export" (not "Export (API)") saves {"nodes": [...], "links": [...]},
    # which the /prompt endpoint can't run. Catch that with a clear message.
    if not isinstance(workflow, dict) or "nodes" in workflow or not all(
            isinstance(n, dict) and "class_type" in n for n in workflow.values()):
        print(f"[Media]   {workflow_path} isn't in API format. In ComfyUI use "
              f"Workflow -> Export (API), not the plain Export, and save it again.")
        return None

    seed = _scene_seed(prompt)
    prompt = clean_prompt_for_video(prompt)

    # Inject the text prompt into the positive CLIPTextEncode node.
    # Most reliable: follow the wire into the sampler's "positive" input, so
    # it works no matter what the prompt boxes are titled. In API-format JSON
    # a connection looks like  "positive": ["6", 0]  (source node id, slot).
    injected = False
    for node in workflow.values():
        link = node.get("inputs", {}).get("positive")
        if isinstance(link, list) and link and str(link[0]) in workflow:
            target = workflow[str(link[0])]
            if target.get("class_type") == "CLIPTextEncode":
                target["inputs"]["text"] = prompt
                injected = True
                break
    # Fallbacks: a box titled "positive", then the first text box found
    if not injected:
        for node in workflow.values():
            if node.get("class_type") == "CLIPTextEncode" and "positive" in \
                    node.get("_meta", {}).get("title", "").lower():
                node["inputs"]["text"] = prompt
                injected = True
                break
    if not injected:
        for node in workflow.values():
            if node.get("class_type") == "CLIPTextEncode":
                node["inputs"]["text"] = prompt
                injected = True
                break
    if not injected:
        print("[Media]   ComfyUI generation skipped: couldn't find a text "
              "prompt node in the workflow JSON.")
        return None

    # Keep writing out of the picture: add the no-text words to the negative prompt
    for node in workflow.values():
        link = node.get("inputs", {}).get("negative")
        if isinstance(link, list) and link and str(link[0]) in workflow:
            neg = workflow[str(link[0])]
            if neg.get("class_type") == "CLIPTextEncode":
                text = str(neg["inputs"].get("text") or "")
                if "gibberish text" not in text:
                    neg["inputs"]["text"] = (text.rstrip(" ,") + ", " if text.strip() else "") + NO_TEXT_NEGATIVE
            # a different seed for each scene (same scene -> same seed, so redoing it is repeatable)
            for key in ("seed", "noise_seed"):
                if key in node.get("inputs", {}) and not isinstance(node["inputs"][key], list):
                    node["inputs"][key] = seed

    # Clip length: Wan2.1 wants 4n+1 frames (at 16 fps: 33 = 2 s, 49 = 3 s, 81 = 5 s).
    # Style previews only need one still frame - much faster than a clip.
    length = 1 if single_frame else (int(frames) // 4 * 4 + 1 if frames else None)
    if length:
        for node in workflow.values():
            if "length" in node.get("inputs", {}) and not isinstance(node["inputs"]["length"], list):
                node["inputs"]["length"] = length

    return workflow


def generate_with_comfyui(prompt: str, out_path: str, comfyui_url: str = "http://127.0.0.1:8188",
                           workflow_path: str = "wan_i2v_workflow.json", timeout: int = 2400,
                           reference_image_path: str = None, single_frame: bool = False,
                           frames: int = None) -> bool:
    """Queue a Wan2.1 generation on a locally running ComfyUI server -
    image-to-video if reference_image_path is given (grounds the
    generation in a real photo), otherwise text-to-video. Requires
    ComfyUI already running with Wan2.1 set up, and a saved workflow
    API-format JSON file (export from ComfyUI's 'Save (API Format)'
    option after building the workflow once)."""
    workflow = prepare_workflow(prompt, workflow_path, single_frame, frames)
    if workflow is None:
        return False

    # If a reference image was given, upload it and wire it into the first
    # LoadImage node (standard Wan2.1 I2V template input)
    if reference_image_path:
        uploaded_name = upload_image_to_comfyui(reference_image_path, comfyui_url)
        if uploaded_name:
            image_injected = False
            for node in workflow.values():
                if node.get("class_type") == "LoadImage":
                    node["inputs"]["image"] = uploaded_name
                    image_injected = True
                    break
            if not image_injected:
                print("[Media]   Note: reference image uploaded but no LoadImage "
                      "node found in this workflow - generating without it "
                      "(is this a T2V workflow rather than I2V?).")
        else:
            print("[Media]   Continuing generation without the reference image.")

    try:
        queue_resp = requests.post(f"{comfyui_url}/prompt", json={"prompt": workflow})
        queue_resp.raise_for_status()
        prompt_id = queue_resp.json()["prompt_id"]
    except Exception as e:
        print(f"[Media]   ComfyUI queue request failed: {e}")
        return False

    print(f"[Media]   Queued Wan generation ({prompt_id}), waiting for it to finish...")
    waited = 0
    while waited < timeout:
        try:
            hist_resp = requests.get(f"{comfyui_url}/history/{prompt_id}")
            hist_resp.raise_for_status()
            history = hist_resp.json()
        except Exception:
            history = {}

        if prompt_id in history:
            outputs = history[prompt_id].get("outputs", {})
            video_exts = (".mp4", ".webm", ".mov", ".mkv")
            # Different save nodes report their files under different keys:
            # VideoHelperSuite uses "gifs", ComfyUI's native Save Video /
            # Save WEBM nodes use "images". Check all of them and keep only
            # actual video files.
            for node_output in outputs.values():
                for key in ("gifs", "videos", "images"):
                    for item in node_output.get(key, []):
                        filename = item.get("filename", "")
                        ext = os.path.splitext(filename)[1].lower()
                        if ext not in video_exts or item.get("type", "output") != "output":
                            continue
                        file_resp = requests.get(f"{comfyui_url}/view", params={
                            "filename": filename,
                            "subfolder": item.get("subfolder", ""),
                            "type": item.get("type", "output"),
                        })
                        file_resp.raise_for_status()
                        final_path = os.path.splitext(out_path)[0] + ext
                        with open(final_path, "wb") as f:
                            f.write(file_resp.content)
                        return final_path
            print("[Media]   Generation finished, but no video file was found in "
                  "its output. Check your workflow ends in a Save Video node set "
                  "to mp4 (not animated WEBP/GIF).")
            return False

        time.sleep(5)
        waited += 5

    print(f"[Media]   ComfyUI generation timed out after {timeout}s.")
    return False


def load_visual_prompts(script_path: str, n_scenes: int) -> list | None:
    """If prepare_script.py wrote a <script>.visuals.json next to this script,
    return its per-scene prompts. Returns None if there isn't one, or if it
    doesn't match the script (e.g. the script was edited by hand afterwards)."""
    import json
    path = os.path.splitext(script_path)[0] + ".visuals.json"
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            prompts = json.load(f)
    except (OSError, ValueError) as e:
        print(f"[Media] Couldn't read {path} ({e}) - using narration as prompts.")
        return None
    if not isinstance(prompts, list) or len(prompts) != n_scenes:
        print(f"[Media] {path} has {len(prompts) if isinstance(prompts, list) else '?'} "
              f"prompts but the script has {n_scenes} scenes - ignoring it and "
              f"using narration as prompts. Re-run prepare_script.py to regenerate both.")
        return None
    print(f"[Media] Using visual prompts from {path}")
    return prompts


# ------------------------------------------------ resuming and pausing --

MANIFEST_NAME = "_generated.json"   # which clips were AI-made, with what prompt
PAUSE_FLAG = "PAUSE"                # while this file exists in media/, wait
VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv")


def load_manifest(media_dir: str) -> dict:
    import json
    try:
        with open(os.path.join(media_dir, MANIFEST_NAME), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_manifest(media_dir: str, manifest: dict):
    """Write atomically, so stopping mid-write can't leave a broken file."""
    import json
    path = os.path.join(media_dir, MANIFEST_NAME)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def adopt_earlier_clips(media_dir: str, prompts: list, script_mtime: float) -> dict:
    """Runs from before the manifest existed left clips but no record of them.
    Record every AI clip made after the script was last saved (so it belongs
    to this script) - all in one pass, before this run changes anything."""
    manifest = {}
    for i, prompt in enumerate(prompts):
        for ext in VIDEO_EXTS:
            path = os.path.join(media_dir, f"scene_{i:03d}{ext}")
            if os.path.isfile(path) and os.path.getsize(path) > 10_000 and \
                    os.path.getmtime(path) > script_mtime:
                manifest[f"{i:03d}"] = {"source": "wan", "file": os.path.basename(path),
                                        "prompt": prompt, "adopted": True}
                break
    return manifest


def finished_clip(media_dir: str, i: int, prompt: str, manifest: dict) -> str | None:
    """If scene i's AI clip was already made (by an earlier, stopped run) with
    the same prompt, return its path so it can be skipped, not made again."""
    entry = manifest.get(f"{i:03d}")
    if not entry or entry.get("source") != "wan" or entry.get("prompt") != prompt:
        return None
    path = os.path.join(media_dir, entry.get("file", ""))
    if os.path.isfile(path) and os.path.getsize(path) > 10_000:
        return path
    return None


def wait_if_paused(media_dir: str):
    """Studio's Pause button creates media/PAUSE. We wait between clips (so
    nothing is half-made) until it's removed."""
    flag = os.path.join(media_dir, PAUSE_FLAG)
    if not os.path.exists(flag):
        return
    print("[Media] Paused - waiting to resume...", flush=True)
    while os.path.exists(flag):
        time.sleep(1)
    print("[Media] Resumed", flush=True)


def final_prompts(script_path: str, style: str = DEFAULT_STYLE, quiet: bool = True) -> list:
    """Exactly what Wan2.1 is asked to draw for each scene: the scene's visual
    prompt (or its narration), in the chosen style."""
    scenes = load_scenes(script_path)
    if quiet:
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            visual = load_visual_prompts(script_path, len(scenes))
    else:
        visual = load_visual_prompts(script_path, len(scenes))
    return [apply_style(visual[i] if visual else t, style) for i, t in enumerate(scenes)]


def fetch_all(script_path: str, media_dir: str, api_key: str,
              media_type: str = "photo", pixabay_api_key: str = None,
              use_archive: bool = True, ai_primary: bool = True,
              use_reference: bool = True, comfyui_fallback: bool = False,
              comfyui_url: str = "http://127.0.0.1:8188",
              comfyui_workflow: str = "wan_i2v_workflow.json",
              style: str = DEFAULT_STYLE, clip_frames: int = None,
              upscale: str = "off", ai_smooth: bool = True):
    os.makedirs(media_dir, exist_ok=True)
    scenes = load_scenes(script_path)
    visual_prompts = load_visual_prompts(script_path, len(scenes))
    manifest = {}
    if ai_primary:
        manifest = load_manifest(media_dir)
        if not manifest:
            prompts = [apply_style(visual_prompts[i] if visual_prompts else t, style)
                       for i, t in enumerate(scenes)]
            manifest = adopt_earlier_clips(media_dir, prompts, os.path.getmtime(script_path))
            if manifest:
                save_manifest(media_dir, manifest)
    skipped = 0

    for i, scene_text in enumerate(scenes):
        wait_if_paused(media_dir)
        # What Wan2.1 draws: the scene's [VISUAL] direction if prepare_script.py
        # provided one, otherwise the narration text itself.
        visual_prompt = apply_style(visual_prompts[i] if visual_prompts else scene_text, style)

        if ai_primary:
            done = finished_clip(media_dir, i, visual_prompt, manifest)
            if done:
                print(f"[Media] Scene {i}: already made, skipping ({os.path.basename(done)})")
                skipped += 1
                continue

        # Clear out media left over from an earlier run for this scene, so a
        # stale scene_000.jpg can't shadow a freshly generated scene_000.mp4
        # (the assembler takes the first scene_000.* file alphabetically).
        for old in glob.glob(os.path.join(media_dir, f"scene_{i:03d}.*")):
            os.remove(old)

        # Search stock sites with just the shot (the text before the style
        # suffix), e.g. "A sailing ship drifting", not the style words.
        query = extract_query(visual_prompt.split(". ")[0] if visual_prompts
                              else scene_text)
        video_out_path = os.path.join(media_dir, f"scene_{i:03d}.mp4")
        photo_out_path = os.path.join(media_dir, f"scene_{i:03d}.jpg")

        if ai_primary:
            print(f"[Media] Scene {i}: generating with Wan (query: '{query}')...")
            reference_path = None
            ref_source = None

            if use_reference:
                tmp_ref_path = os.path.join(media_dir, f"_ref_{i:03d}.jpg")
                reference_path, ref_source = fetch_reference_photo(
                    query, api_key, pixabay_api_key, use_archive, tmp_ref_path
                )
                if reference_path:
                    print(f"[Media]   Using reference photo from {ref_source} "
                          f"to seed the generation.")
                else:
                    print(f"[Media]   No reference photo found, generating from "
                          f"text prompt alone.")

            ok = generate_with_comfyui(visual_prompt, video_out_path, comfyui_url,
                                        comfyui_workflow, reference_image_path=reference_path,
                                        frames=clip_frames)

            if reference_path and os.path.isfile(reference_path):
                os.remove(reference_path)  # was just a seed, not the final visual

            if ok:
                print(f"[Media]   Saved {ok} (Wan-generated)")
                manifest[f"{i:03d}"] = {"source": "wan", "file": os.path.basename(ok),
                                        "prompt": visual_prompt}
                save_manifest(media_dir, manifest)
                continue

            # ComfyUI unavailable/failed - fall back to using stock media directly
            print(f"[Media]   Wan generation failed for scene {i}, "
                  f"falling back to stock/archive media for this scene...")
            fallback_path, fallback_source = fetch_reference_photo(
                query, api_key, pixabay_api_key, use_archive, photo_out_path
            )
            # Not an AI clip - a later run will try this scene with Wan2.1 again
            manifest[f"{i:03d}"] = {"source": "fallback"}
            save_manifest(media_dir, manifest)
            if fallback_path:
                print(f"[Media]   Saved {photo_out_path} (via {fallback_source}, fallback)")
            else:
                print(f"[Media]   No result for scene {i} on any source, skipping "
                      f"(pipeline will use a placeholder for this scene).")
            continue

        # --- Legacy stock-primary mode ---
        print(f"[Media] Scene {i}: searching '{query}'...")
        url = None
        source = None
        try:
            if media_type == "video":
                url = search_pexels_video(query, api_key)
            else:
                url = search_pexels_photo(query, api_key)
            if url:
                source = "Pexels"
            if url is None:
                broader = " ".join(query.split()[:2])
                print(f"[Media]   No Pexels result for '{query}', trying '{broader}'...")
                url = (search_pexels_video(broader, api_key) if media_type == "video"
                       else search_pexels_photo(broader, api_key))
                if url:
                    source = "Pexels (broader query)"
        except requests.HTTPError as e:
            print(f"[Media]   Pexels API error for scene {i}: {e}")

        if url is None and pixabay_api_key:
            try:
                print(f"[Media]   Trying Pixabay for '{query}'...")
                if media_type == "video":
                    url = search_pixabay_video(query, pixabay_api_key)
                else:
                    url = search_pixabay_photo(query, pixabay_api_key)
                if url is None:
                    broader = " ".join(query.split()[:2])
                    url = (search_pixabay_video(broader, pixabay_api_key) if media_type == "video"
                           else search_pixabay_photo(broader, pixabay_api_key))
                if url:
                    source = "Pixabay"
            except requests.HTTPError as e:
                print(f"[Media]   Pixabay API error for scene {i}: {e}")

        if url is None and use_archive:
            try:
                print(f"[Media]   Trying Archive.org (public domain) for '{query}'...")
                url = search_archive_org(query, media_type)
                if url:
                    source = "Archive.org (public domain)"
            except requests.HTTPError as e:
                print(f"[Media]   Archive.org API error for scene {i}: {e}")

        ext = ".mp4" if media_type == "video" else ".jpg"
        if url is None and media_type == "video" and api_key:
            try:    # no clip found: a photo (slow zoom) beats a placeholder
                url = search_pexels_photo(query, api_key) or search_pexels_photo(" ".join(query.split()[:2]), api_key)
                if url:
                    source, ext = "Pexels photo (no video found)", ".jpg"
            except requests.HTTPError as e:
                print(f"[Media]   Pexels photo search failed for scene {i}: {e}")
        out_path = os.path.join(media_dir, f"scene_{i:03d}{ext}")

        if url is not None:
            try:
                download(url, out_path)
                print(f"[Media]   Saved {out_path} (via {source})")
                continue
            except requests.HTTPError as e:
                print(f"[Media]   Download failed for scene {i}: {e}")

        if comfyui_fallback:
            print(f"[Media]   No stock/archive match for scene {i}, "
                  f"generating with Wan2.1 instead...")
            ok = generate_with_comfyui(visual_prompt, video_out_path,
                                        comfyui_url, comfyui_workflow, frames=clip_frames)
            if ok:
                print(f"[Media]   Saved {ok} (via Wan2.1/ComfyUI)")
                continue

        print(f"[Media]   No result for scene {i} on any source, skipping "
              f"(pipeline will use a placeholder for this scene).")

    if skipped:
        print(f"[Media] Reused {skipped} clip(s) made by an earlier run.")
    print("[Media] Done fetching media.", flush=True)

    # Second pass: sharper (AI upscale) and smoother (AI frame interpolation).
    # Done after every clip is made, so ComfyUI isn't swapping models per scene.
    if ai_primary and manifest:
        import enhance
        wait_if_paused(media_dir)
        enhance.enhance_all(media_dir, manifest, comfyui_url, upscale, ai_smooth, save_manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("script", help="Path to your script .txt file")
    parser.add_argument("--media-dir", default="media")
    parser.add_argument("--media-type", choices=["photo", "video"], default="photo",
                         help="Only relevant in --stock-primary mode")
    parser.add_argument("--api-key", default=os.environ.get("PEXELS_API_KEY"))
    parser.add_argument("--pixabay-api-key", default=os.environ.get("PIXABAY_API_KEY"))
    parser.add_argument("--no-archive", action="store_true",
                         help="Disable the Archive.org public-domain source")
    parser.add_argument("--stock-primary", action="store_true",
                         help="Legacy mode: use stock/archive media as the visuals "
                              "instead of AI-generating them")
    parser.add_argument("--no-reference", action="store_true",
                         help="AI-primary mode only: generate from the text prompt "
                              "alone, skip fetching a seed photo")
    parser.add_argument("--comfyui-fallback", action="store_true",
                         help="--stock-primary mode only: AI-generate scenes no "
                              "stock/archive source could match")
    parser.add_argument("--comfyui-url", default="http://127.0.0.1:8188")
    parser.add_argument("--style", default=DEFAULT_STYLE,
                         help="Visual style key from styles.py (default: documentary)")
    parser.add_argument("--comfyui-workflow", default="wan_i2v_workflow.json",
                         help="Use a T2V workflow export here if using --no-reference "
                              "or --stock-primary --comfyui-fallback without image input")
    args = parser.parse_args()

    if not args.api_key and (not args.stock_primary or args.comfyui_fallback or not args.no_reference):
        print("ERROR: No Pexels API key found. Set PEXELS_API_KEY as an "
              "environment variable or pass --api-key YOUR_KEY.")
        sys.exit(1)

    fetch_all(args.script, args.media_dir, args.api_key, args.media_type,
              args.pixabay_api_key, use_archive=not args.no_archive,
              ai_primary=not args.stock_primary, use_reference=not args.no_reference,
              comfyui_fallback=args.comfyui_fallback,
              comfyui_url=args.comfyui_url,
              comfyui_workflow=args.comfyui_workflow, style=args.style)
