"""Read-only evidence integrity, freshness, and claim-scope verification.

Evaluates claim and evidence manifests into four explicit statuses:
``PASS``, ``FAIL``, ``BLOCKED``, and ``NOT_ASSESSED``, with three-state exit
semantics (``0`` PASS, ``1`` FAIL, ``2`` BLOCKED / NOT_ASSESSED).

Enforces that offline or source-review artifacts cannot satisfy live-test or
provider-attestation claims, verifies SHA-256 digests and observation/expiry
chronology, and confines all artifact paths to the declared evidence root.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from compliance.lib.control_identity import canonical_control_id

STATUSES = frozenset({"PASS", "FAIL", "BLOCKED", "NOT_ASSESSED"})
EVIDENCE_KINDS = frozenset(
    {"source-review", "offline-test", "live-test", "provider-attestation"}
)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CONTROL_ID_RE = re.compile(r"^[A-Za-z]{2}-\d+(?:\(\d+\)|\.\d+)?$")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def loads_strict_json(text: str) -> Any:
    """Parse JSON while rejecting duplicate object keys and non-finite numbers."""

    def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def _invalid_constant(value: str) -> Any:
        raise ValueError(f"non-finite JSON number: {value}")

    return json.loads(
        text,
        object_pairs_hook=_unique_pairs,
        parse_constant=_invalid_constant,
    )


def read_strict_json(path: Path) -> Any:
    return loads_strict_json(Path(path).read_text(encoding="utf-8"))


def confined_artifact_path(root: Path, relative: str) -> Path:
    """Resolve ``relative`` inside ``root``, rejecting traversal or symlink escape."""
    if (
        not isinstance(relative, str)
        or not relative.strip()
        or Path(relative).is_absolute()
    ):
        raise ValueError("expected a nonempty root-relative artifact path")
    root_resolved = Path(root).resolve()
    candidate = (root_resolved / relative).resolve()
    if not candidate.is_relative_to(root_resolved):
        raise ValueError("artifact escapes its evidence root")
    return candidate


def _parse_utc_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("evidence timestamps require an explicit timezone")
    return parsed


def _require_nonempty_strings(record: Mapping[str, Any], fields: Sequence[str]) -> None:
    for field in fields:
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"required nonempty string field: {field}")


def verify_evidence_item(
    item: Mapping[str, Any],
    root: Path,
    *,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Verify one evidence item against ``root`` at ``now``."""
    if not isinstance(item, Mapping):
        raise ValueError("evidence item must be a mapping")
    _require_nonempty_strings(
        item,
        (
            "id",
            "kind",
            "environment",
            "source_revision",
            "observed_at",
            "expires_at",
            "artifact",
            "sha256",
            "method",
            "observation",
            "result",
        ),
    )
    if item["kind"] not in EVIDENCE_KINDS or item["result"] not in STATUSES:
        raise ValueError("unsupported evidence kind or result")
    if not _SHA256_RE.fullmatch(item["sha256"]):
        raise ValueError("invalid evidence SHA-256")
    reference_now = now or datetime.now(timezone.utc)
    observed = _parse_utc_timestamp(item["observed_at"])
    expires = _parse_utc_timestamp(item["expires_at"])
    if observed > reference_now or expires <= observed:
        return "FAIL", "Invalid observation/expiry chronology"
    if expires <= reference_now:
        return "BLOCKED", "Evidence expired"
    path = confined_artifact_path(root, item["artifact"])
    if not path.is_file():
        return "BLOCKED", "Evidence artifact missing"
    if sha256_hex(path.read_bytes()) != item["sha256"]:
        return "FAIL", "Evidence artifact hash mismatch"
    return (
        item["result"],
        f"Artifact integrity/freshness checked; recorded result: {item['result']}",
    )


def status_exit_code(checks: Sequence[Mapping[str, Any]]) -> int:
    """Return 0 if all PASS, 1 if any FAIL, or 2 if BLOCKED/NOT_ASSESSED."""
    statuses = {check["status"] for check in checks}
    if "FAIL" in statuses:
        return 1
    if statuses & {"BLOCKED", "NOT_ASSESSED"}:
        return 2
    return 0


def verify_claim_manifest(
    manifest: Mapping[str, Any],
    root: Path,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify all claims and evidence in ``manifest`` against ``root``."""
    reference_now = now or datetime.now(timezone.utc)
    if not isinstance(manifest, Mapping) or manifest.get("schema_version") != 1:
        raise ValueError("unsupported claim manifest version")
    claims = manifest.get("claims")
    evidence = manifest.get("evidence")
    if not isinstance(claims, list) or not claims or not isinstance(evidence, list):
        raise ValueError("nonempty claims list and evidence list required")

    by_id: dict[str, Mapping[str, Any]] = {}
    checked: dict[str, tuple[str, str]] = {}
    for item in evidence:
        if not isinstance(item, Mapping) or not isinstance(item.get("id"), str):
            raise ValueError("evidence item requires string id")
        eid = item["id"]
        if eid in by_id:
            raise ValueError(f"duplicate evidence ID: {eid}")
        by_id[eid] = item
        checked[eid] = verify_evidence_item(item, root, now=reference_now)

    checks: list[dict[str, Any]] = []
    seen_claims: set[str] = set()
    for claim in claims:
        if not isinstance(claim, Mapping):
            raise ValueError("claim must be a mapping")
        _require_nonempty_strings(
            claim,
            ("id", "statement", "environment", "source_revision", "required_kind"),
        )
        cid = claim["id"]
        if cid in seen_claims or claim["required_kind"] not in EVIDENCE_KINDS:
            raise ValueError("duplicate claim ID or unsupported evidence requirement")
        seen_claims.add(cid)
        controls = claim.get("controls")
        if not isinstance(controls, list) or not controls:
            raise ValueError("claim needs control mappings")
        normalized_controls: list[str] = []
        for ctrl in controls:
            if not isinstance(ctrl, str) or not _CONTROL_ID_RE.fullmatch(ctrl.strip()):
                raise ValueError(f"invalid control mapping: {ctrl!r}")
            normalized_controls.append(canonical_control_id(ctrl))

        ids = claim.get("evidence_ids")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError("evidence_ids must be a list of strings")

        outcomes: list[tuple[str, str]] = []
        for eid in ids:
            item = by_id.get(eid)
            if item is None:
                outcomes.append(("BLOCKED", "Referenced evidence missing"))
            elif any(
                item[field] != claim[field]
                for field in ("environment", "source_revision")
            ):
                outcomes.append(("BLOCKED", "Evidence environment or revision differs"))
            elif item["kind"] != claim["required_kind"]:
                outcomes.append(
                    ("BLOCKED", "Evidence kind does not establish requested scope")
                )
            else:
                outcomes.append(checked[eid])
        if not outcomes:
            outcomes = [("NOT_ASSESSED", "No evidence supplied")]

        status = next(
            level
            for level in ("FAIL", "BLOCKED", "NOT_ASSESSED", "PASS")
            if any(outcome[0] == level for outcome in outcomes)
        )
        checks.append(
            {
                "check": cid,
                "controls": normalized_controls,
                "status": status,
                "observation": "; ".join(dict.fromkeys(o[1] for o in outcomes)),
            }
        )

    counts = {s: sum(c["status"] == s for c in checks) for s in sorted(STATUSES)}
    return {
        "checked_at": reference_now.isoformat().replace("+00:00", "Z"),
        "counts": counts,
        "exit_code": status_exit_code(checks),
        "checks": checks,
    }
