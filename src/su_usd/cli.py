"""Command line entry points. No source scene is edited in place."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys

from .common import load_env, read_json, write_json


def parser():
    result = argparse.ArgumentParser(prog="su-usd")
    result.add_argument("--env", default=".env", help="Local environment file; never published")
    result.add_argument("--no-env", action="store_true", help="Do not read any .env file, including job env_file")
    sub = result.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="Check local dependencies; --online tests model JSON")
    doctor.add_argument("--online", action="store_true")
    demo = sub.add_parser("demo", help="Generate a tiny scene, text fixtures and reviewed/model jobs")
    demo.add_argument("--directory", default="data/demo")
    imp = sub.add_parser("import", help="Convert SKP using local SketchUp SDK")
    imp.add_argument("source"); imp.add_argument("output"); imp.add_argument("--sdk-path")
    scan = sub.add_parser("inspect", help="Build an object/asset manifest from USD")
    scan.add_argument("source"); scan.add_argument("--out", required=True)
    scan.add_argument("--scene-id", default="scene"); scan.add_argument("--category", default="未分类")
    scan.add_argument("--scene-spec", help="Reviewed object grouping and semantic roles")
    plan = sub.add_parser("plan", help="Generate an auditable model plan without editing the scene")
    plan.add_argument("manifest"); plan.add_argument("--out", required=True)
    plan.add_argument("--max-calls", type=int, default=128); plan.add_argument("--simplify", action="store_true")
    run = sub.add_parser("run", help="Import, plan, clean and export a standard delivery")
    run.add_argument("job")
    val = sub.add_parser("validate", help="Recheck a delivered project's JSON, USDZ and hashes")
    val.add_argument("folder")
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if not args.no_env:
            load_env(args.env)
        if args.command == "doctor":
            required = {name: bool(importlib.util.find_spec(name)) for name in ("pxr", "numpy", "PIL", "shapely")}
            result = {"python": sys.version.split()[0], "dependencies": required, "node": bool(shutil.which("node")),
                      "sdk_configured": bool(os.environ.get("SKETCHUP_SDK_DIR")),
                      "model_configured": bool(os.environ.get("OPENAI_API_KEY") and os.environ.get("OPENAI_BASE_URL"))}
            if args.online:
                from .client import ModelClient
                result["model_probe"] = ModelClient(max_calls=1).probe()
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
            from .client import ModelClient
            from .planner import generate_plan
            result = generate_plan(read_json(args.manifest), ModelClient(max_calls=args.max_calls), Path(args.out).parent, simplify=args.simplify)
            write_json(args.out, result)
            result = {"plan": str(Path(args.out).resolve()), "actions": len(result["actions"]), "needs_review": result["needs_review"]}
            code = 0
        elif args.command == "run":
            from .pipeline import run_job
            job = read_json(args.job)
            if job.get("env_file") and not args.no_env:
                load_env(Path(args.job).resolve().parent / job["env_file"])
            result = run_job(args.job)
            code = 0 if result["status"] == "passed" else 2
        else:
            from .validation import validate_delivery
            result = validate_delivery(Path(args.folder))
            code = 1 if result.get("errors") else (2 if result.get("build_status") != "complete" else 0)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return code
    except Exception as error:
        # Client exceptions deliberately omit remote body/headers and API keys.
        print(json.dumps({"status": "failed", "error": str(error), "type": type(error).__name__}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
