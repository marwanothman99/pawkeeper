"""Data-quality checks over travel certificates.

An issued certificate whose travel date has passed unused is a
warning: the journey either happened without the record being
closed or never happened, and either way the file should say so.
A draft travelling within seven days that is still unissued is a
warning too, while there is still time to gather the stamps.
"""

from __future__ import annotations

from vetora.quality_types import CheckSpec, branch_finding

_SOURCE = "travel_certificates c JOIN animals a ON a.id = c.animal_id"
_DETAIL = (
    "a.name || ' travel certificate to ' || c.destination_country"
    " || ' for travel on ' || c.travel_on"
)

CHECKS: tuple[CheckSpec, ...] = (
    branch_finding(
        "travel_certificate_expired_unused",
        "warning",
        "travel_certificate",
        "Issued travel certificates past their travel date, unused",
        entity_id="c.id",
        detail=_DETAIL + " || ' expired unused'",
        source=_SOURCE,
        where="c.status = 'issued' AND c.travel_on < :today",
        branch_column="c.branch_id",
        order="c.id",
    ),
    branch_finding(
        "travel_certificate_draft_unissued_soon",
        "warning",
        "travel_certificate",
        "Draft travel certificates travelling within seven days, unissued",
        entity_id="c.id",
        detail=_DETAIL + " || ' is still a draft'",
        source=_SOURCE,
        where="c.status = 'draft' AND c.travel_on >= :today"
        " AND c.travel_on <= date(:today, '+7 days')",
        branch_column="c.branch_id",
        order="c.id",
    ),
)
