import pytest

from pawkeeper.errors import ValidationError
from pawkeeper.validation import (
    escape_like,
    format_instant,
    parse_instant,
    require_choice,
    require_email,
)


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


def test_require_choice_returns_allowed_and_passes_none() -> None:
    assert require_choice("open", ("open", "closed"), field="status") == "open"
    assert require_choice(None, ("open", "closed"), field="status") is None


def test_require_choice_message_names_field_choices_and_value() -> None:
    with pytest.raises(ValidationError) as caught:
        require_choice("queued", ("pending", "sent"), field="status")
    assert str(caught.value) == "status must be one of pending, sent, got 'queued'"
    assert caught.value.code == "validation_error"
    assert caught.value.exit_status == 2


def test_require_choice_can_omit_value_and_report_raw_input() -> None:
    with pytest.raises(ValidationError) as omitted:
        require_choice("queued", ("pending", "sent"), field="status", include_value=False)
    assert str(omitted.value) == "status must be one of pending, sent"
    with pytest.raises(ValidationError) as raw:
        require_choice("CHATTY", ("DEBUG", "INFO"), field="log level", display="chatty")
    assert str(raw.value) == "log level must be one of DEBUG, INFO, got 'chatty'"
