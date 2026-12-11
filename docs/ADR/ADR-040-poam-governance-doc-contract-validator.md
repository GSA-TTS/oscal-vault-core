# ADR-040: Shared Contract Validator for POA&M Governance Documentation Suites

**Status:** Proposed
**Date:** 2026-12-11
**Deciders:** Project maintainers (review pending); AI-assisted draft
**Builds on:** [ADR-035](ADR-035-gsa-assessment-engine-and-adapter-boundary.md)

## Context

Consuming system repositories maintain a four-document POA&M governance suite paired with
their curated `poam-work-items.yaml` and `poam-issues.yaml` inputs:

1. An open POA&M ownership register (`control_id`, tracked issue, owner role, unfabricated target-date placeholder).
2. A recurring evidence refresh calendar (`CA-7`).
3. An ISSO review agenda and evidence-to-control decision matrix.
4. A sequenced remediation and closure plan with a 1:1 issue-to-control traceability matrix.

Multiple system repositories independently wrote near-identical pytest suites checking YAML
frontmatter, `related_files` integrity, redaction rules, and 1:1 control/issue/role parity across
those documents. Keeping copies in each system repository creates drift without adding
system-specific policy.

## Decision

Provide a policy-free contract validator in `compliance/lib/gsa_poam_governance.py` next to
`compliance/lib/gsa_poam_issues.py`:

- Consumers pass their local file paths via `GovernanceDocsPaths` to
  `validate_poam_governance_suite` or `assert_poam_governance_contract`.
- Core checks structural invariants only: file presence, required YAML frontmatter keys and
  `status`/`tier` enums, `related_files` target resolution, redaction clean-room rules
  (`redaction_hits` plus token patterns and optional caller-supplied patterns), 1:1 parity
  between `poam-work-items.yaml` and `poam-issues.yaml`, ownership-register control/issue/role
  parity (and placeholder target dates until ISSO assignment), and remediation-plan traceability
  matrix completeness (supporting both issue-first and control-first column layouts).
- Core holds zero system filenames, control prose, issue numbers, or authorization policy.

## Consequences

- Consuming system repositories can replace duplicated structural pytest files with a single call
  to `assert_poam_governance_contract` while keeping any system-specific assertions locally.
- Redaction and 1:1 traceability invariants stay consistent across all consuming systems.
