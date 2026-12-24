"""The dispensing label: deterministic text for one fill.

Generated from the prescription and the event's batch snapshot -
animal, owner, medicine, dose, warnings, lots and expiries - so
reprinting an old fill's label says what the original said, including
the repeats that remained immediately after that fill (recomputed
from the events up to it, not from today's totals).
"""

from __future__ import annotations

from pawkeeper.results_pharmacy import DispensingEvent, Prescription
from pawkeeper.store import Store


def label_text(prescription: Prescription, event: DispensingEvent, repeats_remaining: int) -> str:
    """The deterministic dispensing label for one fill."""
    lots = ", ".join(
        f"{line['lot']} (expires {line['expires_on']}, {line['quantity']})"
        for line in event["batches"]
    )
    lines = [
        f"Animal: {prescription['animal_name']} ({prescription['species']})"
        f" - Owner: {prescription['owner_name']}",
        f"Medicine: {prescription['medicine_name']} ({prescription['sku']})"
        f" - {event['quantity']} {prescription['unit']}",
        f"Dose: {prescription['dose_instructions']}",
    ]
    if prescription["warnings"]:
        lines.append(f"Warnings: {prescription['warnings']}")
    if prescription["controlled"]:
        lines.append("Controlled medicine - keep locked away.")
    lines.extend(
        [
            f"Prescribed by: {prescription['prescriber_name']}"
            f" - Branch: {prescription['branch_code']}",
            f"Dispensed: {event['dispensed_at']} by {event['dispensed_by_name']}",
            f"Batches: {lots}",
            f"Prescription {prescription['id']} expires {prescription['expires_on']};"
            f" repeats remaining after this fill: {repeats_remaining}",
            "Keep out of reach of children. For animal treatment only.",
        ]
    )
    return "\n".join(lines)


def repeats_after(store: Store, prescription: Prescription, event_id: int) -> int:
    """Repeats remaining immediately after one fill, from the events."""
    dispensed = int(
        store.connection.execute(
            "SELECT COALESCE(SUM(quantity), 0) FROM dispensing_events"
            " WHERE prescription_id = ? AND id <= ?",
            (prescription["id"], event_id),
        ).fetchone()[0]
    )
    remaining = prescription["total_authorised"] - dispensed
    if remaining <= 0:
        return 0
    return (remaining - 1) // prescription["quantity_prescribed"]
