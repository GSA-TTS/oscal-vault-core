"""Read canonical control status from vault notes and OSCAL SSP documents.

Both readers fail closed: a missing or malformed input raises
``CanonicalInputError`` rather than yielding an empty projection. Control ids are
emitted in the strict, enhancement-preserving form from ``control_identity``.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml

from compliance.lib.control_identity import canonical_control_id
from compliance.lib.control_status_governance import (
    VALID_ORIGINATIONS,
    normalize_status,
)

_PART_RE = re.compile(
    r"(?:^|\n)###?\s+Part\s+([a-z0-9]+)\b(.*?)(?=\n###?\s+Part|\Z)",
    re.DOTALL | re.IGNORECASE,
)


class CanonicalInputError(Exception):
    """Raised when canonical inputs are missing, corrupted, or invalid."""


def file_sha256(path: Path) -> str:
    if not path.is_file():
        raise CanonicalInputError(f"File not found for checksum: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def directory_sha256(directory: Path) -> str:
    """Deterministic digest over relative paths and bytes of every file."""
    if not directory.is_dir():
        raise CanonicalInputError(f"Directory not found: {directory}")
    files = sorted(p for p in directory.rglob("*") if p.is_file())
    if not files:
        raise CanonicalInputError(f"Directory contains no files: {directory}")
    hasher = hashlib.sha256()
    for path in files:
        hasher.update(path.relative_to(directory).as_posix().encode("utf-8"))
        hasher.update(path.read_bytes())
    return hasher.hexdigest()


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def extract_vault_controls(vault_system_dir: Path) -> dict[str, dict[str, Any]]:
    """Parse ``Controls/*.md`` frontmatter and Part sections from a vault system."""
    controls_dir = vault_system_dir / "Controls"
    if not controls_dir.is_dir():
        raise CanonicalInputError(
            f"Vault directory missing Controls/: {vault_system_dir}"
        )
    notes = sorted(controls_dir.glob("*.md"))
    if not notes:
        raise CanonicalInputError(f"No control notes found in {controls_dir}")

    results: dict[str, dict[str, Any]] = {}
    for note in notes:
        text = note.read_text(encoding="utf-8")
        if not text.startswith("---"):
            continue
        parts = text.split("---", 2)
        if len(parts) < 3:
            continue
        try:
            frontmatter = yaml.safe_load(parts[1]) or {}
        except yaml.YAMLError as err:
            raise CanonicalInputError(
                f"Malformed frontmatter in {note}: {err}"
            ) from err

        control_id = canonical_control_id(
            str(frontmatter.get("control_id") or note.stem)
        )
        origination = [
            item
            for item in _as_list(frontmatter.get("origination"))
            if item in VALID_ORIGINATIONS
        ] or ["system-specific"]
        body = parts[2].strip()
        statements = [
            {"part": label.lower(), "implementation": content.strip()}
            for label, content in _PART_RE.findall(body)
        ]
        if not statements and body:
            statements = [{"part": None, "implementation": body}]

        results[control_id] = {
            "control_id": control_id,
            "title": frontmatter.get("title") or control_id,
            "implementation_status": normalize_status(
                str(frontmatter.get("implementation_status") or "planned")
            )
            or "planned",
            "origination": origination,
            "responsible_roles": _as_list(frontmatter.get("responsible_roles")),
            "parameters": frontmatter.get("parameters") or [],
            "parts": statements,
            "source_file": note.name,
        }
    return results


def extract_oscal_ssp_controls(oscal_ssp_path: Path) -> dict[str, dict[str, Any]]:
    """Parse implemented requirements from an OSCAL SSP JSON document."""
    if not oscal_ssp_path.is_file():
        raise CanonicalInputError(f"OSCAL SSP file does not exist: {oscal_ssp_path}")
    try:
        document = json.loads(oscal_ssp_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        raise CanonicalInputError(
            f"Failed to parse OSCAL SSP JSON at {oscal_ssp_path}: {err}"
        ) from err
    ssp = document.get("system-security-plan")
    if not isinstance(ssp, dict):
        raise CanonicalInputError(
            f"OSCAL document missing 'system-security-plan': {oscal_ssp_path}"
        )

    results: dict[str, dict[str, Any]] = {}
    for requirement in (ssp.get("control-implementation") or {}).get(
        "implemented-requirements", []
    ):
        raw_id = requirement.get("control-id")
        if not raw_id:
            continue
        status = None
        origination: list[str] = []
        for prop in requirement.get("props", []):
            if prop.get("name") == "implementation-status":
                status = prop.get("value")
            elif prop.get("name") == "control-origination":
                origination.append(prop.get("value"))
        if not status:
            by_components = requirement.get("by-components") or []
            if by_components and isinstance(by_components[0], dict):
                status = (by_components[0].get("implementation-status") or {}).get(
                    "state"
                )

        statements = []
        for statement in requirement.get("statements", []):
            statement_id = statement.get("statement-id") or ""
            part = None
            for marker in ("_smt.", "_stmt."):
                if marker in statement_id:
                    part = statement_id.split(marker)[-1]
            statements.append(
                {"part": part, "implementation": statement.get("remarks") or ""}
            )
        evidence = [
            link["text"]
            for link in requirement.get("links", [])
            if link.get("rel") == "evidence" and link.get("text")
        ]
        control_id = canonical_control_id(raw_id)
        results[control_id] = {
            "control_id": control_id,
            "implementation_status": normalize_status(str(status or "planned"))
            or "planned",
            "origination": origination or ["system-specific"],
            "statements": statements,
            "evidence_refs": evidence,
        }
    return results
