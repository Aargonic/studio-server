"""
Visual styles for AI-generated clips.

Each style is extra wording added to every scene's prompt, so Wan2.1 draws
the whole video in one consistent look. "documentary" is the default and
changes nothing (documentary scripts keep the look written into their
[VISUAL] prompts; plain scripts use their narration as-is).

Styles named after companies in popular style charts are described in plain
words instead (e.g. "3D animated film"), which is what the AI responds to.
"""

# The look prepare_script.py writes into documentary prompts by default.
# Picking another style swaps this out rather than piling a second look on top.
BAKED_IN_STYLE = ("cinematic historical documentary footage, 19th century, "
                  "realistic, natural lighting")

# key: (label, group, prompt wording, [swatch colours for the picker tile])
STYLES = {
    "documentary": ("Documentary", "Default",
                    "", ["#6a3c9c", "#b54a98", "#ee83b4"]),

    # Drawing
    "technical": ("Technical drawing", "Drawing",
                  "technical drawing style, precise pencil linework, construction lines, "
                  "blueprint-like annotations, monochrome on off-white paper",
                  ["#e9e6df", "#9d9a93", "#4a4844"]),
    "pen": ("Pen", "Drawing",
            "pen and ink illustration, fine confident line work, cross-hatching, "
            "black ink on white paper",
            ["#f4f2ee", "#8a8a8a", "#161616"]),
    "ink": ("Ink drawing", "Drawing",
            "loose ink wash drawing, bold brush and ink strokes, splatters, "
            "monochrome sumi-e feel",
            ["#f1efe9", "#6f6c67", "#1b1a19"]),
    "sketch": ("Sketch", "Drawing",
               "rough graphite pencil sketch, visible sketch lines and shading, "
               "sketchbook paper texture",
               ["#ecebe7", "#a9a7a2", "#55534f"]),
    "charcoal": ("Charcoal", "Drawing",
                 "charcoal drawing, smudged deep blacks, dramatic tonal contrast, "
                 "textured paper",
                 ["#d9d6cf", "#595652", "#141312"]),
    "chalk": ("Chalk", "Drawing",
              "chalk drawing on a dark chalkboard, soft dusty strokes, "
              "white and muted coloured chalk",
              ["#2c2a26", "#6c6558", "#e8e2d2"]),
    "noir": ("Film noir", "Drawing",
             "black and white film noir, hard shadows, venetian blind light, "
             "high contrast, 1940s cinematography",
             ["#0d0d0d", "#5a5a5a", "#e6e6e6"]),
    "felt_tip": ("Felt-tip pen", "Drawing",
                 "felt-tip pen drawing, bold saturated marker lines, visible streaks, "
                 "bright pinks and purples on cream paper",
                 ["#f5ecd7", "#e2338c", "#5a2a86"]),
    "marker": ("Marker", "Drawing",
               "alcohol marker illustration, layered translucent strokes, "
               "teal and orange palette, design-sketch look",
               ["#e98a2c", "#2c5f6b", "#1c2a3a"]),

    # Illustration
    "vector": ("Vector", "Illustration",
               "clean vector art, flat shapes, crisp edges, limited teal and "
               "orange palette, minimal shading",
               ["#1f5f66", "#e2703a", "#f3d7b0"]),
    "flat": ("Flat illustration", "Illustration",
             "flat editorial illustration, simple geometric shapes, soft muted "
             "palette, no outlines",
             ["#3c6e71", "#e05d3a", "#f1e3d3"]),
    "cartoon": ("Cartoon", "Illustration",
                "cartoon style, bold outlines, simple friendly shapes, bright flat colours",
                ["#f29e38", "#3a86c8", "#fbe7c6"]),
    "graffiti": ("Graffiti", "Illustration",
                 "street art graffiti mural, spray paint drips, bold colours, "
                 "urban wall texture",
                 ["#f4c21e", "#1a8fc2", "#e2386e"]),
    "halftone": ("Halftone", "Illustration",
                 "halftone print style, visible dot patterns, retro comic printing, "
                 "limited ink colours",
                 ["#f2e3c2", "#2aa9a0", "#d9365f"]),
    "manga": ("Manga", "Illustration",
              "manga style, expressive ink lines, screentone shading, dynamic panels feel",
              ["#f2f2f2", "#e46a3a", "#1d2a3a"]),
    "anime": ("Anime", "Illustration",
              "anime style, cel shading, vibrant colours, detailed painted backgrounds",
              ["#e7644a", "#2e6f8e", "#f7d9c4"]),
    "animated_3d": ("3D animated film", "Illustration",
                    "3D animated feature film style, soft stylised characters and sets, "
                    "warm cinematic lighting, smooth shading",
                    ["#f08a3e", "#3f9fb3", "#fbe0c3"]),
    "classic_animation": ("Classic animation", "Illustration",
                          "classic hand-drawn 2D animation, painted backgrounds, "
                          "fairytale colours, expressive characters",
                          ["#2c6aa0", "#e7a04b", "#f6e7cf"]),

    # Painting
    "watercolour": ("Watercolour", "Painting",
                    "watercolour painting, soft washes of colour, bleeding edges, "
                    "paper texture",
                    ["#9fc3d6", "#e8a36b", "#f5efe3"]),
    "oil": ("Oil paint", "Painting",
            "oil painting, rich textured brushwork, deep warm colours, canvas texture",
            ["#8a5a2b", "#d4a34a", "#2d3f4f"]),
    "impressionism": ("Impressionism", "Painting",
                      "impressionist painting, dappled light, visible short brushstrokes, "
                      "soft colour harmonies",
                      ["#e6c35c", "#6aa0b8", "#d9876b"]),
    "expressionism": ("Expressionism", "Painting",
                      "expressionist painting, distorted forms, bold emotional colours, "
                      "raw brushwork",
                      ["#e24a33", "#1f4e79", "#f2c14e"]),
    "surrealism": ("Surrealism", "Painting",
                   "surrealist painting, dreamlike impossible scenes, soft long shadows, "
                   "strange atmosphere",
                   ["#e8a35c", "#2f5d6f", "#c9d6d1"]),
    "brush": ("Brush strokes", "Painting",
              "expressive painting with large visible brush strokes, thick paint, "
              "energetic texture",
              ["#c44d34", "#e9b44c", "#1c3144"]),
    "pointillism": ("Pointillism", "Painting",
                    "pointillism, image made of tiny dots of pure colour, "
                    "shimmering light",
                    ["#d9b38c", "#8f6f9e", "#6b9e8f"]),
    "pop_art": ("Pop art", "Painting",
                "pop art, bold flat primary colours, thick black outlines, "
                "comic dots, 1960s print look",
                ["#f7d02c", "#e62e4d", "#1e6fd9"]),
    "pixel": ("Pixel art", "Painting",
              "pixel art, retro 16-bit video game look, limited palette, crisp pixels",
              ["#2b2d42", "#ef8354", "#8d99ae"]),

    # 3D and realistic
    "concept_art": ("Concept art", "3D & realistic",
                    "digital concept art, painterly matte painting, dramatic lighting, "
                    "highly detailed",
                    ["#1f3b4d", "#c8753c", "#e9d8a6"]),
    "render_3d": ("3D render", "3D & realistic",
                  "photoreal 3D render, global illumination, soft reflections, "
                  "studio lighting, ray traced",
                  ["#11151c", "#e07a3f", "#6ec3d4"]),
    "vfx": ("VFX", "3D & realistic",
            "blockbuster film visual effects, cinematic colour grade, volumetric light, "
            "epic scale",
            ["#0f2a3f", "#1f6f8b", "#f2a65a"]),
    "ultra_realistic": ("Ultra realistic", "3D & realistic",
                        "ultra realistic, photographic detail, natural light, "
                        "shallow depth of field, 35mm film",
                        ["#2f3e46", "#84a98c", "#cad2c5"]),
    "low_poly": ("Low poly", "3D & realistic",
                 "low poly 3D art, faceted geometric surfaces, flat shaded triangles, "
                 "clean colours",
                 ["#f28f3b", "#2a9d8f", "#264653"]),
    "high_poly": ("High poly", "3D & realistic",
                  "high poly 3D sculpt, smooth detailed surfaces, soft studio lighting",
                  ["#6c8a9b", "#d8c3a5", "#2b3a42"]),
    "paper_cut": ("Paper cut", "3D & realistic",
                  "layered paper cut art, stacked paper shapes, soft drop shadows, "
                  "handmade craft look",
                  ["#f3e9d2", "#c6ad8f", "#1d1d1b"]),
    "plasticine": ("Plasticine", "3D & realistic",
                   "plasticine claymation, fingerprint textures, stop-motion look, "
                   "bright handmade models",
                   ["#f3a712", "#29a19c", "#e4572e"]),
    "clay": ("Clay render", "3D & realistic",
             "clay render, matte sculpted clay material, soft ambient occlusion, "
             "earthy tones",
             ["#b5835a", "#7a5c43", "#e8d5c4"]),
}

DEFAULT_STYLE = "documentary"


def style_prompt(key: str) -> str:
    return STYLES.get(key or DEFAULT_STYLE, STYLES[DEFAULT_STYLE])[2]


def apply_style(prompt: str, key: str) -> str:
    """The prompt Wan2.1 actually gets for a scene in the chosen style."""
    wording = style_prompt(key)
    if not wording:
        return prompt  # documentary / default: unchanged
    base = prompt.rstrip(" .")
    if base.endswith(BAKED_IN_STYLE):  # swap the script's default look out
        base = base[: -len(BAKED_IN_STYLE)].rstrip(" .")
    return f"{base}. {wording}" if base else wording


def styles_for_ui() -> list:
    return [{"key": k, "label": v[0], "group": v[1], "prompt": v[2], "colors": v[3]}
            for k, v in STYLES.items()]
