"""Synthetic tests for the prose-free OSCAL SSP to CycloneDX 1.6 projection."""

from __future__ import annotations

import json
import uuid

import pytest

from compliance.lib import cyclonedx_ssp as cdx

SERIAL_NAMESPACE = uuid.UUID("11111111-2222-3333-4444-555555555555")


def _ssp(name: str = "Synthetic System") -> dict:
    return {
        "system-security-plan": {
            "metadata": {
                "title": "Synthetic",
                "last-modified": "2026-01-01T00:00:00+00:00",
            },
            "system-characteristics": {"system-name": name},
            "system-implementation": {
                "components": [
                    {"uuid": "u-1", "title": "Synthetic Component", "type": "service"}
                ]
            },
            "control-implementation": {
                "implemented-requirements": [
                    {
                        "control-id": "ac-1",
                        "links": [
                            {
                                "rel": "evidence",
                                "href": "#11111111-1111-1111-1111-111111111111",
                            }
                        ],
                    },
                    {"control-id": "ac-2.1"},
                    {"control-id": "README"},
                ]
            },
        }
    }


def _typed() -> dict:
    return {
        "controls": [
            {
                "control_id": "ac-2.1",
                "source_ref": "#/system-security-plan/control-implementation/implemented-requirements/1",
                "evidence_links": [],
                "responses": [
                    {
                        "statement_id": None,
                        "provider": {
                            "id": "this-system",
                            "title": "This System",
                            "origination": "system-specific",
                            "component_uuid": "u-1",
                            "resolved": True,
                        },
                        "implementation_status": "implemented",
                        "origination": ["system-specific"],
                        "implementation": "",
                        "substantive": False,
                        "source_ref": "#/system-security-plan/control-implementation/implemented-requirements/1/by-components/0",
                    }
                ],
            },
            {
                "control_id": "ac-1",
                "source_ref": "#/system-security-plan/control-implementation/implemented-requirements/0",
                "evidence_links": [
                    {
                        "rel": "evidence",
                        "href": "#11111111-1111-1111-1111-111111111111",
                    }
                ],
                "responses": [
                    {
                        "statement_id": "ac-1_smt.a",
                        "provider": {
                            "id": "this-system",
                            "title": "This System",
                            "origination": "system-specific",
                            "component_uuid": "u-1",
                            "resolved": True,
                        },
                        "implementation_status": "planned",
                        "origination": ["system-specific"],
                        "implementation": "See https://example.gov or reviewer@example.gov",
                        "substantive": True,
                        "source_ref": "#/system-security-plan/control-implementation/implemented-requirements/0/statements/0/by-components/0",
                        "evidence_links": [
                            {
                                "rel": "evidence",
                                "href": "#11111111-1111-1111-1111-111111111111",
                            }
                        ],
                    }
                ],
            },
        ],
        "summary": {},
    }


def _bom(**overrides) -> dict:
    arguments = {
        "ssp_document": _ssp(),
        "typed_responses": _typed(),
        "ssp_sha256": "a" * 64,
        "property_namespace": "synthetic",
        "serial_namespace": SERIAL_NAMESPACE,
    }
    arguments.update(overrides)
    return cdx.build_bom(**arguments)


def test_projection_is_deterministic_and_prose_free() -> None:
    first = cdx.render(_bom())
    second = cdx.render(_bom())
    assert first == second
    assert cdx.forbidden_findings(first) == []
    assert "example.gov" not in first
    assert "reviewer@example.gov" not in first
    assert json.loads(first)["specVersion"] == "1.6"


def test_namespace_and_serial_namespace_are_caller_controlled() -> None:
    bom = _bom()
    assert bom["metadata"]["properties"][0] == {
        "name": "synthetic:source",
        "value": "assembled-oscal-ssp",
    }
    assert bom["metadata"]["properties"][2] == {
        "name": "synthetic:publication-ready",
        "value": "false",
    }
    other_serial = cdx.build_bom(
        _ssp(),
        _typed(),
        "a" * 64,
        property_namespace="synthetic",
        serial_namespace=uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"),
    )["serialNumber"]
    assert bom["serialNumber"] != other_serial
    assert _bom(ssp_sha256="b" * 64)["serialNumber"] != bom["serialNumber"]


def test_claims_resolve_to_services_and_requirement_map() -> None:
    bom = _bom()
    services = {service["bom-ref"] for service in bom["services"]}
    claims = {claim["bom-ref"]: claim for claim in bom["declarations"]["claims"]}
    assert {claim["target"] for claim in claims.values()} <= services
    mapped = {
        ref
        for entry in bom["declarations"]["attestations"][0]["map"]
        for ref in entry["claims"]
    }
    assert mapped == set(claims)
    assert (
        claims["claim-ac-1-0-this-system"]["predicate"]
        == "implementation-status:planned"
    )


def test_fidelity_and_evidence_fidelity() -> None:
    document = _ssp()
    bom = _bom()
    assert cdx.fidelity(document, bom) == {
        "source_controls": 2,
        "projected_controls": 2,
        "missing": [],
        "unexpected": [],
    }
    assert cdx.evidence_fidelity(document, bom) == {
        "source_evidence_links": 1,
        "projected_evidence_links": 1,
        "missing": [],
        "unexpected": [],
    }
    evidence = bom["declarations"]["evidence"][0]
    assert evidence["data"][0]["contents"]["url"].startswith("#11111111-")
    claims = {claim["bom-ref"]: claim for claim in bom["declarations"]["claims"]}
    assert claims["claim-ac-1-0-this-system"]["evidence"] == [evidence["bom-ref"]]
    assert "evidence" not in claims["claim-ac-2.1-0-this-system"]


def test_placeholder_system_name_is_refused() -> None:
    with pytest.raises(ValueError, match="system name"):
        _bom(ssp_document=_ssp("REPLACE_ME"))
    assert (
        _bom(ssp_document=_ssp("REPLACE_ME"), system_name="Approved Name")["metadata"][
            "component"
        ]["name"]
        == "Approved Name"
    )


def test_empty_property_namespace_is_refused() -> None:
    with pytest.raises(ValueError, match="property_namespace"):
        _bom(property_namespace=":")


def test_missing_timestamp_is_omitted() -> None:
    document = _ssp()
    del document["system-security-plan"]["metadata"]["last-modified"]
    assert "timestamp" not in _bom(ssp_document=document)["metadata"]


def test_forbidden_pattern_detection() -> None:
    assert cdx.forbidden_findings("see http://example.invalid") == ["URL"]
    assert cdx.forbidden_findings("mail reviewer@example.invalid") == ["email address"]
