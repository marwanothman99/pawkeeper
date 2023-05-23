import pytest

from vetora.errors import ValidationError
from vetora.money import format_cents, parse_cents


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
