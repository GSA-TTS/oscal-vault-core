"""Shared contract validator for consumer POA&M governance documentation suites.

Validates structural parity across a system repository's four POA&M governance
documents (open ownership register, evidence refresh calendar, ISSO review agenda
and evidence matrix, and remediation/closure plan) against ``poam-work-items.yaml``
and ``poam-issues.yaml`` without holding any system-specific content in core.

See ADR-035 and ADR-040.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from compliance.lib.gsa_assessment_report import redaction_hits

__all__ = [
    " DEFAULT_REQUIRED_FRONTMATTER_KEYS".strip(),
    "GovernanceContractError",
    "GovernanceDocsPaths",
    "assert_poam_governance_contract",
    "parse_markdown_frontmatter",
    "validate_doc_frontmatter",
    "validate_doc_redaction",
    "validate_ownership_register",
    "validate_poam_governance_suite",
    "validate_traceability_matrix",
    "validate_work_items_and_issue_map",
]

DEFAULT_REQUIRED_FRONTMATTER_KEYS: tuple[str, ...] = (
    "title",
    "description",
    "status",
    "tier",
    "last_updated",
)
_VALID_STATUSES: frozenset[str] = frozenset({"canonical", "draft", "deprecated"})
_VALID_TIERS: frozenset[str] = frozenset({"1", "2", "3"})

_DEFAULT_TOKEN_CHECKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "github_token"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "github_fine_grained_pat"),
    (
        re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
        "jwt_token",
    ),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "aws_access_key"),
)

_MATRIX_ISSUE_FIRST_RE = re.compile(
    r"^\|\s*#(\d+)\s*\|\s*\x60([^\x60]+)\x60\s*\|", flags=re.MULTILINE
)
_MATRIX_CONTROL_FIRST_RE = re.compile(
    r"^\|\s*\x60([^\x60]+)\x60\s*\|\s*#(\d+)\s*\|", flags=re.MULTILINE
)
_PLACEHOLDER_DATE_RE = re.compile(r"(?i)\b(?:TBD|PENDING)\b")


class GovernanceContractError(AssertionError):
    """Raised when a POA&M governance documentation suite violates its contract."""


@dataclass(frozen=True)
class GovernanceDocsPaths:
    """File paths comprising a consumer's POA&M governance suite."""

    work_items: Path
    issue_map: Path
    ownership_register: Path
    evidence_calendar: Path
    isso_agenda: Path
    remediation_plan: Path
    extra_docs: tuple[Path, ...] = ()

    def all_markdown_docs(self) -> tuple[Path, ...]:
        return (
            self.ownership_register,
            self.evidence_calendar,
            self.isso_agenda,
            self.remediation_plan,
            *self.extra_docs,
        )


def parse_markdown_frontmatter(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Parse leading YAML frontmatter from ``path``; return ``(meta, error)``."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return None, f"{path.name}: missing leading YAML frontmatter delimiter"
    parts = text.split("\n---\n", 1)
    if len(parts) != 2:
        return None, f"{path.name}: unterminated YAML frontmatter block"
    try:
        loaded = yaml.safe_load(parts[0][4:])
    except yaml.YAMLError as exc:
        return None, f"{path.name}: invalid YAML frontmatter: {exc}"
    if not isinstance(loaded, dict):
        return None, f"{path.name}: YAML frontmatter must parse to a mapping"
    return loaded, None


def validate_doc_frontmatter(
    doc: Path,
    *,
    required_keys: Sequence[str] = DEFAULT_REQUIRED_FRONTMATTER_KEYS,
    repo_root: Path | None = None,
) -> list[str]:
    """Validate YAML frontmatter keys, status/tier enums, and ``related_files`` links."""
    meta, err = parse_markdown_frontmatter(doc)
    if err or meta is None:
        return [err or f"{doc.name}: invalid frontmatter"]

    problems: list[str] = []
    for key in required_keys:
        if not meta.get(key):
            problems.append(f"{doc.name}: missing or empty frontmatter key {key!r}")

    status_val = meta.get("status")
    if status_val and str(status_val).strip().lower() not in _VALID_STATUSES:
        problems.append(
            f"{doc.name}: invalid frontmatter status {status_val!r} "
            f"(expected one of {sorted(_VALID_STATUSES)})"
        )

    tier_val = meta.get("tier")
    if tier_val is not None and str(tier_val).strip() not in _VALID_TIERS:
        problems.append(
            f"{doc.name}: invalid frontmatter tier {tier_val!r} (expected 1, 2, or 3)"
        )

    related = meta.get("related_files", [])
    if related is not None:
        if not isinstance(related, list):
            problems.append(f"{doc.name}: related_files must be a list")
        else:
            for rel in related:
                rel_str = str(rel)
                rel_from_doc = (doc.parent / rel_str).resolve()
                rel_from_root = (
                    (repo_root / rel_str).resolve() if repo_root is not None else None
                )
                if not rel_from_doc.exists() and (
                    rel_from_root is None or not rel_from_root.exists()
                ):
                    problems.append(
                        f"{doc.name}: broken related_files entry {rel_str!r}"
                    )
    return problems


def validate_doc_redaction(
    doc: Path,
    *,
    extra_forbidden: Sequence[tuple[re.Pattern[str], str]] = (),
) -> list[str]:
    """Check ``doc`` for unredacted URLs, emails, CUI banners, and secret tokens."""
    text = doc.read_text(encoding="utf-8")
    hits = set(redaction_hits(text))
    for rx, label in (*_DEFAULT_TOKEN_CHECKS, *extra_forbidden):
        if rx.search(text):
            hits.add(label)
    return [f"{doc.name}: redaction violation ({label})" for label in sorted(hits)]


def validate_work_items_and_issue_map(
    work_items_data: dict[str, Any],
    issue_map_data: dict[str, Any],
) -> list[str]:
    """Verify 1:1 control coverage and positive unique issue IDs across YAML inputs."""
    controls = work_items_data.get("controls")
    issues = issue_map_data.get("issues")
    if not isinstance(controls, dict) or not controls:
        return ["work_items: missing or empty 'controls' mapping"]
    if not isinstance(issues, dict) or not issues:
        return ["issue_map: missing or empty 'issues' mapping"]

    problems: list[str] = []
    ctrl_keys = set(controls)
    issue_keys = set(issues)
    if ctrl_keys - issue_keys:
        problems.append(
            f"controls missing from issue_map: {sorted(ctrl_keys - issue_keys)}"
        )
    if issue_keys - ctrl_keys:
        problems.append(
            f"extra controls in issue_map not in work_items: {sorted(issue_keys - ctrl_keys)}"
        )

    seen_numbers: dict[int, str] = {}
    for cid, num in sorted(issues.items()):
        if isinstance(num, bool) or not isinstance(num, int) or num <= 0:
            problems.append(
                f"issue_map[{cid}]: issue number must be a positive int, got {num!r}"
            )
            continue
        if num in seen_numbers:
            problems.append(
                f"duplicate issue #{num} mapped to both {seen_numbers[num]} and {cid}"
            )
        else:
            seen_numbers[num] = cid
    return problems


def _parse_register_rows(text: str) -> list[tuple[str, int, list[str]]]:
    rows: list[tuple[str, int, list[str]]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 4:
            continue
        m_cid = re.fullmatch(r"\x60([^\x60]+)\x60", cells[0])
        m_num = re.fullmatch(r"#(\d+)", cells[1])
        if m_cid and m_num:
            rows.append((m_cid.group(1), int(m_num.group(1)), cells))
    return rows


def validate_ownership_register(
    register_doc: Path,
    work_items_data: dict[str, Any],
    issue_map_data: dict[str, Any],
    *,
    allow_assigned_dates: bool = False,
) -> list[str]:
    """Verify the ownership register covers every POA&M control, issue, and owner role."""
    controls = work_items_data.get("controls") or {}
    issues = issue_map_data.get("issues") or {}
    rows = _parse_register_rows(register_doc.read_text(encoding="utf-8"))
    if not rows:
        return [
            f"{register_doc.name}: no ownership table rows (`<CID>` | #<issue>) found"
        ]

    problems: list[str] = []
    seen: dict[str, tuple[int, list[str]]] = {}
    for cid, num, cells in rows:
        if cid in seen:
            problems.append(f"{register_doc.name}: duplicate row for control {cid}")
        seen[cid] = (num, cells)

    expected_cids = set(controls)
    if expected_cids - set(seen):
        problems.append(
            f"{register_doc.name}: missing controls {sorted(expected_cids - set(seen))}"
        )
    if set(seen) - expected_cids:
        problems.append(
            f"{register_doc.name}: unexpected controls {sorted(set(seen) - expected_cids)}"
        )

    for cid in sorted(expected_cids & set(seen)):
        num, cells = seen[cid]
        expected_num = issues.get(cid)
        if expected_num is not None and num != expected_num:
            problems.append(
                f"{register_doc.name}: {cid} lists #{num}, expected #{expected_num}"
            )
        expected_role = str(controls[cid].get("owner_role", "")).strip()
        if expected_role and expected_role not in cells:
            problems.append(
                f"{register_doc.name}: {cid} missing expected owner_role {expected_role!r}"
            )
        if not allow_assigned_dates and expected_role in cells:
            role_idx = cells.index(expected_role)
            if role_idx + 1 < len(cells):
                date_cell = cells[role_idx + 1]
                if not _PLACEHOLDER_DATE_RE.search(date_cell):
                    problems.append(
                        f"{register_doc.name}: {cid} target-date cell {date_cell!r} must remain a TBD/pending placeholder until ISSO assignment"
                    )
    return problems


def validate_traceability_matrix(
    plan_doc: Path,
    issue_map_data: dict[str, Any],
) -> list[str]:
    """Verify the remediation plan's traceability matrix maps every POA&M control 1:1."""
    issues = issue_map_data.get("issues") or {}
    text = plan_doc.read_text(encoding="utf-8")
    mapped: dict[str, int] = {
        cid: int(num) for num, cid in _MATRIX_ISSUE_FIRST_RE.findall(text)
    }
    if not mapped:
        mapped = {cid: int(num) for cid, num in _MATRIX_CONTROL_FIRST_RE.findall(text)}
    if not mapped:
        return [f"{plan_doc.name}: no traceability matrix rows found"]

    problems: list[str] = []
    if set(issues) - set(mapped):
        problems.append(
            f"{plan_doc.name}: traceability matrix missing controls {sorted(set(issues) - set(mapped))}"
        )
    if set(mapped) - set(issues):
        problems.append(
            f"{plan_doc.name}: traceability matrix has extra controls {sorted(set(mapped) - set(issues))}"
        )
    for cid in sorted(set(issues) & set(mapped)):
        if mapped[cid] != issues[cid]:
            problems.append(
                f"{plan_doc.name}: {cid} mapped to #{mapped[cid]}, expected #{issues[cid]}"
            )
    return problems


def validate_poam_governance_suite(
    paths: GovernanceDocsPaths,
    *,
    repo_root: Path | None = None,
    required_frontmatter_keys: Sequence[str] = DEFAULT_REQUIRED_FRONTMATTER_KEYS,
    extra_forbidden: Sequence[tuple[re.Pattern[str], str]] = (),
    allow_assigned_dates: bool = False,
) -> list[str]:
    """Run all structural, frontmatter, redaction, and parity checks across ``paths``."""
    missing = [
        f"missing file: {p}"
        for p in (paths.work_items, paths.issue_map, *paths.all_markdown_docs())
        if not p.is_file()
    ]
    if missing:
        return missing

    work_items_data = yaml.safe_load(paths.work_items.read_text(encoding="utf-8")) or {}
    issue_map_data = yaml.safe_load(paths.issue_map.read_text(encoding="utf-8")) or {}

    problems: list[str] = []
    problems.extend(validate_work_items_and_issue_map(work_items_data, issue_map_data))

    for doc in paths.all_markdown_docs():
        problems.extend(
            validate_doc_frontmatter(
                doc, required_keys=required_frontmatter_keys, repo_root=repo_root
            )
        )
        problems.extend(validate_doc_redaction(doc, extra_forbidden=extra_forbidden))

    for table_doc in (paths.evidence_calendar, paths.isso_agenda):
        if "|" not in table_doc.read_text(encoding="utf-8"):
            problems.append(
                f"{table_doc.name}: expected at least one Markdown schedule/matrix table"
            )

    problems.extend(
        validate_ownership_register(
            paths.ownership_register,
            work_items_data,
            issue_map_data,
            allow_assigned_dates=allow_assigned_dates,
        )
    )
    problems.extend(
        validate_traceability_matrix(paths.remediation_plan, issue_map_data)
    )
    return problems


def assert_poam_governance_contract(
    paths: GovernanceDocsPaths,
    *,
    repo_root: Path | None = None,
    required_frontmatter_keys: Sequence[str] = DEFAULT_REQUIRED_FRONTMATTER_KEYS,
    extra_forbidden: Sequence[tuple[re.Pattern[str], str]] = (),
    allow_assigned_dates: bool = False,
) -> None:
    """Raise ``GovernanceContractError`` if any governance-doc contract check fails."""
    problems = validate_poam_governance_suite(
        paths,
        repo_root=repo_root,
        required_frontmatter_keys=required_frontmatter_keys,
        extra_forbidden=extra_forbidden,
        allow_assigned_dates=allow_assigned_dates,
    )
    if problems:
        joined = "\n".join(f"- {p}" for p in problems)
        raise GovernanceContractError(
            f"POA&M governance contract violations:\n{joined}"
        )
