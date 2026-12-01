"""Exact per-mesh triangle cleanup, preserving winding, seams and face labels.

This does not infer holes from boundary edges: doors, windows and single-sided
architectural sheets intentionally have open boundaries. Cross-mesh coplanar
surfaces still require the separate geometric diagnostic and visual review.
"""
import numpy as np
from pxr import UsdGeom, Sdf
from ._meshopt import read_mesh, write_mesh


def clean_exact_faces(stage):
    report = {'meshes_checked': 0, 'triangles_before': 0, 'triangles_after': 0,
              'zero_area_faces_removed': 0, 'identical_faces_removed': 0, 'changes': [],
              'scope': 'All visible triangle meshes; exact degeneracy and attribute-identical cyclic-winding duplicates within each mesh. Opposite winding, material seams and cross-mesh pairs retained.'}
    paths=[str(p.GetPath()) for p in stage.Traverse() if p.IsA(UsdGeom.Mesh)]
    for path in paths:
        prim=stage.GetPrimAtPath(path)
        if not prim or UsdGeom.Imageable(prim).ComputeVisibility() == 'invisible':
            continue
        mesh = UsdGeom.Mesh(prim)
        data = read_mesh(mesh, set())
        tri = data['points'][data['indices']].astype(np.float64)
        report['meshes_checked'] += 1
        report['triangles_before'] += len(tri)
        nonzero = np.any(np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0]) != 0, axis=1)
        # Canonical cyclic rotation preserves front/back orientation and all
        # per-corner values. No spatial tolerance merges neighboring vertices.
        order = np.lexsort((tri[:,:,2], tri[:,:,1], tri[:,:,0]), axis=1)[:,0]
        corner = (order[:,None] + np.arange(3)) % 3
        row = np.arange(len(tri))[:,None]
        canonical = [tri[row, corner].reshape(len(tri), -1)]
        for name,item in sorted(data['attrs'].items()):
            values=item['array'].reshape((len(tri),3,-1))
            canonical.append(values[row, corner].reshape(len(tri), -1))
        canonical.append(data['groups'].reshape(len(tri),-1))
        keys=np.concatenate(canonical,axis=1)
        _,first=np.unique(keys,axis=0,return_index=True)
        unique=np.zeros(len(tri),bool);unique[first]=True
        keep=nonzero & unique
        zero=int((~nonzero).sum());duplicate=int((nonzero & ~unique).sum())
        report['zero_area_faces_removed']+=zero;report['identical_faces_removed']+=duplicate
        report['triangles_after']+=int(keep.sum())
        if keep.all():continue
        if not keep.any():
            stage.RemovePrim(prim.GetPath())
        else:
            retained=np.flatnonzero(keep)
            provenance=prim.GetAttribute('su:sourceFaceIds')
            old=list(provenance.Get()) if provenance and provenance.Get() is not None else None
            write_mesh(data,(retained[:,None]*3+np.arange(3)).ravel(),retained)
            if old and len(old)==len(tri):provenance.Set([old[i] for i in retained])
        report['changes'].append({'mesh_path':path,'zero_area_removed':zero,'identical_removed':duplicate})
    return report
