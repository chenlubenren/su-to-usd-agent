"""Behavioral checks against real USD stages and USDZ archives."""
import copy
import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics, UsdShade

from su_usd.delivery import build_delivery, _mesh_descendants, _validate_scene
from su_usd.validation import validate_delivery


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_mesh_descendants_preserves_nested_and_lexical_boundaries():
    paths = ["/World/Table/mesh", "/World/Table/Drawer/mesh", "/World/Table2/mesh"]
    index = _mesh_descendants(paths)
    assert index["/World/Table"] == set(paths[:2])
    assert index["/World/Table/Drawer"] == {paths[1]}
    assert index[paths[0]] == {paths[0]}
    assert index["/"] == set(paths)


def test_nested_object_roots_still_reject_duplicate_mesh_ownership(scene_source):
    source, scene = scene_source
    stage = Usd.Stage.Open(str(source))
    nested = copy.deepcopy(scene["objects"][0])
    nested.update(object_id="nested_mesh", prim_path=nested["mesh_paths"][0])
    scene["objects"].append(nested)
    with pytest.raises(ValueError, match="exactly cover render meshes once"):
        _validate_scene(stage, scene)


@pytest.fixture
def scene_source(tmp_path):
    folder = tmp_path / "源模型"
    folder.mkdir()
    source = folder / "source.usda"
    Image.new("RGB", (8, 8), (220, 180, 120)).save(folder / "wood.png")
    stage = Usd.Stage.CreateNew(str(source))
    world = UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(world.GetPrim())
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdGeom.SetStageUpAxis(stage, "Z")
    material = UsdShade.Material.Define(stage, "/World/Materials/Wood")
    shader = UsdShade.Shader.Define(stage, "/World/Materials/Wood/Surface")
    shader.CreateIdAttr("UsdPreviewSurface")
    shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(.5)
    shader.CreateInput("opacity", Sdf.ValueTypeNames.Float).Set(1.)
    texture = UsdShade.Shader.Define(stage, "/World/Materials/Wood/Image")
    texture.CreateIdAttr("UsdUVTexture")
    texture.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath("wood.png"))
    texture.CreateOutput("rgb", Sdf.ValueTypeNames.Float3)
    shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).ConnectToSource(texture.ConnectableAPI(), "rgb")
    material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
    objects = []
    for i, name in enumerate(("Table", "Shelf")):
        root = UsdGeom.Xform.Define(stage, "/World/" + name)
        root.AddTranslateOp().Set(Gf.Vec3d(i * 2, 0, 1))
        mesh = UsdGeom.Mesh.Define(stage, f"/World/{name}/mesh")
        mesh.CreatePointsAttr([Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 0, 0), Gf.Vec3f(0, 1, 0)])
        mesh.CreateFaceVertexCountsAttr([3])
        mesh.CreateFaceVertexIndicesAttr([0, 1, 2])
        mesh.CreateSubdivisionSchemeAttr("none")
        mesh.CreateExtentAttr([Gf.Vec3f(0), Gf.Vec3f(1, 1, 0)])
        uv = UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, "faceVarying")
        uv.Set([Gf.Vec2f(0, 0), Gf.Vec2f(1, 0), Gf.Vec2f(0, 1)])
        UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
        if i == 0:
            UsdPhysics.CollisionAPI.Apply(mesh.GetPrim())
            UsdPhysics.MassAPI.Apply(root.GetPrim()).CreateMassAttr(12.)
        objects.append({"object_id": name.lower(), "name": name, "category": "furniture",
                        "prim_path": str(root.GetPath()), "mesh_paths": [str(mesh.GetPath())],
                        "room_id": "room_main", "role": "support", "protected": True,
                        "description": f"A wooden {name.lower()} stands in the main room.",
                        "appearance": "Brown wood", "identity_attributes": {"material": "wood"},
                        "aliases": [], "referring_expressions": [],
                        "relations": [{"type": "inside", "target_room_id": "room_main"}]})
    stage.GetRootLayer().Save()
    del stage
    return source, {"scene_id": "scene_fixture", "category": "office", "objects": objects,
                    "rooms": [{"room_id": "room_main", "description": "A room containing wooden furniture.",
                               "room_role": "office", "role_confidence": "high"}]}


def test_portable_package_preserves_nested_objects_and_transforms(scene_source, tmp_path):
    source, scene = scene_source
    before = _hash(source)
    target = tmp_path / "交付模型" / "办公室" / "项目1"
    result = build_delivery(source, target, scene)
    assert result["build_status"] == "complete"
    assert result["validation"]["errors"] == []
    assert _hash(source) == before
    assert validate_delivery(target)["build_status"] == "complete"
    metadata = json.loads((target / "scene_fixture_metadata.json").read_text(encoding="utf-8"))
    assert metadata["products"][1]["world_aabb"]["min"] == [2., 0., 1.]
    assert metadata["products"][0]["simulation"]["mass_kg"] == 12.
    assert metadata["products"][0]["simulation"]["has_collision"] is True
    assert metadata["products"][1]["simulation"]["mass_kg"] is None
    assert metadata["products"][0]["mesh_stats"]["mesh_count"] == 1
    assert len(list((target / "textures").iterdir())) == 1
    assert "source.usda" not in (target / "package-report.json").read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        build_delivery(source, target, scene)


def test_missing_semantics_refuses_complete_and_allows_explicit_draft(scene_source, tmp_path):
    source, scene = scene_source
    del scene["objects"][0]["description"]
    target = tmp_path / "not_complete"
    with pytest.raises(ValueError, match="incomplete"):
        build_delivery(source, target, scene)
    assert not target.exists()
    result = build_delivery(source, target, scene, allow_incomplete=True)
    assert result["build_status"] == "incomplete"
    assert result["validation"]["status"] == "incomplete"
    assert validate_delivery(target)["build_status"] == "incomplete"


def test_catches_tampered_bridge_hash(scene_source, tmp_path):
    source, scene = scene_source
    target = tmp_path / "delivery"
    build_delivery(source, target, scene)
    bridge = target / "scene_metainfo.json"
    bridge.write_text(bridge.read_text(encoding="utf-8") + " ", encoding="utf-8")
    report_file = target / "package-report.json"
    report = json.loads(report_file.read_text(encoding="utf-8"))
    # Even if the outer report is refreshed, the semantic hash binding is stale.
    report["files"]["scene_metainfo.json"] = _hash(bridge)
    report_file.write_text(json.dumps(report), encoding="utf-8")
    result = validate_delivery(target)
    assert result["errors"]
    assert any("scene_metainfo_sha256" in item["path"] for item in result["errors"])


def test_catches_tampered_external_texture(scene_source, tmp_path):
    source, scene = scene_source
    target = tmp_path / "delivery"
    build_delivery(source, target, scene)
    next((target / "textures").iterdir()).write_bytes(b"changed")
    assert validate_delivery(target)["build_status"] == "failed"


def test_requires_exact_disjoint_object_mesh_coverage(scene_source, tmp_path):
    source, scene = scene_source
    scene["objects"].pop()
    with pytest.raises(ValueError, match="exactly cover"):
        build_delivery(source, tmp_path / "delivery", scene)


def test_unknown_semantic_relation_rejected_even_for_draft(scene_source, tmp_path):
    source, scene = scene_source
    scene["objects"][0]["relations"] = [{"type": "on", "target_object_id": "deleted_table"}]
    with pytest.raises(ValueError, match="validation failed"):
        build_delivery(source, tmp_path / "delivery", scene, allow_incomplete=True)


def test_missing_asset_refuses_partial_delivery(scene_source, tmp_path):
    source, scene = scene_source
    (source.parent / "wood.png").unlink()
    with pytest.raises(ValueError, match="asset"):
        build_delivery(source, tmp_path / "delivery", scene)
    assert not (tmp_path / "delivery").exists()


def test_extra_metadata_field_rejected(scene_source, tmp_path):
    source, scene = scene_source
    target = tmp_path / "delivery"
    build_delivery(source, target, scene)
    metadata_file = target / "scene_fixture_metadata.json"
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    metadata["invented_field"] = True
    metadata_file.write_text(json.dumps(metadata), encoding="utf-8")
    report_file = target / "package-report.json"
    report = json.loads(report_file.read_text(encoding="utf-8"))
    report["files"][metadata_file.name] = _hash(metadata_file)
    report_file.write_text(json.dumps(report), encoding="utf-8")
    result = validate_delivery(target)
    assert result["errors"]
    assert any("unknown fields" in item["message"] for item in result["errors"])


def test_packaged_usdz_input_repackages_embedded_resources(scene_source, tmp_path):
    source, scene = scene_source
    first = tmp_path / "first"
    build_delivery(source, first, scene)
    second = tmp_path / "second"
    result = build_delivery(first / "scene_fixture.usdz", second, scene)
    assert result["validation"]["errors"] == []
    assert {p.name: p.read_bytes() for p in (first / "textures").iterdir()} == {
        p.name: p.read_bytes() for p in (second / "textures").iterdir()}


def test_corrupt_json_is_a_failed_validation_not_exception(scene_source, tmp_path):
    source, scene = scene_source
    target = tmp_path / "delivery"
    build_delivery(source, target, scene)
    (target / "package-report.json").write_text('{"scene_id": []}', encoding="utf-8")
    assert validate_delivery(target)["build_status"] == "failed"


def test_conflicting_unique_expressions_cannot_publish(scene_source, tmp_path):
    source, scene = scene_source
    for obj in scene["objects"]:
        obj["referring_expressions"] = [{"text": "the wooden furniture", "unique": True}]
    with pytest.raises(ValueError, match="validation failed"):
        build_delivery(source, tmp_path / "delivery", scene)
