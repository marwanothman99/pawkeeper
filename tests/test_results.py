"""Typed result shapes pin the exact runtime payload keys.

The domain returns plain dicts; these assertions tie each dict's key
set to its declared ``TypedDict`` so a SELECT list and its shape
cannot drift apart silently, and JSON/text rendering is unchanged.
"""

from __future__ import annotations

import json

from pawkeeper.billing import add_invoice_line, create_invoice, invoice_detail, issue_invoice
from pawkeeper.boarding import create_kennel, reserve_stay
from pawkeeper.care_plans import complete_care_plan, create_care_plan
from pawkeeper.clinical import add_diagnosis, add_treatment, open_visit, visit_record
from pawkeeper.nutrition import create_nutrition_plan
from pawkeeper.nutrition_progress import overdue_reviews, plan_progress, review_nutrition_plan
from pawkeeper.nutrition_weights import record_weight
from pawkeeper.payments import issue_credit_note, record_payment, record_refund
from pawkeeper.prices import create_price_item
from pawkeeper.registry import get_animal, get_owner, get_room, get_staff
from pawkeeper.results import (
    Animal,
    Appointment,
    CarePlan,
    CarePlanEvent,
    Diagnosis,
    Owner,
    Room,
    StaffMember,
    Treatment,
    Vaccination,
    VaccinationDue,
    Visit,
    WaitlistEntry,
)
from pawkeeper.results_finance import (
    CreditNote,
    Invoice,
    InvoiceDetail,
    InvoiceLine,
    InvoicePayment,
    Payment,
    PriceItem,
    Refund,
)
from pawkeeper.results_nutrition import (
    NutritionPlan,
    OverdueReview,
    PlanProgress,
    PlanReview,
    PlanReviewResult,
    WeightEntry,
)
from pawkeeper.results_services import (
    BoardingStay,
    Kennel,
    PackageExpiry,
    PackagePurchase,
    ServiceArea,
    ServiceBooking,
    ServiceOccupancy,
    ServicePackage,
)
from pawkeeper.service_bookings import book_service
from pawkeeper.service_occupancy import service_occupancy
from pawkeeper.service_purchases import buy_package, expire_package_purchases
from pawkeeper.services import create_service_area, create_service_package
from pawkeeper.store import Store
from pawkeeper.vaccinations import record_vaccination, vaccinations_due
from pawkeeper.waitlist import add_waitlist_entry
from tests.conftest import ACTOR, book_clinic_appointment


def test_registry_and_scheduling_result_keys(store: Store, clinic: dict[str, int]) -> None:
    assert set(get_owner(store, clinic["owner_id"])) == set(Owner.__annotations__)
    animal = get_animal(store, clinic["animal_id"])
    assert set(animal) == set(Animal.__annotations__)
    assert animal["neutered"] is True
    staff = get_staff(store, clinic["veterinarian_id"])
    assert set(staff) == set(StaffMember.__annotations__)
    assert staff["active"] is True
    assert set(get_room(store, clinic["room_id"])) == set(Room.__annotations__)
    appointment = book_clinic_appointment(store, clinic)
    assert set(appointment) == set(Appointment.__annotations__)
    entry = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-01-06T09:00:00Z",
        latest_at="2026-01-06T17:00:00Z",
        reason="checkup",
    )
    assert set(entry) == set(WaitlistEntry.__annotations__)
    assert json.loads(json.dumps(appointment)) == appointment


def test_clinical_result_keys(store: Store, clinic: dict[str, int]) -> None:
    visit = open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at="2026-01-05T10:05:00Z",
        presenting_complaint="limp",
    )
    assert set(visit) == set(Visit.__annotations__)
    diagnosis = add_diagnosis(
        store, actor=ACTOR, visit_id=visit["id"], code="M25.5", description="joint pain"
    )
    assert set(diagnosis) == set(Diagnosis.__annotations__)
    treatment = add_treatment(
        store, actor=ACTOR, visit_id=visit["id"], kind="imaging", description="radiograph"
    )
    assert set(treatment) == set(Treatment.__annotations__)
    record = visit_record(store, visit["id"])
    assert set(record) == {"visit", "diagnoses", "treatments"}
    assert set(record["diagnoses"][0]) == set(Diagnosis.__annotations__)
    assert set(record["treatments"][0]) == set(Treatment.__annotations__)

    vaccination = record_vaccination(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        vaccine="rabies",
        administered_on="2026-01-05",
        interval_days=365,
        administered_by=clinic["veterinarian_id"],
    )
    assert set(vaccination) == set(Vaccination.__annotations__)
    due = vaccinations_due(store, on_or_before="2027-01-05")
    assert set(due[0]) == set(VaccinationDue.__annotations__)

    plan = create_care_plan(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kind="other",
        name="dental check",
        interval_days=90,
        starts_on="2026-02-01",
    )
    assert set(plan) == set(CarePlan.__annotations__)
    completion = complete_care_plan(
        store, actor=ACTOR, plan_id=plan["id"], completed_on="2026-02-01"
    )
    assert set(completion) == {"plan", "event"}
    assert set(completion["event"]) == set(CarePlanEvent.__annotations__)


def test_finance_result_keys(store: Store, clinic: dict[str, int]) -> None:
    price = create_price_item(
        store, actor=ACTOR, code="CONSULT", name="Consultation", unit_price="10.00"
    )
    assert set(price) == set(PriceItem.__annotations__)
    assert price["active"] is True
    assert price["unit_price"] == "10.00"
    invoice = create_invoice(store, actor=ACTOR, owner_id=clinic["owner_id"])
    assert set(invoice) == set(Invoice.__annotations__)
    line = add_invoice_line(
        store, actor=ACTOR, invoice_id=invoice["id"], price_code="CONSULT", quantity=1
    )
    assert set(line) == set(InvoiceLine.__annotations__)
    issue_invoice(store, actor="manager", invoice_id=invoice["id"])
    paid = record_payment(
        store, actor="cashier", invoice_id=invoice["id"], amount="10.00", method="card"
    )
    assert set(paid) == set(InvoicePayment.__annotations__)
    issue_credit_note(
        store, actor="manager", invoice_id=invoice["id"], amount="2.00", reason="goodwill"
    )
    record_refund(store, actor="cashier", invoice_id=invoice["id"], amount="2.00", method="card")
    detail = invoice_detail(store, invoice["id"])
    assert set(detail) == set(InvoiceDetail.__annotations__)
    assert set(detail["invoice"]) == set(Invoice.__annotations__)
    assert set(detail["lines"][0]) == set(InvoiceLine.__annotations__)
    assert set(detail["payments"][0]) == set(Payment.__annotations__)
    assert set(detail["credit_notes"][0]) == set(CreditNote.__annotations__)
    assert set(detail["refunds"][0]) == set(Refund.__annotations__)
    assert json.loads(json.dumps(detail)) == detail


def test_boarding_and_service_result_keys(store: Store, clinic: dict[str, int]) -> None:
    kennel = create_kennel(store, actor=ACTOR, name="Kennel 1", capacity=2)
    assert set(kennel) == set(Kennel.__annotations__)
    assert kennel["isolation"] is False
    stay = reserve_stay(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kennel_id=kennel["id"],
        starts_at="2026-01-10T09:00:00Z",
        ends_at="2026-01-12T09:00:00Z",
    )
    assert set(stay) == set(BoardingStay.__annotations__)
    area = create_service_area(store, actor=ACTOR, name="Grooming 1", kind="grooming", capacity=3)
    assert set(area) == set(ServiceArea.__annotations__)
    assert area["active"] is True
    package = create_service_package(
        store,
        actor=ACTOR,
        code="GROOM5",
        name="Five grooms",
        kind="grooming",
        sessions_total=5,
        validity_days=30,
    )
    assert set(package) == set(ServicePackage.__annotations__)
    purchase = buy_package(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        package_code="GROOM5",
        purchased_on="2026-01-01",
    )
    assert set(purchase) == set(PackagePurchase.__annotations__)
    assert purchase["sessions_remaining"] == 5
    booking = book_service(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        area_id=area["id"],
        starts_at="2026-01-06T09:00:00Z",
        ends_at="2026-01-06T10:00:00Z",
        package_purchase_id=purchase["id"],
    )
    assert set(booking) == set(ServiceBooking.__annotations__)
    occupancy = service_occupancy(store, on_date="2026-01-06")
    assert set(occupancy[0]) == set(ServiceOccupancy.__annotations__)
    expiry = expire_package_purchases(store, actor=ACTOR, as_of="2026-03-01")
    assert set(expiry) == set(PackageExpiry.__annotations__)
    assert expiry["expired"] == 1
    assert json.loads(json.dumps(booking)) == booking


def test_nutrition_result_keys(store: Store, clinic: dict[str, int]) -> None:
    plan = create_nutrition_plan(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        goal="lose",
        start_weight_grams=8200,
        target_weight_grams=7500,
        daily_kcal=300,
        food_name="Satiety",
        grams_per_day=80,
        starts_on="2026-01-05",
        review_on="2026-02-01",
    )
    assert set(plan) == set(NutritionPlan.__annotations__)
    entry = record_weight(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        recorded_on="2026-01-05",
        weight_grams=8200,
    )
    assert set(entry) == set(WeightEntry.__annotations__)
    record_weight(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        recorded_on="2026-01-19",
        weight_grams=8000,
    )
    progress = plan_progress(store, plan_id=plan["id"], as_of="2026-01-20")
    assert set(progress) == set(PlanProgress.__annotations__)
    overdue = overdue_reviews(store, as_of="2026-02-10")
    assert set(overdue[0]) == set(OverdueReview.__annotations__)
    assert overdue[0]["days_overdue"] == 9
    reviewed = review_nutrition_plan(
        store,
        actor=ACTOR,
        plan_id=plan["id"],
        reviewer_id=clinic["veterinarian_id"],
        reviewed_on="2026-02-02",
        decision="continue",
        next_review_on="2026-03-01",
    )
    assert set(reviewed) == set(PlanReviewResult.__annotations__)
    assert set(reviewed["plan"]) == set(NutritionPlan.__annotations__)
    assert set(reviewed["review"]) == set(PlanReview.__annotations__)
    assert json.loads(json.dumps(progress)) == progress
