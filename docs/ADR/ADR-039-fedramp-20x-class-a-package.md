# ADR-039: FedRAMP 20x Class A Certification Package Readiness

**Status:** Proposed
**Date:** 2026-12-03
**Deciders:** Project maintainers (review pending); AI-assisted draft
**Builds on:** [ADR-035](ADR-035-gsa-assessment-engine-and-adapter-boundary.md)

> **CR26.v33 update:** FedRAMP refactored Class A on 2026-12-03 into profile-specific rules and
> indicators. The implementation derives its catalog from the vendored CR26.v33 profile export,
> pinned by SHA-256, rather than from the former mandatory/recommended/optional lists.

## Context

FedRAMP Consolidated Rules for 2026 define a 20x Program path with Class A certification
(FedRAMP Certification ruleset, FRC-CLA subset). A provider applying for Class A must supply a
FedRAMP Certification Package overview (FRC-CSO-PKG) as JSON that validates against FedRAMP's
published schema (FRC-CSO-JSN), address each mandatory Class A rule, and meet a set of
application-time conditions: a recent alternative-framework certification (FRC-CLA-ASF),
its external assessment materials (FRC-CLA-EAM), a package verified within 7 days
(FRC-APP-FCP), Marketplace listing (FRC-APP-MLF), and a next-report date (CCM-OCR-NRD).

The core already holds system-neutral assessment engines (ADR-035). This change adds the
same pattern for the 20x Class A package.

## Decision

- `compliance/schemas/fedramp-20x/` vendors FedRAMP's 2026-06-24 overview and common-definitions
  schemas, unmodified, with provenance.
- `compliance/schemas/fedramp-20x/class-a-package-input-v1.json` is the neutral input contract a
  system adapter emits. It is defined by this repository, not by FedRAMP.
- `compliance/lib/fedramp_20x.py` checks the rule catalog (Class A MUST, SHOULD and MAY rules
  from the 20x certification ruleset), the application-time conditions above, and builds the
  FRC-CSO-PKG overview. The overview is validated against the vendored FedRAMP schema. The
  current catalog is derived from the pinned CR26.v33 Class A profile export.
- `compliance/scripts/build_fedramp_20x.py` writes the overview JSON and a Markdown readiness
  report to the workspace (ADR-028). `--check` detects drift; `--strict` gates on readiness.
- Findings are blockers (MUST rules, application conditions, overview schema) or advisories
  (SHOULD rules). Attestation fields are always null; the engine proposes and does not decide.
- The Markdown report is redaction-checked. The overview JSON is not, because FRC-CSO-PKG
  requires public URLs and contact details.

## Consequences

- A system can check package structure and the current pinned Class A profile offline and
  reproducibly.
- The rule catalog is a snapshot of the 2026 consolidated rules. It must be re-synced when
  FedRAMP publishes changes; the catalog is in one place (`CATALOG` in `fedramp_20x.py`).
  The CR26.v33 profile is pinned by SHA-256; a new profile release requires an explicit review,
  pin update, and test update.
- Class A-only scope: Class B through D rules are not in the catalog.
- Summary length (80 characters) and artifact presence are proxies for "sufficiently detailed",
  not a judgment of the content.
- The engine cannot verify that the provider's narrative is true.

## Not in this change

- Class B, C, D rule sets and the Rev5 path.
- The Key Security Indicator definitions themselves (only their rule-level responses).
- Submission to FedRAMP, or the FedRAMP Certification Application Form.
