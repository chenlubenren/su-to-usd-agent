from pathlib import Path
import hashlib

import numpy as np
import pytest
from PIL import Image
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade, Vt

from su_usd.geometry import apply_plan


def stage_fixture(tmp_path):
    path = tmp_path / 'source.usdc'
    stage = Usd.Stage.CreateNew(str(path))
    root = UsdGeom.Xform.Define(stage, '/World')
    stage.SetDefaultPrim(root.GetPrim())
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    UsdGeom.SetStageUpAxis(stage, 'Z')
    return stage, path


def plane(stage, name, x0=0, x1=1, z=0, n=1):
    mesh = UsdGeom.Mesh.Define(stage, '/World/' + name)
    points = np.array([[x0 + (x1 - x0) * x/n, y/n, z] for y in range(n+1) for x in range(n+1)], np.float32)
    faces = []
    for y in range(n):
        for x in range(n):
            a=y*(n+1)+x
            faces.extend([[a,a+1,a+n+2],[a,a+n+2,a+n+1]])
    indices=np.asarray(faces,np.int32)
    mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(points))
    mesh.CreateFaceVertexIndicesAttr(Vt.IntArray.FromNumpy(indices.ravel()))
    mesh.CreateFaceVertexCountsAttr(Vt.IntArray.FromNumpy(np.full(len(faces),3,np.int32)))
    mesh.CreateSubdivisionSchemeAttr('none')
    mesh.CreateDoubleSidedAttr(True)
    mesh.CreateNormalsAttr(Vt.Vec3fArray.FromNumpy(np.tile([0.,0.,1.], (len(faces)*3,1)).astype(np.float32)))
    mesh.SetNormalsInterpolation('faceVarying')
    uv=UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('st',Sdf.ValueTypeNames.TexCoord2fArray,'faceVarying')
    uv.Set(Vt.Vec2fArray.FromNumpy(points[indices.ravel(),:2]))
    return mesh


def manifest_for(stage, path, roles=None):
    stage.GetRootLayer().Save()
    roles=roles or {}
    return {'source_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'objects':[
        {'object_id':p.GetName(),'name':p.GetName(),'prim_path':str(p.GetPath()),'mesh_paths':[str(p.GetPath())],
         'role':roles.get(p.GetName(),'decoration'),'protected':False}
        for p in stage.Traverse() if p.IsA(UsdGeom.Mesh)]}


def run(tmp_path,path,manifest,actions):
    return apply_plan(path,tmp_path/'result.usdc',manifest,{'source_sha256':manifest['source_sha256'],'actions':actions})


def action(kind, obj=None, parameters=None, **kwargs):
    return {'action':kind,'object_id':obj,'reason':'Explicit test review','parameters':parameters or {},**kwargs}


def test_single_face_floor_is_unchanged(tmp_path):
    stage,path=stage_fixture(tmp_path)
    mesh=plane(stage,'floor')
    before=list(mesh.GetPointsAttr().Get())
    manifest=manifest_for(stage,path,{'floor':'structure'})
    digest=manifest['source_sha256']
    report=run(tmp_path,path,manifest,[])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'))
    assert list(UsdGeom.Mesh(result.GetPrimAtPath('/World/floor')).GetPointsAttr().Get())==before
    assert report['before']==report['after']
    assert hashlib.sha256(path.read_bytes()).hexdigest()==digest


def test_protected_object_cannot_be_deleted(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'cup');plane(stage,'floor',z=-1)
    manifest=manifest_for(stage,path,{'cup':'interaction'})
    with pytest.raises(ValueError,match='Protected'):
        run(tmp_path,path,manifest,[action('remove_object','cup',{'confirmed':True})])
    assert not (tmp_path/'result.usdc').exists()


def test_unknown_deletion_requires_confirmation(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'label');plane(stage,'floor',z=-1)
    manifest=manifest_for(stage,path,{'label':'unknown'})
    with pytest.raises(ValueError,match='confirmed'):
        run(tmp_path,path,manifest,[action('remove_object','label')])


def test_source_hash_rejects_stale_plan(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'floor')
    manifest=manifest_for(stage,path);manifest['source_sha256']='0'*64
    with pytest.raises(ValueError,match='hash mismatch'):
        run(tmp_path,path,manifest,[])


def test_coplanar_difference_preserves_uv_and_real_slope(tmp_path):
    stage,path=stage_fixture(tmp_path)
    target=plane(stage,'green',x0=0,x1=2)
    cover=plane(stage,'grey',x0=1,x1=2)
    ramp=plane(stage,'ramp',x0=3,x1=4)
    ramp.GetPointsAttr().Set([Gf.Vec3f(p[0],p[1],p[1]*.2) for p in ramp.GetPointsAttr().Get()])
    old_ramp=np.asarray(ramp.GetPointsAttr().Get()).copy()
    manifest=manifest_for(stage,path,{'green':'structure','grey':'structure','ramp':'structure'})
    report=run(tmp_path,path,manifest,[action('repair_coplanar_region','green',{'occluder_object_ids':['grey']})])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'));mesh=UsdGeom.Mesh(result.GetPrimAtPath('/World/green'))
    p=np.asarray(mesh.GetPointsAttr().Get());ix=np.asarray(mesh.GetFaceVertexIndicesAttr().Get())
    uv=np.asarray(UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Get())
    assert np.allclose(uv,p[ix,:2])
    assert p[:,0].max()<=1+1e-6
    assert report['actions'][0]['meshes'][0]['removed_projected_area_m2']==pytest.approx(1)
    assert np.array_equal(np.asarray(UsdGeom.Mesh(result.GetPrimAtPath('/World/ramp')).GetPointsAttr().Get()),old_ramp)


def test_non_coplanar_repair_rejected_without_output(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'floor');plane(stage,'other',z=1)
    manifest=manifest_for(stage,path)
    with pytest.raises(ValueError,match='coplanar'):
        run(tmp_path,path,manifest,[action('repair_coplanar_region','floor',{'occluder_object_ids':['other']})])
    assert not (tmp_path/'result.usdc').exists()


def test_strip_text_texture_preserves_object_and_source_image(tmp_path):
    stage,path=stage_fixture(tmp_path);mesh=plane(stage,'cup')
    image=tmp_path/'text.png';Image.new('RGB',(8,8),'white').save(image);before=image.read_bytes()
    mat=UsdShade.Material.Define(stage,'/World/Materials/Letters')
    surface=UsdShade.Shader.Define(stage,str(mat.GetPath())+'/Surface');surface.CreateIdAttr('UsdPreviewSurface')
    texture=UsdShade.Shader.Define(stage,str(mat.GetPath())+'/Text');texture.CreateIdAttr('UsdUVTexture')
    texture.CreateInput('file',Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath('text.png'));texture.CreateOutput('rgb',Sdf.ValueTypeNames.Float3)
    surface.CreateInput('diffuseColor',Sdf.ValueTypeNames.Color3f).ConnectToSource(texture.ConnectableAPI(),'rgb')
    surface.CreateOutput('surface',Sdf.ValueTypeNames.Token);mat.CreateSurfaceOutput().ConnectToSource(surface.ConnectableAPI(),'surface')
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(mat)
    manifest=manifest_for(stage,path,{'cup':'interaction'})
    report=run(tmp_path,path,manifest,[action('strip_text_material',parameters={'color':[.2,.3,.4],'confirmed':True},material_path=str(mat.GetPath()))])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'))
    assert result.GetPrimAtPath('/World/cup')
    assert not any(a.GetTypeName()==Sdf.ValueTypeNames.Asset and a.Get() for p in result.Traverse() for a in p.GetAttributes())
    assert image.read_bytes()==before
    assert report['actions'][0]['removed_asset_references']


def test_remove_text_model_only_explicit_complete_object(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'letters');plane(stage,'wall',z=-1)
    manifest=manifest_for(stage,path,{'wall':'structure'})
    report=run(tmp_path,path,manifest,[action('remove_text_geometry','letters',{'confirmed':True})])
    assert [o['object_id'] for o in report['objects']]==['wall']
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'));assert not result.GetPrimAtPath('/World/letters')


def test_attribute_aware_simplification_reduces_grid_preserving_boundaries(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'table',n=14)
    manifest=manifest_for(stage,path)
    report=run(tmp_path,path,manifest,[action('simplify_mesh','table',{'ratio':.35,'max_error_m':.001})])
    assert report['after']['triangles']<report['before']['triangles']
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'));mesh=UsdGeom.Mesh(result.GetPrimAtPath('/World/table'))
    points=np.asarray(mesh.GetPointsAttr().Get());indices=np.asarray(mesh.GetFaceVertexIndicesAttr().Get())
    assert np.allclose(points.min(0),[0,0,0]) and np.allclose(points.max(0),[1,1,0])
    assert np.allclose(np.asarray(UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Get()),points[indices,:2])


def test_unpaired_coincident_surfaces_are_not_independently_simplified(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'front',n=9);back=plane(stage,'back',n=9)
    indices=np.asarray(back.GetFaceVertexIndicesAttr().Get()).reshape(-1,3)
    back.GetFaceVertexIndicesAttr().Set(Vt.IntArray.FromNumpy(indices[:,[0,2,1]].ravel()))
    manifest=manifest_for(stage,path)
    with pytest.raises(ValueError,match='side_pairs'):
        run(tmp_path,path,manifest,[action('simplify_mesh','front')])


def test_transaction_discards_prior_edit_when_later_action_fails(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'letters');plane(stage,'floor',z=-1)
    manifest=manifest_for(stage,path,{'floor':'structure'})
    with pytest.raises(ValueError,match='Protected'):
        run(tmp_path,path,manifest,[action('remove_text_geometry','letters',{'confirmed':True}),action('remove_object','floor')])
    assert not (tmp_path/'result.usdc').exists()
    source=Usd.Stage.Open(str(path));assert source.GetPrimAtPath('/World/letters')


def test_shared_side_simplification_keeps_matching_geometry(tmp_path):
    stage,path=stage_fixture(tmp_path)
    UsdGeom.Xform.Define(stage,'/World/object')
    front=plane(stage,'object/front',n=14);back=plane(stage,'object/back',n=14)
    indices=np.asarray(back.GetFaceVertexIndicesAttr().Get()).reshape(-1,3)
    back.GetFaceVertexIndicesAttr().Set(Vt.IntArray.FromNumpy(indices[:,[0,2,1]].ravel()))
    normals=np.asarray(back.GetNormalsAttr().Get()).reshape(-1,3,3)[:,[0,2,1],:].reshape(-1,3)*-1
    back.GetNormalsAttr().Set(Vt.Vec3fArray.FromNumpy(normals))
    uv=UsdGeom.PrimvarsAPI(back).GetPrimvar('st');uv.Set(Vt.Vec2fArray.FromNumpy(np.asarray(uv.Get()).reshape(-1,3,2)[:,[0,2,1],:].reshape(-1,2)))
    manifest=manifest_for(stage,path)
    paths=['/World/object/front','/World/object/back']
    manifest['objects']=[{'object_id':'object','prim_path':'/World/object','mesh_paths':paths,'role':'furniture'}]
    report=run(tmp_path,path,manifest,[action('simplify_mesh','object',{'side_pairs':[paths],'ratio':.4})])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'))
    from su_usd._side_pairs import align_pair
    a=UsdGeom.Mesh(result.GetPrimAtPath(paths[0]));b=UsdGeom.Mesh(result.GetPrimAtPath(paths[1]))
    alignment=align_pair(a,b)
    assert len(alignment)==len(a.GetFaceVertexIndicesAttr().Get())
    assert report['after']['triangles']<report['before']['triangles']
    assert np.allclose(np.asarray(a.GetNormalsAttr().Get()),-np.asarray(b.GetNormalsAttr().Get())[alignment])


def test_coplanar_clipping_preserves_a_hole_and_source_face_ids(tmp_path):
    stage,path=stage_fixture(tmp_path)
    target=plane(stage,'ground',x0=0,x1=3)
    target.GetPointsAttr().Set([Gf.Vec3f(p[0],p[1]*3,0) for p in target.GetPointsAttr().Get()])
    target.GetPrim().CreateAttribute('su:sourceFaceIds',Sdf.ValueTypeNames.StringArray).Set(['faceA','faceB'])
    cover=plane(stage,'inset',x0=1,x1=2)
    cover.GetPointsAttr().Set([Gf.Vec3f(p[0],p[1]+1,0) for p in cover.GetPointsAttr().Get()])
    manifest=manifest_for(stage,path)
    report=run(tmp_path,path,manifest,[action('repair_coplanar_region','ground',{'occluder_object_ids':['inset']})])
    assert report['actions'][0]['meshes'][0]['retained_projected_area_m2']==pytest.approx(8)
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'));mesh=UsdGeom.Mesh(result.GetPrimAtPath('/World/ground'))
    assert len(mesh.GetPrim().GetAttribute('su:sourceFaceIds').Get())==len(mesh.GetFaceVertexCountsAttr().Get())
    points=np.asarray(mesh.GetPointsAttr().Get());indices=np.asarray(mesh.GetFaceVertexIndicesAttr().Get()).reshape(-1,3)
    centers=points[indices].mean(1)
    assert not np.any((centers[:,0]>1)&(centers[:,0]<2)&(centers[:,1]>1)&(centers[:,1]<2))


def test_unused_external_text_shader_is_not_exported(tmp_path):
    stage,path=stage_fixture(tmp_path);mesh=plane(stage,'box')
    texture_path=tmp_path/'letters.png';Image.new('RGB',(8,8),'red').save(texture_path)
    mat=UsdShade.Material.Define(stage,'/World/Material')
    surface=UsdShade.Shader.Define(stage,'/World/ExternalSurface');surface.CreateIdAttr('UsdPreviewSurface')
    texture=UsdShade.Shader.Define(stage,'/World/ExternalText');texture.CreateIdAttr('UsdUVTexture')
    texture.CreateInput('file',Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath('letters.png'))
    texture.CreateOutput('rgb',Sdf.ValueTypeNames.Float3)
    surface.CreateInput('diffuseColor',Sdf.ValueTypeNames.Color3f).ConnectToSource(texture.ConnectableAPI(),'rgb')
    surface.CreateOutput('surface',Sdf.ValueTypeNames.Token);mat.CreateSurfaceOutput().ConnectToSource(surface.ConnectableAPI(),'surface')
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(mat)
    manifest=manifest_for(stage,path)
    run(tmp_path,path,manifest,[action('strip_text_material',parameters={'confirmed':True},material_path='/World/Material')])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'))
    assert not result.GetPrimAtPath('/World/ExternalText')
    assert not result.GetPrimAtPath('/World/ExternalSurface')


def test_box_proxy_preserves_local_transform_and_bounds(tmp_path):
    stage,path=stage_fixture(tmp_path)
    group=UsdGeom.Xform.Define(stage,'/World/Fixture');group.AddRotateZOp().Set(30);group.AddTranslateOp().Set(Gf.Vec3d(3,2,1))
    mesh=plane(stage,'Fixture/shape')
    mesh.GetPointsAttr().Set([Gf.Vec3f(p[0],p[1],p[0]*.3) for p in mesh.GetPointsAttr().Get()])
    manifest=manifest_for(stage,path)
    manifest['objects']=[{'object_id':'fixture','prim_path':'/World/Fixture','mesh_paths':['/World/Fixture/shape'],'role':'decoration'}]
    before=np.array(group.ComputeLocalToWorldTransform(Usd.TimeCode.Default()))
    report=run(tmp_path,path,manifest,[action('replace_proxy','fixture',{'confirmed':True})])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'))
    after=np.array(UsdGeom.Xformable(result.GetPrimAtPath('/World/Fixture')).ComputeLocalToWorldTransform(Usd.TimeCode.Default()))
    assert np.array_equal(before,after)
    assert report['objects'][0]['mesh_paths']==['/World/Fixture/LowDetailProxy']
    assert report['after']['triangles']==12


def test_hidden_source_ceiling_excluded_from_visible_manifest(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'floor');ceiling=plane(stage,'ceiling',z=3)
    UsdGeom.Imageable(ceiling).CreateVisibilityAttr('invisible')
    manifest=manifest_for(stage,path)
    manifest['objects']=[o for o in manifest['objects'] if o['object_id']=='floor']
    report=run(tmp_path,path,manifest,[])
    assert report['excluded_hidden_mesh_paths']==['/World/ceiling']
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'));assert not result.GetPrimAtPath('/World/ceiling')


def test_stripping_material_preserves_shader_shared_by_another_material(tmp_path):
    stage,path=stage_fixture(tmp_path);a=plane(stage,'a');b=plane(stage,'b',z=1)
    first=UsdShade.Material.Define(stage,'/World/MatA')
    second=UsdShade.Material.Define(stage,'/World/MatB')
    shader=UsdShade.Shader.Define(stage,'/World/MatA/SharedSurface');shader.CreateIdAttr('UsdPreviewSurface')
    shader.CreateInput('diffuseColor',Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(.1,.8,.2))
    shader.CreateOutput('surface',Sdf.ValueTypeNames.Token)
    for material,mesh in [(first,a),(second,b)]:
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(),'surface')
        UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    manifest=manifest_for(stage,path)
    run(tmp_path,path,manifest,[action('strip_text_material',parameters={'confirmed':True,'color':[.7,.7,.7]},material_path='/World/MatA')])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'))
    other=UsdShade.Material(result.GetPrimAtPath('/World/MatB')).ComputeSurfaceSource()[0]
    assert other.GetPath()==Sdf.Path('/World/MatA/SharedSurface')
    assert np.allclose(other.GetInput('diffuseColor').Get(),[.1,.8,.2])


def test_unused_material_container_keeps_shader_used_elsewhere(tmp_path):
    stage,path=stage_fixture(tmp_path);mesh=plane(stage,'b')
    first=UsdShade.Material.Define(stage,'/World/UnusedMaterial')
    shader=UsdShade.Shader.Define(stage,'/World/UnusedMaterial/SharedSurface');shader.CreateIdAttr('UsdPreviewSurface')
    shader.CreateInput('diffuseColor',Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(.1,.8,.2));shader.CreateOutput('surface',Sdf.ValueTypeNames.Token)
    second=UsdShade.Material.Define(stage,'/World/BoundMaterial');second.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(),'surface')
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(second)
    manifest=manifest_for(stage,path)
    run(tmp_path,path,manifest,[])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'))
    other=UsdShade.Material(result.GetPrimAtPath('/World/BoundMaterial')).ComputeSurfaceSource()[0]
    assert other and np.allclose(other.GetInput('diffuseColor').Get(),[.1,.8,.2])
    assert result.GetPrimAtPath('/World/UnusedMaterial').GetTypeName()=='Scope'


def test_clipping_preserves_uniform_discrete_labels(tmp_path):
    stage,path=stage_fixture(tmp_path);mesh=plane(stage,'target',x0=0,x1=3);plane(stage,'cover',x0=1.123,x1=2.967)
    labels=UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('label',Sdf.ValueTypeNames.IntArray,'uniform');labels.Set([101,203])
    mesh.GetPrim().CreateAttribute('su:sourceFaceIds',Sdf.ValueTypeNames.StringArray).Set(['first','second'])
    manifest=manifest_for(stage,path)
    run(tmp_path,path,manifest,[action('repair_coplanar_region','target',{'occluder_object_ids':['cover']})])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'));out=UsdGeom.Mesh(result.GetPrimAtPath('/World/target'))
    labels=UsdGeom.PrimvarsAPI(out).GetPrimvar('label');sources=list(out.GetPrim().GetAttribute('su:sourceFaceIds').Get())
    assert labels.GetInterpolation()=='uniform'
    assert list(labels.Get())==[101 if s=='first' else 203 for s in sources]


def test_independent_geometry_check_restores_bad_simplifier_result(tmp_path,monkeypatch):
    stage,path=stage_fixture(tmp_path);mesh=plane(stage,'grid',n=9)
    before=np.asarray(mesh.GetPointsAttr().Get()).copy()
    manifest=manifest_for(stage,path)
    from su_usd import _meshopt
    def bad_simplifier(worker,datas,alignments,ratio,max_error):
        target=datas[0]['mesh'];p=np.asarray(target.GetPointsAttr().Get()).copy()
        p[(p[:,0]>.3)&(p[:,0]<.7)&(p[:,1]>.3)&(p[:,1]<.7),2]=.1
        target.GetPointsAttr().Set(Vt.Vec3fArray.FromNumpy(p))
        return {'changed':True,'before':len(datas[0]['indices']),'after':len(datas[0]['indices'])}
    monkeypatch.setattr(_meshopt,'simplify_group',bad_simplifier)
    report=run(tmp_path,path,manifest,[action('simplify_mesh','grid')])
    record=report['actions'][0]['meshes'][0]
    assert record['reverted'] and not record['changed']
    assert record['independent_qa']['sampled_max_distance_m']>.01
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'))
    assert np.array_equal(np.asarray(UsdGeom.Mesh(result.GetPrimAtPath('/World/grid')).GetPointsAttr().Get()),before)


def test_batched_triangle_tree_matches_exhaustive_point_distances():
    from su_usd.geometry import _TriangleTree, _triangle_distances
    rng = np.random.default_rng(731)
    triangles = rng.normal(size=(113, 3, 3))
    points = np.concatenate((rng.normal(size=(91, 3))*3,
                             triangles[:7].reshape(-1, 3),
                             triangles[:7].mean(1)))
    tree = _TriangleTree(triangles)
    exhaustive = np.array([np.sqrt(_triangle_distances(p, triangles).min()) for p in points])
    assert np.allclose(tree.distances(points), exhaustive, rtol=1e-12, atol=1e-12)
    assert np.allclose([tree.distance(p) for p in points], exhaustive, rtol=1e-12, atol=1e-12)


def test_nested_shared_shader_container_is_not_deleted(tmp_path):
    stage,path=stage_fixture(tmp_path);mesh=plane(stage,'mesh')
    graph=UsdShade.NodeGraph.Define(stage,'/World/Library')
    shader=UsdShade.Shader.Define(stage,'/World/Library/SharedSurface');shader.CreateIdAttr('UsdPreviewSurface')
    shader.CreateInput('diffuseColor',Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(.2,.4,.6));shader.CreateOutput('surface',Sdf.ValueTypeNames.Token)
    mat=UsdShade.Material.Define(stage,'/World/Material');mat.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(),'surface')
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(mat)
    manifest=manifest_for(stage,path);run(tmp_path,path,manifest,[])
    result=Usd.Stage.Open(str(tmp_path/'result.usdc'))
    assert UsdShade.Material(result.GetPrimAtPath('/World/Material')).ComputeSurfaceSource()[0]
    assert result.GetPrimAtPath('/World/Library').GetTypeName()=='Scope'


def test_chinese_source_paths_and_relative_texture_rebasing(tmp_path):
    folder=tmp_path/'中文源';folder.mkdir()
    stage,path=stage_fixture(folder);mesh=plane(stage,'mesh')
    image=folder/'无文字贴图.png';Image.new('RGB',(4,4),'green').save(image)
    mat=UsdShade.Material.Define(stage,'/World/Material')
    shader=UsdShade.Shader.Define(stage,'/World/Material/Surface');shader.CreateIdAttr('UsdPreviewSurface');shader.CreateOutput('surface',Sdf.ValueTypeNames.Token)
    texture=UsdShade.Shader.Define(stage,'/World/Material/Texture');texture.CreateIdAttr('UsdUVTexture')
    texture.CreateInput('file',Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(image.name));texture.CreateOutput('rgb',Sdf.ValueTypeNames.Float3)
    shader.CreateInput('diffuseColor',Sdf.ValueTypeNames.Color3f).ConnectToSource(texture.ConnectableAPI(),'rgb')
    mat.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(),'surface');UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(mat)
    manifest=manifest_for(stage,path)
    target=tmp_path/'中文输出'/'结果.usdc'
    apply_plan(path,target,manifest,{'source_sha256':manifest['source_sha256'],'actions':[]})
    result=Usd.Stage.Open(str(target))
    asset=result.GetPrimAtPath('/World/Material/Texture').GetAttribute('inputs:file').Get()
    assert not Path(asset.path).is_absolute()
    assert Path(asset.resolvedPath).resolve()==image.resolve()


def test_source_dependency_change_is_rejected(tmp_path):
    stage,path=stage_fixture(tmp_path);plane(stage,'floor')
    manifest=manifest_for(stage,path)
    asset=tmp_path/'texture.png';asset.write_bytes(b'old')
    manifest['dependencies']={str(asset):hashlib.sha256(asset.read_bytes()).hexdigest()}
    asset.write_bytes(b'new')
    with pytest.raises(ValueError,match='dependency changed'):
        run(tmp_path,path,manifest,[])


@pytest.mark.parametrize('role', ['interaction', 'support', 'landmark', 'obstacle', 'task_target'])
def test_coplanar_repair_cannot_cut_protected_nonstructural_surface(tmp_path, role):
    stage,path=stage_fixture(tmp_path)
    target=plane(stage,'task_surface',x0=0,x1=2)
    plane(stage,'overlap',x0=1,x1=2)
    before=np.asarray(target.GetPointsAttr().Get()).copy()
    manifest=manifest_for(stage,path,{'task_surface':role})
    with pytest.raises(ValueError,match='Protected non-structural'):
        run(tmp_path,path,manifest,[action('repair_coplanar_region','task_surface',
            {'occluder_object_ids':['overlap'],'confirmed':True})])
    assert not (tmp_path/'result.usdc').exists()
    source=Usd.Stage.Open(str(path))
    assert np.array_equal(np.asarray(UsdGeom.Mesh(source.GetPrimAtPath('/World/task_surface')).GetPointsAttr().Get()),before)
