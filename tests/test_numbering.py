from copy import deepcopy
from pathlib import Path
import json
import numpy as np

import pytest
from pxr import UsdGeom

from su_usd.enrichment import enrich_stage
from su_usd.numbering import append_identity_labels
from test_enrichment import _scene, _labels
from su_usd.enrichment import _covered, _frame


def _config(objects):
    return {'required_object_ids': [o['object_id'] for o in objects if o['category'] == 'crate'],
            'required_room_ids': [], 'room_ids': [], 'coverage_evidence': 'All repeated crates reviewed.',
            'labels': _labels()}


def test_append_on_existing_scene_accepts_pair_and_preserves_lights(tmp_path):
    stage, objects = _scene(tmp_path)
    stage.RemovePrim('/World/Crate2')
    objects = objects[:-1]
    initial = enrich_stage(stage, objects, {'lighting': True, 'camera': {'eye': [8,-10,7], 'target':[0,0,0]}})
    light = stage.GetPrimAtPath('/World/Additions/Lighting/Environment')
    intensity = light.GetAttribute('inputs:intensity').Get()
    config = _config(objects); config['labels'] = config['labels'][:2]
    result = append_identity_labels(stage, initial['objects'], initial['report'], config)
    assert result['report']['counts']['object_numbers'] == 2
    assert result['report']['counts']['cameras'] == 1
    assert light.GetAttribute('inputs:intensity').Get() == intensity
    for i in range(2):
        assert stage.GetPrimAtPath(f'/World/Crate{i}').GetAttribute('su_usd:publicCode').Get() == str(i+1)


@pytest.mark.parametrize('failure', ['missing_object', 'missing_room', 'duplicate_code', 'unsupported_surface'])
def test_incomplete_revision_rejected_before_any_scene_write(tmp_path, failure):
    stage, objects = _scene(tmp_path)
    config = _config(objects)
    if failure == 'missing_object': config['labels'].pop()
    elif failure == 'missing_room': config.update(required_room_ids=['room1'], room_ids=['room1'])
    elif failure == 'duplicate_code': config['labels'][1]['code'] = '1'
    else: config['labels'][0]['mount']['center'][2] = 10
    before = stage.GetRootLayer().ExportToString()
    with pytest.raises(ValueError):
        append_identity_labels(stage, objects, {}, config)
    assert stage.GetRootLayer().ExportToString() == before


def test_existing_codes_and_label_geometry_not_rebuilt(tmp_path):
    stage, objects = _scene(tmp_path)
    first = enrich_stage(stage, objects, {'numbering_categories':['crate'], 'labels':_labels()})
    old = str(stage.GetPrimAtPath('/World/Crate0/IdentityLabel/Digit0').GetAttribute('points').Get())
    config = _config(first['objects']); config['labels'] = []
    config.update(room_ids=['room1'], required_room_ids=['room1'], room_plaques=[{
        'object_id': 'plaque_room1', 'room_id':'room1', 'entrance_id':'door1', 'code':'101',
        'template_id':'room_wall', 'size':[.2,.12], 'evidence':'Actual wall beside room entrance.',
        'mount':{'mesh_path':'/World/Crate1/Mesh','center':[0,.5,.7], 'normal':[0,1,0], 'up':[0,0,1]}}])
    result = append_identity_labels(stage, first['objects'], first['report'], config)
    assert result['report']['labels'] == first['report']['labels']
    assert old == str(stage.GetPrimAtPath('/World/Crate0/IdentityLabel/Digit0').GetAttribute('points').Get())
    assert len(result['objects']) == len(objects)+1
    plaque = stage.GetPrimAtPath('/World/Additions/RoomPlaques/plaque_room1')
    assert plaque.GetAttribute('su_usd:roomId').Get() == 'room1'
    assert plaque.GetAttribute('su_usd:publicCode').Get() == '101'


def test_actual_thin_support_shared_edge_and_genuine_gap():
    data = json.loads((Path(__file__).parent/'fixtures/number_support_shared_edge.json').read_text())
    triangles = np.array(data['triangles'])
    center = np.array(data['mount']['center'])
    basis = _frame(data['mount']['normal'], data['mount']['up'])
    assert _covered(triangles, center, *basis, *data['size'])
    # Half a millimetre of actual missing support must not pass the unchanged
    # 0.1 mm tolerance, even for this numerically difficult thin rotated plate.
    assert not _covered(triangles, center + basis[0]*.0005, *basis, *data['size'])
    relative = triangles-center
    selected = np.max(np.abs(relative@basis[2]), axis=1) <= .0001
    only_half = triangles[selected][:1]
    assert not _covered(only_half, center, *basis, *data['size'])


def test_narrower_scope_cannot_silently_keep_excluded_old_number(tmp_path):
    stage, objects = _scene(tmp_path)
    first = enrich_stage(stage, objects, {'numbering_categories':['crate'], 'labels':_labels()})
    config = _config(objects)
    config.update(required_object_ids=config['required_object_ids'][:-1], labels=[])
    before = stage.GetRootLayer().ExportToString()
    with pytest.raises(ValueError, match='outside the reviewed target set'):
        append_identity_labels(stage, first['objects'], first['report'], config)
    assert stage.GetRootLayer().ExportToString() == before
