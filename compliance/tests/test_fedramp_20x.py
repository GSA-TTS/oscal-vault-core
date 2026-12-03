"""Tests for the FedRAMP 20x Class A package builder, using small synthetic inputs only."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from compliance.lib import fedramp_20x as f

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "compliance" / "scripts" / "build_fedramp_20x.py"
AS_OF = "2026-12-03"
LONG = "Decision: the control is implemented by the platform, evidenced by the linked CI run."


def rules_all_addressed() -> dict:
    rules = {}
    for rid, (level, _title) in f.CATALOG.items():
        if level in f.MANDATORY_FORCES:
            rules[rid] = {
                "status": "addressed",
                "summary": LONG,
                "artifacts": ["ART-1"],
            }
        else:
            rules[rid] = {"status": "not_addressed"}
    for rid in sorted(f.OPTIONAL_KSIS)[: f.OPTIONAL_KSI_REQUIRED]:
        rules[rid] = {
            "status": "addressed",
            "summary": LONG,
            "artifacts": ["ART-1"],
        }
    return rules


def package() -> dict:
    return {
        "schema_version": 1,
        "as_of": AS_OF,
        "system": {"slug": "demo"},
        "service": {
            "fedramp_package_id": "FR0000000001",
            "provider_name": "Demo Provider",
            "service_name": "Demo Service",
            "service_acronym": "DS",
            "service_description": "A synthetic service used only in tests.",
            "website": "https://example.invalid/",
            "logo_url": "https://example.invalid/logo.png",
            "service_models": ["SaaS"],
            "deployment_model": "Public Cloud",
            "business_categories": ["Analytics"],
            "trust_center": {
                "repository_type": ["Trust Center"],
                "url": "https://example.invalid/trust",
                "repository_description": "Public trust center.",
                "authentication_required": False,
            },
            "next_ongoing_certification_report_date": "2027-02-01",
            "contacts": [
                {"contact_type": "Security", "contact_name": "Security role"},
                {"contact_type": "Sales", "contact_name": "Sales role"},
            ],
            "assessor": {"name": "Synthetic Assessor", "assessor_id": "123456"},
        },
        "alternative_framework": {
            "name": "SOC 2 Type II",
            "completed_on": "2026-06-30",
            "materials": {
                "complete_report": "Report title",
                "audit_engagement_documentation": "Engagement letter",
                "upcoming_report_schedule": "Schedule",
            },
        },
        "package_validated_on": "2026-12-01",
        "marketplace_listed": True,
        "rules": rules_all_addressed(),
    }


def ids(findings: list[dict]) -> set[str]:
    return {x["code"] for x in findings}


def test_ready_package_uses_current_profile_catalog() -> None:
    result = f.assess(package())
    assert result["attestation"]["readiness"] == "READY_TO_APPLY"
    assert result["summary"]["blockers"] == 0
    assert (
        result["summary"]["rules_addressed"]
        == sum(1 for lvl, _ in f.CATALOG.values() if lvl in f.MANDATORY_FORCES)
        + f.OPTIONAL_KSI_REQUIRED
    )


def test_current_profile_catalog_is_pinned_and_complete() -> None:
    assert f.RULES_BASELINE == "CR26.v33"
    assert len(f.CATALOG) == 117
    assert f.REQUIRED_KSIS == {"KSI-CMT-LMC", "KSI-CNA-RNT", "KSI-SVC-SIN"}
    assert len(f.OPTIONAL_KSIS) == 43


def test_attestation_fields_are_never_filled() -> None:
    att = f.assess(package())["attestation"]
    assert att["decision"] is None and att["signature"] is None and att["date"] is None
    assert att["provider_name"] is None


def test_missing_must_rule_is_a_blocker_and_should_is_advisory() -> None:
    data = package()
    data["rules"]["FRC-CSO-PKG"] = {"status": "not_addressed"}
    data["rules"]["VDR-TFR-PCD"] = {"status": "not_addressed"}
    result = f.assess(data)
    blockers = {x["rule"] for x in result["findings"] if x["severity"] == "blocker"}
    advisories = {x["rule"] for x in result["findings"] if x["severity"] == "advisory"}
    assert "FRC-CSO-PKG" in blockers
    assert "VDR-TFR-PCD" in advisories
    assert result["attestation"]["readiness"] == "NOT_READY"


def test_must_rule_marked_not_applicable_is_rejected() -> None:
    data = package()
    data["rules"]["FRC-CSO-PKG"]["status"] = "not_applicable"
    assert "C20-NA" in ids(f.assess(data)["findings"])


def test_class_a_requires_five_optional_key_security_indicators() -> None:
    data = package()
    for rid in f.OPTIONAL_KSIS:
        data["rules"][rid] = {"status": "not_addressed"}
    assert "C20-KSI" in ids(f.assess(data)["findings"])


def test_summary_too_short_or_no_artifacts_is_a_blocker() -> None:
    data = package()
    data["rules"]["KSI-SVC-SIN"] = {
        "status": "addressed",
        "summary": "see SOC 2",
        "artifacts": [],
    }
    found = ids(f.assess(data)["findings"])
    assert {"C20-SUM", "C20-ART"} <= found


def test_unknown_rule_id_is_rejected() -> None:
    data = package()
    data["rules"]["FRC-XXX-XXX"] = {
        "status": "addressed",
        "summary": LONG,
        "artifacts": ["x"],
    }
    assert "C20-RUL" in ids(f.assess(data)["findings"])


def test_alternative_framework_window_and_materials() -> None:
    data = package()
    data["alternative_framework"]["completed_on"] = "2025-11-30"
    del data["alternative_framework"]["materials"]["complete_report"]
    found = ids(f.assess(data)["findings"])
    assert {"C20-ASF", "C20-EAM"} <= found


def test_package_verification_must_be_within_seven_days() -> None:
    data = package()
    data["package_validated_on"] = "2026-11-20"
    assert "C20-FCP" in ids(f.assess(data)["findings"])


def test_marketplace_listing_and_report_date_are_checked() -> None:
    data = package()
    data["marketplace_listed"] = False
    data["service"]["next_ongoing_certification_report_date"] = "2026-01-01"
    found = ids(f.assess(data)["findings"])
    assert {"C20-MKT", "C20-NRD"} <= found


def test_rev5_framework_needs_ready_materials() -> None:
    data = package()
    data["alternative_framework"] = {
        "name": "FedRAMP Rev5",
        "completed_on": "2026-06-30",
        "materials": {"readiness_assessment_report": "RAR"},
    }
    found = [x for x in f.assess(data)["findings"] if x["code"] == "C20-EAM"]
    assert [x["message"].split("'")[1] for x in found] == ["security_assessment_plan"]


def test_months_before_clamps_day_of_month() -> None:
    assert f._months_before(f.date(2026, 3, 31), 1) == f.date(2026, 2, 28)
    assert f._months_before(f.date(2026, 12, 3), 12) == f.date(2025, 12, 3)


def test_input_schema_rejects_unknown_keys_and_single_contact() -> None:
    data = package()
    data["unexpected"] = True
    data["service"]["contacts"] = data["service"]["contacts"][:1]
    errors = f.input_errors(data)
    assert any("unexpected" in e for e in errors)
    assert any("contacts" in e for e in errors)
    with pytest.raises(f.FedRamp20xError):
        f.assess(data)


def test_overview_matches_fedramp_schema() -> None:
    result = f.assess(package())
    overview = result["overview"]
    assert overview["serviceIdentification"]["certificationType"] == "20x"
    assert overview["serviceIdentification"]["certificationClass"] == "A"
    assert f.overview_errors(overview) == []


def test_overview_schema_rejects_bad_contact_phone() -> None:
    overview = f.build_overview(package())
    overview["contactInformation"][0]["contactPhone"] = "not a phone"
    assert f.overview_errors(overview)


def test_render_is_deterministic_and_markdown_has_no_redaction_hits() -> None:
    from compliance.lib.gsa_assessment_report import redaction_hits

    first = f.assess(package())
    second = f.assess(package())
    assert f.render_json(first) == f.render_json(second)
    md = f.render_markdown(first)
    assert "Unsigned template" in md
    assert redaction_hits(md) == []


def test_cli_builds_checks_and_gates_readiness(tmp_path: Path) -> None:
    inp = tmp_path / "input.json"
    inp.write_text(json.dumps(package()), encoding="utf-8")
    args = ["--package-input", str(inp), "--workspace", str(tmp_path)]

    def run(*extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(BUILD), *args, *extra],
            capture_output=True,
            text=True,
            cwd=tmp_path,
        )

    assert run().returncode == 0
    out = tmp_path / "build" / "fedramp-20x"
    assert (out / "demo-20x-class-a-overview.json").exists()
    assert run("--check").returncode == 0
    md = out / "demo-20x-class-a-readiness.md"
    md.write_text(md.read_text(encoding="utf-8") + "x", encoding="utf-8")
    drift = run("--check")
    assert drift.returncode == 1 and "stale" in drift.stderr

    data = package()
    data["rules"]["FRC-CSO-PKG"] = {"status": "not_addressed"}
    inp.write_text(json.dumps(data), encoding="utf-8")
    assert run().returncode == 0
    assert run("--strict").returncode == 1
    assert run("--package-input", str(tmp_path / "absent.json")).returncode == 2
