"""Read-only, bounded geometric evidence for coplanarity and roof review.

Candidates are not semantic findings: overlap may be a road marking or a legal
material layer; a high horizontal surface may be an upper storey's floor.
"""
from __future__ import annotations

import math
import hashlib
import heapq
from pathlib import Path

import numpy as np
import shapely
from pxr import Usd, UsdGeom

MAX_PLANAR_MESHES = 128
MAX_MESH_VERTICES = 500_000
MAX_MESH_TRIANGLES = 50_000
PLANAR_TOLERANCE_M = 0.0001
COPLANAR_DISTANCE_M = 0.001
COPLANAR_ANGLE_DEG = 0.1
MIN_OVERLAP_M2 = 0.0001


def _plain_polygon(candidate, frame):
    points = candidate['points']
    projected = np.column_stack(((points-frame['origin']) @ frame['u'],
                                 (points-frame['origin']) @ frame['v']))
    triangles = projected[candidate['indices']]
    polygons = shapely.polygons(triangles)
    polygons = polygons[shapely.area(polygons) > 1e-12]
    return shapely.union_all(polygons)


def _planes(stage, paths, coverage):
    result = []
    for path, owner in sorted(paths.items()):
        prim = stage.GetPrimAtPath(path)
        if not prim or not prim.IsA(UsdGeom.Mesh):
            coverage['skipped'].append({'mesh_path': path, 'reason': 'missing_or_non_mesh'})
            continue
        if UsdGeom.Imageable(prim).ComputeVisibility() == UsdGeom.Tokens.invisible:
            coverage['hidden_meshes_skipped'] += 1
            continue
        mesh = UsdGeom.Mesh(prim)
        points = np.asarray(mesh.GetPointsAttr().Get(), np.float64)
        counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), np.int64)
        flat = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), np.int64)
        if len(points) > MAX_MESH_VERTICES or len(counts) > MAX_MESH_TRIANGLES:
            coverage['skipped'].append({'mesh_path': path, 'reason': 'per_mesh_budget',
                                        'vertices': len(points), 'faces': len(counts)})
            continue
        if (points.ndim != 2 or points.shape[1] != 3 or not len(counts)
                or not np.all(counts == 3) or len(flat) != len(counts)*3
                or not len(flat) or flat.min() < 0 or flat.max() >= len(points)
                or not np.isfinite(points).all()):
            coverage['skipped'].append({'mesh_path': path, 'reason': 'requires_valid_explicit_triangles'})
            continue
        matrix = np.asarray(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default()))
        world = (np.c_[points, np.ones(len(points))] @ matrix)[:, :3]
        indices = flat.reshape(-1, 3)
        tri = world[indices]
        crosses = np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0])
        lengths = np.linalg.norm(crosses, axis=1)
        valid = lengths > 1e-12
        if not valid.any():
            coverage['skipped'].append({'mesh_path': path, 'reason': 'no_nondegenerate_triangles'})
            continue
        first = int(np.flatnonzero(valid)[0])
        normal = crosses[first] / lengths[first]
        origin = tri[first, 0]
        residual = float(np.max(np.abs((world[indices[valid].ravel()]-origin) @ normal)))
        coverage['plane_tests'] += 1
        if residual > PLANAR_TOLERANCE_M:
            coverage['nonplanar_meshes'] += 1
            continue
        u = tri[first, 1]-origin
        u /= np.linalg.norm(u)
        v = np.cross(normal, u)
        source_ids = prim.GetAttribute('su:sourceFaceIds')
        source_ids = set(source_ids.Get() or []) if source_ids else set()
        side = prim.GetAttribute('su:side')
        side = side.Get() if side else None
        candidate = {'mesh_path': path, 'object_id': owner['object_id'],
                       'name': owner.get('name', ''), 'points': world,
                       'indices': indices[valid], 'origin': origin, 'normal': normal,
                       'u': u, 'v': v, 'minimum': world.min(0), 'maximum': world.max(0),
                       'plane_residual_m': residual, 'triangle_area_m2': float(lengths[valid].sum()/2),
                       'source_ids': source_ids, 'side': side}
        coverage['planar_meshes_found'] += 1
        item = (candidate['triangle_area_m2'], path, candidate)
        if len(result) < MAX_PLANAR_MESHES:
            heapq.heappush(result, item)
        elif item[:2] > result[0][:2]:
            heapq.heapreplace(result, item)
    return [item[2] for item in result]


def _same_object_sides(a, b, poly_a, poly_b):
    if a['object_id'] != b['object_id'] or float(a['normal'] @ b['normal']) > -.999:
        return False
    # Shared face provenance is strongest. For authored USD lacking provenance,
    # an exact opposite-winding counterpart is treated as a legal side pair.
    equivalent = poly_a.symmetric_difference(poly_b).area <= max(1e-8, poly_a.area*1e-8)
    explicit_pair = {a['side'], b['side']} == {'front', 'back'}
    provenance_pair = bool(a['source_ids']) and a['source_ids'] == b['source_ids']
    return equivalent and (explicit_pair or provenance_pair or a['side'] is None and b['side'] is None)


def diagnose_scene(source: str | Path, manifest: dict) -> dict:
    """Find bounded planar overlaps and geometric roof candidates, without edits.

    Only meshes represented in the supplied manifest are reviewed. Large meshes,
    non-triangle geometry and candidates outside the top-area budget are reported
    as coverage gaps. No absence-of-problems guarantee follows from an empty list.
    """
    source = Path(source).resolve()
    with source.open('rb') as stream:
        source_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
    if manifest.get('source_sha256') and manifest['source_sha256'] != source_hash:
        raise ValueError('Diagnostic manifest does not match the source USD')
    stage = Usd.Stage.Open(str(source))
    if not stage:
        raise ValueError('Cannot open USD for diagnostics')
    if UsdGeom.GetStageMetersPerUnit(stage) != 1 or UsdGeom.GetStageUpAxis(stage) != 'Z':
        raise ValueError('Diagnostics require metres and Z-up')
    paths = {}
    for obj in manifest.get('objects', []):
        for path in obj.get('mesh_paths', []):
            if path in paths:
                raise ValueError('Diagnostic manifest assigns a mesh more than once')
            paths[path] = obj
    visible_paths = {str(p.GetPath()) for p in stage.Traverse() if p.IsA(UsdGeom.Mesh)
                     and UsdGeom.Imageable(p).ComputeVisibility() != UsdGeom.Tokens.invisible}
    coverage = {'manifest_meshes': len(paths), 'visible_scene_meshes': len(visible_paths),
                'manifest_covers_visible_scene': set(paths) >= visible_paths,
                'plane_tests': 0, 'nonplanar_meshes': 0, 'planar_meshes_found': 0,
                'hidden_meshes_skipped': 0, 'skipped': []}
    planar = _planes(stage, paths, coverage)
    planar.sort(key=lambda item: (-item['triangle_area_m2'], item['mesh_path']))
    selected = planar[:MAX_PLANAR_MESHES]
    coverage.update(selected_planar_meshes=len(selected),
                    area_ranked_meshes_omitted=max(0, coverage['planar_meshes_found']-len(selected)),
                    pair_bbox_candidates=0, pair_plane_candidates=0, pair_intersections=0,
                    legal_side_pairs_excluded=0,
                    truncated=bool(coverage['skipped'] or coverage['planar_meshes_found'] > MAX_PLANAR_MESHES
                                   or not coverage['manifest_covers_visible_scene']))
    for candidate in selected:
        candidate['polygon'] = _plain_polygon(candidate, candidate)
    overlaps, excluded = [], []
    # A sweep along X avoids an all-scene quadratic pass. The bounded selected
    # set is further filtered in Y/Z, normal angle, and distance before clipping.
    ordered = sorted(selected, key=lambda item: item['minimum'][0])
    for i, a in enumerate(ordered):
        for b in ordered[i+1:]:
            if b['minimum'][0] > a['maximum'][0] + COPLANAR_DISTANCE_M:
                break
            if (np.any(a['maximum'] + COPLANAR_DISTANCE_M < b['minimum'])
                    or np.any(b['maximum'] + COPLANAR_DISTANCE_M < a['minimum'])):
                continue
            coverage['pair_bbox_candidates'] += 1
            cosine = float(np.clip(abs(a['normal'] @ b['normal']), 0, 1))
            angle = math.degrees(math.acos(cosine))
            if angle > COPLANAR_ANGLE_DEG:
                continue
            distance = max(float(np.max(np.abs((b['points']-a['origin']) @ a['normal']))),
                           float(np.max(np.abs((a['points']-b['origin']) @ b['normal']))))
            if distance > COPLANAR_DISTANCE_M:
                continue
            coverage['pair_plane_candidates'] += 1
            poly_a, poly_b = a['polygon'], _plain_polygon(b, a)
            if _same_object_sides(a, b, poly_a, poly_b):
                coverage['legal_side_pairs_excluded'] += 1
                excluded.append({'mesh_paths': [a['mesh_path'], b['mesh_path']],
                                 'object_id': a['object_id'], 'reason': 'same_object_opposite_face_pair'})
                continue
            overlap = poly_a.intersection(poly_b)
            coverage['pair_intersections'] += 1
            if overlap.area <= MIN_OVERLAP_M2:
                continue
            names = (a['name'] + ' ' + b['name']).lower()
            marking_hint = any(word in names for word in ('marking', 'decal', 'stripe', '标线', '车位线', '贴花'))
            overlaps.append({'source_object_id': a['object_id'], 'target_object_id': b['object_id'],
                             'source_mesh_path': a['mesh_path'], 'target_mesh_path': b['mesh_path'],
                             'overlap_area_m2': float(overlap.area),
                             'source_coverage_fraction': float(overlap.area/max(poly_a.area, 1e-15)),
                             'target_coverage_fraction': float(overlap.area/max(poly_b.area, 1e-15)),
                             'plane_distance_max_m': distance, 'normal_angle_deg': angle,
                             'plane_normal_world': a['normal'].tolist(),
                             'marking_name_hint': marking_hint,
                             'decision': 'review_only',
                             'reason': 'Geometric overlap; establish surface roles and material priority before repair.'})
    roof_candidates = []
    bounds = [o.get('world_aabb') for o in manifest.get('objects', []) if o.get('world_aabb')]
    if bounds:
        scene_min = np.min([b['min'] for b in bounds], axis=0)
        scene_max = np.max([b['max'] for b in bounds], axis=0)
    elif selected:
        scene_min = np.min([a['minimum'] for a in selected], axis=0)
        scene_max = np.max([a['maximum'] for a in selected], axis=0)
    else:
        scene_min = scene_max = np.zeros(3)
    height = float(scene_max[2]-scene_min[2])
    footprint = float(np.prod((scene_max-scene_min)[:2]))
    for candidate in selected:
        horizontal_angle = math.degrees(math.acos(float(np.clip(abs(candidate['normal'][2]), 0, 1))))
        high_fraction = float((candidate['origin'][2]-scene_min[2])/height) if height > .1 else None
        area = float(candidate['polygon'].area)
        if (height > .1 and horizontal_angle <= 15 and high_fraction >= .75
                and area >= max(1.0, footprint*.05)):
            roof_candidates.append({'object_id': candidate['object_id'], 'mesh_path': candidate['mesh_path'],
                                    'area_m2': area, 'horizontal_angle_deg': horizontal_angle,
                                    'relative_scene_height': high_fraction,
                                    'evidence': ['large approximately horizontal surface', 'within the upper quarter of scene height'],
                                    'decision': 'review_only',
                                    'limitations': ['Could be an upper-storey floor or walkable roof.',
                                                    'No room coverage, storey topology or task role has been established.']})
    return {'schema_version': 1, 'source_sha256': source_hash,
            'status': 'candidates_only', 'coverage': coverage,
            'tolerances': {'planar_m': PLANAR_TOLERANCE_M, 'coplanar_distance_m': COPLANAR_DISTANCE_M,
                           'coplanar_angle_deg': COPLANAR_ANGLE_DEG, 'minimum_overlap_m2': MIN_OVERLAP_M2,
                           'maximum_selected_planar_meshes': MAX_PLANAR_MESHES,
                           'maximum_vertices_per_mesh': MAX_MESH_VERTICES,
                           'maximum_triangles_per_mesh': MAX_MESH_TRIANGLES},
            'coplanar_overlaps': sorted(overlaps, key=lambda item: -item['overlap_area_m2']),
            'excluded_side_pairs': excluded, 'roof_candidates': roof_candidates,
            'limits': ['Diagnostics never delete, move, flatten or thicken geometry.',
                       'Markings, material layers and floor priority require semantic review.',
                       'Nonplanar meshes can contain planar regions; those regions are not split in this diagnostic.',
                       'Roof entries are geometric candidates, not confirmed removable covers.']}
