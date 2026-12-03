"""FedRAMP 20x Class A certification package builder.

Checks one system's Class A readiness against the FedRAMP Consolidated Rules for 2026
(FedRAMP Certification ruleset, FRC-CLA subset plus the general and application rules it depends
on) and emits the FRC-CSO-PKG overview as JSON validated against the vendored FedRAMP schema.

The engine never reads a system's own files. A small adapter in the system repository emits one
document that conforms to ``compliance/schemas/fedramp-20x/class-a-package-input-v1.json``.

Results are *proposed*. The engine reports blockers and advisories; it does not decide that a
rule is met, and the attestation block is an unsigned template (FRC-CSO-MRA) with every decision,
name, signature and date left null.
"""

from __future__ import annotations

import calendar
import json
from datetime import date
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = ROOT / "compliance/schemas/fedramp-20x"
INPUT_SCHEMA = SCHEMA_DIR / "class-a-package-input-v1.json"
OVERVIEW_SCHEMA = (
    SCHEMA_DIR / "fedramp-certification-package-overview-schema-2026-06-24.json"
)
COMMON_SCHEMA = SCHEMA_DIR / "fedramp-common-definitions-schema-2026-06-24.json"

MUST = "MUST"
MUST_NOT = "MUST NOT"
SHOULD = "SHOULD"
SHOULD_NOT = "SHOULD NOT"
MAY = "MAY"
MIN_SUMMARY_CHARS = 80
APPLICATION_WINDOW_DAYS = 7
ALT_FRAMEWORK_MONTHS = 12
DISCLAIMER = (
    "Informational readiness check for FedRAMP 20x Class A. Proposed results are not a "
    "FedRAMP determination and not a certification; the provider attests accountability "
    "for the package (FRC-CSO-MRA)."
)
RULES_PROFILE = (
    SCHEMA_DIR / "fedramp-providers-20x-class-a-rules-cr26-v33-2026-12-03.json"
)
RULES_BASELINE = "CR26.v33"
RULES_RELEASED = "2026-12-03"
RULES_PROFILE_SHA256 = (
    "e13a0a389274f6616732b6b84d929394b566b5ff6b957f972ad8cdd7627b9f7a"
)
REQUIRED_KSI_COUNT = 3
OPTIONAL_KSI_REQUIRED = 5


def _profile_rules(value: Any) -> list[tuple[str, str, str]]:
    """Extract Class A rules and indicators from FedRAMP's profile-specific export."""
    found: dict[str, tuple[str, str]] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                if (
                    isinstance(child, dict)
                    and isinstance(child.get("name"), str)
                    and isinstance(child.get("statement"), str)
                    and child.get("force") in {MUST, MUST_NOT, SHOULD, SHOULD_NOT, MAY}
                    and key.count("-") >= 2
                ):
                    found[key] = (child["force"], child["name"])
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return [(rule_id, *found[rule_id]) for rule_id in sorted(found)]


def _load_catalog() -> dict[str, tuple[str, str]]:
    """Load the pinned, profile-specific CR26 Class A rule catalog."""
    import hashlib

    text = RULES_PROFILE.read_bytes()
    digest = hashlib.sha256(text).hexdigest()
    if digest != RULES_PROFILE_SHA256:
        raise RuntimeError(
            f"FedRAMP Class A rules profile digest mismatch: expected "
            f"{RULES_PROFILE_SHA256}, got {digest}"
        )
    profile = json.loads(text)
    info = profile.get("info", {})
    if info.get("version") != "33" or info.get("last_updated") != RULES_RELEASED:
        raise RuntimeError("unexpected FedRAMP Class A rules profile version")
    catalog = {
        rule_id: (force, title) for rule_id, force, title in _profile_rules(profile)
    }
    if len(catalog) != 117:
        raise RuntimeError(
            f"unexpected FedRAMP Class A profile rule count: {len(catalog)}"
        )
    return catalog


# Profile-specific Class A rules and Key Security Indicators, derived from the pinned
# FedRAMP CR26.v33 export rather than a hand-maintained subset.
CATALOG = _load_catalog()
REQUIRED_KSIS = frozenset(
    rule_id
    for rule_id, (force, _) in CATALOG.items()
    if rule_id.startswith("KSI-") and force == MUST
)
OPTIONAL_KSIS = frozenset(
    rule_id
    for rule_id, (force, _) in CATALOG.items()
    if rule_id.startswith("KSI-") and force == MAY
)
MANDATORY_FORCES = frozenset({MUST, MUST_NOT})
RECOMMENDED_FORCES = frozenset({SHOULD, SHOULD_NOT})

# Materials FRC-CLA-EAM requires per alternative framework. FedRAMP Rev5 is covered by the
# FedRAMP Ready materials row, the only Rev5 path the rule names.
REQUIRED_MATERIALS: dict[str, tuple[str, ...]] = {
    "SOC 2 Type II": (
        "complete_report",
        "audit_engagement_documentation",
        "upcoming_report_schedule",
    ),
    "FedRAMP Rev5": ("readiness_assessment_report", "security_assessment_plan"),
    "GovRAMP": ("readiness_assessment_report", "security_assessment_plan"),
}

BLOCKER = "blocker"
ADVISORY = "advisory"


class FedRamp20xError(ValueError):
    """The input is malformed."""


def _registry() -> Registry:
    common = json.loads(COMMON_SCHEMA.read_text(encoding="utf-8"))
    return Registry().with_resource(
        common["$id"], Resource.from_contents(common, default_specification=DRAFT202012)
    )


def _validator(path: Path) -> Draft202012Validator:
    schema = json.loads(path.read_text(encoding="utf-8"))
    return Draft202012Validator(
        schema,
        registry=_registry(),
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def _errors(validator: Draft202012Validator, data: Any) -> list[str]:
    return [
        f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"
        for e in sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    ]


def input_errors(data: dict[str, Any]) -> list[str]:
    return _errors(_validator(INPUT_SCHEMA), data)


def validate_input(data: dict[str, Any]) -> None:
    errors = input_errors(data)
    if errors:
        raise FedRamp20xError(
            "invalid FedRAMP 20x package input:\n  " + "\n  ".join(errors)
        )


def _camel_repo(repo: dict[str, Any]) -> dict[str, Any]:
    out = {
        "repositoryType": repo["repository_type"],
        "url": repo["url"],
        "repositoryDescription": repo["repository_description"],
        "authenticationRequired": repo["authentication_required"],
    }
    if "access_request_instructions" in repo:
        out["accessRequestInstructions"] = repo["access_request_instructions"]
    return out


def _camel_contact(contact: dict[str, Any]) -> dict[str, Any]:
    keys = {
        "contact_type": "contactType",
        "contact_name": "contactName",
        "contact_email": "contactEmail",
        "contact_phone": "contactPhone",
    }
    return {keys[k]: v for k, v in contact.items() if k in keys}


def build_overview(data: dict[str, Any]) -> dict[str, Any]:
    """FRC-CSO-PKG overview document in the shape of the FedRAMP overview schema."""
    s = data["service"]
    ident: dict[str, Any] = {
        "fedRampPackageId": s["fedramp_package_id"],
        "providerName": s["provider_name"],
        "serviceName": s["service_name"],
        "serviceAcronym": s["service_acronym"],
        "serviceDescription": s["service_description"],
        "certificationType": "20x",
        "certificationPath": "Program",
        "certificationClass": "A",
        "website": s["website"],
        "logo": s["logo_url"],
    }
    if "uei_number" in s:
        ident["ueiNumber"] = s["uei_number"]
    props: dict[str, Any] = {
        "serviceType": s["service_models"],
        "deploymentModel": s["deployment_model"],
        "nextOngoingCertificationReportDate": s[
            "next_ongoing_certification_report_date"
        ],
    }
    if "business_categories" in s:
        props["businessCategory"] = s["business_categories"]
    if "trust_center" in s:
        props["trustCenter"] = _camel_repo(s["trust_center"])
    if "secure_configuration_guidance" in s:
        props["secureConfigurationGuidance"] = _camel_repo(
            s["secure_configuration_guidance"]
        )
    if "additional_repositories" in s:
        props["additionalRepositories"] = [
            _camel_repo(r) for r in s["additional_repositories"]
        ]
    overview: dict[str, Any] = {
        "serviceIdentification": ident,
        "serviceProperties": props,
        "contactInformation": [_camel_contact(c) for c in s["contacts"]],
    }
    if "assessor" in s:
        overview["assessor"] = {
            "name": s["assessor"]["name"],
            "assessorID": s["assessor"]["assessor_id"],
        }
    return overview


def overview_errors(overview: dict[str, Any]) -> list[str]:
    return _errors(_validator(OVERVIEW_SCHEMA), overview)


def _months_before(day: date, months: int) -> date:
    total = day.year * 12 + day.month - 1 - months
    year, month = divmod(total, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _finding(
    code: str, severity: str, rule: str | None, message: str
) -> dict[str, Any]:
    return {"code": code, "severity": severity, "rule": rule, "message": message}


def _rule_findings(data: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    blockers: list[dict] = []
    advisories: list[dict] = []
    rules = data["rules"]
    for rid in sorted(rules):
        if rid not in CATALOG:
            blockers.append(
                _finding("C20-RUL", BLOCKER, rid, f"{rid} is not a Class A rule")
            )
    for rid, (level, title) in CATALOG.items():
        resp = rules.get(rid)
        if resp is None or resp["status"] == "not_addressed":
            message = f"{rid} ({title}) is not addressed"
            if level in MANDATORY_FORCES:
                blockers.append(_finding("C20-MUST", BLOCKER, rid, message))
            elif level in RECOMMENDED_FORCES:
                advisories.append(_finding("C20-SHD", ADVISORY, rid, message))
            continue
        if level in MANDATORY_FORCES and resp["status"] == "not_applicable":
            blockers.append(
                _finding(
                    "C20-NA",
                    BLOCKER,
                    rid,
                    f"{rid} ({title}) is a {level} rule and cannot be marked not applicable",
                )
            )
            continue
        if level not in MANDATORY_FORCES or resp["status"] != "addressed":
            continue
        if len(resp.get("summary", "")) < MIN_SUMMARY_CHARS:
            blockers.append(
                _finding(
                    "C20-SUM",
                    BLOCKER,
                    rid,
                    f"{rid} summary is shorter than {MIN_SUMMARY_CHARS} characters; "
                    "reviewers need the decision, not a pointer",
                )
            )
        if not resp.get("artifacts"):
            blockers.append(
                _finding(
                    "C20-ART",
                    BLOCKER,
                    rid,
                    f"{rid} lists no artifacts or information mapping",
                )
            )
    selected_optional_ksis = sorted(
        rule_id
        for rule_id in OPTIONAL_KSIS
        if rules.get(rule_id, {}).get("status") == "addressed"
    )
    if len(selected_optional_ksis) < OPTIONAL_KSI_REQUIRED:
        blockers.append(
            _finding(
                "C20-KSI",
                BLOCKER,
                "FRC-CLA-KSI",
                f"Class A requires all {REQUIRED_KSI_COUNT} required Key Security Indicators "
                f"and {OPTIONAL_KSI_REQUIRED} optional indicators; only "
                f"{len(selected_optional_ksis)} optional indicators are addressed",
            )
        )
    return blockers, advisories


def _date_findings(data: dict[str, Any], as_of: date) -> list[dict]:
    out: list[dict] = []
    alt = data["alternative_framework"]
    done = date.fromisoformat(alt["completed_on"])
    earliest = _months_before(as_of, ALT_FRAMEWORK_MONTHS)
    if done > as_of or done < earliest:
        out.append(
            _finding(
                "C20-ASF",
                BLOCKER,
                "FRC-CLA-ASF",
                f"{alt['name']} completion {done.isoformat()} is outside the past "
                f"{ALT_FRAMEWORK_MONTHS} months of {as_of.isoformat()}",
            )
        )
    missing = [k for k in REQUIRED_MATERIALS[alt["name"]] if k not in alt["materials"]]
    for key in missing:
        out.append(
            _finding(
                "C20-EAM",
                BLOCKER,
                "FRC-CLA-EAM",
                f"{alt['name']} material '{key}' is not supplied",
            )
        )
    validated = date.fromisoformat(data["package_validated_on"])
    age = (as_of - validated).days
    if age < 0 or age > APPLICATION_WINDOW_DAYS:
        out.append(
            _finding(
                "C20-FCP",
                BLOCKER,
                "FRC-APP-FCP",
                f"package verified and validated on {validated.isoformat()} is more than "
                f"{APPLICATION_WINDOW_DAYS} days before {as_of.isoformat()}",
            )
        )
    if not data["marketplace_listed"]:
        out.append(
            _finding(
                "C20-MKT",
                BLOCKER,
                "FRC-APP-MLF",
                "the offering is not yet listed in the FedRAMP Marketplace",
            )
        )
    nrd = date.fromisoformat(data["service"]["next_ongoing_certification_report_date"])
    if nrd < as_of:
        out.append(
            _finding(
                "C20-NRD",
                BLOCKER,
                "CCM-OCR-NRD",
                f"next ongoing certification report date {nrd.isoformat()} is in the past",
            )
        )
    return out


def assess(data: dict[str, Any]) -> dict[str, Any]:
    validate_input(data)
    as_of = date.fromisoformat(data["as_of"])
    overview = build_overview(data)
    rule_blockers, rule_advisories = _rule_findings(data)
    blockers = (
        rule_blockers
        + _date_findings(data, as_of)
        + [
            _finding("C20-OVW", BLOCKER, "FRC-CSO-PKG", err)
            for err in overview_errors(overview)
        ]
    )
    advisories = rule_advisories
    rules = data["rules"]
    matrix = []
    for rid, (level, title) in CATALOG.items():
        resp = rules.get(rid, {})
        matrix.append(
            {
                "rule": rid,
                "level": level,
                "title": title,
                "status": resp.get("status", "missing"),
                "artifacts": len(resp.get("artifacts", [])),
            }
        )
    readiness = "NOT_READY" if blockers else "READY_TO_APPLY"
    return {
        "system": data["system"]["slug"],
        "as_of": as_of.isoformat(),
        "disclaimer": DISCLAIMER,
        "certification": {
            "type": "20x",
            "path": "Program",
            "class": "A",
        },
        "overview": overview,
        "rule_matrix": matrix,
        "findings": blockers + advisories,
        "summary": {
            "blockers": len(blockers),
            "advisories": len(advisories),
            "rules_addressed": sum(1 for m in matrix if m["status"] == "addressed"),
            "rules_in_catalog": len(CATALOG),
        },
        "attestation": {
            "readiness": readiness,
            "decision": None,
            "provider_name": None,
            "signature": None,
            "date": None,
        },
    }


def render_json(assessment: dict[str, Any]) -> str:
    """Overview JSON is FedRAMP-bound: it keeps the URLs and contacts FRC-CSO-PKG requires."""
    return json.dumps(assessment["overview"], indent=2, ensure_ascii=False) + "\n"


def _cell(text: Any) -> str:
    return " ".join(str(text if text is not None else "").split()).replace("|", "\\|")


def render_markdown(assessment: dict[str, Any]) -> str:
    s, att = assessment["summary"], assessment["attestation"]
    out = [
        "# FedRAMP 20x Class A Certification Readiness",
        "",
        f"> {assessment['disclaimer']}",
        "",
        f"- System: `{assessment['system']}`",
        f"- Assessed as of: {assessment['as_of']}",
        "- Certification: 20x, Program path, Class A",
        f"- Rules addressed: {s['rules_addressed']} of {s['rules_in_catalog']} in catalog",
        "",
        "## 1. Readiness",
        "",
        f"**Readiness:** `{att['readiness']}` ({s['blockers']} blockers, {s['advisories']} advisories)",
        "",
    ]
    if assessment["findings"]:
        out += [
            "| Severity | Code | Rule | Finding |",
            "| --- | --- | --- | --- |",
        ]
        out += [
            f"| {_cell(f['severity'])} | {f['code']} | {_cell(f['rule'] or '')} | {_cell(f['message'])} |"
            for f in assessment["findings"]
        ]
    else:
        out.append("No findings.")
    out += [
        "",
        "## 2. Rule matrix",
        "",
        "| Rule | Level | Title | Status | Artifacts |",
        "| --- | --- | --- | --- | ---: |",
    ]
    out += [
        f"| {m['rule']} | {m['level']} | {_cell(m['title'])} | {m['status']} | {m['artifacts']} |"
        for m in assessment["rule_matrix"]
    ]
    out += [
        "",
        "## 3. Attestation",
        "",
        "Unsigned template (FRC-CSO-MRA). The provider completes every field.",
        "",
        "- Provider decision: ____________________",
        "- Name and title: ____________________",
        "- Signature: ____________________",
        "- Date: ____________________",
        "",
    ]
    return "\n".join(out)
