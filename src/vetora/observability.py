"""Structured logging for operators running Vetora from cron or a container.

Logs go to stderr (or a file) so stdout stays reserved for command output,
including ``--json`` payloads that scripts parse. Log records carry the
command and outcome, never client data or the actor name.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from vetora.errors import ValidationError

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
LOG_FORMATS = ("text", "json")
LOGGER_NAME = "vetora"


class JsonFormatter(logging.Formatter):
    """One JSON object per record, with stable keys for log pipelines."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("command", "exit_status", "duration_ms", "error_code"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        return json.dumps(payload, sort_keys=True)


def configure_logging(
    *, level: str = "WARNING", log_format: str = "text", log_file: str | None = None
) -> logging.Logger:
    """Configure the ``vetora`` logger; invalid options fail loudly."""
    clean_level = level.strip().upper()
    if clean_level not in LOG_LEVELS:
        raise ValidationError(f"log level must be one of {', '.join(LOG_LEVELS)}, got {level!r}")
    clean_format = log_format.strip().lower()
    if clean_format not in LOG_FORMATS:
        raise ValidationError(
            f"log format must be one of {', '.join(LOG_FORMATS)}, got {log_format!r}"
        )
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(clean_level)
    logger.propagate = False
    for old_handler in list(logger.handlers):
        logger.removeHandler(old_handler)
        old_handler.close()
    handler: logging.Handler
    if log_file:
        try:
            handler = logging.FileHandler(Path(log_file), encoding="utf-8")
        except OSError as exc:
            raise ValidationError(f"cannot open log file {log_file}: {exc}") from exc
    else:
        handler = logging.StreamHandler(sys.stderr)
    if clean_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    return logger
