"""The printable estimate document a client is shown and signs.

Rendering is deterministic from the stored rows - the same estimate
always prints the same document, before and after acceptance - so
the copy a client consented to can be reproduced exactly from the
record, consent snapshot and hash included. It is a rendering, not
a second source of truth: every number comes from the totals view
through the estimate detail, and nothing here writes.
"""

from __future__ import annotations

from pawkeeper.estimates_lines import estimate_detail
from pawkeeper.results_estimates import EstimateDocument
from pawkeeper.store import Store


def estimate_document(store: Store, estimate_id: int) -> EstimateDocument:
    detail = estimate_detail(store, estimate_id)
    estimate = detail["estimate"]
    lines = [
        f"ESTIMATE {estimate['id']} - {estimate['title']}",
        f"Branch: {estimate['branch_code']}  Status: {estimate['effective_status']}"
        f"  Valid until: {estimate['valid_until']}",
        f"Animal: {estimate['animal_name']} ({estimate['species']})"
        f"  Owner: {estimate['owner_name']}",
        f"Prepared by: {estimate['created_by']} at {estimate['created_at']}",
        "",
        "Lines:",
    ]
    for line in detail["lines"]:
        reference = line["price_code"] or line["medicine_sku"] or "-"
        lines.append(
            f"  {line['quantity']} x {line['description']} [{reference}]"
            f" @ {line['unit_price']} = {line['line_total']}"
        )
    if not detail["lines"]:
        lines.append("  (no lines yet)")
    lines += [
        "",
        f"Subtotal: {estimate['subtotal']}",
        f"Discount: {estimate['discount']}",
        f"Tax ({estimate['tax_rate_bps']} bps): {estimate['tax']}",
        f"Total: {estimate['total']}",
        f"Deposit due: {estimate['deposit_due']}  Paid: {estimate['deposit_paid']}"
        f"  Balance: {estimate['deposit_balance']} ({estimate['deposit_status']})",
    ]
    if estimate["deposit_paid_at"] is not None:
        lines.append(
            f"Deposit last paid: {estimate['deposit_paid_at']}"
            f" via {estimate['deposit_method']}"
            + (f" ref {estimate['deposit_reference']}" if estimate["deposit_reference"] else "")
        )
    consent = detail["consent"]
    if consent is None:
        lines.append("Client consent: not recorded")
    else:
        lines += [
            f"Client consent: {consent['accepted_by']} via {consent['channel']}"
            f" at {consent['recorded_at']} (recorded by {consent['recorded_by']})",
            f"Consent text ({consent['consent_text_version']},"
            f" sha256 {consent['consent_hash']}):",
            f"  {consent['consent_text']}",
        ]
    if estimate["decline_reason"] is not None:
        lines.append(f"Declined: {estimate['decline_reason']}")
    if estimate["superseded_by_id"] is not None:
        lines.append(f"Superseded by estimate: {estimate['superseded_by_id']}")
    if estimate["converted_invoice_id"] is not None:
        lines.append(
            f"Converted to invoice: {estimate['converted_invoice_id']}"
            f" at {estimate['converted_at']}"
        )
    if estimate["notes"]:
        lines.append(f"Notes: {estimate['notes']}")
    return {"estimate_id": estimate_id, "document": "\n".join(lines) + "\n"}
