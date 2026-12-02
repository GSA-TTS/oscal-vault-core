"""Fail-closed git-blob source citation and uncertainty gate for repository intake.

Verifies that agent- or human-authored source findings and topology proposals cite
real, non-secret text blobs and line ranges in a pinned git commit (via ``git ls-tree``
and ``git cat-file`` rather than a mutable working tree), and isolates uncertain
hypotheses or unknown boundary fields into an explicit human clarification queue.
"""

from __future__ import annotations

import datetime
import re
import subprocess
from collections.abc import Collection, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from compliance.lib.control_identity import canonical_control_id

FINDINGS_FORMAT = "source-review-v1"
TOPOLOGY_FORMAT = "diagram-review-v1"
SECTIONS = frozenset({"system", "data", "deployment", "boundary", "control"})
STATUSES = frozenset({"source-supported", "hypothesis"})
METHODS = frozenset({"manual", "llm-assisted"})
SUGGESTED_FIELDS = frozenset(
    {"system_name", "environment", "data_categories", "boundary_summary"}
)
NODE_KINDS = frozenset({"component", "database", "actor", "queue"})
NODE_FIELDS = ("title", "boundary")
FLOW_FIELDS = ("from", "to", "data", "protocol", "authentication", "storage")
TOP_FIELDS = ("system_name", "environment", "date")

IDENTIFIER_RE = re.compile(r"[a-z][a-z0-9_-]{0,59}")
COMMIT_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()/,:;+@-]{0,159}")

_FORBIDDEN_PARTS = frozenset(
    {
        ".git",
        ".ssh",
        ".aws",
        ".azure",
        ".gnupg",
        "secrets",
        "credentials",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "auth.json",
        "terraform.tfstate",
    }
)
_FORBIDDEN_SUBSTRINGS = ("secret", "credential", "id_rsa", "id_ed25519")
_FORBIDDEN_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"})
_MAX_BLOB_BYTES = 1024 * 1024


def _git(repository: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repository), *args],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError("git revision/blob inspection failed")
    return result.stdout


def is_safe_source_path(name: str) -> bool:
    """Return True if ``name`` is a normalized relative path free of secret patterns."""
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        return False
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or path.as_posix() != name:
        return False
    for part in path.parts:
        lower = part.lower()
        if lower in _FORBIDDEN_PARTS or lower.startswith((".env", ".dev.vars")):
            return False
        if any(word in lower for word in _FORBIDDEN_SUBSTRINGS):
            return False
    return path.suffix.lower() not in _FORBIDDEN_SUFFIXES


def _require_prose(value: Any, label: str, maximum: int = 12000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{label}: enter nonempty text, maximum {maximum} characters")
    if any(ord(ch) < 32 and ch not in "\n\t\r" for ch in value):
        raise ValueError(f"{label}: control characters are not allowed")
    return value


def _require_label(value: Any, label: str) -> str:
    if not isinstance(value, str) or not LABEL_RE.fullmatch(value):
        raise ValueError(
            f"{label} needs a plain single-line label (maximum 160 characters); "
            "use letters, digits, spaces and ._()/,:;+@-"
        )
    return value


def git_source_tree(
    repository: Path,
    revision: str,
    *,
    excluded_roots: Collection[str] = (),
    require_head_match: bool = True,
) -> dict[str, str]:
    """Return ``{path: blob_oid}`` for safe tracked files in ``revision``."""
    if not isinstance(revision, str) or not COMMIT_SHA_RE.fullmatch(revision):
        raise ValueError("revision must be a full 40- or 64-character hex commit SHA")
    if require_head_match:
        head = _git(repository, "rev-parse", "HEAD").decode("utf-8").strip()
        if head != revision:
            raise ValueError(
                f"repository HEAD ({head}) does not match pinned revision ({revision})"
            )
    excluded = set(excluded_roots)
    records: dict[str, str] = {}
    for entry in _git(repository, "ls-tree", "-rz", revision).split(b"\0"):
        if not entry:
            continue
        header, raw_name = entry.split(b"\t", 1)
        mode, kind, oid = header.decode("utf-8").split()
        name = raw_name.decode("utf-8")
        if (
            kind == "blob"
            and mode in {"100644", "100755"}
            and is_safe_source_path(name)
            and PurePosixPath(name).parts[0] not in excluded
        ):
            records[name] = oid
    return records


def verify_blob_citation(
    repository: Path,
    revision: str,
    ref: Mapping[str, Any],
    *,
    tree: Mapping[str, str] | None = None,
    cache: dict[str, list[str]] | None = None,
    item_id: str = "",
) -> dict[str, Any]:
    """Verify a ``{path, lines: [first, last]}`` citation against the git object store."""
    if not isinstance(ref, Mapping):
        raise ValueError("citation must be a mapping")
    name = ref.get("path")
    lines = ref.get("lines")
    if not isinstance(name, str) or not is_safe_source_path(name):
        raise ValueError("citation must reference a safe tracked source blob path")
    resolved_tree = tree if tree is not None else git_source_tree(repository, revision)
    if name not in resolved_tree:
        raise ValueError("citation must reference a safe tracked source blob path")
    if (
        not isinstance(lines, list)
        or len(lines) != 2
        or any(type(n) is not int for n in lines)
    ):
        raise ValueError("citation lines must be [first, last] integers")
    line_cache = cache if cache is not None else {}
    if name not in line_cache:
        oid = resolved_tree[name]
        size = int(_git(repository, "cat-file", "-s", oid).decode("utf-8").strip())
        if size > _MAX_BLOB_BYTES:
            raise ValueError("cited source blob exceeds 1 MiB")
        content = _git(repository, "cat-file", "blob", oid)
        if b"\0" in content:
            raise ValueError("citations require UTF-8 text source blobs")
        try:
            line_cache[name] = content.decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise ValueError("citations require UTF-8 text source blobs") from exc
    if not (1 <= lines[0] <= lines[1] <= len(line_cache[name])):
        raise ValueError("citation line range outside source blob")
    return {
        "item": item_id,
        "path": name,
        "lines": list(lines),
        "blob": resolved_tree[name],
        "revision": revision,
    }


def validate_source_findings(
    repository: Path,
    revision: str,
    data: Mapping[str, Any],
    *,
    valid_control_ids: Collection[str] | None = None,
    valid_statement_parts: Mapping[str, Collection[str]] | None = None,
    excluded_roots: Collection[str] = (),
) -> dict[str, Any]:
    """Validate source review findings and return provenance plus review queues."""
    if not isinstance(data, Mapping) or data.get("schema_version") != 1:
        raise ValueError("source findings require schema_version 1")
    if data.get("repository_revision") != revision:
        raise ValueError(
            "source findings revision mismatch; use the exact pinned commit"
        )
    if data.get("method") not in METHODS:
        raise ValueError("source findings method must be manual or llm-assisted")
    _require_prose(data.get("author"), "author", 200)
    findings = data.get("findings")
    if not isinstance(findings, list) or len(findings) > 300:
        raise ValueError("findings must be a list of at most 300 records")

    tree = git_source_tree(repository, revision, excluded_roots=excluded_roots)
    cache: dict[str, list[str]] = {}
    provenance: list[dict[str, Any]] = []
    seen: set[str] = set()
    supported_ids: list[str] = []
    pending_review_ids: list[str] = []

    allowed_controls = (
        {canonical_control_id(cid) for cid in valid_control_ids}
        if valid_control_ids is not None
        else None
    )
    allowed_parts = (
        {
            canonical_control_id(cid): set(parts)
            for cid, parts in valid_statement_parts.items()
        }
        if valid_statement_parts is not None
        else None
    )

    for index, item in enumerate(findings):
        if not isinstance(item, Mapping):
            raise ValueError(f"findings[{index}] must be an object")
        key = item.get("id")
        if not isinstance(key, str) or not IDENTIFIER_RE.fullmatch(key) or key in seen:
            raise ValueError(
                f"findings[{index}].id must be unique, lowercase, 1-60 letters/digits/underscores/hyphens"
            )
        seen.add(key)
        section = item.get("section")
        status = item.get("status")
        if section not in SECTIONS or status not in STATUSES:
            raise ValueError(f"{key}: invalid section or status")
        _require_prose(item.get("text"), key)
        refs = item.get("evidence")
        if (
            not isinstance(refs, list)
            or len(refs) > 20
            or (not refs and status == "source-supported")
        ):
            raise ValueError(
                f"{key}: source-supported findings need citations (maximum 20)"
            )
        for ref in refs:
            provenance.append(
                verify_blob_citation(
                    repository, revision, ref, tree=tree, cache=cache, item_id=key
                )
            )
        suggested = item.get("suggested_field")
        if suggested is not None and suggested not in SUGGESTED_FIELDS:
            raise ValueError(
                f"{key}: suggested_field cannot set ownership, approval, baseline or inheritance"
            )
        if section == "control":
            raw_cid = item.get("control_id")
            if not isinstance(raw_cid, str) or not raw_cid.strip():
                raise ValueError(f"{key}: control_id is required for section 'control'")
            norm_cid = canonical_control_id(raw_cid)
            if allowed_controls is not None and norm_cid not in allowed_controls:
                raise ValueError(f"{key}: control_id must identify a catalog control")
            part_id = item.get("part_id")
            if part_id is not None:
                if not isinstance(part_id, str) or not part_id.strip():
                    raise ValueError(f"{key}: part_id must be a non-empty string")
                if allowed_parts is not None and part_id not in allowed_parts.get(
                    norm_cid, set()
                ):
                    raise ValueError(
                        f"{key}: part_id is not a statement part of {norm_cid}"
                    )
        elif item.get("control_id") is not None or item.get("part_id") is not None:
            raise ValueError(f"{key}: control references require section 'control'")

        if status == "source-supported":
            supported_ids.append(key)
        else:
            pending_review_ids.append(key)

    return {
        "repository_revision": revision,
        "provenance": provenance,
        "source_supported_ids": supported_ids,
        "pending_review_ids": pending_review_ids,
    }


def _proposal_fields(proposal: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {key: proposal.get(key) for key in TOP_FIELDS}
    for group, names in (("nodes", NODE_FIELDS), ("flows", FLOW_FIELDS)):
        for item in proposal[group]:
            for name in names:
                result[f"{group}/{item['id']}/{name}"] = item.get(name)
    return result


def _validate_proposal_field(proposal: Mapping[str, Any], key: str, value: Any) -> None:
    if value is None or value == "" or value == "unknown":
        return
    _require_label(value, key)
    field = key.split("/")[-1]
    if field == "boundary" and value not in {"inside", "outside"}:
        raise ValueError("boundary must be inside or outside")
    if field in {"from", "to"} and value not in {n["id"] for n in proposal["nodes"]}:
        raise ValueError("flow references an unknown node")
    if field == "date":
        datetime.date.fromisoformat(value)


def validate_topology_proposal(
    repository: Path,
    revision: str,
    proposal: Mapping[str, Any],
    *,
    answers: Mapping[str, Any] | None = None,
    excluded_roots: Collection[str] = (),
) -> dict[str, Any]:
    """Validate a source-cited topology proposal and list unresolved review items."""
    if not isinstance(proposal, Mapping) or proposal.get("schema_version") != 1:
        raise ValueError("proposal needs schema_version 1")
    prop_rev = proposal.get("repository_revision")
    if (
        prop_rev != revision
        or not isinstance(prop_rev, str)
        or not COMMIT_SHA_RE.fullmatch(prop_rev)
    ):
        raise ValueError(
            "proposal repository revision mismatch (exact commit required)"
        )

    tree = git_source_tree(repository, revision, excluded_roots=excluded_roots)
    cache: dict[str, list[str]] = {}
    provenance: list[dict[str, Any]] = []

    for group, limit in (("nodes", 40), ("flows", 100)):
        items = proposal.get(group)
        if not isinstance(items, list) or not (1 <= len(items) <= limit):
            raise ValueError(f"proposal needs 1..{limit} {group}")
        seen: set[str] = set()
        for index, item in enumerate(items):
            if (
                not isinstance(item, Mapping)
                or not isinstance(item.get("id"), str)
                or not IDENTIFIER_RE.fullmatch(item["id"])
            ):
                raise ValueError(
                    f"{group}[{index}].id: use 1-60 lowercase letters, digits, underscores or hyphens"
                )
            if item["id"] in seen:
                raise ValueError("duplicate node/flow ID")
            seen.add(item["id"])
            if item.get("status") not in STATUSES:
                raise ValueError(
                    "every node/flow needs source-supported or hypothesis status"
                )
            refs = item.get("evidence")
            if (
                not isinstance(refs, list)
                or len(refs) > 20
                or (not refs and item["status"] == "source-supported")
            ):
                raise ValueError("source-supported nodes/flows need evidence citations")
            for ref in refs:
                provenance.append(
                    verify_blob_citation(
                        repository,
                        revision,
                        ref,
                        tree=tree,
                        cache=cache,
                        item_id=f"{group}/{item['id']}",
                    )
                )
            if group == "nodes" and item.get("kind") not in (None, *NODE_KINDS):
                raise ValueError(
                    "optional node kind must be component, database, actor or queue"
                )

    values = _proposal_fields(proposal)
    for key, value in values.items():
        _validate_proposal_field(proposal, key, value)

    unknown = proposal.get("unknown_fields")
    if not isinstance(unknown, list) or any(
        not isinstance(k, str) or k not in values for k in unknown
    ):
        raise ValueError(
            "unknown_fields must list field keys such as nodes/api/boundary"
        )

    assumptions = proposal.get("assumptions")
    if not isinstance(assumptions, list) or len(assumptions) > 100:
        raise ValueError("assumptions must be a list (maximum 100)")
    for assumption in assumptions:
        _require_prose(assumption, "assumption", 4000)

    resolved_answers = answers or {}
    pending = [
        key
        for key, value in values.items()
        if value in (None, "", "unknown") or key in unknown
    ]
    pending += [
        f"{group}/{item['id']}/review"
        for group in ("nodes", "flows")
        for item in proposal[group]
        if item["status"] == "hypothesis"
    ]
    pending += [f"assumptions/{i}" for i in range(len(assumptions))]
    pending_unanswered = [key for key in pending if key not in resolved_answers]

    return {
        "repository_revision": revision,
        "provenance": provenance,
        "pending_clarifications": pending_unanswered,
        "ready_for_generation": len(pending_unanswered) == 0,
    }
