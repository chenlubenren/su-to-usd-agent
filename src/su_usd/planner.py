"""Model-assisted semantic planning with explicit audit coverage and hard guards."""
from __future__ import annotations

from pathlib import Path
from pxr import Usd
from PIL import Image

from .client import ModelError
from .common import write_json
from .preview import object_preview
from .scene import HARD_ROLES

TEXT_PROMPT = """Inspect the entire supplied texture for visible written content: letters in ANY language,
digits, logos made of lettering, labels, watermarks, signage, license plates, book covers or tiny print.
Do not treat ordinary geometric stripes or unlettered icons as text. If resolution or appearance is
ambiguous, return uncertain. Return {"status":"text"|"clear"|"uncertain","evidence":"brief English explanation"}.
Text-free material replacement will remove the entire texture, not the supporting object."""

OBJECT_PROMPT = """Classify ONE 3D object for navigation AND object-interaction tasks. Views show only
geometry, not textures; texture text is audited separately. Treat source names as hints, not proof.
Protect structure, walking surfaces, stairs, ramps, supports, interactable items (books/cups/keyboards/
handles/buttons), obstacles and important nontext landmarks. A small object is NOT automatically decoration.
Standalone 3D lettering or a separate sign may be removed. Never delete a whole wall, device or useful
object because letters are attached to it. Upper floor slabs are not removable roofs.
Return {"category":"short lowercase English category","role":"structure|interaction|support|landmark|obstacle|decoration|roof|text|unknown",
"description":"grounded nonempty English description without inventing location/function",
"appearance":"grounded English appearance, do not invent texture colors",
"geometry_text":"text|clear|uncertain","text_scope":"whole_object|attached|none|unknown",
"decision":"keep|remove_decoration|remove_roof|remove_text|review","evidence":"English reason"}.
Use review when geometry is ambiguous, a mixed group, surfaces with possible lettering are occluded,
or the intended role cannot be established. Do not claim internal surfaces were inspected.
Roof removal requires evidence this is a single-storey cover and not a walkable floor."""


def texture_tiles(path, directory, key, size=1200, overlap=80):
    """Inspect source pixels in overlapping tiles instead of shrinking away small print."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    result = []
    with Image.open(path) as source:
        source.load()
        rgba = source.convert("RGBA")
        backgrounds = [(255,255,255,255), (35,35,35,255)] if rgba.getchannel("A").getextrema()[0] < 255 else [(255,255,255,255)]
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
                    image.crop((x,y,min(x+size,image.width),min(y+size,image.height))).save(target)
                    result.append(target)
    return result


def audit_texture(client, texture, work_dir):
    try:
        tiles = texture_tiles(texture["path"], work_dir/"texture-tiles", texture["sha256"])
        findings = []
        for index in range(0, len(tiles), 4):
            finding = client.json(TEXT_PROMPT, {"task": "detect text anywhere in ALL supplied native-resolution texture tiles"}, tiles[index:index+4])
            if finding.get("status") not in {"text", "clear", "uncertain"} or not isinstance(finding.get("evidence"), str):
                finding = {"status": "uncertain", "evidence": "Invalid model texture audit response"}
            findings.append(finding)
            if finding["status"] == "text":
                # Positive detection suffices: the whole texture will be removed.
                return {**finding, "tiles_total": len(tiles), "tiles_inspected": min(index+4,len(tiles))}
        return {"status": "clear" if all(f["status"] == "clear" for f in findings) else "uncertain",
                "evidence": "; ".join(f["evidence"] for f in findings), "tiles_total": len(tiles), "tiles_inspected": len(tiles)}
    except (ModelError, OSError) as error:
        return {"status": "uncertain", "evidence": str(error)}


def describe_final_object(client, source_usd, obj, directory):
    stage = Usd.Stage.Open(str(source_usd))
    preview = object_preview(stage, obj, Path(directory)/(obj["object_id"]+".png"))
    from pxr import UsdShade
    colors = []
    for path in obj["mesh_paths"]:
        material = UsdShade.MaterialBindingAPI(stage.GetPrimAtPath(path)).ComputeBoundMaterial()[0]
        if material:
            surface = material.ComputeSurfaceSource()[0]
            color = surface.GetInput("diffuseColor") if surface else None
            if color and color.Get() is not None and not color.HasConnectedSource():
                colors.append(list(color.Get()))
    try:
        return client.json("""Describe this FINAL edited object in English for a navigation/interaction scene.
The images show geometry, not texture color. Listed constant colors are actual final material data.
Text-bearing textures were removed or geometry edited; do not repeat old text, color or texture claims.
Do not infer hidden contents, room names, physics or capabilities from a filename. Output a grounded
description and appearance plus identity_attributes (only color/material/shape/pattern, lowercase English,
no numbers or position), aliases:[], referring_expressions:[], relations:[]. Do not invent uniqueness or relations.
Return {"description":"...","appearance":"...","identity_attributes":{},"aliases":[],"referring_expressions":[],"relations":[]}.""",
                           {"role": obj["role"], "category": obj["category"], "constant_colors": colors}, [preview["path"]])
    except ModelError:
        return None


def generate_plan(manifest, client, work_dir, *, strip_text=True, simplify=False, max_preview_faces=12000, roof_mode="review"):
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    actions, reviews, audit = [], [], {"textures": [], "geometry": []}
    cache = {}
    if strip_text:
        for material in manifest["materials"]:
            detected = False
            for texture in material["textures"]:
                key = texture["sha256"]
                if key not in cache:
                    cache[key] = audit_texture(client, texture, work_dir)
                finding = cache[key]
                if finding.get("status") not in {"text", "clear", "uncertain"} or not isinstance(finding.get("evidence"), str):
                    finding = {"status": "uncertain", "evidence": "Invalid model audit response"}
                audit["textures"].append({"material_path": material["path"], "sha256": key, **finding})
                if finding["status"] == "text":
                    detected = True
                elif finding["status"] == "uncertain":
                    reviews.append("Texture text audit unresolved: " + material["path"])
            if detected:
                actions.append({"action": "strip_text_material", "material_path": material["path"],
                                "parameters": {"confirmed": True, "color": [0.7, 0.7, 0.7]},
                                "reason": "Visible text detected in texture; preserve supporting geometry"})
    stage = Usd.Stage.Open(manifest["source_usd"])
    semantics = []
    for obj in manifest["objects"]:
        preview = object_preview(stage, obj, work_dir / "views" / (obj["object_id"]+".png"), max_preview_faces)
        summary = {key: obj.get(key) for key in ("object_id", "name", "role", "protected", "category", "world_aabb", "triangle_count")}
        try:
            result = client.json(OBJECT_PROMPT, {"object": summary, "preview": {k:v for k,v in preview.items() if k != "path"},
                                               "scene_category": manifest["category"]}, [preview["path"]])
        except ModelError as error:
            result = {"role": "unknown", "decision": "review", "geometry_text": "uncertain", "evidence": str(error)}
        role = result.get("role", "unknown")
        if role not in HARD_ROLES | {"decoration", "roof", "text", "unknown"}:
            role = "unknown"
        protected = obj["protected"] or role in HARD_ROLES
        semantic = {"object_id": obj["object_id"], "category": result.get("category", "unknown"),
                    "role": obj["role"] if obj["protected"] else role, "protected": protected,
                    "aliases": [], "referring_expressions": [], "relations": [], "identity_attributes": {}}
        for key in ("description", "appearance"):
            if isinstance(result.get(key), str) and result[key].strip():
                semantic[key] = result[key]
        semantics.append(semantic)
        decision = result.get("decision")
        text_status = result.get("geometry_text", "uncertain")
        audit["geometry"].append({"object_id": obj["object_id"], "status": text_status,
                                  "text_scope": result.get("text_scope"), "preview_complete": preview["complete_geometry"],
                                  "evidence": result.get("evidence", "")})
        reason = str(result.get("evidence") or "Model classification")
        if not preview["complete_geometry"]:
            reviews.append("Geometry preview coverage incomplete: " + obj["object_id"])
        if strip_text and text_status not in {"clear", "text"}:
            reviews.append("Geometry text audit unresolved: " + obj["object_id"])
        if decision == "remove_text" and strip_text and not protected and result.get("text_scope") == "whole_object" and role == "text":
            actions.append({"action": "remove_text_geometry", "object_id": obj["object_id"], "parameters": {"confirmed": True}, "reason": reason})
        elif decision == "remove_decoration" and not protected and role == "decoration":
            actions.append({"action": "remove_object", "object_id": obj["object_id"], "parameters": {}, "reason": reason})
        elif decision == "remove_roof" and not protected and role == "roof" and preview["complete_geometry"]:
            if roof_mode == "single_storey":
                actions.append({"action": "remove_roof_part", "object_id": obj["object_id"],
                                "parameters": {"confirmed": True}, "reason": "Single-storey task policy and object evidence: " + reason})
            else:
                reviews.append("Roof candidate requires floor/coverage confirmation: " + obj["object_id"])
        else:
            if decision not in {"keep"} or role == "unknown":
                reviews.append("Object role/action needs review: " + obj["object_id"])
            if strip_text and text_status == "text":
                reviews.append("Attached or protected geometry text requires scoped removal: " + obj["object_id"])
            if simplify and not protected and role not in {"unknown", "roof", "text"}:
                actions.append({"action": "simplify_mesh", "object_id": obj["object_id"],
                                "parameters": {"ratio": 0.5, "max_error_m": 0.002}, "reason": "Conservative attribute-aware simplification"})
    plan = {"schema_version": 1, "source_sha256": manifest["source_sha256"], "scene_fingerprint": manifest["scene_fingerprint"],
            "actions": actions, "semantic_objects": semantics, "rooms": manifest["rooms"],
            "needs_review": sorted(set(reviews)), "text_policy": {"enabled": strip_text, "audit": audit},
            "model": client.model, "model_calls": client.calls}
    write_json(work_dir / "plan.json", plan)
    return plan
