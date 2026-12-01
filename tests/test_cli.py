import json
from pathlib import Path

import pytest

from su_usd.cli import main
from su_usd.demo import create_demo


@pytest.mark.parametrize("prefix", [[], ["--no-env"]])
def test_cli_never_reads_environment_file(prefix, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path/".env").write_text("invalid environment content", encoding="utf-8")
    original = Path.read_text
    def guarded_read(path, *args, **kwargs):
        if path.name == ".env":
            raise AssertionError("Environment file must not be read")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", guarded_read)
    assert main([*prefix, "doctor"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["workflow"] == "codex_reviewed_plan"
    assert result["environment_files"] == "not_read"
    assert "model_configured" not in result


def test_plan_command_creates_only_pending_template(tmp_path, capsys):
    create_demo(tmp_path)
    output = tmp_path/"pending-plan.json"
    assert main(["plan", str(tmp_path/"manifest.json"), "--out", str(output)]) == 0
    plan = json.loads(output.read_text(encoding="utf-8"))
    assert not plan["actions"]
    assert plan["needs_review"]
    assert all(item["status"] == "uncertain" for item in plan["text_policy"]["audit"]["geometry"])
    assert not any(item["preview_complete"] for item in plan["text_policy"]["audit"]["geometry"])


def test_removed_online_entry_points_are_rejected():
    with pytest.raises(SystemExit):
        main(["doctor", "--online"])
    with pytest.raises(SystemExit):
        main(["--env", "secrets.env", "doctor"])
