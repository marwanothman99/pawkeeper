import pytest

from vetora.errors import ValidationError
from vetora.validation import escape_like, format_instant, parse_instant, require_email


def test_parse_instant_normalises_to_utc() -> None:
    parsed = parse_instant("2026-01-05T12:00:00+02:00", field="starts at")
    assert format_instant(parsed) == "2026-01-05T10:00:00Z"
    assert format_instant(parse_instant("2026-01-05T10:00:00Z", field="x")) == (
        "2026-01-05T10:00:00Z"
    )


def test_parse_instant_refuses_naive_values() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        parse_instant("2026-01-05T10:00:00", field="starts at")


def test_require_email_lowercases_and_validates() -> None:
    assert require_email("  ADA@Example.COM ") == "ada@example.com"
    with pytest.raises(ValidationError):
        require_email("not-an-email")


def test_escape_like_neutralises_wildcards() -> None:
    assert escape_like("50%_off\\") == "50\\%\\_off\\\\"
