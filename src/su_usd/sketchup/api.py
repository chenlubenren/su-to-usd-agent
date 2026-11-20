"""Small, typed binding to the read-only parts of the SketchUp C API."""
from __future__ import annotations

import ctypes as C
import os
from pathlib import Path


class Ref(C.Structure):
    _fields_ = [('ptr', C.c_void_p)]


class Point(C.Structure):
    _fields_ = [('x', C.c_double), ('y', C.c_double), ('z', C.c_double)]


class Transform(C.Structure):
    _fields_ = [('values', C.c_double * 16)]


class Color(C.Structure):
    _fields_ = [('r', C.c_ubyte), ('g', C.c_ubyte), ('b', C.c_ubyte), ('a', C.c_ubyte)]


PRef, PSize = C.POINTER(Ref), C.POINTER(C.c_size_t)


class API:
    def __init__(self, sdk_path: Path | None = None):
        configured = sdk_path or os.environ.get('SKETCHUP_SDK_DIR')
        if not configured:
            raise ValueError('Set SKETCHUP_SDK_DIR or pass sdk_path to the SketchUp SDK directory.')
        location = Path(configured).expanduser().resolve()
        dll = location if location.is_file() else location / 'SketchUpAPI.dll'
        if os.name != 'nt':
            raise RuntimeError('The bundled importer currently supports the Windows SketchUp C SDK only.')
        if not dll.is_file():
            raise FileNotFoundError('SketchUpAPI.dll was not found in the configured SDK location.')
        self.cookie = os.add_dll_directory(str(dll.parent))
        self.dll = C.CDLL(str(dll))
        self.fn('SUInitialize', [], None)
        self.fn('SUTerminate', [], None)
        self.fn('SUModelCreateFromFile', [PRef, C.c_char_p])
        self.fn('SUModelRelease', [PRef])
        self.fn('SUModelGetEntities', [Ref, PRef])
        self.fn('SUDrawingElementGetHidden', [Ref, C.POINTER(C.c_bool)])
        self.fn('SUDrawingElementGetLayer', [Ref, PRef])
        self.fn('SUDrawingElementGetMaterial', [Ref, PRef])
        self.fn('SULayerGetVisibility', [Ref, C.POINTER(C.c_bool)])
        self.fn('SUComponentInstanceGetDefinition', [Ref, PRef])
        self.fn('SUComponentDefinitionGetEntities', [Ref, PRef])
        self.fn('SUGroupGetEntities', [Ref, PRef])
        self.fn('SUComponentInstanceGetTransform', [Ref, C.POINTER(Transform)])
        for n in ('SUFaceGetFrontMaterial', 'SUFaceGetBackMaterial', 'SUMaterialGetTexture'):
            self.fn(n, [Ref, PRef])
        self.fn('SUMaterialGetColor', [Ref, C.POINTER(Color)])
        self.fn('SUMaterialGetOpacity', [Ref, C.POINTER(C.c_double)])
        self.fn('SUMaterialGetUseOpacity', [Ref, C.POINTER(C.c_bool)])
        self.fn('SUTextureWriteToFile', [Ref, C.c_char_p])
        self.fn('SUStringCreate', [PRef])
        self.fn('SUStringGetUTF8Length', [Ref, PSize])
        self.fn('SUStringGetUTF8', [Ref, C.c_size_t, C.c_void_p, PSize])
        self.fn('SUStringRelease', [PRef])
        for n in ('SUMaterialGetName', 'SUComponentInstanceGetName', 'SUComponentDefinitionGetName', 'SUGroupGetName', 'SULayerGetName'):
            self.fn(n, [Ref, PRef])
        for n in ('SUFaceToDrawingElement', 'SUComponentInstanceToDrawingElement', 'SUGroupToDrawingElement', 'SUGroupToComponentInstance', 'SUComponentInstanceToEntity', 'SUFaceToEntity'):
            self.fn(n, [Ref], Ref)
        for kind in ('Faces', 'Groups', 'Instances', 'Images'):
            self.fn('SUEntitiesGetNum' + kind, [Ref, PSize])
            self.fn('SUEntitiesGet' + kind, [Ref, C.c_size_t, PRef, PSize])
        self.fn('SUMeshHelperCreate', [PRef, Ref])
        self.fn('SUMeshHelperCreateWithUVHelper', [PRef, Ref, Ref])
        self.fn('SUMeshHelperRelease', [PRef])
        self.fn('SUMeshHelperGetNumTriangles', [Ref, PSize])
        self.fn('SUMeshHelperGetNumVertices', [Ref, PSize])
        for n in ('SUMeshHelperGetVertices', 'SUMeshHelperGetNormals', 'SUMeshHelperGetFrontSTQCoords', 'SUMeshHelperGetBackSTQCoords'):
            self.fn(n, [Ref, C.c_size_t, C.POINTER(Point), PSize])
        self.fn('SUMeshHelperGetVertexIndices', [Ref, C.c_size_t, PSize, PSize])
        self.fn('SUTextureWriterCreate', [PRef])
        self.fn('SUTextureWriterRelease', [PRef])
        self.fn('SUTextureWriterLoadEntity', [Ref, Ref, C.POINTER(C.c_long)])
        self.fn('SUFaceGetUVHelperWithTextureHandle', [Ref, C.c_bool, C.c_bool, Ref, C.c_long, PRef])
        self.fn('SUUVHelperRelease', [PRef])
        if hasattr(self.dll, 'SUEntityGetPersistentID'):
            self.fn('SUEntityGetPersistentID', [Ref, C.POINTER(C.c_int64)])
        if hasattr(self.dll, 'SULayerGetParentLayerFolder'):
            self.fn('SULayerGetParentLayerFolder', [Ref, PRef])
            self.fn('SULayerFolderGetVisibility', [Ref, C.POINTER(C.c_bool)])
            self.fn('SULayerFolderGetParentLayerFolder', [Ref, PRef])
        self.SUInitialize()
        self.closed = False

    def close(self):
        if not self.closed:
            self.SUTerminate()
            self.cookie.close()
            self.closed = True

    def fn(self, name, args, result=C.c_int):
        function = getattr(self.dll, name)
        function.argtypes, function.restype = args, result
        setattr(self, name, function)
        return function

    @staticmethod
    def check(code):
        if code != 0:
            raise RuntimeError(f'SketchUp C API error {code}')

    def refs(self, kind, entities):
        count = C.c_size_t()
        self.check(getattr(self, 'SUEntitiesGetNum' + kind)(entities, C.byref(count)))
        if not count.value:
            return []
        array = (Ref * count.value)()
        self.check(getattr(self, 'SUEntitiesGet' + kind)(entities, count.value, array, C.byref(count)))
        return list(array[:count.value])

    def name(self, function, entity):
        value = Ref()
        self.check(self.SUStringCreate(C.byref(value)))
        try:
            if getattr(self, function)(entity, C.byref(value)) != 0:
                return ''
            size = C.c_size_t()
            self.check(self.SUStringGetUTF8Length(value, C.byref(size)))
            result = C.create_string_buffer(size.value + 1)
            self.check(self.SUStringGetUTF8(value, len(result), result, C.byref(size)))
            return result.value.decode('utf-8')
        finally:
            self.SUStringRelease(C.byref(value))

    def persistent_id(self, entity, fallback):
        value = C.c_int64()
        if hasattr(self, 'SUEntityGetPersistentID') and self.SUEntityGetPersistentID(entity, C.byref(value)) == 0 and value.value:
            return str(value.value)
        return str(fallback)
