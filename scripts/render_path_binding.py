"""Bind importer-flattened USD mesh paths using unique identity and geometry."""
import hashlib
import numpy as np


def corner_signature(counts, corners):
    counts = np.asarray(counts, dtype='<i4')
    corners = np.array(corners, dtype='<f4', copy=True)
    if counts.ndim != 1 or corners.shape != (int(counts.sum()), 3):
        raise ValueError('Invalid ordered face-corner data')
    corners[corners == 0] = 0
    digest = hashlib.sha256(counts.tobytes())
    digest.update(corners.tobytes())
    return digest.hexdigest()


def source_mesh_bindings(stage):
    from pxr import Usd, UsdGeom
    result = {}
    cache = UsdGeom.XformCache(Usd.TimeCode.Default())
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        mesh = UsdGeom.Mesh(prim)
        points = np.asarray(mesh.GetPointsAttr().Get())
        indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get())
        counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get())
        result[str(prim.GetPath())] = {
            'corner_signature': corner_signature(counts, points[indices]),
            'matrix': np.asarray(cache.GetLocalToWorldTransform(prim)).tolist(),
        }
    return result


def resolve_mesh_path(path, default_prim, sidedness, bindings, signature, matrix):
    """Retain direct paths; recover a missing reset-Xform ancestor fail-closed.

    Blender may detach an object at a resetXformStack and omit intermediate
    ancestors. Only one complete path suffix may match, and its ordered source
    face corners and source world transform must match the imported mesh.
    The world matrices must be identical at the importer's float32 precision;
    source side-pair evidence still has its own exact triangle signature.
    """
    if path in sidedness:
        return path, False
    direct = default_prim + path
    if direct in sidedness:
        return direct, False
    matches = [p for p in sidedness if p.endswith(path)]
    if len(matches) != 1:
        raise ValueError('No unique USD path suffix for imported mesh: ' + path)
    resolved = matches[0]
    evidence = bindings.get(resolved)
    if not evidence or evidence['corner_signature'] != signature:
        raise ValueError('Ordered mesh geometry differs for USD suffix: ' + path)
    imported = np.asarray(matrix, dtype=float)
    source = np.asarray(evidence['matrix'], dtype=float)
    # Both sides are converted to the precision actually used by the importer.
    if imported.shape != (4, 4) or not np.array_equal(imported.astype('<f4'), source.astype('<f4')):
        raise ValueError('World transform differs for USD suffix: ' + path)
    return resolved, True
