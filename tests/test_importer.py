"""SDK tests create their own tiny SKP; no licensed source model is checked in."""
from __future__ import annotations

import ctypes as C
import hashlib
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pxr import Usd, UsdGeom, UsdShade

from su_usd.importer import import_skp
from su_usd.sketchup.api import API, Color, PRef, Point, Ref, Transform


def _create_skp(path, sdk, texture_path=None, image_entity=False):
    api = API(sdk)
    model = Ref()
    try:
        api.fn('SUModelCreate', [PRef])
        api.fn('SUModelSaveToFile', [Ref, C.c_char_p])
        api.fn('SULoopInputCreate', [PRef])
        api.fn('SULoopInputAddVertexIndex', [Ref, C.c_size_t])
        api.fn('SUFaceCreate', [PRef, C.POINTER(Point), PRef])
        api.fn('SUEntitiesAddFaces', [Ref, C.c_size_t, PRef])
        api.fn('SUGroupCreate', [PRef])
        api.fn('SUEntitiesAddGroup', [Ref, Ref])
        api.fn('SUGroupSetName', [Ref, C.c_char_p])
        api.fn('SUGroupSetTransform', [Ref, C.POINTER(Transform)])
        api.fn('SUMaterialCreate', [PRef])
        api.fn('SUMaterialSetColor', [Ref, C.POINTER(Color)])
        api.fn('SUMaterialSetName', [Ref, C.c_char_p])
        api.fn('SUModelAddMaterials', [Ref, C.c_size_t, PRef])
        api.fn('SUFaceSetFrontMaterial', [Ref, Ref])
        api.fn('SUFaceSetBackMaterial', [Ref, Ref])
        api.fn('SUTextureCreateFromFile', [PRef, C.c_char_p, C.c_double, C.c_double])
        api.fn('SUMaterialSetTexture', [Ref, Ref])
        api.fn('SUImageCreateFromFile', [PRef, C.c_char_p])
        api.fn('SUEntitiesAddImage', [Ref, Ref])
        api.check(api.SUModelCreate(C.byref(model)))
        entities = Ref()
        api.check(api.SUModelGetEntities(model, C.byref(entities)))
        group, nested = Ref(), Ref()
        api.check(api.SUGroupCreate(C.byref(group)))
        api.check(api.SUGroupSetName(group, 'Test cup support'.encode()))
        api.check(api.SUEntitiesAddGroup(entities, group))
        api.check(api.SUGroupGetEntities(group, C.byref(nested)))
        transform = Transform()
        matrix = np.eye(4)
        matrix[0, 0], matrix[0, 3], matrix[2, 3] = -1, 20, 5
        for i, value in enumerate(matrix.ravel(order='F')):
            transform.values[i] = value
        api.check(api.SUGroupSetTransform(group, C.byref(transform)))
        loop, face = Ref(), Ref()
        api.check(api.SULoopInputCreate(C.byref(loop)))
        for i in range(3):
            api.check(api.SULoopInputAddVertexIndex(loop, i))
        vertices = (Point * 3)(Point(0, 0, 0), Point(10, 0, 0), Point(0, 10, 0))
        api.check(api.SUFaceCreate(C.byref(face), vertices, C.byref(loop)))
        api.check(api.SUEntitiesAddFaces(nested, 1, (Ref * 1)(face)))
        materials = []
        for name, color in [('front', Color(255, 0, 0, 255)), ('back', Color(0, 0, 255, 255))]:
            material = Ref()
            api.check(api.SUMaterialCreate(C.byref(material)))
            api.check(api.SUMaterialSetName(material, name.encode()))
            api.check(api.SUMaterialSetColor(material, C.byref(color)))
            if texture_path:
                texture = Ref()
                api.check(api.SUTextureCreateFromFile(C.byref(texture), str(texture_path).encode('utf-8'), 1.0, 1.0))
                api.check(api.SUMaterialSetTexture(material, texture))
            materials.append(material)
        api.check(api.SUModelAddMaterials(model, 2, (Ref * 2)(*materials)))
        api.check(api.SUFaceSetFrontMaterial(face, materials[0]))
        api.check(api.SUFaceSetBackMaterial(face, materials[1]))
        if image_entity:
            image = Ref()
            api.check(api.SUImageCreateFromFile(C.byref(image), str(texture_path).encode('utf-8')))
            api.check(api.SUEntitiesAddImage(entities, image))
        api.check(api.SUModelSaveToFile(model, str(path).encode('utf-8')))
    finally:
        if model.ptr:
            api.SUModelRelease(C.byref(model))
        api.close()


def test_import_requires_real_skp(tmp_path):
    with pytest.raises(ValueError, match='existing .skp'):
        import_skp(tmp_path / 'missing.skp', tmp_path / 'scene.usdc')


@pytest.mark.skipif(os.name != 'nt' or not os.environ.get('SKETCHUP_SDK_DIR'), reason='Requires Windows SketchUp SDK')
def test_sdk_roundtrip_preserves_sides_units_mirror_and_source(tmp_path):
    source = tmp_path / 'minimal.skp'
    sdk = Path(os.environ['SKETCHUP_SDK_DIR'])
    _create_skp(source, sdk)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    output = tmp_path / 'imported.usdc'
    result = import_skp(source, output, sdk_path=sdk)
    assert result['status'] == 'passed'
    assert result['report']['source_unchanged']
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    stage = Usd.Stage.Open(str(output))
    assert UsdGeom.GetStageMetersPerUnit(stage) == 1
    assert UsdGeom.GetStageUpAxis(stage) == 'Z'
    meshes = [UsdGeom.Mesh(p) for p in stage.Traverse() if p.IsA(UsdGeom.Mesh)]
    assert len(meshes) == 2
    assert {m.GetPrim().GetAttribute('su:side').Get() for m in meshes} == {'front', 'back'}
    assert all(not m.GetDoubleSidedAttr().Get() for m in meshes)
    assert len({str(UsdShade.MaterialBindingAPI(m).ComputeBoundMaterial()[0].GetPath()) for m in meshes}) == 2
    for mesh in meshes:
        points = np.asarray(mesh.GetPointsAttr().Get())
        assert np.allclose(points.min(0), [.254, 0, .127])
        assert np.allclose(points.max(0), [.508, .254, .127])
        indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get())
        tri = points[indices]
        normal = np.cross(tri[1] - tri[0], tri[2] - tri[0])
        assert normal @ np.asarray(mesh.GetNormalsAttr().Get())[0] > 0
        assert len(UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Get()) == 3
        assert len(mesh.GetPrim().GetAttribute('su:sourceFaceIds').Get()) == 1
    assert result['report']['hierarchy'][0]['name'] == 'Test cup support'
    assert result['report']['hierarchy'][0]['source_id']
    with pytest.raises(FileExistsError):
        import_skp(source, output, sdk_path=sdk)


@pytest.mark.skipif(os.name != 'nt' or not os.environ.get('SKETCHUP_SDK_DIR'), reason='Requires Windows SketchUp SDK')
def test_textured_import_uses_relative_alpha_assets_and_reports_image_entities(tmp_path):
    source, texture = tmp_path / 'textured.skp', tmp_path / 'source.png'
    pixels = np.full((8, 8, 4), 255, np.uint8)
    pixels[:4, :4, 3] = 0
    Image.fromarray(pixels).save(texture)
    sdk = Path(os.environ['SKETCHUP_SDK_DIR'])
    _create_skp(source, sdk, texture, image_entity=True)
    output = tmp_path / 'textured.usdc'
    result = import_skp(source, output, sdk_path=sdk)
    assert result['status'] == 'needs_review'
    assert any(i['code'] == 'image_entities_omitted' for i in result['report']['issues'])
    stage = Usd.Stage.Open(str(output))
    texture_refs = []
    alpha_connected = []
    for prim in stage.Traverse():
        if not prim.IsA(UsdShade.Shader):
            continue
        shader = UsdShade.Shader(prim)
        if shader.GetIdAttr().Get() == 'UsdUVTexture':
            asset = shader.GetInput('file').Get()
            texture_refs.append(asset)
            assert asset.path.startswith('textured_textures/')
            assert Path(asset.resolvedPath).is_file()
        if shader.GetIdAttr().Get() == 'UsdPreviewSurface':
            alpha_connected.append(shader.GetInput('opacity').HasConnectedSource())
    assert len(texture_refs) == 2
    assert all(alpha_connected)
    meshes = [UsdGeom.Mesh(p) for p in stage.Traverse() if p.IsA(UsdGeom.Mesh)]
    assert len(meshes) == 2
    for mesh in meshes:
        uv = np.asarray(UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Get())
        assert np.isfinite(uv).all()
        assert uv.shape == (3, 2)
