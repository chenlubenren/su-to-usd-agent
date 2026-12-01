"""Validate metadata 2.3.0 and scene-understanding contracts without inferring semantics.

The metadata schema is transcribed from scene000000_metadata.json v2.3.0.
The understanding schema is transcribed from the handoff README, not its legacy sample.
No complete scene_metainfo geometry/physics schema was supplied. When such a file is
used, this module only checks its documented ID/room/scene linkage fields.
"""
from __future__ import annotations
import hashlib
import json
import math
from pathlib import Path
import re


class Review:
    def __init__(self):
        self.errors = []
        self.limits = []

    def check(self, condition, path, message):
        if not condition:
            self.errors.append({'path': path, 'message': message})
        return bool(condition)

    def keys(self, value, path, required, optional=()):
        if not self.check(isinstance(value, dict), path, 'must be an object'):
            return False
        required, optional = set(required), set(optional)
        self.check(required <= value.keys(), path, 'missing fields: ' + ', '.join(sorted(required-value.keys())))
        self.check(value.keys() <= required | optional, path, 'unknown fields: ' + ', '.join(sorted(value.keys()-required-optional)))
        return required <= value.keys()

    def string(self, value, path, nullable=False):
        return self.check((nullable and value is None) or (isinstance(value, str) and bool(value.strip())), path, 'must be a nonempty string' + (' or null' if nullable else ''))

    def number(self, value, path, nullable=False, integer=False, nonnegative=False):
        valid = nullable and value is None
        if not valid:
            valid = type(value) is int if integer else type(value) in (int, float)
            valid = valid and math.isfinite(value) and (not nonnegative or value >= 0)
        return self.check(valid, path, 'must be a finite ' + ('integer' if integer else 'number') + (' or null' if nullable else '') + (' >= 0' if nonnegative else ''))

    def array(self, value, path, length=None):
        return self.check(isinstance(value, list) and (length is None or len(value) == length), path, 'must be an array' + (f' of length {length}' if length is not None else ''))

    def vector(self, value, path, length, nullable=False):
        if nullable and value is None:
            return True
        if not self.array(value, path, length):
            return False
        return all([self.number(v, f'{path}[{i}]') for i, v in enumerate(value)])

    def string_array(self, value, path):
        if self.array(value, path):
            for i, item in enumerate(value):
                self.string(item, f'{path}[{i}]')

    def report(self):
        return {'status': 'failed' if self.errors else ('passed_with_limits' if self.limits else 'passed'), 'errors': self.errors, 'limits': self.limits}


METADATA_FIELDS = ('schema', 'schema_version', 'generated_at', 'scene_id', 'units', 'coordinate_system', 'usd', 'products', 'materials', 'build_stats')
PRODUCT_FIELDS = ('id', 'name', 'prim_path', 'type', 'model_path', 'mesh_stats', 'material_slots', 'transform', 'world_aabb', 'simulation')
MESH_FIELDS = ('mesh_count', 'vertex_count', 'face_count', 'uv_layer_count', 'vertex_color_layer_count', 'material_slot_count')
MATERIAL_FIELDS = ('name', 'prim_path', 'base_color_rgba', 'roughness', 'metallic', 'emission_rgb', 'emission_strength', 'alpha', 'maps', 'physics')
UNDERSTANDING_REQUIRED = ('schema_version', 'scene_id', 'objects', 'rooms', 'relations', 'inputs', 'build_status', 'understanding_errors')
UNDERSTANDING_OPTIONAL = ('model', 'prompt_version', 'views', 'chunk_count', 'objects_per_request', 'understanding_settings', 'cache_key', 'environment_setup_sha256', 'repair_provenance', 'source_cache_key', 'public_language_profile_sha256')
OBJECT_REQUIRED = ('object_id', 'room_id', 'description', 'aliases', 'referring_expressions', 'relations')
OBJECT_OPTIONAL = ('appearance', 'identity_attributes', 'spatial_description')


def validate_metadata(data, review=None):
    r = review or Review()
    if not r.keys(data, 'metadata', METADATA_FIELDS):
        return r
    r.check(data['schema'] == 'isaac_standardized_scene_metadata', 'metadata.schema', 'must match supplied metadata schema')
    r.check(data['schema_version'] == '2.3.0', 'metadata.schema_version', 'must be string 2.3.0')
    for key in ('generated_at', 'scene_id'):
        r.string(data[key], 'metadata.'+key)
    if r.keys(data['units'], 'metadata.units', ('length', 'angle', 'mass')):
        r.check(data['units'] == {'length': 'meters', 'angle': 'radians', 'mass': 'kilograms'}, 'metadata.units', 'must match documented units')
    if r.keys(data['coordinate_system'], 'metadata.coordinate_system', ('handedness', 'stage_up_axis', 'note')):
        r.check(data['coordinate_system']['handedness'] == 'right', 'metadata.coordinate_system.handedness', 'must be right')
        r.check(data['coordinate_system']['stage_up_axis'] in ('Y', 'Z'), 'metadata.coordinate_system.stage_up_axis', 'must be Y or Z')
        r.string(data['coordinate_system']['note'], 'metadata.coordinate_system.note')
    if r.keys(data['usd'], 'metadata.usd', ('file', 'root_prim_path', 'meters_per_unit', 'kilograms_per_unit')):
        for key in ('file', 'root_prim_path'):
            r.string(data['usd'][key], 'metadata.usd.'+key)
        for key in ('meters_per_unit', 'kilograms_per_unit'):
            if r.number(data['usd'][key], 'metadata.usd.'+key):
                r.check(data['usd'][key] > 0, 'metadata.usd.'+key, 'must be positive')
    ids, paths = [], []
    if r.array(data['products'], 'metadata.products'):
        for i, p in enumerate(data['products']):
            at = f'metadata.products[{i}]'
            if not r.keys(p, at, PRODUCT_FIELDS):
                continue
            for key in ('id', 'name', 'prim_path', 'model_path'):
                r.string(p[key], at+'.'+key)
            r.string(p['type'], at+'.type', nullable=True)
            ids.append(p['id']); paths.append(p['prim_path'])
            if r.keys(p['mesh_stats'], at+'.mesh_stats', MESH_FIELDS):
                for key, value in p['mesh_stats'].items():
                    r.number(value, at+'.mesh_stats.'+key, integer=True, nonnegative=True)
            if r.array(p['material_slots'], at+'.material_slots'):
                for j, slot in enumerate(p['material_slots']):
                    loc = f'{at}.material_slots[{j}]'
                    if r.keys(slot, loc, ('slot', 'material_name', 'material_prim_path')):
                        r.number(slot['slot'], loc+'.slot', integer=True, nonnegative=True)
                        r.string(slot['material_name'], loc+'.material_name')
                        r.string(slot['material_prim_path'], loc+'.material_prim_path')
            if r.keys(p['transform'], at+'.transform', ('local_scale', 'local_matrix4x4', 'world_matrix4x4')):
                r.vector(p['transform']['local_scale'], at+'.transform.local_scale', 3)
                for key in ('local_matrix4x4', 'world_matrix4x4'):
                    matrix = p['transform'][key]
                    if r.array(matrix, at+'.transform.'+key, 4):
                        for j, row in enumerate(matrix):
                            r.vector(row, f'{at}.transform.{key}[{j}]', 4)
            if r.keys(p['world_aabb'], at+'.world_aabb', ('min', 'max', 'size')):
                box = p['world_aabb']
                if all([r.vector(box[key], at+'.world_aabb.'+key, 3) for key in box]):
                    for axis in range(3):
                        r.check(box['max'][axis] >= box['min'][axis], at+'.world_aabb', 'max must be >= min')
                        r.check(math.isclose(box['max'][axis]-box['min'][axis], box['size'][axis], abs_tol=1e-6), at+'.world_aabb', 'size must equal max-min')
            if r.keys(p['simulation'], at+'.simulation', ('has_collision', 'has_rigid_body', 'mass_kg', 'physics_materials', 'joints')):
                s = p['simulation']
                for key in ('has_collision', 'has_rigid_body'):
                    r.check(type(s[key]) is bool, at+'.simulation.'+key, 'must be boolean')
                r.number(s['mass_kg'], at+'.simulation.mass_kg', nullable=True, nonnegative=True)
                r.string_array(s['physics_materials'], at+'.simulation.physics_materials')
                if r.array(s['joints'], at+'.simulation.joints'):
                    for j, joint in enumerate(s['joints']):
                        loc = f'{at}.simulation.joints[{j}]'
                        if r.keys(joint, loc, ('prim_path', 'type', 'body0', 'body1', 'axis', 'lower_limit', 'upper_limit')):
                            for key in ('prim_path', 'type'):
                                r.string(joint[key], loc+'.'+key)
                            for key in ('body0', 'body1'):
                                r.string_array(joint[key], loc+'.'+key)
                            r.string(joint['axis'], loc+'.axis', nullable=True)
                            for key in ('lower_limit', 'upper_limit'):
                                r.number(joint[key], loc+'.'+key, nullable=True)
    r.check(len(ids) == len(set(ids)), 'metadata.products', 'duplicate product IDs')
    r.check(len(paths) == len(set(paths)), 'metadata.products', 'duplicate product prim paths')
    material_paths = []
    if r.array(data['materials'], 'metadata.materials'):
        for i, m in enumerate(data['materials']):
            at = f'metadata.materials[{i}]'
            if not r.keys(m, at, MATERIAL_FIELDS):
                continue
            for key in ('name', 'prim_path'):
                r.string(m[key], at+'.'+key)
            material_paths.append(m['prim_path'])
            r.vector(m['base_color_rgba'], at+'.base_color_rgba', 4, nullable=True)
            r.vector(m['emission_rgb'], at+'.emission_rgb', 3, nullable=True)
            for key in ('roughness', 'metallic', 'emission_strength', 'alpha'):
                r.number(m[key], at+'.'+key, nullable=True, nonnegative=True)
            if r.keys(m['maps'], at+'.maps', ('albedo', 'normal', 'roughness', 'metallic', 'occlusion')):
                for key, texture in m['maps'].items():
                    if texture is None:
                        continue
                    loc = at+'.maps.'+key
                    if r.keys(texture, loc, ('path', 'resolved_path', 'exists')):
                        r.string(texture['path'], loc+'.path')
                        r.string(texture['resolved_path'], loc+'.resolved_path')
                        r.check(type(texture['exists']) is bool, loc+'.exists', 'must be boolean')
            if r.keys(m['physics'], at+'.physics', ('static_friction', 'dynamic_friction', 'restitution', 'density_kg_m3')):
                for key, value in m['physics'].items():
                    r.number(value, at+'.physics.'+key, nullable=True, nonnegative=True)
    r.check(len(material_paths) == len(set(material_paths)), 'metadata.materials', 'duplicate material prim paths')
    for i, p in enumerate(data['products']):
        for j, slot in enumerate(p.get('material_slots', [])):
            r.check(slot.get('material_prim_path') in material_paths, f'metadata.products[{i}].material_slots[{j}]', 'material path missing from materials')
    stats_fields = ('product_count', 'material_count', 'mesh_count', 'dependency_asset_count', 'material_with_texture_count', 'resolved_texture_binding_count')
    if r.keys(data['build_stats'], 'metadata.build_stats', stats_fields):
        for key, value in data['build_stats'].items():
            r.number(value, 'metadata.build_stats.'+key, integer=True, nonnegative=True)
        r.check(data['build_stats']['product_count'] == len(data['products']), 'metadata.build_stats.product_count', 'must equal products count')
        r.check(data['build_stats']['material_count'] == len(data['materials']), 'metadata.build_stats.material_count', 'must equal materials count')
        r.check(data['build_stats']['mesh_count'] == sum(p.get('mesh_stats', {}).get('mesh_count', 0) for p in data['products']), 'metadata.build_stats.mesh_count', 'must equal total product mesh count')
    return r


def validate_understanding(data, *, scene_id=None, object_ids=None, room_ids=None, object_rooms=None, review=None):
    r = review or Review()
    if not r.keys(data, 'understanding', UNDERSTANDING_REQUIRED, UNDERSTANDING_OPTIONAL):
        return r
    r.check(type(data['schema_version']) is int and data['schema_version'] == 1, 'understanding.schema_version', 'must be integer 1')
    r.string(data['scene_id'], 'understanding.scene_id')
    if scene_id is not None:
        r.check(data['scene_id'] == scene_id, 'understanding.scene_id', 'must match authoritative scene ID')
    r.check(data['build_status'] in ('complete', 'incomplete'), 'understanding.build_status', 'must be complete or incomplete')
    r.array(data['understanding_errors'], 'understanding.understanding_errors')
    if data['build_status'] == 'complete':
        r.check(data['understanding_errors'] == [], 'understanding.understanding_errors', 'complete delivery must have no unresolved errors')
    r.check(data['relations'] == [], 'understanding.relations', 'use object relations; supplied handoff documents an empty top-level array')
    if r.keys(data['inputs'], 'understanding.inputs', ('scene_metainfo_sha256', 'scene_usdz_sha256')):
        for key, value in data['inputs'].items():
            r.check(isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None, 'understanding.inputs.'+key, 'must be lowercase SHA256')
    if not r.array(data['objects'], 'understanding.objects') or not r.array(data['rooms'], 'understanding.rooms'):
        return r
    got_objects = [o.get('object_id') for o in data['objects'] if isinstance(o, dict)]
    got_rooms = [o.get('room_id') for o in data['rooms'] if isinstance(o, dict)]
    r.check(len(got_objects) == len(set(got_objects)), 'understanding.objects', 'duplicate object IDs')
    r.check(len(got_rooms) == len(set(got_rooms)), 'understanding.rooms', 'duplicate room IDs')
    if object_ids is not None:
        r.check(set(got_objects) == set(object_ids), 'understanding.objects', 'must exactly cover authoritative object IDs')
    if room_ids is not None:
        r.check(set(got_rooms) == set(room_ids), 'understanding.rooms', 'must exactly cover authoritative room IDs')
    else:
        r.limits.append('No authoritative room list supplied; room coverage cannot be independently checked.')
    if object_rooms is None:
        r.limits.append('No authoritative object-room mapping supplied; room assignments cannot be independently checked.')
    for i, room in enumerate(data['rooms']):
        at = f'understanding.rooms[{i}]'
        if r.keys(room, at, ('room_id', 'description'), ('room_role', 'role_evidence', 'role_confidence')):
            for key in ('room_id', 'description', 'room_role', 'role_evidence'):
                if key in room:
                    r.string(room[key], at+'.'+key)
            if 'role_confidence' in room:
                r.check(room['role_confidence'] in ('high', 'medium', 'low'), at+'.role_confidence', 'must be high, medium, or low')
    for i, obj in enumerate(data['objects']):
        at = f'understanding.objects[{i}]'
        if not r.keys(obj, at, OBJECT_REQUIRED, OBJECT_OPTIONAL):
            continue
        for key in ('object_id', 'description', 'appearance', 'spatial_description'):
            if key in obj:
                r.string(obj[key], at+'.'+key)
        r.string(obj['room_id'], at+'.room_id', nullable=True)
        r.check(obj['room_id'] is None or obj['room_id'] in got_rooms, at+'.room_id', 'must refer to a listed room or null')
        if object_rooms is not None:
            r.check(obj['object_id'] in object_rooms and obj['room_id'] == object_rooms.get(obj['object_id']), at+'.room_id', 'must match authoritative object-room assignment')
        r.string_array(obj['aliases'], at+'.aliases')
        attrs = obj.get('identity_attributes', {})
        if r.keys(attrs, at+'.identity_attributes', (), ('color', 'material', 'shape', 'pattern')):
            for key, value in attrs.items():
                if r.string(value, at+'.identity_attributes.'+key):
                    r.check(len(value) <= 80 and value == value.lower() and not re.search(r'\d', value), at+'.identity_attributes.'+key, 'must be lowercase, <=80 characters, with no digits')
        if r.array(obj['referring_expressions'], at+'.referring_expressions'):
            for j, ref in enumerate(obj['referring_expressions']):
                loc = f'{at}.referring_expressions[{j}]'
                if r.keys(ref, loc, ('text', 'unique')):
                    r.string(ref['text'], loc+'.text')
                    r.check(type(ref['unique']) is bool, loc+'.unique', 'must be boolean')
                    if isinstance(ref['text'], str):
                        r.check(not re.search(r'\d|/root|/Model|object_|scene\d', ref['text']), loc+'.text', 'public expression contains numeric/internal identifiers')
                        # A natural word such as "laboratory" or "stairwell"
                        # can legitimately be both a room ID and its public name.
                        # Only machine-form identifiers are prohibited here;
                        # prose uniqueness and grounding still require review.
                        machine_ids = [identifier for identifier in got_objects+got_rooms
                                       if isinstance(identifier, str) and re.search(r'[_/\\\d]|[a-z][A-Z]', identifier)]
                        r.check(not any(identifier in ref['text'] for identifier in machine_ids), loc+'.text', 'must not contain machine-form object/room IDs')
        if r.array(obj['relations'], at+'.relations'):
            for j, rel in enumerate(obj['relations']):
                loc = f'{at}.relations[{j}]'
                if r.keys(rel, loc, ('type',), ('target_room_id', 'target_object_id')):
                    r.string(rel['type'], loc+'.type')
                    r.check(('target_room_id' in rel) != ('target_object_id' in rel), loc, 'must have exactly one target field')
                    if 'target_room_id' in rel:
                        r.check(rel['target_room_id'] in got_rooms, loc+'.target_room_id', 'unknown target room')
                        if rel['type'] == 'inside':
                            r.check(rel['target_room_id'] == obj['room_id'], loc, 'inside relation must match room_id')
                    if 'target_object_id' in rel:
                        r.check(rel['target_object_id'] in got_objects, loc+'.target_object_id', 'unknown target object')
    return r


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def validate_metainfo_bridge(data, metadata, review=None):
    """Validate the local minimal ID bridge; not an unspecified consumer schema."""
    r = review or Review()
    if not r.keys(data, 'metainfo', ('scene', 'objects', 'rooms')):
        return r
    if r.keys(data['scene'], 'metainfo.scene', ('scene_id',)):
        r.check(data['scene']['scene_id'] == metadata['scene_id'], 'metainfo.scene.scene_id', 'must match metadata scene ID')
    if not r.array(data['objects'], 'metainfo.objects') or not r.array(data['rooms'], 'metainfo.rooms'):
        return r
    rooms = []
    for i, room in enumerate(data['rooms']):
        if r.keys(room, f'metainfo.rooms[{i}]', ('room_id',)):
            r.string(room['room_id'], f'metainfo.rooms[{i}].room_id')
            rooms.append(room['room_id'])
    r.check(len(rooms) == len(set(rooms)), 'metainfo.rooms', 'duplicate room IDs')
    product_paths = {p['id']: p['prim_path'] for p in metadata['products']}
    ids = []
    for i, obj in enumerate(data['objects']):
        at = f'metainfo.objects[{i}]'
        if not r.keys(obj, at, ('object_id', 'room_id', 'prim_path')):
            continue
        r.string(obj['object_id'], at+'.object_id')
        r.string(obj['room_id'], at+'.room_id', nullable=True)
        r.string(obj['prim_path'], at+'.prim_path')
        ids.append(obj['object_id'])
        r.check(obj['object_id'] in product_paths, at+'.object_id', 'unknown metadata product ID')
        r.check(obj['prim_path'] == product_paths.get(obj['object_id']), at+'.prim_path', 'must match metadata product prim path')
        r.check(obj['room_id'] is None or obj['room_id'] in rooms, at+'.room_id', 'must be a listed room or null')
    r.check(len(ids) == len(set(ids)), 'metainfo.objects', 'duplicate object IDs')
    r.check(set(ids) == set(product_paths), 'metainfo.objects', 'must exactly cover metadata products')
    return r


def validate_delivery(folder: Path) -> dict:
    """Validate a standard delivery, including USD contents and file bytes.

    Returns errors instead of crashing on malformed JSON. A structurally valid
    incomplete package remains ``incomplete`` and is never treated as ready.
    This does not claim simulator task validation or semantic truth verification.
    """
    from pathlib import PurePosixPath
    import zipfile
    from pxr import Sdf, Usd, UsdGeom, UsdShade
    from .delivery import BRIDGE_LIMIT, _asset_values, _metadata, _mesh_descendants, _stage_signature, _validate_scene, render_meshes

    r = Review()
    folder = Path(folder).resolve()
    build_status = "failed"

    def read(name):
        return json.loads((folder / name).read_text(encoding="utf-8-sig"))

    def safe_name(name):
        return isinstance(name, str) and bool(name) and PurePosixPath(name).name == name and "\\" not in name and ":" not in name

    try:
        report = read("package-report.json")
        scene_id = report.get("scene_id")
        if not r.check(isinstance(scene_id, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,79}", scene_id), "report.scene_id", "invalid scene identifier"):
            return {**r.report(), "build_status": "failed"}
        usd_name, usdz_name = scene_id + ".usd", scene_id + ".usdz"
        metadata_name = scene_id + "_metadata.json"
        expected_files = {usd_name, usdz_name, metadata_name, "scene_metainfo.json", "scene_understanding.json"}
        if not r.check(isinstance(report.get("files"), dict) and set(report["files"]) == expected_files, "report.files", "must cover the five delivery files"):
            return {**r.report(), "build_status": "failed"}
        for name, expected_hash in report["files"].items():
            if r.check(safe_name(name), "report.files", "filenames must be relative basenames"):
                r.check(re.fullmatch(r"[a-f0-9]{64}", expected_hash or "") is not None, "report.files." + name, "invalid SHA256")
                r.check((folder / name).is_file() and digest(folder / name) == expected_hash, name, "missing file or byte hash mismatch")
        if r.errors:
            return {**r.report(), "build_status": "failed"}
        metadata, bridge, understanding = read(metadata_name), read("scene_metainfo.json"), read("scene_understanding.json")
        validate_metadata(metadata, r)
        if r.errors:
            return {**r.report(), "build_status": "failed"}
        validate_metainfo_bridge(bridge, metadata, r)
        if r.errors:
            return {**r.report(), "build_status": "failed"}
        ids = [o["object_id"] for o in bridge["objects"]]
        rooms = [room["room_id"] for room in bridge["rooms"]]
        object_rooms = {o["object_id"]: o["room_id"] for o in bridge["objects"]}
        validate_understanding(understanding, scene_id=scene_id, object_ids=ids, room_ids=rooms, object_rooms=object_rooms, review=r)
        if r.errors:
            return {**r.report(), "build_status": "failed"}
        r.check(metadata["scene_id"] == scene_id, "metadata.scene_id", "must match report scene ID")
        r.check(metadata["usd"]["file"] == usdz_name, "metadata.usd.file", "must name this delivery's USDZ")
        r.check(understanding["inputs"]["scene_metainfo_sha256"] == digest(folder / "scene_metainfo.json"), "understanding.inputs.scene_metainfo_sha256", "byte hash mismatch")
        r.check(understanding["inputs"]["scene_usdz_sha256"] == digest(folder / usdz_name), "understanding.inputs.scene_usdz_sha256", "byte hash mismatch")
        r.check(report.get("build_status") == understanding["build_status"], "report.build_status", "must match understanding status")
        if understanding["build_status"] == "incomplete":
            r.check(bool(understanding["understanding_errors"]), "understanding.understanding_errors", "incomplete status requires reasons")
        for item in understanding["objects"] + understanding["rooms"]:
            r.check(bool(re.search(r"[A-Za-z]", item["description"])) and not re.search(r"[\u3400-\u9fff\uac00-\ud7af]", item["description"]), "understanding.description", "description must be English")
        unique_expressions = {}
        for obj in understanding["objects"]:
            for expression in obj["referring_expressions"]:
                if expression["unique"]:
                    text = expression["text"].strip().casefold()
                    r.check(text not in unique_expressions or unique_expressions[text] == obj["object_id"], "understanding.referring_expressions", "same unique expression targets different objects")
                    unique_expressions[text] = obj["object_id"]
        with zipfile.ZipFile(folder / usdz_name) as archive:
            names = archive.namelist()
            r.check(bool(names) and len(names) == len(set(names)), "usdz", "empty package or duplicate archive paths")
            for name in names:
                path = PurePosixPath(name)
                r.check(not path.is_absolute() and ".." not in path.parts and "\\" not in name and ":" not in name, "usdz.paths", "unsafe archive path")
            if r.errors:
                return {**r.report(), "build_status": "failed"}
            root_member, archive_names = names[0], set(names)
            texture_hashes = {name: digest(path) for name, path in (("textures/" + p.name, p) for p in (folder / "textures").iterdir()) if path.is_file()}
            packed_hashes = {name: __import__("hashlib").sha256(archive.read(name)).hexdigest() for name in names[1:]}
            r.check(texture_hashes == packed_hashes, "usdz.resources", "packaged resources must exactly match textures folder")
            expected_textures = report.get("textures", {})
            r.check(set(texture_hashes) == {"textures/" + name for name in expected_textures}, "report.textures", "texture list differs from delivered files")
            for name, entry in expected_textures.items():
                if r.check(safe_name(name), "report.textures", "invalid texture name"):
                    r.check(texture_hashes.get("textures/" + name) == entry.get("sha256"), "report.textures." + name, "texture hash mismatch")
                    r.check((folder / "textures" / name).stat().st_size == entry.get("bytes"), "report.textures." + name, "texture size mismatch")
        editable = Usd.Stage.Open(str(folder / usd_name))
        packed = Usd.Stage.Open(str(folder / usdz_name))
        if not r.check(bool(editable) and bool(packed), "usd", "cannot open USD and USDZ"):
            return {**r.report(), "build_status": "failed"}
        r.check(_stage_signature(editable) == _stage_signature(packed), "usd", "editable USD and USDZ composed scene data differ")
        r.check(UsdGeom.GetStageMetersPerUnit(packed) == 1.0 and UsdGeom.GetStageUpAxis(packed) == "Z", "usd.units", "expected meters and Z-up")
        r.check(str(packed.GetDefaultPrim().GetPath()) == metadata["usd"]["root_prim_path"], "usd.defaultPrim", "root path mismatch")
        for attr, _, assets in _asset_values(editable):
            for asset in assets:
                if not asset.path:
                    continue
                r.check(asset.path in texture_hashes, str(attr.GetPath()), "asset path must be a bundled relative texture")
                r.check(bool(asset.resolvedPath), str(attr.GetPath()), "unresolved editable resource")
        for attr, _, assets in _asset_values(packed):
            for asset in assets:
                if asset.path:
                    r.check(asset.path in archive_names and bool(asset.resolvedPath), str(attr.GetPath()), "unresolved packed resource")
        meshes = render_meshes(packed)
        mapping = report.get("object_mesh_paths", {})
        r.check(set(mapping) == set(ids), "report.object_mesh_paths", "must match object IDs")
        assigned = [path for paths in mapping.values() for path in paths]
        r.check(len(assigned) == len(set(assigned)) and set(assigned) == set(meshes), "report.object_mesh_paths", "must cover every render mesh exactly once")
        products = {product["id"]: product for product in metadata["products"]}
        descendant_index = _mesh_descendants(meshes)
        scene_objects = []
        for obj in bridge["objects"]:
            path = obj["prim_path"]
            prim = packed.GetPrimAtPath(path)
            r.check(bool(prim), path, "unknown object prim path")
            own = mapping.get(obj["object_id"], [])
            r.check(set(own) == descendant_index.get(path, set()), path, "mesh paths do not match object descendants")
            source = products[obj["object_id"]]
            scene_objects.append({**obj, "mesh_paths": own, "name": source["name"], "category": source["type"]})
        if r.errors:
            return {**r.report(), "build_status": "failed"}
        _validate_scene(packed, {"objects": scene_objects, "rooms": bridge["rooms"]})
        actual = _metadata(packed, {"scene_id": scene_id, "objects": scene_objects}, usdz_name, root_member, archive_names, len(texture_hashes))
        for key in ("usd", "products", "materials", "build_stats"):
            r.check(metadata[key] == actual[key], "metadata." + key, "does not match packaged USD data")
        r.limits.extend([BRIDGE_LIMIT, "Descriptions and uniqueness need semantic review; no target-simulator task test is implied."])
        build_status = understanding["build_status"]
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RuntimeError) as error:
        r.check(False, "delivery", "Malformed or unreadable delivery: " + type(error).__name__)
    result = r.report()
    if not r.errors and build_status == "incomplete":
        result["status"] = "incomplete"
    return {**result, "build_status": "failed" if r.errors else build_status}
