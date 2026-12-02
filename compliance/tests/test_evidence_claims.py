"""Tests for 3-state evidence integrity, freshness, and claim-scope verification."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from compliance.lib.evidence_claims import (
    confined_artifact_path,
    loads_strict_json,
    sha256_hex,
    verify_claim_manifest,
)


def test_loads_strict_json_rejects_duplicate_keys_and_nonfinite_numbers():
    with pytest.raises(ValueError, match="duplicate JSON key"):
        loads_strict_json('{"a": 1, "a": 2}')
    with pytest.raises(ValueError, match="non-finite JSON number"):
        loads_strict_json('{"a": NaN}')


def test_confined_artifact_path_rejects_escape_and_symlink(tmp_path: Path):
    root = tmp_path / "evidence"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (root / "link.txt").symlink_to(outside)

    with pytest.raises(ValueError, match="escapes its evidence root"):
        confined_artifact_path(root, "../outside.txt")
    with pytest.raises(ValueError, match="escapes its evidence root"):
        confined_artifact_path(root, "link.txt")


def test_verify_claim_manifest_enforces_scope_freshness_and_hashes(tmp_path: Path):
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    artifact = tmp_path / "scan.json"
    data = b'{"ok": true}\n'
    artifact.write_bytes(data)
    digest = sha256_hex(data)

    base_evidence = {
        "id": "ev-1",
        "kind": "offline-test",
        "environment": "staging",
        "source_revision": "a" * 40,
        "observed_at": "2026-12-01T10:00:00Z",
        "expires_at": "2026-12-02T10:00:00Z",
        "artifact": "scan.json",
        "sha256": digest,
        "method": "pytest",
        "observation": "All checks passed",
        "result": "PASS",
    }
    base_claim = {
        "id": "claim-1",
        "statement": "Unit tests verify input validation.",
        "environment": "staging",
        "source_revision": "a" * 40,
        "required_kind": "offline-test",
        "controls": ["SI-10", "ac-2.1"],
        "evidence_ids": ["ev-1"],
    }

    # 1. Matching valid offline evidence -> PASS (exit 0)
    report = verify_claim_manifest(
        {"schema_version": 1, "claims": [base_claim], "evidence": [base_evidence]},
        tmp_path,
        now=now,
    )
    assert report["exit_code"] == 0
    assert report["checks"][0]["status"] == "PASS"
    assert report["checks"][0]["controls"] == ["SI-10", "AC-2(1)"]

    # 2. Offline evidence cannot prove a live-test claim -> BLOCKED (exit 2)
    live_claim = dict(base_claim, required_kind="live-test")
    blocked = verify_claim_manifest(
        {"schema_version": 1, "claims": [live_claim], "evidence": [base_evidence]},
        tmp_path,
        now=now,
    )
    assert blocked["exit_code"] == 2
    assert blocked["checks"][0]["status"] == "BLOCKED"
    assert (
        "Evidence kind does not establish requested scope"
        in blocked["checks"][0]["observation"]
    )

    # 3. Expired evidence -> BLOCKED (exit 2)
    expired_ev = dict(base_evidence, expires_at="2026-12-01T11:00:00Z")
    expired = verify_claim_manifest(
        {"schema_version": 1, "claims": [base_claim], "evidence": [expired_ev]},
        tmp_path,
        now=now,
    )
    assert expired["exit_code"] == 2
    assert expired["checks"][0]["status"] == "BLOCKED"

    # 4. Tampered artifact -> FAIL (exit 1)
    artifact.write_bytes(b'{"ok": false}\n')
    failed = verify_claim_manifest(
        {"schema_version": 1, "claims": [base_claim], "evidence": [base_evidence]},
        tmp_path,
        now=now,
    )
    assert failed["exit_code"] == 1
    assert failed["checks"][0]["status"] == "FAIL"
