"""Write a checked static SKP mirror of the final, explicit USD meshes.

This is an output conversion, not a round trip of SketchUp authoring history.
It deliberately does not pretend USD joints/lights or source dynamic-component
formulas survive in SKP. Source originals must be archived before replacement.
"""
from __future__ import annotations

import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from itertools import permutations

import numpy as np
from PIL import Image
from pxr import Usd, UsdGeom, UsdShade

from .importer import _SDK_LOCK
from .sketchup.api import Color, PRef, PSize, Point, Ref, Transform
from .sketchup.writer_api import MaterialInput, Point2, WriterAPI


def _sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _image_digest(path):
    with Image.open(path) as image:
        rgba = image.convert('RGBA')
        return (rgba.size, hashlib.sha256(rgba.tobytes()).hexdigest())


def _corner_values(mesh, name, indices, counts):
    pv = UsdGeom.PrimvarsAPI(mesh).GetPrimvar(name)
    if not pv or not pv.HasValue():
        return np.zeros((len(indices), 2), np.float64)
    values = np.asarray(pv.ComputeFlattened(), np.float64)
    interpolation = pv.GetInterpolation()
    if interpolation in ('vertex', 'varying'):
        values = values[indices]
    elif interpolation == 'uniform':
        values = np.repeat(values, counts, axis=0)
    elif interpolation == 'constant':
        values = np.repeat(values[:1], len(indices), axis=0)
    elif interpolation != 'faceVarying':
        raise ValueError(f'Unsupported UV interpolation: {interpolation}')
    if values.shape != (len(indices), 2) or not np.isfinite(values).all():
        raise ValueError('Invalid USD texture coordinates')
    return values


def _material_spec(material, mesh):
    if not material:
        color = mesh.GetDisplayColorAttr().Get()
        return {'key': '__default__' + repr(color), 'color': list(color[0]) if color else [.8] * 3,
                'opacity': 1., 'texture': None}
    shader, _, _ = material.ComputeSurfaceSource()
    if not shader or shader.GetIdAttr().Get() != 'UsdPreviewSurface':
        raise ValueError(f'SKP export requires UsdPreviewSurface: {material.GetPath()}')
    color_input, alpha_input = shader.GetInput('diffuseColor'), shader.GetInput('opacity')
    color = color_input.Get() if color_input else None
    alpha = alpha_input.Get() if alpha_input else None
    texture = None
    if color_input and color_input.HasConnectedSource():
        connected, output_name, _ = color_input.GetConnectedSource()
        tex = UsdShade.Shader(connected.GetPrim())
        if tex.GetIdAttr().Get() != 'UsdUVTexture' or output_name != 'rgb':
            raise ValueError('Only direct diffuse RGB texture connections are supported for SKP')
        asset = tex.GetInput('file').Get()
        texture = Path(asset.resolvedPath) if asset and asset.resolvedPath else None
        if not texture or not texture.is_file():
            raise ValueError('SKP export requires unpacked, resolved texture files')
        scale = tex.GetInput('scale').Get()
        bias = tex.GetInput('bias').Get()
        if (scale is not None and not np.allclose(scale[:3], [1, 1, 1])) or (bias is not None and not np.allclose(bias, [0, 0, 0, 0])):
            raise ValueError('Bake diffuse texture scale/bias before SKP export')
        # USD importer's alpha scale carries overall material opacity.
        if scale is not None and alpha_input and alpha_input.HasConnectedSource():
            alpha_source, alpha_output, _ = alpha_input.GetConnectedSource()
            if alpha_source.GetPrim() != tex.GetPrim() or alpha_output != 'a':
                raise ValueError('Separate opacity texture must be baked before SKP export')
            alpha = float(scale[3])
        color = [1., 1., 1.]
    elif alpha_input and alpha_input.HasConnectedSource():
        raise ValueError('Separate opacity textures need baking before SKP export')
    return {'key': str(material.GetPath()), 'color': list(color) if color is not None else [.8] * 3,
            'opacity': float(alpha) if alpha is not None else 1., 'texture': texture}


def _collect_meshes(stage):
    cache = UsdGeom.XformCache()
    records, specs = [], {}
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            if prim.IsA(UsdGeom.Gprim) and UsdGeom.Imageable(prim).ComputeVisibility() != 'invisible':
                raise ValueError(f'Tessellate the visible primitive before SKP export: {prim.GetPath()}')
            continue
        if UsdGeom.Imageable(prim).ComputeVisibility() == 'invisible':
            continue
        mesh = UsdGeom.Mesh(prim)
        points = np.asarray(mesh.GetPointsAttr().Get(), np.float64)
        indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), np.int64)
        counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), np.int64)
        if np.any(counts != 3) or len(indices) != len(counts) * 3:
            raise ValueError(f'Triangulate the final USD mesh before SKP export: {prim.GetPath()}')
        if not len(counts):
            continue
        if mesh.GetHoleIndicesAttr().Get():
            raise ValueError('Resolve USD mesh holeIndices before SKP export')
        if not np.isfinite(points).all() or indices.min() < 0 or indices.max() >= len(points):
            raise ValueError('Invalid USD mesh vertices/indices')
        transform = np.asarray(cache.GetLocalToWorldTransform(prim), np.float64)
        world = points @ transform[:3, :3] + transform[3, :3]
        uv = _corner_values(mesh, 'st', indices, counts).reshape(-1, 3, 2)
        triangles = indices.reshape(-1, 3).copy()
        reverse = (np.linalg.det(transform[:3, :3]) < 0) != (mesh.GetOrientationAttr().Get() == 'leftHanded')
        if reverse:
            triangles, uv = triangles[:, [0, 2, 1]], uv[:, [0, 2, 1]]
        base = _material_spec(UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()[0], mesh)
        specs[base['key']] = base
        materials = [base['key']] * len(counts)
        covered = set()
        for subset in UsdGeom.Subset.GetAllGeomSubsets(mesh):
            material = UsdShade.MaterialBindingAPI(subset.GetPrim()).ComputeBoundMaterial()[0]
            if not material:
                continue
            if subset.GetElementTypeAttr().Get() != 'face':
                raise ValueError('Only face material subsets are supported')
            spec = _material_spec(material, mesh)
            specs[spec['key']] = spec
            for index in subset.GetIndicesAttr().Get():
                if index in covered or index < 0 or index >= len(counts):
                    raise ValueError('Overlapping or invalid material subset')
                covered.add(index)
                materials[index] = spec['key']
        normals = np.cross(world[triangles[:, 1]] - world[triangles[:, 0]], world[triangles[:, 2]] - world[triangles[:, 0]])
        if np.any(np.linalg.norm(normals, axis=1) == 0):
            raise ValueError('Remove degenerate final triangles before SKP export')
        records.append({'path': str(prim.GetPath()), 'points': world, 'triangles': triangles, 'uv': uv,
                        'materials': materials, 'double_sided': bool(mesh.GetDoubleSidedAttr().Get()),
                        'local_origin': world.mean(axis=0), 'creation_scale': 1000.})
    if not records:
        raise ValueError('No visible mesh geometry to export')
    paths = sorted(r['path'] for r in records)
    if any(child.startswith(parent + '/') for parent, child in zip(paths, paths[1:])):
        raise ValueError('Nested mesh prims require independent object groups before SKP export')
    return records, specs


def _create_materials(api, model, specs, folder):
    refs, identities = {}, {}
    for index, (key, spec) in enumerate(specs.items()):
        ref = Ref()
        api.check(api.SUMaterialCreate(C.byref(ref)))
        name = f'usd_material_{index:05d}'
        api.check(api.SUMaterialSetName(ref, name.encode()))
        rgb = np.round(np.clip(spec['color'], 0, 1) * 255).astype(int)
        color = Color(*map(int, rgb), 255)
        api.check(api.SUMaterialSetColor(ref, C.byref(color)))
        api.check(api.SUMaterialSetOpacity(ref, float(np.clip(spec['opacity'], 0, 1))))
        api.check(api.SUMaterialSetUseOpacity(ref, spec['opacity'] < 1))
        if spec['texture']:
            texture, local = Ref(), folder / f'texture_{index:05d}.png'
            with Image.open(spec['texture']) as image:
                image.save(local)
            api.check(api.SUTextureCreateFromFile(C.byref(texture), str(local).encode(), 1., 1.))
            api.check(api.SUMaterialSetTexture(ref, texture))
        api.check(api.SUModelAddMaterials(model, 1, (Ref * 1)(ref)))
        refs[key], identities[name] = ref, (key, spec)
    return refs, identities


def _fill_mesh_raw(api, entities, record, materials, invisible_back):
    # SketchUp merges coincident triangles inside one Entities collection even
    # when their UVs or winding differ. Keep such faces in separate identity
    # subgroups and verify their combined geometry after saving.
    tri = record['points'][record['triangles']]
    corner_order = np.lexsort((tri[:, :, 2], tri[:, :, 1], tri[:, :, 0]), axis=1)
    keys = np.take_along_axis(tri, corner_order[:, :, None], axis=1).reshape(-1, 9)
    _, inverse, counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    if counts.max() > 1:
        seen = np.zeros(len(counts), dtype=int)
        buckets = [[] for _ in range(int(counts.max()))]
        for index, key in enumerate(inverse):
            buckets[seen[key]].append(index)
            seen[key] += 1
        record['coincident_face_partitions'] = len(buckets)
        record['singular_uv_fits_regularized'] = 0
        for number, indices in enumerate(buckets):
            group, nested = Ref(), Ref()
            api.check(api.SUGroupCreate(C.byref(group)))
            api.check(api.SUGroupSetName(group, f'USDOverlap{number}'.encode()))
            api.check(api.SUEntitiesAddGroup(entities, group))
            api.check(api.SUGroupGetEntities(group, C.byref(nested)))
            sub = dict(record)
            sub['triangles'], sub['uv'] = record['triangles'][indices], record['uv'][indices]
            sub['materials'] = [record['materials'][i] for i in indices]
            _fill_mesh_raw(api, nested, sub, materials, invisible_back)
            record['singular_uv_fits_regularized'] += sub.get('singular_uv_fits_regularized', 0)
        return
    geom = Ref()
    api.check(api.SUGeometryInputCreate(C.byref(geom)))
    try:
        # SketchUp rejects small faces when creating directly at real scale.
        # Create around a local origin at 1000x and apply the reciprocal group
        # transform. The saved world geometry still has the original dimensions.
        points = np.ascontiguousarray((record['points'] - record['local_origin']) * record['creation_scale'] / .0254, np.float64)
        api.check(api.SUGeometryInputSetVertices(geom, len(points), points.ctypes.data_as(C.POINTER(Point))))
        regularized = 0
        for indices, original_uv, material_key in zip(record['triangles'], record['uv'], record['materials']):
            # SketchUp cannot fit a singular texture mapping (for example a
            # bottle cap whose three V coordinates are equal). Supply a bounded
            # 1e-6 UV perturbation for that SDK fit; verify against the ORIGINAL
            # USD UVs after save/reopen, without relaxing the existing tolerance.
            uv = original_uv.copy()
            i, j, k = max(((0, 1, 2), (1, 2, 0), (2, 0, 1)),
                          key=lambda item: np.linalg.norm(uv[item[1]] - uv[item[0]]))
            edge, other = uv[j] - uv[i], uv[k] - uv[i]
            length = np.linalg.norm(edge)
            determinant = edge[0] * other[1] - edge[1] * other[0]
            # The SDK also silently falls back to default UVs for almost
            # collinear input. Measure the UV triangle's absolute altitude;
            # the same bounded adjustment handles both cases, and the saved
            # result is still compared against the original UV coordinates.
            if abs(determinant) <= max(1e-14, length * 1e-7):
                if length > 1e-8:
                    sign = -1. if determinant < 0 else 1.
                    uv[k] += np.array([-edge[1], edge[0]]) / length * (sign * 1e-6)
                else:
                    uv[1] += [1e-6, 0]
                    uv[2] += [0, 1e-6]
                regularized += 1
            loop, face_index = Ref(), C.c_size_t()
            api.check(api.SULoopInputCreate(C.byref(loop)))
            try:
                for index in indices:
                    api.check(api.SULoopInputAddVertexIndex(loop, int(index)))
                # Hide tessellation edges; geometric normals still define the surface.
                for edge in range(3):
                    api.check(api.SULoopInputEdgeSetHidden(loop, edge, True))
                api.check(api.SUGeometryInputAddFace(geom, C.byref(loop), C.byref(face_index)))
            finally:
                if loop.ptr:
                    api.SULoopInputRelease(C.byref(loop))
            mat = MaterialInput()
            mat.material = materials[material_key]
            mat.num_uv_coords = 3
            for corner in range(3):
                mat.vertex_indices[corner] = int(indices[corner])
                mat.uv_coords[corner] = Point2(*uv[corner])
            api.check(api.SUGeometryInputFaceSetFrontMaterial(geom, face_index.value, C.byref(mat)))
            if not record['double_sided']:
                mat.material, mat.num_uv_coords = invisible_back, 0
            api.check(api.SUGeometryInputFaceSetBackMaterial(geom, face_index.value, C.byref(mat)))
        api.check(api.SUEntitiesFill(entities, geom, False))
        record['singular_uv_fits_regularized'] = regularized
    finally:
        api.SUGeometryInputRelease(C.byref(geom))


def _fill_mesh(api, entities, record, materials, invisible_back):
    def group(name):
        ref, nested = Ref(), Ref()
        api.check(api.SUGroupCreate(C.byref(ref)))
        api.check(api.SUGroupSetName(ref, name.encode()))
        api.check(api.SUEntitiesAddGroup(entities, ref))
        api.check(api.SUGroupGetEntities(ref, C.byref(nested)))
        return ref, nested

    def count_triangles(collection):
        total = 0
        for face in api.refs('Faces', collection):
            helper, count = Ref(), C.c_size_t()
            api.check(api.SUMeshHelperCreate(C.byref(helper), face))
            try:
                api.check(api.SUMeshHelperGetNumTriangles(helper, C.byref(count)))
                total += count.value
            finally:
                api.SUMeshHelperRelease(C.byref(helper))
        for child in api.refs('Groups', collection):
            nested = Ref()
            api.check(api.SUGroupGetEntities(child, C.byref(nested)))
            total += count_triangles(nested)
        return total

    def affine_face(index):
        face_group, face_entities = group(f'USDAffineFace{index}')
        unit = dict(record)
        unit['points'] = np.array([[0., 0., 0.], [.0254, 0., 0.], [0., .0254, 0.]])
        unit['triangles'] = np.array([[0, 1, 2]])
        unit['uv'] = record['uv'][[index]]
        unit['materials'] = [record['materials'][index]]
        unit['local_origin'], unit['creation_scale'] = np.zeros(3), 1.
        _fill_mesh_raw(api, face_entities, unit, materials, invisible_back)
        record['singular_uv_fits_regularized'] = record.get('singular_uv_fits_regularized', 0) + unit.get('singular_uv_fits_regularized', 0)
        target = (record['points'][record['triangles'][index]] - record['local_origin']) * record['creation_scale'] / .0254
        # Form edges before local-origin subtraction and translation;
        # skinny nonzero faces amplify cancellation in their normals.
        source_triangle = record['points'][record['triangles'][index]]
        first = (source_triangle[1] - source_triangle[0]) * record['creation_scale'] / .0254
        second = (source_triangle[2] - source_triangle[0]) * record['creation_scale'] / .0254
        normal = np.cross(first, second)
        normal /= np.linalg.norm(normal)
        matrix = np.eye(4)
        matrix[:3, :3] = np.column_stack([first, second, normal])
        matrix[:3, 3] = target[0]
        transform = Transform()
        for i, value in enumerate(matrix.ravel(order='F')):
            transform.values[i] = value
        api.check(api.SUGroupSetTransform(face_group, C.byref(transform)))
        record['affine_face_fits'] = record.get('affine_face_fits', 0) + 1

    tri = record['points'][record['triangles']]
    longest = np.linalg.norm(tri-np.roll(tri, 1, axis=1), axis=2).max(axis=1)
    aspect = np.linalg.norm(np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0]), axis=1) / np.square(longest)
    # SketchUp's save-time planar cleanup can absorb long triangles even at
    # a 1:50000 aspect ratio. Exact affine construction avoids depending on
    # that tolerance; this threshold changes representation, never geometry.
    slender = aspect < 1e-3
    if slender.any():
        keep = np.flatnonzero(~slender)
        if len(keep):
            _, nested = group('USDRegularFaces')
            sub = dict(record)
            sub['triangles'], sub['uv'] = record['triangles'][keep], record['uv'][keep]
            sub['materials'] = [record['materials'][i] for i in keep]
            _fill_mesh(api, nested, sub, materials, invisible_back)
            record['singular_uv_fits_regularized'] = sub.get('singular_uv_fits_regularized', 0)
            for key in ('coincident_face_partitions', 'adjacent_face_partition_batches', 'affine_face_fits'):
                if key in sub:
                    record[key] = sub[key]
        for index in np.flatnonzero(slender):
            affine_face(index)
        return

    initial, nested = group('USDGeometry')
    _fill_mesh_raw(api, nested, record, materials, invisible_back)
    count = C.c_size_t()
    api.check(api.SUEntitiesGetNumFaces(nested, C.byref(count)))
    if count.value == len(record['triangles']) or count_triangles(nested) == len(record['triangles']):
        return
    # The SDK occasionally absorbs a valid triangle when building adjacent
    # faces in one collection. Rebuild only this temporary mesh using batches
    # with no shared vertex; original USD geometry and UVs remain unchanged.
    entity = api.SUComponentInstanceToEntity(api.SUGroupToComponentInstance(initial))
    api.check(api.SUEntitiesErase(entities, 1, (Ref * 1)(entity)))
    _, vertex_ids = np.unique(record['points'][record['triangles']].reshape(-1, 3), axis=0, return_inverse=True)
    vertex_ids = vertex_ids.reshape(-1, 3)
    occupied, buckets = {}, []
    for index, vertices in enumerate(vertex_ids):
        unavailable = set().union(*(occupied.get(int(v), set()) for v in vertices))
        color = 0
        while color in unavailable:
            color += 1
        if color == len(buckets):
            buckets.append([])
        buckets[color].append(index)
        for vertex in vertices:
            occupied.setdefault(int(vertex), set()).add(color)
    record['adjacent_face_partition_batches'] = len(buckets)
    record['singular_uv_fits_regularized'] = 0
    for number, indices in enumerate(buckets):
        bucket_group, nested = group(f'USDIndependentFaces{number}')
        sub = dict(record)
        sub['triangles'], sub['uv'] = record['triangles'][indices], record['uv'][indices]
        sub['materials'] = [record['materials'][i] for i in indices]
        _fill_mesh_raw(api, nested, sub, materials, invisible_back)
        record['singular_uv_fits_regularized'] += sub.get('singular_uv_fits_regularized', 0)
        if count_triangles(nested) != len(indices):
            entity = api.SUComponentInstanceToEntity(api.SUGroupToComponentInstance(bucket_group))
            api.check(api.SUEntitiesErase(entities, 1, (Ref * 1)(entity)))
            # Some extremely slender but nonzero triangles are rejected even
            # at large scale. Build a well-conditioned unit triangle and let
            # the saved group affine transform restore its exact geometry.
            for index in indices:
                affine_face(index)


def _canonical(triangles, uv, material_ids, triangle_normals=None):
    # Sort corners and then triangles: SDK is free to reorder faces and vertices.
    rounded = np.round(triangles, 7)
    corner_order = np.lexsort((rounded[:, :, 2], rounded[:, :, 1], rounded[:, :, 0]), axis=1)
    xyz = np.take_along_axis(triangles, corner_order[:, :, None], axis=1)
    uv = np.take_along_axis(uv, corner_order[:, :, None], axis=1)
    keys = np.round(xyz, 7).reshape(-1, 9)
    # Material and UV break ties for coincident faces.
    # SDK normals may be derived from local edges before world translation.
    # This retains winding without cancellation from adding and removing
    # a much larger world origin. Original value checks still apply.
    normals = (np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
               if triangle_normals is None else np.asarray(triangle_normals, np.float64).copy())
    if normals.shape != (len(triangles), 3) or not np.isfinite(normals).all():
        raise ValueError('Invalid triangle winding vectors')
    lengths = np.linalg.norm(normals, axis=1)
    if np.any(lengths == 0):
        raise ValueError('Degenerate triangle winding vectors')
    normals /= lengths[:, None]
    sort_keys = np.column_stack([keys, material_ids, np.round(normals, 5), np.round(uv.reshape(-1, 6), 6)])
    order = np.lexsort(sort_keys[:, ::-1].T)
    return xyz[order], uv[order], np.asarray(material_ids)[order], normals[order]


def _align_canonical(expected, actual, tolerance):
    """Repair rounding-boundary ordering without relaxing any value checks.

    A saved affine transform can move a coordinate by 1e-14 across a decimal
    rounding midpoint. Match those rows bijectively by actual coordinates,
    material and winding, rather than assuming rounded sort keys are stable.
    """
    errors = np.max(np.abs(expected[0] - actual[0]), axis=(1, 2))
    good = (errors <= tolerance) & (expected[2] == actual[2]) & np.all(
        np.isclose(expected[3], actual[3], atol=1e-5), axis=1)
    if good.all():
        return actual
    result = tuple(x.copy() for x in actual)
    available = ~good.copy()
    centers = actual[0].mean(axis=1)
    x_order = np.argsort(centers[:, 0])
    x_values = centers[x_order, 0]
    corner_orders = np.array(list(permutations(range(3))))
    for i in np.flatnonzero(~good):
        center = expected[0][i].mean(axis=0)
        lo, hi = np.searchsorted(x_values, [center[0]-tolerance, center[0]+tolerance], side='left')
        candidates = x_order[lo:hi+1]
        candidates = candidates[available[candidates]]
        best = None
        for j in candidates:
            if expected[2][i] != actual[2][j] or not np.allclose(expected[3][i], actual[3][j], atol=1e-5):
                continue
            distances = np.max(np.abs(actual[0][j][corner_orders] - expected[0][i]), axis=(1, 2))
            for k in np.flatnonzero(distances <= tolerance):
                perm = corner_orders[k]
                uv_error = float(np.max(np.abs(actual[1][j][perm] - expected[1][i])))
                # UV breaks ties for geometrically coincident faces. The final
                # verification still applies the original position/UV limits.
                score = (round(float(distances[k]), 10), uv_error)
                if best is None or score < best[0]:
                    best = score, j, perm
        if best is None:
            raise ValueError('No bijective SKP triangle match within the original geometry/material/winding tolerances')
        _, j, perm = best
        available[j] = False
        result[0][i], result[1][i] = actual[0][j][perm], actual[1][j][perm]
        result[2][i], result[3][i] = actual[2][j], actual[3][j]
    return result


def _verify_mesh(api, entities, record, material_names, tolerance, world_transform):
    triangles, coords, names, back_coords, winding_vectors = [], [], [], [], []
    collections, faces = [(entities, np.eye(4))], []
    while collections:
        collection, parent_transform = collections.pop()
        faces.extend((face, parent_transform) for face in api.refs('Faces', collection))
        for group in api.refs('Groups', collection):
            matrix, nested = Transform(), Ref()
            api.check(api.SUComponentInstanceGetTransform(api.SUGroupToComponentInstance(group), C.byref(matrix)))
            api.check(api.SUGroupGetEntities(group, C.byref(nested)))
            collections.append((nested, parent_transform @ np.ctypeslib.as_array(matrix.values).reshape((4, 4), order='F')))
    for face, partition_transform in faces:
        helper = Ref()
        api.check(api.SUMeshHelperCreate(C.byref(helper), face))
        try:
            nv, nt, got = C.c_size_t(), C.c_size_t(), C.c_size_t()
            api.check(api.SUMeshHelperGetNumVertices(helper, C.byref(nv)))
            api.check(api.SUMeshHelperGetNumTriangles(helper, C.byref(nt)))
            vertices = np.empty((nv.value, 3), np.float64)
            uvq = np.empty_like(vertices)
            indices = np.empty((nt.value, 3), np.uint64)
            api.check(api.SUMeshHelperGetVertices(helper, nv.value, vertices.ctypes.data_as(C.POINTER(Point)), C.byref(got)))
            api.check(api.SUMeshHelperGetFrontSTQCoords(helper, nv.value, uvq.ctypes.data_as(C.POINTER(Point)), C.byref(got)))
            api.check(api.SUMeshHelperGetVertexIndices(helper, nt.value * 3, indices.ctypes.data_as(PSize), C.byref(got)))
            material = Ref()
            api.check(api.SUFaceGetFrontMaterial(face, C.byref(material)))
            name = api.name('SUMaterialGetName', material)
            if name not in material_names:
                raise ValueError('Reopened SKP has an unexpected face material')
            back_material = Ref()
            api.check(api.SUFaceGetBackMaterial(face, C.byref(back_material)))
            back_name = api.name('SUMaterialGetName', back_material)
            expected_back = material_names[name] if record['double_sided'] else material_names['__invisible_back__']
            if material_names.get(back_name) != expected_back:
                raise ValueError('Reopened SKP back-face material changed')
            back_uvq = np.empty_like(vertices)
            api.check(api.SUMeshHelperGetBackSTQCoords(helper, nv.value, back_uvq.ctypes.data_as(C.POINTER(Point)), C.byref(got)))
            composed = world_transform @ partition_transform
            # Transform edge vectors without world translation. Computing
            # normals from translated vertices loses significant digits
            # on valid extremely slender faces, despite unchanged points.
            local_triangles = vertices[indices]
            first = (local_triangles[:, 1] - local_triangles[:, 0]) @ composed[:3, :3].T
            second = (local_triangles[:, 2] - local_triangles[:, 0]) @ composed[:3, :3].T
            winding_vectors.append(np.cross(first, second))
            world_vertices = vertices @ composed[:3, :3].T + composed[:3, 3]
            triangles.append(world_vertices[indices] * .0254)
            coords.append((uvq[:, :2] / uvq[:, 2:])[indices])
            back_coords.append((back_uvq[:, :2] / back_uvq[:, 2:])[indices])
            names.extend([material_names[name]] * nt.value)
        finally:
            api.SUMeshHelperRelease(C.byref(helper))
    if sum(len(t) for t in triangles) != len(record['triangles']):
        expected_triangles = record['points'][record['triangles']]
        actual_triangles = np.concatenate(triangles) if triangles else np.empty((0, 3, 3))
        def face_key(t):
            return tuple(sorted(tuple(row) for row in np.round(t, 7)))
        actual_keys = {face_key(t) for t in actual_triangles}
        missing_indices = [i for i,t in enumerate(expected_triangles) if face_key(t) not in actual_keys]
        missing = [expected_triangles[i] for i in missing_indices]
        altitudes = [float(np.linalg.norm(np.cross(t[1]-t[0], t[2]-t[0])) /
                           max(np.linalg.norm(t-np.roll(t, 1, axis=0), axis=1).min(), 1e-300)) for t in missing[:10]]
        raise ValueError(f"SketchUp dropped or changed triangle topology: {record['path']}; "
                         f"expected {len(record['triangles'])}, reopened {sum(len(t) for t in triangles)}; "
                         f"unmatched triangle indices: {missing_indices[:10]}; maximum altitudes (m): {altitudes}")
    expected_ids = [material_names[key] for key in record['materials']]
    expected = _canonical(record['points'][record['triangles']], record['uv'], expected_ids)
    actual = _canonical(np.concatenate(triangles), np.concatenate(coords), names, np.concatenate(winding_vectors))
    actual = _align_canonical(expected, actual, tolerance)
    error = float(np.max(np.abs(expected[0] - actual[0])))
    if error > tolerance or not np.array_equal(expected[2], actual[2]) or not np.allclose(expected[3], actual[3], atol=1e-5):
        raise ValueError(f"SKP geometry/material verification failed: {record['path']}; max axis error {error:g} m")
    if record['double_sided']:
        back = _canonical(np.concatenate(triangles), np.concatenate(back_coords), names, np.concatenate(winding_vectors))
        back = _align_canonical(expected, back, tolerance)
    else:
        back = None
    # Nontextured materials can use default UVs; only textured UVs are meaningful.
    return expected, actual, back, error


def export_usd_to_skp(source: Path, output: Path, *, sdk_path: Path | None = None,
                      tolerance_m: float = .001) -> dict:
    """Export final visible triangle meshes, reopen, and verify before publishing.

    ``output`` and its ``*_sync.json`` report must not exist. The caller can copy
    the checked output into a source location only after archiving that source.
    """
    source, output = Path(source).resolve(), Path(output).resolve()
    report_path = output.with_name(output.stem + '_sync.json')
    if output.suffix.lower() != '.skp':
        raise ValueError('output must be a .skp path')
    if not source.is_file():
        raise ValueError('source must be an existing USD')
    if output.exists() or report_path.exists():
        raise FileExistsError('SKP output or synchronization report exists')
    if not 0 < tolerance_m <= .001:
        raise ValueError('Verification tolerance must be positive and at most 1 mm')
    stage = Usd.Stage.Open(str(source))
    if not stage or UsdGeom.GetStageMetersPerUnit(stage) != 1 or UsdGeom.GetStageUpAxis(stage) != 'Z':
        raise ValueError('Expected a valid Z-up, metre USD stage')
    if any(p.IsInstance() or p.IsA(UsdGeom.PointInstancer) for p in stage.Traverse()):
        raise ValueError('Expand instances before SKP export')
    if any(a.GetNumTimeSamples() for p in stage.Traverse() for a in p.GetAttributes()):
        raise ValueError('Freeze the intended static pose before SKP export')
    source_digest = _sha(source)
    records, specs = _collect_meshes(stage)
    specs['__invisible_back__'] = {'key': '__invisible_back__', 'color': [1, 1, 1], 'opacity': 0., 'texture': None}
    texture_hashes = {str(s['texture']): _sha(s['texture']) for s in specs.values() if s['texture']}
    limitations = ['SKP is a static geometry mirror; USD physics, joints, lights, and custom shader parameters remain in USD.',
                   'Original SketchUp dynamic-component formulas and editing history are retained only in the archived source.',
                   'Triangle edges are hidden; authored USD split normals are not a native SKP attribute.',
                   'USD material colors are quantized to SketchUp 8-bit color; PBR roughness/metalness remain in USD.',
                   'Single-sided USD meshes use a transparent SKP back material; paired USD sides remain separate groups.']
    with _SDK_LOCK, tempfile.TemporaryDirectory(prefix='su_usd_skp_') as temporary:
        folder = Path(temporary)
        temp_skp = folder / 'scene.skp'
        api, model = WriterAPI(sdk_path), Ref()
        mapping = []
        try:
            api.check(api.SUModelCreate(C.byref(model)))
            root = Ref()
            api.check(api.SUModelGetEntities(model, C.byref(root)))
            materials, identities = _create_materials(api, model, specs, folder)
            containers = {'/': root}
            groups = {}
            for record in records:
                parent = '/'
                for part in record['path'].strip('/').split('/'):
                    path = parent.rstrip('/') + '/' + part
                    if path not in containers:
                        group, nested = Ref(), Ref()
                        api.check(api.SUGroupCreate(C.byref(group)))
                        api.check(api.SUGroupSetName(group, part.encode('utf-8')))
                        api.check(api.SUEntitiesAddGroup(containers[parent], group))
                        api.check(api.SUGroupGetEntities(group, C.byref(nested)))
                        containers[path] = nested
                        groups[path] = group
                    parent = path
                _fill_mesh(api, containers[record['path']], record, materials, materials['__invisible_back__'])
                matrix = np.eye(4)
                matrix[:3, :3] /= record['creation_scale']
                matrix[:3, 3] = record['local_origin'] / .0254
                transform = Transform()
                for i, value in enumerate(matrix.ravel(order='F')):
                    transform.values[i] = value
                api.check(api.SUGroupSetTransform(groups[record['path']], C.byref(transform)))
            api.check(api.SUModelSaveToFile(model, str(temp_skp).encode()))
            api.check(api.SUModelRelease(C.byref(model)))
            api.check(api.SUModelCreateFromFile(C.byref(model), str(temp_skp).encode()))
            api.check(api.SUModelGetEntities(model, C.byref(root)))
            material_names = {name: i for i, name in enumerate(identities)}
            material_names.update({spec[0]: material_names[name] for name, spec in identities.items()})
            textured_ids = {material_names[name] for name, (_, spec) in identities.items() if spec['texture']}
            actual_containers = {'/': root}
            actual_transforms = {'/': np.eye(4)}
            pending = [('/', root)]
            while pending:
                parent, entities = pending.pop()
                for group in api.refs('Groups', entities):
                    nested = Ref()
                    api.check(api.SUGroupGetEntities(group, C.byref(nested)))
                    path = parent.rstrip('/') + '/' + api.name('SUGroupGetName', group)
                    actual_containers[path] = nested
                    raw_transform = Transform()
                    api.check(api.SUComponentInstanceGetTransform(api.SUGroupToComponentInstance(group), C.byref(raw_transform)))
                    actual_transforms[path] = actual_transforms[parent] @ np.ctypeslib.as_array(raw_transform.values).reshape((4, 4), order='F')
                    pending.append((path, nested))
            max_error, max_uv = 0., 0.
            for record in records:
                if record['path'] not in actual_containers:
                    raise ValueError('Reopened SKP lost a USD mesh group')
                expected, actual, back, error = _verify_mesh(api, actual_containers[record['path']], record, material_names, tolerance_m,
                                                            actual_transforms[record['path']])
                selected = np.isin(expected[2], list(textured_ids))
                uv_error = float(np.max(np.abs(expected[1][selected] - actual[1][selected]))) if selected.any() else 0.
                if back is not None and selected.any():
                    uv_error = max(uv_error, float(np.max(np.abs(expected[1][selected] - back[1][selected]))))
                if uv_error > .0001:
                    raise ValueError(f"SKP texture UV verification failed: {record['path']}; error {uv_error:g}")
                max_error, max_uv = max(max_error, error), max(max_uv, uv_error)
                mapping.append({'usd_prim_path': record['path'], 'skp_group_path': record['path'],
                                'triangles': len(record['triangles']), 'max_position_error_m': error, 'max_uv_error': uv_error})
            # Verify embedded texture pixel content after save/reopen, not just names.
            api.fn('SUModelGetNumMaterials', [Ref, PSize])
            api.fn('SUModelGetMaterials', [Ref, C.c_size_t, PRef, PSize])
            n, got = C.c_size_t(), C.c_size_t()
            api.check(api.SUModelGetNumMaterials(model, C.byref(n)))
            refs = (Ref * n.value)()
            api.check(api.SUModelGetMaterials(model, n.value, refs, C.byref(got)))
            checked_textures = 0
            for ref in refs[:got.value]:
                name = api.name('SUMaterialGetName', ref)
                if name not in identities:
                    continue
                spec = identities[name][1]
                rgba, alpha, use_alpha = Color(), C.c_double(), C.c_bool()
                api.check(api.SUMaterialGetColor(ref, C.byref(rgba)))
                api.check(api.SUMaterialGetOpacity(ref, C.byref(alpha)))
                api.check(api.SUMaterialGetUseOpacity(ref, C.byref(use_alpha)))
                expected_rgb = np.round(np.clip(spec['color'], 0, 1) * 255).astype(int)
                # SketchUp sets a textured material's color to the image average;
                # unmodified texture pixels (checked below) are authoritative.
                if not spec['texture'] and not np.array_equal([rgba.r, rgba.g, rgba.b], expected_rgb):
                    raise ValueError('SKP material color changed')
                actual_opacity = alpha.value if use_alpha.value else 1.
                if abs(actual_opacity - np.clip(spec['opacity'], 0, 1)) > 1e-8:
                    raise ValueError('SKP material opacity changed')
                if spec['texture']:
                    texture = Ref()
                    api.check(api.SUMaterialGetTexture(ref, C.byref(texture)))
                    target = folder / ('check_' + name + '.png')
                    api.check(api.SUTextureWriteToFile(texture, str(target).encode()))
                    if _image_digest(target) != _image_digest(spec['texture']):
                        raise ValueError('SKP embedded texture pixels changed')
                    checked_textures += 1
        finally:
            if model.ptr:
                api.SUModelRelease(C.byref(model))
            api.close()
        if _sha(source) != source_digest or any(_sha(path) != digest for path, digest in texture_hashes.items()):
            raise RuntimeError('USD or texture changed during SKP synchronization')
        report = {'schema_version': 1, 'status': 'passed', 'source_usd': str(source), 'source_sha256': source_digest,
                  'output_skp': str(output), 'output_sha256': _sha(temp_skp), 'units': 'meters', 'up_axis': 'Z',
                  'mesh_count': len(records), 'triangles': sum(len(r['triangles']) for r in records),
                  'embedded_textures_verified': checked_textures, 'max_position_error_m': max_error,
                  'max_uv_error': max_uv, 'validation_tolerance_m': tolerance_m,
                  'singular_uv_fits_regularized': sum(r.get('singular_uv_fits_regularized', 0) for r in records),
                  'singular_uv_fit_max_adjustment': 1e-6,
                  'coincident_face_partition_meshes': sum('coincident_face_partitions' in r for r in records),
                  'adjacent_face_partition_meshes': sum('adjacent_face_partition_batches' in r for r in records),
                  'affine_triangle_fits': sum(r.get('affine_face_fits', 0) for r in records),
                  'verification': 'Saved SKP reopened through SDK; every triangle position, material assignment and textured UV compared; embedded texture pixels compared.',
                  'capabilities': {'static_geometry': True, 'usd_physics_preserved_in_skp': False, 'dynamic_components': False},
                  'limitations': limitations, 'groups': mapping}
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = output.with_name(output.name + '.writing')
        if output.exists() or report_path.exists() or staging.exists():
            raise FileExistsError('Output appeared during synchronization')
        try:
            shutil.copy2(temp_skp, staging)
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(staging, output)
        except Exception:
            staging.unlink(missing_ok=True)
            report_path.unlink(missing_ok=True)
            raise
    return report
