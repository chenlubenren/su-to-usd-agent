"""Offline review aids; decisions and evidence are supplied by the Codex session."""
from __future__ import annotations

from pathlib import Path

from PIL import Image


def create_review_plan(manifest):
    """Bind a pending template to the input without asserting any review result."""
    return {
        "schema_version": 1,
        "source_sha256": manifest["source_sha256"],
        "scene_fingerprint": manifest["scene_fingerprint"],
        "actions": [],
        "semantic_objects": [],
        "post_edit_semantic_objects": [],
        "rooms": manifest.get("rooms", []),
        "diagnostic_decisions": [],
        "needs_review": ["Codex review of objects, textures, geometry and diagnostics is pending"],
        "text_policy": {"enabled": True, "audit": {
            "textures": [
                {"material_path": material["path"], "sha256": texture["sha256"],
                 "status": "uncertain", "evidence": "Not reviewed"}
                for material in manifest["materials"] for texture in material["textures"]
            ],
            "geometry": [
                {"object_id": obj["object_id"], "status": "uncertain",
                 "preview_complete": False, "evidence": "Not reviewed"}
                for obj in manifest["objects"]
            ],
        }},
    }


def texture_tiles(path, directory, key, size=1200, overlap=80):
    """Keep source resolution and alpha backgrounds for local visual review."""
    if not isinstance(size, int) or not isinstance(overlap, int) or not 0 <= overlap < size:
        raise ValueError("Texture tile size must be positive and overlap smaller than size")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    result = []
    with Image.open(path) as source:
        source.load()
        rgba = source.convert("RGBA")
        backgrounds = [(255, 255, 255, 255), (35, 35, 35, 255)] if rgba.getchannel("A").getextrema()[0] < 255 else [(255, 255, 255, 255)]
        for background_index, color in enumerate(backgrounds):
            image = Image.alpha_composite(Image.new("RGBA", rgba.size, color), rgba).convert("RGB")
            xs = list(range(0, max(1, image.width-size+1), size-overlap))
            ys = list(range(0, max(1, image.height-size+1), size-overlap))
            if image.width > size and xs[-1] != image.width-size:
                xs.append(image.width-size)
            if image.height > size and ys[-1] != image.height-size:
                ys.append(image.height-size)
            for y in ys:
                for x in xs:
                    target = directory/f"{key}-{background_index}-{x}-{y}.png"
                    image.crop((x, y, min(x+size, image.width), min(y+size, image.height))).save(target)
                    result.append(target)
    return result
