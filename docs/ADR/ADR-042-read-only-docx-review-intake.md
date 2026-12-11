# ADR-042: Read-Only DOCX Review Intake

**Status:** Proposed
**Date:** 2026-12-11
**Deciders:** Project maintainers (review pending); AI-assisted draft
**Builds on:** [ADR-013](ADR-013-feedback-reports-collocated.md)

## Context

Reviewers return Word documents containing comments and tracked changes. A
consuming system repository needs a read-only intake manifest that records
those items against section/control anchors without importing prose into the
vault or treating a reviewer edit as an approved change.

`compliance/lib/docx_feedback.py` has the opposite pipeline direction: it
renders a forward extraction-routing skeleton `.docx`. Adding a hardened OOXML
reader to that module would mix rendering with untrusted package parsing.

## Decision

Add `compliance/lib/docx_review_intake.py` with:

- `intake(review, vault, baseline=None, *, schema=DEFAULT_SCHEMA, candidate_resolver=None)`.
- `summary(report)` for allowlisted counts and integrity metadata only.
- `find_vault_candidates(control_id, vault)` as the default canonical-vault
  candidate resolver.
- `response_candidates(note)` for non-selecting provider-response candidates.
- `CandidateResolver` so consumers can replace vault path/grammar policy.

Safety and workflow invariants:

- Read at most 4,096 ZIP entries and 64 MiB of expanded package content.
- Reject duplicate package parts and packages without `word/document.xml`.
- Reject `<!DOCTYPE` and `<!ENTITY` before stdlib XML parsing, including UTF-16
  and UTF-32 encoded declarations.
- Extract comment ranges and 15 tracked-change tag kinds with XML locators.
- Never select a provider response, approve a disposition, apply a patch or
  write to a vault note. `apply_allowed` is always false.
- A baseline paragraph diff is informational and `baseline_verified` remains
  false until a consumer performs its own release-manifest verification.
- Consumer-specific schema names, review batches, storage boundaries,
  timestamps and approval roles stay in the consumer adapter.

## Considered Options

1. **Extend `docx_feedback.py`.** Rejected: forward skeleton rendering and
   untrusted reviewer-package parsing are separate responsibilities.
2. **Leave intake in the consumer.** Rejected: OOXML hardening, stable feedback
   IDs and anchor invariants would be difficult to reuse safely.
3. **Add a dedicated read-only intake module.** Selected: one hardened engine
   with consumer-injected schema, storage and candidate policy.

## Consequences

- Consumers reduce their local modules to CLI/storage adapters while retaining
  their review governance policy.
- No new runtime dependency is required: package and declaration guards precede
  stdlib XML parsing.
- Candidate matches remain suggestions; human disposition and application are
  separate, auditable operations.
- Malformed packages, invalid candidate notes and duplicate comment IDs fail
  closed with prose-free error codes.

## Not in This Change

- Applying accepted comments or revisions to OSCAL, Markdown or DOCX.
- Verifying a submitted release manifest or approving a review baseline.
- Defining consumer review-batch names, output directories or approval roles.