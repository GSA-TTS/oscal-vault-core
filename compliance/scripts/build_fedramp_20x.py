#!/usr/bin/env python3
"""Build a system's FedRAMP 20x Class A certification package readiness output.

Consumes a neutral package-input JSON (emitted by the system repository's own adapter, see
``compliance/schemas/fedramp-20x/class-a-package-input-v1.json``). Writes
``<out-dir>/<slug>-20x-class-a-overview.json`` (the FRC-CSO-PKG overview, validated against the
vendored FedRAMP schema) and ``<slug>-20x-class-a-readiness.md``. ``--check`` writes nothing and
exits 1 on drift. Output goes to the workspace, never into a vendored core (ADR-028).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compliance.lib.fedramp_20x import (  # noqa: E402
    FedRamp20xError,
    assess,
    render_json,
    render_markdown,
)
from compliance.lib.gsa_assessment_report import redaction_hits  # noqa: E402
from compliance.lib.workspace import (  # noqa: E402
    WorkspaceError,
    add_workspace_arguments,
    guard_output,
    resolve_workspace,
)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-input", type=Path, required=True)
    parser.add_argument(
        "--out-dir", type=Path, help="Default: <workspace>/build/fedramp-20x"
    )
    parser.add_argument(
        "--check", action="store_true", help="Fail on drift; write nothing"
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 when readiness is NOT_READY (for CI gating)",
    )
    add_workspace_arguments(parser)
    args = parser.parse_args(argv)
    try:
        workspace = resolve_workspace(args.workspace)
        result = assess(_load(args.package_input))
        out_dir = args.out_dir or workspace / "build" / "fedramp-20x"
        guard_output(out_dir, allow_in_core=args.allow_write_in_core)
    except (FedRamp20xError, WorkspaceError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    slug = result["system"]
    outputs = {
        out_dir / f"{slug}-20x-class-a-overview.json": render_json(result),
        out_dir / f"{slug}-20x-class-a-readiness.md": render_markdown(result),
    }
    hits = redaction_hits(outputs[out_dir / f"{slug}-20x-class-a-readiness.md"])
    if hits:
        print(f"ERROR: redaction gate violations in output: {hits}", file=sys.stderr)
        return 1
    if args.check:
        stale = [
            str(p)
            for p, text in outputs.items()
            if not p.exists() or p.read_text(encoding="utf-8") != text
        ]
        if stale:
            print("stale 20x artifacts: " + ", ".join(stale), file=sys.stderr)
            return 1
        print("FedRAMP 20x artifacts are current.")
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    for path, text in outputs.items():
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path}")
    s = result["summary"]
    print(
        f"rules addressed: {s['rules_addressed']}/{s['rules_in_catalog']}; "
        f"blockers: {s['blockers']}; advisories: {s['advisories']}; "
        f"readiness: {result['attestation']['readiness']}"
    )
    if args.strict and result["attestation"]["readiness"] != "READY_TO_APPLY":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
