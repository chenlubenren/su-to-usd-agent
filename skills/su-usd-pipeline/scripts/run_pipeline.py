"""Thin Skill launcher for the installed su_usd package; preserves working directory."""
from __future__ import annotations

import sys


def main(argv=None):
    try:
        from su_usd.cli import main as pipeline_main
    except ModuleNotFoundError as exc:
        if exc.name == 'su_usd':
            print('Install su-to-usd-agent in this Python environment first: run python -m pip install -e . from its repository directory.', file=sys.stderr)
            return 1
        raise
    return pipeline_main(sys.argv[1:] if argv is None else argv)


if __name__ == '__main__':
    raise SystemExit(main())
