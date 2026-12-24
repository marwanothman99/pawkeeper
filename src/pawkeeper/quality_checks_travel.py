"""Data-quality checks over travel certificates.

An issued certificate whose travel date has passed unused is a
warning: the journey either happened without the record being
closed or never happened, and either way the file should say so.
A draft travelling within seven days that is still unissued is a
warning too, while there is still time to gather the stamps.
"""

from __future__ import annotations

from pawkeeper.quality_types import CheckSpec, check_table

_DETAIL = (
    "a.name || ' travel certificate to ' || c.destination_country"
    " || ' for travel on ' || c.travel_on"
)
_SOURCE = "FROM travel_certificates c JOIN animals a ON a.id = c.animal_id WHERE "


def _finding(suffix: str, where: str) -> str:
    return (
        f"SELECT c.id AS entity_id, {_DETAIL} || '{suffix}' AS detail,"
        f" c.branch_id AS branch_id {_SOURCE}{where}"
    )


CHECKS: tuple[CheckSpec, ...] = check_table(
    (
        (
            "travel_certificate_expired_unused",
            "warning",
            "travel_certificate",
            "Issued travel certificates past their travel date, unused",
            _finding(" expired unused", "c.status = 'issued' AND c.travel_on < :today"),
            "c.branch_id",
            "c.id",
            False,
        ),
        (
            "travel_certificate_draft_unissued_soon",
            "warning",
            "travel_certificate",
            "Draft travel certificates travelling within seven days, unissued",
            _finding(
                " is still a draft",
                "c.status = 'draft' AND c.travel_on >= :today"
                " AND c.travel_on <= date(:today, '+7 days')",
            ),
            "c.branch_id",
            "c.id",
            False,
        ),
    )
)
