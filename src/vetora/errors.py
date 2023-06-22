"""Typed errors with stable codes and a documented exit-status contract.

Exit statuses, applied by every CLI handler:
  0 - the command answered the question / completed the work
  1 - a negative or partial answer (conflict, not found, invalid state)
  2 - unusable input or environment (bad values, unreadable database)
"""

from __future__ import annotations


class VetoraError(Exception):
    """Base class; ``code`` is stable for scripts, ``exit_status`` for shells."""

    code = "vetora_error"
    exit_status = 2

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def as_dict(self) -> dict[str, str]:
        return {"error": self.code, "message": self.message}


class ValidationError(VetoraError):
    code = "validation_error"
    exit_status = 2


class NotFoundError(VetoraError):
    code = "not_found"
    exit_status = 1


class ConflictError(VetoraError):
    code = "conflict"
    exit_status = 1


class InvalidStateError(VetoraError):
    code = "invalid_state"
    exit_status = 1


class StorageError(VetoraError):
    code = "storage_error"
    exit_status = 2


class PermissionDeniedError(VetoraError):
    code = "permission_denied"
    exit_status = 1
