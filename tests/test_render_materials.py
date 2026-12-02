from pathlib import Path
import sys
import pytest
from pxr import Usd, UsdShade, Sdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from render_materials import preview_opacity_facts


def material(stage, name, opacity):
    mat = UsdShade.Material.Define(stage, '/' + name)
    shader = UsdShade.Shader.Define(stage, '/' + name + '/Surface')
    shader.CreateIdAttr('UsdPreviewSurface')
    shader.CreateInput('opacity', Sdf.ValueTypeNames.Float).Set(opacity)
    mat.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), 'surface')
    return shader


def test_numeric_opacity_is_not_lost_as_transmission():
    stage = Usd.Stage.CreateInMemory()
    material(stage, 'glass', .1)
    material(stage, 'opaque', 1)
    facts = preview_opacity_facts(stage)
    assert facts['glass']['value'] == pytest.approx(.1)
    assert facts['opaque'] == {'value': 1}


def test_texture_connection_overrides_fallback_and_keeps_scale_bias():
    stage = Usd.Stage.CreateInMemory()
    shader = material(stage, 'water', .9)
    texture = UsdShade.Shader.Define(stage, '/water/Texture')
    texture.CreateIdAttr('UsdUVTexture')
    texture.CreateInput('file', Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath('water.png'))
    texture.CreateInput('scale', Sdf.ValueTypeNames.Float4).Set((1, 1, 1, .35))
    texture.CreateInput('bias', Sdf.ValueTypeNames.Float4).Set((0, 0, 0, .05))
    shader.GetInput('opacity').ConnectToSource(texture.ConnectableAPI(), 'a')
    facts = preview_opacity_facts(stage)['water']
    assert facts['value'] == pytest.approx(.9)
    assert facts['texture']['scale'] == pytest.approx(.35)
    assert facts['texture']['bias'] == pytest.approx(.05)
    assert facts['texture']['file'] == 'water.png'


def test_unknown_opacity_network_fails_instead_of_silently_turning_opaque():
    stage = Usd.Stage.CreateInMemory()
    shader = material(stage, 'glass', .1)
    node = UsdShade.Shader.Define(stage, '/glass/Unknown')
    node.CreateIdAttr('Unsupported')
    shader.GetInput('opacity').ConnectToSource(node.ConnectableAPI(), 'a')
    with pytest.raises(ValueError, match='Unsupported USD opacity'):
        preview_opacity_facts(stage)
