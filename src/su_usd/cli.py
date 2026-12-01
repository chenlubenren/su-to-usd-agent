"""Command line entry points. No source scene is edited in place."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys

from .common import read_json, write_json


def parser():
    result = argparse.ArgumentParser(prog="su-usd")
    result.add_argument("--no-env", action="store_true", help="Compatibility flag; environment files are never read")
    sub = result.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="Check local conversion dependencies")
    demo = sub.add_parser("demo", help="Generate a tiny scene, text fixtures and a reviewed job")
    demo.add_argument("--directory", default="data/demo")
    imp = sub.add_parser("import", help="Convert SKP using local SketchUp SDK")
    imp.add_argument("source"); imp.add_argument("output"); imp.add_argument("--sdk-path")
    scan = sub.add_parser("inspect", help="Build an object/asset manifest from USD")
    scan.add_argument("source"); scan.add_argument("--out", required=True)
    scan.add_argument("--scene-id", default="scene"); scan.add_argument("--category", default="未分类")
    scan.add_argument("--scene-spec", help="Reviewed object grouping and semantic roles")
    plan = sub.add_parser("plan", help="Create an unreviewed plan template for the current Codex session")
    plan.add_argument("manifest"); plan.add_argument("--out", required=True)
    run = sub.add_parser("run", help="Execute an explicitly reviewed plan and export a standard delivery")
    run.add_argument("job")
    val = sub.add_parser("validate", help="Recheck a delivered project's JSON, USDZ and hashes")
    val.add_argument("folder")
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "doctor":
            required = {name: bool(importlib.util.find_spec(name)) for name in ("pxr", "numpy", "PIL", "shapely")}
            result = {"python": sys.version.split()[0], "dependencies": required, "node": bool(shutil.which("node")),
                      "sdk_configured": bool(os.environ.get("SKETCHUP_SDK_DIR")),
                      "workflow": "codex_reviewed_plan", "environment_files": "not_read"}
            code = 0 if all(required.values()) else 1
        elif args.command == "demo":
            from .demo import create_demo
            result = create_demo(args.directory)
            code = 0
        elif args.command == "import":
            from .importer import import_skp
            result = import_skp(Path(args.source), Path(args.output), sdk_path=Path(args.sdk_path) if args.sdk_path else None)
            code = 0
        elif args.command == "inspect":
            from .scene import inspect_scene
            spec = read_json(args.scene_spec) if args.scene_spec else {}
            result = inspect_scene(args.source, args.scene_id, args.category, spec.get("objects"), spec.get("rooms"))
            write_json(args.out, result)
            from .diagnostics import diagnose_scene
            diagnostics_path = Path(args.out).with_name(Path(args.out).stem+"-diagnostics.json")
            write_json(diagnostics_path, diagnose_scene(args.source, result))
            result = {"manifest": str(Path(args.out).resolve()), "diagnostics": str(diagnostics_path), "objects": len(result["objects"]), "meshes": result["mesh_count"]}
            code = 0
        elif args.command == "plan":
            from .review import create_review_plan
            result = create_review_plan(read_json(args.manifest))
            write_json(args.out, result)
            result = {"plan": str(Path(args.out).resolve()), "actions": len(result["actions"]), "needs_review": result["needs_review"]}
            code = 0
        elif args.command == "run":
            from .pipeline import run_job
            result = run_job(args.job)
            code = 0 if result["status"] == "passed" else 2
        else:
            from .validation import validate_delivery
            result = validate_delivery(Path(args.folder))
            code = 1 if result.get("errors") else (2 if result.get("build_status") != "complete" else 0)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return code
    except Exception as error:
        print(json.dumps({"status": "failed", "error": str(error), "type": type(error).__name__}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
