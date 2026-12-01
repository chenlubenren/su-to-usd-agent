"""Build a portable, validated delivery without modifying the source USD.

The public metadata follows the supplied 2.3.0 example. ``scene_metainfo.json``
is the documented ID/room/path bridge, not an invented task-engine schema.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

import numpy as np
from pxr import Ar, Gf, Sdf, Usd, UsdGeom, UsdPhysics, UsdShade


BRIDGE_LIMIT = (
    "scene_metainfo.json validates the documented scene/object/room linkage only; "
    "the complete downstream task-engine schema and runtime were not supplied."
)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _plain(value):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return [_plain(item) for item in value]


def render_meshes(stage) -> dict:
    """Active, defined render meshes at the initial time.

    Instance proxies are intentionally rejected rather than silently omitted.
    The SKP importer emits explicit instance geometry with source provenance.
    """
    meshes = {}
    for prim in stage.Traverse():
        if prim.IsInstance():
            raise ValueError(f"Expand instanceable geometry before delivery: {prim.GetPath()}")
        if not prim.IsA(UsdGeom.Mesh):
            continue
        imageable = UsdGeom.Imageable(prim)
        if imageable.ComputeVisibility() == UsdGeom.Tokens.invisible:
            continue
        if imageable.ComputePurpose() not in (UsdGeom.Tokens.default_, UsdGeom.Tokens.render):
            continue
        meshes[str(prim.GetPath())] = prim
    return meshes


def _asset_values(stage):
    for prim in stage.Traverse():
        for attr in prim.GetAttributes():
            kind = attr.GetTypeName()
            if kind not in (Sdf.ValueTypeNames.Asset, Sdf.ValueTypeNames.AssetArray):
                continue
            for time in [Usd.TimeCode.Default()] + [Usd.TimeCode(t) for t in attr.GetTimeSamples()]:
                value = attr.Get(time)
                if value is not None:
                    yield attr, time, [value] if kind == Sdf.ValueTypeNames.Asset else list(value)


def _stage_signature(stage) -> str:
    """Hash all composed USD values, connections and relationships, not filenames."""
    h = hashlib.sha256()
    for prim in stage.Traverse():
        h.update(str(prim.GetPath()).encode())
        h.update(prim.GetTypeName().encode())
        for attr in sorted(prim.GetAttributes(), key=lambda a: a.GetName()):
            h.update(attr.GetName().encode())
            h.update(str(attr.GetTypeName()).encode())
            for time in [Usd.TimeCode.Default()] + [Usd.TimeCode(t) for t in attr.GetTimeSamples()]:
                h.update(str(time).encode())
                value = attr.Get(time)
                if isinstance(value, Sdf.AssetPath):
                    h.update(value.path.encode())
                elif attr.GetTypeName() == Sdf.ValueTypeNames.AssetArray and value is not None:
                    h.update(json.dumps([item.path for item in value]).encode())
                elif value is not None and hasattr(value, "__len__") and not isinstance(value, str):
                    array = np.asarray(value)
                    if array.dtype.kind != "O":
                        h.update(str(array.dtype).encode())
                        h.update(str(array.shape).encode())
                        h.update(array.tobytes())
                    else:
                        h.update(str(value).encode())
                else:
                    h.update(str(value).encode())
            h.update(str(attr.GetConnections()).encode())
        for rel in sorted(prim.GetRelationships(), key=lambda a: a.GetName()):
            h.update(rel.GetName().encode())
            h.update(str(rel.GetTargets()).encode())
    return h.hexdigest()


def _bound(meshes, cache) -> dict:
    bounds = Gf.Range3d()
    for prim in meshes:
        bounds.UnionWith(cache.ComputeWorldBound(prim).ComputeAlignedRange())
    if bounds.IsEmpty():
        raise ValueError("Object has no finite render bounds")
    low, high = np.asarray(bounds.GetMin()), np.asarray(bounds.GetMax())
    if not np.isfinite(low).all() or not np.isfinite(high).all():
        raise ValueError("Object has non-finite render bounds")
    return {"min": low.tolist(), "max": high.tolist(), "size": (high - low).tolist()}


def _material_paths(meshes) -> list[str]:
    paths = set()
    for mesh in meshes:
        for prim in Usd.PrimRange(mesh):
            if prim.IsA(UsdGeom.Mesh) or prim.IsA(UsdGeom.Subset):
                material, _ = UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()
                if material:
                    paths.add(str(material.GetPath()))
    return sorted(paths)


def _simulation(prim, kg_per_unit=1.0) -> dict:
    collision = rigid = False
    masses, materials, joints = [], set(), []
    for item in Usd.PrimRange(prim):
        if item.HasAPI(UsdPhysics.CollisionAPI):
            collision |= UsdPhysics.CollisionAPI(item).GetCollisionEnabledAttr().Get() is not False
        if item.HasAPI(UsdPhysics.RigidBodyAPI):
            rigid |= UsdPhysics.RigidBodyAPI(item).GetRigidBodyEnabledAttr().Get() is not False
        if item.HasAPI(UsdPhysics.MassAPI):
            mass = UsdPhysics.MassAPI(item).GetMassAttr()
            if mass.HasAuthoredValueOpinion() and mass.Get() > 0:
                # A mass on a parent may already include child mass. Do not sum
                # nested masses into a fabricated total.
                masses.append(float(mass.Get()) * kg_per_unit)
        material, _ = UsdShade.MaterialBindingAPI(item).ComputeBoundMaterial("physics")
        if material and material.GetPrim().HasAPI(UsdPhysics.MaterialAPI):
            materials.add(str(material.GetPath()))
        if item.IsA(UsdPhysics.Joint):
            joint = UsdPhysics.Joint(item)

            def get(name):
                attr = item.GetAttribute(name)
                value = attr.Get() if attr else None
                if isinstance(value, float) and not np.isfinite(value):
                    return None
                return value

            low, high = get("physics:lowerLimit"), get("physics:upperLimit")
            if item.IsA(UsdPhysics.RevoluteJoint):
                low = float(np.deg2rad(low)) if low is not None else None
                high = float(np.deg2rad(high)) if high is not None else None
            joints.append({"prim_path": str(item.GetPath()), "type": item.GetTypeName(),
                           "body0": [str(p) for p in joint.GetBody0Rel().GetTargets()],
                           "body1": [str(p) for p in joint.GetBody1Rel().GetTargets()],
                           "axis": get("physics:axis"), "lower_limit": low, "upper_limit": high})
    root_mass = UsdPhysics.MassAPI(prim).GetMassAttr() if prim.HasAPI(UsdPhysics.MassAPI) else None
    mass_kg = None
    if root_mass and root_mass.HasAuthoredValueOpinion() and root_mass.Get() > 0:
        mass_kg = float(root_mass.Get()) * kg_per_unit
    elif len(masses) == 1:
        mass_kg = masses[0]
    return {"has_collision": bool(collision), "has_rigid_body": bool(rigid), "mass_kg": mass_kg,
            "physics_materials": sorted(materials), "joints": joints}


def _material_record(prim, package_file: str, archive_names: set) -> dict:
    source = UsdShade.Material(prim).ComputeSurfaceSource()
    shader = source[0] if source and source[0] else None

    def value(name):
        inp = shader.GetInput(name) if shader else None
        return _plain(inp.Get()) if inp and not inp.HasConnectedSource() else None

    def texture(name):
        inp = shader.GetInput(name) if shader else None
        if not inp or not inp.HasConnectedSource():
            return None
        node = UsdShade.Shader(inp.GetConnectedSource()[0])
        asset_input = node.GetInput("file")
        asset = asset_input.Get() if asset_input else None
        if not isinstance(asset, Sdf.AssetPath) or not asset.path:
            return None
        internal = Ar.SplitPackageRelativePathInner(asset.path)[1] if Ar.IsPackageRelativePath(asset.path) else asset.path
        packed = f"{package_file}[{internal}]"
        return {"path": packed, "resolved_path": packed, "exists": internal in archive_names}

    physics = {key: None for key in ("static_friction", "dynamic_friction", "restitution", "density_kg_m3")}
    if prim.HasAPI(UsdPhysics.MaterialAPI):
        api = UsdPhysics.MaterialAPI(prim)
        for key, attr in (("static_friction", api.GetStaticFrictionAttr()), ("dynamic_friction", api.GetDynamicFrictionAttr()),
                          ("restitution", api.GetRestitutionAttr()), ("density_kg_m3", api.GetDensityAttr())):
            if attr.HasAuthoredValueOpinion():
                physics[key] = attr.Get()
    color, alpha = value("diffuseColor"), value("opacity")
    return {"name": prim.GetName(), "prim_path": str(prim.GetPath()),
            "base_color_rgba": color + [float(alpha if alpha is not None else 1)] if color is not None else None,
            "roughness": value("roughness"), "metallic": value("metallic"), "emission_rgb": value("emissiveColor"),
            "emission_strength": None, "alpha": alpha,
            "maps": {key: texture(attr) for key, attr in (("albedo", "diffuseColor"), ("normal", "normal"),
                       ("roughness", "roughness"), ("metallic", "metallic"), ("occlusion", "occlusion"))}, "physics": physics}


def _metadata(stage, scene: dict, package_file: str, root_member: str, archive_names: set, texture_count: int) -> dict:
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default", "render"])
    products = []
    for obj in scene["objects"]:
        prim = stage.GetPrimAtPath(obj["prim_path"])
        meshes = [stage.GetPrimAtPath(path) for path in obj["mesh_paths"]]
        materials = _material_paths(meshes)
        stats = dict(mesh_count=len(meshes), vertex_count=0, face_count=0, uv_layer_count=0,
                     vertex_color_layer_count=0, material_slot_count=len(materials))
        for item in meshes:
            mesh = UsdGeom.Mesh(item)
            stats["vertex_count"] += len(mesh.GetPointsAttr().Get())
            stats["face_count"] += len(mesh.GetFaceVertexCountsAttr().Get())
            for pv in UsdGeom.PrimvarsAPI(item).GetPrimvars():
                if pv.Get() is not None:
                    stats["uv_layer_count"] += int(str(pv.GetTypeName()) in ("texCoord2f[]", "texCoord3f[]", "texCoord2d[]"))
                    stats["vertex_color_layer_count"] += int(str(pv.GetTypeName()) in ("color3f[]", "color4f[]"))
        xf = UsdGeom.Xformable(prim)
        if not xf:
            raise ValueError(f"Object root is not transformable: {obj['prim_path']}")
        local = xf.GetLocalTransformation()
        products.append({"id": obj["object_id"], "name": obj["name"], "prim_path": obj["prim_path"],
            "type": obj.get("category"), "model_path": f"{package_file}[{root_member}]", "mesh_stats": stats,
            "material_slots": [{"slot": i, "material_name": Sdf.Path(path).name, "material_prim_path": path}
                               for i, path in enumerate(materials)],
            "transform": {"local_scale": _plain(Gf.Transform(local).GetScale()), "local_matrix4x4": _plain(local),
                          "world_matrix4x4": _plain(xf.ComputeLocalToWorldTransform(Usd.TimeCode.Default()))},
            "world_aabb": _bound(meshes, cache), "simulation": _simulation(prim, UsdPhysics.GetStageKilogramsPerUnit(stage))})
    materials = [_material_record(p, package_file, archive_names) for p in stage.Traverse() if p.IsA(UsdShade.Material)]
    return {"schema": "isaac_standardized_scene_metadata", "schema_version": "2.3.0",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(), "scene_id": scene["scene_id"],
        "units": {"length": "meters", "angle": "radians", "mass": "kilograms"},
        "coordinate_system": {"handedness": "right", "stage_up_axis": str(UsdGeom.GetStageUpAxis(stage)),
                              "note": "Product transforms and AABBs remain in the USD Stage coordinate system."},
        "usd": {"file": package_file, "root_prim_path": str(stage.GetDefaultPrim().GetPath()),
                "meters_per_unit": UsdGeom.GetStageMetersPerUnit(stage), "kilograms_per_unit": UsdPhysics.GetStageKilogramsPerUnit(stage)},
        "products": products, "materials": materials,
        "build_stats": {"product_count": len(products), "material_count": len(materials),
                        "mesh_count": sum(p["mesh_stats"]["mesh_count"] for p in products),
                        "dependency_asset_count": texture_count,
                        "material_with_texture_count": sum(any(m["maps"].values()) for m in materials),
                        "resolved_texture_binding_count": sum(v is not None for m in materials for v in m["maps"].values())}}


def _mesh_descendants(mesh_paths):
    """Index exact prim ancestors once, retaining nested-root overlap evidence."""
    descendants = {}
    for path in mesh_paths:
        ancestor = Sdf.Path(path)
        while ancestor and ancestor != Sdf.Path.absoluteRootPath:
            descendants.setdefault(str(ancestor), set()).add(path)
            ancestor = ancestor.GetParentPath()
        descendants.setdefault("/", set()).add(path)
    return descendants


def _validate_scene(stage, scene):
    meshes = render_meshes(stage)
    if not meshes:
        raise ValueError("Delivery requires at least one visible render mesh")
    if not stage.GetDefaultPrim():
        raise ValueError("USD must have a valid defaultPrim")
    if UsdGeom.GetStageMetersPerUnit(stage) != 1.0 or UsdGeom.GetStageUpAxis(stage) != "Z":
        raise ValueError("Delivery requires authored meters and Z-up; normalize at import")
    if UsdPhysics.GetStageKilogramsPerUnit(stage) != 1.0:
        raise ValueError("Delivery requires kilogram mass units")
    if not isinstance(scene.get("objects"), list) or not isinstance(scene.get("rooms", []), list):
        raise ValueError("Scene objects and rooms must be arrays")
    descendant_index = _mesh_descendants(meshes)
    ids, roots, assigned = [], [], []
    room_ids = [r["room_id"] for r in scene.get("rooms", [])]
    if len(room_ids) != len(set(room_ids)):
        raise ValueError("Duplicate room IDs")
    for obj in scene["objects"]:
        for key in ("object_id", "name", "prim_path"):
            if not isinstance(obj.get(key), str) or not obj[key].strip():
                raise ValueError(f"Object requires {key}")
        ids.append(obj["object_id"])
        roots.append(obj["prim_path"])
        root = stage.GetPrimAtPath(obj["prim_path"])
        if not root:
            raise ValueError(f"Unknown object root: {obj['prim_path']}")
        own = obj.get("mesh_paths")
        if not isinstance(own, list) or not own:
            raise ValueError(f"Object has no mesh_paths: {obj['object_id']}")
        if any(path not in meshes or not Sdf.Path(path).HasPrefix(root.GetPath()) for path in own):
            raise ValueError(f"Object contains unknown, hidden or unrelated mesh: {obj['object_id']}")
        descendants = descendant_index.get(str(root.GetPath()), set())
        if set(own) != descendants:
            raise ValueError(f"Object root must own all its render descendants: {obj['object_id']}")
        assigned.extend(own)
        if obj.get("room_id") is not None and obj["room_id"] not in room_ids:
            raise ValueError(f"Unknown room for object: {obj['object_id']}")
    if len(ids) != len(set(ids)) or len(roots) != len(set(roots)):
        raise ValueError("Duplicate object ID or object root")
    if len(assigned) != len(set(assigned)) or set(assigned) != set(meshes):
        raise ValueError("Object mesh_paths must exactly cover render meshes once")
    for path, prim in meshes.items():
        mesh = UsdGeom.Mesh(prim)
        points = np.asarray(mesh.GetPointsAttr().Get())
        indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), dtype=np.int64)
        counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), dtype=np.int64)
        if points.ndim != 2 or points.shape[1] != 3 or not np.isfinite(points).all():
            raise ValueError(f"Invalid mesh points: {path}")
        if not len(indices) or counts.sum() != len(indices) or np.any(counts < 3) or indices.min() < 0 or indices.max() >= len(points):
            raise ValueError(f"Invalid mesh indices: {path}")
    return meshes


def _english(value):
    return isinstance(value, str) and bool(re.search("[A-Za-z]", value)) and not re.search(r"[\u3400-\u9fff\uac00-\ud7af]", value)


def _understanding(scene, bridge_path, usdz_path, allow_incomplete):
    errors = list(scene.get("understanding_errors", []))
    pending = scene.get("needs_review", [])
    if pending:
        errors.append("Scene has unresolved review items.")
    objects, rooms = [], []
    for obj in scene["objects"]:
        record = {"object_id": obj["object_id"], "room_id": obj.get("room_id"),
                  "description": obj.get("description"), "aliases": obj.get("aliases", []),
                  "referring_expressions": obj.get("referring_expressions", []), "relations": obj.get("relations", [])}
        for key in ("appearance", "identity_attributes", "spatial_description"):
            if key in obj:
                record[key] = obj[key]
        if not _english(record["description"]):
            errors.append(f"Object {obj['object_id']} needs a grounded English description.")
            record["description"] = "Semantic description is pending review."
        objects.append(record)
    for room in scene.get("rooms", []):
        record = {key: room[key] for key in ("room_id", "description", "room_role", "role_evidence", "role_confidence") if key in room}
        if not _english(record.get("description")):
            errors.append(f"Room {room['room_id']} needs a grounded English description.")
            record["description"] = "Room description is pending review."
        rooms.append(record)
    if errors and not allow_incomplete:
        raise ValueError("Semantic delivery is incomplete: " + "; ".join(str(x) for x in errors[:10]))
    return {"schema_version": 1, "scene_id": scene["scene_id"], "objects": objects, "rooms": rooms,
            "relations": [], "inputs": {"scene_metainfo_sha256": _sha(bridge_path), "scene_usdz_sha256": _sha(usdz_path)},
            "build_status": "incomplete" if errors else "complete", "understanding_errors": errors}


def build_delivery(source_usd: Path, destination: Path, scene: dict, *, allow_incomplete=False) -> dict:
    """Write one complete project directory; never overwrite a delivery or source.

    ``destination`` is typically ``交付模型/<category>/项目N``. The caller selects
    category/number; the builder validates and atomically installs that directory.
    ``allow_incomplete`` permits missing semantic review only, never corrupt USD.
    """
    source_usd, destination = Path(source_usd).resolve(), Path(destination).resolve()
    scene_id = scene.get("scene_id")
    if not isinstance(scene_id, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,79}", scene_id):
        raise ValueError("scene_id must be an ASCII identifier, starting with a letter")
    if destination.exists():
        raise FileExistsError(f"Delivery already exists: {destination}")
    if not source_usd.is_file():
        raise FileNotFoundError(source_usd)
    source_hash = _sha(source_usd)
    original = Usd.Stage.Open(str(source_usd))
    if not original:
        raise ValueError("Unable to open source USD")
    _validate_scene(original, scene)
    # Flatten composition but preserve transforms, paths, material bindings,
    # per-corner attributes, visibility and authored physics.
    layer = original.Flatten()
    # Flatten adds a local source filename to documentation; it is not part of
    # the scene contract and should not leak the input machine's directory.
    layer.documentation = "Prepared with SU to USD Pipeline."
    stage = Usd.Stage.Open(layer)
    dependencies = {}
    resource_names = {}
    with tempfile.TemporaryDirectory(prefix="su_usd_delivery_") as work:
        work = Path(work)
        texture_dir = work / "textures"
        texture_dir.mkdir()
        for attr, time, values in list(_asset_values(stage)):
            rewritten = []
            for asset in values:
                if not asset.path:
                    rewritten.append(asset)
                    continue
                resolved = asset.resolvedPath or str(Ar.GetResolver().Resolve(asset.path))
                if not resolved:
                    raise ValueError(f"Unresolved asset at {attr.GetPath()}")
                if Ar.IsPackageRelativePath(resolved):
                    handle = Ar.GetResolver().OpenAsset(Ar.ResolvedPath(resolved))
                    if not handle:
                        raise ValueError(f"Unreadable packaged asset at {attr.GetPath()}")
                    contents = bytes(handle.GetBuffer())
                    suffix = Path(Ar.SplitPackageRelativePathInner(resolved)[1]).suffix.lower()
                else:
                    file = Path(resolved)
                    if not file.is_file():
                        raise ValueError(f"Missing asset at {attr.GetPath()}")
                    contents, suffix = file.read_bytes(), file.suffix.lower()
                digest = hashlib.sha256(contents).hexdigest()
                name = resource_names.setdefault(digest, digest + suffix)
                (texture_dir / name).write_bytes(contents)
                dependencies[name] = {"sha256": digest, "bytes": len(contents)}
                rewritten.append(Sdf.AssetPath("textures/" + name))
            attr.Set(rewritten[0] if attr.GetTypeName() == Sdf.ValueTypeNames.Asset else rewritten, time)
        usd_path, usdz_path = work / f"{scene_id}.usd", work / f"{scene_id}.usdz"
        if not layer.Export(str(usd_path), args={"format": "usdc"}):
            raise RuntimeError("Unable to export delivery USD")
        # Sdf's writer applies USDZ alignment while retaining the same relative
        # resource paths as the editable scene. The dependency set is already
        # complete because composition was flattened and every asset inspected.
        archive_writer = Sdf.ZipFileWriter.CreateNew(str(usdz_path))
        if not archive_writer.AddFile(str(usd_path), usd_path.name):
            raise RuntimeError("Unable to add the USDZ root layer")
        for name in sorted(dependencies):
            if not archive_writer.AddFile(str(texture_dir / name), "textures/" + name):
                raise RuntimeError("Unable to add a USDZ resource")
        if not archive_writer.Save():
            raise RuntimeError("Unable to create USDZ package")
        del archive_writer
        editable = Usd.Stage.Open(str(usd_path))
        packed = Usd.Stage.Open(str(usdz_path))
        if not editable or not packed or _stage_signature(editable) != _stage_signature(packed):
            raise ValueError("USDZ round trip changed composed scene data")
        with zipfile.ZipFile(usdz_path) as archive:
            names = archive.namelist()
            root_member = names[0]
            archive_names = set(names)
            actual_resources = {name: hashlib.sha256(archive.read(name)).hexdigest() for name in names[1:]}
        if actual_resources != {"textures/" + name: item["sha256"] for name, item in dependencies.items()}:
            raise ValueError("USDZ resource bytes do not match external assets")
        _validate_scene(packed, scene)
        metadata = _metadata(packed, scene, usdz_path.name, root_member, archive_names, len(dependencies))
        metadata_path = work / f"{scene_id}_metadata.json"
        _write(metadata_path, metadata)
        bridge = {"scene": {"scene_id": scene_id},
                  "objects": [{"object_id": o["object_id"], "room_id": o.get("room_id"), "prim_path": o["prim_path"]} for o in scene["objects"]],
                  "rooms": [{"room_id": room["room_id"]} for room in scene.get("rooms", [])]}
        bridge_path = work / "scene_metainfo.json"
        _write(bridge_path, bridge)
        understanding = _understanding(scene, bridge_path, usdz_path, allow_incomplete)
        understanding_path = work / "scene_understanding.json"
        _write(understanding_path, understanding)
        report = {"schema_version": 1, "scene_id": scene_id, "category": scene.get("category", ""),
                  "build_status": understanding["build_status"], "source_sha256": source_hash, "source_unchanged": True,
                  "files": {path.name: _sha(path) for path in (usd_path, usdz_path, metadata_path, bridge_path, understanding_path)},
                  "textures": dependencies, "object_mesh_paths": {o["object_id"]: o["mesh_paths"] for o in scene["objects"]},
                  "limits": [BRIDGE_LIMIT, "Physics and task usability require validation in the target simulator."]}
        _write(work / "package-report.json", report)
        from .validation import validate_delivery
        validation = validate_delivery(work)
        if validation["errors"]:
            raise ValueError("Delivery validation failed: " + json.dumps(validation["errors"][:10], ensure_ascii=False))
        if not allow_incomplete and validation["build_status"] != "complete":
            raise ValueError("Cannot publish incomplete semantic delivery")
        if _sha(source_usd) != source_hash:
            raise ValueError("Source USD changed during delivery build")
        # Release USD handles before Windows temporary directory cleanup.
        del editable, packed, stage, layer, original
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".su-usd-writing-", dir=destination.parent))
        try:
            shutil.copytree(work, temporary, dirs_exist_ok=True)
            if destination.exists():
                raise FileExistsError(destination)
            os.rename(temporary, destination)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    return {**report, "destination": str(destination), "validation": validation}
