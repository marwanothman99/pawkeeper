"""Insurance integration: transfer, health, reminders, summary, upgrade."""

from __future__ import annotations

import json
from pathlib import Path

from pawkeeper.health import health_report
from pawkeeper.reminders import generate_reminders, list_reminders
from pawkeeper.reporting import operations_summary
from pawkeeper.store import Store
from pawkeeper.transfer import export_entity, export_snapshot
from tests.conftest import ACTOR, database_at_schema, seed_legacy_invoice_reminder, table_names
from tests.test_claim_payouts import approved_claim
from tests.test_insurance import make_policy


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
    assert health["status"] == "ok" and health["schema_version"] == 46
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
    connection = database_at_schema(path, 16)
    stamp = "2026-01-01T00:00:00Z"
    seed_legacy_invoice_reminder(connection, stamp, with_payment=True)
    with Store(path) as store:
        assert store.schema_version == 46
        payment = store.connection.execute(
            "SELECT amount_cents, method, reference FROM payments WHERE id = 1"
        ).fetchone()
        assert tuple(payment) == (500, "card", "txn-1")
        reminder = store.connection.execute(
            "SELECT kind, message FROM reminders WHERE id = 1"
        ).fetchone()
        assert reminder[0] == "invoice"
        assert {"insurers", "policies", "claims", "claim_payouts"} <= table_names(store)
        # The widened CHECK accepts the insurance method after upgrade.
        store.connection.execute(
            "INSERT INTO payments (invoice_id, amount_cents, method, recorded_by,"
            " paid_at, created_at) VALUES (1, 100, 'insurance', 'cashier', ?, ?)",
            (stamp, stamp),
        )
