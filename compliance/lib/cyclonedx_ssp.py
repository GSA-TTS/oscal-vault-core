"""Deterministic, prose-free CycloneDX 1.6 projection of an OSCAL SSP.

The assembled OSCAL SSP remains authoritative. This module creates a one-way
review/interchange view containing control identity, provider identity,
implementation status and source JSON pointers. It deliberately omits
implementation narratives, URLs, mailboxes and policy text.

Callers provide typed provider responses (for example, from their own OSCAL
adapter), a property namespace and a stable serial-number namespace. No
consumer-specific paths, system names or provider aliases are held here.

See ADR-041.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

DEFAULT_PROPERTY_NAMESPACE = "oscal-ssp"
DEFAULT_SERIAL_NAMESPACE = uuid.uuid5(
    uuid.NAMESPACE_URL, "urn:oscal-vault:cyclonedx-ssp:v1"
)
STANDARD_REF = "standard-nist-sp-800-53-rev5"
FORBIDDEN = (
    (re.compile(r"https?://", re.IGNORECASE), "URL"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "email address"),
)

__all__ = [
    "DEFAULT_PROPERTY_NAMESPACE",
    "DEFAULT_SERIAL_NAMESPACE",
    "FORBIDDEN",
    "STANDARD_REF",
    "build_bom",
    "evidence_fidelity",
    "fidelity",
    "forbidden_findings",
    "render",
]


def _ref(*parts: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", "-".join(parts).lower()).strip("-")


def _prop(namespace: str, name: str, value: Any) -> dict[str, str]:
    return {"name": f"{namespace}:{name}", "value": str(value)}


def _component_titles(ssp: dict[str, Any]) -> dict[str, str]:
    return {
        component["uuid"]: component.get("title", "Unnamed component")
        for component in ssp.get("system-implementation", {}).get("components", [])
    }


def _provider_services(
    typed: dict[str, Any], ssp: dict[str, Any], namespace: str
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Build one stable service per provider and return its ``bom-ref`` map."""
    titles = _component_titles(ssp)
    providers: dict[str, dict[str, Any]] = {}
    for control in typed.get("controls", []):
        for response in control.get("responses", []):
            provider = response["provider"]
            providers.setdefault(provider["id"], provider)

    services: list[dict[str, Any]] = []
    service_ref: dict[str, str] = {}
    for provider_id in sorted(providers):
        provider = providers[provider_id]
        ref = _ref("service", provider_id)
        service_ref[provider_id] = ref
        services.append(
            {
                "bom-ref": ref,
                "name": provider.get("title")
                or titles.get(provider["component_uuid"], provider_id),
                "properties": [
                    _prop(namespace, "provider-id", provider_id),
                    _prop(namespace, "origination", provider["origination"]),
                    _prop(
                        namespace,
                        "resolved",
                        str(provider["resolved"]).lower(),
                    ),
                ],
            }
        )
    return services, service_ref


def _evidence_ref(
    href: str,
    evidence_by_href: dict[str, str],
    evidence_items: list[dict[str, Any]],
) -> str:
    existing = evidence_by_href.get(href)
    if existing:
        return existing
    safe_url = "#" + href.lstrip("#")
    ref = _ref("evidence", href.lstrip("#"))
    evidence_by_href[href] = ref
    evidence_items.append(
        {
            "bom-ref": ref,
            "description": f"OSCAL evidence reference {safe_url}",
            "data": [{"name": safe_url, "contents": {"url": safe_url}}],
        }
    )
    return ref


def _claim_evidence(
    response: dict[str, Any],
    control: dict[str, Any],
    evidence_by_href: dict[str, str],
    evidence_items: list[dict[str, Any]],
) -> list[str]:
    references: list[str] = []
    links = response.get("evidence_links") or control.get("evidence_links", [])
    for link in links:
        href = str(link.get("href") or "")
        if not href:
            continue
        ref = _evidence_ref(href, evidence_by_href, evidence_items)
        if ref not in references:
            references.append(ref)
    return references


def _control_projection(
    control: dict[str, Any],
    service_ref: dict[str, str],
    namespace: str,
    evidence_by_href: dict[str, str],
    evidence_items: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    control_id = control["control_id"]
    requirement_ref = _ref("requirement", control_id)
    properties = [
        _prop(namespace, "source-ref", control["source_ref"]),
        {"name": "ctrl:id", "value": control_id.upper()},
    ]
    for link in control.get("evidence_links") or []:
        href = str(link.get("href") or "")
        if href:
            properties.append(_prop(namespace, "evidence-href", "#" + href.lstrip("#")))
    requirement = {
        "bom-ref": requirement_ref,
        "identifier": control_id,
        "title": control_id.upper(),
        "properties": properties,
    }

    claims: list[dict[str, Any]] = []
    claim_refs: list[str] = []
    for index, response in enumerate(control["responses"]):
        provider = response["provider"]
        claim_ref = _ref("claim", control_id, str(index), provider["id"])
        claim_refs.append(claim_ref)
        claim: dict[str, Any] = {
            "bom-ref": claim_ref,
            "predicate": f"implementation-status:{response['implementation_status']}",
            "externalReferences": [
                {
                    "type": "other",
                    "url": "#" + response["source_ref"].lstrip("#"),
                    "comment": "JSON pointer into the assembled OSCAL SSP",
                }
            ],
        }
        claim_evidence = _claim_evidence(
            response, control, evidence_by_href, evidence_items
        )
        if claim_evidence:
            claim["evidence"] = claim_evidence
        claim["target"] = service_ref[provider["id"]]
        claim["reasoning"] = (
            f"origination={response['origination'][0]}; "
            f"statement={response['statement_id'] or 'requirement'}; "
            f"has-narrative={str(response['substantive']).lower()}"
        )
        claims.append(claim)
    return requirement, claims, {"requirement": requirement_ref, "claims": claim_refs}


def _control_projections(
    typed: dict[str, Any], service_ref: dict[str, str], namespace: str
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    requirements: list[dict[str, Any]] = []
    claims: list[dict[str, Any]] = []
    attestations: list[dict[str, Any]] = []
    evidence_by_href: dict[str, str] = {}
    evidence_items: list[dict[str, Any]] = []
    controls = sorted(typed.get("controls", []), key=lambda item: item["control_id"])
    for control in controls:
        requirement, control_claims, attestation = _control_projection(
            control, service_ref, namespace, evidence_by_href, evidence_items
        )
        requirements.append(requirement)
        claims.extend(control_claims)
        attestations.append(attestation)
    return requirements, claims, attestations, evidence_items


def _declarations(
    claims: list[dict[str, Any]],
    attestations: list[dict[str, Any]],
    evidence_items: list[dict[str, Any]],
) -> dict[str, Any]:
    declarations: dict[str, Any] = {
        "claims": claims,
        "attestations": [
            {
                "summary": (
                    "Provider-reported implementation status from the assembled "
                    "OSCAL SSP; not an assessor conformance statement."
                ),
                "map": attestations,
            }
        ],
    }
    if evidence_items:
        declarations["evidence"] = evidence_items
    return declarations


def _metadata(
    ssp: dict[str, Any],
    ssp_sha256: str,
    system_name: str | None,
    namespace: str,
) -> dict[str, Any]:
    characteristics = ssp.get("system-characteristics", {})
    resolved_name = system_name or characteristics.get("system-name") or ""
    if not resolved_name or "REPLACE_ME" in resolved_name:
        raise ValueError(
            "the SSP has no usable system name; pass system_name instead of "
            "emitting a placeholder"
        )
    metadata: dict[str, Any] = {
        "timestamp": ssp["metadata"].get("last-modified"),
        "component": {
            "type": "application",
            "bom-ref": _ref("system", resolved_name),
            "name": resolved_name,
        },
        "properties": [
            _prop(namespace, "source", "assembled-oscal-ssp"),
            _prop(namespace, "source-sha256", ssp_sha256),
            _prop(namespace, "publication-ready", "false"),
            _prop(namespace, "direction", "one-way: OSCAL to CycloneDX"),
        ],
    }
    if metadata["timestamp"] is None:
        del metadata["timestamp"]
    return metadata


def build_bom(
    ssp_document: dict[str, Any],
    typed_responses: dict[str, Any],
    ssp_sha256: str,
    system_name: str | None = None,
    *,
    property_namespace: str = DEFAULT_PROPERTY_NAMESPACE,
    serial_namespace: uuid.UUID = DEFAULT_SERIAL_NAMESPACE,
) -> dict[str, Any]:
    """Return a deterministic, prose-free CycloneDX 1.6 BOM.

    ``typed_responses`` is the caller's provider-aware OSCAL projection. Each
    control must carry ``control_id``, ``source_ref`` and ``responses``; each
    response must carry ``provider``, ``implementation_status``, ``origination``,
    ``statement_id``, ``substantive`` and ``source_ref``. Keeping that projection
    outside core avoids imposing a consumer's provider-alias policy here.
    """
    ssp = ssp_document["system-security-plan"]
    namespace = property_namespace.strip().rstrip(":")
    if not namespace:
        raise ValueError("property_namespace must not be empty")
    services, service_ref = _provider_services(typed_responses, ssp, namespace)
    requirements, claims, attestations, evidence_items = _control_projections(
        typed_responses, service_ref, namespace
    )
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid5(serial_namespace, ssp_sha256)}",
        "version": 1,
        "metadata": _metadata(ssp, ssp_sha256, system_name, namespace),
        "services": services,
        "controls": requirements,
        "declarations": _declarations(claims, attestations, evidence_items),
        "definitions": {
            "standards": [
                {
                    "bom-ref": STANDARD_REF,
                    "name": "NIST SP 800-53",
                    "version": "Rev 5",
                    "requirements": requirements,
                }
            ]
        },
    }


def forbidden_findings(text: str) -> list[str]:
    """Return labels for URL or email text that must not leave the boundary."""
    return [label for pattern, label in FORBIDDEN if pattern.search(text)]


def fidelity(document: dict[str, Any], bom: dict[str, Any]) -> dict[str, Any]:
    """Compare source and projected control identities, excluding pseudo-controls."""
    ssp = document["system-security-plan"]
    source = {
        requirement["control-id"]
        for requirement in ssp["control-implementation"]["implemented-requirements"]
        if requirement["control-id"].upper() not in {"README", "ARTIFACTS"}
    }
    projected = {
        requirement["identifier"]
        for requirement in bom["definitions"]["standards"][0]["requirements"]
    }
    return {
        "source_controls": len(source),
        "projected_controls": len(projected),
        "missing": sorted(source - projected),
        "unexpected": sorted(projected - source),
    }


def _source_evidence_hrefs(ssp: dict[str, Any]) -> set[str]:
    hrefs: set[str] = set()
    requirements = ssp["control-implementation"]["implemented-requirements"]
    for requirement in requirements:
        if requirement["control-id"].upper() in {"README", "ARTIFACTS"}:
            continue
        blocks = [requirement, *requirement.get("by-components", [])]
        for statement in requirement.get("statements", []):
            blocks.extend([statement, *statement.get("by-components", [])])
        for block in blocks:
            for link in block.get("links", []):
                if link.get("rel") == "evidence" and link.get("href"):
                    hrefs.add("#" + str(link["href"]).lstrip("#"))
    return hrefs


def evidence_fidelity(document: dict[str, Any], bom: dict[str, Any]) -> dict[str, Any]:
    """Compare source OSCAL evidence links with projected BOM evidence references."""
    ssp = document["system-security-plan"]
    source_hrefs = _source_evidence_hrefs(ssp)
    projected_hrefs = {
        data["contents"]["url"]
        for item in bom.get("declarations", {}).get("evidence", [])
        for data in item.get("data", [])
        if data.get("contents", {}).get("url")
    }
    return {
        "source_evidence_links": len(source_hrefs),
        "projected_evidence_links": len(projected_hrefs),
        "missing": sorted(source_hrefs - projected_hrefs),
        "unexpected": sorted(projected_hrefs - source_hrefs),
    }


def render(bom: dict[str, Any]) -> str:
    """Render stable JSON for hash comparisons and golden tests."""
    return json.dumps(bom, indent=2, sort_keys=True) + "\n"
