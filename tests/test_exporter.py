"""Real SDK round trips verify final static geometry, UV seams and poses."""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade

from su_usd.exporter import export_usd_to_skp


def _scene(path, texture):
    stage = Usd.Stage.CreateNew(str(path))
    root = UsdGeom.Xform.Define(stage, '/Model')
    stage.SetDefaultPrim(root.GetPrim())
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    UsdGeom.SetStageUpAxis(stage, 'Z')
    door = UsdGeom.Xform.Define(stage, '/Model/OpenDoor')
    door.AddTranslateOp().Set((2., 3., 0.))
    door.AddRotateZOp().Set(90)
    door.AddScaleOp().Set((-1., 1., 1.))
    mesh = UsdGeom.Mesh.Define(stage, '/Model/OpenDoor/Panel')
    mesh.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (1, 0, 2), (0, 0, 2)])
    mesh.CreateFaceVertexCountsAttr([3, 3])
    mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 0, 2, 3])
    mesh.CreateSubdivisionSchemeAttr('none')
    mesh.CreateDoubleSidedAttr(True)
    UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('st', Sdf.ValueTypeNames.TexCoord2fArray, 'faceVarying').Set(
        [(0, 0), (1, 0), (1, 1), (.25, .25), (.75, .75), (.25, .75)])
    material = UsdShade.Material.Define(stage, '/Model/Materials/Texture')
    shader = UsdShade.Shader.Define(stage, '/Model/Materials/Texture/Surface')
    shader.CreateIdAttr('UsdPreviewSurface')
    shader.CreateInput('opacity', Sdf.ValueTypeNames.Float).Set(.6)
    shader.CreateOutput('surface', Sdf.ValueTypeNames.Token)
    material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), 'surface')
    tex = UsdShade.Shader.Define(stage, '/Model/Materials/Texture/Image')
    tex.CreateIdAttr('UsdUVTexture')
    tex.CreateInput('file', Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(str(texture)))
    tex.CreateOutput('rgb', Sdf.ValueTypeNames.Float3)
    shader.CreateInput('diffuseColor', Sdf.ValueTypeNames.Color3f).ConnectToSource(tex.ConnectableAPI(), 'rgb')
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    # A second material on one face checks subset assignment, not just a bound mesh.
    solid = UsdShade.Material.Define(stage, '/Model/Materials/Solid')
    surface = UsdShade.Shader.Define(stage, '/Model/Materials/Solid/Surface')
    surface.CreateIdAttr('UsdPreviewSurface')
    surface.CreateInput('diffuseColor', Sdf.ValueTypeNames.Color3f).Set((.2, .4, .6))
    surface.CreateOutput('surface', Sdf.ValueTypeNames.Token)
    solid.CreateSurfaceOutput().ConnectToSource(surface.ConnectableAPI(), 'surface')
    subset = UsdGeom.Subset.Define(stage, '/Model/OpenDoor/Panel/SolidFace')
    subset.CreateElementTypeAttr('face')
    subset.CreateIndicesAttr([1])
    UsdShade.MaterialBindingAPI.Apply(subset.GetPrim()).Bind(solid)
    stage.GetRootLayer().Save()


def test_export_rejects_missing_and_existing_paths(tmp_path):
    with pytest.raises(ValueError, match='existing USD'):
        export_usd_to_skp(tmp_path / 'missing.usd', tmp_path / 'out.skp')
    source = tmp_path / 'source.usda'
    _scene(source, tmp_path / 'image.png')
    output = tmp_path / 'out.skp'
    output.write_bytes(b'original')
    with pytest.raises(FileExistsError):
        export_usd_to_skp(source, output)
    assert output.read_bytes() == b'original'


@pytest.mark.skipif(os.name != 'nt' or not os.environ.get('SKETCHUP_SDK_DIR'), reason='Requires Windows SketchUp SDK')
@pytest.mark.parametrize('geometry_scale', [1., .00001])
def test_export_reopens_open_mirrored_door_with_uv_and_material_subset(tmp_path, geometry_scale):
    texture = tmp_path / 'pattern.png'
    pixels = np.zeros((16, 16, 4), np.uint8)
    pixels[:, :, 3] = 255
    pixels[:8, :8, 0], pixels[8:, 8:, 1] = 200, 150
    pixels[2:4, 2:4, 3] = 80
    Image.fromarray(pixels).save(texture)
    source, output = tmp_path / 'source.usda', tmp_path / 'simplified.skp'
    _scene(source, texture)
    stage = Usd.Stage.Open(str(source))
    mesh = UsdGeom.Mesh(stage.GetPrimAtPath('/Model/OpenDoor/Panel'))
    mesh.GetPointsAttr().Set([p * geometry_scale for p in mesh.GetPointsAttr().Get()])
    stage.GetRootLayer().Save()
    report = export_usd_to_skp(source, output, sdk_path=Path(os.environ['SKETCHUP_SDK_DIR']))
    assert output.stat().st_size > 0
    assert report['status'] == 'passed'
    assert report['triangles'] == 2
    assert report['embedded_textures_verified'] == 1
    assert report['max_position_error_m'] < 1e-8
    assert report['max_uv_error'] < 1e-8
    assert report['groups'][0]['usd_prim_path'] == '/Model/OpenDoor/Panel'
    assert not report['capabilities']['dynamic_components']
    assert output.with_name('simplified_sync.json').is_file()


def test_implicit_geometry_cannot_be_silently_omitted(tmp_path):
    source = tmp_path / 'sphere.usda'
    stage = Usd.Stage.CreateNew(str(source))
    root = UsdGeom.Xform.Define(stage, '/Model')
    stage.SetDefaultPrim(root.GetPrim())
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    UsdGeom.SetStageUpAxis(stage, 'Z')
    UsdGeom.Sphere.Define(stage, '/Model/Sphere')
    stage.GetRootLayer().Save()
    with pytest.raises(ValueError, match='Tessellate'):
        export_usd_to_skp(source, tmp_path / 'out.skp')

@pytest.mark.skipif(os.name != 'nt' or not os.environ.get('SKETCHUP_SDK_DIR'), reason='Requires Windows SketchUp SDK')
@pytest.mark.parametrize('uv', [
    [(.2,.4),(.8,.4),(.2,.4)],
    [(.2,.4),(.2,.4),(.2,.4)],
    [(0.213991135, -0.000231282567), (0.496639192, -0.000231280472),
     (0.779287279, -0.000231278362)],
])
def test_singular_uv_sdk_fit_stays_within_original_uv_tolerance(tmp_path, uv):
    texture = tmp_path / 'pattern.png'
    Image.fromarray(np.arange(16*16*3,dtype=np.uint8).reshape(16,16,3)).save(texture)
    source = tmp_path / 'source.usda'
    _scene(source, texture)
    stage=Usd.Stage.Open(str(source));mesh=UsdGeom.Mesh(stage.GetPrimAtPath('/Model/OpenDoor/Panel'))
    UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Set(uv+[(.25,.25),(.75,.75),(.25,.75)])
    stage.GetRootLayer().Save()
    report=export_usd_to_skp(source,tmp_path/'singular.skp',sdk_path=Path(os.environ['SKETCHUP_SDK_DIR']))
    assert report['singular_uv_fits_regularized']==1
    assert report['max_uv_error'] < 1.01e-6
    assert report['max_position_error_m'] < 1e-8

@pytest.mark.skipif(os.name != 'nt' or not os.environ.get('SKETCHUP_SDK_DIR'), reason='Requires Windows SketchUp SDK')
def test_coincident_faces_keep_distinct_uvs_and_winding(tmp_path):
    texture=tmp_path/'pattern.png';Image.fromarray(np.zeros((8,8,3),np.uint8)).save(texture)
    source=tmp_path/'source.usda';_scene(source,texture)
    stage=Usd.Stage.Open(str(source));mesh=UsdGeom.Mesh(stage.GetPrimAtPath('/Model/OpenDoor/Panel'))
    stage.RemovePrim('/Model/OpenDoor/Panel/SolidFace')
    mesh.GetFaceVertexCountsAttr().Set([3,3,3]);mesh.GetFaceVertexIndicesAttr().Set([0,1,2,0,2,1,0,1,2])
    UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Set([(0,0),(1,0),(1,1),(0,0),(1,1),(1,0),(.2,.2),(.8,.2),(.8,.8)])
    stage.GetRootLayer().Save()
    report=export_usd_to_skp(source,tmp_path/'overlap.skp',sdk_path=Path(os.environ['SKETCHUP_SDK_DIR']))
    assert report['triangles']==3
    assert report['coincident_face_partition_meshes']==1
    assert report['max_position_error_m']<1e-8
    assert report['max_uv_error']<1e-8

@pytest.mark.skipif(os.name != 'nt' or not os.environ.get('SKETCHUP_SDK_DIR'), reason='Requires Windows SketchUp SDK')
def test_slender_nonzero_triangle_survives_sdk_save(tmp_path):
    texture=tmp_path/'pattern.png';Image.fromarray(np.zeros((8,8,3),np.uint8)).save(texture)
    source=tmp_path/'source.usda';_scene(source,texture)
    stage=Usd.Stage.Open(str(source));mesh=UsdGeom.Mesh(stage.GetPrimAtPath('/Model/OpenDoor/Panel'));stage.RemovePrim('/Model/OpenDoor/Panel/SolidFace')
    mesh.GetPointsAttr().Set([(20.302228927612305,13.193048477172852,2.5585691928863525),(20.0351619720459,13.34723949432373,1.927460789680481),(20.036094665527344,13.346700668334961,1.929667592048645)])
    mesh.GetFaceVertexCountsAttr().Set([3]);mesh.GetFaceVertexIndicesAttr().Set([0,1,2]);UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Set([(0,0),(1,0),(.7,.1)])
    stage.GetRootLayer().Save()
    report=export_usd_to_skp(source,tmp_path/'slender.skp',sdk_path=Path(os.environ['SKETCHUP_SDK_DIR']))
    assert report['triangles']==1
    assert report['affine_triangle_fits']==1
    assert report['max_position_error_m']<1e-8
    assert report['max_uv_error']<1e-8


def test_rounding_midpoint_reordering_preserves_triangle_identity():
    from su_usd.exporter import _canonical, _align_canonical
    top = [-161.35546875, -20.989587783813477, 9.152613639831543]
    edge = [[-161.34046936035156, top[1], z] for z in [6.362613677978516, 6.44261360168457, 9.122613906860352, top[2]]]
    triangles = np.array([[top, edge[i], edge[i+1]] for i in range(3)])
    uv = np.arange(18, dtype=float).reshape(3, 3, 2) / 20
    expected = _canonical(triangles, uv, [0, 0, 0])
    saved = triangles.copy()
    saved[0, 0, 0] += 2.842170943040401e-14
    actual = _canonical(saved, uv, [0, 0, 0])
    assert np.max(np.abs(expected[0] - actual[0])) > 1
    aligned = _align_canonical(expected, actual, .001)
    assert np.max(np.abs(expected[0] - aligned[0])) < 1e-10
    assert np.array_equal(expected[1], aligned[1])
    changed = tuple(x.copy() for x in actual)
    changed[0][0] += .02
    with pytest.raises(ValueError, match='bijective'):
        _align_canonical(expected, changed, .001)
