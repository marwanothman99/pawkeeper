"""Insurers and policies: terms, exclusions and status lifecycle."""

from __future__ import annotations

import pytest
from tests.conftest import ACTOR

from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.insurance import (
    add_exclusion,
    create_insurer,
    create_policy,
    deactivate_insurer,
    get_insurer,
    get_policy,
    list_insurers,
    list_policies,
    policy_detail,
    set_policy_status,
)
from vetora.results_insurance import (
    ExclusionAdded,
    Insurer,
    Policy,
    PolicyDetail,
    PolicyExclusion,
    PolicyUsage,
)
from vetora.store import Store


def make_policy(store: Store, clinic: dict[str, int], **overrides: object) -> dict[str, object]:
    insurer = create_insurer(
        store,
        actor=ACTOR,
        name=str(overrides.pop("insurer_name", "PetCover")),
        email="claims@petcover.example",
    )
    terms: dict[str, object] = {
        "actor": ACTOR,
        "insurer_id": insurer["id"],
        "animal_id": clinic["animal_id"],
        "policy_number": "PC-100",
        "coverage_percent": 80,
        "annual_limit": "5000.00",
        "deductible": "100.00",
        "excess": "25.00",
        "copay_percent": 10,
        "starts_on": "2026-01-01",
        "ends_on": "2026-12-31",
        "exclusion_codes": ("e11",),
        "exclusion_texts": ("dental",),
    }
    terms.update(overrides)
    return create_policy(store, **terms)  # type: ignore[arg-type]


def bare_policy(store: Store, clinic: dict[str, int], insurer_id: int, number: str) -> object:
    return create_policy(
        store,
        actor=ACTOR,
        insurer_id=insurer_id,
        animal_id=clinic["animal_id"],
        policy_number=number,
        coverage_percent=50,
        annual_limit="100.00",
        starts_on="2026-01-01",
        ends_on="2026-12-31",
    )


def test_insurer_and_policy_terms_round_trip(store: Store, clinic: dict[str, int]) -> None:
    detail = make_policy(store, clinic)
    policy = detail["policy"]  # type: ignore[assignment]
    assert policy["annual_limit"] == "5000.00"  # type: ignore[index]
    assert policy["deductible_cents"] == 10000  # type: ignore[index]
    assert policy["status"] == "active"  # type: ignore[index]
    patterns = {(row["kind"], row["pattern"]) for row in detail["exclusions"]}  # type: ignore[union-attr]
    assert patterns == {("diagnosis_code", "E11"), ("text", "dental")}
    assert detail["usage"] == {  # type: ignore[comparison-overlap]
        "claims": 0,
        "committed_cents": 0,
        "deductible_applied_cents": 0,
    }
    assert set(detail) == set(PolicyDetail.__annotations__)
    assert set(policy) == set(Policy.__annotations__)
    assert set(detail["exclusions"][0]) == set(PolicyExclusion.__annotations__)
    assert set(detail["usage"]) == set(PolicyUsage.__annotations__)
    assert set(get_insurer(store, policy["insurer_id"])) == set(Insurer.__annotations__)
    assert [row["name"] for row in list_insurers(store)] == ["PetCover"]
    assert list_policies(store, animal_id=clinic["animal_id"])[0]["policy_number"] == "PC-100"
    assert list_policies(store, status="lapsed") == []


def test_policy_number_unique_per_insurer_only(store: Store, clinic: dict[str, int]) -> None:
    detail = make_policy(store, clinic)
    insurer_id = detail["policy"]["insurer_id"]  # type: ignore[index]
    with pytest.raises(ConflictError, match="already has policy number"):
        bare_policy(store, clinic, int(insurer_id), "PC-100")
    other = create_insurer(store, actor=ACTOR, name="AnimalShield")
    same_number = bare_policy(store, clinic, int(other["id"]), "PC-100")
    assert same_number["policy"]["insurer_name"] == "AnimalShield"  # type: ignore[index,union-attr]
    with pytest.raises(ConflictError, match="already exists"):
        create_insurer(store, actor=ACTOR, name="PetCover")


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"coverage_percent": 0}, "coverage percent"),
        ({"coverage_percent": 101}, "coverage percent"),
        ({"copay_percent": 100}, "co-pay percent"),
        ({"annual_limit": "0"}, "annual limit must be positive"),
        ({"deductible": "-1.00"}, "deductible"),
        ({"excess": "1.005"}, "excess"),
        ({"ends_on": "2025-12-31"}, "must not be before"),
        ({"starts_on": "2026-02-30"}, "starts on"),
    ],
)
def test_policy_terms_validated(
    store: Store, clinic: dict[str, int], overrides: dict[str, object], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        make_policy(store, clinic, **overrides)


def test_policy_status_lifecycle_and_exclusions(store: Store, clinic: dict[str, int]) -> None:
    policy_id = int(make_policy(store, clinic)["policy"]["id"])  # type: ignore[index]
    with pytest.raises(ValidationError, match="needs a reason"):
        set_policy_status(store, actor=ACTOR, policy_id=policy_id, status="lapsed")
    lapsed = set_policy_status(
        store, actor=ACTOR, policy_id=policy_id, status="lapsed", reason="premium unpaid"
    )
    assert lapsed["status_reason"] == "premium unpaid"
    assert (
        set_policy_status(store, actor=ACTOR, policy_id=policy_id, status="active")["status"]
        == "active"
    )
    added = add_exclusion(
        store, actor=ACTOR, policy_id=policy_id, kind="diagnosis_code", pattern="m25.5"
    )
    assert added["pattern"] == "M25.5"
    assert set(added) == set(ExclusionAdded.__annotations__)
    with pytest.raises(ConflictError, match="already excludes"):
        add_exclusion(
            store, actor=ACTOR, policy_id=policy_id, kind="diagnosis_code", pattern="M25.5"
        )
    set_policy_status(store, actor=ACTOR, policy_id=policy_id, status="cancelled", reason="sold")
    with pytest.raises(InvalidStateError, match="cannot become"):
        set_policy_status(store, actor=ACTOR, policy_id=policy_id, status="active")
    with pytest.raises(InvalidStateError, match="cancelled and cannot change"):
        add_exclusion(store, actor=ACTOR, policy_id=policy_id, kind="text", pattern="skin")
    with pytest.raises(NotFoundError, match="policy 999"):
        get_policy(store, 999)
    assert policy_detail(store, policy_id)["policy"]["status"] == "cancelled"  # type: ignore[index]


def test_deactivate_insurer_guards(store: Store, clinic: dict[str, int]) -> None:
    detail = make_policy(store, clinic)
    insurer_id = int(detail["policy"]["insurer_id"])  # type: ignore[index]
    assert deactivate_insurer(store, actor=ACTOR, insurer_id=insurer_id)["active"] is False
    assert list_insurers(store) == []
    assert len(list_insurers(store, include_inactive=True)) == 1
    with pytest.raises(InvalidStateError, match="already inactive"):
        deactivate_insurer(store, actor=ACTOR, insurer_id=insurer_id)
    with pytest.raises(InvalidStateError, match="is inactive"):
        bare_policy(store, clinic, insurer_id, "PC-200")
