"""Small, texture-free identity plates with licensed bold numeric outlines.

Only intentionally added object labels are restyled. Public codes, identity,
mounts and room plaques are preserved. Readability still needs new scene views.
"""
from copy import deepcopy
from functools import lru_cache
from importlib.resources import files
import json
import re

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom, Vt
from shapely import constrained_delaunay_triangles
from shapely.affinity import scale, translate
from shapely.geometry import Polygon

STYLE = 'dark_yellow_bold_v1'
STYLE_DESCRIPTION = {
    'id': STYLE, 'background': 'near_black', 'border': 'thin_yellow_rounded',
    'text': 'bold_white_sans_serif', 'font': 'Navigation Sans Bold Numeric',
    'representation': 'explicit_mesh_no_texture', 'code_content': 'unchanged',
    'glyph_mesh_prefix': 'Digit', 'outline_simplification_em': .003,
}


@lru_cache(maxsize=10)
def _glyph(code):
    data = json.loads(files('su_usd').joinpath('data/label_numeric_outlines.json').read_text(encoding='utf8'))
    geometry = Polygon()
    for loop in data['glyphs'][code]['contours']:
        geometry = geometry.symmetric_difference(Polygon(loop))
    return geometry, data['glyphs'][code]['advance']


def _rounded(width, height, radius, segments=3):
    points = []
    for x, y, angle in [(width/2-radius, height/2-radius, 0),
                        (-width/2+radius, height/2-radius, 90),
                        (-width/2+radius, -height/2+radius, 180),
                        (width/2-radius, -height/2+radius, 270)]:
        for a in np.linspace(angle, angle+90, segments+1):
            points.append((x+radius*np.cos(np.radians(a)), y+radius*np.sin(np.radians(a))))
    return Polygon(points)


def _triangles(shape, z):
    result = []
    for poly in constrained_delaunay_triangles(shape).geoms:
        xy = np.asarray(poly.exterior.coords)[:3]
        a, b = xy[1]-xy[0], xy[2]-xy[0]
        # Signed area keeps front faces pointing +Z without 2D np.cross.
        if a[0]*b[1] - a[1]*b[0] < 0:
            xy = xy[[0, 2, 1]]
        result.append(np.c_[xy, np.full(3, z)])
    return np.asarray(result)


def _solid(shape, thickness):
    top = _triangles(shape, thickness)
    bottom = top[:, [0, 2, 1]].copy(); bottom[:, :, 2] = 0
    side = []
    ring = np.asarray(shape.exterior.coords)[:-1]
    for a, b in zip(ring, np.roll(ring, -1, axis=0)):
        a0, b0 = [*a, 0], [*b, 0]
        a1, b1 = [*a, thickness], [*b, thickness]
        side.extend([[a0, b0, b1], [a0, b1, a1]])
    return np.concatenate([top, bottom, side])


@lru_cache(maxsize=8192)
def label_geometry(code, width, height):
    """Return plate-local triangle arrays; no installed font is needed."""
    if not re.fullmatch(r'[0-9]{1,8}', code):
        raise ValueError('Object label styling preserves one to eight existing digits')
    if not np.isfinite([width, height]).all() or min(width, height) <= 0:
        raise ValueError('Label size must be finite and positive')
    short = min(width, height)
    thickness = min(.003, height * .03)
    plate = _rounded(width, height, short * .09)
    outer = _rounded(width-short*.07, height-short*.07, short*.065)
    inner = _rounded(width-short*.115, height-short*.115, short*.043)
    result = {'Plate': _solid(plate, thickness),
              'Border': _triangles(outer.difference(inner), thickness*1.125)}
    glyphs = []; offset = 0
    for digit in code:
        shape, advance = _glyph(digit)
        glyphs.append(translate(shape, xoff=offset)); offset += advance
    bounds = np.array([shape.bounds for shape in glyphs])
    xmin, ymin = bounds[:, :2].min(0); xmax, ymax = bounds[:, 2:].max(0)
    factor = min(width*.81/(xmax-xmin), height*.63/(ymax-ymin))
    for index, shape in enumerate(glyphs):
        shape = translate(shape, xoff=-(xmin+xmax)/2, yoff=-(ymin+ymax)/2)
        shape = scale(shape, xfact=factor, yfact=factor, origin=(0, 0))
        result['Digit'+str(index)] = _triangles(shape, thickness*1.25)
    return result


def create_object_label(stage, path, code, center, basis, size):
    """Create one reviewed object label inside its existing footprint/depth."""
    from .enrichment import _material, _bind
    geometry = label_geometry(str(code), float(size[0]), float(size[1]))
    base = str(stage.GetDefaultPrim().GetPath())+'/Additions/Materials/ObjectLabelStyle'
    UsdGeom.Xform.Define(stage, base)
    materials = {
        'plate': _material(stage, base+'/Black', [.008, .012, .015]),
        'border': _material(stage, base+'/Yellow', [1., .78, .08]),
        'glyph': _material(stage, base+'/White', [.96, .97, .98]),
    }
    parent = UsdGeom.Xform.Define(stage, path).GetPrim()
    parent.CreateAttribute('su_usd:labelStyle', Sdf.ValueTypeNames.String, custom=True).Set(STYLE)
    inverse = np.asarray(UsdGeom.XformCache().GetLocalToWorldTransform(parent).GetInverse())
    paths = []
    for name, triangles in geometry.items():
        vertices = triangles.reshape(-1, 3) @ np.asarray(basis) + np.asarray(center)
        vertices = vertices @ inverse[:3, :3] + inverse[3, :3]
        tri = vertices.reshape(-1, 3, 3)
        normals = np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0])
        normals /= np.linalg.norm(normals, axis=1)[:, None]
        mesh = UsdGeom.Mesh.Define(stage, path+'/'+name)
        mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(vertices.astype(np.float32)))
        mesh.CreateFaceVertexCountsAttr([3]*len(tri))
        mesh.CreateFaceVertexIndicesAttr(np.arange(len(vertices)).tolist())
        mesh.CreateNormalsAttr(Vt.Vec3fArray.FromNumpy(normals.astype(np.float32)))
        mesh.SetNormalsInterpolation('uniform')
        mesh.CreateSubdivisionSchemeAttr('none'); mesh.CreateDoubleSidedAttr(False)
        mesh.CreateExtentAttr([Gf.Vec3f(*vertices.min(0)), Gf.Vec3f(*vertices.max(0))])
        element = 'glyph' if name.startswith('Digit') else name.lower()
        mesh.GetPrim().CreateAttribute('su_usd:labelElement', Sdf.ValueTypeNames.String, custom=True).Set(element)
        _bind(mesh, materials[element]); paths.append(str(mesh.GetPath()))
    return paths


def restyle_object_labels(stage, objects, report, selected_object_ids=None):
    """Restyle explicit existing labels; caller saves/repackages all outputs.

    A preflight validates every selected label before making any edits. All
    object and room identities, code strings, mounts, sizes and room plaques
    remain intact. New geometry stays inside the old rectangular footprint
    and 1.5-thickness envelope; readability claims are reset.
    """
    from .enrichment import _frame, _covered, world_triangles
    objects, report = deepcopy(objects), deepcopy(report)
    by_id = {o['object_id']: o for o in objects}
    labels = report.get('labels', [])
    selected = {x['object_id'] for x in labels} if selected_object_ids is None else set(selected_object_ids)
    if len({x['object_id'] for x in labels}) != len(labels) or not selected <= {x['object_id'] for x in labels}:
        raise ValueError('Selected labels must have unique existing identities')
    prepared = []; support_cache = {}
    for label in labels:
        if label['object_id'] not in selected:
            continue
        obj = by_id[label['object_id']]; code = str(label['code']); path = label['prim_path']
        if path != obj['prim_path']+'/IdentityLabel':
            raise ValueError('Object label path must belong to the existing owner')
        owner = stage.GetPrimAtPath(obj['prim_path'])
        if not owner or owner.GetAttribute('su_usd:publicCode').Get() != code:
            raise ValueError('Existing public code must match the unchanged label code')
        if not stage.GetPrimAtPath(path):
            raise ValueError('Existing label is missing')
        actual = {str(p.GetPath()) for p in Usd.PrimRange(stage.GetPrimAtPath(path))
                  if p.IsA(UsdGeom.Mesh)}
        old = set(label['mesh_paths'])
        if actual != old or not old <= set(obj['mesh_paths']):
            raise ValueError('Label mesh records must match exactly before replacement')
        mount = label['mount']; center = np.asarray(mount['center'], float)
        basis = _frame(mount['normal'], mount['up']); size = label['size']
        if mount['mesh_path'] not in obj['mesh_paths'] or mount['mesh_path'] in old:
            raise ValueError('Existing mount must belong to the same real object')
        if mount['mesh_path'] not in support_cache:
            support_cache[mount['mesh_path']] = world_triangles(stage, mount['mesh_path'])
        if not _covered(support_cache[mount['mesh_path']], center, *basis, *size):
            raise ValueError('Restyled plate must retain full actual mount coverage')
        geometry = label_geometry(code, *map(float, size))
        old_triangles = sum(len(UsdGeom.Mesh(stage.GetPrimAtPath(p)).GetFaceVertexCountsAttr().Get()) for p in old)
        prepared.append((label, obj, center, basis, old, old_triangles, geometry))
    changes = []
    for label, obj, center, basis, old, old_triangles, geometry in prepared:
        for p in old:
            stage.RemovePrim(p)
        paths = create_object_label(stage, label['prim_path'], str(label['code']), center, basis, label['size'])
        obj['mesh_paths'] = [p for p in obj['mesh_paths'] if p not in old] + paths
        label.update({'mesh_paths': paths, 'style': deepcopy(STYLE_DESCRIPTION),
                      'readable': None, 'reachable': None})
        changes.append({'object_id': label['object_id'], 'code': str(label['code']),
                        'prim_path': label['prim_path'], 'old_mesh_paths': sorted(old),
                        'new_mesh_paths': paths, 'old_triangles': old_triangles,
                        'new_triangles': sum(len(v) for v in geometry.values()), 'style': STYLE})
    report.setdefault('validation', {}).update({'visual_readability': 'not_run',
        'label_overlap_against_adjacent_geometry': 'new_style_review_required',
        'label_style_mount_coverage': 'passed', 'reachable_views': 'not_run'})
    report['object_label_style'] = deepcopy(STYLE_DESCRIPTION)
    return {'objects': objects, 'report': report, 'changes': changes}
