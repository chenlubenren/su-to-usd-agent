"""Exact reverse triangle matching for renderer-only paired side materials."""
import numpy as np


def exact_opposite_pairs(xyz, normals, proof_ids=None, normal_atol=1e-3):
    """Return (first face, second face, second corner order), without tolerance on positions.

    The arrays share one coordinate frame. Only opposite winding and opposite
    corner normals match, or both faces carry the same verified source pair ID.
    Source IDs are bound to unchanged mesh topology before use and never bypass
    exact coordinates, opposite winding, finite data, or one-use matching.
    Sorted NumPy keys bound indexing memory for large
    residual groups; Python work is limited to coincident-coordinate candidates.
    """
    xyz = np.asarray(xyz)
    normals = np.asarray(normals)
    if xyz.shape != normals.shape or xyz.ndim != 3 or xyz.shape[1:] != (3, 3):
        raise ValueError('Expected matching N x 3 x 3 triangles and corner normals')
    if proof_ids is not None:
        proof_ids = np.asarray(proof_ids)
        if proof_ids.shape != (len(xyz),):
            raise ValueError('Expected one source pair ID per triangle')
    if not len(xyz):
        return []
    order = np.lexsort((xyz[:, :, 2], xyz[:, :, 1], xyz[:, :, 0]), axis=1)
    canonical = np.take_along_axis(xyz, order[:, :, None], axis=1).copy()
    canonical[canonical == 0] = 0  # Equal signed zeros must have the same byte key.
    keys = np.ascontiguousarray(canonical).reshape(len(xyz), 9)
    keys = keys.view(np.dtype((np.void, keys.dtype.itemsize * 9))).ravel()
    valid = np.isfinite(xyz).all(axis=(1, 2)) & np.isfinite(normals).all(axis=(1, 2))
    valid &= np.any(np.cross(xyz[:, 1]-xyz[:, 0], xyz[:, 2]-xyz[:, 0]) != 0, axis=1)
    faces = np.flatnonzero(valid)
    if len(faces) < 2:
        return []
    _, inverse, counts = np.unique(keys[faces], return_inverse=True, return_counts=True)
    candidates = faces[counts[inverse] > 1]
    groups = inverse[counts[inverse] > 1]
    sequence = np.argsort(groups, kind='stable')
    candidates, groups = candidates[sequence], groups[sequence]
    starts = np.r_[0, np.flatnonzero(np.diff(groups)) + 1, len(groups)]
    parity = ((order[:, 0] > order[:, 1]).astype(int) +
              (order[:, 0] > order[:, 2]) + (order[:, 1] > order[:, 2])) % 2
    pairs = []
    for first, end in zip(starts[:-1], starts[1:]):
        pending = []
        for face in candidates[first:end]:
            for index, other in enumerate(pending):
                if parity[face] == parity[other]:
                    continue
                proven = (proof_ids is not None and proof_ids[face] > 0 and
                          proof_ids[face] == proof_ids[other])
                if not proven and not np.allclose(normals[other][order[other]],
                                   -normals[face][order[face]], atol=normal_atol, rtol=0):
                    continue
                # Map each first-face corner to the matching second-face corner.
                border = order[face][np.argsort(order[other])]
                pairs.append((int(other), int(face), border.tolist()))
                pending.pop(index)
                break
            else:
                pending.append(face)
    return pairs
