"""The anaesthesia record: protocol drugs, vitals and complications.

Dose arithmetic is exact ``Decimal`` end to end: milligrams per
kilogram times the animal's weight in grams over a thousand, stored
as exact decimal text, and a missing weight refuses the plan rather
than guessing. Administering a drug dispenses real stock FEFO from
the theatre's branch through ``vetora.stock``, so controlled
medicines need their witness and the movement ledger names the case;
if stock cannot cover it, the whole administration rolls back.
Vitals are range-checked per metric and summarised in SQL
(min/max/latest), never by loading the timeline into Python.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from vetora.common import now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.inventory import get_medicine
from vetora.prices import require_active_price_item
from vetora.stock import dispense
from vetora.store import Store
from vetora.surgery import get_case
from vetora.validation import (
    format_decimal,
    format_instant,
    parse_decimal,
    parse_instant,
    require_actor,
    require_positive_id,
)

PLAN_STATUSES = ("scheduled", "admitted", "anaesthetised", "in_progress", "recovery")
ADMINISTER_STATUSES = ("admitted", "anaesthetised", "in_progress", "recovery")
DRUG_SELECT = (
    "SELECT d.id, d.case_id, d.medicine_id, m.sku, m.name AS medicine_name,"
    " m.unit, m.controlled, d.status, d.dose_mg_per_kg,"
    " d.concentration_mg_per_ml, d.planned_dose_mg, d.planned_volume_ml,"
    " d.administered_dose_mg, d.quantity_units, d.price_code,"
    " d.administered_by, d.administered_at, d.witness, d.created_at"
    " FROM anaesthesia_drugs d JOIN medicines m ON m.id = d.medicine_id"
)


def calculate_dose_mg(weight_grams: int | None, dose_mg_per_kg: Decimal) -> Decimal:
    """Exact dose: mg/kg x weight, refusing a missing weight."""
    if weight_grams is None:
        raise ValidationError("no weight recorded for this animal; record one before dosing")
    if weight_grams <= 0:
        raise ValidationError("weight must be a positive number of grams")
    return dose_mg_per_kg * Decimal(weight_grams) / Decimal(1000)


def drug_row(row: Any) -> dict[str, Any]:
    drug = row_dict(row)
    drug["controlled"] = bool(drug["controlled"])
    return drug


def get_drug(store: Store, drug_id: int) -> dict[str, Any]:
    require_positive_id(drug_id, field="anaesthesia drug id")
    row = store.connection.execute(DRUG_SELECT + " WHERE d.id = ?", (drug_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"anaesthesia drug {drug_id} does not exist")
    return drug_row(row)


def plan_drug(
    store: Store,
    *,
    actor: str,
    case_id: int,
    sku: str,
    dose_mg_per_kg: str,
    concentration_mg_per_ml: str | None = None,
    quantity_units: int = 1,
    price_code: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    rate = parse_decimal(dose_mg_per_kg, field="dose mg per kg")
    concentration = (
        parse_decimal(concentration_mg_per_ml, field="concentration mg per ml")
        if concentration_mg_per_ml
        else None
    )
    if quantity_units <= 0:
        raise ValidationError("quantity units must be positive")
    with store.transaction():
        case = get_case(store, case_id)
        if case["status"] not in PLAN_STATUSES:
            raise InvalidStateError(
                f"surgery case {case_id} is {case['status']}; drugs cannot be planned now"
            )
        medicine = get_medicine(store, sku)
        dose = calculate_dose_mg(case["effective_weight_grams"], rate)
        volume = (
            format_decimal((dose / concentration).quantize(Decimal("0.001"), ROUND_HALF_UP))
            if concentration is not None
            else None
        )
        clean_price = (
            str(require_active_price_item(store, price_code)["code"]) if price_code else None
        )
        cursor = store.connection.execute(
            "INSERT INTO anaesthesia_drugs (case_id, medicine_id, dose_mg_per_kg,"
            " concentration_mg_per_ml, planned_dose_mg, planned_volume_ml,"
            " quantity_units, price_code, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                case_id,
                medicine["id"],
                format_decimal(rate),
                format_decimal(concentration) if concentration else None,
                format_decimal(dose),
                volume,
                quantity_units,
                clean_price,
                now_iso(),
            ),
        )
        drug_id = int(cursor.lastrowid or 0)
        store.audit(actor, "plan_drug", "surgery_case", case_id, str(medicine["sku"]), now_iso())
    return get_drug(store, drug_id)


def administer_drug(
    store: Store,
    *,
    actor: str,
    drug_id: int,
    witness: str | None = None,
    administered_at: str | None = None,
    dose_mg_per_kg: str | None = None,
    quantity_units: int | None = None,
) -> dict[str, Any]:
    """Administer a planned drug, dispensing its stock in the same txn."""
    actor = require_actor(actor)
    stamp = (
        format_instant(parse_instant(administered_at, field="administered at"))
        if administered_at
        else now_iso()
    )
    if quantity_units is not None and quantity_units <= 0:
        raise ValidationError("quantity units must be positive")
    with store.transaction():
        drug = get_drug(store, drug_id)
        if drug["status"] != "planned":
            raise InvalidStateError(f"anaesthesia drug {drug_id} is {drug['status']} and is final")
        case = get_case(store, int(drug["case_id"]))
        if case["status"] not in ADMINISTER_STATUSES:
            raise InvalidStateError(
                f"surgery case {case['id']} is {case['status']};"
                " drugs are administered once the animal is admitted"
            )
        units = quantity_units or int(drug["quantity_units"])
        if dose_mg_per_kg is not None:
            rate = parse_decimal(dose_mg_per_kg, field="dose mg per kg")
            dose = calculate_dose_mg(case["effective_weight_grams"], rate)
            administered = format_decimal(dose)
        else:
            administered = str(drug["planned_dose_mg"])
        # FEFO from the theatre branch; controlled witness enforced by
        # the stock path, and the movement rows name this case.
        dispense(
            store,
            actor=actor,
            sku=str(drug["sku"]),
            quantity=units,
            animal_id=int(case["animal_id"]),
            reason=f"anaesthesia for surgery case {case['id']}",
            witness=witness,
            on_date=stamp[:10],
            branch=int(case["branch_id"]),
            surgery_case_id=int(case["id"]),
        )
        store.connection.execute(
            "UPDATE anaesthesia_drugs SET status = 'administered',"
            " administered_dose_mg = ?, quantity_units = ?, administered_by = ?,"
            " administered_at = ?, witness = ? WHERE id = ?",
            (administered, units, actor, stamp, witness, drug_id),
        )
        store.audit(
            actor, "administer_drug", "surgery_case", int(case["id"]), str(drug["sku"]), now_iso()
        )
    return get_drug(store, drug_id)


def cancel_drug(store: Store, *, actor: str, drug_id: int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        drug = get_drug(store, drug_id)
        if drug["status"] != "planned":
            raise InvalidStateError(f"anaesthesia drug {drug_id} is {drug['status']} and is final")
        store.connection.execute(
            "UPDATE anaesthesia_drugs SET status = 'cancelled' WHERE id = ?", (drug_id,)
        )
        store.audit(
            actor, "cancel_drug", "surgery_case", int(drug["case_id"]), str(drug["sku"]), now_iso()
        )
    return get_drug(store, drug_id)
