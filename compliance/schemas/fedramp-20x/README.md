# Vendored FedRAMP 20x Schemas

Machine-readable FedRAMP 20x certification schemas, vendored so the Class A package
builder (`compliance/lib/fedramp_20x.py`) validates offline.

The Class A catalog is derived at runtime from the vendored CR26.v33 profile export, with a
SHA-256 pin in `compliance/lib/fedramp_20x.py`. The profile replaces the former separate
mandatory/recommended/optional Class A lists.

## Provenance

| File | Source | Retrieved |
| --- | --- | --- |
| `fedramp-certification-package-overview-schema-2026-06-24.json` | https://fedramp.gov/schemas/fedramp-certification-package-overview-schema-2026-06-24.json | 2026-12-03 |
| `fedramp-common-definitions-schema-2026-06-24.json` | https://fedramp.gov/schemas/fedramp-common-definitions-schema-2026-06-24.json | 2026-12-03 |
| `fedramp-providers-20x-class-a-rules-cr26-v33-2026-12-03.json` | https://www.fedramp.gov/2026/sources/latest/fedramp-providers-20x-class-a-rules.json | 2026-12-03 |

Authority: FedRAMP Consolidated Rules for 2026, FRC-CSO-PKG and FRC-CSO-JSN
(https://www.fedramp.gov/2026/providers/20x/rules/fedramp-certification/).

The pinned profile is CR26.v33, released 2026-12-03.

## Files

- `class-a-package-input-v1.json`: the neutral input a system adapter emits. Defined by
  this repository, not by FedRAMP. The FedRAMP overview is validated separately.

Do not edit the vendored FedRAMP files. Replace them whole when FedRAMP publishes a new
date-stamped schema, and update this table.
