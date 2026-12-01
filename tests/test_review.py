from PIL import Image
import pytest

from su_usd.common import read_json, write_json
from su_usd.demo import create_demo
from su_usd.pipeline import run_job
from su_usd.review import create_review_plan, texture_tiles


def test_pending_template_cannot_publish_complete_scene(tmp_path):
    files = create_demo(tmp_path)
    manifest = read_json(tmp_path/"manifest.json")
    write_json(tmp_path/"reviewed-plan.json", create_review_plan(manifest))
    with pytest.raises(ValueError, match="Review required"):
        run_job(files["reviewed_job"])
    assert not (tmp_path/"delivery"/"演示"/"项目1").exists()


def test_missing_plan_fails_before_import_or_output_creation(tmp_path, monkeypatch):
    import su_usd.importer
    files = create_demo(tmp_path)
    job = read_json(files["reviewed_job"])
    job.pop("plan")
    write_json(files["reviewed_job"], job)
    def forbidden(*args, **kwargs):
        raise AssertionError("Must reject a missing plan before importing")
    monkeypatch.setattr(su_usd.importer, "import_skp", forbidden)
    with pytest.raises(ValueError, match="explicit reviewed plan"):
        run_job(files["reviewed_job"])
    assert not (tmp_path/"delivery").exists()


def test_large_texture_tiles_cover_last_pixel_without_scaling(tmp_path):
    source = Image.new("RGB", (2501, 1301), "white")
    source.putpixel((2500, 1300), (0, 0, 0))
    source.save(tmp_path/"large.png")
    tiles = texture_tiles(tmp_path/"large.png", tmp_path/"tiles", "fixture")
    assert len(tiles) == 6
    with Image.open(tiles[-1]) as last:
        assert last.size == (1200, 1200)
        assert last.getpixel((1199, 1199)) == (0, 0, 0)
