#!/usr/bin/env python3
"""CLI wrapper for SP 800-53 Rev. 5 / D3FEND workbook projection."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compliance.lib.control_d3fend import run_cli  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    return run_cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
