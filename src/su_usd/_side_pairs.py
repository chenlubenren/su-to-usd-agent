"""Exact source corner correspondence for paired surfaces."""
import numpy as np

def _arrays(mesh):
    """Support UsdGeom.Mesh, Usd.Prim, or dict with points/indices/counts."""
    if isinstance(mesh,dict):
        points=np.asarray(mesh['points'])
        indices=np.asarray(mesh.get('indices',mesh.get('faceVertexIndices')),dtype=np.int64)
        counts=mesh.get('counts',mesh.get('faceVertexCounts'))
        if counts is None:counts=np.full(indices.size//3,3,dtype=np.int32)
        counts=np.asarray(counts)
    else:
        if not hasattr(mesh,'GetPointsAttr'):
            from pxr import UsdGeom
            mesh=UsdGeom.Mesh(mesh)
        points=np.asarray(mesh.GetPointsAttr().Get())
        indices=np.asarray(mesh.GetFaceVertexIndicesAttr().Get(),dtype=np.int64)
        counts=np.asarray(mesh.GetFaceVertexCountsAttr().Get())
    if np.any(counts!=3) or indices.size!=len(counts)*3:
        raise ValueError('Pair alignment requires explicit triangles')
    indices=indices.reshape(-1,3)
    return points,indices

def align_pair(mesh_a,mesh_b,return_info=False):
    """Return flat B corner indices in A corner order.

    Given B's UVs (or corner normals) of shape (3 * faces, d), aligned values
    are `b_values[align_pair(a,b)]`. Thus A corner positions and aligned B
    corner positions match exactly, independent of face/material ordering.
    Negate aligned B normals only if converting them to A's orientation.

    Coincident duplicate triangles are matched in original face order. This
    is deterministic and one-to-one, but geometrically identical overlapping
    source faces do not carry semantic identities in exported USD. Protect the
    union of both material/UV/normal seams before any shared simplification.
    """
    ap,ai=_arrays(mesh_a);bp,bi=_arrays(mesh_b)
    if ai.shape!=bi.shape:raise ValueError('Front/back triangle counts differ')
    # Actual hospital pairs all share byte-identical sorted point arrays. The
    # fallback handles differently indexed but still bit-identical positions.
    same_points=np.array_equal(ap,bp)
    if same_points:
        av=ai;bv=bi
    else:
        _,inverse=np.unique(np.concatenate([ap,bp]),axis=0,return_inverse=True)
        av=inverse[:len(ap)][ai];bv=inverse[len(ap):][bi]
    ac=np.argsort(av,axis=1,kind='stable')
    bc=np.argsort(bv,axis=1,kind='stable')
    ak=np.take_along_axis(av,ac,axis=1)
    bk=np.take_along_axis(bv,bc,axis=1)
    # The face ordinal is the least significant key and stabilizes duplicates.
    ordinal=np.arange(len(ai))
    ar=np.lexsort((ordinal,ak[:,2],ak[:,1],ak[:,0]))
    br=np.lexsort((ordinal,bk[:,2],bk[:,1],bk[:,0]))
    if not np.array_equal(ak[ar],bk[br]):
        raise ValueError('Front/back triangle geometry differs')
    bface_for_a=np.empty(len(ai),dtype=np.int64)
    bface_for_a[ar]=br
    a_corner_rank=np.argsort(ac,axis=1,kind='stable')
    bcorner=np.take_along_axis(bc[bface_for_a],a_corner_rank,axis=1)
    mapping=(bface_for_a[:,None]*3+bcorner).ravel()
    if not np.array_equal(ap[ai.ravel()],bp[bi.ravel()[mapping]]):
        raise ValueError('Corner alignment position verification failed')
    if return_info:
        duplicate_count=int(np.count_nonzero(np.all(ak[ar][1:]==ak[ar][:-1],axis=1)))
        return mapping,{'triangles':len(ai),'shared_point_arrays':same_points,'duplicate_triangle_excess':duplicate_count,'corner_mapping_is_permutation':True}
    return mapping
