"""Grooming/daycare: areas, packages, purchases, bookings, CLI."""

from pathlib import Path

import pytest
from tests.conftest import ACTOR, ok_json_as, raw_sql, run_cli_as

from vetora.branches import create_branch, deactivate_branch
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.prices import create_price_item
from vetora.registry import create_animal
from vetora.service_bookings import book_service, change_booking_status, list_service_bookings
from vetora.service_occupancy import service_occupancy
from vetora.service_purchases import (
    buy_package,
    cancel_package_purchase,
    expire_package_purchases,
    get_package_purchase,
    list_package_purchases,
)
from vetora.services import (
    create_service_area,
    create_service_package,
    get_service_area,
    list_service_areas,
    list_service_packages,
)
from vetora.store import Store
from vetora.transfer import export_entity
from vetora.transfer_import import import_entity

SLOT = {"starts_at": "2026-02-02T09:00:00Z", "ends_at": "2026-02-02T10:00:00Z"}


def make_area(store: Store, **overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "actor": ACTOR,
        "name": "Salon",
        "kind": "grooming",
        "capacity": 2,
    }
    values.update(overrides)
    return create_service_area(store, **values)  # type: ignore[arg-type]


def make_package(store: Store, **overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "actor": ACTOR,
        "code": "GROOM5",
        "name": "Five grooms",
        "kind": "grooming",
        "sessions_total": 5,
        "validity_days": 90,
    }
    values.update(overrides)
    return create_service_package(store, **values)  # type: ignore[arg-type]


def another_dog(store: Store, clinic: dict[str, int], name: str, weight: int | None = 6000) -> int:
    animal = create_animal(
        store,
        actor=ACTOR,
        owner_id=clinic["owner_id"],
        name=name,
        species="dog",
        weight_grams=weight,
    )
    return int(animal["id"])


def buy(store: Store, animal_id: int, **overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "actor": ACTOR,
        "animal_id": animal_id,
        "package_code": "GROOM5",
        "purchased_on": "2026-02-01",
    }
    values.update(overrides)
    return buy_package(store, **values)  # type: ignore[arg-type]


def test_area_and_package_validation_and_branch_scoping(
    store: Store, clinic: dict[str, int]
) -> None:
    area = make_area(store)
    assert area["branch_code"] == "MAIN" and area["active"] is True
    with pytest.raises(ConflictError, match="already has a service area"):
        make_area(store)
    create_branch(store, actor=ACTOR, code="NORTH", name="North site")
    north = make_area(store, branch="NORTH")  # same name, other branch: fine
    assert north["branch_code"] == "NORTH"
    assert [a["id"] for a in list_service_areas(store, branch="NORTH")] == [north["id"]]
    assert len(list_service_areas(store, kind="grooming")) == 2
    assert list_service_areas(store, kind="daycare") == []
    with pytest.raises(ValidationError, match="capacity"):
        make_area(store, name="Tiny", capacity=0)
    with pytest.raises(ValidationError, match="kind"):
        make_area(store, name="Pool", kind="swimming")
    with pytest.raises(ValidationError, match="max weight"):
        make_area(store, name="Heavy", max_weight_grams=0)
    create_price_item(store, actor=ACTOR, code="GROOM", name="Groom", unit_price="40.00")
    package = make_package(store, price_code="groom")
    assert package["code"] == "GROOM5" and package["price_code"] == "GROOM"
    with pytest.raises(ConflictError, match="already exists"):
        make_package(store)
    with pytest.raises(ValidationError, match="sessions total"):
        make_package(store, code="ZERO", sessions_total=0)
    with pytest.raises(ValidationError, match="validity days"):
        make_package(store, code="FOREVER", validity_days=0)
    with pytest.raises(NotFoundError, match="price code"):
        make_package(store, code="NOPRICE", price_code="MISSING")
    assert [p["code"] for p in list_service_packages(store, active_only=True)] == ["GROOM5"]


def test_purchase_expiry_derivation_and_cancel_rules(store: Store, clinic: dict[str, int]) -> None:
    make_package(store, sessions_total=2, validity_days=30)
    purchase = buy(store, clinic["animal_id"])
    # Validity counts the purchase day: 1 Feb + 30 days ends 2 Mar.
    assert purchase["expires_on"] == "2026-03-02"
    assert purchase["sessions_remaining"] == 2 and purchase["status"] == "active"
    with pytest.raises(InvalidStateError, match="segregation"):
        cancel_package_purchase(store, actor=ACTOR, purchase_id=int(purchase["id"]))
    cancelled = cancel_package_purchase(store, actor="manager", purchase_id=int(purchase["id"]))
    assert cancelled["status"] == "cancelled"
    with pytest.raises(InvalidStateError, match="only an active"):
        cancel_package_purchase(store, actor="manager", purchase_id=int(purchase["id"]))
    make_package(store, code="OLD", name="Old", validity_days=10)
    stale = buy(store, clinic["animal_id"], package_code="OLD", purchased_on="2026-01-01")
    result = expire_package_purchases(store, actor=ACTOR, as_of="2026-01-11")
    assert result == {"as_of": "2026-01-11", "expired": 1, "purchase_ids": [stale["id"]]}
    assert get_package_purchase(store, int(stale["id"]))["status"] == "expired"
    assert expire_package_purchases(store, actor=ACTOR, as_of="2026-01-11")["expired"] == 0
    listed = list_package_purchases(store, animal_id=clinic["animal_id"], status="expired")
    assert [p["id"] for p in listed] == [stale["id"]]
    inactive = make_package(store, code="RETIRED", name="Retired", active=False)
    assert inactive["active"] is False
    with pytest.raises(InvalidStateError, match="inactive"):
        buy(store, clinic["animal_id"], package_code="RETIRED")
    with pytest.raises(NotFoundError, match="package code"):
        buy(store, clinic["animal_id"], package_code="NOPE")


def test_capacity_half_open_and_animal_double_booking(store: Store, clinic: dict[str, int]) -> None:
    area = make_area(store, capacity=2)
    daycare = make_area(store, name="Play yard", kind="daycare", capacity=5)
    first = book_service(
        store, actor=ACTOR, animal_id=clinic["animal_id"], area_id=int(area["id"]), **SLOT
    )
    dog2 = another_dog(store, clinic, "Pepper")
    book_service(store, actor=ACTOR, animal_id=dog2, area_id=int(area["id"]), **SLOT)
    dog3 = another_dog(store, clinic, "Mochi")
    with pytest.raises(ConflictError, match="full"):
        book_service(store, actor=ACTOR, animal_id=dog3, area_id=int(area["id"]), **SLOT)
    # Same animal, other area, overlapping: refused across areas.
    with pytest.raises(ConflictError, match="already booked"):
        book_service(
            store, actor=ACTOR, animal_id=clinic["animal_id"], area_id=int(daycare["id"]), **SLOT
        )
    # Half-open: starting exactly when the full window ends is fine.
    adjacent = book_service(
        store,
        actor=ACTOR,
        animal_id=dog3,
        area_id=int(area["id"]),
        starts_at="2026-02-02T10:00:00Z",
        ends_at="2026-02-02T11:00:00Z",
    )
    assert adjacent["status"] == "booked"
    # Cancelling frees capacity; no-show frees it too.
    change_booking_status(store, actor=ACTOR, booking_id=int(first["id"]), new_status="cancelled")
    freed = book_service(store, actor=ACTOR, animal_id=dog3, area_id=int(area["id"]), **SLOT)
    change_booking_status(store, actor=ACTOR, booking_id=int(freed["id"]), new_status="no_show")
    book_service(store, actor=ACTOR, animal_id=dog3, area_id=int(area["id"]), **SLOT)
    rows = list_service_bookings(store, area_id=int(area["id"]), overlapping_date="2026-02-02")
    assert len(rows) == 5
    assert list_service_bookings(store, branch="MAIN", status="no_show")[0]["id"] == freed["id"]


def test_weight_duration_and_inactive_refusals(store: Store, clinic: dict[str, int]) -> None:
    small = make_area(store, name="Small dogs", capacity=1, max_weight_grams=5000)
    with pytest.raises(ValidationError, match="over area"):
        book_service(
            store, actor=ACTOR, animal_id=clinic["animal_id"], area_id=int(small["id"]), **SLOT
        )
    unweighed = another_dog(store, clinic, "Ghost", weight=None)
    with pytest.raises(ValidationError, match="no recorded weight"):
        book_service(store, actor=ACTOR, animal_id=unweighed, area_id=int(small["id"]), **SLOT)
    area = make_area(store)
    with pytest.raises(ValidationError, match="after starts"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(area["id"]),
            starts_at=SLOT["ends_at"],
            ends_at=SLOT["starts_at"],
        )
    with pytest.raises(ValidationError, match="at least 15"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(area["id"]),
            starts_at="2026-02-02T09:00:00Z",
            ends_at="2026-02-02T09:10:00Z",
        )
    with pytest.raises(ValidationError, match="at most 72"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(area["id"]),
            starts_at="2026-02-02T09:00:00Z",
            ends_at="2026-02-06T09:00:00Z",
        )
    closed = make_area(store, name="Closed", active=False)
    with pytest.raises(InvalidStateError, match="inactive"):
        book_service(
            store, actor=ACTOR, animal_id=clinic["animal_id"], area_id=int(closed["id"]), **SLOT
        )


def test_package_booking_rules_and_session_consumed_once(
    store: Store, clinic: dict[str, int]
) -> None:
    area = make_area(store)
    daycare = make_area(store, name="Play yard", kind="daycare", capacity=5)
    make_package(store, sessions_total=1, validity_days=30)
    purchase = buy(store, clinic["animal_id"])
    purchase_id = int(purchase["id"])
    with pytest.raises(ValidationError, match="is for grooming"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(daycare["id"]),
            package_purchase_id=purchase_id,
            **SLOT,
        )
    dog2 = another_dog(store, clinic, "Pepper")
    with pytest.raises(ValidationError, match="belongs to animal"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=dog2,
            area_id=int(area["id"]),
            package_purchase_id=purchase_id,
            **SLOT,
        )
    with pytest.raises(ValidationError, match="before the package"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(area["id"]),
            package_purchase_id=purchase_id,
            starts_at="2026-01-15T09:00:00Z",
            ends_at="2026-01-15T10:00:00Z",
        )
    with pytest.raises(InvalidStateError, match="expired on"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(area["id"]),
            package_purchase_id=purchase_id,
            starts_at="2026-03-03T09:00:00Z",
            ends_at="2026-03-03T10:00:00Z",
        )
    booking = book_service(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        area_id=int(area["id"]),
        package_purchase_id=purchase_id,
        **SLOT,
    )
    # The one session is reserved: a second pending booking refuses,
    # and the purchase cannot be cancelled under its pending booking.
    with pytest.raises(InvalidStateError, match="no sessions left"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(area["id"]),
            package_purchase_id=purchase_id,
            starts_at="2026-02-03T09:00:00Z",
            ends_at="2026-02-03T10:00:00Z",
        )
    with pytest.raises(InvalidStateError, match="pending"):
        cancel_package_purchase(store, actor="manager", purchase_id=purchase_id)
    change_booking_status(
        store,
        actor=ACTOR,
        booking_id=int(booking["id"]),
        new_status="checked_in",
        at="2026-02-02T09:01:00Z",
    )
    assert get_package_purchase(store, purchase_id)["sessions_used"] == 0
    with pytest.raises(ValidationError, match="before check-in"):
        change_booking_status(
            store,
            actor=ACTOR,
            booking_id=int(booking["id"]),
            new_status="completed",
            at="2026-02-02T08:59:00Z",
        )
    done = change_booking_status(
        store,
        actor=ACTOR,
        booking_id=int(booking["id"]),
        new_status="completed",
        at="2026-02-02T09:50:00Z",
    )
    assert done["completed_at"] == "2026-02-02T09:50:00Z"
    spent = get_package_purchase(store, purchase_id)
    assert spent["sessions_used"] == 1 and spent["status"] == "exhausted"
    # Exactly once: completing or cancelling a completed booking refuses.
    for target in ("completed", "cancelled", "checked_in", "no_show"):
        with pytest.raises(InvalidStateError, match="cannot become"):
            change_booking_status(
                store, actor=ACTOR, booking_id=int(booking["id"]), new_status=target
            )
    assert get_package_purchase(store, purchase_id)["sessions_used"] == 1
    with pytest.raises(InvalidStateError, match="exhausted"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(area["id"]),
            package_purchase_id=purchase_id,
            starts_at="2026-02-04T09:00:00Z",
            ends_at="2026-02-04T10:00:00Z",
        )
    with pytest.raises(InvalidStateError, match="only an active"):
        cancel_package_purchase(store, actor="manager", purchase_id=purchase_id)
    # A partly used but still active purchase cannot be cancelled either.
    make_package(store, code="GROOM2", name="Two grooms", sessions_total=2)
    partly = buy(store, clinic["animal_id"], package_code="GROOM2")
    second = book_service(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        area_id=int(area["id"]),
        package_purchase_id=int(partly["id"]),
        starts_at="2026-02-05T09:00:00Z",
        ends_at="2026-02-05T10:00:00Z",
    )
    change_booking_status(
        store,
        actor=ACTOR,
        booking_id=int(second["id"]),
        new_status="checked_in",
        at="2026-02-05T09:01:00Z",
    )
    change_booking_status(
        store,
        actor=ACTOR,
        booking_id=int(second["id"]),
        new_status="completed",
        at="2026-02-05T09:50:00Z",
    )
    with pytest.raises(InvalidStateError, match="partly used"):
        cancel_package_purchase(store, actor="manager", purchase_id=int(partly["id"]))


def test_expired_and_cancelled_purchase_refuse_booking(
    store: Store, clinic: dict[str, int]
) -> None:
    area = make_area(store)
    make_package(store, validity_days=10)
    expired = buy(store, clinic["animal_id"], purchased_on="2026-01-01")
    expire_package_purchases(store, actor=ACTOR, as_of="2026-02-01")
    with pytest.raises(InvalidStateError, match="expired"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(area["id"]),
            package_purchase_id=int(expired["id"]),
            starts_at="2026-01-05T09:00:00Z",
            ends_at="2026-01-05T10:00:00Z",
        )
    cancelled = buy(store, clinic["animal_id"])
    cancel_package_purchase(store, actor="manager", purchase_id=int(cancelled["id"]))
    with pytest.raises(InvalidStateError, match="cancelled"):
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=int(area["id"]),
            package_purchase_id=int(cancelled["id"]),
            **SLOT,
        )


def test_occupancy_peak_and_branch_deactivation_guard(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North site")
    area = make_area(store, capacity=4, branch="NORTH")
    dog2 = another_dog(store, clinic, "Pepper")
    book_service(store, actor=ACTOR, animal_id=clinic["animal_id"], area_id=int(area["id"]), **SLOT)
    book_service(
        store,
        actor=ACTOR,
        animal_id=dog2,
        area_id=int(area["id"]),
        starts_at="2026-02-02T09:30:00Z",
        ends_at="2026-02-02T10:30:00Z",
    )
    book_service(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        area_id=int(area["id"]),
        starts_at="2026-02-02T10:00:00Z",
        ends_at="2026-02-02T11:00:00Z",
    )
    report = service_occupancy(store, on_date="2026-02-02", branch="NORTH")
    assert report[0]["bookings"] == 3
    assert report[0]["peak_concurrent"] == 2  # back-to-back never stacks
    assert report[0]["utilisation_percent"] == 50.0
    assert service_occupancy(store, on_date="2026-02-03")[0]["peak_concurrent"] == 0
    # A future booking blocks deactivating its branch.
    book_service(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        area_id=int(area["id"]),
        starts_at="2999-02-02T09:00:00Z",
        ends_at="2999-02-02T10:00:00Z",
    )
    with pytest.raises(InvalidStateError, match="service booking"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    counts = health_report(store)["counts"]
    assert counts["service_areas"] == 1 and counts["service_bookings"] == 4


def test_transfer_round_trip_and_export_only_history(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    make_area(store, max_weight_grams=30000)
    make_package(store)
    purchase = buy(store, clinic["animal_id"])
    book_service(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        area_id=1,
        package_purchase_id=int(purchase["id"]),
        **SLOT,
    )
    for entity in ("service_areas", "service_packages", "package_purchases", "service_bookings"):
        out = tmp_path / f"{entity}.json"
        result = export_entity(store, entity=entity, export_format="json", out_path=str(out))
        assert result["rows"] == 1
    with Store(tmp_path / "other.db") as other:
        for entity in ("service_areas", "service_packages"):
            outcome = import_entity(
                other,
                actor=ACTOR,
                entity=entity,
                import_format="json",
                in_path=str(tmp_path / f"{entity}.json"),
            )
            assert outcome["imported"] == 1 and outcome["failed"] == 0
        assert list_service_areas(other)[0]["max_weight_grams"] == 30000
        assert list_service_packages(other)[0]["code"] == "GROOM5"
        with pytest.raises(ValidationError, match="not importable"):
            import_entity(
                other,
                actor=ACTOR,
                entity="service_bookings",
                import_format="json",
                in_path=str(tmp_path / "service_bookings.json"),
            )


def test_services_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    assert run_cli_as(db, ACTOR, "init") == 0
    capsys.readouterr()
    owner = ok_json_as(
        db, ACTOR, capsys, "owner", "add", "--name", "Ada", "--email", "ada@example.com"
    )
    animal = ok_json_as(
        db,
        ACTOR,
        capsys,
        "animal",
        "add",
        "--owner-id",
        str(owner["id"]),  # type: ignore[index]
        "--name",
        "Biscuit",
        "--species",
        "dog",
        "--weight-grams",
        "8200",
    )
    area = ok_json_as(
        db,
        ACTOR,
        capsys,
        "service-area",
        "add",
        "--name",
        "Salon",
        "--kind",
        "grooming",
        "--capacity",
        "1",
    )
    assert area["kind"] == "grooming"  # type: ignore[index]
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "package",
        "add",
        "--code",
        "GROOM5",
        "--name",
        "Five grooms",
        "--kind",
        "grooming",
        "--sessions",
        "5",
        "--validity-days",
        "90",
    )
    purchase = ok_json_as(
        db,
        ACTOR,
        capsys,
        "package-purchase",
        "buy",
        "--animal-id",
        str(animal["id"]),  # type: ignore[index]
        "--package-code",
        "GROOM5",
        "--purchased-on",
        "2026-02-01",
    )
    booking = ok_json_as(
        db,
        ACTOR,
        capsys,
        "service-booking",
        "book",
        "--animal-id",
        str(animal["id"]),  # type: ignore[index]
        "--area-id",
        str(area["id"]),  # type: ignore[index]
        "--starts-at",
        SLOT["starts_at"],
        "--ends-at",
        SLOT["ends_at"],
        "--package-purchase-id",
        str(purchase["id"]),  # type: ignore[index]
    )
    # Capacity 1: a second overlapping booking is a conflict (exit 1).
    assert (
        run_cli_as(
            db,
            ACTOR,
            "service-booking",
            "book",
            "--animal-id",
            str(animal["id"]),  # type: ignore[index]
            "--area-id",
            str(area["id"]),  # type: ignore[index]
            "--starts-at",
            SLOT["starts_at"],
            "--ends-at",
            SLOT["ends_at"],
        )
        == 1
    )
    capsys.readouterr()
    assert run_cli_as(db, ACTOR, "service-booking", "check-in", str(booking["id"])) == 0  # type: ignore[index]
    assert run_cli_as(db, ACTOR, "service-booking", "complete", str(booking["id"])) == 0  # type: ignore[index]
    purchases = ok_json_as(db, ACTOR, capsys, "package-purchase", "list")
    assert purchases[0]["sessions_used"] == 1  # type: ignore[index]
    occupancy = ok_json_as(db, ACTOR, capsys, "service-area", "occupancy", "--date", "2026-02-02")
    assert occupancy[0]["utilisation_percent"] == 100.0  # type: ignore[index]
    bookings = ok_json_as(db, ACTOR, capsys, "service-booking", "list", "--status", "completed")
    assert len(bookings) == 1  # type: ignore[arg-type]
    # Bad input is exit 2, unknown ids exit 1.
    assert (
        run_cli_as(
            db,
            ACTOR,
            "service-booking",
            "book",
            "--animal-id",
            "1",
            "--area-id",
            "1",
            "--starts-at",
            "not-a-time",
            "--ends-at",
            SLOT["ends_at"],
        )
        == 2
    )
    assert run_cli_as(db, ACTOR, "service-booking", "cancel", "999") == 1


def test_lookup_limits_inactive_branch_and_forced_purchase_state(
    store: Store, clinic: dict[str, int]
) -> None:
    with pytest.raises(NotFoundError, match="service area 99"):
        get_service_area(store, 99)
    with pytest.raises(NotFoundError, match="package purchase 99"):
        get_package_purchase(store, 99)
    with pytest.raises(ValidationError, match="limit"):
        list_service_bookings(store, limit=0)
    with pytest.raises(ValidationError, match="limit"):
        list_package_purchases(store, limit=0)
    create_branch(store, actor=ACTOR, code="NORTH", name="North site")
    area = make_area(store, branch="NORTH")
    deactivate_branch(store, actor=ACTOR, ref="NORTH")
    with pytest.raises(InvalidStateError, match="inactive"):
        book_service(
            store, actor=ACTOR, animal_id=clinic["animal_id"], area_id=int(area["id"]), **SLOT
        )
    with pytest.raises(InvalidStateError, match="inactive"):
        make_area(store, name="Annex", branch="NORTH")
    # Completing after the expiry sweep still spends the reserved
    # session; a purchase forced cancelled underneath a checked-in
    # booking (only writable raw - the domain refuses that cancel)
    # refuses completion instead of spending.
    salon = make_area(store)
    make_package(store, sessions_total=2, validity_days=10)
    purchase = buy(store, clinic["animal_id"], purchased_on="2026-01-01")
    booking = book_service(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        area_id=int(salon["id"]),
        package_purchase_id=int(purchase["id"]),
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-05T10:00:00Z",
    )
    change_booking_status(
        store,
        actor=ACTOR,
        booking_id=int(booking["id"]),
        new_status="checked_in",
        at="2026-01-05T09:01:00Z",
    )
    expire_package_purchases(store, actor=ACTOR, as_of="2026-02-01")
    change_booking_status(
        store,
        actor=ACTOR,
        booking_id=int(booking["id"]),
        new_status="completed",
        at="2026-01-05T09:50:00Z",
    )
    spent = get_package_purchase(store, int(purchase["id"]))
    assert spent["sessions_used"] == 1 and spent["status"] == "expired"
    second = buy(store, clinic["animal_id"], purchased_on="2026-02-01")
    booking2 = book_service(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        area_id=int(salon["id"]),
        package_purchase_id=int(second["id"]),
        **SLOT,
    )
    change_booking_status(
        store,
        actor=ACTOR,
        booking_id=int(booking2["id"]),
        new_status="checked_in",
        at="2026-02-02T09:01:00Z",
    )
    raw_sql(
        store,
        "UPDATE package_purchases SET status = 'cancelled' WHERE id = ?",
        (int(second["id"]),),
    )
    with pytest.raises(InvalidStateError, match="cannot spend"):
        change_booking_status(
            store,
            actor=ACTOR,
            booking_id=int(booking2["id"]),
            new_status="completed",
            at="2026-02-02T09:50:00Z",
        )
