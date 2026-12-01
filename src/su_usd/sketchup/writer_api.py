"""Typed write operations used by the USD-to-SKP synchronization exporter.

The SDK is supplied by the user, never redistributed with this package.
"""
from __future__ import annotations

import ctypes as C

from .api import API, Color, PRef, PSize, Point, Ref, Transform


class Point2(C.Structure):
    _fields_ = [('x', C.c_double), ('y', C.c_double)]


class MaterialInput(C.Structure):
    # Layout documented in SketchUpAPI/model/geometry_input.h.
    _fields_ = [('num_uv_coords', C.c_size_t), ('uv_coords', Point2 * 4),
                ('vertex_indices', C.c_size_t * 4), ('material', Ref)]


class Box(C.Structure):
    _fields_ = [('min', Point), ('max', Point)]


class WriterAPI(API):
    def __init__(self, sdk_path=None):
        super().__init__(sdk_path)
        self.fn('SUModelCreate', [PRef])
        self.fn('SUModelSaveToFile', [Ref, C.c_char_p])
        self.fn('SUGroupCreate', [PRef])
        self.fn('SUEntitiesAddGroup', [Ref, Ref])
        self.fn('SUEntitiesErase', [Ref, C.c_size_t, PRef])
        self.fn('SUGroupSetName', [Ref, C.c_char_p])
        self.fn('SUGroupSetTransform', [Ref, C.POINTER(Transform)])
        self.fn('SUGeometryInputCreate', [PRef])
        self.fn('SUGeometryInputRelease', [PRef])
        self.fn('SUGeometryInputSetVertices', [Ref, C.c_size_t, C.POINTER(Point)])
        self.fn('SUGeometryInputAddFace', [Ref, PRef, PSize])
        self.fn('SUGeometryInputFaceSetFrontMaterial', [Ref, C.c_size_t, C.POINTER(MaterialInput)])
        self.fn('SUGeometryInputFaceSetBackMaterial', [Ref, C.c_size_t, C.POINTER(MaterialInput)])
        self.fn('SUEntitiesFill', [Ref, Ref, C.c_bool])
        self.fn('SULoopInputCreate', [PRef])
        self.fn('SULoopInputRelease', [PRef])
        self.fn('SULoopInputAddVertexIndex', [Ref, C.c_size_t])
        self.fn('SULoopInputEdgeSetSoft', [Ref, C.c_size_t, C.c_bool])
        self.fn('SULoopInputEdgeSetSmooth', [Ref, C.c_size_t, C.c_bool])
        self.fn('SULoopInputEdgeSetHidden', [Ref, C.c_size_t, C.c_bool])
        self.fn('SUMaterialCreate', [PRef])
        self.fn('SUMaterialSetName', [Ref, C.c_char_p])
        self.fn('SUMaterialSetColor', [Ref, C.POINTER(Color)])
        self.fn('SUMaterialSetOpacity', [Ref, C.c_double])
        self.fn('SUMaterialSetUseOpacity', [Ref, C.c_bool])
        self.fn('SUModelAddMaterials', [Ref, C.c_size_t, PRef])
        self.fn('SUTextureCreateFromFile', [PRef, C.c_char_p, C.c_double, C.c_double])
        self.fn('SUMaterialSetTexture', [Ref, Ref])
        self.fn('SUEntitiesGetBoundingBox', [Ref, C.POINTER(Box)])
