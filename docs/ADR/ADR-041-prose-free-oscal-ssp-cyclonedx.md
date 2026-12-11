# ADR-041: Prose-Free OSCAL SSP to CycloneDX Projection

**Status:** Proposed
**Date:** 2026-12-11
**Deciders:** Project maintainers (review pending); AI-assisted draft
**Builds on:** [ADR-027](ADR-027-topology-generators-cyclonedx-c4.md)

## Context

A consuming system repository needs a deterministic CycloneDX 1.6 view of its
assembled OSCAL SSP for review and interchange. The source projection contains
control identity, provider identity, implementation status, source JSON pointers
and evidence references. It must not copy implementation narratives, URLs,
mailboxes or policy text into the BOM.

Core already has two CycloneDX modules with different input contracts:

- `cyclonedx_tmbom.py` normalizes legacy threat-model data into CycloneDX 2.0
  TM-BOM fields.
- `topology_cyclonedx.py` renders a Ports/Protocols/Services topology slice.

Neither module reads an assembled OSCAL SSP or emits its control declarations,
so extending either would mix unrelated schemas and responsibilities.

## Decision

Add `compliance/lib/cyclonedx_ssp.py` with a policy-free public API:

- `build_bom(ssp_document, typed_responses, ssp_sha256, system_name=None, *, property_namespace="oscal-ssp", serial_namespace=DEFAULT_SERIAL_NAMESPACE)`.
- `fidelity(document, bom)` for 1:1 control-count and identity checks.
- `evidence_fidelity(document, bom)` for source-to-BOM evidence-link checks.
- `forbidden_findings(text)` for URL/email leakage checks.
- `render(bom)` for deterministic JSON serialization.

The caller supplies a provider-aware typed-response projection, its property
namespace and a stable UUIDv5 serial namespace. Core does not parse provider
alias files, hold system names or choose consumer output paths.

The BOM contains CycloneDX `services`, `controls`, `declarations` (claims,
attestations and evidence) and `definitions.standards` requirements. Claim
reasoning records only origination, statement identity and whether a narrative
exists; it never copies the narrative itself. Source control/evidence fidelity
must pass before a consumer writes the BOM.

## Considered Options

1. **Extend `cyclonedx_tmbom.py`.** Rejected: threat-model normalization and SSP
   declarations have different inputs, outputs and lifecycle contracts.
2. **Keep the projection in each consumer.** Rejected: deterministic projection,
   fidelity and prose-free invariants would drift across repositories.
3. **Add a dedicated SSP projection module.** Selected: preserves the existing
   CycloneDX modules' contracts and gives consumers one tested engine.

## Consequences

- Consumers become thin adapters that build typed responses, choose namespaces
  and enforce their local output policy.
- The same SSP digest and serial namespace produce the same serial number;
  changing either changes the serial number.
- `publication-ready=false` and the attestation wording make clear that the BOM
  is provider-reported structural information, not assessor conformance.
- No new runtime dependency is introduced.
- Consumer-specific provider alias parsing, CLI entry points, output paths and
  publication policy remain outside core.

## Not in This Change

- CycloneDX schema validation or POA&M annotation.
- Importing the BOM back into OSCAL or a vault.
- Consumer-specific provider alias formats.