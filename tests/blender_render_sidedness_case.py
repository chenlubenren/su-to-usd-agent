"""Run in Blender to validate cross-parent/world-coordinate sidedness retention."""
from pathlib import Path
import sys,numpy as np
import bpy
from mathutils import Matrix
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from render_sidedness import _write,consolidate_exact_pairs
bpy.ops.wm.read_factory_settings(use_empty=True)

def parent(name,x):
    p=bpy.data.objects.new(name,None);bpy.context.scene.collection.objects.link(p);p.location.x=x;return p

def material(name,color):
    m=bpy.data.materials.new(name);m.use_nodes=True
    m.node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value=(*color,1)
    uv=m.node_tree.nodes.new('ShaderNodeUVMap');uv.uv_map='st'
    return m

p=parent('first parent',5);q=parent('second parent',3);r=parent('single mesh parent',2)
f=material('front',(1,0,0));b=material('back',(0,0,1))
tri=np.array([[0.,0,0],[2,0,0],[0,1,0]]);normal=np.tile([0.,0.,1.],(3,1))
uv=np.array([[0.,0],[1,0],[0,1]]);bu=uv+2
first=_write('front',np.array([tri,tri+np.array([4,0,0]),tri+np.array([12,0,0])]),np.array([normal,normal,normal]),
             {'st':np.array([uv,uv,uv])},[0,0,0],[f],p,Matrix.Translation((-3,0,0)))
second=_write('back',np.array([tri[[0,2,1]]]),np.array([-normal]),
              {'st':np.array([bu[[0,2,1]]])},[0],[b],q,Matrix.Translation((-1,0,0)))
internal=_write('internal pair',np.array([tri+np.array([8,0,0]),tri[[0,2,1]]+np.array([8,0,0])]),
                np.array([normal,-normal]),{'st':np.array([uv,bu[[0,2,1]]])},[0,1],[f,b],r,Matrix.Identity(4))
local_back=_write('local back',np.array([tri[[0,2,1]]+np.array([4,0,0])]),np.array([-normal]),
                  {'st':np.array([bu[[0,2,1]]])},[0],[b],p,Matrix.Translation((-3,0,0)))
bpy.context.view_layer.update()
report=consolidate_exact_pairs([first,second,internal,local_back],{first:False,second:False,internal:False,local_back:False})
assert report['parent_paired_triangles']==1
assert report['residual_paired_triangles']==2
assert report['paired_triangles']==3
paired=[o for o in report['new_objects'] if o not in report['single_sided_remaining']]
assert len(paired)==2
result=next(o for o in paired if o.name.startswith("USD_exact_residual_sides"))
assert result.parent in {p,q,r}
bpy.context.view_layer.update()
assert np.array_equal(np.array(result.matrix_world),np.array(Matrix.Translation((2,0,0))))
assert len(result.data.polygons)==2
positions=np.array([v.co[:] for v in result.data.vertices])
for polygon in result.data.polygons:
    vertices=positions[list(polygon.vertices)];positive=np.cross(vertices[1]-vertices[0],vertices[2]-vertices[0])[2]>0
    expected_front=uv if positive else bu[[0,2,1]]
    expected_back=bu if positive else uv[[0,2,1]]
    for layer,expected in [('st',expected_front),('su_back_st',expected_back)]:
        actual=np.array([result.data.uv_layers[layer].data[i].uv[:] for i in polygon.loop_indices])
        assert np.array_equal(actual,expected),(layer,actual,expected)
    nodes=result.material_slots[polygon.material_index].material.node_tree.nodes
    fc=(1,0,0,1) if positive else (0,0,1,1);bc=(0,0,1,1) if positive else (1,0,0,1)
    assert nodes['front_Principled BSDF'].inputs['Base Color'].default_value[:]==fc
    assert nodes['back_Principled BSDF'].inputs['Base Color'].default_value[:]==bc
    assert nodes['back_UV Map'].uv_map=='su_back_st'
assert len(report['single_sided_remaining'])==1
assert len(report['single_sided_remaining'][0].data.polygons)==1
assert report['single_sided_remaining'][0].parent==p
print('PASS: cross-parent and same-mesh exact reverse pairs; world transforms, distinct side materials, corner UVs, and unmatched faces preserved',flush=True)

# A first pass removes one face and rewrites its neighbor. The neighbor's
# source pair ID must survive that rewrite despite unusable Blender normals.
bpy.ops.wm.read_factory_settings(use_empty=True)
p=parent('local',2);q=parent('other',2);r=parent('different transform',20)
f=material('front',(1,0,0));b=material('back',(0,0,1))
shift=np.array([4,0,0]);wrong=np.tile([.2,0,-.98],(3,1))
a=_write('two fronts',np.array([tri,tri+shift]),np.array([normal,normal]),
         {'st':np.array([uv,uv])},[0,0],[f],p,Matrix.Identity(4))
c=_write('parent back',np.array([tri[[0,2,1]]]),np.array([-normal]),
         {'st':np.array([bu[[0,2,1]]])},[0],[b],p,Matrix.Identity(4))
d=_write('quantized back',np.array([tri[[0,2,1]]+shift]),np.array([wrong]),
         {'st':np.array([bu[[0,2,1]]])},[0],[b],q,Matrix.Identity(4))
e=_write('wrong world',np.array([tri[[0,2,1]]+shift]),np.array([wrong]),
         {'st':np.array([bu[[0,2,1]]])},[0],[b],r,Matrix.Identity(4))
bpy.context.view_layer.update()
report=consolidate_exact_pairs([a,c,d,e],{o:False for o in (a,c,d,e)},
                              {a:np.array([1,2]),c:np.array([1]),d:np.array([2]),e:np.array([2])})
assert report['parent_paired_triangles']==1
assert report['residual_paired_triangles']==1
assert report['paired_triangles']==2
assert report['single_sided_remaining']==[e]
paired=next(o for o in report['new_objects'] if o.name.startswith('USD_exact_residual_sides'))
vertices=np.array([v.co[:] for v in paired.data.vertices])
positive=np.cross(vertices[1]-vertices[0],vertices[2]-vertices[0])[2]>0
for name,expected in [('st',uv if positive else bu[[0,2,1]]),
                      ('su_back_st',bu if positive else uv[[0,2,1]])]:
    actual=np.array([v.uv[:] for v in paired.data.uv_layers[name].data])
    np.testing.assert_array_equal(actual,expected)
print('PASS: source pair IDs survive remainder rewriting; shifted world stays unpaired; side UVs retained',flush=True)

# A rotated parent far from the origin reproduces matrix_local setter drift:
# the first pass must not change a remainder's exact world transform before
# pairing it with the counterpart under another equivalent parent.
bpy.ops.wm.read_factory_settings(use_empty=True)
p=parent('rotated local',0);q=parent('rotated other',0)
parent_matrix=Matrix(((-.3420248031616211,.9396908283233643,0,167.5864715576172),
                      (-.9396908283233643,-.3420248031616211,0,93.41680145263672),
                      (0,0,1,0),(0,0,0,1)))
p.matrix_world=parent_matrix;q.matrix_world=parent_matrix
f=material('front',(1,0,0));b=material('back',(0,0,1))
a=_write('two rotated fronts',np.array([tri,tri+shift]),np.array([normal,normal]),
         {'st':np.array([uv,uv])},[0,0],[f],p,Matrix.Identity(4))
c=_write('rotated parent back',np.array([tri[[0,2,1]]]),np.array([-normal]),
         {'st':np.array([bu[[0,2,1]]])},[0],[b],p,Matrix.Identity(4))
d=_write('rotated other back',np.array([tri[[0,2,1]]+shift]),np.array([-normal]),
         {'st':np.array([bu[[0,2,1]]])},[0],[b],q,Matrix.Identity(4))
for o in (a,c,d):
    o.location=(0,0,0);o.rotation_euler=(0,0,0);o.scale=(1,1,1)
    o.matrix_parent_inverse=Matrix.Identity(4)
bpy.context.view_layer.update()
expected=np.array(a.matrix_world).copy()
assert np.array_equal(expected,np.array(d.matrix_world))
report=consolidate_exact_pairs([a,c,d],{o:False for o in (a,c,d)})
assert report['parent_paired_triangles']==1
assert report['residual_paired_triangles']==1
assert not report['single_sided_remaining']
bpy.context.view_layer.update()
for o in report['new_objects']:
    np.testing.assert_array_equal(np.array(o.matrix_world),expected)
print('PASS: rotated translated parent retains exact transforms through both pairing passes',flush=True)
