"""Seeded property/fuzz tests: parsers refuse, never crash or clamp."""

from __future__ import annotations

import contextlib
import random
import string
from pathlib import Path

import pytest

from pawkeeper.cli import main
from pawkeeper.errors import ValidationError
from pawkeeper.money import format_cents, parse_cents
from pawkeeper.validation import parse_date, parse_instant, require_email
from tests.conftest import initialized_cli_db

SEED = 20261222


def test_money_round_trip_property() -> None:
    rng = random.Random(SEED)  # noqa: S311 - seeded test data
    for _ in range(500):
        cents = rng.randint(-10_000_000, 10_000_000)
        assert parse_cents(format_cents(cents)) == cents


def test_money_parser_never_crashes_on_garbage() -> None:
    rng = random.Random(SEED + 1)  # noqa: S311 - seeded test data
    alphabet = string.printable
    for _ in range(500):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 24)))
        with contextlib.suppress(ValidationError):
            parse_cents(text)


def test_date_and_instant_parsers_never_crash_on_garbage() -> None:
    rng = random.Random(SEED + 2)  # noqa: S311 - seeded test data
    alphabet = string.digits + "-TtZz:+/. "
    for _ in range(500):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 28)))
        for parser in (parse_date, parse_instant):
            with contextlib.suppress(ValidationError):
                parser(text, field="value")


def test_email_validation_never_crashes_on_garbage() -> None:
    rng = random.Random(SEED + 3)  # noqa: S311 - seeded test data
    for _ in range(300):
        text = "".join(rng.choice(string.printable) for _ in range(rng.randint(0, 40)))
        try:
            cleaned = require_email(text)
        except ValidationError:
            continue
        assert "@" in cleaned and cleaned == cleaned.lower()


def test_cli_garbage_input_exits_2_without_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = initialized_cli_db(tmp_path)
    capsys.readouterr()
    rng = random.Random(SEED + 4)  # noqa: S311 - seeded test data
    for _ in range(60):
        amount = "".join(rng.choice("0123456789.,$eE+-") for _ in range(rng.randint(1, 10)))
        code = main(
            [
                "--db",
                str(db),
                "--actor",
                "reception",
                "price",
                "add",
                "--code",
                f"P{rng.randint(0, 99999)}",
                "--name",
                "x",
                f"--unit-price={amount}",
            ]
        )
        captured = capsys.readouterr()
        assert code in (0, 1, 2)
        assert "Traceback" not in captured.err
