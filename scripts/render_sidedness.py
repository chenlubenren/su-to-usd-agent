"""Renderer-only consolidation of exact coincident opposite USD face sides."""
from collections import defaultdict
import bpy
import numpy as np


def _read(obj):
    mesh=obj.data
    if any(len(p.vertices)!=3 for p in mesh.polygons):return None
    points=np.empty(len(mesh.vertices)*3);mesh.vertices.foreach_get('co',points);points=points.reshape(-1,3)
    indices=np.empty(len(mesh.loops),dtype=np.int32);mesh.loops.foreach_get('vertex_index',indices)
    xyz=points[indices].reshape(-1,3,3)
    normals=np.array([x.vector[:] for x in mesh.corner_normals]).reshape(-1,3,3)
    uvs={}
    for layer in mesh.uv_layers:
        uv=np.empty(len(mesh.loops)*2);layer.data.foreach_get('uv',uv);uvs[layer.name]=uv.reshape(-1,3,2)
    mats=np.array([p.material_index for p in mesh.polygons])
    return xyz,normals,uvs,mats


def _write(name,xyz,normals,uvs,mats,materials,parent,matrix,transform_source=None):
    mesh=bpy.data.meshes.new(name)
    mesh.from_pydata(xyz.reshape(-1,3).tolist(),[],np.arange(len(xyz)*3).reshape(-1,3).tolist())
    for mat in materials:mesh.materials.append(mat)
    for poly,index in zip(mesh.polygons,mats):poly.material_index=int(index);poly.use_smooth=True
    for key,data in uvs.items():
        layer=mesh.uv_layers.new(name=key);layer.data.foreach_set('uv',data.reshape(-1).tolist())
    mesh.normals_split_custom_set(normals.reshape(-1,3).tolist())
    obj=bpy.data.objects.new(name,mesh);bpy.context.scene.collection.objects.link(obj)
    obj.parent=parent
    if transform_source is None:
        obj.matrix_local=matrix
    else:
        # matrix_local assignment inverts the evaluated parent and decomposes
        # the result. At large translated/rotated parents this can move an
        # unchanged remainder by micrometres, preventing exact side pairing.
        # Copy the authored transform channels and parent inverse directly.
        assert transform_source.parent==parent
        obj.rotation_mode=transform_source.rotation_mode
        for key in ('location','rotation_euler','rotation_quaternion',
                    'rotation_axis_angle','scale','delta_location',
                    'delta_rotation_euler','delta_rotation_quaternion','delta_scale'):
            setattr(obj,key,getattr(transform_source,key)[:])
        obj.matrix_parent_inverse=transform_source.matrix_parent_inverse.copy()
    return obj


def _clone_shader(source,target,prefix,back=False):
    nodes={}
    for node in source.node_tree.nodes:
        if node.type=='OUTPUT_MATERIAL':continue
        new=target.nodes.new(node.bl_idname);new.name=prefix+node.name
        for prop in node.bl_rna.properties:
            key=prop.identifier
            if prop.is_readonly or key in {'rna_type','name','location','dimensions','parent','select'}:continue
            if prop.type in {'BOOLEAN','INT','FLOAT','STRING','ENUM'}:
                try:setattr(new,key,getattr(node,key))
                except (TypeError,AttributeError,ValueError):pass
        if node.type=='TEX_IMAGE':new.image=node.image
        if node.type=='UVMAP' and back:new.uv_map='su_back_'+node.uv_map
        for old_socket,new_socket in zip(node.inputs,new.inputs):
            if hasattr(old_socket,'default_value'):
                try:new_socket.default_value=old_socket.default_value
                except (TypeError,AttributeError,ValueError):pass
        nodes[node]=new
    result=None
    for link in source.node_tree.links:
        if link.to_node.type=='OUTPUT_MATERIAL':
            if link.to_socket.name=='Surface':result=nodes[link.from_node].outputs[link.from_socket.name]
            continue
        target.links.new(nodes[link.from_node].outputs[link.from_socket.name],nodes[link.to_node].inputs[link.to_socket.name])
    if result is None:raise ValueError('Unsupported USD material without surface')
    return result


def _consolidate_parent_pairs(meshes,double_sided,source_proofs):
    groups=defaultdict(list)
    for obj in meshes:
        if double_sided[obj]:continue
        groups[obj.parent].append(obj)
    paired_materials={};pair_count=0;new_objects=[];modified=[];remove_objects=[]
    def material(front,back):
        key=(front.name,back.name)
        if key not in paired_materials:
            mat=bpy.data.materials.new('USD sides '+str(len(paired_materials)));mat.use_nodes=True
            tree=mat.node_tree;tree.nodes.clear()
            fs=_clone_shader(front,tree,'front_');bs=_clone_shader(back,tree,'back_',True)
            geo=tree.nodes.new('ShaderNodeNewGeometry');mix=tree.nodes.new('ShaderNodeMixShader');out=tree.nodes.new('ShaderNodeOutputMaterial')
            tree.links.new(geo.outputs['Backfacing'],mix.inputs[0]);tree.links.new(fs,mix.inputs[1]);tree.links.new(bs,mix.inputs[2]);tree.links.new(mix.outputs[0],out.inputs['Surface'])
            paired_materials[key]=mat
        return paired_materials[key]
    for parent,objects in groups.items():
        if len(objects)<2:continue
        # Geometry bakes from the importer share identical parent transforms.
        if any(not np.array_equal(np.array(o.matrix_local),np.array(objects[0].matrix_local)) for o in objects):continue
        datas={o:_read(o) for o in objects}
        if any(v is None for v in datas.values()):continue
        faces=defaultdict(list);pairs=[];used=defaultdict(set)
        for obj in objects:
            xyz,normals,uvs,mats=datas[obj]
            for fi,tri in enumerate(xyz):
                vertices=[tuple(v) for v in tri]
                if len(set(vertices))<3:continue
                minimum=min(range(3),key=lambda i:vertices[i]);order=[minimum,(minimum+1)%3,(minimum+2)%3]
                key=tuple(vertices[i] for i in order);reverse=(key[0],key[2],key[1])
                matched=False
                # Several faces can occupy this key. A nonmatching candidate
                # must remain available for a later mesh with the proper side.
                for oi,(ao,ai,aorder) in enumerate(faces.get(reverse,())):
                    if ao==obj:continue
                    border=[vertices.index(tuple(v)) for v in datas[ao][0][ai]]
                    # Blender quantizes imported corner normals (observed
                    # error 0.00036 on unchanged USD faces). Exact coordinate
                    # and opposite-winding keys remain mandatory; 0.001 only
                    # accommodates that small imported-normal quantization.
                    ap=source_proofs.get(ao);bp=source_proofs.get(obj)
                    proven=ap is not None and bp is not None and ap[ai]>0 and ap[ai]==bp[fi]
                    if not proven and not np.allclose(datas[ao][1][ai],-normals[fi][border],atol=1e-3,rtol=0):continue
                    faces[reverse].pop(oi)
                    pairs.append((ao,ai,obj,fi,border));used[ao].add(ai);used[obj].add(fi)
                    matched=True;break
                if not matched:faces[key].append((obj,fi,order))
        if not pairs:continue
        points=[];normals=[];uv_front=[];uv_back=[];indices=[];materials=[];slots={}
        for ao,ai,bo,bi,border in pairs:
            a,b=datas[ao],datas[bo]
            am=ao.material_slots[int(a[3][ai])].material;bm=bo.material_slots[int(b[3][bi])].material
            mat=material(am,bm)
            if mat.name not in slots:slots[mat.name]=len(materials);materials.append(mat)
            points.append(a[0][ai]);normals.append(a[1][ai]);indices.append(slots[mat.name])
            uv_front.append(a[2]['st'][ai] if 'st' in a[2] else np.zeros((3,2)))
            uv_back.append(b[2]['st'][bi][border] if 'st' in b[2] else np.zeros((3,2)))
        created=_write('USD_exact_opposite_sides',np.array(points),np.array(normals),{'st':np.array(uv_front),'su_back_st':np.array(uv_back)},indices,materials,parent,objects[0].matrix_local.copy(),transform_source=objects[0])
        new_objects.append(created);pair_count+=len(pairs)
        for obj,removed in used.items():
            data=datas[obj];keep=np.array([i for i in range(len(data[0])) if i not in removed],int)
            if len(keep):
                replacement=_write(obj.name+'_remaining',data[0][keep],data[1][keep],{k:v[keep] for k,v in data[2].items()},data[3][keep],[s.material for s in obj.material_slots],parent,obj.matrix_local.copy(),transform_source=obj)
                new_objects.append(replacement);modified.append(replacement)
                if obj in source_proofs:source_proofs[replacement]=source_proofs[obj][keep]
            remove_objects.append(obj)
    if remove_objects:bpy.data.batch_remove(ids=remove_objects)
    return {'paired_triangles':pair_count,'material_pairs':len(paired_materials),'new_objects':new_objects,'single_sided_remaining':modified}


def _consolidate_residual_pairs(meshes,source_proofs):
    """Pair leftover single sides across parents and inside one mesh.

    Equal world transforms imply equal local coordinate frames even when the
    hierarchy differs. Keep the first object's parent/local matrix on generated
    objects; no transform baking or position tolerance is introduced.
    """
    from render_pairing import exact_opposite_pairs
    groups=defaultdict(list)
    for obj in meshes:
        groups[tuple(float(v) for row in obj.matrix_world for v in row)].append(obj)
    new_objects=[];remaining=[];remove_objects=[];pair_count=0;paired_materials={}
    def material(front,back):
        key=(front.name,back.name)
        if key not in paired_materials:
            mat=bpy.data.materials.new('USD residual sides '+str(len(paired_materials)));mat.use_nodes=True
            tree=mat.node_tree;tree.nodes.clear()
            fs=_clone_shader(front,tree,'front_');bs=_clone_shader(back,tree,'back_',True)
            geo=tree.nodes.new('ShaderNodeNewGeometry');mix=tree.nodes.new('ShaderNodeMixShader');out=tree.nodes.new('ShaderNodeOutputMaterial')
            tree.links.new(geo.outputs['Backfacing'],mix.inputs[0]);tree.links.new(fs,mix.inputs[1]);tree.links.new(bs,mix.inputs[2]);tree.links.new(mix.outputs[0],out.inputs['Surface'])
            paired_materials[key]=mat
        return paired_materials[key]
    for objects in groups.values():
        datas={o:_read(o) for o in objects}
        datas={o:d for o,d in datas.items() if d is not None}
        objects=list(datas)
        if not objects:continue
        offsets=np.r_[0,np.cumsum([len(datas[o][0]) for o in objects])]
        xyz=np.concatenate([datas[o][0] for o in objects]);ns=np.concatenate([datas[o][1] for o in objects])
        ids=np.concatenate([source_proofs.get(o,np.zeros(len(datas[o][0]),dtype=np.int64)) for o in objects])
        matches=exact_opposite_pairs(xyz,ns,proof_ids=ids)
        del xyz,ns
        if not matches:continue
        used=defaultdict(set);points=[];normals=[];uv_front=[];uv_back=[];indices=[];materials=[];slots={}
        for af,bf,border in matches:
            ax=int(np.searchsorted(offsets,af,side='right')-1);bx=int(np.searchsorted(offsets,bf,side='right')-1)
            ao,bo=objects[ax],objects[bx];ai,bi=af-offsets[ax],bf-offsets[bx]
            a,b=datas[ao],datas[bo]
            am=ao.material_slots[int(a[3][ai])].material;bm=bo.material_slots[int(b[3][bi])].material
            mat=material(am,bm)
            if mat.name not in slots:slots[mat.name]=len(materials);materials.append(mat)
            points.append(a[0][ai]);normals.append(a[1][ai]);indices.append(slots[mat.name])
            uv_front.append(a[2]['st'][ai] if 'st' in a[2] else np.zeros((3,2)))
            uv_back.append(b[2]['st'][bi][border] if 'st' in b[2] else np.zeros((3,2)))
            used[ao].add(int(ai));used[bo].add(int(bi))
        primary=next(iter(used))
        created=_write('USD_exact_residual_sides',np.array(points),np.array(normals),
                       {'st':np.array(uv_front),'su_back_st':np.array(uv_back)},indices,materials,
                       primary.parent,primary.matrix_local.copy(),transform_source=primary)
        new_objects.append(created);pair_count+=len(matches)
        for obj,removed in used.items():
            data=datas[obj];keep=np.array([i for i in range(len(data[0])) if i not in removed],int)
            if len(keep):
                replacement=_write(obj.name+'_remaining',data[0][keep],data[1][keep],
                    {k:v[keep] for k,v in data[2].items()},data[3][keep],
                    [s.material for s in obj.material_slots],obj.parent,obj.matrix_local.copy(),transform_source=obj)
                new_objects.append(replacement);remaining.append(replacement)
                if obj in source_proofs:source_proofs[replacement]=source_proofs[obj][keep]
            remove_objects.append(obj)
    removed=set(remove_objects)
    remaining.extend(o for o in meshes if o not in removed)
    if remove_objects:bpy.data.batch_remove(ids=remove_objects)
    return {'paired_triangles':pair_count,'material_pairs':len(paired_materials),
            'new_objects':new_objects,'single_sided_remaining':remaining}


def consolidate_exact_pairs(meshes,double_sided,source_proofs=None):
    source_proofs=dict(source_proofs or {})
    first=_consolidate_parent_pairs(meshes,double_sided,source_proofs)
    bpy.context.view_layer.update()  # Resolve new remainder objects' world transforms.
    created=set(first['new_objects']);unpaired=set(first['single_sided_remaining'])
    alive=list(bpy.context.scene.objects)
    singles=[o for o in alive if o.type=='MESH' and
             (o in unpaired or (o not in created and o in double_sided and not double_sided[o]))]
    second=_consolidate_residual_pairs(singles,source_proofs)
    alive=set(bpy.context.scene.objects)
    return {'paired_triangles':first['paired_triangles']+second['paired_triangles'],
            'parent_paired_triangles':first['paired_triangles'],
            'residual_paired_triangles':second['paired_triangles'],
            'material_pairs':first['material_pairs']+second['material_pairs'],
            'new_objects':[o for o in first['new_objects'] if o in alive]+second['new_objects'],
            'single_sided_remaining':second['single_sided_remaining']}
