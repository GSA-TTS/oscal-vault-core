"""Fail-closed status reconciliation and canonical vault/OSCAL readers."""

from __future__ import annotations

import json

import pytest

from compliance.lib.control_status_governance import (
    VALID_STATUSES,
    normalize_status,
    reconcile_control_status,
)
from compliance.lib.vault_control_projection import (
    CanonicalInputError,
    directory_sha256,
    extract_oscal_ssp_controls,
    extract_vault_controls,
)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("implemented", "planned", "planned"),
        ("planned", "implemented", "planned"),
        ("implemented", "not-implemented", "not-implemented"),
        ("partially-implemented", "implemented", "partially-implemented"),
        ("implemented", "implemented", "implemented"),
        (None, "partially-implemented", "partially-implemented"),
        ("bogus", None, "planned"),
        (None, None, "planned"),
    ],
)
def test_no_promotion_by_default(first, second, expected):
    assert reconcile_control_status(first, second) == expected


def test_promotion_requires_explicit_opt_in():
    assert reconcile_control_status("planned", "implemented") == "planned"
    assert (
        reconcile_control_status("planned", "implemented", allow_promotion=True)
        == "implemented"
    )


def test_unknown_status_is_ignored_not_trusted():
    assert normalize_status("Implemented ") == "implemented"
    assert normalize_status("done") is None
    assert "implemented" in VALID_STATUSES


def _note(directory, name, status, body="Statement."):
    (directory / f"{name}.md").write_text(
        f"---\ncontrol_id: {name}\nimplementation_status: {status}\n"
        f"origination: inherited\n---\n{body}\n",
        encoding="utf-8",
    )


def test_vault_reader_fails_closed_without_controls(tmp_path):
    with pytest.raises(CanonicalInputError):
        extract_vault_controls(tmp_path)
    (tmp_path / "Controls").mkdir()
    with pytest.raises(CanonicalInputError):
        extract_vault_controls(tmp_path)


def test_vault_reader_keeps_enhancements_distinct_and_parses_parts(tmp_path):
    controls = tmp_path / "Controls"
    controls.mkdir()
    _note(controls, "AC-02", "implemented", "### Part a\nDo a.\n### Part b\nDo b.")
    _note(controls, "AC-02(01)", "planned")
    result = extract_vault_controls(tmp_path)
    assert set(result) == {"AC-2", "AC-2(1)"}
    assert [p["part"] for p in result["AC-2"]["parts"]] == ["a", "b"]
    assert result["AC-2"]["origination"] == ["inherited"]
    assert result["AC-2(1)"]["implementation_status"] == "planned"


def test_vault_reader_rejects_malformed_frontmatter(tmp_path):
    controls = tmp_path / "Controls"
    controls.mkdir()
    (controls / "AC-01.md").write_text(
        "---\n: : bad\n  - [\n---\nx\n", encoding="utf-8"
    )
    with pytest.raises(CanonicalInputError):
        extract_vault_controls(tmp_path)


def _ssp(path, requirements):
    path.write_text(
        json.dumps(
            {
                "system-security-plan": {
                    "control-implementation": {"implemented-requirements": requirements}
                }
            }
        ),
        encoding="utf-8",
    )


def test_oscal_reader_extracts_status_parts_and_evidence(tmp_path):
    path = tmp_path / "ssp.json"
    _ssp(
        path,
        [
            {
                "control-id": "ac-2.1",
                "props": [
                    {"name": "implementation-status", "value": "partially-implemented"},
                    {"name": "control-origination", "value": "hybrid"},
                ],
                "statements": [{"statement-id": "ac-2.1_smt.a", "remarks": "Text"}],
                "links": [
                    {"rel": "evidence", "text": "EV-1"},
                    {"rel": "other", "text": "x"},
                ],
            }
        ],
    )
    result = extract_oscal_ssp_controls(path)
    entry = result["AC-2(1)"]
    assert entry["implementation_status"] == "partially-implemented"
    assert entry["origination"] == ["hybrid"]
    assert entry["statements"] == [{"part": "a", "implementation": "Text"}]
    assert entry["evidence_refs"] == ["EV-1"]


def test_oscal_reader_fails_closed(tmp_path):
    with pytest.raises(CanonicalInputError):
        extract_oscal_ssp_controls(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(CanonicalInputError):
        extract_oscal_ssp_controls(bad)
    wrong = tmp_path / "wrong.json"
    wrong.write_text("{}", encoding="utf-8")
    with pytest.raises(CanonicalInputError):
        extract_oscal_ssp_controls(wrong)


def test_directory_digest_is_deterministic_and_content_sensitive(tmp_path):
    (tmp_path / "a.md").write_text("one", encoding="utf-8")
    first = directory_sha256(tmp_path)
    assert directory_sha256(tmp_path) == first
    (tmp_path / "a.md").write_text("two", encoding="utf-8")
    assert directory_sha256(tmp_path) != first
    with pytest.raises(CanonicalInputError):
        directory_sha256(tmp_path / "nope")
