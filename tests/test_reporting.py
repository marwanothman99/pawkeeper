import pytest

from pawkeeper.billing import add_invoice_line, create_invoice, issue_invoice
from pawkeeper.boarding import change_stay_status, create_kennel, reserve_stay
from pawkeeper.clinical import add_diagnosis, add_treatment, set_treatment_status
from pawkeeper.errors import ValidationError
from pawkeeper.inventory import create_medicine
from pawkeeper.payments import record_payment
from pawkeeper.prices import create_price_item
from pawkeeper.registry import create_animal
from pawkeeper.reporting import (
    clinical_report,
    operations_summary,
    outstanding_balances,
    revenue_report,
    utilisation_report,
    vaccination_report,
)
from pawkeeper.scheduling import change_status
from pawkeeper.store import Store
from pawkeeper.vaccinations import record_vaccination
from tests.conftest import ACTOR, book_clinic_appointment, open_clinic_visit


def scenario(store: Store, clinic: dict[str, int]) -> None:
    appointment = book_clinic_appointment(store, clinic, duration_minutes=60)
    change_status(
        store, actor=ACTOR, appointment_id=int(appointment["id"]), new_status="checked_in"
    )
    visit = open_clinic_visit(store, clinic, int(appointment["id"]))
    add_diagnosis(
        store, actor=ACTOR, visit_id=int(visit["id"]), code="M25.5", description="joint pain"
    )
    treatment = add_treatment(
        store, actor=ACTOR, visit_id=int(visit["id"]), kind="imaging", description="radiograph"
    )
    set_treatment_status(
        store,
        actor=ACTOR,
        treatment_id=int(treatment["id"]),
        status="done",
        performed_by=clinic["veterinarian_id"],
    )
    create_price_item(store, actor=ACTOR, code="CONSULT", name="Consultation", unit_price="45.00")
    invoice = create_invoice(store, actor="reception", owner_id=clinic["owner_id"])
    add_invoice_line(
        store, actor="reception", invoice_id=int(invoice["id"]), price_code="CONSULT", quantity=2
    )
    issue_invoice(store, actor="manager", invoice_id=int(invoice["id"]))
    record_payment(
        store,
        actor="cashier",
        invoice_id=int(invoice["id"]),
        amount="40.00",
        method="card",
        paid_at="2026-01-05T12:00:00Z",
    )
    kennel = create_kennel(store, actor=ACTOR, name="Ward A", capacity=2)
    reserve_stay(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kennel_id=int(kennel["id"]),
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-07T09:00:00Z",
    )
    record_vaccination(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        vaccine="rabies",
        administered_on="2025-01-20",
        interval_days=365,
        administered_by=clinic["veterinarian_id"],
    )
    create_medicine(
        store, actor=ACTOR, sku="AMOX", name="Amoxicillin", unit="tablets", reorder_level=5
    )


def test_reports_over_scenario(store: Store, clinic: dict[str, int]) -> None:
    scenario(store, clinic)
    revenue = revenue_report(store, from_date="2026-01-01", to_date="2026-01-31")
    assert revenue["total"] == "40.00"
    assert revenue["by_method"] == [
        {"method": "card", "payments": 1, "amount_cents": 4000, "amount": "40.00"}
    ]
    assert revenue["by_day"][0]["day"] == "2026-01-05"
    balances = outstanding_balances(store)
    assert balances[0]["balance"] == "50.00"
    assert balances[0]["owner_email"] == "ada@example.com"
    utilisation = utilisation_report(store, from_date="2026-01-05", to_date="2026-01-05")
    vet = utilisation["by_veterinarian"][0]
    assert vet["booked_minutes"] == 60 and vet["appointments"] == 1
    assert utilisation["by_room"][0]["booked_minutes"] == 60
    assert utilisation["by_kennel"][0]["animal_nights"] == 1
    clinical = clinical_report(store, from_date="2026-01-01", to_date="2026-01-31")
    assert clinical["visits_by_status"] == {"open": 1}
    assert clinical["top_diagnoses"] == [{"code": "M25.5", "total": 1}]
    vaccinations = vaccination_report(store, on_date="2026-01-05", within_days=30)
    assert vaccinations["overdue_count"] == 0
    assert vaccinations["due_soon_count"] == 1
    assert vaccination_report(store, on_date="2026-02-01")["overdue_count"] == 1
    summary = operations_summary(store, on_date="2026-01-05")
    assert summary["animals_boarding"] == 1
    assert summary["revenue"] == "40.00"
    assert summary["outstanding"] == "50.00"
    assert summary["owners_with_balances"] == 1
    assert summary["medicines_at_or_below_reorder"] == 1
    assert summary["appointments_by_status"] == {"checked_in": 1}


def test_period_validation(store: Store) -> None:
    with pytest.raises(ValidationError, match="before"):
        revenue_report(store, from_date="2026-02-01", to_date="2026-01-01")
    with pytest.raises(ValidationError, match="366"):
        utilisation_report(store, from_date="2025-01-01", to_date="2026-12-31")


def test_animal_nights_clip_to_the_period_and_skip_cancelled(
    store: Store, clinic: dict[str, int]
) -> None:
    kennel = create_kennel(store, actor=ACTOR, name="Ward B", capacity=3)
    first = reserve_stay(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kennel_id=int(kennel["id"]),
        starts_at="2026-01-03T09:00:00Z",
        ends_at="2026-01-06T09:00:00Z",
    )
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Miso", species="dog"
    )
    reserve_stay(
        store,
        actor=ACTOR,
        animal_id=int(other["id"]),
        kennel_id=int(kennel["id"]),
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-08T09:00:00Z",
    )
    # Clipped to 5-6 Jan: first stay contributes the night of the 5th,
    # second the nights of the 5th and 6th.
    clipped = utilisation_report(store, from_date="2026-01-05", to_date="2026-01-06")
    assert clipped["by_kennel"][0]["animal_nights"] == 3
    assert clipped["by_kennel"][0]["stays"] == 2
    # The whole span counts every night of both stays: 3 + 3.
    whole = utilisation_report(store, from_date="2026-01-03", to_date="2026-01-08")
    assert whole["by_kennel"][0]["animal_nights"] == 6
    change_stay_status(store, actor=ACTOR, stay_id=int(first["id"]), new_status="cancelled")
    after = utilisation_report(store, from_date="2026-01-03", to_date="2026-01-08")
    assert after["by_kennel"][0]["animal_nights"] == 3
    assert after["by_kennel"][0]["stays"] == 1


def test_reporting_result_key_pins(store: Store, clinic: dict[str, int]) -> None:
    from pawkeeper.communication_reports import communication_summary
    from pawkeeper.reporting_daily import daily_summary, occupancy
    from pawkeeper.results_reporting import (
        ClinicalReport,
        CommunicationSummary,
        DailySummary,
        KennelOccupancy,
        OperationsSummary,
        OutstandingBalance,
        RevenueByDay,
        RevenueByMethod,
        RevenueReport,
        UtilisationReport,
        VaccinationReport,
        VetUtilisation,
    )
    from pawkeeper.surgery_reporting import surgery_report

    scenario(store, clinic)
    revenue = revenue_report(store, from_date="2026-01-01", to_date="2026-01-31")
    assert set(revenue) == set(RevenueReport.__annotations__)
    assert set(revenue["by_method"][0]) == set(RevenueByMethod.__annotations__)
    assert set(revenue["by_day"][0]) == set(RevenueByDay.__annotations__)
    balances = outstanding_balances(store)
    assert balances and set(balances[0]) == set(OutstandingBalance.__annotations__)
    utilisation = utilisation_report(store, from_date="2026-01-01", to_date="2026-01-31")
    assert set(utilisation) == set(UtilisationReport.__annotations__)
    assert set(utilisation["by_veterinarian"][0]) == set(VetUtilisation.__annotations__)
    clinical = clinical_report(store, from_date="2026-01-01", to_date="2026-01-31")
    assert set(clinical) == set(ClinicalReport.__annotations__)
    vaccinations = vaccination_report(store, on_date="2026-01-05")
    assert set(vaccinations) == set(VaccinationReport.__annotations__)
    summary = operations_summary(store, on_date="2026-01-05")
    assert set(summary) == set(OperationsSummary.__annotations__)
    daily = daily_summary(store, on_date="2026-01-05")
    assert set(daily) == set(DailySummary.__annotations__)
    kennels = occupancy(store, on_date="2026-01-05")
    assert kennels and set(kennels[0]) == set(KennelOccupancy.__annotations__)
    surgery = surgery_report(store, from_date="2026-01-01", to_date="2026-01-31")
    assert surgery["by_theatre"] == []
    comms = communication_summary(store)
    assert set(comms) == set(CommunicationSummary.__annotations__)
