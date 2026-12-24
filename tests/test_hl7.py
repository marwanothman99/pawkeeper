"""HL7-style messages: generation, escaping, parser subset, fuzz."""

from __future__ import annotations

import random
import stat
import string
import sys
from contextlib import suppress
from pathlib import Path

import pytest

from pawkeeper.errors import ValidationError
from pawkeeper.hl7 import (
    animal_message,
    escape,
    export_animal_message,
    export_lab_message,
    lab_message,
    parse_message,
    unescape,
    validate_message_file,
)
from pawkeeper.lab import add_lab_result, collect_lab_sample, order_lab_test
from pawkeeper.registry import create_animal, create_owner
from pawkeeper.store import Store
from tests.conftest import ACTOR, run_cli_as
from tests.test_bundle import seed_record


def segment(parsed: dict, name: str) -> list[str]:
    return next(item["fields"] for item in parsed["segments"] if item["name"] == name)


def test_oru_message_carries_order_and_results(store: Store, clinic: dict[str, int]) -> None:
    seed_record(store, clinic)
    text = lab_message(store, 1)
    assert text == lab_message(store, 1)  # deterministic
    parsed = parse_message(text)
    assert parsed["message_type"] == "ORU^R01"
    assert [item["name"] for item in parsed["segments"]] == [
        "MSH",
        "PID",
        "NK1",
        "PV1",
        "ORC",
        "OBR",
        "OBX",
    ]
    pid = segment(parsed, "PID")
    assert pid[4] == "Biscuit"
    assert pid[34] == "dog"  # PID-35 species
    obr = segment(parsed, "OBR")
    assert obr[3].startswith("CBC")
    assert obr[24] == "F"  # OBR-25 final
    obx = segment(parsed, "OBX")
    assert obx[1] == "NM"
    assert obx[2] == "WBC"
    assert obx[4] == "15.2"
    assert obx[5] == "10^9/L"  # unescaped back to the reported unit
    assert obx[6] == "6-17"
    assert obx[7] == "N"


def test_adt_message_carries_animal_and_owner(store: Store, clinic: dict[str, int]) -> None:
    text = animal_message(store, clinic["animal_id"])
    parsed = parse_message(text)
    assert parsed["message_type"] == "ADT^A08"
    assert segment(parsed, "EVN")[0] == "A08"
    assert segment(parsed, "PID")[4] == "Biscuit"
    assert segment(parsed, "NK1")[1] == "Ada Lovelace"
    assert "ada@example.com" in segment(parsed, "NK1")[4]


def test_delimiters_in_names_escape_and_round_trip(store: Store) -> None:
    owner = create_owner(
        store,
        actor=ACTOR,
        full_name=r"Ada |^~\& Co",
        email="ada2@example.com",
        address="1 | Main ^ St ~ & \\",
    )
    animal = create_animal(
        store,
        actor=ACTOR,
        owner_id=owner["id"],
        name="Bis|cuit^~&\\",
        species="dog",
        breed="cor|gi",
        sex="female",
    )
    text = animal_message(store, animal["id"])
    # No raw delimiter from a value can split a field or segment.
    assert escape(animal["name"]) in text
    parsed = parse_message(text)
    assert segment(parsed, "PID")[4] == "Bis|cuit^~&\\"
    assert segment(parsed, "NK1")[1] == r"Ada |^~\& Co"
    assert segment(parsed, "NK1")[3] == "1 | Main ^ St ~ & \\"


def test_escape_unescape_are_exact_inverses() -> None:
    for value in ["", "plain", r"|^~\&", "a\rb\nc", r"\F\ already", "trailing\\"]:
        assert unescape(escape(value)) == value
    with pytest.raises(ValidationError, match="unknown escape"):
        unescape(r"bad \Q\ escape")
    with pytest.raises(ValidationError, match="unterminated"):
        unescape("bad \\ escape")


def test_parser_refuses_outside_the_subset(store: Store, clinic: dict[str, int]) -> None:
    good = animal_message(store, clinic["animal_id"])
    cases = {
        "empty": "",
        "no MSH": "PID|1\r",
        "unknown type": good.replace("ADT^A08", "ADT^A01"),
        "unknown segment": good + "ZZZ|1\r",
        "missing PID": good.replace("PID|", "NK1|"),
        "bad encoding": good.replace(r"^~\&", "^~\\#"),
        "control char": good + "\x01",
    }
    for text in cases.values():
        with pytest.raises(ValidationError):
            parse_message(text)


def test_seeded_fuzz_escaping_never_tracebacks(store: Store) -> None:
    rng = random.Random(20261222)  # noqa: S311 - seeded test data
    alphabet = string.printable + r"|^~\&" + "\r\n\té🐾"
    for _ in range(300):
        value = "".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 40)))
        assert unescape(escape(value)) == value
    # Garbage messages raise typed errors or parse; never traceback.
    for _ in range(300):
        garbage = "".join(
            rng.choice(alphabet + "MSHPIDEVNOBX|") for _ in range(rng.randrange(0, 120))
        )
        with suppress(ValidationError):
            parse_message(garbage)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix file permissions")
def test_hl7_files_are_private_and_cli_validates(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    seed_record(store, clinic)
    lab_out = tmp_path / "oru.hl7"
    summary = export_lab_message(store, order_id=1, out_path=str(lab_out))
    assert summary["message_type"] == "ORU^R01"
    assert stat.S_IMODE(lab_out.stat().st_mode) == 0o600
    animal_out = tmp_path / "adt.hl7"
    export_animal_message(store, animal_id=clinic["animal_id"], out_path=str(animal_out))
    assert validate_message_file(store, in_path=str(animal_out))["valid"] is True

    db = tmp_path / "pawkeeper.db"
    assert run_cli_as(db, ACTOR, "init") == 0
    assert run_cli_as(db, ACTOR, "hl7", "validate", "--in", str(lab_out)) == 0
    bad = tmp_path / "bad.hl7"
    bad.write_text("MSH|^~\\&|X\rPID|1\r", encoding="utf-8")
    assert run_cli_as(db, ACTOR, "hl7", "validate", "--in", str(bad)) == 2


def test_unresulted_order_is_preliminary(store: Store, clinic: dict[str, int]) -> None:
    lab = order_lab_test(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        test_name="T4",
        sample_type="serum",
        ordered_by=clinic["veterinarian_id"],
        ordered_at="2026-01-05T10:15:00Z",
    )
    parsed = parse_message(lab_message(store, lab["id"]))
    assert segment(parsed, "OBR")[24] == "P"
    assert not any(item["name"] == "OBX" for item in parsed["segments"])
    collect_lab_sample(store, actor=ACTOR, order_id=lab["id"])
    add_lab_result(
        store,
        actor=ACTOR,
        order_id=lab["id"],
        analyte="T4 | total",
        value="high ^~&\\",
        resulted_by=clinic["veterinarian_id"],
        abnormal=True,
    )
    parsed = parse_message(lab_message(store, lab["id"]))
    obx = segment(parsed, "OBX")
    assert obx[1] == "ST"
    assert obx[2] == "T4 | total"
    assert obx[4] == "high ^~&\\"
    assert obx[7] == "A"
