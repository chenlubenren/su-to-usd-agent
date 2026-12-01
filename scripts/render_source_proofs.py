"""Bind exact USD side-pair evidence to unchanged imported triangle meshes.

Blender can quantize corner normals both on import and on remainder rewriting.
Persist pair IDs, not a larger normal tolerance: each ID names exactly two USD
faces proven to have the same transform/positions and opposite winding/normals.
Only matching paths and complete ordered triangle signatures receive those IDs.
This module also loads in Blender, where pxr is intentionally not required.
"""
from collections import defaultdict
import hashlib
import numpy as np


def triangle_signature(xyz):
    points = np.array(xyz, dtype='<f4', copy=True)
    points[points == 0] = 0
    digest = hashlib.sha256(str(points.shape).encode('ascii'))
    digest.update(points.tobytes())
    return digest.hexdigest()


def save_source_pair_proofs(stage, destination):
    from pxr import Usd, UsdGeom
    from render_pairing import exact_opposite_pairs
    groups = defaultdict(list)
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        mesh = UsdGeom.Mesh(prim)
        if (mesh.GetDoubleSidedAttr().Get() or
                mesh.ComputeVisibility() == 'invisible' or
                mesh.GetOrientationAttr().Get() != 'rightHanded'):
            continue
        counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get())
        if not len(counts) or not np.all(counts == 3):
            continue
        matrix = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
        groups[tuple(float(v) for row in matrix for v in row)].append(str(prim.GetPath()))
    archive = {}; paths = []; signatures = []; pair_count = 0
    for names in groups.values():
        data = []
        for name in names:
            mesh = UsdGeom.Mesh(stage.GetPrimAtPath(name))
            points = np.asarray(mesh.GetPointsAttr().Get())
            indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get()).reshape(-1, 3)
            value = mesh.GetNormalsAttr().Get()
            if value is None or not len(value):
                continue
            normals = np.asarray(value)
            interpolation = mesh.GetNormalsInterpolation()
            if interpolation == 'faceVarying' and len(normals) == indices.size:
                normals = normals.reshape(-1, 3, 3)
            elif interpolation in ('vertex', 'varying') and len(normals) == len(points):
                normals = normals[indices]
            elif interpolation == 'uniform' and len(normals) == len(indices):
                normals = np.repeat(normals[:, None, :], 3, axis=1)
            elif interpolation == 'constant' and len(normals) == 1:
                normals = np.broadcast_to(normals, (len(indices), 3, 3))
            else:
                continue
            data.append((name, points[indices], normals))
        if not data:
            continue
        offsets = np.r_[0, np.cumsum([len(item[1]) for item in data])]
        xyz = np.concatenate([item[1] for item in data])
        normals = np.concatenate([item[2] for item in data])
        normals[np.any(np.linalg.norm(normals,axis=2)==0,axis=1)] = np.nan
        # Evidence is stricter than the normal-quantization fallback: no source
        # coordinate or normal tolerance can create a privileged match.
        matches = exact_opposite_pairs(xyz, normals, normal_atol=0)
        ids = np.zeros(len(xyz), dtype=np.int64)
        for a, b, _ in matches:
            pair_count += 1
            ids[a] = ids[b] = pair_count
        for index, (name, triangles, _) in enumerate(data):
            subset = ids[offsets[index]:offsets[index+1]]
            if not np.any(subset):
                continue
            archive['pair_ids_' + str(len(paths))] = subset.copy()
            paths.append(name); signatures.append(triangle_signature(triangles))
    archive['paths'] = np.asarray(paths, dtype=str)
    archive['signatures'] = np.asarray(signatures, dtype=str)
    np.savez_compressed(destination, **archive)
    return {'pairs': pair_count, 'meshes': len(paths)}


def load_source_pair_proofs(source):
    with np.load(source, allow_pickle=False) as archive:
        # NpzFile decompresses on each lookup. Read these full tables once,
        # otherwise a large scene decompresses all signatures per mesh.
        paths = archive['paths']; signatures = archive['signatures']
        return {str(path): (str(signatures[i]), archive['pair_ids_'+str(i)].copy())
                for i, path in enumerate(paths)}


def bind_source_pair_proof(entry, xyz):
    """Fail closed on changed face order, winding, coordinates, or face count."""
    if entry is None or entry[1].shape != (len(xyz),):
        return None
    if triangle_signature(xyz) != entry[0]:
        return None
    return entry[1].copy()
