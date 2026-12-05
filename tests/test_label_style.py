from copy import deepcopy

import numpy as np
import pytest
from pxr import Usd, UsdGeom
from shapely.geometry import Polygon
from shapely.ops import unary_union

from su_usd.enrichment import enrich_stage, world_triangles
from su_usd.label_style import label_geometry, restyle_object_labels
from test_enrichment import _scene, _labels


def test_bold_glyph_holes_and_original_footprint():
    for size in [(.018, .008), (.08, .035), (.06, .014)]:
        geometry = label_geometry('0088', *size)
        all_points = np.concatenate(list(geometry.values())).reshape(-1, 3)
        assert np.max(np.abs(all_points[:, 0])) <= size[0]/2+1e-12
        assert np.max(np.abs(all_points[:, 1])) <= size[1]/2+1e-12
        assert all_points[:, 2].min() == 0
        assert all_points[:, 2].max() <= min(.003, size[1]*.03)*1.5
        for triangles in geometry.values():
            normals = np.cross(triangles[:, 1]-triangles[:, 0], triangles[:, 2]-triangles[:, 0])
            front = np.all(triangles[:, :, 2] == triangles[:, :1, 2], axis=1) & (triangles[:, 0, 2] > 0)
            assert np.all(normals[front, 2] > 0)
        glyphs = [unary_union([Polygon(t[:, :2]) for t in geometry['Digit'+str(i)]]) for i in range(4)]
        assert [len(p.interiors) for p in glyphs] == [1, 1, 2, 2]
        for a, b in zip(glyphs, glyphs[1:]):
            assert not a.intersects(b)
        border = unary_union([Polygon(t[:, :2]) for t in geometry['Border']])
        assert all(not p.intersects(border) for p in glyphs)


def test_restyle_preserves_identity_world_mount_room_and_unrelated_geometry(tmp_path):
    stage, objects = _scene(tmp_path)
    labels = _labels(); labels[0]['code'] = '001'
    result = enrich_stage(stage, objects, {'numbering_categories':['crate'], 'labels':labels})
    before = stage.GetPrimAtPath('/World/Crate0/Mesh').GetAttribute('points').Get()
    other_label = world_triangles(stage, '/World/Crate1/IdentityLabel/Digit0').copy()
    report_before = deepcopy(result['report'])
    after = restyle_object_labels(stage, result['objects'], result['report'], ['crate_0'])
    assert np.array_equal(before, stage.GetPrimAtPath('/World/Crate0/Mesh').GetAttribute('points').Get())
    assert np.array_equal(other_label, world_triangles(stage, '/World/Crate1/IdentityLabel/Digit0'))
    assert stage.GetPrimAtPath('/World/Crate0').GetAttribute('su_usd:publicCode').Get() == '001'
    assert after['report']['labels'][0]['mount'] == labels[0]['mount']
    assert after['report']['labels'][0]['size'] == labels[0]['size']
    assert after['report']['room_plaques'] == report_before['room_plaques']
    assert result['report'] == report_before
    plate = world_triangles(stage, '/World/Crate0/IdentityLabel/Plate')
    assert plate[:, :, 1].max() == pytest.approx(-.5, abs=1e-6)
    assert set(after['report']['labels'][0]['mesh_paths']) <= set(after['objects'][1]['mesh_paths'])
    stage.GetRootLayer().Save()
    check = Usd.Stage.Open(stage.GetRootLayer().identifier)
    assert check.GetPrimAtPath('/World/Crate0/IdentityLabel/Digit2')
    assert UsdGeom.Mesh(check.GetPrimAtPath('/World/Crate0/IdentityLabel/Digit2')).GetDoubleSidedAttr().Get() is False


@pytest.mark.parametrize('failure', ['code', 'mesh', 'mount'])
def test_restyle_rejects_inconsistent_records_before_any_edit(tmp_path, failure):
    stage, objects = _scene(tmp_path)
    result = enrich_stage(stage, objects, {'numbering_categories':['crate'], 'labels':_labels()})
    if failure == 'code': result['report']['labels'][-1]['code'] = '99'
    if failure == 'mesh': result['report']['labels'][-1]['mesh_paths'].pop()
    if failure == 'mount': result['report']['labels'][-1]['mount']['center'][2] = 2
    before = stage.GetRootLayer().ExportToString()
    with pytest.raises(ValueError):
        restyle_object_labels(stage, result['objects'], result['report'])
    assert before == stage.GetRootLayer().ExportToString()
