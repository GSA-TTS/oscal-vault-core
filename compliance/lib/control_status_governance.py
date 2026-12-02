"""Fail-closed reconciliation of control implementation statuses.

When two canonical sources (for example a vault note and an OSCAL SSP) disagree
about a control's implementation status, the more conservative status wins
unless promotion is explicitly allowed. Unknown values are ignored rather than
trusted, and a control with no usable status stays ``planned``.
"""

from __future__ import annotations

STATUS_RANK: dict[str, int] = {
    "not-applicable": 0,
    "not-implemented": 0,
    "planned": 1,
    "customer-configured": 2,
    "partially-implemented": 2,
    "alternative-implementation": 3,
    "implemented": 3,
}

VALID_STATUSES = frozenset(STATUS_RANK)

VALID_ORIGINATIONS = frozenset(
    {
        "inherited",
        "hybrid",
        "system-specific",
        "service-provider-corporate",
        "configured-by-customer",
        "provided-by-customer",
        "shared",
    }
)


class StatusPromotionError(Exception):
    """Raised when an unsupported control status promotion is detected."""


def normalize_status(value: str | None) -> str | None:
    """Return a lowercase known status, or ``None`` when absent or unknown."""
    status = (value or "").strip().lower()
    return status if status in VALID_STATUSES else None


def reconcile_control_status(
    first: str | None,
    second: str | None,
    *,
    allow_promotion: bool = False,
) -> str:
    """Reconcile two status claims without promoting unless explicitly allowed."""
    a = normalize_status(first)
    b = normalize_status(second)
    if a is None and b is None:
        return "planned"
    if a is None:
        return b  # type: ignore[return-value]
    if b is None or a == b:
        return a
    if allow_promotion:
        return b if STATUS_RANK[b] >= STATUS_RANK[a] else a
    return a if STATUS_RANK[a] <= STATUS_RANK[b] else b
