"""Append reviewed identity plates without rebuilding existing scene additions.

The caller supplies the complete, independently reviewed object and room target
sets. This prevents a failed mount from silently shrinking the denominator.
Geometry support is checked here; visible outward clearance, readability and
reachable views still require their own recorded checks.
"""
from copy import deepcopy
import re

import numpy as np
from pxr import Sdf, UsdGeom

from .common import identifier
from .enrichment import _covered, _frame, _material, _plate, _vector, world_triangles
from .label_style import create_object_label, STYLE_DESCRIPTION


def append_identity_labels(stage, objects, report, config):
    """Validate complete reviewed targets, then append only new labels/plaques.

    Required config keys: required_object_ids, required_room_ids, room_ids,
    coverage_evidence. Optional labels and room_plaques use enrich_stage mounts.
    Previously numbered owners and codes are preserved, including singletons.
    No camera, light, physical property or existing mesh is removed/rebuilt.
    """
    if UsdGeom.GetStageMetersPerUnit(stage) != 1 or UsdGeom.GetStageUpAxis(stage) != 'Z':
        raise ValueError('Numbering requires metres and Z up')
    root = stage.GetDefaultPrim()
    if not root:
        raise ValueError('Stage requires a default prim')
    for key in ['required_object_ids', 'required_room_ids', 'room_ids', 'coverage_evidence']:
        if key not in config:
            raise ValueError('Explicit complete coverage is required: ' + key)
    if not config['coverage_evidence']:
        raise ValueError('Coverage decisions require evidence')
    objects, result = deepcopy(objects), deepcopy(report)
    by_id = {o['object_id']: o for o in objects}
    if len(by_id) != len(objects):
        raise ValueError('Object IDs must be unique')
    existing = result.get('labels', [])
    existing_plaques = result.get('room_plaques', [])
    labels, plaques = config.get('labels', []), config.get('room_plaques', [])
    known_rooms = set(config['room_ids'])
    required_objects, required_rooms = set(config['required_object_ids']), set(config['required_room_ids'])
    if len(required_objects) != len(config['required_object_ids']) or len(required_rooms) != len(config['required_room_ids']):
        raise ValueError('Coverage lists must not contain duplicates')
    if not required_objects <= by_id.keys() or not required_rooms <= known_rooms:
        raise ValueError('Coverage references an unknown object or room')
    old_ids = [x['object_id'] for x in existing]
    new_ids = [x['object_id'] for x in labels]
    if len(set(old_ids + new_ids)) != len(old_ids + new_ids):
        raise ValueError('Each object must have only one identity plate')
    if not set(old_ids) <= required_objects:
        raise ValueError('Existing object numbers fall outside the reviewed target set; reconcile the scope first')
    if set(new_ids) != required_objects - set(old_ids):
        raise ValueError('Missing or unexpected object numbers against complete reviewed target set')
    old_rooms = {x['room_id'] for x in existing_plaques}
    new_rooms = {x['room_id'] for x in plaques}
    if not required_rooms <= old_rooms | new_rooms:
        raise ValueError('Missing room plaques against complete reviewed target set')
    if not new_rooms <= known_rooms:
        raise ValueError('Room plaque references an unknown room')
    all_entries = [*existing, *existing_plaques, *labels, *plaques]
    codes = [str(x['code']) for x in all_entries]
    if len(codes) != len(set(codes)) or any(not re.fullmatch(r'[0-9]{1,8}', c) for c in codes):
        raise ValueError('Codes must be unique, one to eight digits')
    for entry in existing:
        owner = by_id.get(entry['object_id'])
        prim = stage.GetPrimAtPath(owner['prim_path']) if owner else None
        if not prim or prim.GetAttribute('su_usd:publicCode').Get() != str(entry['code']):
            raise ValueError('Existing object code binding is inconsistent')
        if not entry.get('mesh_paths') or not all(stage.GetPrimAtPath(p) for p in entry['mesh_paths']):
            raise ValueError('Existing number geometry is missing')
    for entry in existing_plaques:
        if entry['object_id'] not in by_id or not entry.get('mesh_paths') or not all(stage.GetPrimAtPath(p) for p in entry['mesh_paths']):
            raise ValueError('Existing room plaque geometry/identity is missing')
    templates = {}
    for entry in [*existing, *existing_plaques]:
        if entry.get('template_id') and entry.get('size'):
            templates.setdefault(entry['template_id'], np.array(entry['size']))
    cache, prepared = {}, []
    base = str(root.GetPath()) + '/Additions'
    plaque_ids = [identifier(x['object_id'], 'plaque object_id') for x in plaques]
    if len(plaque_ids) != len(set(plaque_ids)) or set(plaque_ids) & by_id.keys():
        raise ValueError('New room plaque identities must be unique')
    old_entrances = {(x['room_id'], x['entrance_id']) for x in existing_plaques}
    new_entrances = set()
    for kind, entries in [('object', labels), ('room', plaques)]:
        for entry in entries:
            mount = entry['mount']
            if not entry.get('evidence') or not entry.get('template_id'):
                raise ValueError('A plate requires mount evidence and a template')
            if kind == 'object':
                owner = by_id[entry['object_id']]
                if mount['mesh_path'] not in owner['mesh_paths']:
                    raise ValueError('An object number must attach to its actual owner')
                path = owner['prim_path'] + '/IdentityLabel'
            else:
                entrance = (entry['room_id'], entry.get('entrance_id'))
                if not entrance[1] or entrance in old_entrances | new_entrances:
                    raise ValueError('A room plaque requires a distinct actual entrance')
                new_entrances.add(entrance)
                path = base + '/RoomPlaques/' + entry['object_id']
            if stage.GetPrimAtPath(path):
                raise ValueError('New number path already exists: ' + path)
            center = _vector(mount['center'], 'mount center')
            basis = _frame(mount['normal'], mount['up'])
            size = _vector(entry['size'], 'plate size', 2)
            if np.any(size <= 0):
                raise ValueError('Plate dimensions must be positive')
            template = entry['template_id']
            if template in templates and not np.allclose(templates[template], size, atol=1e-8, rtol=0):
                raise ValueError('Shared installation templates must keep plate dimensions')
            templates[template] = size
            mesh = mount['mesh_path']
            if mesh not in cache:
                cache[mesh] = world_triangles(stage, mesh)
            if not _covered(cache[mesh], center, *basis, *size):
                raise ValueError('Plate is not supported by actual geometry: ' + entry['object_id'])
            prepared.append((kind, entry, path, center, basis, size))
    # Every coverage, identity and support check precedes the first scene write.
    UsdGeom.Xform.Define(stage, base)
    if plaques:
        UsdGeom.Xform.Define(stage, base + '/RoomPlaques')
        pale = _material(stage, base + '/Materials/Plate', [.95, .95, .91])
        dark = _material(stage, base + '/Materials/Ink', [.025, .025, .025])
    result.setdefault('labels', [])
    result.setdefault('room_plaques', [])
    for kind, entry, path, center, basis, size in prepared:
        if kind == 'object':
            meshes = create_object_label(stage, path, str(entry['code']), center, basis, size)
            owner = by_id[entry['object_id']]
            owner['mesh_paths'].extend(meshes)
            stage.GetPrimAtPath(owner['prim_path']).CreateAttribute('su_usd:publicCode', Sdf.ValueTypeNames.String, custom=True).Set(str(entry['code']))
            result['labels'].append({**deepcopy(entry), 'prim_path': path, 'mesh_paths': meshes,
                'purpose': 'intentional_identity_code', 'style': deepcopy(STYLE_DESCRIPTION), 'readable': None, 'reachable': None})
        else:
            meshes = _plate(stage, path, str(entry['code']), center, basis, size, pale, dark)
            prim = stage.GetPrimAtPath(path)
            for key, value in [('publicCode', str(entry['code'])), ('roomId', entry['room_id']), ('entranceId', entry['entrance_id'])]:
                prim.CreateAttribute('su_usd:' + key, Sdf.ValueTypeNames.String, custom=True).Set(value)
            objects.append({'object_id': entry['object_id'], 'name': 'Room identity plaque',
                'category': 'room_plaque', 'role': 'landmark', 'protected': True,
                'room_id': entry['room_id'], 'prim_path': path, 'mesh_paths': meshes,
                'description': 'An intentional numbered plaque identifies the associated room or spatial zone.',
                'identity_attributes': {'shape': 'rectangular', 'pattern': 'numbered'},
                'aliases': [], 'referring_expressions': [], 'relations': []})
            result['room_plaques'].append({**deepcopy(entry), 'prim_path': path, 'mesh_paths': meshes,
                'readable': None, 'entrance_reachable': None})
    result.setdefault('counts', {}).update(object_numbers=len(result['labels']), room_plaques=len(result['room_plaques']))
    coverage = {'required_object_ids': sorted(required_objects), 'required_room_ids': sorted(required_rooms),
        'evidence': deepcopy(config['coverage_evidence']), 'new_object_numbers': len(labels), 'new_room_plaques': len(plaques),
        'missing_object_ids': [], 'missing_room_ids': [], 'existing_codes_preserved': True}
    result['numbering_revision'] = coverage
    result.setdefault('validation', {}).update(visual_readability='not_run', reachable_views='not_run',
        label_overlap_against_adjacent_geometry='caller_review_required')
    return {'objects': objects, 'report': result, 'coverage': coverage}
