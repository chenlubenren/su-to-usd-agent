from pathlib import Path
import importlib.util
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('render_pairing',ROOT/'scripts/render_pairing.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
pair=module.exact_opposite_pairs
TRI=np.array([[0.,0.,0.],[2.,0.,0.],[0.,1.,0.]])
NORMAL=np.tile([0.,0.,1.],(3,1))


def test_opposite_pairs_preserve_corner_alignment_and_signed_zero():
    for rotation in range(3):
        back=np.roll(TRI[[0,2,1]],rotation,axis=0).copy();back[back==0]=-0.
        result=pair(np.array([TRI,back]),np.array([NORMAL,-NORMAL]))
        assert len(result)==1
        a,b,order=result[0]
        assert (a,b)==(0,1)
        np.testing.assert_array_equal(back[order],TRI)


def test_pairing_rejects_offsets_same_winding_and_wrong_normals():
    back=TRI[[0,2,1]]
    for candidate,normals in [(back+np.array([0,0,1e-10]),-NORMAL),
                              (TRI,-NORMAL),(back,NORMAL)]:
        assert pair(np.array([TRI,candidate]),np.array([NORMAL,normals]))==[]


def test_candidate_mismatch_does_not_hide_later_valid_side():
    back=TRI[[0,2,1]]
    result=pair(np.array([TRI,back,back]),np.array([NORMAL,NORMAL,-NORMAL]))
    assert len(result)==1 and result[0][:2]==(0,2)


def test_multiple_exact_pairs_are_used_once_and_degenerates_are_rejected():
    back=TRI[[0,2,1]];degenerate=np.zeros((3,3))
    result=pair(np.array([TRI,back,TRI,back,degenerate,degenerate]),
                np.array([NORMAL,-NORMAL,NORMAL,-NORMAL,NORMAL,-NORMAL]))
    assert len(result)==2
    assert sorted(index for a,b,_ in result for index in (a,b))==[0,1,2,3]


def test_verified_pair_ids_survive_normal_quantization_without_widening_geometry():
    back=TRI[[0,2,1]]
    altered=-NORMAL.copy();altered[0,0]=.003242
    xyz=np.array([TRI,back]);normals=np.array([NORMAL,altered])
    assert pair(xyz,normals)==[]
    assert len(pair(xyz,normals,proof_ids=[42,42]))==1
    assert pair(xyz,normals,proof_ids=[42,43])==[]
    assert pair(xyz,normals,proof_ids=[0,0])==[]
    for candidate in (back+[0,0,1e-10],TRI):
        assert pair(np.array([TRI,candidate]),normals,proof_ids=[42,42])==[]


def test_source_pair_proof_requires_exact_source_normals():
    altered=-NORMAL.copy();altered[0,0]=1e-5
    xyz=np.array([TRI,TRI[[0,2,1]]]);normals=np.array([NORMAL,altered])
    assert len(pair(xyz,normals))==1
    assert pair(xyz,normals,normal_atol=0)==[]
