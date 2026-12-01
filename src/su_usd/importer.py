"""Read-only SketchUp import with face attributes and instance provenance.

Instance hierarchy is retained, with world-space geometry baked below identity
Xforms. Original local transforms remain in source-info.json. Components are
expanded; shared USD prototypes are deliberately left to a later optimization.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading

import numpy as np
from PIL import Image
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade, Vt

from .sketchup.api import API, Color, PSize, Point, Ref, Transform

_SDK_LOCK = threading.Lock()


def _sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def _attribute(prim, name, value, kind=Sdf.ValueTypeNames.String):
    prim.CreateAttribute(name, kind, custom=True).Set(value)


def _mesh_signature(*arrays):
    digest = hashlib.sha256()
    for values in arrays:
        array = np.ascontiguousarray(values)
        # USD's constant-array encoding may normalize IEEE negative zero. It is
        # numerically identical, including for position/UV/normal comparison.
        # Canonicalize only exact zero; nonzero floats remain byte-exact.
        if array.dtype.kind == 'f' and np.any(np.signbit(array) & (array == 0)):
            array = array.copy()
            array[array == 0] = 0
        digest.update(str(array.dtype).encode())
        digest.update(str(array.shape).encode())
        digest.update(array.tobytes())
    return digest.hexdigest()


class _Importer:
    def __init__(self, api, stage, texture_dir, final_texture_dir, source_sha):
        self.api, self.stage = api, stage
        self.texture_dir, self.final_texture_dir = texture_dir, final_texture_dir
        self.source_sha = source_sha
        self.stats = Counter()
        self.materials, self.visibility = {}, {}
        self.hierarchy, self.objects, self.issues = [], [], []
        self.tw = Ref()
        api.check(api.SUTextureWriterCreate(C.byref(self.tw)))

    def close(self):
        self.api.SUTextureWriterRelease(C.byref(self.tw))

    def visible(self, element):
        if element.ptr in self.visibility:
            return self.visibility[element.ptr]
        hidden, visible = C.c_bool(), C.c_bool(True)
        self.api.check(self.api.SUDrawingElementGetHidden(element, C.byref(hidden)))
        result = not hidden.value
        layer = Ref()
        if result and self.api.SUDrawingElementGetLayer(element, C.byref(layer)) == 0 and layer.ptr:
            self.api.check(self.api.SULayerGetVisibility(layer, C.byref(visible)))
            result = visible.value
            if result and hasattr(self.api, 'SULayerGetParentLayerFolder'):
                folder = Ref()
                status = self.api.SULayerGetParentLayerFolder(layer, C.byref(folder))
                while status == 0 and folder.ptr and result:
                    self.api.check(self.api.SULayerFolderGetVisibility(folder, C.byref(visible)))
                    result = visible.value
                    parent = Ref()
                    status = self.api.SULayerFolderGetParentLayerFolder(folder, C.byref(parent))
                    folder = parent
        self.visibility[element.ptr] = result
        return result

    def material(self, ref):
        key = ref.ptr or 0
        if key in self.materials:
            return self.materials[key]
        name = f'mat_{len(self.materials):05d}'
        path = '/Model/Materials/' + name
        material = UsdShade.Material.Define(self.stage, path)
        color, opacity, original_name, texture = [.8, .8, .8], 1.0, '', None
        if ref.ptr:
            original_name = self.api.name('SUMaterialGetName', ref)
            rgba, use_alpha, alpha = Color(), C.c_bool(), C.c_double(1)
            self.api.check(self.api.SUMaterialGetColor(ref, C.byref(rgba)))
            color = [rgba.r / 255, rgba.g / 255, rgba.b / 255]
            self.api.check(self.api.SUMaterialGetUseOpacity(ref, C.byref(use_alpha)))
            if use_alpha.value:
                self.api.check(self.api.SUMaterialGetOpacity(ref, C.byref(alpha)))
                opacity = alpha.value
            texture_ref = Ref()
            if self.api.SUMaterialGetTexture(ref, C.byref(texture_ref)) == 0 and texture_ref.ptr:
                temp_file = self.texture_dir / (name + '.png')
                self.api.check(self.api.SUTextureWriteToFile(texture_ref, str(temp_file).encode('utf-8')))
                digest = _sha(temp_file)
                texture = digest + '.png'
                target = self.texture_dir / texture
                if not target.exists():
                    temp_file.rename(target)
                else:
                    temp_file.unlink()
                color = [1.0, 1.0, 1.0]
        material.GetPrim().SetDisplayName(original_name or name)
        shader = UsdShade.Shader.Define(self.stage, path + '/Surface')
        shader.CreateIdAttr('UsdPreviewSurface')
        shader.CreateInput('diffuseColor', Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(*color))
        shader.CreateInput('roughness', Sdf.ValueTypeNames.Float).Set(.7)
        shader.CreateInput('opacity', Sdf.ValueTypeNames.Float).Set(opacity)
        shader.CreateOutput('surface', Sdf.ValueTypeNames.Token)
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), 'surface')
        if texture:
            reader = UsdShade.Shader.Define(self.stage, path + '/UV')
            reader.CreateIdAttr('UsdPrimvarReader_float2')
            reader.CreateInput('varname', Sdf.ValueTypeNames.Token).Set('st')
            reader.CreateOutput('result', Sdf.ValueTypeNames.Float2)
            tex = UsdShade.Shader.Define(self.stage, path + '/Texture')
            tex.CreateIdAttr('UsdUVTexture')
            tex.CreateInput('file', Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(self.final_texture_dir + '/' + texture))
            tex.CreateInput('sourceColorSpace', Sdf.ValueTypeNames.Token).Set('sRGB')
            tex.CreateInput('wrapS', Sdf.ValueTypeNames.Token).Set('repeat')
            tex.CreateInput('wrapT', Sdf.ValueTypeNames.Token).Set('repeat')
            tex.CreateInput('st', Sdf.ValueTypeNames.Float2).ConnectToSource(reader.ConnectableAPI(), 'result')
            tex.CreateInput('scale', Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(1, 1, 1, opacity))
            tex.CreateOutput('rgb', Sdf.ValueTypeNames.Float3)
            tex.CreateOutput('a', Sdf.ValueTypeNames.Float)
            shader.GetInput('diffuseColor').ConnectToSource(tex.ConnectableAPI(), 'rgb')
            with Image.open(self.texture_dir / texture) as image:
                if image.convert('RGBA').getchannel('A').getextrema()[0] < 255:
                    shader.GetInput('opacity').ConnectToSource(tex.ConnectableAPI(), 'a')
        result = {'name': name, 'prim_path': path, 'original_name': original_name,
                  'color': color, 'opacity': opacity, 'texture': texture, 'usd_material': material}
        self.materials[key] = result
        return result

    def face_data(self, face, back, inherited, info, texture_handle, source_id):
        helper, uvhelper = Ref(), Ref()
        try:
            if inherited and info['texture'] and texture_handle:
                code = self.api.SUFaceGetUVHelperWithTextureHandle(face, not back, back, self.tw, texture_handle, C.byref(uvhelper))
                if code == 0:
                    code = self.api.SUMeshHelperCreateWithUVHelper(C.byref(helper), face, uvhelper)
                if code:
                    self.issues.append({'code': 'inherited_uv_fallback', 'source_face_id': source_id})
            if not helper.ptr:
                self.api.check(self.api.SUMeshHelperCreate(C.byref(helper), face))
            nv, nt, got = C.c_size_t(), C.c_size_t(), C.c_size_t()
            self.api.check(self.api.SUMeshHelperGetNumVertices(helper, C.byref(nv)))
            self.api.check(self.api.SUMeshHelperGetNumTriangles(helper, C.byref(nt)))
            if not nv.value or not nt.value:
                return None
            vertices = np.empty((nv.value, 3), np.float64)
            normals, stq = np.empty_like(vertices), np.zeros_like(vertices)
            indices = np.empty((nt.value, 3), np.uint64)
            self.api.check(self.api.SUMeshHelperGetVertices(helper, nv.value, vertices.ctypes.data_as(C.POINTER(Point)), C.byref(got)))
            self.api.check(self.api.SUMeshHelperGetNormals(helper, nv.value, normals.ctypes.data_as(C.POINTER(Point)), C.byref(got)))
            self.api.check(self.api.SUMeshHelperGetVertexIndices(helper, nt.value * 3, indices.ctypes.data_as(PSize), C.byref(got)))
            fn = self.api.SUMeshHelperGetBackSTQCoords if back else self.api.SUMeshHelperGetFrontSTQCoords
            if fn(helper, nv.value, stq.ctypes.data_as(C.POINTER(Point)), C.byref(got)):
                stq[:, 2] = 1.0
                if info['texture']:
                    self.issues.append({'code': 'uv_read_failure', 'source_face_id': source_id})
            q = stq[:, 2]
            if info['texture'] and np.any(np.abs(q) < 1e-12):
                self.issues.append({'code': 'invalid_projective_uv', 'source_face_id': source_id})
            uv = stq[:, :2] / np.where(np.abs(q) > 1e-12, q, 1)[:, None]
            if not all(np.isfinite(a).all() for a in (vertices, normals, uv)):
                raise ValueError('Source face contains non-finite geometry or attributes')
            if back:
                normals *= -1
                indices = indices[:, [0, 2, 1]]
            return vertices, normals, uv, indices.astype(np.int64)
        finally:
            if helper.ptr:
                self.api.SUMeshHelperRelease(C.byref(helper))
            if uvhelper.ptr:
                self.api.SUUVHelperRelease(C.byref(uvhelper))

    def emit_geometry(self, entities, transform, inherited, texture_handle, path, names, instance_ids):
        buckets = defaultdict(list)
        for ordinal, face in enumerate(self.api.refs('Faces', entities)):
            if not self.visible(self.api.SUFaceToDrawingElement(face)):
                self.stats['hidden_faces_skipped'] += 1
                continue
            face_id = self.api.persistent_id(self.api.SUFaceToEntity(face), f'face_{ordinal}')
            front, back = Ref(), Ref()
            self.api.SUFaceGetFrontMaterial(face, C.byref(front))
            self.api.SUFaceGetBackMaterial(face, C.byref(back))
            fm, bm = front if front.ptr else inherited, back if back.ptr else inherited
            finfo, binfo = self.material(fm), self.material(bm)
            distinct = fm.ptr != bm.ptr or (front.ptr and back.ptr and finfo['texture'])
            sides = [('front', False, finfo, not front.ptr), ('back', True, binfo, not back.ptr)] if distinct else [('both', False, finfo, not front.ptr)]
            for side, is_back, info, inherited_side in sides:
                data = self.face_data(face, is_back, inherited_side, info, texture_handle, face_id)
                if data is not None:
                    buckets[(side, info['name'])].append((*data, face_id, info))
        if not buckets:
            return
        direct_path = path + '/DirectGeometry'
        direct = UsdGeom.Xform.Define(self.stage, direct_path).GetPrim()
        direct.SetDisplayName(names[-1] if names else 'Root geometry')
        _attribute(direct, 'su:sourcePath', json.dumps(names, ensure_ascii=False))
        _attribute(direct, 'su:instancePath', json.dumps(instance_ids))
        _attribute(direct, 'su:objectRoot', True, Sdf.ValueTypeNames.Bool)
        linear, translate = transform[:3, :3], transform[:3, 3]
        normal_matrix = np.linalg.inv(linear)
        flip = np.linalg.det(linear) < 0
        for (side, material_name), chunks in buckets.items():
            points, corners, uv_corners, faces, face_ids = [], [], [], [], []
            offset = 0
            for vertices, normals, uv, indices, face_id, info in chunks:
                xyz = (vertices @ linear.T + translate) * .0254
                normal = normals @ normal_matrix
                lengths = np.linalg.norm(normal, axis=1)
                normal /= np.where(lengths > 1e-15, lengths, 1)[:, None]
                ix = indices[:, [0, 2, 1]] if flip else indices
                cross = np.cross(xyz[ix[:, 1]] - xyz[ix[:, 0]], xyz[ix[:, 2]] - xyz[ix[:, 0]])
                keep = np.any(cross != 0, axis=1)
                self.stats['zero_area_triangles_omitted'] += int((~keep).sum())
                ix = ix[keep]
                if not len(ix):
                    continue
                corner_normal = normal[ix].reshape(-1, 3)
                bad = np.linalg.norm(corner_normal, axis=1) < .99
                if bad.any():
                    geo = cross[keep]
                    geo /= np.linalg.norm(geo, axis=1)[:, None]
                    corner_normal[bad] = np.repeat(geo, 3, axis=0)[bad]
                    self.stats['zero_normals_repaired'] += int(bad.sum())
                points.append(xyz)
                corners.append(corner_normal)
                uv_corners.append(uv[ix].reshape(-1, 2))
                faces.append(ix + offset)
                face_ids.extend([face_id] * len(ix))
                offset += len(vertices)
            if not faces:
                continue
            world_points = np.concatenate(points)
            vertices, indices = world_points.astype(np.float32), np.concatenate(faces).ravel().astype(np.int32)
            rounding_error = float(np.max(np.abs(vertices.astype(np.float64) - world_points)))
            self.stats['max_position_rounding_error_m'] = max(self.stats['max_position_rounding_error_m'], rounding_error)
            if rounding_error > .0001:
                self.issues.append({'code': 'large_coordinate_precision_loss', 'object_path': direct_path,
                                    'max_axis_error_m': rounding_error})
            normals, uv = np.concatenate(corners).astype(np.float32), np.concatenate(uv_corners).astype(np.float32)
            mesh_path = direct_path + '/' + side + '_' + material_name
            mesh = UsdGeom.Mesh.Define(self.stage, mesh_path)
            mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(vertices))
            mesh.CreateFaceVertexIndicesAttr(Vt.IntArray.FromNumpy(indices))
            mesh.CreateFaceVertexCountsAttr(Vt.IntArray.FromNumpy(np.full(len(indices) // 3, 3, np.int32)))
            mesh.CreateNormalsAttr(Vt.Vec3fArray.FromNumpy(normals))
            mesh.SetNormalsInterpolation('faceVarying')
            mesh.CreateSubdivisionSchemeAttr('none')
            mesh.CreateDoubleSidedAttr(side == 'both')
            mesh.CreateOrientationAttr('rightHanded')
            mesh.CreateExtentAttr(Vt.Vec3fArray.FromNumpy(np.stack((vertices.min(0), vertices.max(0)))))
            primvar = UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('st', Sdf.ValueTypeNames.TexCoord2fArray, 'faceVarying')
            primvar.Set(Vt.Vec2fArray.FromNumpy(uv))
            UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(chunks[0][-1]['usd_material'])
            _attribute(mesh.GetPrim(), 'su:side', side)
            _attribute(mesh.GetPrim(), 'su:sourceFaceIds', face_ids, Sdf.ValueTypeNames.StringArray)
            self.objects.append({'prim_path': mesh_path, 'object_path': direct_path, 'source_path': names,
                                 'instance_path': instance_ids, 'side': side, 'triangles': len(indices) // 3,
                                 'material': chunks[0][-1]['prim_path'],
                                 'attribute_signature': _mesh_signature(vertices, indices, normals, uv),
                                 'component_signatures': {key: _mesh_signature(value) for key, value in
                                                          [('points', vertices), ('indices', indices), ('normals', normals), ('uv', uv)]}})
            self.stats['triangles'] += len(indices) // 3
            self.stats['meshes'] += 1

    def traverse(self, entities, transform, path, names, ids, inherited=None, texture_handle=0, ancestors=()):
        inherited = inherited or Ref()
        if len(ids) > 100 or entities.ptr in ancestors:
            raise ValueError('Cyclic or excessive SketchUp component nesting')
        self.emit_geometry(entities, transform, inherited, texture_handle, path, names, ids)
        images = self.api.refs('Images', entities)
        if images:
            self.issues.append({'code': 'image_entities_omitted', 'instance_path': ids, 'count': len(images)})
        groups, instances = self.api.refs('Groups', entities), self.api.refs('Instances', entities)
        group_ptrs = {self.api.SUGroupToComponentInstance(g).ptr for g in groups}
        children = [(g, True) for g in groups] + [(i, False) for i in instances if i.ptr not in group_ptrs]
        used_ids = set()
        for ordinal, (child, is_group) in enumerate(children):
            inst = self.api.SUGroupToComponentInstance(child) if is_group else child
            element = self.api.SUGroupToDrawingElement(child) if is_group else self.api.SUComponentInstanceToDrawingElement(child)
            source_id = self.api.persistent_id(self.api.SUComponentInstanceToEntity(inst), f'ordinal_{ordinal}')
            if source_id in used_ids:
                source_id += '_ordinal_' + str(ordinal)
            used_ids.add(source_id)
            child_entities, definition = Ref(), Ref()
            if is_group:
                self.api.check(self.api.SUGroupGetEntities(child, C.byref(child_entities)))
                name = self.api.name('SUGroupGetName', child)
                definition_name = ''
            else:
                self.api.check(self.api.SUComponentInstanceGetDefinition(inst, C.byref(definition)))
                self.api.check(self.api.SUComponentDefinitionGetEntities(definition, C.byref(child_entities)))
                definition_name = self.api.name('SUComponentDefinitionGetName', definition)
                name = self.api.name('SUComponentInstanceGetName', inst) or definition_name
            name = name or '(unnamed)'
            visible = self.visible(element)
            raw_transform = Transform()
            self.api.check(self.api.SUComponentInstanceGetTransform(inst, C.byref(raw_transform)))
            local = np.ctypeslib.as_array(raw_transform.values).reshape((4, 4), order='F').copy()
            if not np.isfinite(local).all() or not np.allclose(local[3], [0, 0, 0, 1], atol=1e-12, rtol=0) or abs(np.linalg.det(local[:3, :3])) < 1e-15:
                raise ValueError('Invalid or singular source instance transform')
            layer = Ref()
            layer_name = ''
            if self.api.SUDrawingElementGetLayer(element, C.byref(layer)) == 0 and layer.ptr:
                layer_name = self.api.name('SULayerGetName', layer)
            child_path = path + '/i_' + source_id
            record = {'prim_path': child_path, 'source_id': source_id, 'instance_path': ids + [source_id],
                      'source_path': names + [name], 'name': name, 'definition_name': definition_name,
                      'layer': layer_name, 'visible': visible, 'local_transform_inches': local.tolist()}
            self.hierarchy.append(record)
            if not visible:
                self.stats['hidden_instances_skipped'] += 1
                continue
            xform = UsdGeom.Xform.Define(self.stage, child_path).GetPrim()
            xform.SetDisplayName(name)
            for attr_name, value in [('su:sourceId', source_id), ('su:sourcePath', json.dumps(names + [name], ensure_ascii=False)),
                                     ('su:instancePath', json.dumps(ids + [source_id])), ('su:layer', layer_name)]:
                _attribute(xform, attr_name, value)
            own = Ref()
            self.api.SUDrawingElementGetMaterial(element, C.byref(own))
            material = own if own.ptr else inherited
            handle_value = texture_handle
            if own.ptr:
                info = self.material(own)
                handle_value = 0
                if info['texture']:
                    handle = C.c_long()
                    if self.api.SUTextureWriterLoadEntity(self.tw, self.api.SUComponentInstanceToEntity(inst), C.byref(handle)) == 0:
                        handle_value = handle.value
                    else:
                        self.issues.append({'code': 'inherited_texture_handle_failure', 'instance_path': ids + [source_id]})
            self.traverse(child_entities, transform @ local, child_path, names + [name], ids + [source_id], material, handle_value, ancestors + (entities.ptr,))


def import_skp(source: Path, output: Path, *, sdk_path: Path | None = None, work_dir: Path | None = None) -> dict:
    """Import a visible SKP scene without modifying it or overwriting output.

    The return status is ``needs_review`` when image entities/UV errors prevent
    a fidelity claim. In that case callers must not mark delivery complete.
    ``work_dir`` is accepted as an optional temporary-files parent.
    """
    source, output = Path(source).expanduser().resolve(), Path(output).expanduser().resolve()
    if source.suffix.lower() != '.skp' or not source.is_file():
        raise ValueError('source must be an existing .skp file')
    if output.suffix.lower() not in ('.usd', '.usdc', '.usda'):
        raise ValueError('output must end in .usd, .usdc or .usda')
    texture_output = output.with_name(output.stem + '_textures')
    info_output = output.with_name(output.stem + '_source-info.json')
    if any(p.exists() for p in (output, texture_output, info_output)):
        raise FileExistsError('Import output or its sidecars already exist; choose a new output path.')
    output.parent.mkdir(parents=True, exist_ok=True)
    source_hash = _sha(source)
    temporary_parent = Path(work_dir).resolve() if work_dir else None
    if temporary_parent:
        temporary_parent.mkdir(parents=True, exist_ok=True)
    with _SDK_LOCK, tempfile.TemporaryDirectory(prefix='su_usd_import_', dir=temporary_parent) as temporary:
        folder = Path(temporary)
        textures = folder / texture_output.name
        textures.mkdir()
        temp_usd = folder / ('scene' + output.suffix.lower())
        stage = Usd.Stage.CreateNew(str(temp_usd))
        UsdGeom.SetStageMetersPerUnit(stage, 1.0)
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
        root = UsdGeom.Xform.Define(stage, '/Model')
        stage.SetDefaultPrim(root.GetPrim())
        _attribute(root.GetPrim(), 'su:sourceSha256', source_hash)
        api = API(sdk_path)
        model, importer = Ref(), None
        try:
            api.check(api.SUModelCreateFromFile(C.byref(model), str(source).encode('utf-8')))
            entities = Ref()
            api.check(api.SUModelGetEntities(model, C.byref(entities)))
            importer = _Importer(api, stage, textures, texture_output.name, source_hash)
            importer.traverse(entities, np.eye(4), '/Model', [], [])
            if not importer.stats['meshes']:
                raise ValueError('No visible nondegenerate face geometry was found.')
            report = {'schema_version': 1, 'source_name': source.name, 'source_sha256': source_hash,
                      'status': 'needs_review' if importer.issues else 'passed',
                      'units': 'meters', 'up_axis': 'Z', 'counts': dict(importer.stats),
                      'issues': importer.issues, 'hierarchy': importer.hierarchy,
                      'object_details': importer.objects,
                      'materials': [{k: v for k, v in m.items() if k != 'usd_material'} for m in importer.materials.values()],
                      'id_scope': 'source SHA256 plus persistent instance chain; ordinal fallback is source-version scoped',
                      'transforms': 'World positions baked into mesh points; identity Xforms retain instance hierarchy.',
                      'limitations': ['Component instances are expanded, not authored as shared USD prototypes.',
                                      'Image entities require review; imported face textures retain original content.']}
            stage.GetRootLayer().Save()
        finally:
            if importer:
                importer.close()
            if model.ptr:
                api.SUModelRelease(C.byref(model))
            api.close()
        stage = None
        check = Usd.Stage.Open(str(temp_usd))
        expected_meshes = {item['prim_path']: item for item in report['object_details']}
        actual_meshes = set()
        for prim in check.Traverse():
            if prim.IsA(UsdGeom.Mesh):
                mesh = UsdGeom.Mesh(prim)
                points = np.asarray(mesh.GetPointsAttr().Get(), np.float32)
                indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get(), np.int32)
                if not np.isfinite(points).all() or indices.min() < 0 or indices.max() >= len(points):
                    raise ValueError('Reopened USD contains invalid mesh geometry.')
                normals = np.asarray(mesh.GetNormalsAttr().Get(), np.float32)
                uv = np.asarray(UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Get(), np.float32)
                record = expected_meshes[str(prim.GetPath())]
                if _mesh_signature(points, indices, normals, uv) != record['attribute_signature']:
                    actual = {key: _mesh_signature(value) for key, value in
                              [('points', points), ('indices', indices), ('normals', normals), ('uv', uv)]}
                    different = [key for key in actual if actual[key] != record['component_signatures'][key]]
                    raise ValueError('Reopened USD attributes differ from the SDK-derived mesh: '
                                     + str(prim.GetPath()) + ' components=' + ','.join(different))
                if str(UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()[0].GetPath()) != record['material']:
                    raise ValueError('Reopened USD material binding differs from the source.')
                actual_meshes.add(str(prim.GetPath()))
            for attr in prim.GetAttributes():
                if attr.GetTypeName() == Sdf.ValueTypeNames.Asset and attr.Get() and not attr.Get().resolvedPath:
                    raise ValueError('Reopened USD has an unresolved texture reference.')
        if actual_meshes != set(expected_meshes):
            raise ValueError('Reopened USD mesh coverage differs from the source.')
        check = None
        if _sha(source) != source_hash:
            raise RuntimeError('Source changed during import; output was not published.')
        report['source_unchanged'] = True
        temp_info = folder / 'source-info.json'
        _write_json(temp_info, report)
        # Move via staging files on the destination drive for atomic USD commit.
        if any(p.exists() for p in (output, texture_output, info_output)):
            raise FileExistsError('An output appeared during import.')
        shutil.copytree(textures, texture_output)
        staging_usd = output.with_name(output.name + '.writing')
        try:
            shutil.copy2(temp_info, info_output)
            shutil.copy2(temp_usd, staging_usd)
            os.replace(staging_usd, output)
        except Exception:
            if staging_usd.exists():
                staging_usd.unlink()
            if info_output.exists():
                info_output.unlink()
            shutil.rmtree(texture_output)
            raise
    return {'usd_path': str(output), 'source_info_path': str(info_output), 'status': report['status'], 'report': report}
