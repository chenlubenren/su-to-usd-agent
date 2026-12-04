import copy
import importlib.util
import json
from pathlib import Path

import pytest

spec=importlib.util.spec_from_file_location('render_camera',Path(__file__).parents[1]/'scripts/render_camera.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def camera_document():
    return {'schema':'su_usd_preview_cameras','schema_version':1,
            'matrix_convention':'usd_row_vector_world','up_axis':'Z','meters_per_unit':1,
            'source_sha256':'historical_camera_source',
            'cameras':[{'name':'InitialCamera','prim_path':'/Model/InitialCamera',
              'world_matrix':[[1,0,0,0],[0,1,0,0],[0,0,1,0],[4,5,6,1]],
              'parameters':{'projection':'perspective','focalLength':35,
                'horizontalAperture':36,'verticalAperture':27,'clippingRange':[.01,1000]}}]}


def test_snapshot_records_both_model_and_view_hashes(tmp_path):
    p=tmp_path/'views.json';p.write_text(json.dumps(camera_document()))
    camera,document,record=module.load_camera(p,'/Model/InitialCamera','current_render_model')
    assert camera['name']=='InitialCamera'
    assert record['camera_source_sha256']=='historical_camera_source'
    assert record['render_source_sha256']=='current_render_model'
    assert len(record['file_sha256'])==64


def test_duplicate_names_require_full_path(tmp_path):
    d=camera_document();second=copy.deepcopy(d['cameras'][0]);second['prim_path']='/Model/Other/InitialCamera';d['cameras'].append(second)
    p=tmp_path/'views.json';p.write_text(json.dumps(d))
    with pytest.raises(ValueError,match='exactly one'):module.load_camera(p,'InitialCamera','current')
    assert module.load_camera(p,second['prim_path'],'current')[0]['prim_path']==second['prim_path']


def test_bound_source_cannot_silently_change(tmp_path):
    d=camera_document();d['render_source_sha256']='frozen'
    p=tmp_path/'views.json';p.write_text(json.dumps(d))
    with pytest.raises(ValueError,match='different render source'):module.load_camera(p,'InitialCamera','changed')


@pytest.mark.parametrize('alter',[
    lambda d:d.update(meters_per_unit=0),
    lambda d:d.update(matrix_convention='column_major'),
    lambda d:d['cameras'][0]['world_matrix'][0].__setitem__(3,4),
    lambda d:d['cameras'][0]['parameters'].update(clippingRange=[1000,.01]),
])
def test_invalid_coordinate_or_camera_contract_is_rejected(tmp_path,alter):
    d=camera_document();alter(d);p=tmp_path/'views.json';p.write_text(json.dumps(d))
    with pytest.raises(ValueError):module.load_camera(p,'InitialCamera','current')
