"""Dental treatment plans: planned work, its lifecycle, reporting.

A treatment is planned against an animal - usually from a chart,
often for one tooth - then scheduled, done or cancelled; done and
cancelled are final. Extraction, root canal and crown work happens
under general anaesthesia: marking one done requires linking the
surgery case that provided it, same animal and discharged (the
surgery lifecycle's completed state), so the record never claims
anaesthetised work no case supports. Other procedures may link a
case too, under the same checks. The performer is an active
veterinarian and the done date is never in the future.
"""

from __future__ import annotations

from vetora.common import (
    audit_now,
    audit_status,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    require_same_animal,
    require_transition,
)
from vetora.dental import (
    get_dental_chart,
    require_not_future,
    require_tooth_code,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.prices import require_active_price_item
from vetora.registry import get_animal, require_active_veterinarian
from vetora.results_dental import (
    DentalTreatment,
    dental_treatment_from_row,
)
from vetora.store import Store
from vetora.surgery import get_case
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_choice,
    require_limit,
    require_positive_id,
    utc_today,
)

PROCEDURES = ("scale", "polish", "extraction", "root_canal", "crown", "filling", "other")
TREATMENT_STATUSES = ("planned", "scheduled", "done", "cancelled")
# Work that cannot honestly be done on a conscious animal.
ANAESTHESIA_PROCEDURES = ("extraction", "root_canal", "crown")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "planned": ("scheduled", "done", "cancelled"),
    "scheduled": ("done", "cancelled"),
    "done": (),
    "cancelled": (),
}

TREATMENT_SELECT = (
    "SELECT t.id, t.animal_id, a.name AS animal_name, t.chart_id,"
    " t.tooth_code, t.procedure, t.status, t.price_code, t.planned_on,"
    " t.done_on, t.performed_by, s.full_name AS performed_by_name,"
    " t.anaesthesia_case_id, t.notes, t.created_by, t.created_at"
    " FROM dental_treatments t JOIN animals a ON a.id = t.animal_id"
    " LEFT JOIN staff s ON s.id = t.performed_by"
)


def plan_dental_treatment(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    procedure: str,
    planned_on: str,
    chart_id: int | None = None,
    tooth_code: str | None = None,
    price_code: str | None = None,
    notes: str | None = None,
) -> DentalTreatment:
    actor = require_actor(actor)
    require_choice(procedure, PROCEDURES, field="procedure")
    planned = parse_date(planned_on, field="planned on")
    code = require_tooth_code(tooth_code) if tooth_code is not None else None
    clean_notes = optional_text(notes, field="notes", max_length=2000)
    with store.transaction():
        get_animal(store, animal_id)
        if chart_id is not None:
            require_same_animal(get_dental_chart(store, chart_id), animal_id, label="dental chart")
        clean_price = (
            require_active_price_item(store, price_code)["code"] if price_code is not None else None
        )
        treatment_id = insert_or_conflict(
            store,
            "INSERT INTO dental_treatments (animal_id, chart_id, tooth_code,"
            " procedure, status, price_code, planned_on, notes, created_by,"
            " created_at) VALUES (?, ?, ?, ?, 'planned', ?, ?, ?, ?, ?)",
            (
                animal_id,
                chart_id,
                code,
                procedure,
                clean_price,
                planned.isoformat(),
                clean_notes,
                actor,
                now_iso(),
            ),
            conflict=f"dental treatment for animal {animal_id} already exists",
        )
        audit_now(store, actor, "plan", "dental_treatment", treatment_id, procedure)
    return get_dental_treatment(store, treatment_id)


def get_dental_treatment(store: Store, treatment_id: int) -> DentalTreatment:
    require_positive_id(treatment_id, field="dental treatment id")
    return fetch_result(
        store,
        TREATMENT_SELECT + " WHERE t.id = ?",
        (treatment_id,),
        missing=f"dental treatment {treatment_id} does not exist",
        convert=dental_treatment_from_row,
    )


def list_dental_treatments(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    procedure: str | None = None,
    limit: int = 200,
) -> list[DentalTreatment]:
    require_choice(status, TREATMENT_STATUSES, field="status")
    require_choice(procedure, PROCEDURES, field="procedure")
    require_limit(limit)
    return fetch_results(
        store,
        TREATMENT_SELECT + " WHERE (:animal IS NULL OR t.animal_id = :animal)"
        " AND (:status IS NULL OR t.status = :status)"
        " AND (:procedure IS NULL OR t.procedure = :procedure)"
        " ORDER BY t.planned_on, t.id LIMIT :limit",
        {"animal": animal_id, "status": status, "procedure": procedure, "limit": limit},
        convert=dental_treatment_from_row,
    )


def _require_anaesthesia_case(
    store: Store, treatment: DentalTreatment, case_id: int | None
) -> int | None:
    if case_id is None:
        if treatment["procedure"] in ANAESTHESIA_PROCEDURES:
            raise ValidationError(
                f"{treatment['procedure']} is done under general anaesthesia;"
                " link the surgery case with --anaesthesia-case-id"
            )
        return None
    case = get_case(store, case_id)
    require_same_animal(case, treatment["animal_id"], label="anaesthesia case")
    if case["status"] != "discharged":
        raise InvalidStateError(
            f"surgery case {case_id} is {case['status']}; dental work links"
            " a discharged case, the completed anaesthetic"
        )
    return case_id


def change_dental_treatment_status(
    store: Store,
    *,
    actor: str,
    treatment_id: int,
    new_status: str,
    planned_on: str | None = None,
    done_on: str | None = None,
    performed_by: int | None = None,
    anaesthesia_case_id: int | None = None,
) -> DentalTreatment:
    actor = require_actor(actor)
    require_choice(new_status, TREATMENT_STATUSES, field="status")
    with store.transaction():
        treatment = get_dental_treatment(store, treatment_id)
        require_transition(
            TRANSITIONS,
            label=f"dental treatment {treatment_id}",
            current=treatment["status"],
            new_status=new_status,
        )
        if new_status == "scheduled":
            _schedule(store, treatment, planned_on)
        elif new_status == "done":
            _complete(store, treatment, done_on, performed_by, anaesthesia_case_id)
        else:
            store.connection.execute(
                "UPDATE dental_treatments SET status = 'cancelled' WHERE id = ?",
                (treatment_id,),
            )
        audit_status(
            store,
            actor=actor,
            entity="dental_treatment",
            entity_id=treatment_id,
            current=treatment["status"],
            new_status=new_status,
        )
    return get_dental_treatment(store, treatment_id)


def _schedule(store: Store, treatment: DentalTreatment, planned_on: str | None) -> None:
    planned = (
        parse_date(planned_on, field="planned on").isoformat()
        if planned_on is not None
        else treatment["planned_on"]
    )
    store.connection.execute(
        "UPDATE dental_treatments SET status = 'scheduled', planned_on = ? WHERE id = ?",
        (planned, treatment["id"]),
    )


def _complete(
    store: Store,
    treatment: DentalTreatment,
    done_on: str | None,
    performed_by: int | None,
    anaesthesia_case_id: int | None,
) -> None:
    if performed_by is None:
        raise ValidationError("marking a dental treatment done needs --performed-by")
    require_active_veterinarian(store, performed_by)
    done = (
        require_not_future(parse_date(done_on, field="done on"), field="done on")
        if done_on is not None
        else utc_today()
    )
    case_id = _require_anaesthesia_case(store, treatment, anaesthesia_case_id)
    store.connection.execute(
        "UPDATE dental_treatments SET status = 'done', done_on = ?,"
        " performed_by = ?, anaesthesia_case_id = ? WHERE id = ?",
        (done.isoformat(), performed_by, case_id, treatment["id"]),
    )
