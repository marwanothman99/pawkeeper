"""Typed errors with stable codes and a documented exit-status contract.

Exit statuses, applied by every CLI handler:
  0 - the command answered the question / completed the work
  1 - a negative or partial answer (conflict, not found, invalid state)
  2 - unusable input or environment (bad values, unreadable database)
"""

from __future__ import annotations


class PawkeeperError(Exception):
    """Base class; ``code`` is stable for scripts, ``exit_status`` for shells."""

    code = "pawkeeper_error"
    exit_status = 2

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def as_dict(self) -> dict[str, str]:
        return {"error": self.code, "message": self.message}


class ValidationError(PawkeeperError):
    code = "validation_error"
    exit_status = 2


class NotFoundError(PawkeeperError):
    code = "not_found"
    exit_status = 1


class ConflictError(PawkeeperError):
    code = "conflict"
    exit_status = 1


class InvalidStateError(PawkeeperError):
    code = "invalid_state"
    exit_status = 1


class StorageError(PawkeeperError):
    code = "storage_error"
    exit_status = 2


class PermissionDeniedError(PawkeeperError):
    code = "permission_denied"
    exit_status = 1
