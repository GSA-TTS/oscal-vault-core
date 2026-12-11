"""Synthetic unit tests for compliance.lib.gsa_poam_governance (ADR-040)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from compliance.lib.gsa_poam_governance import (
    GovernanceContractError,
    GovernanceDocsPaths,
    assert_poam_governance_contract,
    validate_doc_frontmatter,
    validate_doc_redaction,
    validate_ownership_register,
    validate_poam_governance_suite,
    validate_traceability_matrix,
    validate_work_items_and_issue_map,
)

BT = "\x60"


def _frontmatter(
    title: str,
    *,
    status: str = "draft",
    tier: int | str = 2,
    related: list[str] | None = None,
) -> str:
    rel_block = ""
    if related is not None:
        items = "\n".join(f'  - "{r}"' for r in related)
        rel_block = f"related_files:\n{items}\n"
    return (
        f"---\n"
        f'title: "{title}"\n'
        f'description: "Synthetic test fixture for {title}"\n'
        f'status: "{status}"\n'
        f"tier: {tier}\n"
        f'last_updated: "2026-12-11"\n'
        f"{rel_block}"
        f"---\n\n"
    )


def _write_valid_suite(
    base: Path, *, control_first_matrix: bool = False
) -> GovernanceDocsPaths:
    data_dir = base / "data"
    docs_dir = base / "docs"
    data_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)

    work_items = data_dir / "poam-work-items.yaml"
    issue_map = data_dir / "poam-issues.yaml"
    register = docs_dir / "register.md"
    calendar = docs_dir / "calendar.md"
    agenda = docs_dir / "agenda.md"
    plan = docs_dir / "plan.md"

    work_items.write_text(
        "controls:\n"
        "  AC-2:\n"
        "    owner_role: System Owner + ISSO\n"
        "  CM-3(1):\n"
        "    owner_role: DevSecOps Lead\n",
        encoding="utf-8",
    )
    issue_map.write_text(
        "issues:\n  AC-2: 101\n  CM-3(1): 102\n",
        encoding="utf-8",
    )

    register.write_text(
        _frontmatter(
            "Synthetic Ownership Register", related=["../data/poam-issues.yaml"]
        )
        + "| Control | Issue | Legacy ID | Owner Role | Target Date |\n"
        + "| --- | --- | --- | --- | --- |\n"
        + f"| {BT}AC-2{BT} | #101 | — | System Owner + ISSO | TBD (ISSO) |\n"
        + f"| {BT}CM-3(1){BT} | #102 | — | DevSecOps Lead | TBD (ISSO) |\n",
        encoding="utf-8",
    )
    calendar.write_text(
        _frontmatter("Synthetic Refresh Calendar", related=["./register.md"])
        + "| Cadence | Activity | Owner |\n| --- | --- | --- |\n| Weekly | Drift check | Ops |\n",
        encoding="utf-8",
    )
    agenda.write_text(
        _frontmatter("Synthetic ISSO Agenda", related=["./plan.md"])
        + "| Item | Decision | Owner |\n| --- | --- | --- |\n| 1 | Review gaps | ISSO |\n",
        encoding="utf-8",
    )
    if control_first_matrix:
        matrix = (
            "| Control | Issue | Wave |\n"
            "| --- | --- | --- |\n"
            f"| {BT}AC-2{BT} | #101 | Wave 1 |\n"
            f"| {BT}CM-3(1){BT} | #102 | Wave 1 |\n"
        )
    else:
        matrix = (
            "| Issue | Control | Wave |\n"
            "| --- | --- | --- |\n"
            f"| #101 | {BT}AC-2{BT} | Wave 1 |\n"
            f"| #102 | {BT}CM-3(1){BT} | Wave 1 |\n"
        )
    plan.write_text(
        _frontmatter("Synthetic Remediation Plan", related=["./register.md"]) + matrix,
        encoding="utf-8",
    )
    return GovernanceDocsPaths(
        work_items=work_items,
        issue_map=issue_map,
        ownership_register=register,
        evidence_calendar=calendar,
        isso_agenda=agenda,
        remediation_plan=plan,
    )


def test_valid_governance_suite_passes_both_matrix_column_orders(
    tmp_path: Path,
) -> None:
    issue_first = _write_valid_suite(tmp_path / "s1", control_first_matrix=False)
    assert validate_poam_governance_suite(issue_first) == []
    assert_poam_governance_contract(issue_first)

    ctrl_first = _write_valid_suite(tmp_path / "s2", control_first_matrix=True)
    assert validate_poam_governance_suite(ctrl_first) == []
    assert_poam_governance_contract(ctrl_first)


def test_missing_files_and_frontmatter_violations(tmp_path: Path) -> None:
    paths = _write_valid_suite(tmp_path)
    paths.evidence_calendar.unlink()
    missing = validate_poam_governance_suite(paths)
    assert len(missing) == 1 and "missing file" in missing[0]

    no_fm = tmp_path / "no_fm.md"
    no_fm.write_text("# Heading without frontmatter\n", encoding="utf-8")
    assert any("missing leading" in e for e in validate_doc_frontmatter(no_fm))

    unclosed = tmp_path / "unclosed.md"
    unclosed.write_text("---\ntitle: broken\n", encoding="utf-8")
    assert any("unterminated" in e for e in validate_doc_frontmatter(unclosed))

    bad_meta = tmp_path / "bad_meta.md"
    bad_meta.write_text(
        _frontmatter("Bad Meta", status="unknown", tier=9, related=["./missing.md"]),
        encoding="utf-8",
    )
    errs = validate_doc_frontmatter(bad_meta)
    assert any("invalid frontmatter status" in e for e in errs)
    assert any("invalid frontmatter tier" in e for e in errs)
    assert any("broken related_files" in e for e in errs)


def test_redaction_catches_emails_urls_tokens_and_custom_patterns(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "leaks.md"
    fake_tok = "ghp_" + "x" * 32
    doc.write_text(
        _frontmatter("Leak Check")
        + f"Contact person@example.org or visit https://internal.example.org with {fake_tok}\n"
        + "Custom marker FORBIDDEN_INTERNAL_SLUG\n",
        encoding="utf-8",
    )
    errs = validate_doc_redaction(
        doc,
        extra_forbidden=[(re.compile(r"FORBIDDEN_INTERNAL_SLUG"), "internal_slug")],
    )
    joined = "\n".join(errs)
    assert "email" in joined
    assert "URL" in joined
    assert "github_token" in joined
    assert "internal_slug" in joined


def test_work_items_issue_map_register_and_matrix_mismatches(tmp_path: Path) -> None:
    errs = validate_work_items_and_issue_map(
        {"controls": {"AC-2": {}, "CM-6": {}}},
        {"issues": {"AC-2": 10, "SI-4": 10}},
    )
    assert any("controls missing from issue_map" in e for e in errs)
    assert any("extra controls in issue_map" in e for e in errs)
    assert any("duplicate issue #10" in e for e in errs)

    paths = _write_valid_suite(tmp_path)
    # Break register: wrong issue number, wrong owner_role, and non-placeholder target date
    paths.ownership_register.write_text(
        _frontmatter("Broken Register")
        + "| Control | Issue | Owner Role | Target Date |\n"
        + "| --- | --- | --- | --- |\n"
        + f"| {BT}AC-2{BT} | #999 | Wrong Role | 2027-01-15 |\n"
        + f"| {BT}CM-3(1){BT} | #102 | DevSecOps Lead | 2027-02-01 |\n",
        encoding="utf-8",
    )
    reg_errs = validate_ownership_register(
        paths.ownership_register,
        {
            "controls": {
                "AC-2": {"owner_role": "ISSO"},
                "CM-3(1)": {"owner_role": "DevSecOps Lead"},
            }
        },
        {"issues": {"AC-2": 101, "CM-3(1)": 102}},
    )
    assert any("lists #999, expected #101" in e for e in reg_errs)
    assert any("missing expected owner_role" in e for e in reg_errs)
    assert any("TBD/pending placeholder" in e for e in reg_errs)

    # Break plan matrix: drop CM-3(1)
    paths.remediation_plan.write_text(
        _frontmatter("Broken Plan")
        + f"| Issue | Control |\n| --- | --- |\n| #101 | {BT}AC-2{BT} |\n",
        encoding="utf-8",
    )
    mat_errs = validate_traceability_matrix(
        paths.remediation_plan, {"issues": {"AC-2": 101, "CM-3(1)": 102}}
    )
    assert any("missing controls ['CM-3(1)']" in e for e in mat_errs)

    with pytest.raises(
        GovernanceContractError, match="POA&M governance contract violations"
    ):
        assert_poam_governance_contract(paths)
