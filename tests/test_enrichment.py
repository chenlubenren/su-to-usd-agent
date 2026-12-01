from copy import deepcopy

import numpy as np
import pytest
from pxr import Gf, Usd, UsdGeom, UsdPhysics

from su_usd.enrichment import enrich_stage, world_triangles


def _cube(stage, path, low, high):
    x,y,z = low; X,Y,Z = high
    mesh = UsdGeom.Mesh.Define(stage, path)
    mesh.CreatePointsAttr([(x,y,z),(X,y,z),(X,Y,z),(x,Y,z),(x,y,Z),(X,y,Z),(X,Y,Z),(x,Y,Z)])
    mesh.CreateFaceVertexCountsAttr([3]*12)
    mesh.CreateFaceVertexIndicesAttr([0,2,1,0,3,2,4,5,6,4,6,7,0,1,5,0,5,4,1,2,6,1,6,5,2,3,7,2,7,6,3,0,4,3,4,7])
    mesh.CreateSubdivisionSchemeAttr('none')
    mesh.CreateExtentAttr([low, high])
    return mesh


def _scene(tmp_path):
    stage = Usd.Stage.CreateNew(str(tmp_path/'source.usda'))
    root = UsdGeom.Xform.Define(stage, '/World')
    stage.SetDefaultPrim(root.GetPrim())
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    UsdGeom.SetStageUpAxis(stage, 'Z')
    _cube(stage, '/World/Floor/Mesh', [-5,-5,-.1], [5,5,0])
    objects = [{'object_id':'floor','prim_path':'/World/Floor','mesh_paths':['/World/Floor/Mesh'],'category':'floor'}]
    for i in range(3):
        group = UsdGeom.Xform.Define(stage, f'/World/Crate{i}')
        group.AddTranslateOp().Set(Gf.Vec3d(i*2-2, 0, 0))
        _cube(stage, f'/World/Crate{i}/Mesh', [-.5,-.5,0],[.5,.5,1])
        objects.append({'object_id':f'crate_{i}','category':'crate','prim_path':str(group.GetPath()),'mesh_paths':[f'/World/Crate{i}/Mesh']})
    return stage, objects


def _labels():
    return [{'object_id':f'crate_{i}','code':str(i+1),'size':[.2,.12],'template_id':'crate_front','evidence':'Reviewed front panel',
             'mount':{'mesh_path':f'/World/Crate{i}/Mesh','center':[i*2-2,-.5,.7],'normal':[0,-1,0],'up':[0,0,1]}} for i in range(3)]


def _props():
    return [{'object_id':f'accessory_{i}','category':'accessory','name':'Box accessory',
             'description':'A small rectangular accessory rests on the floor.',
             'center_xy':[-1+i*2,3], 'dimensions':[.2,.3,.1], 'support_mesh_path':'/World/Floor/Mesh',
             'support_z':0,'mass_kg':.15,'mass_source':'Designed test setting','evidence':'Actual floor triangle coverage'} for i in range(2)]


def test_saved_lights_camera_physics_and_number_binding(tmp_path):
    stage, objects = _scene(tmp_path)
    result = enrich_stage(stage, objects, {'numbering_categories':['crate'],'labels':_labels(),'props':_props(),
                                         'lighting':True,'camera':{'eye':[8,-10,7],'target':[0,0,0]}})
    stage.GetRootLayer().Save()
    check = Usd.Stage.Open(stage.GetRootLayer().identifier)
    assert len(result['objects']) == 6
    assert result['report']['counts'] == {'object_numbers':3,'room_plaques':0,'movable_props':2,'fixed_tables':0,'anti_roll_bases':0,'lights':2,'cameras':1}
    assert check.GetPrimAtPath('/World/Additions/Lighting/Environment').GetTypeName() == 'DomeLight'
    assert check.GetMetadata('customLayerData')['initial_camera'] == '/World/Additions/InitialCamera'
    assert check.GetPrimAtPath('/World/Additions/Props/accessory_0').HasAPI(UsdPhysics.RigidBodyAPI)
    assert check.GetPrimAtPath('/World/Floor/Mesh').HasAPI(UsdPhysics.CollisionAPI)
    assert result['report']['validation']['target_simulator_contact'] == 'not_run'
    # Number geometry on translated parents must still coincide with the world panel.
    plate = world_triangles(check, '/World/Crate0/IdentityLabel/Plate')
    assert plate[:,:,0].min() == pytest.approx(-2.1, abs=1e-6)
    assert plate[:,:,0].max() == pytest.approx(-1.9, abs=1e-6)
    assert plate[:,:,1].max() == pytest.approx(-.5, abs=1e-6)
    assert stage.GetPrimAtPath(result['objects'][1]['prim_path']).GetAttribute('su_usd:publicCode').Get() == '1'
    assert 'public_code' not in result['objects'][1].get('identity_attributes', {})
    assert objects[1]['mesh_paths'] == ['/World/Crate0/Mesh']


@pytest.mark.parametrize('edit', ['missing_number','unsupported_plate','rare_number','unpaired_prop','bad_mass','intersecting_prop'])
def test_bad_evidence_rejected_without_mutating_source(tmp_path, edit):
    stage, objects = _scene(tmp_path)
    config = {'numbering_categories':['crate'],'labels':_labels(),'props':_props()}
    if edit == 'missing_number': config['labels'].pop()
    elif edit == 'unsupported_plate': config['labels'][0]['mount']['center'][2] = 1.1
    elif edit == 'rare_number': config['labels'].append({**deepcopy(config['labels'][0]),'object_id':'floor','code':'9'})
    elif edit == 'unpaired_prop': config['props'].pop()
    elif edit == 'bad_mass': config['props'][0]['mass_kg'] = 0
    elif edit == 'intersecting_prop': config['props'][0]['center_xy'] = [-2,-.5]
    original = stage.GetRootLayer().ExportToString()
    with pytest.raises(ValueError):
        enrich_stage(stage, objects, config)
    assert stage.GetRootLayer().ExportToString() == original


def test_real_surface_hole_cannot_be_replaced_by_aabb(tmp_path):
    stage, objects = _scene(tmp_path)
    # A hole between two pieces remains unsupported despite the enclosing AABB.
    floor = UsdGeom.Mesh(stage.GetPrimAtPath('/World/Floor/Mesh'))
    floor.GetPointsAttr().Set([(-5,-5,0),(-.1,-5,0),(-.1,5,0),(-5,5,0),(.1,-5,0),(5,-5,0),(5,5,0),(.1,5,0)])
    floor.GetFaceVertexCountsAttr().Set([3]*4)
    floor.GetFaceVertexIndicesAttr().Set([0,1,2,0,2,3,4,5,6,4,6,7])
    props = _props()
    props[0]['center_xy'] = [0,3]
    with pytest.raises(ValueError, match='not covered'):
        enrich_stage(stage, objects, {'props':props})


def test_room_plaque_binds_distinct_room_and_entrance(tmp_path):
    stage, objects = _scene(tmp_path)
    plaque = {'object_id':'plaque_room1','room_id':'room1','entrance_id':'entrance1','code':'101','size':[.2,.12],
              'template_id':'door_panel','evidence':'Reviewed room entrance panel',
              'mount':{'mesh_path':'/World/Crate0/Mesh','center':[-2,-.5,.7],'normal':[0,-1,0],'up':[0,0,1]}}
    result = enrich_stage(stage, objects, {'room_ids':['room1'],'room_plaques':[plaque]})
    assert result['report']['counts']['room_plaques'] == 1
    assert result['report']['room_plaques'][0]['entrance_id'] == 'entrance1'
    assert result['objects'][-1]['room_id'] == 'room1'
    assert result['report']['room_plaques'][0]['entrance_reachable'] is None
