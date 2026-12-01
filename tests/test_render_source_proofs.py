from pathlib import Path
import sys
import numpy as np
from pxr import Usd, UsdGeom, Gf

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from render_source_proofs import save_source_pair_proofs,load_source_pair_proofs,bind_source_pair_proof

TRI=np.array([[0.,0.,0.],[2.,0.,0.],[0.,1.,0.]],dtype=np.float32)
NORMAL=np.tile([0.,0.,1.],(3,1)).astype(np.float32)


def mesh(stage,path,tri,normal,shift=0,double=False):
    value=UsdGeom.Mesh.Define(stage,path)
    value.CreatePointsAttr(tri.tolist());value.CreateFaceVertexCountsAttr([3])
    value.CreateFaceVertexIndicesAttr([0,1,2]);value.CreateNormalsAttr(normal.tolist())
    value.SetNormalsInterpolation('faceVarying');value.CreateDoubleSidedAttr(double)
    if shift:UsdGeom.Xformable(value).AddTranslateOp().Set(Gf.Vec3d(shift,0,0))
    return value


def test_source_proofs_are_transform_scoped_and_ignore_double_sided(tmp_path):
    stage=Usd.Stage.CreateInMemory()
    mesh(stage,'/A/front',TRI,NORMAL)
    mesh(stage,'/B/back',TRI[[0,2,1]],-NORMAL)
    mesh(stage,'/C/translated',TRI[[0,2,1]],-NORMAL,shift=3)
    mesh(stage,'/D/double',TRI[[0,2,1]],-NORMAL,double=True)
    filename=tmp_path/'proof.npz'
    report=save_source_pair_proofs(stage,filename)
    proofs=load_source_pair_proofs(filename)
    assert report=={'pairs':1,'meshes':2}
    assert set(proofs)=={'/A/front','/B/back'}
    assert proofs['/A/front'][1].tolist()==proofs['/B/back'][1].tolist()==[1]


def test_bind_fails_closed_on_winding_coordinates_and_face_order(tmp_path):
    stage=Usd.Stage.CreateInMemory()
    mesh(stage,'/front',TRI,NORMAL);mesh(stage,'/back',TRI[[0,2,1]],-NORMAL)
    filename=tmp_path/'proof.npz';save_source_pair_proofs(stage,filename)
    entry=load_source_pair_proofs(filename)['/front']
    assert bind_source_pair_proof(entry,np.array([TRI])).tolist()==[1]
    for changed in (TRI[[0,2,1]],TRI+[0,0,.00001],np.roll(TRI,1,axis=0)):
        assert bind_source_pair_proof(entry,np.array([changed])) is None
    assert bind_source_pair_proof(entry,np.array([TRI,TRI])) is None


def test_source_proofs_preserve_same_mesh_pairs_and_require_authored_normals(tmp_path):
    stage=Usd.Stage.CreateInMemory()
    m=UsdGeom.Mesh.Define(stage,'/both')
    m.CreatePointsAttr(np.concatenate([TRI,TRI[[0,2,1]]]).tolist())
    m.CreateFaceVertexCountsAttr([3,3]);m.CreateFaceVertexIndicesAttr(list(range(6)))
    m.CreateNormalsAttr([NORMAL[0].tolist(),(-NORMAL[0]).tolist()]);m.SetNormalsInterpolation('uniform')
    no=mesh(stage,'/no_normals',TRI,NORMAL);no.GetNormalsAttr().Clear()
    filename=tmp_path/'proof.npz';report=save_source_pair_proofs(stage,filename)
    assert report=={'pairs':1,'meshes':1}
    assert load_source_pair_proofs(filename)['/both'][1].tolist()==[1,1]
