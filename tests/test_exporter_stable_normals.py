"""Regress actual near-collinear scene failures without relaxing verification."""
import os
from pathlib import Path
import numpy as np
import pytest
from PIL import Image
from pxr import Sdf, Usd, UsdGeom, UsdShade

import su_usd.exporter as exporter

@pytest.mark.skipif(os.name != 'nt' or not os.environ.get('SKETCHUP_SDK_DIR'), reason='Requires Windows SketchUp SDK')
@pytest.mark.parametrize('points', [
    [[-5.33928918838501, -.8791632652282715, .38326266407966614],
     [-5.339288711547852, -.8791633248329163, .3854484558105469],
     [-5.339288234710693, -.879163384437561, .3876342177391052]],
    [[7.5333943367004395, 2.924999952316284, 1.6919799104398645e-17],
     [7.5333943367004395, 2.9100000858306885, -2.5379697829417354e-17],
     [7.5333943367004395, 2.990999937057495, 1.9739765346071548e-16]],
])
def test_near_collinear_faces_keep_geometry_and_winding_after_sdk_save(tmp_path, points):
    source = tmp_path / 'thin.usdc'
    texture = tmp_path / 'pattern.png'
    Image.fromarray(np.arange(16*16*3, dtype=np.uint8).reshape(16,16,3)).save(texture)
    stage = Usd.Stage.CreateNew(str(source))
    root = UsdGeom.Xform.Define(stage, '/Model')
    stage.SetDefaultPrim(root.GetPrim())
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    UsdGeom.SetStageUpAxis(stage, 'Z')
    mesh = UsdGeom.Mesh.Define(stage, '/Model/Thin')
    mesh.CreatePointsAttr(points)
    mesh.CreateFaceVertexCountsAttr([3])
    mesh.CreateFaceVertexIndicesAttr([0,1,2])
    mesh.CreateDoubleSidedAttr(True)
    mesh.CreateSubdivisionSchemeAttr('none')
    UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('st', Sdf.ValueTypeNames.TexCoord2fArray, 'faceVarying').Set([(0,0),(1,0),(0,1)])
    material = UsdShade.Material.Define(stage, '/Model/Material')
    shader = UsdShade.Shader.Define(stage, '/Model/Material/Surface')
    shader.CreateIdAttr('UsdPreviewSurface')
    shader.CreateOutput('surface', Sdf.ValueTypeNames.Token)
    material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), 'surface')
    image = UsdShade.Shader.Define(stage, '/Model/Material/Image')
    image.CreateIdAttr('UsdUVTexture')
    image.CreateInput('file', Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(str(texture)))
    image.CreateOutput('rgb', Sdf.ValueTypeNames.Float3)
    shader.CreateInput('diffuseColor', Sdf.ValueTypeNames.Color3f).ConnectToSource(image.ConnectableAPI(), 'rgb')
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    stage.GetRootLayer().Save()
    report = exporter.export_usd_to_skp(source, tmp_path / 'thin.skp', sdk_path=Path(os.environ['SKETCHUP_SDK_DIR']))
    assert report['triangles'] == 1
    assert report['status'] == 'passed'
    assert report['max_position_error_m'] < 1e-12
    assert report['max_uv_error'] < 1e-8
    assert report['embedded_textures_verified'] == 1

@pytest.mark.parametrize('change', ['reverse_winding','move_over_tolerance','wrong_material'])
def test_stable_winding_does_not_exempt_invalid_matches(change):
    tri = np.array([[[4.,5.,6.],[5.,5.,6.],[4.,6.,6.]]])
    uv = np.array([[[0.,0.],[1.,0.],[0.,1.]]])
    ids = [0]
    expected = exporter._canonical(tri, uv, ids)
    changed = tri.copy()
    if change == 'reverse_winding':
        changed = changed[:, [0,2,1]]
        uv = uv[:, [0,2,1]]
    elif change == 'move_over_tolerance':
        changed += [.002,0,0]
    else:
        ids = [1]
    actual_edges = changed[:,1:] - changed[:,:1]
    independently_derived_normals = np.cross(actual_edges[:,0], actual_edges[:,1])
    actual = exporter._canonical(changed, uv, ids, independently_derived_normals)
    with pytest.raises(ValueError, match='bijective'):
        exporter._align_canonical(expected, actual, .001)
