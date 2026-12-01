"""Read the saved SketchUp camera without editing the source model."""
from __future__ import annotations

import ctypes as C
from pathlib import Path

from .api import API, PRef, Point, Ref


def read_camera(source: Path, *, sdk_path: Path | None = None) -> dict:
    api, model = API(sdk_path), Ref()
    try:
        api.fn('SUModelGetCamera', [Ref, PRef])
        api.fn('SUCameraGetOrientation', [Ref, C.POINTER(Point), C.POINTER(Point), C.POINTER(Point)])
        api.fn('SUCameraGetPerspective', [Ref, C.POINTER(C.c_bool)])
        api.fn('SUCameraGetFOVIsHeight', [Ref, C.POINTER(C.c_bool)])
        for name in ('SUCameraGetPerspectiveFrustumFOV', 'SUCameraGetOrthographicFrustumHeight', 'SUCameraGetAspectRatio'):
            api.fn(name, [Ref, C.POINTER(C.c_double)])
        api.check(api.SUModelCreateFromFile(C.byref(model), str(Path(source).resolve()).encode('utf-8')))
        camera, eye, target, up = Ref(), Point(), Point(), Point()
        api.check(api.SUModelGetCamera(model, C.byref(camera)))
        api.check(api.SUCameraGetOrientation(camera, C.byref(eye), C.byref(target), C.byref(up)))
        perspective, vertical = C.c_bool(), C.c_bool()
        api.check(api.SUCameraGetPerspective(camera, C.byref(perspective)))
        api.check(api.SUCameraGetFOVIsHeight(camera, C.byref(vertical)))
        result = {'source': str(Path(source).resolve()), 'units': 'meters', 'up_axis': 'Z',
                  'eye': [eye.x * .0254, eye.y * .0254, eye.z * .0254],
                  'target': [target.x * .0254, target.y * .0254, target.z * .0254],
                  'up': [up.x, up.y, up.z], 'perspective': perspective.value,
                  'fov_is_height': vertical.value}
        for name, key, factor in [('SUCameraGetPerspectiveFrustumFOV', 'fov_degrees', 1),
                                  ('SUCameraGetOrthographicFrustumHeight', 'orthographic_height', .0254),
                                  ('SUCameraGetAspectRatio', 'aspect_ratio', 1)]:
            value = C.c_double()
            if getattr(api, name)(camera, C.byref(value)) == 0:
                result[key] = value.value * factor
        return result
    finally:
        if model.ptr:
            api.SUModelRelease(C.byref(model))
        api.close()
