"""Tests for candidate component-definition inheritance and caveat mapping."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from compliance.lib.inheritance_candidates import (
    build_candidate_inheritance_map,
    load_component_reference,
    normalize_inheritance_answers,
    render_inheritance_report_markdown,
)


def _write_component_def(path: Path, title: str, control_id: str, rule_id: str) -> str:
    payload = {
        "component-definition": {
            "uuid": "11111111-2222-3333-4444-555555555555",
            "metadata": {
                "title": title,
                "version": "2026.1",
                "last-modified": "2026-11-01T00:00:00Z",
            },
            "components": [
                {
                    "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                    "type": "service",
                    "title": title,
                    "props": [
                        {
                            "name": "Rule_Id",
                            "value": rule_id,
                            "remarks": "r1",
                        },
                        {
                            "name": "Rule_Description",
                            "value": "Enforce TLS 1.3 and restrict egress.",
                            "remarks": "r1",
                        },
                    ],
                    "control-implementations": [
                        {
                            "uuid": "99999999-8888-7777-6666-555555555555",
                            "source": "profile.json",
                            "description": "Provider controls",
                            "implemented-requirements": [
                                {
                                    "uuid": "12345678-1234-1234-1234-123456789012",
                                    "control-id": control_id,
                                    "description": "See [policy](#ac-2) for provider responsibility.",
                                    "props": [
                                        {
                                            "name": "implementation-status",
                                            "value": "implemented",
                                        }
                                    ],
                                    "statements": [
                                        {
                                            "statement-id": f"{control_id}_smt.a",
                                            "uuid": "12345678-1234-1234-1234-123456789013",
                                            "description": "Part a provider narrative.",
                                            "props": [
                                                {
                                                    "name": "implementation-status",
                                                    "value": "shared",
                                                },
                                                {
                                                    "name": "Rule_Id",
                                                    "value": rule_id,
                                                },
                                            ],
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    }
    raw = json.dumps(payload, indent=2).encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_normalize_inheritance_answers_defaults_unknown_and_rejects_invalid():
    ans = normalize_inheritance_answers({"hosting_service": "cloud-gov-pages"})
    assert ans["hosting_service"] == "cloud-gov-pages"
    assert ans["egress_proxy"] == "unknown"
    assert ans["sha_pinning"] == "unknown"

    with pytest.raises(ValueError, match="invalid inheritance answer"):
        normalize_inheritance_answers({"hosting_service": "aws-eks"})


def test_build_candidate_inheritance_map_preserves_caveats_and_unresolved_status(
    tmp_path: Path,
):
    cg_path = tmp_path / "cloud_gov.json"
    cg_sha = _write_component_def(cg_path, "cloud.gov PaaS", "ac-2.1", "CG-RULE-1")
    proxy_path = tmp_path / "proxy.json"
    proxy_sha = _write_component_def(
        proxy_path, "cg-egress-proxy", "sc-7.5", "PROXY-RULE-1"
    )
    gsa_path = tmp_path / "gsa.json"
    gsa_sha = _write_component_def(gsa_path, "GSA Common", "pe-2", "GSA-RULE-1")

    refs = {
        "cloud_gov": load_component_reference(
            "cloud_gov", cg_path, expected_sha256=cg_sha
        ),
        "cg-egress-proxy": load_component_reference(
            "cg-egress-proxy", proxy_path, expected_sha256=proxy_sha
        ),
        "gsa_common_controls": load_component_reference(
            "gsa_common_controls", gsa_path, expected_sha256=gsa_sha
        ),
    }

    report = build_candidate_inheritance_map(
        selected_controls=("AC-02(01)", "SC-07(05)", "PE-02", "AU-02"),
        references=refs,
        answers={
            "hosting_service": "cloud-gov-pages",
            "egress_proxy": "unknown",
            "gsa_common_controls": "no",
            "sha_pinning": "yes",
        },
    )

    # gsa_common_controls was 'no', so PE-2 and AU-2 are unmapped
    assert report["unmapped_selected_controls"] == ["AU-2", "PE-2"]
    source_ids = [s["id"] for s in report["sources"]]
    assert source_ids == ["cloud_gov", "cg-egress-proxy"]

    # Pages caveat must appear on cloud_gov when hosting_service is cloud-gov-pages
    cg_source = report["sources"][0]
    assert any("Pages-specific CRM" in c for c in cg_source["caveats"])
    proxy_source = report["sources"][1]
    assert any("ASG configuration" in c for c in proxy_source["caveats"])

    # Every candidate mapping stays UNRESOLVED / UNFILLED / NOT_ASSESSED
    assert (
        len(report["mappings"]) == 4
    )  # requirement + statement for each of 2 providers
    for record in report["mappings"]:
        assert record["inheritance_decision"] == "UNRESOLVED"
        assert record["system_implementation_status"] == "UNFILLED"
        assert record["evidence_status"] == "NOT_ASSESSED"

    md = render_inheritance_report_markdown(report)
    assert "Pages-specific CRM" in md
    assert "System inheritance: UNRESOLVED; evidence: NOT_ASSESSED." in md
    assert "policy (source reference: `#ac-2`)" in md
    assert "CG-RULE-1" in md
