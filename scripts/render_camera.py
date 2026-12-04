"""Load an explicit external USD camera snapshot into the render copy only."""
import hashlib
import json
import math
from pathlib import Path


def load_camera(path, name, source_sha256):
    path=Path(path).resolve()
    raw=path.read_bytes()
    document=json.loads(raw.decode('utf-8-sig'))
    if document.get('schema')!='su_usd_preview_cameras' or document.get('schema_version')!=1:
        raise ValueError('Unsupported external camera file schema')
    if document.get('matrix_convention')!='usd_row_vector_world':
        raise ValueError('Camera matrix convention must be explicit')
    if document.get('up_axis') not in {'Y','Z'}:
        raise ValueError('External camera up axis must be Y or Z')
    units=document.get('meters_per_unit')
    if not isinstance(units,(int,float)) or not math.isfinite(units) or units<=0:
        raise ValueError('Invalid external camera units')
    if document.get('render_source_sha256') not in {None,source_sha256}:
        raise ValueError('External camera is bound to a different render source')
    choices=[c for c in document['cameras'] if name in {c['name'],c['prim_path']}]
    if len(choices)!=1:
        raise ValueError('External camera name must resolve to exactly one saved view: '+name)
    camera=choices[0]
    matrix=camera['world_matrix']
    if len(matrix)!=4 or any(len(row)!=4 for row in matrix) or not all(math.isfinite(float(x)) for row in matrix for x in row):
        raise ValueError('Invalid external camera world matrix')
    if any(abs(float(matrix[i][3]))>1e-10 for i in range(3)) or abs(float(matrix[3][3])-1)>1e-10:
        raise ValueError('External camera matrix is not affine USD row-vector data')
    values=camera['parameters']
    if values['projection'] not in {'perspective','orthographic'}:
        raise ValueError('Unsupported external camera projection')
    for key in ('focalLength','horizontalAperture','verticalAperture'):
        if not math.isfinite(values[key]) or values[key]<=0:
            raise ValueError('Invalid external camera '+key)
    near,far=values['clippingRange']
    if not all(math.isfinite(x) for x in (near,far)) or not 0<near<far:
        raise ValueError('Invalid external camera clipping range')
    record={'file':str(path),'file_sha256':hashlib.sha256(raw).hexdigest(),
            'camera_name':camera['name'],'original_prim_path':camera['prim_path'],
            'camera_source':document.get('source'),'camera_source_sha256':document.get('source_sha256'),
            'render_source_sha256':source_sha256,'saved_world_matrix':matrix,
            'meters_per_unit':units,'up_axis':document['up_axis'],'parameters':values,
            'policy':'external saved view created only in Blender; source USD is unchanged'}
    return camera,document,record


def create_camera(bpy, scene, camera, document):
    from mathutils import Matrix
    values=camera['parameters'];units=document['meters_per_unit']
    data=bpy.data.cameras.new(camera['name'])
    cam=bpy.data.objects.new(camera['name'],data)
    scene.collection.objects.link(cam)
    matrix=Matrix(camera['world_matrix']).transposed()
    matrix.translation*=units
    if document['up_axis']=='Y':
        matrix=Matrix.Rotation(math.pi/2,4,'X')@matrix
    cam.matrix_world=matrix
    data.type='ORTHO' if values['projection']=='orthographic' else 'PERSP'
    data.sensor_fit='HORIZONTAL'
    data.lens=values['focalLength']
    data.sensor_width=values['horizontalAperture']
    data.sensor_height=values['verticalAperture']
    data.shift_x=values.get('horizontalApertureOffset',0)/values['horizontalAperture']
    data.shift_y=values.get('verticalApertureOffset',0)/values['horizontalAperture']
    # USD camera apertures are in tenths of the stage's world unit.  For a
    # perspective view the focal/aperture ratio is sufficient; orthographic
    # framing needs an explicit conversion to Blender's metre scene units.
    if data.type=='ORTHO':data.ortho_scale=values['horizontalAperture']*units/10
    data.clip_start=values['clippingRange'][0]*units
    data.clip_end=values['clippingRange'][1]*units
    fstop=values.get('fStop',0);focus=values.get('focusDistance',0)
    if fstop>0 and focus>0:
        data.dof.use_dof=True;data.dof.aperture_fstop=fstop;data.dof.focus_distance=focus*units
    return cam
