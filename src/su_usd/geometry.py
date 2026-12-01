"""Explicit, transactional USD edit operations for scene preparation.

Plans are tied to source bytes. No heuristic in this module decides that a floor,
roof, small object or text candidate should be deleted. Callers provide reviewed
IDs and bounded operations; ambiguous or unsupported geometry raises ValueError.
"""
from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import tempfile

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade, UsdPhysics, Vt


PROTECTED_ROLES = {'structure', 'structural', 'navigation', 'navigation_structure',
                   'interaction', 'interactive', 'interaction_target', 'support',
                   'support_surface', 'landmark', 'task_target', 'obstacle'}
DELETIONS = {'remove_object', 'remove_roof_part', 'remove_text_geometry'}


def _sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            h.update(block)
    return h.hexdigest()


def _require(value, message):
    if not value:
        raise ValueError(message)


def _is_protected(obj):
    return obj.get('protected') is True or obj.get('role') in PROTECTED_ROLES


def _meshes(stage):
    return {str(p.GetPath()): UsdGeom.Mesh(p) for p in stage.Traverse() if p.IsA(UsdGeom.Mesh)}


def _triangle_count(stage):
    return sum(sum(max(0, int(n) - 2) for n in m.GetFaceVertexCountsAttr().Get())
               for m in _meshes(stage).values())


def _validate_stage(stage):
    meshes = _meshes(stage)
    _require(meshes, 'The edit would leave no mesh geometry')
    for path, mesh in meshes.items():
        points = np.asarray(mesh.GetPointsAttr().Get())
        counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), np.int64)
        indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), np.int64)
        _require(points.ndim == 2 and points.shape[1] == 3 and np.isfinite(points).all(), path + ': invalid points')
        _require(len(counts) and np.all(counts >= 3) and counts.sum() == len(indices), path + ': invalid topology')
        _require(len(indices) and indices.min() >= 0 and indices.max() < len(points), path + ': invalid indices')
        attributes = [('normals', mesh.GetNormalsAttr().Get(), mesh.GetNormalsInterpolation())]
        for pv in UsdGeom.PrimvarsAPI(mesh).GetPrimvars():
            if pv.HasValue():
                attributes.append((str(pv.GetPrimvarName()), pv.ComputeFlattened(), pv.GetInterpolation()))
        for name, value, interpolation in attributes:
            if value is None:
                continue
            arr = np.asarray(value)
            if arr.dtype.kind in 'fci':
                _require(np.isfinite(arr).all(), path + ': non-finite ' + name)
            expected = {'vertex': len(points), 'varying': len(points), 'uniform': len(counts), 'faceVarying': len(indices)}.get(str(interpolation))
            if expected is not None:
                _require(arr.ndim and len(arr) == expected, path + ': wrong ' + name + ' length')
        for sub in UsdGeom.Subset.GetAllGeomSubsets(mesh):
            ix = np.asarray(sub.GetIndicesAttr().Get(), np.int64)
            if sub.GetElementTypeAttr().Get() == 'face' and len(ix):
                _require(ix.min() >= 0 and ix.max() < len(counts), path + ': invalid subset')
    return {'meshes': len(meshes), 'triangles': _triangle_count(stage)}


def _editable(mesh):
    for attr in mesh.GetPrim().GetAttributes():
        _require(not attr.GetTimeSamples(), str(mesh.GetPath()) + ': animated mesh editing is not supported')
    counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), np.int32)
    _require(np.all(counts == 3), str(mesh.GetPath()) + ': explicit triangles required')
    _require(not mesh.GetHoleIndicesAttr().Get(), str(mesh.GetPath()) + ': holeIndices require explicit topology conversion')
    _require(mesh.GetSubdivisionSchemeAttr().Get() in ('none', None), str(mesh.GetPath()) + ': subdivision mesh editing is not supported')
    points=np.asarray(mesh.GetPointsAttr().Get(),np.float64)
    indices=np.asarray(mesh.GetFaceVertexIndicesAttr().Get(),np.int64).reshape(-1,3)
    triangles=points[indices]
    _require(np.all(np.linalg.norm(np.cross(triangles[:,1]-triangles[:,0],triangles[:,2]-triangles[:,0]),axis=1)>1e-14),
             str(mesh.GetPath())+': degenerate triangles require source repair before editing')


def _expanded(mesh):
    """Read supported attributes in original triangle corner order."""
    _editable(mesh)
    from ._meshopt import expand
    counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), np.int32)
    indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), np.int32)
    points = np.asarray(mesh.GetPointsAttr().Get(), np.float64)
    attrs = {}
    normal = mesh.GetNormalsAttr().Get()
    if normal is not None:
        attrs['normals'] = {'value': normal, 'array': expand(normal, mesh.GetNormalsInterpolation(), indices, counts)}
    for pv in UsdGeom.PrimvarsAPI(mesh).GetPrimvars():
        if not pv.HasValue() or pv.GetInterpolation() == 'constant':
            continue
        value = pv.ComputeFlattened()
        array = expand(value, pv.GetInterpolation(), indices, counts)
        _require(array.dtype.kind in 'biuf', 'Non-numeric primvar cannot be interpolated: ' + str(pv.GetAttr().GetPath()))
        _require(pv.GetInterpolation() == 'uniform' or array.dtype.kind == 'f', 'Discrete corner primvar cannot be interpolated: ' + str(pv.GetAttr().GetPath()))
        attrs[str(pv.GetPrimvarName())] = {'value': value, 'array': array, 'primvar': pv}
    return points, indices.reshape(-1, 3), attrs


def _world_points(mesh):
    matrix = UsdGeom.Xformable(mesh).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
    linear = np.asarray(matrix)[:3, :3]
    _require(np.isfinite(linear).all() and abs(np.linalg.det(linear)) > 1e-12,
             'Singular or invalid transform: ' + str(mesh.GetPath()))
    points = np.asarray(mesh.GetPointsAttr().Get(), np.float64)
    return np.asarray([matrix.Transform(Gf.Vec3d(*p)) for p in points]), matrix


def _write_clipped(mesh, world_triangles, source_faces, weights, attrs, inverse_matrix):
    from ._meshopt import vt_like
    local = np.asarray([inverse_matrix.Transform(Gf.Vec3d(*p)) for p in world_triangles.reshape(-1, 3)], np.float32)
    points, inverse = np.unique(local, axis=0, return_inverse=True)
    mesh.GetPointsAttr().Set(Vt.Vec3fArray.FromNumpy(points))
    mesh.GetFaceVertexIndicesAttr().Set(Vt.IntArray.FromNumpy(inverse.astype(np.int32)))
    mesh.GetFaceVertexCountsAttr().Set(Vt.IntArray.FromNumpy(np.full(len(source_faces), 3, np.int32)))
    mesh.CreateExtentAttr(Vt.Vec3fArray.FromNumpy(np.stack((points.min(0), points.max(0)))))
    for name, item in attrs.items():
        src = item['array'].reshape((-1, 3) + item['array'].shape[1:])[source_faces]
        if 'primvar' in item and item['primvar'].GetInterpolation() == 'uniform':
            # Discrete face labels must be copied, never barycentrically rounded.
            pv = item['primvar']
            if pv.IsIndexed():
                pv.BlockIndices()
            pv.Set(vt_like(item['value'], src[:, 0]))
            continue
        values = np.einsum('fij,fj...->fi...', weights, src).reshape((-1,) + item['array'].shape[1:])
        if name == 'normals':
            lens = np.linalg.norm(values, axis=1)
            _require(np.all(lens > 1e-12), 'Clipping produced invalid normals')
            values /= lens[:, None]
            mesh.GetNormalsAttr().Set(vt_like(item['value'], values))
            mesh.SetNormalsInterpolation('faceVarying')
        else:
            pv = item['primvar']
            pv.SetInterpolation('faceVarying')
            if pv.IsIndexed():
                pv.BlockIndices()
            pv.Set(vt_like(item['value'], values))
    for sub in UsdGeom.Subset.GetAllGeomSubsets(mesh):
        _require(sub.GetElementTypeAttr().Get() == 'face', 'Only face subsets can be clipped')
        old = np.asarray(sub.GetIndicesAttr().Get(), np.int64)
        sub.GetIndicesAttr().Set(Vt.IntArray.FromNumpy(np.flatnonzero(np.isin(source_faces, old)).astype(np.int32)))
    provenance = mesh.GetPrim().GetAttribute('su:sourceFaceIds')
    if provenance and provenance.Get() is not None:
        source_ids = list(provenance.Get())
        _require(max(source_faces) < len(source_ids), 'Invalid source face provenance')
        provenance.Set(Vt.StringArray([source_ids[int(face)] for face in source_faces]))


def _clip_mesh(mesh, occluders, parameters):
    from shapely import Polygon, union_all, constrained_delaunay_triangles
    points, indices, attrs = _expanded(mesh)
    world, matrix = _world_points(mesh)
    tri = world[indices]
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    areas = np.linalg.norm(cross, axis=1) / 2
    _require(np.all(areas > 1e-15), 'Coplanar target contains degenerate triangles')
    normal = cross[int(np.argmax(areas))]
    normal /= np.linalg.norm(normal)
    origin = tri[0, 0]
    tolerance = float(parameters.get('plane_tolerance_m', 0.0001))
    _require(math.isfinite(tolerance) and 0 < tolerance <= 0.005, 'plane_tolerance_m must be >0 and <=0.005')
    _require(np.abs((world - origin) @ normal).max() <= tolerance, 'Target is not a single plane; slopes and floor levels must be separated')
    direction = tri[np.argmax(areas), 1] - tri[np.argmax(areas), 0]
    direction /= np.linalg.norm(direction)
    second = np.cross(normal, direction)
    basis = np.stack((direction, second), axis=1)
    projected = (world - origin) @ basis
    target_union = union_all([Polygon(p) for p in projected[indices]])
    _require(abs(float(areas.sum()) - target_union.area) <= max(1e-7, target_union.area * 1e-6), 'Target overlaps itself; split legal front/back meshes before repair')
    covers = []
    for other in occluders:
        _editable(other)
        wp, _ = _world_points(other)
        _require(np.abs((wp - origin) @ normal).max() <= tolerance, 'Occluder is not coplanar with target')
        oi = np.asarray(other.GetFaceVertexIndicesAttr().Get(), np.int64).reshape(-1, 3)
        covers.extend(Polygon(p) for p in ((wp - origin) @ basis)[oi])
    cover = union_all(covers)
    expected = target_union.difference(cover)
    removed = target_union.area - expected.area
    _require(removed > max(1e-12, target_union.area * 1e-12), 'No coplanar overlap found')
    _require(expected.area > 1e-12, 'Repair would remove the entire mesh; require explicit object deletion instead')
    triangles, faces, barycentric = [], [], []
    for face, original in enumerate(projected[indices]):
        difference = Polygon(original).difference(cover)
        if difference.is_empty:
            continue
        polygons = [difference] if difference.geom_type == 'Polygon' else [g for g in difference.geoms if g.geom_type == 'Polygon']
        for polygon in polygons:
            for candidate in constrained_delaunay_triangles(polygon).geoms:
                xy = np.asarray(candidate.exterior.coords)[:3]
                if np.linalg.det(np.stack((xy[1] - xy[0], xy[2] - xy[0]))) < 0:
                    xy = xy[[0, 2, 1]]
                # Retain each source triangle's winding, including an intentionally flipped face.
                if np.linalg.det(np.stack((original[1] - original[0], original[2] - original[0]))) < 0:
                    xy = xy[[0, 2, 1]]
                equations = np.vstack((original.T, np.ones(3)))
                weights = np.linalg.solve(equations, np.vstack((xy.T, np.ones(3)))).T
                _require(weights.min() >= -1e-6 and weights.max() <= 1 + 1e-6, 'Triangulation escaped the source triangle')
                # Barycentric source coordinates preserve tiny source-plane deviations.
                triangles.append(weights @ tri[face])
                barycentric.append(weights)
                faces.append(face)
    _require(triangles, 'Clipping produced no geometry')
    output = np.asarray(triangles)
    out_area = np.linalg.norm(np.cross(output[:, 1] - output[:, 0], output[:, 2] - output[:, 0]), axis=1).sum() / 2
    _require(abs(out_area - expected.area) <= max(1e-6, expected.area * 1e-5), 'Clipped surface coverage check failed')
    _write_clipped(mesh, output, np.asarray(faces), np.asarray(barycentric), attrs, matrix.GetInverse())
    # Validate the actual float32 USD geometry, not just the float64 calculation.
    _editable(mesh)
    written_world,_=_world_points(mesh)
    written_indices=np.asarray(mesh.GetFaceVertexIndicesAttr().Get(),np.int64).reshape(-1,3)
    actual=union_all([Polygon(p) for p in ((written_world-origin)@basis)[written_indices]])
    coverage_error=actual.symmetric_difference(expected).area
    _require(coverage_error<=max(1e-6,expected.area*1e-5),'USD precision changed clipped coverage beyond tolerance')
    return {'mesh': str(mesh.GetPath()), 'removed_projected_area_m2': removed,
            'retained_projected_area_m2': expected.area, 'plane_tolerance_m': tolerance,
            'postwrite_coverage_error_m2':coverage_error,
            'before_triangles': len(indices), 'after_triangles': len(faces)}


def _shading_network(stage, material):
    """Follow connections, including shared shaders outside the material scope."""
    found, pending = {}, [material.GetPrim()]
    while pending:
        prim = pending.pop()
        if not prim or str(prim.GetPath()) in found:
            continue
        found[str(prim.GetPath())] = prim
        for attr in prim.GetAttributes():
            for connection in attr.GetConnections():
                pending.append(stage.GetPrimAtPath(connection.GetPrimPath()))
    return found


def _strip_material(stage, path, parameters, external_inputs=None):
    prim = stage.GetPrimAtPath(path)
    _require(prim and prim.IsA(UsdShade.Material), 'Unknown material: ' + path)
    material = UsdShade.Material(prim)
    surf = material.ComputeSurfaceSource()
    _require(surf and surf[0], 'Material has no supported surface shader')
    old = surf[0]
    _require(old.GetIdAttr().Get() == 'UsdPreviewSurface', 'Only UsdPreviewSurface materials are supported')
    values = {'diffuseColor': [0.7, 0.7, 0.7], 'roughness': 0.5, 'metallic': 0.0,
              'opacity': 1.0, 'emissiveColor': [0, 0, 0], 'ior': 1.5}
    for key in values:
        inp = old.GetInput(key)
        if inp and not inp.HasConnectedSource() and inp.Get() is not None:
            values[key] = inp.Get()
    for key in ('base_color', 'color'):
        if key in parameters:
            values['diffuseColor'] = parameters[key]
    if 'opacity' in parameters:
        values['opacity'] = float(parameters['opacity'])
    for key, value in values.items():
        array = np.asarray(value)
        _require(np.isfinite(array).all(), 'Material values must be finite')
    color = np.asarray(values['diffuseColor'])
    _require(color.shape == (3,) and np.all((color >= 0) & (color <= 1)), 'Material base color must contain three values in [0,1]')
    _require(0 <= values['opacity'] <= 1, 'Material opacity must be in [0,1]')
    removed_assets = []
    for p in _shading_network(stage, material).values():
        for attr in p.GetAttributes():
            if attr.GetTypeName() == Sdf.ValueTypeNames.Asset and attr.Get():
                removed_assets.append(attr.Get().path)
    # Disconnect this material, but do not delete child shaders here: another
    # material can share those nodes. Reachability pruning removes only orphans.
    if external_inputs is None:
        external_inputs = {str(connection) for p in stage.Traverse() if p != prim
                           for attr in p.GetAttributes() for connection in attr.GetConnections()}
    for prop in list(prim.GetProperties()):
        if prop.GetName().startswith('outputs:') or (prop.GetName().startswith('inputs:')
                                                    and str(prop.GetPath()) not in external_inputs):
            prim.RemoveProperty(prop.GetName())
    suffix, candidate = 1, path + '/TextFreeSurface'
    while stage.GetPrimAtPath(candidate):
        candidate = path + '/TextFreeSurface_' + str(suffix)
        suffix += 1
    surface = UsdShade.Shader.Define(stage, candidate)
    surface.CreateIdAttr('UsdPreviewSurface')
    for key, value in values.items():
        is_color = key in ('diffuseColor', 'emissiveColor')
        surface.CreateInput(key, Sdf.ValueTypeNames.Color3f if is_color else Sdf.ValueTypeNames.Float).Set(
            Gf.Vec3f(*value) if is_color else float(value))
    surface.CreateOutput('surface', Sdf.ValueTypeNames.Token)
    material.CreateSurfaceOutput().ConnectToSource(surface.ConnectableAPI(), 'surface')
    return {'material_path': path, 'removed_asset_references': sorted(set(removed_assets))}


def _proxy(stage, obj, paths, parameters):
    _require(parameters.get('confirmed') is True and parameters.get('shape', 'box') == 'box', 'Proxy requires confirmed=true and shape=box')
    root = stage.GetPrimAtPath(obj['prim_path'])
    _require(root and UsdGeom.Xformable(root), 'Proxy object must have a transformable root')
    root_matrix = UsdGeom.Xformable(root).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
    _require(abs(np.linalg.det(np.asarray(root_matrix)[:3, :3])) > 1e-12, 'Proxy root transform is singular')
    material_paths, local = set(), []
    for path in paths:
        mesh = UsdGeom.Mesh(stage.GetPrimAtPath(path))
        _editable(mesh)
        for p in [mesh.GetPrim()] + [s.GetPrim() for s in UsdGeom.Subset.GetAllGeomSubsets(mesh)]:
            material = UsdShade.MaterialBindingAPI(p).ComputeBoundMaterial()[0]
            if material:
                material_paths.add(str(material.GetPath()))
        world, _ = _world_points(mesh)
        local.extend(root_matrix.GetInverse().Transform(Gf.Vec3d(*p)) for p in world)
    _require(len(material_paths) <= 1, 'A box proxy requires a single original material')
    for path in material_paths:
        material = UsdShade.Material(stage.GetPrimAtPath(path))
        _require(not any(attr.GetTypeName() in (Sdf.ValueTypeNames.Asset, Sdf.ValueTypeNames.AssetArray) and attr.Get()
                         for prim in _shading_network(stage, material).values() for attr in prim.GetAttributes()),
                 'Box proxies require an untextured material; explicitly replace the material first')
    lo, hi = np.min(local, axis=0), np.max(local, axis=0)
    _require(np.all(hi - lo > 1e-8), 'A box proxy cannot replace a zero-thickness surface')
    vertices = np.array([[x, y, z] for z in [lo[2], hi[2]] for y in [lo[1], hi[1]] for x in [lo[0], hi[0]]], np.float32)
    triangles = np.array([[0, 2, 3], [0, 3, 1], [4, 5, 7], [4, 7, 6], [0, 1, 5], [0, 5, 4],
                          [2, 6, 7], [2, 7, 3], [0, 4, 6], [0, 6, 2], [1, 3, 7], [1, 7, 5]], np.int32)
    if root.IsA(UsdGeom.Mesh):
        _require(paths == [str(root.GetPath())], 'Mesh-root proxy cannot include other meshes')
        for prop in list(root.GetProperties()):
            if prop.GetName().startswith('primvars:') or prop.GetName() == 'normals':
                root.RemoveProperty(prop.GetName())
        for child in list(root.GetChildren()):
            if child.IsA(UsdGeom.Subset):
                stage.RemovePrim(child.GetPath())
        mesh = UsdGeom.Mesh(root)
    else:
        for path in paths:
            stage.RemovePrim(path)
        proxy_path = str(root.GetPath()) + '/LowDetailProxy'
        _require(not stage.GetPrimAtPath(proxy_path), 'Proxy path already exists')
        mesh = UsdGeom.Mesh.Define(stage, proxy_path)
    mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(vertices))
    mesh.CreateFaceVertexIndicesAttr(Vt.IntArray.FromNumpy(triangles.ravel()))
    mesh.CreateFaceVertexCountsAttr(Vt.IntArray.FromNumpy(np.full(12, 3, np.int32)))
    mesh.CreateSubdivisionSchemeAttr('none')
    mesh.CreateOrientationAttr('rightHanded')
    mesh.CreateDoubleSidedAttr(False)
    mesh.CreateExtentAttr(Vt.Vec3fArray.FromNumpy(np.stack((lo, hi)).astype(np.float32)))
    mesh.GetPrim().RemoveProperty('su:sourceFaceIds')
    mesh.GetPrim().CreateAttribute('su:provenanceStatus', Sdf.ValueTypeNames.String).Set('proxy_replacement')
    if material_paths:
        UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(UsdShade.Material(stage.GetPrimAtPath(next(iter(material_paths)))))
    return {'mesh_paths': [str(mesh.GetPath())], 'shape': 'box', 'triangles': 12}


def _coincident_meshes(stage):
    """Find exact coincident geometry so independent edits cannot desync sides."""
    from collections import defaultdict
    buckets, matched = defaultdict(list), defaultdict(set)
    for path, mesh in _meshes(stage).items():
        counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get())
        if not len(counts) or np.any(counts != 3):
            continue
        points = np.asarray(mesh.GetPointsAttr().Get())
        matrix = np.asarray(UsdGeom.Xformable(mesh).ComputeLocalToWorldTransform(Usd.TimeCode.Default()))
        key = (len(counts), tuple(points.min(0)), tuple(points.max(0)), tuple(matrix.ravel()))
        buckets[key].append((path, mesh))
    for candidates in buckets.values():
        if len(candidates) < 2:
            continue
        signatures = defaultdict(list)
        for path, mesh in candidates:
            points = np.asarray(mesh.GetPointsAttr().Get(), np.float64)
            indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), np.int64).reshape(-1, 3)
            points, inverse = np.unique(points, axis=0, return_inverse=True)
            triangles = np.sort(inverse[indices], axis=1)
            triangles = triangles[np.lexsort((triangles[:, 2], triangles[:, 1], triangles[:, 0]))]
            digest = hashlib.sha256(points.tobytes() + triangles.tobytes()).digest()
            signatures[digest].append(path)
        for paths in signatures.values():
            if len(paths) > 1:
                for path in paths:
                    matched[path].update(set(paths) - {path})
    return matched


def _triangle_distances(point, triangles):
    """Float64 point-to-triangle squared distances, including edge regions."""
    a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
    ab, ac = b-a, c-a
    n = np.cross(ab, ac)
    nn = np.einsum('ij,ij->i', n, n)
    _require(np.all(nn > 1e-28), 'Independent geometry QA found a degenerate triangle')
    ap = point-a
    signed = np.einsum('ij,ij->i', ap, n)
    projected = ap - n*(signed/nn)[:, None]
    d00 = np.einsum('ij,ij->i', ab, ab)
    d01 = np.einsum('ij,ij->i', ab, ac)
    d11 = np.einsum('ij,ij->i', ac, ac)
    d20 = np.einsum('ij,ij->i', projected, ab)
    d21 = np.einsum('ij,ij->i', projected, ac)
    v, w = (d11*d20-d01*d21)/nn, (d00*d21-d01*d20)/nn
    inside = (v >= -1e-12) & (w >= -1e-12) & (v+w <= 1+1e-12)
    distances = np.full(len(triangles), np.inf)
    distances[inside] = signed[inside]**2/nn[inside]
    for start, end in ((a,b),(b,c),(c,a)):
        edge = end-start
        t = np.clip(np.einsum('ij,ij->i', point-start, edge)/np.einsum('ij,ij->i',edge,edge),0,1)
        delta = point-(start+edge*t[:,None])
        distances = np.minimum(distances, np.einsum('ij,ij->i',delta,delta))
    return distances


class _TriangleTree:
    """Small float64 AABB tree, independent of the simplifier's error estimate."""
    def __init__(self, triangles):
        self.triangles = np.asarray(triangles, np.float64)
        low, high = self.triangles.min(1), self.triangles.max(1)
        centers = (low+high)/2
        def build(ids):
            lo, hi = low[ids].min(0), high[ids].max(0)
            if len(ids) <= 32:
                return lo,hi,ids,None,None
            axis = int(np.argmax(np.ptp(centers[ids],axis=0)))
            order=ids[np.argsort(centers[ids,axis],kind='stable')]
            split=len(order)//2
            return lo,hi,None,build(order[:split]),build(order[split:])
        self.root=build(np.arange(len(self.triangles)))

    def distance(self, point):
        def bound(node):
            delta=np.maximum(np.maximum(node[0]-point, point-node[1]),0)
            return float(delta@delta)
        best, pending = math.inf, [self.root]
        while pending:
            node=pending.pop()
            if bound(node)>best:
                continue
            if node[2] is not None:
                best=min(best,float(_triangle_distances(point,self.triangles[node[2]]).min()))
            else:
                children=sorted((node[3],node[4]),key=bound,reverse=True)
                pending.extend(children)
        return math.sqrt(max(0,best))

    def distances(self, points):
        """Same exact leaf distances as distance(), traversed in point batches."""
        points = np.asarray(points, np.float64)
        best = np.full(len(points), np.inf)
        pending = [(self.root, np.arange(len(points)))]
        while pending:
            node, ids = pending.pop()
            delta = np.maximum(np.maximum(node[0]-points[ids], points[ids]-node[1]), 0)
            ids = ids[np.einsum('ij,ij->i', delta, delta) <= best[ids]]
            if not len(ids):
                continue
            if node[2] is None:
                # Nearer average child last on the stack improves pruning. Both
                # children are still visited for every point whose bound permits it.
                children = []
                for child in (node[3], node[4]):
                    d = np.maximum(np.maximum(child[0]-points[ids], points[ids]-child[1]), 0)
                    children.append((float(np.square(d).sum()), child))
                for _, child in sorted(children, key=lambda pair: pair[0], reverse=True):
                    pending.append((child, ids))
                continue
            triangles = self.triangles[node[2]]
            a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
            ab, ac = b-a, c-a
            normal = np.cross(ab, ac)
            nn = np.einsum('ij,ij->i', normal, normal)
            _require(np.all(nn > 1e-28), 'Independent geometry QA found a degenerate triangle')
            ap = points[ids, None, :]-a
            signed = np.einsum('kij,ij->ki', ap, normal)
            projected = ap-normal[None, :, :]*(signed/nn)[:, :, None]
            d00 = np.einsum('ij,ij->i', ab, ab)
            d01 = np.einsum('ij,ij->i', ab, ac)
            d11 = np.einsum('ij,ij->i', ac, ac)
            d20 = np.einsum('kij,ij->ki', projected, ab)
            d21 = np.einsum('kij,ij->ki', projected, ac)
            v, w = (d11*d20-d01*d21)/nn, (d00*d21-d01*d20)/nn
            inside = (v >= -1e-12) & (w >= -1e-12) & (v+w <= 1+1e-12)
            distances = np.where(inside, signed**2/nn, np.inf)
            for start, end in ((a, b), (b, c), (c, a)):
                edge = end-start
                q = points[ids, None, :]-start
                t = np.clip(np.einsum('kij,ij->ki', q, edge)/np.einsum('ij,ij->i', edge, edge), 0, 1)
                delta = q-edge[None, :, :]*t[:, :, None]
                distances = np.minimum(distances, np.einsum('kij,kij->ki', delta, delta))
            best[ids] = np.minimum(best[ids], distances.min(1))
        return np.sqrt(np.maximum(0, best))


def _surface_samples(triangles, maximum=128):
    # Fixed selection and barycentric samples make repeated runs reproducible.
    count=min(len(triangles),maximum)
    ids=np.linspace(0,len(triangles)-1,count,dtype=np.int64)
    selected=triangles[ids]
    return np.concatenate((selected.reshape(-1,3),selected.mean(1)),axis=0)


def _boundary_edges(triangles):
    points,inverse=np.unique(triangles.reshape(-1,3),axis=0,return_inverse=True)
    faces=inverse.reshape(-1,3)
    edges=np.sort(np.concatenate((faces[:,[0,1]],faces[:,[1,2]],faces[:,[2,0]])),axis=1)
    unique,counts=np.unique(edges,axis=0,return_counts=True)
    boundary=points[unique[counts==1]].reshape(-1,6)
    return {tuple(edge) for edge in boundary}


def _independent_surface_check(before, after, parameters):
    limit=float(parameters.get('qa_max_error_m',parameters.get('max_error_m',.001)*3))
    _require(math.isfinite(limit) and 0<limit<=.03,'qa_max_error_m must be in (0,0.03]')
    area_limit=float(parameters.get('qa_max_area_change',.02))
    _require(math.isfinite(area_limit) and 0<=area_limit<=.05,'qa_max_area_change must be in [0,0.05]')
    errors=[]
    old_area=np.linalg.norm(np.cross(before[:,1]-before[:,0],before[:,2]-before[:,0]),axis=1).sum()/2
    new_area=np.linalg.norm(np.cross(after[:,1]-after[:,0],after[:,2]-after[:,0]),axis=1).sum()/2
    relative_area=abs(new_area-old_area)/max(old_area,1e-30)
    if relative_area>area_limit:
        errors.append('surface_area_change')
    if not np.allclose(before.min((0,1)),after.min((0,1)),atol=1e-7,rtol=0) or not np.allclose(before.max((0,1)),after.max((0,1)),atol=1e-7,rtol=0):
        errors.append('bounds_changed')
    if _boundary_edges(before)!=_boundary_edges(after):
        errors.append('open_boundary_changed')
    maximum=0.0
    sample_count=0
    for source,target in ((before,after),(after,before)):
        tree=_TriangleTree(target)
        samples=_surface_samples(source)
        sample_count+=len(samples)
        maximum=max(maximum,float(tree.distances(samples).max()))
    if maximum>limit:
        errors.append('sampled_surface_error')
    return {'passed':not errors,'errors':errors,'sampled_max_distance_m':maximum,
            'sample_count':sample_count,'distance_limit_m':limit,
            'relative_area_change':float(relative_area),'area_change_limit':area_limit,
            'method':'deterministic bidirectional surface samples with float64 exact point-to-triangle distances; not a strict global Hausdorff bound'}


def _textured_materials(stage):
    return {str(p.GetPath()) for p in stage.Traverse() if p.IsA(UsdShade.Material)
            and any(a.GetTypeName() in (Sdf.ValueTypeNames.Asset, Sdf.ValueTypeNames.AssetArray) and a.Get()
                    for c in _shading_network(stage, UsdShade.Material(p)).values() for a in c.GetAttributes())}


def _simplify(stage, paths, parameters, worker, coincident, textured=None):
    from ._meshopt import read_mesh, simplify_group
    from ._side_pairs import align_pair
    ratio = float(parameters.get('ratio', 0.5))
    error = float(parameters.get('max_error_m', 0.001))
    _require(math.isfinite(ratio) and 0 < ratio <= 1, 'ratio must be in (0,1]')
    _require(math.isfinite(error) and 0 < error <= 0.01, 'max_error_m must be in (0,0.01]')
    if textured is None:
        textured = _textured_materials(stage)
    pairs = parameters.get('side_pairs', [])
    pair_map = {}
    for pair in pairs:
        _require(isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1], 'side_pairs must contain two distinct mesh paths')
        _require(set(pair) <= set(paths) and not any(x in pair_map for x in pair), 'Invalid or duplicate side pair')
        pair_map[pair[0]] = pair[1]
        pair_map[pair[1]] = pair[0]
    for path in paths:
        peers = coincident.get(path, set())
        _require(not peers or peers == {pair_map.get(path)},
                 'Coincident mesh requires an explicit shared side_pairs operation: ' + path)
    records, done = [], set()
    for path in paths:
        if path in done:
            continue
        group = [path] + ([pair_map[path]] if path in pair_map else [])
        meshes = [UsdGeom.Mesh(stage.GetPrimAtPath(p)) for p in group]
        for mesh in meshes:
            _editable(mesh)
        alpha_materials=set()
        for mesh in meshes:
            for prim in [mesh.GetPrim(),*[sub.GetPrim() for sub in UsdGeom.Subset.GetAllGeomSubsets(mesh)]]:
                mat=UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()[0]
                surf=mat.ComputeSurfaceSource() if mat else None
                if surf and surf[0]:
                    opacity=surf[0].GetInput('opacity')
                    if opacity and opacity.HasConnectedSource():
                        alpha_materials.add(str(mat.GetPath()))
        if alpha_materials:
            count=len(meshes[0].GetFaceVertexCountsAttr().Get())
            records.append({'before':count,'after':count,'changed':False,'mesh_paths':group,
                            'protected':'Alpha-texture silhouette protection','materials':sorted(alpha_materials)})
            done.update(group)
            continue
        # Work in world units; require rigid transforms (scale/shear otherwise invalidate error metres).
        matrices = [np.array(UsdGeom.Xformable(m).ComputeLocalToWorldTransform(Usd.TimeCode.Default())) for m in meshes]
        for matrix in matrices:
            _require(np.allclose(matrix[:3, :3] @ matrix[:3, :3].T, np.eye(3), atol=1e-6), 'Bake scale/shear before simplification')
        if len(group) == 2:
            _require(np.allclose(matrices[0], matrices[1]), 'Paired meshes require equal transforms')
        datas = [read_mesh(mesh, textured) for mesh in meshes]
        alignments = [np.arange(len(datas[0]['indices']) * 3)]
        if len(group) == 2:
            alignments.append(align_pair(meshes[0], meshes[1]))
            mapped = alignments[1].reshape(-1,3)%3
            # A source pair must be opposite-winding; shared decisions rebuild
            # the second surface in the reverse primary order.
            odd = np.array([tuple(row) in {(0,2,1),(1,0,2),(2,1,0)} for row in mapped])
            _require(np.all(odd), 'side_pairs must have opposite source triangle winding')
        snapshot=Sdf.Layer.CreateAnonymous('.usdc')
        for mesh in meshes:
            Sdf.CreatePrimInLayer(snapshot,mesh.GetPath().GetParentPath())
            _require(Sdf.CopySpec(stage.GetRootLayer(),mesh.GetPath(),snapshot,mesh.GetPath()),'Cannot snapshot mesh for rollback')
        before_triangles=datas[0]['points'][datas[0]['indices']].astype(np.float64)
        record = simplify_group(worker, datas, alignments, ratio, error)
        if record.get('changed'):
            after_points=np.asarray(meshes[0].GetPointsAttr().Get(),np.float64)
            after_indices=np.asarray(meshes[0].GetFaceVertexIndicesAttr().Get(),np.int64).reshape(-1,3)
            qa=_independent_surface_check(before_triangles,after_points[after_indices],parameters)
            record['independent_qa']=qa
            if not qa['passed']:
                for mesh in meshes:
                    _require(Sdf.CopySpec(snapshot,mesh.GetPath(),stage.GetRootLayer(),mesh.GetPath()),'Mesh rollback failed')
                record.update(candidate_after=record['after'],after=record['before'],changed=False,reverted=True)
            else:
                for mesh in meshes:
                    mesh.GetPrim().RemoveProperty('su:sourceFaceIds')
                    mesh.GetPrim().CreateAttribute('su:provenanceStatus', Sdf.ValueTypeNames.String).Set('simplified; object source retained, face provenance invalidated')
        record['mesh_paths'] = group
        record['error_note'] = 'Meshoptimizer estimated error, not an independent Hausdorff guarantee'
        records.append(record)
        done.update(group)
    return {'meshes': records}


def _prune_unused_materials(stage):
    used = set()
    for prim in stage.Traverse():
        if prim.IsA(UsdGeom.Mesh) or prim.IsA(UsdGeom.Subset):
            for purpose in ('', 'physics'):
                mat = UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial(purpose)[0]
                if mat:
                    used.add(str(mat.GetPath()))
    removed = []
    incoming = [(str(p.GetPath()), str(c)) for p in stage.Traverse()
                for a in p.GetAttributes() for c in a.GetConnections()]
    # Snapshot only material paths: deleting a material invalidates its shader
    # descendants, which must not later be inspected through stale Prim handles.
    material_paths = [str(p.GetPath()) for p in stage.Traverse() if p.IsA(UsdShade.Material)]
    for material_path in material_paths:
        prim = stage.GetPrimAtPath(material_path)
        if prim and material_path not in used:
            removed.append(str(prim.GetPath()))
            parent_path=prim.GetPath()
            external={target for source,target in incoming
                      if not Sdf.Path(source).HasPrefix(parent_path) and Sdf.Path(target).HasPrefix(parent_path)}
            if external:
                # Preserve addressable shared nodes without retaining an unused
                # material's outputs as roots of the shading network.
                prim.SetTypeName('Scope')
                for prop in list(prim.GetProperties()):
                    if prop.GetName().startswith(('inputs:','outputs:')) and str(prop.GetPath()) not in external:
                        prim.RemoveProperty(prop.GetName())
            else:
                stage.RemovePrim(parent_path)
    # Texture shaders may live outside their material. Drop unreachable shading
    # nodes so their former text images cannot leak into the delivery package.
    nodes = {str(p.GetPath()): p for p in stage.Traverse()
             if (p.IsA(UsdShade.Shader) or p.IsA(UsdShade.NodeGraph)) and not p.IsA(UsdShade.Material)}
    reachable, pending = set(), []
    for prim in stage.Traverse():
        if str(prim.GetPath()) in nodes:
            continue
        for attr in prim.GetAttributes():
            pending.extend(str(p.GetPrimPath()) for p in attr.GetConnections())
    while pending:
        path = pending.pop()
        if path in reachable or path not in nodes:
            continue
        reachable.add(path)
        for attr in nodes[path].GetAttributes():
            pending.extend(str(p.GetPrimPath()) for p in attr.GetConnections())
    containers={str(parent) for path in reachable for parent in Sdf.Path(path).GetPrefixes()
                if str(parent) in nodes and str(parent) not in reachable}
    for path in containers:
        prim=stage.GetPrimAtPath(path)
        prim.SetTypeName('Scope')
        for prop in list(prim.GetProperties()):
            if prop.GetName().startswith(('inputs:','outputs:')):
                prim.RemoveProperty(prop.GetName())
    for path in sorted(set(nodes) - reachable - containers, key=len, reverse=True):
        if stage.GetPrimAtPath(path):
            stage.RemovePrim(path)
    return removed


def _rebase_assets(stage, source, output):
    for prim in stage.Traverse():
        for attr in prim.GetAttributes():
            if attr.GetTypeName() not in (Sdf.ValueTypeNames.Asset, Sdf.ValueTypeNames.AssetArray):
                continue
            for time in [Usd.TimeCode.Default()] + [Usd.TimeCode(t) for t in attr.GetTimeSamples()]:
                value = attr.Get(time)
                if value is None:
                    continue
                is_array = attr.GetTypeName() == Sdf.ValueTypeNames.AssetArray
                new = []
                for asset in list(value) if is_array else [value]:
                    if not asset.path:
                        new.append(asset)
                        continue
                    _require('[' not in asset.path and '://' not in asset.path, 'Extract packaged or remote assets before geometry editing')
                    resolved = Path(asset.resolvedPath) if asset.resolvedPath else source.parent / asset.path
                    resolved = resolved.resolve()
                    _require(resolved.is_file(), 'Unresolved asset: ' + asset.path)
                    try:
                        relative = os.path.relpath(resolved, output.parent).replace('\\', '/')
                    except ValueError as exc:
                        raise ValueError('Geometry output and source assets must share a drive; packaging can relocate later') from exc
                    new.append(Sdf.AssetPath(relative))
                attr.Set(new if is_array else new[0], time)


def apply_plan(source_usd: Path, output_usd: Path, manifest: dict, plan: dict) -> dict:
    """Apply explicit actions to a new USD. Failed actions never publish output."""
    source, output = Path(source_usd).resolve(), Path(output_usd).resolve()
    _require(source != output, 'Source and output must differ')
    if output.exists():
        raise FileExistsError(output)
    digest = _sha(source)
    _require(manifest.get('source_sha256') == digest and plan.get('source_sha256') == digest,
             'Source hash mismatch; regenerate the manifest and plan')
    for name, expected in manifest.get('dependencies', {}).items():
        dependency = Path(name)
        _require(dependency.is_file() and _sha(dependency) == expected,
                 'Source dependency changed; regenerate the manifest and plan')
    _require(isinstance(plan.get('actions'), list), 'Plan actions must be a list')
    original = Usd.Stage.Open(str(source))
    _require(original is not None, 'Cannot open source USD')
    _require(abs(UsdGeom.GetStageMetersPerUnit(original) - 1.0) < 1e-12, 'Geometry operations require metre units')
    _require(UsdGeom.GetStageUpAxis(original) == 'Z', 'Geometry operations require Z-up')
    for prim in original.Traverse():
        _require(not prim.IsInstance() and not prim.IsInstanceProxy(), 'Deinstance before geometry editing')
        _require(not any(attr.GetNumTimeSamples() for attr in prim.GetAttributes()), 'Animated scenes require a separate editing pipeline')
    stage = Usd.Stage.Open(original.Flatten())
    excluded_hidden = []
    for path, mesh in _meshes(stage).items():
        if UsdGeom.Imageable(mesh).ComputeVisibility() != UsdGeom.Tokens.invisible:
            continue
        ancestor = mesh.GetPrim()
        while ancestor and not ancestor.IsPseudoRoot():
            _require(not ancestor.HasAPI(UsdPhysics.CollisionAPI) and not ancestor.HasAPI(UsdPhysics.RigidBodyAPI),
                     'Hidden physics geometry requires an explicit delivery policy: ' + path)
            ancestor = ancestor.GetParent()
        excluded_hidden.append(path)
        stage.RemovePrim(path)
    baseline = _validate_stage(stage)
    objs = manifest.get('objects', [])
    _require(isinstance(objs, list) and all(isinstance(o, dict) for o in objs), 'Manifest objects must be a list')
    objects = {o['object_id']: dict(o) for o in objs}
    _require(len(objects) == len(objs), 'Duplicate object IDs')
    owners = {}
    current = _meshes(stage)
    for obj in objects.values():
        _require(obj.get('mesh_paths'), 'Object must identify its meshes')
        for path in obj['mesh_paths']:
            _require(path in current and path not in owners, 'Unknown or multiply assigned mesh: ' + path)
            _require(Sdf.Path(path).HasPrefix(Sdf.Path(obj['prim_path'])), 'Mesh is outside its object root')
            owners[path] = obj['object_id']
    _require(set(owners) == set(current), 'Manifest must cover every mesh exactly once')
    # Maintain exact counts for affected meshes. Re-scanning millions of faces
    # twice per action makes explicit large-scene cleanup needlessly quadratic.
    counts_by_path = {path: int(np.maximum(np.asarray(mesh.GetFaceVertexCountsAttr().Get(), np.int64)-2, 0).sum())
                      for path, mesh in current.items()}
    total_triangles = sum(counts_by_path.values())
    worker, records, coincident, textured = None, [], None, None
    try:
        for ordinal, action in enumerate(plan['actions']):
            kind = action.get('action')
            parameters = action.get('parameters', {})
            _require(isinstance(parameters, dict), 'Action parameters must be an object')
            _require(isinstance(action.get('reason'), str) and action['reason'].strip(), 'Every action needs a reason')
            if kind in ('keep', 'request_review'):
                records.append({'action': kind, 'object_id': action.get('object_id'), 'reason': action['reason']})
                continue
            before = total_triangles
            obj, paths = None, None
            if kind != 'strip_text_material':
                obj = objects.get(action.get('object_id'))
                _require(obj is not None, 'Unknown or previously removed object')
                paths = list(obj['mesh_paths'])
                _require(all(stage.GetPrimAtPath(p) for p in paths), 'Object geometry no longer matches its manifest')
                if obj.get('role') in (None, '', 'unknown'):
                    _require(parameters.get('confirmed') is True, 'Unknown-role edits require confirmed=true')
            if kind in DELETIONS:
                _require(not _is_protected(obj), 'Protected object cannot be deleted: ' + obj['object_id'])
                if kind != 'remove_object':
                    _require(parameters.get('confirmed') is True, kind + ' requires confirmed=true')
                selected = parameters.get('mesh_paths', paths)
                _require(isinstance(selected, list) and selected and len(selected) == len(set(selected)) and set(selected) <= set(paths), 'Deletion must reference unique meshes within the object')
                if kind == 'remove_text_geometry':
                    _require(set(selected) == set(paths), 'Text deletion must target a complete isolated text object')
                for path in selected:
                    stage.RemovePrim(path)
                retained = [p for p in paths if p not in selected]
                if retained:
                    obj['mesh_paths'] = retained
                else:
                    del objects[obj['object_id']]
                result = {'removed_mesh_paths': selected, 'retained_mesh_paths': retained}
            elif kind == 'strip_text_material':
                _require(parameters.get('confirmed') is True, 'Text material removal requires confirmed=true')
                result = _strip_material(stage, action.get('material_path', ''), parameters)
                textured = None
            elif kind == 'repair_coplanar_region':
                # An explicit floor repair may reshape structural surfaces, but
                # must not cut a task object, desk support, landmark or obstacle.
                _require(not _is_protected(obj) or obj.get('role') in {'structure', 'structural', 'navigation_structure'},
                         'Protected non-structural object cannot be clipped: ' + obj['object_id'])
                ids = parameters.get('occluder_object_ids')
                _require(isinstance(ids, list) and ids and obj['object_id'] not in ids, 'Repair needs distinct occluder_object_ids')
                _require(all(i in objects for i in ids), 'Unknown occluder object')
                occluders = [UsdGeom.Mesh(stage.GetPrimAtPath(p)) for i in ids for p in objects[i]['mesh_paths']]
                result = {'meshes': [_clip_mesh(UsdGeom.Mesh(stage.GetPrimAtPath(p)), occluders, parameters) for p in paths]}
            elif kind == 'replace_proxy':
                _require(not _is_protected(obj), 'Protected object cannot become a box proxy')
                result = _proxy(stage, obj, paths, parameters)
                obj['mesh_paths'] = result['mesh_paths']
            elif kind == 'simplify_mesh':
                _require(not _is_protected(obj), 'Protected object cannot be simplified in the first implementation')
                if worker is None:
                    from ._meshopt import Worker
                    worker = Worker()
                if coincident is None:
                    coincident = _coincident_meshes(stage)
                if textured is None:
                    textured = _textured_materials(stage)
                result = _simplify(stage, paths, parameters, worker, coincident, textured)
            else:
                raise ValueError('Unsupported action: ' + str(kind))
            if paths is not None:
                affected = set(paths) | set(obj.get('mesh_paths', []))
                for path in affected:
                    total_triangles -= counts_by_path.pop(path, 0)
                    prim = stage.GetPrimAtPath(path)
                    if prim and prim.IsA(UsdGeom.Mesh):
                        count = int(np.maximum(np.asarray(UsdGeom.Mesh(prim).GetFaceVertexCountsAttr().Get(), np.int64)-2, 0).sum())
                        counts_by_path[path] = count
                        total_triangles += count
            records.append({'ordinal': ordinal, 'action': kind, 'object_id': action.get('object_id'),
                            'reason': action['reason'], 'before_triangles': before,
                            'after_triangles': total_triangles, **result})
        pruned = _prune_unused_materials(stage)
        output.parent.mkdir(parents=True, exist_ok=True)
        _rebase_assets(stage, source, output)
        validation = _validate_stage(stage)
        _require(validation['triangles'] == total_triangles, 'Incremental triangle counts differ from final geometry')
        fd, tmp_name = tempfile.mkstemp(prefix='.geometry-', suffix='.usdc', dir=output.parent)
        os.close(fd)
        temporary = Path(tmp_name)
        try:
            _require(stage.GetRootLayer().Export(str(temporary)), 'USD export failed')
            reopened = Usd.Stage.Open(str(temporary))
            _require(_validate_stage(reopened) == validation, 'USD round-trip geometry counts changed')
            del reopened
            _require(_sha(source) == digest, 'Source changed during execution')
            _require(not output.exists(), 'Output was created by another process during execution')
            os.replace(temporary, output)
        finally:
            if temporary.exists():
                temporary.unlink()
        result = {'status': 'passed', 'source_sha256': digest, 'output_sha256': _sha(output),
                  'before': baseline, 'after': validation, 'actions': records,
                  'removed_unused_materials': pruned, 'objects': list(objects.values()),
                  'excluded_hidden_mesh_paths': excluded_hidden,
                  'validation_scope': 'geometry structure and edit scope; navigation/physics not executed'}
        return result
    finally:
        if worker:
            worker.close()


prune_unused_materials = _prune_unused_materials
