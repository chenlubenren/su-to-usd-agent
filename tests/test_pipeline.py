import copy
from pathlib import Path

import pytest
from pxr import Usd, UsdGeom, UsdShade

from su_usd.common import read_json, sha256, write_json
from su_usd.demo import create_demo
from su_usd.pipeline import run_job, text_audit_errors, validate_plan
from su_usd.scene import inspect_scene


def test_end_to_end_text_cleanup_protects_interaction_and_packages(tmp_path):
    files = create_demo(tmp_path/"inputs")
    source_digest = sha256(files["source"])
    result = run_job(files["reviewed_job"])
    assert result["status"] == "passed"
    destination = Path(result["output"])
    stage = Usd.Stage.Open(str(destination/"demo.usd"))
    assert stage.GetPrimAtPath("/World/Block/Mesh")
    assert stage.GetPrimAtPath("/World/Floor/Mesh")
    assert not stage.GetPrimAtPath("/World/Lettering/Left")
    assert not stage.GetPrimAtPath("/World/Materials/Printed/Texture")
    assert str(tmp_path) not in stage.GetRootLayer().documentation
    assert sha256(files["source"]) == source_digest
    from su_usd.validation import validate_delivery
    assert not validate_delivery(destination).get("errors")
    assert read_json(destination/"scene_understanding.json")["build_status"] == "complete"
    assert {o["object_id"] for o in read_json(destination/"scene_understanding.json")["objects"]} == {"floor", "table", "block"}
    assert read_json(destination/"qa_report.json")["simulation"]["status"] == "not_run"
    assert not list((destination/"textures").glob("*")), "Text image must not be shipped as an unused asset"
    with pytest.raises(FileExistsError):
        run_job(files["reviewed_job"])


def test_stale_texture_and_protection_downgrade_rejected(tmp_path):
    create_demo(tmp_path)
    manifest = read_json(tmp_path/"manifest.json")
    plan = read_json(tmp_path/"reviewed-plan.json")
    changed = copy.deepcopy(plan)
    changed["semantic_objects"] = [{"object_id": "block", "role": "decoration", "protected": False}]
    with pytest.raises(ValueError, match="downgrade"):
        validate_plan(manifest, changed)
    (tmp_path/"printed.png").write_bytes(b"changed image")
    with pytest.raises(ValueError, match="dependency changed"):
        validate_plan(manifest, plan)


def test_missing_text_audit_blocks_complete_delivery(tmp_path):
    files = create_demo(tmp_path)
    plan = read_json(tmp_path/"reviewed-plan.json")
    plan.pop("text_policy")
    write_json(tmp_path/"reviewed-plan.json", plan)
    with pytest.raises(ValueError):
        run_job(files["reviewed_job"])
    assert not (tmp_path/"delivery"/"演示"/"项目1").exists()


def test_partial_text_geometry_removal_does_not_clear_audit(tmp_path):
    create_demo(tmp_path)
    manifest = read_json(tmp_path/"manifest.json")
    plan = read_json(tmp_path/"reviewed-plan.json")
    plan["actions"][1] = {"action": "remove_roof_part", "object_id": "lettering", "parameters": {"mesh_paths": ["/World/Lettering/Left"]}}
    assert any("lettering" in e for e in text_audit_errors(manifest, plan))


def test_manifest_coverage_and_nested_paths(tmp_path):
    create_demo(tmp_path)
    spec = read_json(tmp_path/"scene-spec.json")
    spec["objects"][0]["mesh_paths"].append("/World/Block/Mesh")
    with pytest.raises(ValueError, match="exactly once"):
        inspect_scene(tmp_path/"demo.usdc", objects=spec["objects"])


def test_external_shared_shader_is_in_text_audit(tmp_path):
    from pxr import Sdf
    create_demo(tmp_path)
    stage = Usd.Stage.Open(str(tmp_path/"demo.usdc"))
    layer = stage.GetRootLayer()
    Sdf.CopySpec(layer, "/World/Materials/Printed/Texture", layer, "/World/SharedImage")
    surface = UsdShade.Shader(stage.GetPrimAtPath("/World/Materials/Printed/Surface"))
    surface.GetInput("diffuseColor").ConnectToSource(UsdShade.Shader(stage.GetPrimAtPath("/World/SharedImage")).ConnectableAPI(), "rgb")
    stage.RemovePrim("/World/Materials/Printed/Texture")
    layer.Save()
    manifest = inspect_scene(tmp_path/"demo.usdc")
    assert len(manifest["materials"][0]["textures"]) == 1
    assert not manifest["unscoped_assets"]


def test_changed_material_requires_updated_semantics(tmp_path):
    files = create_demo(tmp_path)
    plan = read_json(tmp_path/"reviewed-plan.json")
    plan.pop("post_edit_semantic_objects")
    write_json(tmp_path/"reviewed-plan.json", plan)
    with pytest.raises(ValueError, match="Post-edit semantics"):
        run_job(files["reviewed_job"])
    assert not (tmp_path/"delivery"/"演示"/"项目1").exists()


def test_pipeline_report_failure_does_not_publish(tmp_path, monkeypatch):
    import su_usd.pipeline as pipeline
    files = create_demo(tmp_path)
    original = pipeline.write_json
    def fail_report(path, data):
        if Path(path).name == "qa_report.json":
            raise OSError("Simulated report write failure")
        original(path, data)
    monkeypatch.setattr(pipeline, "write_json", fail_report)
    with pytest.raises(OSError, match="Simulated"):
        run_job(files["reviewed_job"])
    assert not (tmp_path/"delivery"/"演示"/"项目1").exists()


def test_missing_semantics_draft_never_reports_passed(tmp_path):
    files = create_demo(tmp_path)
    spec = read_json(tmp_path/"scene-spec.json")
    spec["objects"][0].pop("description")
    write_json(tmp_path/"scene-spec.json", spec)
    manifest = inspect_scene(tmp_path/"demo.usdc", "demo", "演示", spec["objects"], spec["rooms"])
    plan = read_json(tmp_path/"reviewed-plan.json")
    plan["scene_fingerprint"] = manifest["scene_fingerprint"]
    write_json(tmp_path/"reviewed-plan.json", plan)
    job = read_json(files["reviewed_job"])
    job["allow_incomplete"] = True
    write_json(files["reviewed_job"], job)
    result = run_job(files["reviewed_job"])
    assert result["status"] == "needs_review"
    assert read_json(Path(result["output"])/"scene_understanding.json")["build_status"] == "incomplete"


def test_mixed_direct_and_nested_meshes_have_disjoint_owners(tmp_path):
    from pxr import Sdf
    create_demo(tmp_path)
    stage = Usd.Stage.Open(str(tmp_path/"demo.usdc"))
    UsdGeom.Xform.Define(stage, "/World/Floor/Nested")
    Sdf.CopySpec(stage.GetRootLayer(), "/World/Block/Mesh", stage.GetRootLayer(), "/World/Floor/Nested/Mesh")
    stage.GetRootLayer().Save()
    manifest = inspect_scene(tmp_path/"demo.usdc")
    roots = [Sdf.Path(o["prim_path"]) for o in manifest["objects"]]
    assert all(not a.HasPrefix(b) for a in roots for b in roots if a != b)
