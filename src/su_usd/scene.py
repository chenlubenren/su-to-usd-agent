"""Inspect USD without flattening semantic objects or inventing physical facts."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import hashlib

import numpy as np
from pxr import Sdf, Usd, UsdGeom, UsdShade, UsdUtils

from .common import digest_json, identifier, sha256

HARD_ROLES = {"structure", "interaction", "support", "landmark", "obstacle"}


def active_meshes(stage):
    return [p for p in stage.Traverse() if p.IsA(UsdGeom.Mesh)
            and UsdGeom.Imageable(p).ComputeVisibility() != UsdGeom.Tokens.invisible]


def _bounds(prim, cache):
    bounds = cache.ComputeWorldBound(prim).ComputeAlignedRange()
    if bounds.IsEmpty():
        return None
    lo, hi = np.array(bounds.GetMin()), np.array(bounds.GetMax())
    if not np.isfinite([lo, hi]).all():
        raise ValueError(f"Nonfinite bounds: {prim.GetPath()}")
    return {"min": lo.tolist(), "max": hi.tolist(), "size": (hi-lo).tolist()}


def _object_owner(mesh, root):
    """Prefer SDK instances and delivery object groups over material meshes."""
    parent = mesh.GetParent()
    # DirectGeometry is a container for loose faces of the nearest instance.
    if parent.HasAttribute("su:objectRoot") and parent.GetAttribute("su:objectRoot").Get():
        return parent
    if parent and parent != root and parent.GetPath() != Sdf.Path.absoluteRootPath:
        # Group direct siblings only when the parent has no nested mesh-owning groups.
        if all(p.GetParent() == parent for p in Usd.PrimRange(parent) if p.IsA(UsdGeom.Mesh)):
            return parent
    return mesh


def inspect_scene(source: str | Path, scene_id="scene", category="未分类", objects=None, rooms=None) -> dict:
    source = Path(source).resolve()
    identifier(scene_id, "scene_id")
    stage = Usd.Stage.Open(str(source))
    if not stage:
        raise ValueError("Cannot open USD")
    if UsdGeom.GetStageMetersPerUnit(stage) != 1.0 or UsdGeom.GetStageUpAxis(stage) != "Z":
        raise ValueError("USD must be authored in metres with Z up; SKP importer performs conversion")
    if stage.GetStartTimeCode() != stage.GetEndTimeCode() or any(a.GetNumTimeSamples() for p in stage.Traverse() for a in p.GetAttributes()):
        raise ValueError("Animated scenes are not supported by this static pipeline")
    if any(p.IsInstance() or p.IsA(UsdGeom.PointInstancer) for p in stage.Traverse()):
        raise ValueError("Native USD instances require explicit expansion before this version can edit them")
    root = stage.GetDefaultPrim()
    if not root:
        raise ValueError("USD requires a default prim")
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default", "render"])
    meshes = active_meshes(stage)
    mesh_paths = {str(p.GetPath()): p for p in meshes}
    if not meshes:
        raise ValueError("Scene contains no visible meshes")
    if objects is None:
        groups = defaultdict(list)
        for mesh in meshes:
            owner = _object_owner(mesh, root)
            groups[str(owner.GetPath())].append(str(mesh.GetPath()))
        objects = []
        for path, paths in sorted(groups.items()):
            owner = stage.GetPrimAtPath(path)
            semantic = owner.GetParent() if owner.GetName() == "DirectGeometry" else owner
            source_name = semantic.GetAttribute("su:sourcePath").Get() if semantic.HasAttribute("su:sourcePath") else None
            role = semantic.GetCustomDataByKey("su_usd:role") or "unknown"
            objects.append({"object_id": "obj_" + hashlib.sha256(path.encode()).hexdigest()[:16],
                            "name": str(source_name or semantic.GetDisplayName() or semantic.GetName()),
                            "prim_path": path, "mesh_paths": paths, "category": "unknown",
                            "room_id": None, "role": role, "protected": role in HARD_ROLES})
    else:
        objects = [dict(o) for o in objects]
    assigned = [p for o in objects for p in o.get("mesh_paths", [])]
    if len(assigned) != len(set(assigned)) or set(assigned) != set(mesh_paths):
        raise ValueError("Object mesh_paths must cover all visible meshes exactly once")
    if len({o["object_id"] for o in objects}) != len(objects):
        raise ValueError("Duplicate object IDs")
    materials = {}
    for obj in objects:
        identifier(obj["object_id"], "object_id")
        parent = Sdf.Path(obj["prim_path"])
        if not stage.GetPrimAtPath(parent) or not all(Sdf.Path(p).HasPrefix(parent) for p in obj["mesh_paths"]):
            raise ValueError("Object prim_path must contain its mesh_paths")
        obj.setdefault("room_id", None)
        obj.setdefault("role", "unknown")
        obj.setdefault("category", "unknown")
        obj.setdefault("name", stage.GetPrimAtPath(parent).GetName())
        obj["protected"] = bool(obj.get("protected") or obj["role"] in HARD_ROLES)
        obj["triangle_count"] = 0
        obj["material_paths"] = []
        obj["world_aabb"] = _bounds(stage.GetPrimAtPath(parent), cache)
        used = set()
        for path in obj["mesh_paths"]:
            mesh = UsdGeom.Mesh(mesh_paths[path])
            counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), dtype=np.int64)
            obj["triangle_count"] += int(np.maximum(counts-2, 0).sum())
            for p in [mesh.GetPrim(), *[s.GetPrim() for s in UsdGeom.Subset.GetAllGeomSubsets(mesh)]]:
                material = UsdShade.MaterialBindingAPI(p).ComputeBoundMaterial()[0]
                if material:
                    used.add(str(material.GetPath()))
                    materials[str(material.GetPath())] = material
        obj["material_paths"] = sorted(used)
    material_records = []
    for path, material in sorted(materials.items()):
        assets = []
        pending = list(Usd.PrimRange(material.GetPrim()))
        visited = set()
        while pending:
            p = pending.pop()
            if p.GetPath() in visited:
                continue
            visited.add(p.GetPath())
            for a in p.GetAttributes():
                for target in a.GetConnections():
                    connected = stage.GetPrimAtPath(target.GetPrimPath())
                    if connected:
                        pending.append(connected)
                if a.GetTypeName() not in (Sdf.ValueTypeNames.Asset, Sdf.ValueTypeNames.AssetArray) or not a.Get():
                    continue
                values = [a.Get()] if a.GetTypeName() == Sdf.ValueTypeNames.Asset else a.Get()
                for asset in values:
                    resolved = Path(asset.resolvedPath or source.parent / asset.path)
                    if not resolved.is_file():
                        raise ValueError(f"Unresolved texture at {a.GetPath()}")
                    assets.append({"attribute": str(a.GetPath()), "path": str(resolved.resolve()), "sha256": sha256(resolved)})
        material_records.append({"path": path, "name": material.GetPrim().GetName(), "textures": assets})
    layers, assets, unresolved = UsdUtils.ComputeAllDependencies(Sdf.AssetPath(str(source)))
    if unresolved:
        raise ValueError("USD has unresolved dependencies")
    dependencies = {}
    for value in [*(l.realPath for l in layers if l.realPath), *assets]:
        p = Path(str(value))
        if p.is_file():
            dependencies[str(p.resolve())] = sha256(p)
    material_asset_paths = {t["path"] for m in material_records for t in m["textures"]}
    unscoped = [{"path": p, "sha256": digest} for p,digest in dependencies.items()
                if Path(p).suffix.lower() not in {".usd", ".usda", ".usdc"} and p not in material_asset_paths]
    result = {"schema_version": 1, "scene_id": scene_id, "category": category,
              "source_usd": str(source), "source_sha256": sha256(source), "dependencies": dependencies,
              "objects": objects, "rooms": rooms or [], "materials": material_records, "unscoped_assets": unscoped,
              "mesh_count": len(meshes), "triangle_count": sum(o["triangle_count"] for o in objects)}
    content_dependencies = sorted(dependencies.values())
    result["scene_fingerprint"] = digest_json({"source": result["source_sha256"], "dependencies": content_dependencies,
                                             "objects": objects, "rooms": result["rooms"]})
    return result


def verify_dependencies(manifest):
    for path, digest in manifest.get("dependencies", {}).items():
        if not Path(path).is_file() or sha256(path) != digest:
            raise ValueError("Source dependency changed; inspect and plan again")


def retained_scene(manifest, output_usd, semantic_objects=None, rooms=None):
    stage = Usd.Stage.Open(str(output_usd))
    visible = {str(p.GetPath()) for p in active_meshes(stage)}
    objects = []
    semantics = {o["object_id"]: o for o in semantic_objects or []}
    for original in manifest["objects"]:
        paths = [p for p in original["mesh_paths"] if p in visible]
        if not paths:
            continue
        obj = dict(original)
        obj.update(semantics.get(obj["object_id"], {}))
        # Semantic updates cannot move geometry or change authoritative IDs.
        for key in ("object_id", "prim_path"):
            obj[key] = original[key]
        obj["mesh_paths"] = paths
        objects.append(obj)
    return {"scene_id": manifest["scene_id"], "category": manifest["category"], "objects": objects,
            "rooms": manifest["rooms"] if rooms is None else rooms}
