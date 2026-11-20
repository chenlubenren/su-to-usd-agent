"""Attribute-aware simplification adapted from the project's validated conversion tools.

Only explicit triangle topology is accepted; no viewer-dependent triangulation.
Original corner attributes survive and paired sides share all collapse decisions.
"""
import math
import json
import shutil
import subprocess
import tempfile
import threading
import queue
from pathlib import Path
import numpy as np
from pxr import Usd, UsdGeom, UsdShade, Vt


class Worker:
    """Persistent local WASM process with bounded response wait and private buffers."""

    def __init__(self, timeout=120):
        if not shutil.which('node'):
            raise RuntimeError('Node.js is required for simplify_mesh; install Node and run npm ci')
        self.timeout = timeout
        self.directory = tempfile.TemporaryDirectory(prefix='su_meshopt_')
        self.temp = Path(self.directory.name)
        self.process = subprocess.Popen(
            ['node', str(Path(__file__).with_name('mesh_worker.mjs'))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8',
        )
        self.responses = queue.Queue()
        def consume():
            for line in self.process.stdout:
                self.responses.put(line)
            self.responses.put(None)
        self.reader = threading.Thread(target=consume, daemon=True)
        self.reader.start()

    def run(self, positions, attrs, indices, weights, error, ratio, locks):
        paths = {name: self.temp / (name + '.bin') for name in
                 ('positions', 'attributes', 'indices', 'locks', 'result')}
        positions.astype(np.float32).tofile(paths['positions'])
        attrs.astype(np.float32).tofile(paths['attributes'])
        indices.astype(np.uint32).tofile(paths['indices'])
        locks = locks.copy()
        locks[np.argmin(positions, axis=0)] = 1
        locks[np.argmax(positions, axis=0)] = 1
        locks.tofile(paths['locks'])
        request = dict(positions_path=str(paths['positions']), attributes_path=str(paths['attributes']),
                       indices_path=str(paths['indices']), locks_path=str(paths['locks']),
                       output_path=str(paths['result']), attribute_stride=attrs.shape[1],
                       attribute_weights=weights, target_error=error, ratio=ratio,
                       flags=['LockBorder', 'ErrorAbsolute', 'Permissive', 'PreserveFolds'])
        try:
            self.process.stdin.write(json.dumps(request) + '\n')
            self.process.stdin.flush()
            line = self.responses.get(timeout=self.timeout)
        except (BrokenPipeError, queue.Empty) as exc:
            self.process.kill()
            raise RuntimeError('Mesh simplifier failed or timed out; check npm ci and input complexity') from exc
        if line is None:
            raise RuntimeError('Mesh simplifier exited; run npm ci in the project directory')
        response = json.loads(line)
        if response.get('status') != 'ok':
            raise RuntimeError('Mesh simplifier rejected its input')
        return np.fromfile(paths['result'], np.uint32).astype(np.int32), float(response['error'])

    def close(self):
        if self.process.stdin and not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        self.reader.join(timeout=2)
        if self.process.stdout:
            self.process.stdout.close()
        self.directory.cleanup()


def triangulate(points, indices, counts):
    if not np.all(counts == 3):
        raise ValueError('Simplification requires explicit triangles')
    return np.arange(len(indices), dtype=np.int32).reshape(-1, 3), np.arange(len(counts), dtype=np.int32)


def permissive_locks(positions,normals,uv=None,sharp_degrees=30.0,uv_epsilon=1e-6):
    pos=np.asarray(positions,dtype=np.float32)
    ns=np.asarray(normals,dtype=np.float32)
    if pos.ndim!=2 or pos.shape[1]!=3:raise ValueError('positions must be N x 3')
    if ns.ndim!=2 or len(ns)!=len(pos) or ns.shape[1]%3:raise ValueError('normals must be N x (3*k)')
    tex=None if uv is None else np.asarray(uv,dtype=np.float32)
    if tex is not None and (tex.ndim!=2 or len(tex)!=len(pos) or tex.shape[1]%2):raise ValueError('UV must be N x (2*k)')
    output=np.zeros(len(pos),dtype=np.uint8)
    if not len(pos):return output
    _,inverse=np.unique(pos,axis=0,return_inverse=True)
    order=np.argsort(inverse,kind='stable')
    counts=np.bincount(inverse)
    starts=np.r_[0,np.cumsum(counts)[:-1]]
    protected=np.zeros(len(counts),dtype=bool)
    repeated=counts>1
    if tex is not None and tex.shape[1]:
        sorted_uv=tex[order]
        uv_min=np.minimum.reduceat(sorted_uv,starts,axis=0)
        uv_max=np.maximum.reduceat(sorted_uv,starts,axis=0)
        protected|=repeated&np.any(uv_max-uv_min>uv_epsilon,axis=1)
    cos_limit=math.cos(math.radians(sharp_degrees))
    chord_limit=2.0*(1.0-cos_limit)
    for side in range(ns.shape[1]//3):
        normal=ns[:,side*3:side*3+3].copy()
        lengths=np.linalg.norm(normal,axis=1)
        invalid=(~np.isfinite(lengths))|(lengths<.5)
        if invalid.any():protected[np.unique(inverse[invalid])]=True
        normal/=np.maximum(lengths[:,None],1e-30)
        sn=normal[order]
        normal_min=np.minimum.reduceat(sn,starts,axis=0)
        normal_max=np.maximum.reduceat(sn,starts,axis=0)
        # The bounding-box diagonal upper-bounds every normal-pair chord. Most
        # smooth groups are rejected here with no pair matrices or Python loops.
        possible=repeated&(~protected)&(np.square(normal_max-normal_min).sum(axis=1)>chord_limit)
        for count in np.unique(counts[possible]):
            group_ids=np.flatnonzero(possible&(counts==count))
            # Keep pair temporaries under ~4 million floats (16 MB).
            batch=max(1,4_000_000//(int(count)*int(count)))
            for start in range(0,len(group_ids),batch):
                group_batch=group_ids[start:start+batch]
                offsets=starts[group_batch,None]+np.arange(count,dtype=np.int64)
                group_normals=sn[offsets]
                dots=np.einsum('bik,bjk->bij',group_normals,group_normals,optimize=True)
                protected[group_batch]|=dots.min(axis=(1,2))<cos_limit
    output[protected[inverse]]=2
    return output


def expand(value, interp, indices, counts):
    a = np.asarray(value)
    if interp == 'faceVarying': return a
    if interp in ('vertex', 'varying'): return a[indices]
    if interp == 'uniform': return np.repeat(a, counts, axis=0)
    raise ValueError('Unsupported interpolation '+str(interp))


def read_mesh(mesh, textured_materials):
    counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get(), np.int32)
    indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), np.int32)
    points = np.asarray(mesh.GetPointsAttr().Get(), np.float32)
    loops, faces = triangulate(points, indices, counts)
    corner = loops.ravel()
    attrs = {}
    normal = mesh.GetNormalsAttr().Get()
    if normal is not None and len(normal):
        attrs['normals'] = {'value':normal, 'array':expand(normal, mesh.GetNormalsInterpolation(), indices, counts)[corner]}
    for pv in UsdGeom.PrimvarsAPI(mesh).GetPrimvars():
        if not pv.HasValue() or pv.GetInterpolation() == 'constant': continue
        value = pv.ComputeFlattened()
        a = expand(value, pv.GetInterpolation(), indices, counts)[corner]
        if a.dtype.kind not in 'biuf': raise ValueError('Non-numeric primvar '+str(pv.GetAttr().GetPath()))
        attrs[pv.GetPrimvarName()] = {'value':value, 'array':a, 'primvar':pv}
    material = UsdShade.MaterialBindingAPI(mesh.GetPrim()).ComputeBoundMaterial()[0]
    base = str(material.GetPath()) if material else ''
    names = np.full(len(counts), base, dtype=object)
    membership = []
    subsets = []
    for child in mesh.GetPrim().GetChildren():
        if not child.IsA(UsdGeom.Subset): continue
        sub = UsdGeom.Subset(child)
        if sub.GetElementTypeAttr().Get() != 'face': raise ValueError('Non-face subset')
        mask = np.zeros(len(counts), np.int32)
        old = np.asarray(sub.GetIndicesAttr().Get(), np.int32)
        mask[old] = 1
        membership.append(mask[faces]); subsets.append((sub, mask))
        bound = UsdShade.MaterialBindingAPI(child).ComputeBoundMaterial()[0]
        if bound: names[old] = str(bound.GetPath())
    names = names[faces]
    _, labels = np.unique(names.astype(str), return_inverse=True)
    grouping = [labels.astype(np.int32)] + membership
    for item in attrs.values():
        if 'primvar' in item and item['primvar'].GetInterpolation() == 'uniform':
            a = np.ascontiguousarray(item['array'][::3])
            _, label = np.unique(a.reshape(len(faces), -1), axis=0, return_inverse=True)
            grouping.append(label.astype(np.int32))
    textured = np.array([name in textured_materials for name in names], bool)
    return {'mesh':mesh, 'points':points, 'indices':indices[corner].reshape(-1,3),
            'loops':loops, 'faces':faces, 'attrs':attrs, 'groups':np.stack(grouping, axis=1),
            'textured':textured, 'subsets':subsets, 'original_counts':counts}


def vt_like(value, array):
    cls = type(value)
    return cls.FromNumpy(np.ascontiguousarray(array)) if hasattr(cls,'FromNumpy') else cls(array.tolist())


def write_mesh(data, source_corners, representative_faces, reverse=False):
    mesh = data['mesh']
    if reverse: source_corners = source_corners.reshape(-1,3)[:,[0,2,1]].ravel()
    positions = data['points'][data['indices'].ravel()[source_corners]]
    points, inverse = np.unique(positions, axis=0, return_inverse=True)
    mesh.GetPointsAttr().Set(Vt.Vec3fArray.FromNumpy(points))
    mesh.GetFaceVertexIndicesAttr().Set(Vt.IntArray.FromNumpy(inverse.astype(np.int32)))
    mesh.GetFaceVertexCountsAttr().Set(Vt.IntArray.FromNumpy(np.full(len(source_corners)//3,3,np.int32)))
    mesh.GetSubdivisionSchemeAttr().Set('none')
    mesh.GetExtentAttr().Set(Vt.Vec3fArray.FromNumpy(np.stack((points.min(0),points.max(0))).astype(np.float32)))
    for name, item in data['attrs'].items():
        values = item['array'][source_corners]
        if name == 'normals':
            mesh.GetNormalsAttr().Set(vt_like(item['value'],values)); mesh.SetNormalsInterpolation('faceVarying')
        else:
            pv = item['primvar']; pv.SetInterpolation('faceVarying')
            if pv.IsIndexed(): pv.BlockIndices()
            pv.Set(vt_like(item['value'],values))
    original_faces = data['faces'][representative_faces]
    for subset, mask in data['subsets']:
        subset.GetIndicesAttr().Set(Vt.IntArray.FromNumpy(np.flatnonzero(mask[original_faces]).astype(np.int32)))


def simplify_group(worker, datas, alignments, ratio, max_error):
    primary = datas[0]
    faces_n = len(primary['indices'])
    combined_groups=[]
    for data, alignment in zip(datas, alignments):
        combined_groups.append(data['groups'][alignment.reshape(-1,3)[:,0]//3])
    _, groups = np.unique(np.concatenate(combined_groups,axis=1),axis=0,return_inverse=True)
    output_corners=[]; output_representatives=[]; metrics=[]
    for group in np.unique(groups):
        face_ids=np.flatnonzero(groups==group)
        corners=(face_ids[:,None]*3+np.arange(3)).ravel()
        selected=corners; result_error=0.0
        if len(face_ids)>=64:
            positions=primary['points'][primary['indices'].ravel()[corners]]
            keys=[positions]; attributes=[]; weights=[]; normals=[]; uvs=[]
            for data, alignment in zip(datas,alignments):
                take=alignment[corners]
                for name,item in data['attrs'].items():
                    if name=='st' and not data['textured'][take[0]//3]: continue
                    a=np.asarray(item['array'][take],np.float32).reshape(len(take),-1)
                    keys.append(a)
                    if name=='normals':
                        attributes.append(a); weights.extend([.1]*a.shape[1]); normals.append(a)
                    elif name=='st':
                        attributes.append(a); weights.extend([1.0]*a.shape[1]); uvs.append(a)
            key=np.concatenate(keys,axis=1)
            _,first,inverse=np.unique(key,axis=0,return_index=True,return_inverse=True)
            pos=positions[first]
            at=np.concatenate(attributes,axis=1)[first] if attributes else np.zeros((len(first),1),np.float32)
            if not weights: weights=[0.0]
            diag=float(np.linalg.norm(pos.max(0)-pos.min(0)))
            error=min(max_error,max(.0002,diag*.003))
            ns=np.concatenate(normals,axis=1)[first] if normals else np.zeros((len(first),0),np.float32)
            uv=np.concatenate(uvs,axis=1)[first] if uvs else None
            locks=permissive_locks(pos,ns,uv)
            result,result_error=worker.run(pos,at,inverse.astype(np.uint32),weights,error,ratio,locks)
            if len(result)<len(corners) and len(result)>=3:
                candidate=corners[first[result]]
                p=primary['points'][primary['indices'].ravel()[candidate]].reshape(-1,3,3).astype(np.float64)
                cross=np.cross(p[:,1]-p[:,0],p[:,2]-p[:,0])
                # A simplification producing any degenerate triangle is rejected.
                if np.all(np.any(cross!=0,axis=1)):
                    selected=candidate
        output_corners.append(selected)
        output_representatives.append(np.full(len(selected)//3,face_ids[0],np.int32))
        metrics.append({'before':len(corners)//3,'after':len(selected)//3,'estimated_error':result_error})
    out=np.concatenate(output_corners)
    reps=np.concatenate(output_representatives)
    if len(out)>=faces_n*3: return {'before':faces_n,'after':faces_n,'changed':False}
    for i,(data,alignment) in enumerate(zip(datas,alignments)):
        local_reps=alignment.reshape(-1,3)[reps,0]//3
        write_mesh(data,alignment[out],local_reps,reverse=bool(i))
    return {'before':faces_n,'after':len(out)//3,'changed':True,'groups':metrics}
