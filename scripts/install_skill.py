"""Install only the reviewable Skill bundle, never repository models or credentials."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

SKILL_NAME = 'su-usd-pipeline'


def _link(path):
    return path.is_symlink() or getattr(path, 'is_junction', lambda: False)()


def _skill_name(path):
    content = (path/'SKILL.md').read_text(encoding='utf-8-sig')
    match = re.search(r'\A---\s*\n(.*?)\n---(?:\s|$)', content, re.S)
    if not match:
        raise ValueError('Skill entrypoint requires YAML frontmatter')
    name = re.search(r'^name:\s*[\"\']?([a-z0-9-]+)[\"\']?\s*$', match.group(1), re.M)
    if not name or name.group(1) != SKILL_NAME:
        raise ValueError('Refusing to install or replace a differently named skill')


def _allowed(relative):
    parts = relative.parts
    if parts == ('SKILL.md',):
        return True
    if parts == ('agents', 'openai.yaml'):
        return True
    if len(parts) >= 2 and parts[0] == 'references' and relative.suffix.lower() == '.md':
        return not any(part.startswith('.') for part in parts)
    if len(parts) >= 2 and parts[0] == 'scripts' and relative.suffix.lower() == '.py':
        return not any(part.startswith('.') or part == '__pycache__' for part in parts)
    return False


def install_skill(destination: str | Path | None = None, *, update=False, source: str | Path | None = None):
    """Copy the allowlisted bundle; --update preserves the old skill as a backup.

    destination is the final skill directory, not its parent. Existing directories
    must have the exact skill name and a matching SKILL.md before replacement.
    """
    source_input = Path(source) if source else Path(__file__).resolve().parents[1]/'skills'/SKILL_NAME
    if _link(source_input):
        raise ValueError('Skill source cannot be a symbolic link or junction')
    source_path = source_input.resolve()
    _skill_name(source_path)
    codex_directory = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex'))
    target_input = Path(destination) if destination else codex_directory/'skills'/SKILL_NAME
    if _link(target_input):
        raise ValueError('Skill destination cannot be a symbolic link or junction')
    target = target_input.expanduser().resolve()
    if target.name != SKILL_NAME:
        raise ValueError('Destination must be the final su-usd-pipeline directory')
    if target == source_path or target.is_relative_to(source_path) or source_path.is_relative_to(target):
        raise ValueError('Source and destination must not overlap')
    if target.exists():
        if not update:
            raise FileExistsError('Skill already exists; use --update to replace it with a recoverable backup')
        if not target.is_dir() or _link(target/'SKILL.md'):
            raise ValueError('Existing destination is not a regular Skill directory')
        _skill_name(target)
    files = []
    for path in source_path.rglob('*'):
        if _link(path):
            raise ValueError('Skill bundle must not contain symbolic links or junctions')
        if path.is_file() and _allowed(path.relative_to(source_path)):
            files.append(path)
    relative_files = {path.relative_to(source_path).as_posix() for path in files}
    if not {'SKILL.md', 'agents/openai.yaml', 'scripts/run_pipeline.py'} <= relative_files:
        raise ValueError('Skill bundle is missing its entrypoint, UI metadata or launcher')
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.su-usd-install-', dir=target.parent)).resolve()
    backup = None
    try:
        for path in files:
            relative = path.relative_to(source_path)
            copied = temporary/relative
            copied.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, copied)
            if hashlib.sha256(copied.read_bytes()).digest() != hashlib.sha256(path.read_bytes()).digest():
                raise RuntimeError('Skill changed during copying')
        if target.exists():
            if not update or _link(target):
                raise FileExistsError('Destination appeared or changed during installation')
            _skill_name(target)
            backup = target.with_name('.su-usd-backup-'+uuid.uuid4().hex)
            os.rename(target, backup)
        try:
            os.rename(temporary, target)
        except Exception:
            if backup and backup.exists() and not target.exists():
                os.rename(backup, target)
            raise
    finally:
        if temporary.exists():
            if temporary.parent != target.parent or not temporary.name.startswith('.su-usd-install-'):
                raise RuntimeError('Refusing cleanup outside the installer staging directory')
            shutil.rmtree(temporary)
    return {'status': 'installed', 'destination': str(target), 'files': sorted(relative_files),
            'backup': str(backup) if backup else None,
            'core_dependency': 'su-to-usd-agent must be installed separately in the Python environment used by the Skill'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', help='Final Skill directory; defaults to CODEX_HOME/skills/su-usd-pipeline')
    parser.add_argument('--update', action='store_true', help='Replace an existing matching Skill while keeping a recoverable backup')
    args = parser.parse_args(argv)
    try:
        print(json.dumps(install_skill(args.destination, update=args.update), ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({'status': 'failed', 'error': str(exc)}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
