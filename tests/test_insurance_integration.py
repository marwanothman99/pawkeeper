"""Insurance integration: transfer, health, reminders, summary, upgrade."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from tests.conftest import ACTOR
from tests.test_claim_payouts import approved_claim
from tests.test_insurance import make_policy

from vetora.health import health_report
from vetora.migrations import MIGRATIONS
from vetora.reminders import generate_reminders, list_reminders
from vetora.reporting import operations_summary
from vetora.store import Store
from vetora.transfer import export_entity, export_snapshot


def test_export_snapshot_health_and_summary_include_insurance(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    approved_claim(store, clinic)
    out = tmp_path / "claims.json"
    result = export_entity(store, entity="claims", export_format="json", out_path=str(out))
    assert result["rows"] == 1
    exported = json.loads(out.read_text(encoding="utf-8"))
    assert exported[0]["status"] == "approved" and exported[0]["eligible_cents"] == 63000
    snapshot = tmp_path / "snapshot.json"
    rows = export_snapshot(store, out_path=str(snapshot))["rows"]
    assert rows["insurers"] == rows["policies"] == rows["claims"] == 1
    assert rows["claim_lines"] == 1 and rows["policy_exclusions"] == 2
    health = health_report(store)
    assert health["status"] == "ok" and health["schema_version"] == 17
    assert health["counts"]["claims"] == 1 and health["counts"]["policies"] == 1
    summary = operations_summary(store, on_date="2026-12-15")
    assert summary["insurance_open_claims"] == 1
    assert summary["insurance_approved_outstanding"] == "630.00"
    assert summary["policies_expiring_within_30_days"] == 1


def test_policy_expiry_reminders_dedupe(store: Store, clinic: dict[str, int]) -> None:
    make_policy(store, clinic)
    first = generate_reminders(store, actor=ACTOR, on_date="2026-12-25", within_days=7)
    second = generate_reminders(store, actor=ACTOR, on_date="2026-12-25", within_days=7)
    assert first["created"] >= 1 and second["created"] == 0
    expiry = [row for row in list_reminders(store) if row["kind"] == "policy_expiry"]
    assert len(expiry) == 1
    assert expiry[0]["message"] == "Policy PC-100 for Biscuit expires on 2026-12-31"
    assert expiry[0]["owner_email"] == "ada@example.com"


def test_upgrade_from_schema_16_preserves_payments_and_reminders(tmp_path: Path) -> None:
    # Raw seeding simulates a database written by the 0.18.0 build:
    # schema 16 with a live payment and reminder that the migration-17
    # table rebuilds must carry across untouched.
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    for version, script in MIGRATIONS:
        if version > 16:
            break
        connection.executescript(script)
        connection.execute(f"PRAGMA user_version = {version}")
    stamp = "2026-01-01T00:00:00Z"
    connection.execute(
        "INSERT INTO owners (id, full_name, email, created_at)"
        " VALUES (1, 'Ada', 'ada@example.com', ?)",
        (stamp,),
    )
    connection.execute(
        "INSERT INTO invoices (id, owner_id, status, created_by, created_at)"
        " VALUES (1, 1, 'issued', 'reception', ?)",
        (stamp,),
    )
    connection.execute(
        "INSERT INTO payments (id, invoice_id, amount_cents, method, reference,"
        " recorded_by, paid_at, created_at) VALUES (1, 1, 500, 'card', 'txn-1',"
        " 'cashier', ?, ?)",
        (stamp, stamp),
    )
    connection.execute(
        "INSERT INTO reminders (id, kind, entity, entity_id, owner_id, due_at, message,"
        " dedupe_key, created_at) VALUES (1, 'invoice', 'invoice', 1, 1, ?,"
        " 'Invoice 1 has an outstanding balance', 'invoice:1:2026-01-01', ?)",
        (stamp, stamp),
    )
    connection.commit()
    connection.close()
    with Store(path) as store:
        assert store.schema_version == 17
        payment = store.connection.execute(
            "SELECT amount_cents, method, reference FROM payments WHERE id = 1"
        ).fetchone()
        assert tuple(payment) == (500, "card", "txn-1")
        reminder = store.connection.execute(
            "SELECT kind, message FROM reminders WHERE id = 1"
        ).fetchone()
        assert reminder[0] == "invoice"
        tables = {
            row[0]
            for row in store.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert {"insurers", "policies", "claims", "claim_payouts"} <= tables
        # The widened CHECK accepts the insurance method after upgrade.
        store.connection.execute(
            "INSERT INTO payments (invoice_id, amount_cents, method, recorded_by,"
            " paid_at, created_at) VALUES (1, 100, 'insurance', 'cashier', ?, ?)",
            (stamp, stamp),
        )
