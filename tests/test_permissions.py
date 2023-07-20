"""Registered actors, roles and strict-actor enforcement through the CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.conftest import ACTOR

from vetora.cli import main
from vetora.errors import InvalidStateError, PermissionDeniedError
from vetora.permissions import (
    authorize,
    create_actor,
    deactivate_actor,
    set_strict_actor,
)
from vetora.store import Store


def cli(db: Path, actor: str, *argv: str) -> int:
    return main(["--db", str(db), "--actor", actor, *argv])


def test_strict_mode_requires_registered_actor_with_role(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    assert cli(db, "root", "init") == 0
    # Bootstrap: first actor can be registered before strict mode exists.
    assert cli(db, "root", "actor", "add", "--name", "root", "--role", "admin") == 0
    assert cli(db, "root", "actor", "add", "--name", "reception", "--role", "receptionist") == 0
    assert cli(db, "root", "actor", "add", "--name", "cashier", "--role", "cashier") == 0
    assert cli(db, "root", "settings", "strict-actor", "--on") == 0
    capsys.readouterr()
    # Unregistered actor cannot mutate.
    assert cli(db, "mallory", "owner", "add", "--name", "Eve", "--email", "eve@example.com") == 1
    assert "not registered" in capsys.readouterr().err
    # Receptionist can register owners but cannot add staff or take payments.
    assert cli(db, "reception", "owner", "add", "--name", "Ada", "--email", "ada@example.com") == 0
    capsys.readouterr()
    assert (
        cli(
            db,
            "reception",
            "staff",
            "add",
            "--name",
            "Grace",
            "--role",
            "veterinarian",
            "--email",
            "grace@example.com",
        )
        == 1
    )
    assert "permission_denied" in capsys.readouterr().err or "cannot run" in capsys.readouterr().err
    # Reads stay open; admin can do the restricted work.
    assert cli(db, "mallory", "owner", "list") == 0
    capsys.readouterr()
    assert (
        cli(
            db,
            "root",
            "staff",
            "add",
            "--name",
            "Grace",
            "--role",
            "veterinarian",
            "--email",
            "grace@example.com",
        )
        == 0
    )


def test_strict_mode_needs_an_admin_first(store: Store) -> None:
    with pytest.raises(InvalidStateError, match="register an active admin"):
        set_strict_actor(store, actor=ACTOR, enabled=True)
    create_actor(store, actor=ACTOR, name="root", role="admin")
    assert set_strict_actor(store, actor="root", enabled=True) == {"strict_actor": True}
    with pytest.raises(InvalidStateError, match="last active admin"):
        deactivate_actor(store, actor="root", name="root")
    with pytest.raises(PermissionDeniedError, match="not registered"):
        authorize(store, actor="ghost", command="owner", action="add")
    # Reads and health are never blocked.
    authorize(store, actor="ghost", command="owner", action="list")
    authorize(store, actor="", command="health", action=None)


def test_actor_registration_validation(store: Store, clinic: dict[str, int]) -> None:
    actor = create_actor(
        store,
        actor=ACTOR,
        name="grace",
        role="veterinarian",
        staff_id=clinic["veterinarian_id"],
    )
    assert actor["active"] is True
    assert json.loads(json.dumps(actor))["role"] == "veterinarian"


def test_actor_and_settings_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    assert cli(db, "root", "init") == 0
    assert cli(db, "root", "actor", "add", "--name", "root", "--role", "admin") == 0
    assert cli(db, "root", "actor", "add", "--name", "temp", "--role", "nurse") == 0
    assert cli(db, "root", "actor", "list") == 0
    assert cli(db, "root", "settings", "strict-actor") == 0
    assert cli(db, "root", "actor", "deactivate", "temp") == 0
    out = capsys.readouterr().out
    assert "strict_actor=False" in out
