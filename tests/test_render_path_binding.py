import sys
from pathlib import Path
import numpy as np
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from render_path_binding import corner_signature, resolve_mesh_path


def fixture():
    path = '/Model/ReviewedObjects/item/geom/mesh'
    counts = [3]
    corners = [[0, 0, 0], [1, 0, 0], [0, 1, 0]]
    signature = corner_signature(counts, corners)
    matrix = np.eye(4)
    return path, signature, matrix, {path: {'corner_signature': signature, 'matrix': matrix.tolist()}}


def test_reset_transform_ancestor_resolves_only_unique_matching_geometry():
    path, signature, matrix, bindings = fixture()
    assert resolve_mesh_path('/item/geom/mesh', '/Model', {path: False}, bindings, signature, matrix) == (path, True)


def test_ambiguous_suffix_is_rejected_even_if_one_signature_matches():
    path, signature, matrix, bindings = fixture()
    with pytest.raises(ValueError, match='unique'):
        resolve_mesh_path('/item/geom/mesh', '/Model', {path: False, '/Other/item/geom/mesh': True}, bindings, signature, matrix)


def test_geometry_winding_and_changed_transform_rejected():
    path, signature, matrix, bindings = fixture()
    reversed_signature = corner_signature([3], [[0, 0, 0], [0, 1, 0], [1, 0, 0]])
    with pytest.raises(ValueError, match='geometry'):
        resolve_mesh_path('/item/geom/mesh', '/Model', {path: False}, bindings, reversed_signature, matrix)
    moved = matrix.copy(); moved[3, 0] = 1e-7
    with pytest.raises(ValueError, match='transform'):
        resolve_mesh_path('/item/geom/mesh', '/Model', {path: False}, bindings, signature, moved)


def test_direct_paths_do_not_use_suffix_fallback():
    path, signature, matrix, bindings = fixture()
    assert resolve_mesh_path(path, '/Model', {path: False}, bindings, None, matrix) == (path, False)
    assert resolve_mesh_path('/geom/mesh', '/Model', {'/Model/geom/mesh': False}, {}, None, matrix) == ('/Model/geom/mesh', False)


def test_corner_signature_allows_unused_vertex_remap_but_preserves_face_order():
    points = np.array([[3, 3, 3], [0, 0, 0], [1, 0, 0], [0, 1, 0]])
    assert corner_signature([3], points[[1, 2, 3]]) == corner_signature([3], points[1:])
    assert corner_signature([3], points[[1, 2, 3]]) != corner_signature([3], points[[2, 3, 1]])
