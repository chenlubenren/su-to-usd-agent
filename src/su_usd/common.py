"""Small, deterministic file helpers shared by orchestration."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


def sha256(path: str | Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path: str | Path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path: str | Path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".writing")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def digest_json(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def load_env(path: str | Path) -> None:
    """Read literal KEY=VALUE entries; never expand shell expressions."""
    path = Path(path)
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError("Invalid environment entry")
        key, value = line.split("=", 1)
        if not key.replace("_", "").isalnum():
            raise ValueError("Invalid environment variable name")
        os.environ.setdefault(key, value.strip().strip("\"'"))


def identifier(value: str, label="identifier") -> str:
    import re
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError(f"{label} must be an ASCII identifier")
    return value


def folder_name(value: str) -> str:
    if not isinstance(value, str) or not value or value in {".", ".."} or any(c in value for c in '/\\:*?"<>|') or value.endswith((".", " ")):
        raise ValueError("Category/project must be a single folder name")
    return value
