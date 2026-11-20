"""Inspectable stages, immutable sources, reviewed plans and standard packaging."""
from __future__ import annotations

import copy
import os
from pathlib import Path
import uuid

from .client import ModelClient
from .common import folder_name, identifier, read_json, sha256, write_json
from .planner import generate_plan
from .scene import HARD_ROLES, inspect_scene, retained_scene, verify_dependencies

ALLOWED_ACTIONS = {"keep", "remove_object", "remove_roof_part", "remove_text_geometry", "strip_text_material",
                   "repair_coplanar_region", "replace_proxy", "simplify_mesh", "request_review"}


def validate_plan(manifest, plan):
    if plan.get("source_sha256") != manifest["source_sha256"]:
        raise ValueError("Plan was created for a different source file")
    if plan.get("scene_fingerprint") != manifest["scene_fingerprint"]:
        raise ValueError("Plan scene fingerprint differs (geometry, assets, or object mapping changed)")
    objects = {o["object_id"]: o for o in manifest["objects"]}
    materials = {m["path"] for m in manifest["materials"]}
    if not isinstance(plan.get("actions"), list):
        raise ValueError("Plan actions must be an array")
    semantics = plan.get("semantic_objects", [])
    if not isinstance(semantics, list) or any(not isinstance(o, dict) or o.get("object_id") not in objects for o in semantics):
        raise ValueError("Unknown semantic object ID")
    if len({o["object_id"] for o in semantics}) != len(semantics):
        raise ValueError("Duplicate semantic object ID")
    for obj in semantics:
        original = objects[obj["object_id"]]
        if original["protected"] and (obj.get("protected") is False or obj.get("role", original["role"]) != original["role"]):
            raise ValueError("Plan cannot downgrade protected object role")
        if any(k in obj and obj[k] != original.get(k) for k in ("mesh_paths", "prim_path")):
            raise ValueError("Semantic updates cannot redirect geometry")
    for action in plan["actions"]:
        if not isinstance(action, dict) or action.get("action") not in ALLOWED_ACTIONS:
            raise ValueError("Unknown pipeline action")
        if not isinstance(action.get("parameters", {}), dict):
            raise ValueError("Action parameters must be an object")
        if action["action"] == "strip_text_material":
            if action.get("material_path") not in materials:
                raise ValueError("Unknown material path")
        elif action.get("object_id") not in objects:
            raise ValueError("Unknown action object ID")
    verify_dependencies(manifest)


def diagnostic_errors(diagnostics, manifest, plan):
    """Do not silently publish detected overlaps just because schema validation passed."""
    issues = []
    if diagnostics["coverage"].get("truncated"):
        issues.append("Geometric diagnostic coverage exceeded supported budgets")
    decisions = plan.get("diagnostic_decisions", [])
    accepted = {tuple(sorted(d.get("mesh_paths", []))) for d in decisions
                if d.get("decision") == "keep" and isinstance(d.get("reason"), str) and d["reason"].strip()}
    for pair in diagnostics["coplanar_overlaps"]:
        key = tuple(sorted([pair["source_mesh_path"],pair["target_mesh_path"]]))
        if key not in accepted:
            issues.append("Coplanar overlap needs a repair or documented keep decision: " + " | ".join(key))
    roles = {o["object_id"]:o for o in manifest["objects"]}
    for candidate in diagnostics["roof_candidates"]:
        obj = roles[candidate["object_id"]]
        if not obj.get("protected") and obj.get("role") not in HARD_ROLES and (candidate["mesh_path"],) not in accepted:
            issues.append("High planar cover candidate needs review: " + candidate["object_id"])
    return sorted(set(issues))


def text_audit_errors(manifest, plan):
    policy = plan.get("text_policy", {})
    if policy.get("enabled") is not True:
        return ["Text removal audit has not been performed"]
    audit = policy.get("audit", {})
    errors = []
    if manifest.get("unscoped_assets"):
        errors.append("Assets outside material networks require explicit text-scope review")
    material_actions = {a.get("material_path") for a in plan["actions"] if a["action"] == "strip_text_material"}
    removed = {a.get("object_id") for a in plan["actions"] if a["action"] in {"remove_object", "remove_text_geometry", "remove_roof_part"}
               and not a.get("parameters", {}).get("mesh_paths")}
    required = {(m["path"], t["sha256"]) for m in manifest["materials"] for t in m["textures"]}
    records = {}
    for entry in audit.get("textures", []):
        key = (entry.get("material_path"), entry.get("sha256"))
        if key in records:
            if records[key].get("status") != entry.get("status"):
                errors.append("Conflicting texture audit records")
        records[key] = entry
    for key in required:
        status = records.get(key, {}).get("status")
        if key[0] in material_actions:
            continue
        if status != "clear":
            errors.append("Texture not verified text-free: " + key[0])
    geometry = {e.get("object_id"): e for e in audit.get("geometry", [])}
    for obj in manifest["objects"]:
        key = obj["object_id"]
        if key in removed:
            continue
        entry = geometry.get(key, {})
        if entry.get("status") != "clear" or entry.get("preview_complete") is not True:
            errors.append("Geometry not verified text-free: " + key)
    return sorted(set(errors))


def _final_semantics(manifest, scene, plan, processed, work, client):
    changed_materials = {a.get("material_path") for a in plan["actions"] if a["action"] == "strip_text_material"}
    changed_ids = {a.get("object_id") for a in plan["actions"] if a["action"] in {"replace_proxy", "repair_coplanar_region", "remove_roof_part"}}
    changed_ids |= {o["object_id"] for o in manifest["objects"] if changed_materials.intersection(o["material_paths"])}
    retained_ids = {o["object_id"] for o in scene["objects"]}
    changed_ids &= retained_ids
    reviewed = {o["object_id"]: o for o in plan.get("post_edit_semantic_objects", [])}
    if not set(reviewed) <= retained_ids:
        raise ValueError("Post-edit semantics reference missing objects")
    issues = []
    for obj in scene["objects"]:
        if any(r.get("target_object_id") and r["target_object_id"] not in retained_ids for r in obj.get("relations", [])):
            changed_ids.add(obj["object_id"])
        if obj["object_id"] not in changed_ids:
            continue
        update = reviewed.get(obj["object_id"])
        if update is None and client is not None:
            from .planner import describe_final_object
            update = describe_final_object(client, processed, obj, work/"final-views")
        if not update or not update.get("description"):
            issues.append("Post-edit semantics require review: " + obj["object_id"])
            continue
        # Do not retain stale texture colors or location relations when they are absent from the new description.
        for key in ("appearance", "identity_attributes", "spatial_description", "aliases", "referring_expressions", "relations"):
            obj.pop(key, None)
        for key in ("description", "appearance", "identity_attributes", "spatial_description", "aliases", "referring_expressions", "relations"):
            if key in update:
                obj[key] = update[key]
    return issues


def run_job(job_path: str | Path, *, client=None):
    from .delivery import build_delivery
    from .geometry import apply_plan
    from .importer import import_skp

    job_path = Path(job_path).resolve()
    job = read_json(job_path)
    allowed = {"source", "scene_id", "category", "project", "output_root", "sdk_path", "scene_spec", "plan",
               "allow_incomplete", "strip_text", "simplify", "max_model_calls", "max_preview_faces", "env_file", "roof_mode"}
    if set(job) - allowed:
        raise ValueError("Unknown job fields: " + ", ".join(sorted(set(job)-allowed)))
    def resolve(value):
        path = Path(value)
        return path.resolve() if path.is_absolute() else (job_path.parent/path).resolve()
    source = resolve(job["source"])
    scene_id = identifier(job["scene_id"], "scene_id")
    if job.get("roof_mode", "review") not in {"review", "single_storey"}:
        raise ValueError("roof_mode must be review or single_storey")
    category = folder_name(job["category"])
    project = folder_name(job["project"])
    output_root = resolve(job.get("output_root", "outputs"))
    destination = output_root/category/project
    if destination.exists():
        raise FileExistsError("Delivery folder already exists; select a new project/version")
    if not source.is_file() or source.suffix.lower() not in {".skp", ".usd", ".usdc", ".usda"}:
        raise ValueError("source must be an existing SKP or unpackaged USD file")
    work = output_root/".runs"/(scene_id+"-"+uuid.uuid4().hex[:12])
    work.mkdir(parents=True)
    state = {"scene_id": scene_id, "status": "running", "source_sha256": sha256(source), "stage": "import", "work_dir": str(work)}
    write_json(work/"run.json", state)
    try:
        import_review = []
        if source.suffix.lower() == ".skp":
            imported = import_skp(source, work/"imported.usdc", sdk_path=resolve(job["sdk_path"]) if job.get("sdk_path") else None,
                                  work_dir=work/"import")
            write_json(work/"import-report.json", imported)
            source_usd = Path(imported["usd_path"])
            report = imported.get("report", {})
            if isinstance(report, dict) and report.get("status") not in {"passed", "complete", "ok", "success"}:
                import_review.append("Importer reported unresolved source entities or conversion limitations")
        else:
            source_usd = source
        spec = read_json(resolve(job["scene_spec"])) if job.get("scene_spec") else {}
        manifest = inspect_scene(source_usd, scene_id, category, spec.get("objects"), spec.get("rooms"))
        from .diagnostics import diagnose_scene
        diagnostics = diagnose_scene(source_usd, manifest)
        write_json(work/"diagnostics.json", diagnostics)
        write_json(work/"manifest.json", manifest)
        state["stage"] = "plan"
        write_json(work/"run.json", state)
        if job.get("plan"):
            plan = read_json(resolve(job["plan"]))
        else:
            client = client or ModelClient(max_calls=int(job.get("max_model_calls", 128)))
            plan = generate_plan(manifest, client, work, strip_text=job.get("strip_text", True),
                                 simplify=job.get("simplify", True), max_preview_faces=int(job.get("max_preview_faces", 12000)),
                                 roof_mode=job.get("roof_mode", "review"))
        validate_plan(manifest, plan)
        write_json(work/"plan.json", plan)
        working_manifest = copy.deepcopy(manifest)
        semantics = {o["object_id"]: o for o in plan.get("semantic_objects", [])}
        for obj in working_manifest["objects"]:
            decision = semantics.get(obj["object_id"], {})
            obj["role"] = decision.get("role", obj["role"])
            obj["protected"] = bool(obj["protected"] or decision.get("protected") or obj["role"] in HARD_ROLES)
        executable = dict(plan)
        executable["actions"] = [a for a in plan["actions"] if a["action"] not in {"keep", "request_review"}]
        state["stage"] = "execute"
        write_json(work/"run.json", state)
        processed = work/"processed.usdc"
        changes = apply_plan(source_usd, processed, working_manifest, executable)
        write_json(work/"change_log.json", changes)
        if changes.get("objects"):
            working_manifest["objects"] = changes["objects"]
        scene = retained_scene(working_manifest, processed, plan.get("semantic_objects"), plan.get("rooms"))
        semantic_review = _final_semantics(manifest, scene, plan, processed, work, client)
        # Validate final mesh coverage and references before exporting metadata.
        final_manifest = inspect_scene(processed, scene_id, category, scene["objects"], scene["rooms"])
        final_diagnostics = diagnose_scene(processed, final_manifest)
        write_json(work/"diagnostics_after.json", final_diagnostics)
        issues = sorted(set(import_review + semantic_review + plan.get("needs_review", []) + text_audit_errors(manifest, plan)
                            + diagnostic_errors(final_diagnostics, final_manifest, plan)))
        if any(a["action"] == "request_review" for a in plan["actions"]):
            issues.append("Plan contains unresolved request_review actions")
        scene["needs_review"] = issues
        write_json(work/"needs_review.json", issues)
        if issues and not job.get("allow_incomplete", False):
            raise ValueError("Review required: " + "; ".join(issues[:12]))
        state["stage"] = "package"
        write_json(work/"run.json", state)
        staged_delivery = work/"delivery"
        package = build_delivery(processed, staged_delivery, scene, allow_incomplete=job.get("allow_incomplete", False))
        exported_semantics = read_json(staged_delivery/"scene_understanding.json")
        issues = sorted(set(issues + exported_semantics.get("understanding_errors", [])))
        if exported_semantics.get("build_status") != "complete" and not issues:
            issues.append("Semantic delivery is incomplete")
        qa = {"schema_version": 1, "scene_id": scene_id, "status": "needs_review" if issues else "passed",
              "text_policy": {"enabled": job.get("strip_text", True), "issues": text_audit_errors(manifest, plan)},
              "needs_review": issues, "source_unchanged": sha256(source) == state["source_sha256"],
              "simulation": {"status": "not_run", "reason": "Target simulator and task-specific robot parameters are not configured"},
              "package": {k:v for k,v in package.items() if k != "destination"}}
        if not qa["source_unchanged"]:
            raise ValueError("Source changed during execution")
        verify_dependencies(manifest)
        write_json(staged_delivery/"qa_report.json", qa)
        # Public delivery log carries object IDs/actions, never input-machine paths or credentials.
        write_json(staged_delivery/"change_log.json", {"source_sha256": manifest["source_sha256"], "actions": plan["actions"]})
        write_json(staged_delivery/"text_audit.json", plan.get("text_policy", {}))
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            raise FileExistsError("Delivery folder appeared during execution")
        os.rename(staged_delivery, destination)
        state.update(status=qa["status"], stage="done", output=str(destination), needs_review=issues)
        write_json(work/"run.json", state)
        return {"status": state["status"], "output": str(destination), "work_dir": str(work), "needs_review": issues}
    except Exception as error:
        state.update(status="failed", error_type=type(error).__name__, error=str(error))
        write_json(work/"run.json", state)
        raise
