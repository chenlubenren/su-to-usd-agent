"""Deterministic geometry contact sheets used as evidence, not final beauty renders."""
from __future__ import annotations

from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw
from pxr import Usd, UsdGeom


def object_preview(stage, obj, destination, max_faces=12000):
    polygons = []
    complete = True
    for path in obj["mesh_paths"]:
        prim = stage.GetPrimAtPath(path)
        mesh = UsdGeom.Mesh(prim)
        points = np.asarray(mesh.GetPointsAttr().Get(), dtype=float)
        matrix = np.asarray(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default()))
        world = (np.c_[points, np.ones(len(points))] @ matrix)[:, :3]
        counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), dtype=int)
        indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), dtype=int)
        if len(counts) and np.all(counts == 3):
            triangles = world[indices.reshape(-1, 3)]
        else:
            complete = False
            triangles = []
            offset = 0
            for count in counts:
                face = indices[offset:offset+count]
                triangles.extend(world[[face[0], face[i], face[i+1]]] for i in range(1, count-1))
                offset += count
            triangles = np.asarray(triangles)
        if len(triangles):
            polygons.append(triangles)
    if not polygons:
        raise ValueError("Cannot render an empty object")
    triangles = np.concatenate(polygons)
    original_faces = len(triangles)
    if len(triangles) > max_faces:
        complete = False
        triangles = triangles[np.linspace(0, len(triangles)-1, max_faces).astype(int)]
    center = (triangles.min((0, 1)) + triangles.max((0, 1))) / 2
    triangles = triangles - center
    image = Image.new("RGB", (1600, 1600), "white")
    draw = ImageDraw.Draw(image)
    views = [((0,1,2),1,"TOP"),((0,1,2),-1,"BOTTOM"),((0,2,1),1,"FRONT"),((0,2,1),-1,"BACK"),
             ((1,2,0),1,"RIGHT"),((1,2,0),-1,"LEFT"),((0,1,2),1,"OBLIQUE"),((0,1,2),-1,"REVERSE OBLIQUE")]
    for number, (axes, direction, label) in enumerate(views):
        p = triangles.copy()
        if number >= 6:
            p = p @ np.array([[.707, -.408, .577], [.707, .408, -.577], [0, .816, .577]])
        p = p[:, :, axes]
        p[:, :, [0,2]] *= direction
        xy = p[:, :, :2]
        lo, hi = xy.min((0, 1)), xy.max((0, 1))
        scale = min(750/max(hi[0]-lo[0], 1e-6), 340/max(hi[1]-lo[1], 1e-6))
        xy = (xy - (lo+hi)/2) * [scale, -scale]
        xy += [number % 2 * 800+400, number // 2 * 400+215]
        normals = np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0])
        norms = np.linalg.norm(normals, axis=1)
        shade = 90+120*np.abs(normals[:, 2])/np.maximum(norms, 1e-12)
        for idx in np.argsort(p[:, :, 2].mean(1)):
            color = int(shade[idx])
            draw.polygon([tuple(v) for v in xy[idx]], fill=(color, color, min(color+12, 255)), outline=(60, 66, 72))
        draw.text((number % 2 * 800+12, number // 2 * 400+10), label, fill="black")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination)
    return {"path": str(destination), "complete_geometry": complete, "source_faces": original_faces,
            "rendered_faces": len(triangles), "method": "eight exterior projections; internal occluded surfaces need explicit review; textures audited separately"}
