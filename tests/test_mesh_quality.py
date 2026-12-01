from pxr import Usd,UsdGeom,Sdf,Vt
from su_usd.mesh_quality import clean_exact_faces

def fixture(indices):
    s=Usd.Stage.CreateInMemory();m=UsdGeom.Mesh.Define(s,'/Mesh')
    m.CreatePointsAttr([(0,0,0),(1,0,0),(0,1,0)])
    m.CreateFaceVertexIndicesAttr(indices);m.CreateFaceVertexCountsAttr([3]*(len(indices)//3))
    m.CreateSubdivisionSchemeAttr('none')
    m.CreateExtentAttr([(0,0,0),(1,1,0)])
    return s,m

def test_exact_duplicates_preserve_opposite_faces_and_seams():
    s,m=fixture([0,1,2, 1,2,0, 0,2,1, 0,1,2, 0,0,1])
    uv=UsdGeom.PrimvarsAPI(m).CreatePrimvar('st',Sdf.ValueTypeNames.TexCoord2fArray,'faceVarying')
    uv.Set([(0,0),(1,0),(0,1),(1,0),(0,1),(0,0),(0,0),(0,1),(1,0),(2,0),(3,0),(2,1),(0,0),(0,0),(1,0)])
    r=clean_exact_faces(s)
    assert r['zero_area_faces_removed']==1 and r['identical_faces_removed']==1
    assert len(m.GetFaceVertexCountsAttr().Get())==3
    assert len(uv.Get())==9

def test_face_labels_are_not_merged():
    s,m=fixture([0,1,2,0,1,2])
    a=UsdGeom.Subset.CreateGeomSubset(m,'A','face',[0],'materialBind')
    b=UsdGeom.Subset.CreateGeomSubset(m,'B','face',[1],'materialBind')
    r=clean_exact_faces(s)
    assert r['identical_faces_removed']==0

def test_degenerate_mesh_can_be_removed_without_stale_handles():
    s,m=fixture([0,0,0]);UsdGeom.Subset.CreateGeomSubset(m,'A','face',[0],'materialBind')
    r=clean_exact_faces(s)
    assert r['triangles_after']==0 and not s.GetPrimAtPath('/Mesh')
