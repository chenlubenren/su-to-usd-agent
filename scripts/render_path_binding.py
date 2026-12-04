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
            'reset_xform_stack': UsdGeom.Xformable(prim).GetResetXformStack(),
            'static_local_transform': not any(op.GetNumTimeSamples() for op in UsdGeom.Xformable(prim).GetOrderedXformOps()),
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


def restore_imported_reset_transform(bpy, obj, path, sidedness, bindings, signature):
    """Repair proven Blender matrix-decomposition loss in the render copy.

    The strict path resolver is unchanged. Only a uniquely identified static
    reset mesh below an identity parent is eligible. A temporary Blender object
    must reproduce the imported matrix exactly from the source matrix before
    its undecomposed values can be carried by matrix_parent_inverse.
    """
    from mathutils import Matrix
    matches = [p for p in sidedness if p.endswith(path)]
    if len(matches) != 1:
        raise ValueError('No unique USD path suffix for imported mesh: ' + path)
    resolved = matches[0]
    evidence = bindings.get(resolved)
    if not evidence or evidence['corner_signature'] != signature:
        raise ValueError('Ordered mesh geometry differs for USD suffix: ' + path)
    source = np.asarray(evidence['matrix'], dtype='<f4')
    imported = np.asarray(obj.matrix_world, dtype='<f4').T.copy()
    if np.array_equal(imported, source):
        return None
    identity = np.eye(4, dtype='<f4')
    if (not evidence.get('reset_xform_stack') or not evidence.get('static_local_transform')
            or source.shape != (4, 4) or not np.isfinite(source).all()
            or obj.parent is None or not np.array_equal(np.asarray(obj.parent.matrix_world, dtype='<f4'), identity)
            or not np.array_equal(np.asarray(obj.matrix_parent_inverse, dtype='<f4'), identity)
            or obj.children or obj.constraints or obj.modifiers or obj.animation_data):
        raise ValueError('Unproven reset mesh transform discrepancy: ' + path)
    probe = bpy.data.objects.new('USD transform decomposition proof', None)
    bpy.context.scene.collection.objects.link(probe)
    try:
        probe.parent = obj.parent
        probe.rotation_mode = obj.rotation_mode
        probe.matrix_world = Matrix(source.T.tolist())
        bpy.context.view_layer.update()
        predicted = np.asarray(probe.matrix_world, dtype='<f4').T
        if not np.array_equal(predicted, imported):
            raise ValueError('Imported transform is not the exact Blender decomposition of USD: ' + path)
    finally:
        bpy.data.objects.remove(probe, do_unlink=True)
    obj.location = (0, 0, 0)
    obj.rotation_mode = 'QUATERNION'
    obj.rotation_quaternion = (1, 0, 0, 0)
    obj.scale = (1, 1, 1)
    obj.delta_location = (0, 0, 0)
    obj.delta_rotation_euler = (0, 0, 0)
    obj.delta_rotation_quaternion = (1, 0, 0, 0)
    obj.delta_scale = (1, 1, 1)
    obj.matrix_parent_inverse = Matrix(source.T.tolist())
    bpy.context.view_layer.update()
    actual = np.asarray(obj.matrix_world, dtype='<f4').T
    if not np.array_equal(actual, source):
        raise ValueError('Could not restore the exact USD float32 world transform: ' + path)
    return {'source_path': resolved, 'imported_matrix': imported.tolist(),
            'source_matrix_float32': source.tolist(), 'restored_matrix': actual.tolist(),
            'ordered_corner_signature': signature,
            'proof': 'Unique suffix, complete ordered corners, static reset, identity parent, and exact Blender matrix-decomposition reproduction; restored world matrix equals source at float32 precision.'}
