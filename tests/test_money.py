import pytest

from pawkeeper.errors import ValidationError
from pawkeeper.money import format_cents, parse_cents, split_cents


@pytest.mark.parametrize(
    ("text", "cents"),
    [("0", 0), ("12", 1200), ("12.3", 1230), ("12.30", 1230), ("-4.05", -405)],
)
def test_parse_cents_exact(text: str, cents: int) -> None:
    assert parse_cents(text) == cents


@pytest.mark.parametrize("text", ["12.345", "1,200.00", "$12.00", "1e3", "", "abc", ".5"])
def test_parse_cents_refuses_inexact_or_decorated(text: str) -> None:
    with pytest.raises(ValidationError):
        parse_cents(text)


@pytest.mark.parametrize(
    ("cents", "text"), [(0, "0.00"), (1230, "12.30"), (-405, "-4.05"), (5, "0.05")]
)
def test_format_cents(cents: int, text: str) -> None:
    assert format_cents(cents) == text


def test_split_cents_largest_remainder_exact() -> None:
    assert split_cents(100, [1, 1, 1]) == [34, 33, 33]
    assert split_cents(101, [50, 50]) == [51, 50]
    assert split_cents(7, [2, 1, 0]) == [5, 2, 0]
    assert split_cents(0, [0, 0]) == [0, 0]
    assert sum(split_cents(99991, [12345, 678, 90, 1])) == 99991
    with pytest.raises(ValidationError, match="zero weights"):
        split_cents(1, [0, 0])
    with pytest.raises(ValidationError, match="negative"):
        split_cents(-1, [1])
    with pytest.raises(ValidationError, match="negative"):
        split_cents(1, [2, -1])
