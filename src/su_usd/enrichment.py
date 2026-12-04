"""Evidence-driven scene additions; no inferred support surfaces or task claims.

Call ``enrich_stage(stage, objects, config)`` before the final inspection and
packaging. The caller saves the USD and writes ``report`` as scene_additions.json.
All measurements are metres, world coordinates, Z up. This module verifies
geometric installation/support, not readability, reachability or simulation.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import re

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdPhysics, UsdShade, Vt
from shapely.geometry import Polygon, box
from shapely import union_all

from .common import identifier


def _vector(value, name, size=3):
    result = np.asarray(value, dtype=float)
    if result.shape != (size,) or not np.isfinite(result).all():
        raise ValueError(f'{name} must contain {size} finite numbers')
    return result


def _positive(value, name):
    value = float(value)
    if not np.isfinite(value) or value <= 0:
        raise ValueError(f'{name} must be positive')
    return value


def world_triangles(stage, path):
    """Read actual mesh triangles, including the complete parent transform."""
    prim = stage.GetPrimAtPath(path)
    if not prim or not prim.IsA(UsdGeom.Mesh):
        raise ValueError(f'Expected an existing support/mount mesh: {path}')
    if UsdGeom.Imageable(prim).ComputeVisibility() == UsdGeom.Tokens.invisible:
        raise ValueError('Support/mount mesh is invisible')
    mesh = UsdGeom.Mesh(prim)
    points = np.asarray(mesh.GetPointsAttr().Get(), dtype=float)
    matrix = np.asarray(UsdGeom.XformCache().GetLocalToWorldTransform(prim))
    points = points @ matrix[:3, :3] + matrix[3, :3]
    counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), dtype=int)
    indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), dtype=int)
    if np.any(counts < 3) or counts.sum() != len(indices) or np.any(indices < 0) or np.any(indices >= len(points)):
        raise ValueError('Mount/support mesh has invalid topology')
    if np.any(counts != 3):
        raise ValueError('Triangulate source geometry before exact mount/support checks')
    triangles, start = [], 0
    for count in counts:
        face = indices[start:start + count]
        triangles.extend((face[0], face[j], face[j + 1]) for j in range(1, count - 1))
        start += count
    result = points[np.asarray(triangles, dtype=int)]
    if not np.isfinite(result).all():
        raise ValueError('Mount/support mesh has nonfinite coordinates')
    return result


def _frame(normal, up):
    normal = _vector(normal, 'normal')
    normal /= _positive(np.linalg.norm(normal), 'normal length')
    up = _vector(up, 'up')
    up = up - normal * np.dot(normal, up)
    up /= _positive(np.linalg.norm(up), 'orthogonal up length')
    right = np.cross(up, normal)
    return right, up, normal


def _covered(triangles, center, right, up, normal, width, height, tolerance=.0001):
    relative = triangles - center
    on_plane = np.max(np.abs(relative @ normal), axis=1) <= tolerance
    polygons = [Polygon(np.stack((t @ right, t @ up), axis=1)) for t in relative[on_plane]]
    polygons = [p for p in polygons if p.area > 1e-12 and p.is_valid]
    if not polygons:
        return False
    # Independent dot products can place a shared projected edge a few ulps
    # apart. GEOS floating overlay may then report one entire adjacent triangle
    # as overlapping and discard half a real support plate. A picometre overlay
    # grid stabilizes topology without changing the 0.1 mm support tolerance or
    # the source mesh. Genuine holes remain holes.
    region = union_all(polygons, grid_size=1e-12)
    rectangle = box(-width / 2, -height / 2, width / 2, height / 2)
    return region.buffer(tolerance).covers(rectangle)


def _tri_box_overlap(triangles, low, high, tolerance=1e-5):
    """Triangle/AABB separating-axis test; contact is not interior overlap."""
    center, radius = (low + high) / 2, (high - low) / 2 - tolerance
    if np.any(radius <= 0):
        return False
    candidates = triangles[(triangles.max(1) > low + tolerance).all(1) &
                           (triangles.min(1) < high - tolerance).all(1)]
    for tri in candidates - center:
        edges = np.roll(tri, -1, axis=0) - tri
        axes = [*np.eye(3), np.cross(edges[0], edges[1]),
                *(np.cross(e, axis) for e in edges for axis in np.eye(3))]
        overlaps = True
        for axis in axes:
            if np.linalg.norm(axis) < 1e-12:
                continue
            projection, limit = tri @ axis, np.dot(radius, np.abs(axis))
            if projection.min() >= limit or projection.max() <= -limit:
                overlaps = False
                break
        if overlaps:
            return True
    return False


def _box_mesh(stage, path, center, dimensions, basis=None):
    center, dimensions = np.asarray(center), np.asarray(dimensions)
    basis = np.eye(3) if basis is None else np.asarray(basis)
    vertices = np.array([[-1,-1,-1],[1,-1,-1],[1,1,-1],[-1,1,-1],
                         [-1,-1,1],[1,-1,1],[1,1,1],[-1,1,1]], float)
    vertices = (vertices * dimensions / 2) @ basis + center
    parent = stage.GetPrimAtPath(Sdf.Path(path).GetParentPath())
    if parent:
        inverse = np.asarray(UsdGeom.XformCache().GetLocalToWorldTransform(parent).GetInverse())
        vertices = vertices @ inverse[:3, :3] + inverse[3, :3]
    faces = [(0,2,1),(0,3,2),(4,5,6),(4,6,7),(0,1,5),(0,5,4),
             (1,2,6),(1,6,5),(2,3,7),(2,7,6),(3,0,4),(3,4,7)]
    mesh = UsdGeom.Mesh.Define(stage, path)
    mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(vertices.astype(np.float32)))
    mesh.CreateFaceVertexCountsAttr([3] * 12)
    mesh.CreateFaceVertexIndicesAttr([i for f in faces for i in f])
    mesh.CreateSubdivisionSchemeAttr('none')
    mesh.CreateExtentAttr([Gf.Vec3f(*vertices.min(0)), Gf.Vec3f(*vertices.max(0))])
    return mesh


def _material(stage, path, color):
    mat = UsdShade.Material.Define(stage, path)
    shader = UsdShade.Shader.Define(stage, path + '/Surface')
    shader.CreateIdAttr('UsdPreviewSurface')
    shader.CreateInput('diffuseColor', Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(*color))
    shader.CreateInput('roughness', Sdf.ValueTypeNames.Float).Set(.7)
    mat.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), 'surface')
    return mat


def _bind(mesh, material):
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)


_DIGITS = {'0': 'abcdef', '1': 'bc', '2': 'abdeg', '3': 'abcdg', '4': 'bcfg',
           '5': 'acdfg', '6': 'acdefg', '7': 'abc', '8': 'abcdefg', '9': 'abcdfg'}


def _plate(stage, path, code, center, basis, size, pale, dark):
    """Embossed seven-segment digits; all writing is intentional identity data."""
    right, up, normal = basis
    width, height = size
    thickness = min(.003, height * .03)
    paths = []
    UsdGeom.Xform.Define(stage, path)
    plate = _box_mesh(stage, path + '/Plate', center + normal * thickness / 2,
                      [width, height, thickness], basis)
    _bind(plate, pale)
    paths.append(str(plate.GetPath()))
    digit_width = min(width * .8 / len(code), height * .44)
    digit_height = min(height * .72, digit_width * 1.8)
    stroke = min(digit_width, digit_height) * .12
    layout = {'a': (0, .5, True), 'b': (.5, .25, False), 'c': (.5, -.25, False),
              'd': (0, -.5, True), 'e': (-.5, -.25, False), 'f': (-.5, .25, False), 'g': (0, 0, True)}
    for index, digit in enumerate(code):
        offset = (index - (len(code) - 1) / 2) * digit_width * 1.14
        for segment in _DIGITS[digit]:
            x, y, horizontal = layout[segment]
            position = center + right * (offset + x * (digit_width - stroke)) + up * y * (digit_height - stroke)
            position += normal * (thickness + thickness / 4)
            dim = [digit_width - stroke, stroke, thickness / 2] if horizontal else [stroke, digit_height / 2 - stroke, thickness / 2]
            part = _box_mesh(stage, path + f'/Digit{index}_{segment}', position, dim, basis)
            _bind(part, dark)
            paths.append(str(part.GetPath()))
    return paths


def enrich_stage(stage, objects, config):
    """Apply reviewed additions, returning updated object records and a report.

    ``labels`` entries: object_id, code (digits), size [width,height],
    template_id, evidence, mount {mesh_path,center,normal,up}.
    ``numbering_categories`` explicitly selects reviewed categories; every
    member of a selected category with at least 2 objects must have a label.
    ``numbering_min_instances`` may explicitly retain an older threshold.
    ``props`` entries: object_id, category, name, description, center_xy,
    dimensions, support_mesh_path, support_z, mass_kg, mass_source, evidence.
    Props are deliberately box-shaped accessories; descriptions must match.
    ``lighting`` is bool; ``camera`` contains eye/target and optional focal_mm.
    No output is saved, and no target-simulator validation is implied.
    """
    if UsdGeom.GetStageMetersPerUnit(stage) != 1 or UsdGeom.GetStageUpAxis(stage) != 'Z':
        raise ValueError('Enrichment requires metres and Z up')
    root = stage.GetDefaultPrim()
    if not root:
        raise ValueError('Stage requires a default prim')
    base = str(root.GetPath()) + '/Additions'
    if stage.GetPrimAtPath(base):
        raise ValueError('Scene additions already exist; use the clean pre-enrichment stage')
    objects = deepcopy(objects)
    by_id = {o['object_id']: o for o in objects}
    if len(by_id) != len(objects):
        raise ValueError('Object IDs must be unique')
    labels, props = config.get('labels', []), config.get('props', [])
    plaques = config.get('room_plaques', [])
    categories = set(config.get('numbering_categories', []))
    if categories & {'unknown', ''}:
        raise ValueError('Unknown source categories cannot be numbered')
    counts = Counter(o['category'] for o in objects)
    threshold = config.get('numbering_min_instances', 2)
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 2:
        raise ValueError('Numbering minimum instance count must be an integer of at least two')
    expected = {o['object_id'] for o in objects if o['category'] in categories and counts[o['category']] >= threshold}
    if {x['object_id'] for x in labels} != expected or len(labels) != len(expected):
        raise ValueError(f'Numbering must cover every object in selected categories with at least {threshold} instances; singleton categories stay unnumbered')
    codes = [str(x['code']) for x in [*labels, *plaques]]
    if len(set(codes)) != len(codes) or any(not re.fullmatch(r'[0-9]{1,8}', c) for c in codes):
        raise ValueError('Codes must be unique, one to eight digits')
    cache = {}
    def triangles(path):
        if path not in cache:
            cache[path] = world_triangles(stage, path)
        return cache[path]
    prepared_labels, templates = [], {}
    for label in labels:
        obj, mount = by_id[label['object_id']], label['mount']
        if mount['mesh_path'] not in obj['mesh_paths']:
            raise ValueError('An object number must attach to that actual object')
        if not label.get('evidence') or not label.get('template_id'):
            raise ValueError('A number requires installation evidence and a shared template ID')
        center = _vector(mount['center'], 'mount center')
        basis = _frame(mount['normal'], mount['up'])
        size = _vector(label['size'], 'label size', 2)
        if np.any(size <= 0):
            raise ValueError('Label size must be positive')
        template = str(label['template_id'])
        if template in templates and not np.allclose(templates[template], size, atol=1e-8, rtol=0):
            raise ValueError('The same numbering template must use the same plate dimensions')
        templates[template] = size
        if not _covered(triangles(mount['mesh_path']), center, *basis, *size):
            raise ValueError(f'Number plate is not fully supported by the real mount surface: {label["object_id"]}')
        path = obj['prim_path'] + '/IdentityLabel'
        if stage.GetPrimAtPath(path):
            raise ValueError('An identity label already exists')
        prepared_labels.append((label, center, basis, size, path))
    prepared_plaques, plaque_ids = [], set()
    for plaque in plaques:
        key = identifier(plaque['object_id'], 'plaque object_id')
        if key in by_id or key in plaque_ids:
            raise ValueError('Room plaque IDs must be unique')
        plaque_ids.add(key)
        if plaque.get('room_id') not in config.get('room_ids', []) or not plaque.get('entrance_id'):
            raise ValueError('Room plaques require an existing room ID and a separately reviewed entrance ID')
        if not plaque.get('evidence') or not plaque.get('template_id'):
            raise ValueError('Room plaques require installation evidence and a template ID')
        mount = plaque['mount']
        center, basis = _vector(mount['center'], 'mount center'), _frame(mount['normal'], mount['up'])
        size = _vector(plaque['size'], 'plaque size', 2)
        if np.any(size <= 0) or not _covered(triangles(mount['mesh_path']), center, *basis, *size):
            raise ValueError('Room plaque is not fully supported by its real mount surface')
        template = str(plaque['template_id'])
        if template in templates and not np.allclose(templates[template], size, atol=1e-8, rtol=0):
            raise ValueError('The same numbering template must use the same plate dimensions')
        templates[template] = size
        prepared_plaques.append((plaque, center, basis, size, base + '/RoomPlaques/' + key))
    prop_counts = Counter(p['category'] for p in props)
    if any(n != 2 for n in prop_counts.values()):
        raise ValueError('New movable props must be supplied in pairs per category')
    prepared_props, new_ids = [], set()
    all_meshes = [str(p.GetPath()) for p in stage.Traverse() if p.IsA(UsdGeom.Mesh)
                  and UsdGeom.Imageable(p).ComputeVisibility() != UsdGeom.Tokens.invisible]
    bound_cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ['default', 'render'])
    bounds = {}
    if props:
        for path in all_meshes:
            bound = bound_cache.ComputeWorldBound(stage.GetPrimAtPath(path)).ComputeAlignedRange()
            bounds[path] = np.asarray(bound.GetMin()), np.asarray(bound.GetMax())
    for prop in props:
        key = identifier(prop['object_id'], 'prop object_id')
        if key in by_id or key in new_ids or key in plaque_ids:
            raise ValueError('New prop IDs must be unique')
        new_ids.add(key)
        dims = _vector(prop['dimensions'], 'prop dimensions')
        if np.any(dims <= 0) or np.any(dims > 1.0):
            raise ValueError('New box accessories must have dimensions between 0 and 1 metre')
        xy = _vector(prop['center_xy'], 'prop center_xy', 2)
        center = np.array([*xy, float(prop['support_z'])])
        if not np.isfinite(center).all():
            raise ValueError('Support height must be finite')
        mass = _positive(prop['mass_kg'], 'mass_kg')
        if not prop.get('evidence') or not prop.get('mass_source') or not prop.get('description'):
            raise ValueError('Props require support evidence, description and mass-setting source')
        color = _vector(prop.get('color', [.3,.5,.7]), 'color')
        if np.any(color < 0) or np.any(color > 1):
            raise ValueError('Prop color components must be between 0 and 1')
        if not _covered(triangles(prop['support_mesh_path']), center, *np.eye(3), dims[0], dims[1]):
            raise ValueError(f'Prop footprint is not covered by its actual horizontal support: {key}')
        low, high = center - [dims[0]/2, dims[1]/2, 0], center + [dims[0]/2, dims[1]/2, dims[2]]
        for other in prepared_props:
            if np.all(high > other[3]) and np.all(low < other[4]):
                raise ValueError('New movable props overlap')
        for path in all_meshes:
            mesh_low, mesh_high = bounds[path]
            if np.any(mesh_high <= low + 1e-5) or np.any(mesh_low >= high - 1e-5):
                continue
            if _tri_box_overlap(triangles(path), low, high):
                raise ValueError(f'New prop intersects existing geometry: {key} / {path}')
        prepared_props.append((prop, dims, mass, low, high))
    camera = config.get('camera')
    if camera:
        eye, target = _vector(camera['eye'], 'camera eye'), _vector(camera['target'], 'camera target')
        direction = target - eye
        if np.linalg.norm(direction) < 1e-6:
            raise ValueError('Camera eye and target must differ')
        up = _vector(camera.get('up', [0, 0, 1]), 'camera up')
        if np.linalg.norm(np.cross(direction, up)) < 1e-6:
            raise ValueError('Camera up must not be parallel to viewing direction')
        focal = _positive(camera.get('focal_mm', 35), 'focal_mm')
    # All user configurations are validated before changing the caller's stage.
    UsdGeom.Xform.Define(stage, base)
    # Explicit parent containers preserve the hierarchy in USD consumers.
    if plaques:
        UsdGeom.Xform.Define(stage, base + '/RoomPlaques')
    if props:
        UsdGeom.Xform.Define(stage, base + '/Props')
    if config.get('lighting'):
        UsdGeom.Xform.Define(stage, base + '/Lighting')
    report = {'schema_version': 1, 'labels': [], 'room_plaques': [], 'props': [], 'lights': [], 'camera': None,
              'numbering_categories': sorted(categories), 'validation': {
                  'mount_and_support_geometry': 'passed' if labels or plaques or props else 'not_applicable',
                  'prop_overlap_against_mesh_surfaces': 'passed' if props else 'not_applicable',
                  'label_overlap_against_adjacent_geometry': 'not_run',
                  'relative_installation_template_consistency': 'caller_review_required',
                  'visual_readability': 'not_run', 'reachable_views': 'not_run',
                  'target_simulator_contact': 'not_run', 'navigation_and_manipulation': 'not_run'}}
    pale, dark = _material(stage, base + '/Materials/Plate', [.95,.95,.91]), _material(stage, base + '/Materials/Ink', [.025,.025,.025])
    from .label_style import create_object_label, STYLE_DESCRIPTION
    for label, center, basis, size, path in prepared_labels:
        obj = by_id[label['object_id']]
        meshes = create_object_label(stage, path, str(label['code']), center, basis, size)
        obj['mesh_paths'].extend(meshes)
        prim = stage.GetPrimAtPath(obj['prim_path'])
        prim.CreateAttribute('su_usd:publicCode', Sdf.ValueTypeNames.String, custom=True).Set(str(label['code']))
        report['labels'].append({**deepcopy(label), 'prim_path': path, 'mesh_paths': meshes,
                                 'purpose': 'intentional_identity_code', 'style': deepcopy(STYLE_DESCRIPTION),
                                 'readable': None, 'reachable': None})
    for plaque, center, basis, size, path in prepared_plaques:
        UsdGeom.Xform.Define(stage, path)
        meshes = _plate(stage, path, str(plaque['code']), center, basis, size, pale, dark)
        objects.append({'object_id': plaque['object_id'], 'name': 'Room identity plaque',
                        'category': 'room_plaque', 'role': 'landmark', 'protected': True,
                        'room_id': plaque['room_id'], 'prim_path': path, 'mesh_paths': meshes,
                        'description': 'An intentional numbered plaque identifies the associated room entrance.',
                        'identity_attributes': {'shape': 'rectangular', 'pattern': 'numbered'},
                        'aliases': [], 'referring_expressions': [], 'relations': []})
        report['room_plaques'].append({**deepcopy(plaque), 'prim_path': path, 'mesh_paths': meshes,
                                      'readable': None, 'entrance_reachable': None})
    for prop, dims, mass, low, high in prepared_props:
        path = base + '/Props/' + prop['object_id']
        group = UsdGeom.Xform.Define(stage, path).GetPrim()
        group.SetDisplayName(prop.get('name', prop['category']))
        color = _vector(prop.get('color', [.3,.5,.7]), 'color')
        mat = _material(stage, base + '/Materials/' + prop['object_id'], color)
        mesh = _box_mesh(stage, path + '/Mesh', (low + high)/2, dims)
        _bind(mesh, mat)
        UsdPhysics.RigidBodyAPI.Apply(group).CreateRigidBodyEnabledAttr(True)
        UsdPhysics.MassAPI.Apply(group).CreateMassAttr(mass)
        UsdPhysics.CollisionAPI.Apply(mesh.GetPrim()).CreateCollisionEnabledAttr(True)
        UsdPhysics.MeshCollisionAPI.Apply(mesh.GetPrim()).CreateApproximationAttr('convexHull')
        UsdPhysics.CollisionAPI.Apply(stage.GetPrimAtPath(prop['support_mesh_path'])).CreateCollisionEnabledAttr(True)
        obj = {'object_id': prop['object_id'], 'name': prop.get('name', prop['category']),
               'category': prop['category'], 'role': 'interaction', 'protected': True,
               'room_id': prop.get('room_id'), 'prim_path': path, 'mesh_paths': [str(mesh.GetPath())],
               'description': prop['description'],
               'identity_attributes': {}, 'aliases': [], 'referring_expressions': [], 'relations': []}
        objects.append(obj)
        if prop.get('appearance'):
            obj['appearance'] = prop['appearance']
        report['props'].append({**deepcopy(prop), 'prim_path': path, 'mass_kind': 'configured_not_measured',
                                'world_aabb': {'min': low.tolist(), 'max': high.tolist()}, 'contact_test': 'not_run'})
    if config.get('lighting'):
        dome = UsdLux.DomeLight.Define(stage, base + '/Lighting/Environment')
        # Modest unit-exposure starting illumination. Scene-specific final
        # renders still require review; this is not a calibrated lux claim.
        dome.CreateIntensityAttr(.6)
        dome.CreateColorAttr(Gf.Vec3f(1, 1, 1))
        sun = UsdLux.DistantLight.Define(stage, base + '/Lighting/Key')
        sun.CreateIntensityAttr(.625)
        sun.CreateAngleAttr(1.5)
        UsdGeom.Xformable(sun).AddRotateXYZOp().Set(Gf.Vec3f(25,-35,-25))
        report['lights'] = [str(dome.GetPath()), str(sun.GetPath())]
    if camera:
        cam = UsdGeom.Camera.Define(stage, base + '/InitialCamera')
        matrix = Gf.Matrix4d().SetLookAt(Gf.Vec3d(*eye), Gf.Vec3d(*target), Gf.Vec3d(*up)).GetInverse()
        UsdGeom.Xformable(cam).AddTransformOp().Set(matrix)
        cam.CreateFocalLengthAttr(focal)
        cam.CreateClippingRangeAttr(Gf.Vec2f(.03, 10000))
        stage.SetMetadata('customLayerData', {**stage.GetMetadata('customLayerData'), 'initial_camera': str(cam.GetPath())})
        report['camera'] = {'prim_path': str(cam.GetPath()), 'eye': eye.tolist(), 'target': target.tolist(), 'focal_mm': focal}
    report['counts'] = {'object_numbers': len(labels), 'room_plaques': len(plaques), 'movable_props': len(props),
                        'fixed_tables': 0, 'anti_roll_bases': 0, 'lights': len(report['lights']), 'cameras': int(bool(camera))}
    report['limitations'] = ['Geometric support and triangle-surface intersection checks do not prove closed-volume containment, physical contact stability, readability or reachability.',
                             'Articulated doors and ball supports require a separate reviewed geometry specification; no such objects are invented by this helper.']
    return {'objects': objects, 'report': report}
