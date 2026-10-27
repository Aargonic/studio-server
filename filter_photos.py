"""
Apply preset filters to photos - the kind of one-click looks you'd get
from a photo editing app (vintage, black & white, cinematic, warm, cold,
vibrant, moody). Pure Python/Pillow, no external services, works on a
single image or a whole folder at once.

Usage:
    python filter_photos.py photo.jpg --filter cinematic
    python filter_photos.py my_photos/ --filter vintage --out filtered/
    python filter_photos.py photo.jpg --filter bw --out photo_bw.jpg
    python filter_photos.py --list-filters
"""
import os
import sys
import argparse
from PIL import Image, ImageEnhance, ImageOps, ImageFilter


def _vignette(img: Image.Image, strength: float = 0.35) -> Image.Image:
    """Darken the corners slightly for a cinematic/vintage look. Builds a
    small radial gradient mask and resizes it up, rather than computing
    a full-resolution gradient pixel by pixel, so it stays fast."""
    w, h = img.size
    small = Image.new("L", (100, 100), 0)
    px = small.load()
    cx, cy = 50, 50
    max_dist = (cx ** 2 + cy ** 2) ** 0.5
    for yy in range(100):
        for xx in range(100):
            dist = ((xx - cx) ** 2 + (yy - cy) ** 2) ** 0.5 / max_dist
            px[xx, yy] = int(255 * max(0, 1 - dist * strength * 2))
    mask = small.resize((w, h), Image.BILINEAR)
    black = Image.new("RGB", (w, h), (0, 0, 0))
    return Image.composite(img, black, mask)


def filter_vintage(img: Image.Image) -> Image.Image:
    img = ImageEnhance.Color(img).enhance(0.7)
    img = ImageEnhance.Contrast(img).enhance(0.9)
    img = ImageEnhance.Brightness(img).enhance(1.05)
    # warm sepia-ish tint
    r, g, b = img.split()
    r = r.point(lambda i: min(255, int(i * 1.08)))
    b = b.point(lambda i: int(i * 0.88))
    img = Image.merge("RGB", (r, g, b))
    return _vignette(img, strength=0.3)


def filter_bw(img: Image.Image) -> Image.Image:
    img = ImageOps.grayscale(img).convert("RGB")
    img = ImageEnhance.Contrast(img).enhance(1.2)
    return img


def filter_cinematic(img: Image.Image) -> Image.Image:
    img = ImageEnhance.Contrast(img).enhance(1.15)
    img = ImageEnhance.Color(img).enhance(0.85)
    # teal-orange style split tone: cool shadows, warm highlights (approximate)
    r, g, b = img.split()
    b = b.point(lambda i: min(255, int(i * 1.06)))
    r = r.point(lambda i: min(255, int(i * 1.04)))
    img = Image.merge("RGB", (r, g, b))
    return _vignette(img, strength=0.4)


def filter_warm(img: Image.Image) -> Image.Image:
    r, g, b = img.split()
    r = r.point(lambda i: min(255, int(i * 1.12)))
    g = g.point(lambda i: min(255, int(i * 1.04)))
    b = b.point(lambda i: int(i * 0.90))
    img = Image.merge("RGB", (r, g, b))
    return ImageEnhance.Contrast(img).enhance(1.05)


def filter_cold(img: Image.Image) -> Image.Image:
    r, g, b = img.split()
    r = r.point(lambda i: int(i * 0.92))
    b = b.point(lambda i: min(255, int(i * 1.12)))
    img = Image.merge("RGB", (r, g, b))
    return ImageEnhance.Contrast(img).enhance(1.05)


def filter_vibrant(img: Image.Image) -> Image.Image:
    img = ImageEnhance.Color(img).enhance(1.5)
    img = ImageEnhance.Contrast(img).enhance(1.15)
    return ImageEnhance.Sharpness(img).enhance(1.2)


def filter_moody(img: Image.Image) -> Image.Image:
    img = ImageEnhance.Brightness(img).enhance(0.85)
    img = ImageEnhance.Contrast(img).enhance(1.25)
    img = ImageEnhance.Color(img).enhance(0.75)
    return _vignette(img, strength=0.45)


FILTERS = {
    "vintage": filter_vintage,
    "bw": filter_bw,
    "cinematic": filter_cinematic,
    "warm": filter_warm,
    "cold": filter_cold,
    "vibrant": filter_vibrant,
    "moody": filter_moody,
}

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")


def apply_filter(in_path: str, out_path: str, filter_name: str):
    img = Image.open(in_path).convert("RGB")
    filtered = FILTERS[filter_name](img)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    filtered.save(out_path, quality=95)


def process(input_path: str, filter_name: str, out_path: str = None):
    if filter_name not in FILTERS:
        print(f"Unknown filter '{filter_name}'. Available: {', '.join(FILTERS)}")
        sys.exit(1)

    if os.path.isdir(input_path):
        out_dir = out_path or (input_path.rstrip("/\\") + f"_{filter_name}")
        os.makedirs(out_dir, exist_ok=True)
        files = [f for f in os.listdir(input_path) if f.lower().endswith(IMAGE_EXTS)]
        if not files:
            print(f"No images found in {input_path}")
            return
        for fname in files:
            in_file = os.path.join(input_path, fname)
            out_file = os.path.join(out_dir, fname)
            apply_filter(in_file, out_file, filter_name)
            print(f"[Filter] {fname} -> {out_file}")
        print(f"[Filter] Done. {len(files)} image(s) -> {out_dir}")
    else:
        if out_path is None:
            base, ext = os.path.splitext(input_path)
            out_path = f"{base}_{filter_name}{ext}"
        apply_filter(input_path, out_path, filter_name)
        print(f"[Filter] {input_path} -> {out_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("input", nargs="?", help="Image file or folder of images")
    parser.add_argument("--filter", choices=list(FILTERS.keys()),
                         help="Which preset filter to apply")
    parser.add_argument("--out", default=None,
                         help="Output file (single image) or output folder (batch)")
    parser.add_argument("--list-filters", action="store_true",
                         help="Print available filter names and exit")
    args = parser.parse_args()

    if args.list_filters:
        print("Available filters:", ", ".join(FILTERS))
        sys.exit(0)

    if not args.input or not args.filter:
        parser.error("input and --filter are required (unless using --list-filters)")

    process(args.input, args.filter, args.out)
