"""Map OSCAL component-definition references to selected controls without auto-claiming inheritance.

Evaluates provider and organization component definitions (such as ``cloud_gov``,
``cg-egress-proxy``, ``gsa_common_controls``, and ``org-dependency-management``)
against explicit system declarations while keeping provider assertions, prerequisite
caveats (e.g., cloud.gov Pages vs. PaaS, egress proxy ASG enforcement, GitHub Actions
SHA pinning), and unresolved customer responsibilities distinct.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from compliance.lib.control_identity import canonical_control_id
from compliance.lib.evidence_claims import read_strict_json

BINARY_CHOICES = frozenset({"yes", "no", "unknown"})
HOSTING_CHOICES = frozenset({"cloud-gov-paas", "cloud-gov-pages", "other", "unknown"})
INHERITANCE_QUESTIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "hosting_service",
        "question": "Hosting service (cloud-gov-paas, cloud-gov-pages, other, unknown)?",
        "choices": ("cloud-gov-paas", "cloud-gov-pages", "other", "unknown"),
    },
    {
        "id": "egress_proxy",
        "question": "Do you actually deploy cg-egress-proxy and restrict direct outbound access? (yes/no/unknown)",
        "choices": ("no", "unknown", "yes"),
    },
    {
        "id": "gsa_common_controls",
        "question": "Does your system fall within the supplied GSA common-control catalog scope? (yes/no/unknown)",
        "choices": ("no", "unknown", "yes"),
    },
    {
        "id": "org_dependency_management",
        "question": "Is this repository enrolled in the organization dependency-management service? (yes/no/unknown)",
        "choices": ("no", "unknown", "yes"),
    },
    {
        "id": "sha_pinning",
        "question": "Are external GitHub Actions pinned to verified full commit SHAs (not moving tags), with reviewed updates? (yes/no/unknown)",
        "choices": ("no", "unknown", "yes"),
    },
)


@dataclass(frozen=True)
class ComponentReference:
    """A hash-verified OSCAL component-definition source."""

    provider_id: str
    title: str
    version: str
    last_modified: str
    sha256: str
    component_definition: Mapping[str, Any]


def default_inheritance_answers() -> dict[str, str]:
    return {q["id"]: "unknown" for q in INHERITANCE_QUESTIONS}


def normalize_inheritance_answers(
    supplied: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Validate and normalize inheritance answers, defaulting omitted keys to ``unknown``."""
    defaults = default_inheritance_answers()
    if supplied is None:
        return defaults
    if not isinstance(supplied, Mapping) or set(supplied) - set(defaults):
        raise ValueError("invalid inheritance answer fields")
    merged = {**defaults, **supplied}
    for question in INHERITANCE_QUESTIONS:
        qid = question["id"]
        if merged[qid] not in question["choices"]:
            raise ValueError(f"invalid inheritance answer: {qid}")
    return merged


def candidate_provider_selections(
    answers: Mapping[str, Any] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(normalized_answers, {provider_id: yes|no|unknown})``."""
    values = normalize_inheritance_answers(answers)
    hosting = values["hosting_service"]
    cloud_gov_decl = (
        "yes"
        if hosting in {"cloud-gov-paas", "cloud-gov-pages"}
        else ("no" if hosting == "other" else "unknown")
    )
    selections = {
        "cloud_gov": cloud_gov_decl,
        "cg-egress-proxy": values["egress_proxy"],
        "gsa_common_controls": values["gsa_common_controls"],
        "org-dependency-management": values["org_dependency_management"],
    }
    return values, selections


def load_component_reference(
    provider_id: str,
    path: Path,
    *,
    expected_sha256: str | None = None,
) -> ComponentReference:
    """Load an OSCAL ``component-definition`` JSON file and verify its SHA-256."""
    raw = Path(path).read_bytes()
    actual_sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and actual_sha != expected_sha256:
        raise ValueError(f"component reference hash mismatch: {provider_id}")
    payload = read_strict_json(Path(path))
    comp_def = payload.get("component-definition", payload)
    meta = comp_def.get("metadata", {})
    return ComponentReference(
        provider_id=provider_id,
        title=str(meta.get("title", provider_id)),
        version=str(meta.get("version", "unknown")),
        last_modified=str(meta.get("last-modified", "unknown")),
        sha256=actual_sha,
        component_definition=comp_def,
    )


def _prop_values(holder: Mapping[str, Any], name: str) -> list[str]:
    return [
        str(prop["value"])
        for prop in holder.get("props", [])
        if isinstance(prop, Mapping) and prop.get("name") == name and "value" in prop
    ]


def _component_rules(component: Mapping[str, Any]) -> dict[str, str]:
    props = [p for p in component.get("props", []) if isinstance(p, Mapping)]
    identifiers = {
        p.get("remarks"): str(p["value"])
        for p in props
        if p.get("name") == "Rule_Id" and "value" in p
    }
    return {
        identifiers[p.get("remarks")]: str(p["value"])
        for p in props
        if p.get("name") == "Rule_Description"
        and p.get("remarks") in identifiers
        and "value" in p
    }


def build_candidate_inheritance_map(
    selected_controls: Collection[str],
    references: Mapping[str, ComponentReference],
    answers: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a candidate inheritance mapping without auto-completing system statuses."""
    canonical_selected = {canonical_control_id(cid) for cid in selected_controls}
    values, selections = candidate_provider_selections(answers)
    records: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    matched_controls: set[str] = set()

    for provider_id, declaration in selections.items():
        if declaration == "no" or provider_id not in references:
            continue
        ref = references[provider_id]
        caveats = [
            "Source assertions and historical versions; applicability and evidence require review."
        ]
        if (
            provider_id == "cloud_gov"
            and values["hosting_service"] == "cloud-gov-pages"
        ):
            caveats.append(
                "This definition describes cloud.gov PaaS, not a Pages-specific CRM. Pages inheritance is unresolved."
            )
        if provider_id == "cg-egress-proxy":
            caveats.append(
                "Installing a proxy alone does not demonstrate removal of direct outbound access or the required ASG configuration."
            )
        sources.append(
            {
                "id": provider_id,
                "title": ref.title,
                "version": ref.version,
                "last_modified": ref.last_modified,
                "sha256": ref.sha256,
                "user_declaration": declaration,
                "caveats": caveats,
            }
        )
        for component in ref.component_definition.get("components", []):
            rule_map = _component_rules(component)
            for impl in component.get("control-implementations", []):
                for req in impl.get("implemented-requirements", []):
                    raw_cid = str(req.get("control-id", ""))
                    if not raw_cid:
                        continue
                    norm_cid = canonical_control_id(raw_cid)
                    if norm_cid not in canonical_selected:
                        continue
                    matched_controls.add(norm_cid)
                    req_status = _prop_values(req, "implementation-status")
                    for stmt in (req, *req.get("statements", [])):
                        rule_ids = _prop_values(stmt, "Rule_Id")
                        records.append(
                            {
                                "provider_id": provider_id,
                                "component_uuid": str(component.get("uuid", "")),
                                "control_id": norm_cid,
                                "source_control_id": raw_cid,
                                "statement_id": stmt.get("statement-id"),
                                "provider_statement": str(stmt.get("description", "")),
                                "provider_asserted_status": _prop_values(
                                    stmt, "implementation-status"
                                ),
                                "provider_rule_ids": rule_ids,
                                "provider_rule_descriptions": {
                                    key: rule_map.get(
                                        key, "Rule description not supplied"
                                    )
                                    for key in rule_ids
                                },
                                "requirement_asserted_status": req_status,
                                "user_declaration": declaration,
                                "inheritance_decision": "UNRESOLVED",
                                "system_implementation_status": "UNFILLED",
                                "evidence_status": "NOT_ASSESSED",
                            }
                        )

    return {
        "schema_version": 1,
        "answers": values,
        "sources": sources,
        "mappings": records,
        "unmapped_selected_controls": sorted(canonical_selected - matched_controls),
        "sha_pinning": {
            "user_declaration": values["sha_pinning"],
            "classification": "implementation practice, not automatic common-control inheritance",
            "evidence_status": "NOT_ASSESSED",
        },
    }


def render_inheritance_report_markdown(report: Mapping[str, Any]) -> str:
    """Render a candidate inheritance report as reviewable Markdown."""
    rows = [
        "# Candidate inherited and shared responsibilities",
        (
            "These are imported reference assertions matched to the selected controls. "
            "A yes answer declares use, not verified inheritance. Unknown answers keep "
            "applicability open. No system status is completed automatically."
        ),
    ]
    for source in report.get("sources", []):
        rows += [
            f"## {source['title']}",
            (
                f"Version: `{source['version']}`; source date: `{source['last_modified']}`; "
                f"SHA-256: `{source['sha256']}`; user declaration: **{source['user_declaration']}**."
            ),
        ]
        rows += [f"- {caveat}" for caveat in source.get("caveats", [])]

    for record in report.get("mappings", []):
        stmt_label = record.get("statement_id") or "control-level"
        status_text = (
            ", ".join(record.get("provider_asserted_status", [])) or "not supplied"
        )
        rows += [
            f"### {record['control_id']} / {stmt_label} / {record['provider_id']}",
            f"Provider asserted status: {status_text}. **System inheritance: UNRESOLVED; evidence: NOT_ASSESSED.**",
            record.get("provider_statement")
            or "No control-level narrative; review the part mappings below.",
        ]
        rows += [
            f"- Source rule `{key}`: {value}"
            for key, value in record.get("provider_rule_descriptions", {}).items()
        ]
        rows.append(
            "Application owner action: confirm applicable service/scope and rule prerequisites; "
            "document remaining customer responsibilities, approved parameters and evidence in the control response."
        )

    sha_pin = report.get("answers", {}).get("sha_pinning", "unknown")
    rows += [
        "## SHA pinning and dependency practice",
        f"User declaration: {sha_pin}. No workflow execution or provider enrollment inferred.",
        (
            "Use a verified full 40-character commit SHA for third-party GitHub Actions, "
            "retain a version comment, and review automated updates. A moving tag such as "
            "`actions/checkout@v4` is not immutable pinning."
        ),
        (
            "A lockfile records dependencies; Renovate onboarding, org preset, SLA tracking "
            "and actions scanning are separate claims needing evidence. Pinning is associated "
            "with the dependency-management reference, not proof of eligibility for the GSA "
            "common-control catalog."
        ),
    ]
    content = "\n\n".join(rows)
    return (
        re.sub(r"\[([^\]]+)\]\((#[^)]+)\)", r"\1 (source reference: `\2`)", content)
        + "\n"
    )
