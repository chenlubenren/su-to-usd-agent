"""Render an actual USD with authored lights and an authored or external camera.

Run Blender in background with --python this_file -- --source ... --output ...
Inspection mode alone adds a temporary review camera/daylight, never edits USD.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0,str(Path(__file__).resolve().parent))
from render_source_proofs import load_source_pair_proofs,bind_source_pair_proof
from render_materials import restore_preview_opacity
from render_camera import load_camera,create_camera
from render_path_binding import corner_signature,resolve_mesh_path,restore_imported_reset_transform

p=argparse.ArgumentParser()
p.add_argument('--source',required=True)
p.add_argument('--output',required=True)
p.add_argument('--inspect',action='store_true')
p.add_argument('--direction',default='1,-1,1.2')
p.add_argument('--bounds')
p.add_argument('--width',type=int,default=1400)
p.add_argument('--samples',type=int,default=16)
p.add_argument('--usd-python',help='Python interpreter with pxr installed; defaults to SU_USD_PYTHON or python on PATH')
p.add_argument('--camera-file',help='External saved camera JSON; creates a camera only in the render copy')
p.add_argument('--camera-name',help='Exact saved camera name or original prim path in --camera-file')
a=p.parse_args(sys.argv[sys.argv.index('--')+1:])
if bool(a.camera_file)!=bool(a.camera_name):p.error('--camera-file and --camera-name must be supplied together')
if a.inspect and a.camera_file:p.error('--inspect cannot be combined with an external saved camera')
source_digest=hashlib.sha256(Path(a.source).read_bytes()).hexdigest()
external_camera=None
if a.camera_file:external_camera=load_camera(a.camera_file,a.camera_name,source_digest)
usd_python=a.usd_python or os.environ.get('SU_USD_PYTHON') or shutil.which('python')
if not usd_python:raise RuntimeError('A Python interpreter with pxr is required for faithful USD sidedness')
facts_code="""import json,sys
from pxr import Usd,UsdGeom,UsdLux
s=Usd.Stage.Open(sys.argv[1])
sys.path.insert(0,sys.argv[3])
from render_source_proofs import save_source_pair_proofs
from render_materials import preview_opacity_facts
from render_path_binding import source_mesh_bindings
proof_report=save_source_pair_proofs(s,sys.argv[2])
domes=[]
for p in s.Traverse():
    if p.IsA(UsdLux.DomeLight):
        light=UsdLux.DomeLight(p)
        texture=light.GetTextureFileAttr().Get()
        if not texture or not texture.path:
            domes.append({'path':str(p.GetPath()),'color':list(light.GetColorAttr().Get()),'intensity':light.GetIntensityAttr().Get(),'exposure':light.GetExposureAttr().Get()})
print(json.dumps({'sidedness':{str(p.GetPath()):bool(UsdGeom.Mesh(p).GetDoubleSidedAttr().Get()) for p in s.Traverse() if p.IsA(UsdGeom.Mesh)},'default_prim':str(s.GetDefaultPrim().GetPath()) if s.GetDefaultPrim() else '', 'source_pair_proofs':proof_report,'constant_domes':domes,'preview_opacity':preview_opacity_facts(s),'mesh_bindings':source_mesh_bindings(s)}))
"""
with tempfile.TemporaryDirectory(prefix='usd-render-proofs-') as proof_directory:
    proof_path=Path(proof_directory)/'pairs.npz'
    facts=subprocess.run([usd_python,'-c',facts_code,str(Path(a.source).resolve()),str(proof_path),str(Path(__file__).resolve().parent)],capture_output=True,text=True,encoding='utf-8')
    if facts.returncode:raise RuntimeError('USD sidedness inspection failed: '+facts.stderr[-1200:])
    usd_facts=json.loads(facts.stdout)
    source_pair_proofs=load_source_pair_proofs(proof_path)
double_sided=usd_facts['sidedness']
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.wm.usd_import(filepath=str(Path(a.source).resolve()),merge_parent_xform=False)
s=bpy.context.scene
# Blender does not create a World for an untextured USD DomeLight after an
# empty reset. Restore the authored constant radiance, including exposure.
if not s.world and usd_facts['constant_domes']:
    radiance=[sum(d['color'][i]*d['intensity']*2**d['exposure'] for d in usd_facts['constant_domes']) for i in range(3)]
    world=bpy.data.worlds.new('Authored USD dome');world.use_nodes=True
    world.node_tree.nodes['Background'].inputs['Color'].default_value=(*radiance,1)
    world.node_tree.nodes['Background'].inputs['Strength'].default_value=1
    s.world=world
# Blender maps numeric USD opacity to transmission rather than Alpha. Restore
# the original scalar or texture alpha before the exact-sidedness adapter.
opacity_report=restore_preview_opacity(bpy,usd_facts['preview_opacity'])
meshes=[o for o in s.objects if o.type=='MESH']
# Cycles does not honor USD doubleSided=false on coincident front/back meshes.
# Add a renderer-only transparent backface branch, preserving original USD data.
single_materials={};single_count=0;object_sidedness={};object_proofs={};unbound_proofs=[];recovered_mesh_paths=[]
for obj in meshes:
    chain=[];node=obj
    while node is not None:
        # USD identifiers cannot contain dots; Blender adds .001 for duplicates.
        chain.append(node.name.split('.')[0]);node=node.parent
    path='/'+'/'.join(reversed(chain))
    signature=None
    transform_repair=None
    if path not in double_sided and usd_facts['default_prim']+path not in double_sided:
        points=np.empty(len(obj.data.vertices)*3);obj.data.vertices.foreach_get('co',points)
        indices=np.empty(len(obj.data.loops),dtype=np.int32);obj.data.loops.foreach_get('vertex_index',indices)
        signature=corner_signature([len(p.vertices) for p in obj.data.polygons],points.reshape(-1,3)[indices])
        transform_repair=restore_imported_reset_transform(bpy,obj,path,double_sided,usd_facts['mesh_bindings'],signature)
    imported_path=path
    path,recovered=resolve_mesh_path(path,usd_facts['default_prim'],double_sided,usd_facts['mesh_bindings'],signature,np.asarray(obj.matrix_world).T)
    if recovered:
        recovery={'imported_path':imported_path,'source_path':path,'ordered_corner_signature':signature,'world_transform_verified':True}
        if transform_repair:recovery['transform_repair']=transform_repair
        recovered_mesh_paths.append(recovery)
    object_sidedness[obj]=double_sided[path]
    if path in source_pair_proofs:
        mesh=obj.data
        proof=None
        if all(len(p.vertices)==3 for p in mesh.polygons):
            points=np.empty(len(mesh.vertices)*3);mesh.vertices.foreach_get('co',points)
            indices=np.empty(len(mesh.loops),dtype=np.int32);mesh.loops.foreach_get('vertex_index',indices)
            xyz=points.reshape(-1,3)[indices].reshape(-1,3,3)
            proof=bind_source_pair_proof(source_pair_proofs[path],xyz)
        if proof is not None:object_proofs[obj]=proof
        else:unbound_proofs.append(path)
sys.path.insert(0,str(Path(__file__).resolve().parent))
from render_sidedness import consolidate_exact_pairs
proof_bound_meshes=len(object_proofs)
pair_report=consolidate_exact_pairs(meshes,object_sidedness,object_proofs)
meshes=[o for o in s.objects if o.type=='MESH']
new_objects=set(pair_report['new_objects']);single_remaining=set(pair_report['single_sided_remaining'])
for obj in meshes:
    if obj in new_objects:
        if obj not in single_remaining:continue
    elif object_sidedness[obj]:continue
    single_count+=1
    for slot in obj.material_slots:
        original=slot.material
        if original is None:continue
        key=original.name
        if key not in single_materials:
            mat=original.copy();mat.name=key+'_usd_single_sided'
            nodes,links=mat.node_tree.nodes,mat.node_tree.links
            output=next(n for n in nodes if n.type=='OUTPUT_MATERIAL' and n.is_active_output)
            surface=output.inputs['Surface']
            if not surface.is_linked:raise RuntimeError('Material has no surface shader: '+key)
            shader=surface.links[0].from_socket
            geometry=nodes.new('ShaderNodeNewGeometry');transparent=nodes.new('ShaderNodeBsdfTransparent')
            mix=nodes.new('ShaderNodeMixShader')
            links.new(geometry.outputs['Backfacing'],mix.inputs[0])
            links.new(shader,mix.inputs[1]);links.new(transparent.outputs[0],mix.inputs[2])
            links.new(mix.outputs[0],surface)
            single_materials[key]=mat
        slot.link='OBJECT';slot.material=single_materials[key]
bounds=[o.matrix_world@Vector(c) for o in meshes for c in o.bound_box]
lo=Vector([min(v[i] for v in bounds) for i in range(3)])
hi=Vector([max(v[i] for v in bounds) for i in range(3)])
if a.bounds:lo,hi=map(Vector,json.loads(Path(a.bounds).read_text(encoding='utf-8')))
size=max(hi-lo); center=(lo+hi)*.5
cameras=[o for o in s.objects if o.type=='CAMERA']
lights=[o for o in s.objects if o.type=='LIGHT']
if a.inspect:
    cam=bpy.data.objects.new('Inspection camera',bpy.data.cameras.new('Inspection camera'))
    s.collection.objects.link(cam)
    direction=Vector([float(x) for x in a.direction.split(',')]).normalized()
    cam.location=center+direction*size*2.5
    cam.rotation_euler=(center-cam.location).to_track_quat('-Z','Y').to_euler()
    cam.data.type='ORTHO';cam.data.clip_end=max(size*20,100)
    cam.data.ortho_scale=size*1.45
    sun=bpy.data.objects.new('Inspection sun',bpy.data.lights.new('Inspection sun','SUN'))
    s.collection.objects.link(sun);sun.data.energy=2.5
    sun.rotation_euler=(math.radians(25),math.radians(-20),math.radians(-25))
    world=bpy.data.worlds.new('Inspection world');world.use_nodes=True
    world.node_tree.nodes['Background'].inputs['Color'].default_value=(.65,.70,.78,1)
    world.node_tree.nodes['Background'].inputs['Strength'].default_value=.6
    s.world=world
else:
    if not lights and not s.world:raise ValueError('Final USD has no authored illumination')
    if external_camera:
        cam=create_camera(bpy,s,external_camera[0],external_camera[1])
    else:
        if not cameras:raise ValueError('Final USD has no saved camera; provide --camera-file and --camera-name')
        cam=next((c for c in cameras if 'Initial' in c.name),cameras[0])
s.camera=cam
s.render.engine='CYCLES';s.cycles.samples=a.samples;s.cycles.use_denoising=True
s.cycles.max_bounces=4;s.cycles.transparent_max_bounces=64
s.render.threads_mode='FIXED';s.render.threads=6
s.render.resolution_x=a.width;s.render.resolution_y=round(a.width*.75)
s.render.resolution_percentage=100;s.render.image_settings.file_format='PNG'
s.view_settings.view_transform='AgX'
dest=Path(a.output).resolve();dest.parent.mkdir(parents=True,exist_ok=True)
s.render.filepath=str(dest)
bpy.ops.render.render(write_still=True)
if hashlib.sha256(Path(a.source).read_bytes()).hexdigest()!=source_digest:
    raise RuntimeError('USD changed during rendering; preview must be regenerated')
dest.with_suffix('.render.json').write_text(json.dumps({'source':str(Path(a.source).resolve()),'source_sha256':source_digest,'mode':'inspection' if a.inspect else 'authored_lighting_external_camera' if external_camera else 'authored','camera':cam.name,'external_camera':external_camera[2] if external_camera else None,'mesh_objects':len(meshes),'single_sided_meshes':single_count,'recovered_mesh_paths':recovered_mesh_paths,'paired_triangles':pair_report['paired_triangles'],'source_pair_proofs':{**usd_facts['source_pair_proofs'],'bound_meshes':proof_bound_meshes,'unbound_mesh_paths':unbound_proofs},'sidedness':'Renderer-only pairing keeps exact coincident positions, opposite winding, separate side materials and UVs. Unchanged imported meshes may use their unique source USD pair IDs when Blender quantizes corner normals. Source evidence requires identical transforms and exact opposite normals; unproven pairs retain the existing 0.001 normal tolerance. Source USD is unchanged.','preview_opacity':opacity_report,'authored_lights':len(lights),'authored_constant_domes':len(usd_facts['constant_domes']),'image':dest.name},indent=2),encoding='utf-8')
