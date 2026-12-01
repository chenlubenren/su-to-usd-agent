from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('skill_installer', ROOT/'scripts/install_skill.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def _source(tmp_path):
    source = tmp_path/'bundle'
    (source/'agents').mkdir(parents=True)
    (source/'scripts').mkdir()
    (source/'references').mkdir()
    (source/'SKILL.md').write_text('---\nname: su-usd-pipeline\ndescription: test bundle\n---\nTest', encoding='utf-8')
    (source/'agents/openai.yaml').write_text('interface:\n  display_name: "Test"\n', encoding='utf-8')
    (source/'scripts/run_pipeline.py').write_text('print("test")\n', encoding='utf-8')
    (source/'references/contract.md').write_text('Test contract', encoding='utf-8')
    (source/'.env').write_text('PRIVATE=not-a-real-key', encoding='utf-8')
    (source/'scripts/private.key').write_text('not a real private key', encoding='utf-8')
    (source/'references/model.skp').write_bytes(b'private model data')
    return source


def test_installer_copies_only_skill_bundle_and_rejects_unapproved_overwrite(tmp_path):
    source = _source(tmp_path)
    target = tmp_path/'installed/su-usd-pipeline'
    report = installer.install_skill(target, source=source)
    assert report['status'] == 'installed'
    assert sorted(p.relative_to(target).as_posix() for p in target.rglob('*') if p.is_file()) == [
        'SKILL.md', 'agents/openai.yaml', 'references/contract.md', 'scripts/run_pipeline.py']
    with pytest.raises(FileExistsError):
        installer.install_skill(target, source=source)
    (target/'local-note.txt').write_text('retain this note in backup', encoding='utf-8')
    report = installer.install_skill(target, source=source, update=True)
    assert Path(report['backup']).joinpath('local-note.txt').read_text(encoding='utf-8') == 'retain this note in backup'
    assert not (target/'local-note.txt').exists()


def test_installer_rejects_mismatched_skill_and_overlap(tmp_path):
    source = _source(tmp_path)
    target = tmp_path/'installed/su-usd-pipeline'
    target.mkdir(parents=True)
    (target/'SKILL.md').write_text('---\nname: other-skill\ndescription: other\n---\n', encoding='utf-8')
    with pytest.raises(ValueError, match='differently named'):
        installer.install_skill(target, source=source, update=True)
    with pytest.raises(ValueError, match='overlap'):
        installer.install_skill(source/'su-usd-pipeline', source=source)


def test_default_destination_respects_codex_home(tmp_path, monkeypatch):
    source = _source(tmp_path)
    monkeypatch.setenv('CODEX_HOME', str(tmp_path/'codex-config'))
    result = installer.install_skill(source=source)
    assert Path(result['destination']) == tmp_path/'codex-config/skills/su-usd-pipeline'


def test_launcher_runs_actual_cli_without_provider_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_BASE_URL', raising=False)
    launcher = ROOT/'skills/su-usd-pipeline/scripts/run_pipeline.py'
    result = subprocess.run([sys.executable, str(launcher), '--no-env', 'doctor'],
                            cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"workflow": "codex_reviewed_plan"' in result.stdout
    assert '"environment_files": "not_read"' in result.stdout
