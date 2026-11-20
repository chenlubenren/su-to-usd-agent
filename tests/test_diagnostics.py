from __future__ import annotations

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom

from su_usd.diagnostics import diagnose_scene


def _stage(tmp_path):
    source = tmp_path/'scene.usdc'
    stage = Usd.Stage.CreateNew(str(source))
    root = UsdGeom.Xform.Define(stage, '/Model')
    stage.SetDefaultPrim(root.GetPrim())
    UsdGeom.SetStageUpAxis(stage, 'Z')
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    return source, stage


def _square(stage, path, xmin, xmax, ymin, ymax, z=0, reverse=False):
    mesh = UsdGeom.Mesh.Define(stage, path)
    mesh.CreatePointsAttr([(xmin,ymin,z), (xmax,ymin,z), (xmax,ymax,z), (xmin,ymax,z)])
    mesh.CreateFaceVertexCountsAttr([3,3])
    mesh.CreateFaceVertexIndicesAttr([0,2,1,0,3,2] if reverse else [0,1,2,0,2,3])
    mesh.CreateSubdivisionSchemeAttr('none')
    return mesh


def _manifest(*groups):
    return {'objects': [
        {'object_id': str(i), 'name': str(i), 'prim_path': paths[0], 'mesh_paths': list(paths)}
        for i, paths in enumerate(groups)]}


def test_overlapping_floor_and_disjoint_same_height(tmp_path):
    source, stage = _stage(tmp_path)
    _square(stage, '/Model/a', 0,2,0,2)
    _square(stage, '/Model/b', 1,3,0,2,0.000002)
    _square(stage, '/Model/c', 5,6,0,2)
    _square(stage, '/Model/upper', 0,2,0,2,3)
    stage.GetRootLayer().Save()
    result = diagnose_scene(source, _manifest(('/Model/a',),('/Model/b',),('/Model/c',),('/Model/upper',)))
    assert len(result['coplanar_overlaps']) == 1
    overlap = result['coplanar_overlaps'][0]
    assert abs(overlap['overlap_area_m2']-2) < 1e-8
    assert abs(overlap['plane_distance_max_m']-0.000002) < 1e-10
    assert overlap['normal_angle_deg'] == 0
    assert result['roof_candidates'][0]['mesh_path'] == '/Model/upper'
    assert result['roof_candidates'][0]['decision'] == 'review_only'


def test_sloped_world_plane_overlap_respects_transform(tmp_path):
    source, stage = _stage(tmp_path)
    slope = UsdGeom.Xform.Define(stage, '/Model/Slope')
    slope.AddRotateXOp().Set(30)
    slope.AddTranslateOp().Set(Gf.Vec3d(5,6,7))
    _square(stage, '/Model/Slope/a', 0,2,0,2)
    _square(stage, '/Model/Slope/b', 1,3,0,2)
    stage.GetRootLayer().Save()
    result = diagnose_scene(source, _manifest(('/Model/Slope/a',),('/Model/Slope/b',)))
    overlap = result['coplanar_overlaps'][0]
    assert abs(overlap['overlap_area_m2']-2) < 1e-8
    assert abs(abs(overlap['plane_normal_world'][2])-np.cos(np.pi/6)) < 1e-8
    assert overlap['plane_distance_max_m'] < 1e-10
    assert result['roof_candidates'] == []


def test_same_object_front_back_is_not_a_conflict(tmp_path):
    source, stage = _stage(tmp_path)
    front = _square(stage, '/Model/front', 0,2,0,2)
    back = _square(stage, '/Model/back', 0,2,0,2,reverse=True)
    front.GetPrim().CreateAttribute('su:side', Sdf.ValueTypeNames.String).Set('front')
    back.GetPrim().CreateAttribute('su:side', Sdf.ValueTypeNames.String).Set('back')
    stage.GetRootLayer().Save()
    result = diagnose_scene(source, _manifest(('/Model/front','/Model/back')))
    assert result['coplanar_overlaps'] == []
    assert result['coverage']['legal_side_pairs_excluded'] == 1


def test_planar_budget_reports_truncation(tmp_path, monkeypatch):
    import su_usd.diagnostics as diagnostics
    monkeypatch.setattr(diagnostics, 'MAX_PLANAR_MESHES', 2)
    source, stage = _stage(tmp_path)
    for name, size in [('a',1),('b',2),('c',3)]:
        _square(stage, '/Model/'+name, 0,size,0,size)
    stage.GetRootLayer().Save()
    result = diagnose_scene(source, _manifest(('/Model/a',),('/Model/b',),('/Model/c',)))
    assert result['coverage']['truncated']
    assert result['coverage']['selected_planar_meshes'] == 2
    assert result['coverage']['area_ranked_meshes_omitted'] == 1
    assert {o['source_mesh_path'] for o in result['coplanar_overlaps']} | {o['target_mesh_path'] for o in result['coplanar_overlaps']} == {'/Model/b','/Model/c'}
