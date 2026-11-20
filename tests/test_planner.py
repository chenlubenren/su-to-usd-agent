from pathlib import Path

from PIL import Image
import pytest

from su_usd.client import ModelClient, ModelError
from su_usd.common import read_json
from su_usd.demo import create_demo
from su_usd.planner import generate_plan, texture_tiles


class ModelStub:
    model = "test-fixture"
    calls = 0

    def json(self, instructions, data, images):
        self.calls += 1
        if "task" in data:
            return {"status": "text", "evidence": "HELLO"}
        obj = data["object"]
        if obj["object_id"] == "lettering":
            return {"role": "text", "category": "lettering", "description": "Freestanding letters.", "appearance": "Extruded letter shapes.",
                    "geometry_text": "text", "text_scope": "whole_object", "decision": "remove_text", "evidence": "Standalone HI geometry"}
        return {"role": "interaction", "category": "object", "description": "A solid object.", "appearance": "A simple geometric form.",
                "geometry_text": "clear", "text_scope": "none", "decision": "keep", "evidence": "Preserve function"}


def test_model_plan_preserves_hard_roles_and_removes_text(tmp_path):
    create_demo(tmp_path)
    manifest = read_json(tmp_path/"manifest.json")
    plan = generate_plan(manifest, ModelStub(), tmp_path/"planning")
    assert [a["action"] for a in plan["actions"]] == ["strip_text_material", "remove_text_geometry"]
    assert next(o for o in plan["semantic_objects"] if o["object_id"] == "floor")["role"] == "structure"
    assert not plan["needs_review"]


def test_large_texture_tiles_cover_last_pixel_without_scaling(tmp_path):
    source = Image.new("RGB", (2501, 1301), "white")
    source.putpixel((2500,1300),(0,0,0))
    source.save(tmp_path/"large.png")
    tiles = texture_tiles(tmp_path/"large.png", tmp_path/"tiles", "fixture")
    assert len(tiles) == 6
    with Image.open(tiles[-1]) as last:
        assert last.size == (1200,1200)
        assert last.getpixel((1199,1199)) == (0,0,0)


def test_budget_stops_before_network():
    client = ModelClient(base_url="https://example.invalid/v1", api_key="local-test", max_calls=0)
    with pytest.raises(ModelError, match="budget"):
        client.json("test", {})


def test_redirect_does_not_forward_authorization():
    import urllib.request
    import urllib.error
    from su_usd.client import _NoRedirect
    request = urllib.request.Request("https://original.invalid/v1", headers={"Authorization": "Bearer local-test"})
    with pytest.raises(urllib.error.HTTPError):
        _NoRedirect().redirect_request(request, None, 302, "Moved", {}, "https://other.invalid/steal")
