"""Public-domain reference artworks for the style test, from The Metropolitan Museum of Art's Open Access
collection (only objects the Met marks public domain). For each style: (search words, artist search?, the
classification it must have, words its medium or title must contain). Saved in bench/refs/<style>/ (gitignored)
with refs.json saying what each one is and where it is from. Look the sheets over: a search can still pick a
wrong work, and those are removed by hand (refs_rejected in refs.json)."""
import json, os, re, sys, time, urllib.parse, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "refs")
API = "https://collectionapi.metmuseum.org/public/collection/v1"
UA = {"User-Agent": "StudioStyleBench/1.0"}
PER_STYLE = 4
SEARCH = {
    "technical": [("architectural elevation drawing", False, "Drawings", ["elevation", "plan", "section"])],
    "pen": [("Gustave Doré", True, "Prints", ["wood engraving"]), ("Aubrey Beardsley", True, "", ["line block", "pen"])],
    "ink": [("Sesshū", True, "Paintings", ["ink"]), ("Kano Tan'yū", True, "Paintings", ["ink"])],
    "sketch": [("Ingres", True, "Drawings", ["graphite"])],
    "charcoal": [("Georges Seurat", True, "Drawings", ["conté", "crayon"]), ("Odilon Redon", True, "Drawings", ["charcoal"])],
    "noir": [("Walker Evans", True, "Photographs", ["gelatin silver"])],
    "vector": [("Ludwig Hohlwein", True, "", ["lithograph"])],
    "flat": [("Ludwig Hohlwein", True, "", ["lithograph"])],
    "halftone": [("halftone", False, "", ["halftone"])],
    "manga": [("Hokusai manga", False, "", ["manga"])],
    "watercolour": [("Winslow Homer", True, "", ["watercolor"]), ("John Singer Sargent", True, "", ["watercolor"])],
    "oil": [("Rembrandt", True, "Paintings", ["oil"])],
    "impressionism": [("Claude Monet", True, "Paintings", ["oil"]), ("Camille Pissarro", True, "Paintings", ["oil"])],
    "expressionism": [("Edvard Munch", True, "", []), ("Ernst Ludwig Kirchner", True, "", [])],
    "brush": [("Vincent van Gogh", True, "Paintings", ["oil"])],
    "pointillism": [("Georges Seurat", True, "Paintings", ["oil"]), ("Paul Signac", True, "Paintings", ["oil"]),
                    ("Henri-Edmond Cross", True, "Paintings", ["oil"])],
}


def get(url):
    for k in range(3):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60).read()
        except Exception:  # noqa: BLE001
            if k == 2:
                raise
            time.sleep(2)


index = {}
try:
    index = json.load(open(os.path.join(OUT, "refs.json"), encoding="utf-8"))
except OSError:
    pass
ONLY = sys.argv[1:]
for key, searches in SEARCH.items():
    if ONLY and key not in ONLY:
        continue
    os.makedirs(os.path.join(OUT, key), exist_ok=True)
    got = []
    for q, artist, cls, words in searches:
        params = {"q": q, "hasImages": "true", "limit": 60}
        if artist:
            params["artistOrCulture"] = "true"
        try:
            ids = json.loads(get(f"{API}.1/search?" + urllib.parse.urlencode(params))).get("objectIDs") or []
        except Exception as e:  # noqa: BLE001
            print(key, q, "search failed", e)
            continue
        n_here = 0
        for oid in ids:
            if len(got) >= PER_STYLE or n_here >= PER_STYLE // len(searches) + 1:
                break
            try:
                d = json.loads(get(f"{API}/objects/{oid}"))
            except Exception:  # noqa: BLE001
                continue
            text = f"{d.get('medium', '')} {d.get('title', '')}".lower()
            if not d.get("isPublicDomain") or not d.get("primaryImageSmall") or \
                    (cls and d.get("classification") != cls) or (words and not any(w in text for w in words)):
                continue
            name = f"{len(got)}_{re.sub(r'[^A-Za-z0-9]+', '_', d.get('title', 'x'))[:40]}.jpg"
            try:
                open(os.path.join(OUT, key, name), "wb").write(get(d["primaryImageSmall"]))
            except Exception as e:  # noqa: BLE001
                continue
            got.append({"id": oid, "file": name, "title": d.get("title"), "artist": d.get("artistDisplayName"),
                        "date": d.get("objectDate"), "medium": d.get("medium"), "search": q,
                        "source": d.get("objectURL")})
            n_here += 1
    index[key] = got
    print(key, len(got), [(g["artist"] or "")[:18] + ": " + (g["title"] or "")[:28] for g in got])
    sys.stdout.flush()
json.dump(index, open(os.path.join(OUT, "refs.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
