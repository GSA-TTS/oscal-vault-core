"""Read-only Word review intake; never imports or modifies vault notes.

The module reads a returned ``.docx`` package and emits structured comment,
revision and optional baseline-difference metadata. It enforces fail-closed
OOXML limits, rejects XML declarations before parsing, and leaves every
disposition pending. Applying feedback is deliberately out of scope.

Consumers supply their report schema identifier and may replace the default
vault candidate resolver with their own path/grammar policy. No consumer
review-batch names, output paths or approval workflow are held here.

See ADR-042.
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

from yaml import YAMLError

from compliance.lib import provider_vault

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DEFAULT_SCHEMA = "oscal-vault.review-intake.v1"
LIMIT = 64 * 1024 * 1024
MAX_ENTRIES = 4096
REVISION_TAGS = frozenset(
    {
        "ins",
        "del",
        "moveFrom",
        "moveTo",
        "rPrChange",
        "pPrChange",
        "tblPrChange",
        "tcPrChange",
        "trPrChange",
        "sectPrChange",
        "tblGridChange",
        "cellIns",
        "cellDel",
        "cellMerge",
        "numberingChange",
    }
)
_TEXT_TAGS = frozenset({W + "t", W + "delText"})

CandidateResolver = Callable[[str | None, Path], list[dict[str, Any]]]

__all__ = [
    "DEFAULT_SCHEMA",
    "LIMIT",
    "MAX_ENTRIES",
    "REVISION_TAGS",
    "CandidateResolver",
    "IntakeError",
    "digest",
    "find_vault_candidates",
    "intake",
    "response_candidates",
    "summary",
]


class IntakeError(ValueError):
    """Fail-closed review intake error; messages contain no source prose."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _xml(data: bytes) -> ET.Element:
    # Reject declarations, including UTF-16/32 encodings, before stdlib parsing.
    declarations = data.replace(b"\x00", b"").upper()
    if b"<!DOCTYPE" in declarations or b"<!ENTITY" in declarations:
        raise IntakeError("REVIEW_XML_DECLARATION: unsupported XML declaration")
    try:
        return ET.fromstring(data)
    except (ET.ParseError, ValueError) as exc:
        raise IntakeError("REVIEW_XML_INVALID: malformed review part") from exc


def _package(path: Path) -> tuple[str, dict[str, ET.Element]]:
    try:
        data = path.read_bytes()
        with ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES:
                raise IntakeError("REVIEW_PACKAGE_LIMIT: package exceeds intake limit")
            if sum(entry.file_size for entry in entries) > LIMIT:
                raise IntakeError("REVIEW_PACKAGE_LIMIT: package exceeds intake limit")
            names = [entry.filename for entry in entries]
            if len(names) != len(set(names)):
                raise IntakeError("REVIEW_DUPLICATE_PART: duplicate package part")
            if "word/document.xml" not in names:
                raise IntakeError("REVIEW_DOCUMENT_MISSING: missing document part")
            parts = {
                name: _xml(archive.read(name))
                for name in names
                if name.startswith("word/") and name.endswith(".xml")
            }
    except (OSError, BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        raise IntakeError("REVIEW_PACKAGE_INVALID: unreadable DOCX package") from exc
    return digest(data), parts


def _text(node: ET.Element) -> str:
    return "".join(child.text or "" for child in node.iter() if child.tag in _TEXT_TAGS)


def _locators(root: ET.Element) -> dict[ET.Element, str]:
    found = {root: "/" + root.tag.split("}")[-1] + "[1]"}
    for parent in root.iter():
        counts: Counter[str] = Counter()
        for child in parent:
            tag = child.tag.split("}")[-1]
            counts[tag] += 1
            found[child] = f"{found[parent]}/{tag}[{counts[tag]}]"
    return found


def _context(
    node: ET.Element, parents: dict[ET.Element, ET.Element]
) -> tuple[str, str | None]:
    paragraph, control = "", None
    current: ET.Element | None = node
    while current is not None:
        if current.tag == W + "p" and not paragraph:
            paragraph = _text(current)
        if current.tag == W + "tbl":
            row = current.find(W + "tr")
            heading = _text(row) if row is not None else ""
            match = re.match(
                r"\s*([A-Z]{2})-0*(\d+)(?:\((\d+)\))?(?=\s|Control|$)",
                heading,
            )
            if match:
                family, number, enhancement = match.groups()
                control = f"{family}-{int(number)}"
                if enhancement:
                    control += f"({int(enhancement)})"
                break
        current = parents.get(current)
    return paragraph, control


def _anchors(parts: dict[str, ET.Element]) -> tuple[dict[str, list[dict]], list[str]]:
    anchors: dict[str, list[dict]] = {}
    errors: list[str] = []
    for uri, root in parts.items():
        if "comments" in uri:
            continue
        parents = {child: parent for parent in root.iter() for child in parent}
        locators = _locators(root)
        active: dict[str, dict] = {}
        references: Counter[str] = Counter()
        for node in root.iter():
            comment_id = node.get(W + "id", "")
            if node.tag == W + "commentRangeStart":
                if not comment_id or comment_id in active:
                    errors.append("duplicate_or_missing_range_start")
                    continue
                context, control = _context(node, parents)
                anchor = {
                    "part_uri": uri,
                    "start": locators[node],
                    "end": None,
                    "text": "",
                    "context": context,
                    "control_id": control,
                }
                active[comment_id] = anchor
                anchors.setdefault(comment_id, []).append(anchor)
            elif node.tag == W + "commentRangeEnd":
                if comment_id not in active:
                    errors.append("range_end_without_start")
                else:
                    active.pop(comment_id)["end"] = locators[node]
            elif node.tag == W + "commentReference":
                references[comment_id] += 1
            elif node.tag in _TEXT_TAGS:
                for anchor in active.values():
                    anchor["text"] += node.text or ""
        if active:
            errors.append("range_start_without_end")
        for comment_id in references:
            if comment_id not in anchors:
                errors.append("point_comment_requires_manual_mapping")
    return anchors, errors


def response_candidates(note: Path) -> list[dict[str, Any]]:
    """Read candidate provider responses without selecting or approving one."""
    try:
        front, body = provider_vault.split_frontmatter(note)
        if not isinstance(front, dict):
            raise TypeError("frontmatter must be a mapping")
        prose = provider_vault.parse_statement_parts(body)
        entries = front.get("provider_responses", [])
        if not isinstance(entries, list):
            raise TypeError("responses must be a list")
        candidates = []
        for entry in entries:
            part, provider = entry["part"], entry["provider"]
            label = None if part == "Whole control" else part
            value = prose.get((label, provider), "")
            candidates.append(
                {
                    "provider_title": provider,
                    "component_link": entry.get("component"),
                    "statement_part": part,
                    "field": "description",
                    "value_sha256": digest(value.encode()),
                    "current_value": value,
                    "response_status": entry.get("status"),
                    "control_status": front.get("implementation_status"),
                    "status_conflict": entry.get("status")
                    != front.get("implementation_status"),
                    "match": "unselected",
                    "approval": None,
                }
            )
    except (ValueError, KeyError, TypeError, OSError, YAMLError) as exc:
        raise IntakeError(
            "REVIEW_VAULT_INVALID: candidate note grammar is invalid"
        ) from exc
    return candidates


def find_vault_candidates(control: str | None, vault: Path) -> list[dict[str, Any]]:
    """Resolve a control anchor to an existing canonical vault control note."""
    if not control:
        return []
    if not re.fullmatch(r"([A-Z]{2})-(\d+)(.*)", control):
        return []
    note = vault / "Controls" / f"{provider_vault.note_id(control)}.md"
    if not note.is_file():
        return []
    return [
        {
            "note": note.relative_to(vault).as_posix(),
            "note_sha256": digest(note.read_bytes()),
            "control_id": control,
            "provider_uuid": None,
            "statement_part": None,
            "field": None,
            "status": "candidate_only",
            "response_candidates": response_candidates(note),
        }
    ]


def _match_candidates(candidates: list[dict], ranges: list[dict]) -> None:
    # Long quoted substrings suggest fields; short words never select a provider.
    def normalized(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", value.lower())

    quotes = [normalized(anchor["text"]) for anchor in ranges]
    for note in candidates:
        for response in note.get("response_candidates", []):
            text = normalized(response["current_value"])
            if any(len(quote) >= 32 and quote in text for quote in quotes):
                response["match"] = "quoted_substring_candidate"


def _comments(
    parts: dict[str, ET.Element],
    review_hash: str,
    vault: Path,
    resolver: CandidateResolver,
) -> tuple[list[dict], list[str]]:
    anchors, errors = _anchors(parts)
    root = parts.get("word/comments.xml")
    comments: list[dict] = []
    seen: set[str] = set()
    if root is not None:
        for node in root.findall(W + "comment"):
            comment_id = node.get(W + "id")
            if comment_id is None or comment_id in seen:
                raise IntakeError("REVIEW_COMMENT_ID: missing or duplicate comment ID")
            seen.add(comment_id)
            ranges = anchors.get(comment_id, [])
            if not ranges:
                errors.append("comment_without_range")
            candidates: list[dict] = []
            for anchor in ranges:
                candidates.extend(resolver(anchor["control_id"], vault))
            _match_candidates(candidates, ranges)
            comments.append(
                {
                    "feedback_id": f"{review_hash}:comment:{comment_id}",
                    "kind": "comment",
                    "source": {
                        "part_uri": "word/comments.xml",
                        "comment_id": comment_id,
                    },
                    "text": _text(node),
                    "author": node.get(W + "author", ""),
                    "date": node.get(W + "date", ""),
                    "anchors": ranges,
                    "candidate_targets": candidates,
                    "disposition": "pending",
                    "approval": None,
                    "patch": None,
                }
            )
    if set(anchors) - seen:
        errors.append("range_without_comment")
    return comments, sorted(set(errors))


def _revisions(parts: dict[str, ET.Element], review_hash: str) -> list[dict]:
    records = []
    for uri, root in parts.items():
        locators = _locators(root)
        for node in root.iter():
            kind = node.tag.removeprefix(W)
            if kind not in REVISION_TAGS:
                continue
            locator = f"{uri}#{locators[node]}"
            records.append(
                {
                    "feedback_id": (
                        f"{review_hash}:revision:{digest(locator.encode())}"
                    ),
                    "kind": kind,
                    "source": {"part_uri": uri, "xml_locator": locators[node]},
                    "text": _text(node),
                    "payload_sha256": digest(ET.tostring(node, encoding="utf-8")),
                    "author": node.get(W + "author", ""),
                    "date": node.get(W + "date", ""),
                    "disposition": "pending",
                    "approval": None,
                    "patch": None,
                }
            )
    return records


def _paragraphs(root: ET.Element) -> list[str]:
    return [
        " ".join(_text(node).split())
        for node in root.iter(W + "p")
        if _text(node).strip()
    ]


def _baseline_differences(
    baseline: Path | None, parts: dict[str, ET.Element]
) -> tuple[str | None, list[dict]]:
    if baseline is None:
        return None, []
    baseline_hash, original = _package(baseline)
    before = _paragraphs(original["word/document.xml"])
    after = _paragraphs(parts["word/document.xml"])
    differences = []
    matcher = SequenceMatcher(None, before, after, autojunk=False)
    for kind, i, j, k, end in matcher.get_opcodes():
        if kind != "equal":
            differences.append(
                {
                    "kind": kind,
                    "before": before[i:j],
                    "after": after[k:end],
                    "baseline_range": [i, j],
                    "review_range": [k, end],
                    "disposition": "unattributed",
                }
            )
    return baseline_hash, differences


def intake(
    review: Path,
    vault: Path,
    baseline: Path | None = None,
    *,
    schema: str = DEFAULT_SCHEMA,
    candidate_resolver: CandidateResolver | None = None,
) -> dict[str, Any]:
    """Return read-only review metadata with every disposition still pending."""
    resolver = candidate_resolver or find_vault_candidates
    review_hash, parts = _package(review)
    comments, errors = _comments(parts, review_hash, vault, resolver)
    revisions = _revisions(parts, review_hash)
    unsupported = sorted(
        uri for uri in parts if "comments" in uri and uri != "word/comments.xml"
    )
    blockers = ["application_not_implemented", "human_dispositions_required"]
    baseline_hash, differences = _baseline_differences(baseline, parts)
    if baseline is None:
        blockers.append("submitted_baseline_missing")
    else:
        blockers.append("submitted_release_manifest_and_field_mapping_required")
    if errors:
        blockers.append("anchor_errors")
    if unsupported:
        blockers.append("unsupported_review_parts")
    return {
        "schema": schema,
        "review_sha256": review_hash,
        "baseline_sha256": baseline_hash,
        "baseline_verified": False,
        "comments": comments,
        "revisions": revisions,
        "differences": differences,
        "anchor_errors": errors,
        "unsupported_parts": unsupported,
        "apply_allowed": False,
        "blockers": blockers,
    }


def summary(report: dict[str, Any]) -> dict[str, Any]:
    """Allowlisted metadata only: no comment prose, identities or paths."""
    return {
        key: report[key]
        for key in (
            "schema",
            "review_sha256",
            "baseline_sha256",
            "baseline_verified",
            "apply_allowed",
            "blockers",
            "anchor_errors",
            "unsupported_parts",
        )
    } | {
        "counts": {
            key: len(report[key]) for key in ("comments", "revisions", "differences")
        }
    }
