"""Run in Blender: prove and repair reset-mesh import decomposition loss."""
from pathlib import Path
import json,math,sys,tempfile
import numpy as np
import bpy
from mathutils import Matrix
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from render_path_binding import corner_signature,resolve_mesh_path,restore_imported_reset_transform

bpy.ops.wm.read_factory_settings(use_empty=True)
source_path='/Model/RevisionEntities/item/mesh'
suffix='/item/mesh'
corners=[[0.,0.,0.],[1.,0.,0.],[0.,1.,0.]]
signature=corner_signature([3],corners)
matrix=np.array([[-2.220446049250313e-16,-1.0000000000000002,0,0],
                 [1.0000000000000002,-2.220446049250313e-16,0,0],
                 [0,0,1,0],[-128.5009117126465,-11.818805694580078,0,1]])
matrix_text='('+','.join('('+','.join(repr(float(v)) for v in row)+')' for row in matrix)+')'
text='''#usda 1.0
(
 defaultPrim="Model"
 metersPerUnit=1
 upAxis="Z"
)
def Xform "Model" {
 def "RevisionEntities" {
  def Xform "item" {
   def Mesh "mesh" {
    point3f[] points=[(0,0,0),(1,0,0),(0,1,0)]
    int[] faceVertexCounts=[3]
    int[] faceVertexIndices=[0,1,2]
    matrix4d xformOp:transform=MATRIX
    uniform token[] xformOpOrder=["!resetXformStack!","xformOp:transform"]
   }
  }
 }
}
'''.replace('MATRIX',matrix_text)
with tempfile.TemporaryDirectory() as folder:
    source=Path(folder)/'reset.usda';source.write_text(text,encoding='utf8')
    bpy.ops.wm.usd_import(filepath=str(source),merge_parent_xform=False)
obj=next(o for o in bpy.context.scene.objects if o.type=='MESH')
binding={source_path:{'corner_signature':signature,'matrix':matrix.tolist(),
                      'reset_xform_stack':True,'static_local_transform':True}}
sidedness={source_path:False}
before=np.asarray(obj.matrix_world).T.copy()
assert not np.array_equal(before.astype('<f4'),matrix.astype('<f4'))
try:resolve_mesh_path(suffix,'/Model',sidedness,binding,signature,before)
except ValueError as e:assert 'transform' in str(e)
else:raise AssertionError('Original strict transform check must reject importer loss')
proof=restore_imported_reset_transform(bpy,obj,suffix,sidedness,binding,signature)
assert proof and np.array_equal(np.asarray(obj.matrix_world).T.astype('<f4'),matrix.astype('<f4'))
assert resolve_mesh_path(suffix,'/Model',sidedness,binding,signature,np.asarray(obj.matrix_world).T)==(source_path,True)
assert np.array_equal(np.array([v.co[:] for v in obj.data.vertices]),corners)
print('PASS: actual reset USD import reproduces Euler loss; exact float32 source matrix restored without touching geometry',flush=True)

def object_for(matrix):
    mesh=bpy.data.meshes.new('negative mesh');mesh.from_pydata(corners,[],[(0,1,2)])
    child=bpy.data.objects.new('negative mesh',mesh);bpy.context.scene.collection.objects.link(child)
    child.parent=obj.parent;child.matrix_world=Matrix(np.asarray(matrix).T.tolist());bpy.context.view_layer.update()
    return child

def rejected(child,bindings=binding,signature_value=signature,sides=sidedness):
    before=np.asarray(child.matrix_world).copy()
    try:restore_imported_reset_transform(bpy,child,suffix,sides,bindings,signature_value)
    except ValueError:pass
    else:raise AssertionError('Unproven transform accepted')
    assert np.array_equal(np.asarray(child.matrix_world),before)

moved=object_for(matrix);moved.location.x+=.01;bpy.context.view_layer.update();rejected(moved)
wrong_rotation=object_for(matrix);wrong_rotation.rotation_euler.z+=.001;bpy.context.view_layer.update();rejected(wrong_rotation)
rejected(object_for(matrix),signature_value=corner_signature([3],[corners[0],corners[2],corners[1]]))
rejected(object_for(matrix),sides={**sidedness,'/Other/item/mesh':False})
rejected(object_for(matrix),bindings={source_path:{**binding[source_path],'reset_xform_stack':False}})
rejected(object_for(matrix),bindings={source_path:{**binding[source_path],'static_local_transform':False}})
print('PASS: moved/rotated import, reversed corners, ambiguous suffix, non-reset and animated sources rejected',flush=True)

theta=-math.pi/2+.00123456789;c=math.cos(theta);s=math.sin(theta);near=matrix.copy();near[:2,:2]=[[c,s],[-s,c]]
near_obj=object_for(near);near_binding={source_path:{**binding[source_path],'matrix':near.tolist()}}
restore_imported_reset_transform(bpy,near_obj,suffix,sidedness,near_binding,signature)
assert np.array_equal(np.asarray(near_obj.matrix_world).T.astype('<f4'),near.astype('<f4'))
assert not np.array_equal(np.asarray(near_obj.matrix_world).T.astype('<f4'),matrix.astype('<f4'))
assert resolve_mesh_path(suffix,'/Model',sidedness,near_binding,signature,np.asarray(near_obj.matrix_world).T)==(source_path,True)
print('PASS: legitimate nearby source rotation preserved; no snapping to cardinal axes',flush=True)
