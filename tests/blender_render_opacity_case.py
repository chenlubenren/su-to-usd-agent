"""Run in Blender: numeric and textured opacity survive the real USD importer.

Usage: blender -b --python this_file -- path/to/python-with-pxr
"""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import bpy

scripts = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(scripts))
from render_materials import restore_preview_opacity

python = sys.argv[sys.argv.index('--') + 1]
with tempfile.TemporaryDirectory(prefix='usd-opacity-regression-') as directory:
    folder = Path(directory)
    texture = bpy.data.images.new('alpha_fixture', 2, 2, alpha=True)
    texture.pixels[:] = [1, 1, 1, .5] * 4
    texture.filepath_raw = str(folder / 'alpha.png')
    texture.file_format = 'PNG'
    texture.save()
    code = '''
import sys,json
from pathlib import Path
from pxr import Usd,UsdGeom,UsdShade,Sdf
sys.path.insert(0,sys.argv[2])
from render_materials import preview_opacity_facts
f=Path(sys.argv[1]);s=Usd.Stage.CreateNew(str(f/'test.usda'))
root=UsdGeom.Xform.Define(s,'/World');s.SetDefaultPrim(root.GetPrim())
for n,alpha in [('numeric',.1),('textured',.9)]:
 m=UsdShade.Material.Define(s,'/World/'+n)
 sh=UsdShade.Shader.Define(s,'/World/'+n+'/Surface');sh.CreateIdAttr('UsdPreviewSurface')
 sh.CreateInput('opacity',Sdf.ValueTypeNames.Float).Set(alpha)
 sh.CreateInput('diffuseColor',Sdf.ValueTypeNames.Color3f).Set((.2,.5,.8))
 m.CreateSurfaceOutput().ConnectToSource(sh.ConnectableAPI(),'surface')
 if n=='textured':
  t=UsdShade.Shader.Define(s,'/World/'+n+'/Texture');t.CreateIdAttr('UsdUVTexture')
  t.CreateInput('file',Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(str(f/'alpha.png')))
  t.CreateInput('scale',Sdf.ValueTypeNames.Float4).Set((1,1,1,.4))
  t.CreateInput('bias',Sdf.ValueTypeNames.Float4).Set((0,0,0,.05))
  sh.GetInput('opacity').ConnectToSource(t.ConnectableAPI(),'a')
 mesh=UsdGeom.Mesh.Define(s,'/World/'+n+'Mesh');mesh.CreatePointsAttr([(0,0,0),(1,0,0),(0,1,0)]);mesh.CreateFaceVertexCountsAttr([3]);mesh.CreateFaceVertexIndicesAttr([0,1,2]);UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(m)
s.GetRootLayer().Save();(f/'facts.json').write_text(json.dumps(preview_opacity_facts(s)))
'''
    subprocess.run([python, '-c', code, str(folder), str(scripts)], check=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.usd_import(filepath=str(folder / 'test.usda'))
    report = restore_preview_opacity(bpy, json.loads((folder / 'facts.json').read_text()))
    numeric = bpy.data.materials['numeric'].node_tree.nodes['Principled BSDF']
    assert abs(numeric.inputs['Alpha'].default_value - .1) < 1e-6
    assert numeric.inputs['Transmission Weight'].default_value == 0
    if 'Weight' in numeric.inputs:
        assert numeric.inputs['Weight'].default_value == 1
    textured = bpy.data.materials['textured'].node_tree.nodes['Principled BSDF']
    alpha_node = textured.inputs['Alpha'].links[0].from_node
    assert alpha_node.operation == 'MULTIPLY_ADD'
    assert abs(alpha_node.inputs[1].default_value - .4) < 1e-6
    assert abs(alpha_node.inputs[2].default_value - .05) < 1e-6
    assert alpha_node.inputs[0].links[0].from_socket.name == 'Alpha'
    assert textured.inputs['Transmission Weight'].default_value == 0
    assert report['numeric'] == 1 and report['textured'] == 1
print('USD_OPACITY_IMPORT_REGRESSION_PASSED')
