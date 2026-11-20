"""Generate a small redistributable test scene; no external models are required."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade

from .common import write_json
from .scene import inspect_scene


def create_demo(directory: str | Path):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    source = directory/"demo.usdc"
    if source.exists():
        raise FileExistsError("Demo source already exists")
    image = Image.new("RGB", (512, 256), "white")
    ImageDraw.Draw(image).text((30, 75), "HELLO 123", font=ImageFont.load_default(size=65), fill="black")
    image.save(directory/"printed.png")
    Image.new("RGB", (256, 256), (90, 140, 180)).save(directory/"clear.png")
    stage = Usd.Stage.CreateNew(str(source))
    root = UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(root.GetPrim())
    UsdGeom.SetStageUpAxis(stage, "Z")
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    material = UsdShade.Material.Define(stage, "/World/Materials/Printed")
    surface = UsdShade.Shader.Define(stage, material.GetPath().AppendChild("Surface"))
    surface.CreateIdAttr("UsdPreviewSurface")
    surface.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(.8, .8, .8))
    surface.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(.7)
    material.CreateSurfaceOutput().ConnectToSource(surface.ConnectableAPI(), "surface")
    texture = UsdShade.Shader.Define(stage, material.GetPath().AppendChild("Texture"))
    texture.CreateIdAttr("UsdUVTexture")
    texture.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath("printed.png"))
    texture.CreateOutput("rgb", Sdf.ValueTypeNames.Float3)
    surface.GetInput("diffuseColor").ConnectToSource(texture.ConnectableAPI(), "rgb")
    objects = []

    def box(path, low, high):
        mesh = UsdGeom.Mesh.Define(stage, path)
        x, y, z = low; X, Y, Z = high
        mesh.CreatePointsAttr([(x,y,z),(X,y,z),(X,Y,z),(x,Y,z),(x,y,Z),(X,y,Z),(X,Y,Z),(x,Y,Z)])
        faces = [(0,2,1),(0,3,2),(4,5,6),(4,6,7),(0,1,5),(0,5,4),(1,2,6),(1,6,5),(2,3,7),(2,7,6),(3,0,4),(3,4,7)]
        mesh.CreateFaceVertexCountsAttr([3]*12)
        mesh.CreateFaceVertexIndicesAttr([i for face in faces for i in face])
        mesh.CreateSubdivisionSchemeAttr("none")
        mesh.CreateExtentAttr([low, high])
        return mesh

    def obj(key, role, description, meshes):
        objects.append({"object_id": key.lower(), "name": key, "category": key.lower(), "role": role,
                        "protected": role in {"structure", "support", "interaction"}, "room_id": None,
                        "prim_path": "/World/"+key, "mesh_paths": [str(m.GetPath()) for m in meshes],
                        "description": description, "appearance": "A simple solid geometric form.",
                        "identity_attributes": {}, "aliases": [], "referring_expressions": [], "relations": []})

    for key in ("Floor", "Table", "Block", "Lettering"):
        UsdGeom.Xform.Define(stage, "/World/"+key)
    floor = box("/World/Floor/Mesh", (-3,-3,-.1), (3,3,0))
    obj("Floor", "structure", "A flat floor supports the scene.", [floor])
    table = box("/World/Table/Mesh", (-1,-.5,.9), (1,.5,1))
    obj("Table", "support", "A rectangular tabletop provides a placement surface.", [table])
    block = box("/World/Block/Mesh", (-.15,-.15,1), (.15,.15,1.3))
    UsdShade.MaterialBindingAPI.Apply(block.GetPrim()).Bind(material)
    UsdGeom.PrimvarsAPI(block).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, "faceVarying").Set([(0,0),(1,0),(1,1)]*12)
    obj("Block", "interaction", "A small solid block rests on the tabletop.", [block])
    letters = [box("/World/Lettering/"+name, lo, hi) for name, lo, hi in [
        ("Left", (1.3,0,0), (1.4,.1,.6)), ("Middle", (1.4,0,.25), (1.7,.1,.35)),
        ("Right", (1.7,0,0), (1.8,.1,.6)), ("I", (2,0,0), (2.1,.1,.6))]]
    obj("Lettering", "text", "Separate freestanding letter geometry reads HI.", letters)
    stage.GetRootLayer().Save()
    del stage
    spec = {"objects": objects, "rooms": []}
    write_json(directory/"scene-spec.json", spec)
    manifest = inspect_scene(source, "demo", "演示", objects, [])
    write_json(directory/"manifest.json", manifest)
    plan = {"schema_version": 1, "source_sha256": manifest["source_sha256"], "scene_fingerprint": manifest["scene_fingerprint"],
            "actions": [
                {"action": "strip_text_material", "material_path": "/World/Materials/Printed", "parameters": {"confirmed": True, "color": [.65,.7,.75]}, "reason": "Demo texture contains HELLO 123; keep the interaction block."},
                {"action": "remove_text_geometry", "object_id": "lettering", "parameters": {"confirmed": True}, "reason": "This isolated object contains only HI letter geometry."}],
            "semantic_objects": [], "post_edit_semantic_objects": [o for o in objects if o["object_id"] == "block"], "rooms": [], "needs_review": [],
            "text_policy": {"enabled": True, "audit": {
                "textures": [{"material_path": m["path"], "sha256": t["sha256"], "status": "text", "evidence": "Known generated test lettering"} for m in manifest["materials"] for t in m["textures"]],
                "geometry": [{"object_id": o["object_id"], "status": "text" if o["role"] == "text" else "clear", "preview_complete": True,
                              "evidence": "Known generated test geometry"} for o in objects]}}}
    write_json(directory/"reviewed-plan.json", plan)
    job = {"source": "demo.usdc", "scene_id": "demo", "category": "演示", "project": "项目1",
           "output_root": "delivery", "scene_spec": "scene-spec.json", "plan": "reviewed-plan.json", "allow_incomplete": False}
    write_json(directory/"job.json", job)
    model_job = dict(job)
    model_job.pop("plan")
    model_job.update(project="项目2", allow_incomplete=True, simplify=False, max_model_calls=12)
    write_json(directory/"model-job.json", model_job)
    return {"source": str(source), "reviewed_job": str(directory/"job.json"), "model_job": str(directory/"model-job.json")}
