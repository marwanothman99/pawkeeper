"""Cold-chain temperature logs for fridges and freezers.

Only an asset with a storage range takes temperature logs - a
reading with nothing to judge it against is noise. Each log
snapshots the range in force, and ``in_range`` / ``excursion``
derive from that snapshot, so tightening a range later never
rewrites whether a past reading was an excursion. An out-of-service
fridge still logs (its contents still matter); a retired one does
not. Temperatures are exact tenths of a degree, sign included.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import fetch_filtered, fetch_results, insert_audited, now_iso, result_getter
from vetora.equipment import get_equipment_asset, require_asset_usable
from vetora.errors import ValidationError
from vetora.registry import require_active_staff
from vetora.results_equipment import (
    TemperatureLog,
    TemperatureSummary,
    temperature_log_from_row,
    temperature_summary_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_period_bounds,
    optional_text,
    parse_signed_tenths,
    past_instant_or_now,
    require_actor,
)

TEMPERATURE_SELECT = (
    "SELECT t.id, t.asset_id, a.name AS asset_name, a.branch_id,"
    " br.code AS branch_code, a.category, t.recorded_by_staff_id,"
    " s.full_name AS recorded_by_name, t.recorded_at,"
    " t.temperature_tenths, t.storage_min_tenths, t.storage_max_tenths,"
    " t.temperature_tenths BETWEEN t.storage_min_tenths"
    " AND t.storage_max_tenths AS in_range,"
    " t.temperature_tenths NOT BETWEEN t.storage_min_tenths"
    " AND t.storage_max_tenths AS excursion,"
    " t.notes, t.created_by, t.created_at FROM temperature_logs t"
    " JOIN equipment_assets a ON a.id = t.asset_id"
    " JOIN branches br ON br.id = a.branch_id"
    " JOIN staff s ON s.id = t.recorded_by_staff_id"
)

get_temperature_log = result_getter(
    TEMPERATURE_SELECT, "t", "temperature log", temperature_log_from_row
)

_EXCURSION = "t.temperature_tenths NOT BETWEEN t.storage_min_tenths AND t.storage_max_tenths"


def record_temperature(
    store: Store,
    *,
    actor: str,
    asset_id: int,
    recorded_by_staff_id: int,
    temperature_c: str,
    recorded_at: str | None = None,
    notes: str | None = None,
) -> TemperatureLog:
    actor = require_actor(actor)
    tenths = parse_signed_tenths(temperature_c, field="temperature c")
    stamp = past_instant_or_now(recorded_at, field="recorded at")
    with store.transaction():
        asset = get_equipment_asset(store, asset_id)
        require_asset_usable(asset, what="temperature logs")
        if asset["storage_min_tenths"] is None or asset["storage_max_tenths"] is None:
            raise ValidationError(
                f"equipment asset {asset_id} has no storage range;"
                " set one before logging temperatures"
            )
        if stamp[:10] < asset["acquired_on"]:
            raise ValidationError("recorded at must not be before the asset was acquired")
        require_active_staff(store, recorded_by_staff_id)
        log_id = insert_audited(
            store,
            "INSERT INTO temperature_logs (asset_id, recorded_by_staff_id, recorded_at,"
            " temperature_tenths, storage_min_tenths, storage_max_tenths, notes,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                asset_id,
                recorded_by_staff_id,
                stamp,
                tenths,
                asset["storage_min_tenths"],
                asset["storage_max_tenths"],
                optional_text(notes, field="notes", max_length=500),
                actor,
                now_iso(),
            ),
            actor=actor,
            action="create",
            entity="temperature_log",
            detail=f"asset {asset_id} at {temperature_c} C",
        )
    return get_temperature_log(store, log_id)


def list_temperature_logs(
    store: Store,
    *,
    asset_id: int | None = None,
    branch: str | int | None = None,
    excursions_only: bool = False,
    from_date: str | None = None,
    to_date: str | None = None,
    limit: int = 200,
) -> list[TemperatureLog]:
    if asset_id is not None:
        get_equipment_asset(store, asset_id)
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_filtered(
        store,
        TEMPERATURE_SELECT,
        {
            "asset_id": ("t.asset_id = :asset_id", asset_id),
            "branch_id": ("a.branch_id = :branch_id", branch_filter_id(store, branch)),
            "start": ("t.recorded_at >= :start", start),
            "end": ("t.recorded_at < :end", end),
        },
        order="t.recorded_at DESC, t.id DESC",
        convert=temperature_log_from_row,
        limit=limit,
        extra_where=(_EXCURSION,) if excursions_only else (),
    )


def temperature_excursions(
    store: Store,
    *,
    asset_id: int | None = None,
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    limit: int = 200,
) -> list[TemperatureLog]:
    """Out-of-range readings only, newest first, over an optional period."""
    return list_temperature_logs(
        store,
        asset_id=asset_id,
        branch=branch,
        excursions_only=True,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
    )


def temperature_summary(
    store: Store, *, branch: str | int | None = None
) -> list[TemperatureSummary]:
    """Per cold-chain asset: readings, excursions and the latest value.

    Every asset carrying a storage range appears, zeroes included,
    so a fridge nobody has logged reads as zero rather than
    vanishing from the cold-chain picture.
    """
    return fetch_results(
        store,
        "SELECT a.id AS asset_id, a.name AS asset_name, a.branch_id,"
        " br.code AS branch_code, a.category, COUNT(t.id) AS logs,"
        " COALESCE(SUM(t.temperature_tenths NOT BETWEEN t.storage_min_tenths"
        " AND t.storage_max_tenths), 0) AS excursions,"
        " MIN(t.temperature_tenths) AS min_tenths,"
        " MAX(t.temperature_tenths) AS max_tenths,"
        " ROUND(AVG(t.temperature_tenths), 1) AS average_tenths,"
        " MAX(t.recorded_at) AS latest_recorded_at,"
        " (SELECT latest.temperature_tenths FROM temperature_logs latest"
        "  WHERE latest.asset_id = a.id"
        "  ORDER BY latest.recorded_at DESC, latest.id DESC LIMIT 1)"
        " AS latest_temperature_tenths"
        " FROM equipment_assets a JOIN branches br ON br.id = a.branch_id"
        " LEFT JOIN temperature_logs t ON t.asset_id = a.id"
        " WHERE a.storage_min_tenths IS NOT NULL"
        " AND (:branch_id IS NULL OR a.branch_id = :branch_id)"
        " GROUP BY a.id ORDER BY br.code, a.name, a.id",
        {"branch_id": branch_filter_id(store, branch)},
        convert=temperature_summary_from_row,
    )
