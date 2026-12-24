"""Export: CSV/JSON per entity, plus a full JSON snapshot.

Exports read through a closed allowlist of entity queries - identifiers
never come from user input. Branch-scoped rows carry their branch_id;
appointments, boarding stays and surgery cases export the branch of
their room, kennel or theatre, derived at read time like everywhere
else. Rota weeks, shifts, swaps and surgery cases export for the
record; they are not importable, because a
published rota is a decision with approvals behind it, not reference
data to recreate row by row. Controlled-drug investigations,
sign-offs and the movement register likewise export for the record
only; recreating them row by row would forge an audit trail. Service
areas and packages are reference data and import like kennels and
procedures; package purchases and service bookings export for the
record only, because recreating them would forge prepaid-session
usage and attendance history. Nutrition plans, weight entries and
plan reviews likewise export for the record only; recreating them
would forge clinical history and review decisions. Tele consults,
their consent records and notes export for the record only too;
recreating them would forge consent and clinical advice. Referrals,
their documents and notes export for the record only for the same
reason: recreating them would forge a clinical handover, its
response and the segregation of duties behind both. Owner
preferences are reference data and import; consent records and the
communications log export for the record only, because recreating
them would forge consent and contact history. Suppliers are
reference data and import; purchase orders and their lines export
for the record only, because recreating them would forge the
approval segregation and receiving history behind the stock. A
medicine's preferred_supplier_id exports for the record and is
ignored on import (supplier ids are not stable across databases);
relink with ``medicine set-supplier`` after importing suppliers.
Pay rates, timesheet periods and their entries export for the record
only; recreating them would forge pay rates and the approval and
export history behind a payroll file. Dental charts, tooth findings
and dental treatments likewise export for the record only;
recreating them would forge a clinical examination, its findings
and the anaesthesia link behind completed work. Chronic conditions,
monitoring readings, medication schedules, adherence logs and flare
episodes export for the record only too; recreating them would
forge a diagnosis, its target range and the adherence history
behind a management decision. Screening protocols and their
checklist items are reference data and import like procedures;
wellness enrolments, checks, check items and parasite treatments
export for the record only, because recreating them would forge a
clinical examination, its findings and the cover history behind a
compliance figure. Ward cages are reference data and import like
kennels; admissions, observation charts, fluid orders, fluid
plans, administrations, treatment tasks and discharge summaries
export for the record only, because recreating them would
forge an inpatient stay, its charted vitals and the discharge
decision behind both. Heat cycles, matings, pregnancy checks,
litters and neonates likewise export for the record only;
recreating them would forge parentage, a pregnancy diagnosis and
the birth counts behind a survival figure. Behaviour assessments,
training plans and sessions and behaviour incidents export for the
record only too; recreating them would forge dimension scores, a
progress history and the segregation behind a resolved incident.
Home visits and their outcomes export for the record only as well;
recreating them would forge attendance at a client's address and the
findings recorded there. Euthanasia records, body-care arrangements
and condolences likewise export for the record only; recreating them
would forge client consent to a death and the aftercare that
followed. Imaging studies, reports and measurements likewise export
for the record only; recreating them would forge a clinical report
and the critical-findings communication behind it. Equipment
assets, maintenance schedules and records, fault reports and
temperature logs likewise export for the record only; recreating
them would forge the maintenance and safety history behind an
asset's status. Staff registrations, CPD records and CPD
requirements likewise export for the record only; recreating them
would forge a professional credential and the learning history
behind a compliance figure. Health plans, enrolments, payments
and entitlement usage likewise export for the record only;
recreating them would forge a subscription, its payment history
and the settlement behind a cancellation. Destination rules
and travel certificates likewise export for the record only;
recreating them would forge the issuing veterinarian's
certification. Credit accounts, debt chases, payment plans and
their instalments likewise export for the record only, because
recreating them would forge a credit decision, a pursuit
history and a repayment agreement. Import lives in
``pawkeeper.transfer_import``; the entity allowlist lives in
``pawkeeper.transfer_queries`` / ``pawkeeper.transfer_queries_clinical``
and the shared file helpers in ``pawkeeper.transfer_files``.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from pawkeeper.common import now_iso, row_dict
from pawkeeper.errors import ValidationError
from pawkeeper.store import Store
from pawkeeper.transfer_files import csv_cell, write_private
from pawkeeper.transfer_queries import CORE_ENTITY_QUERIES
from pawkeeper.transfer_queries_clinical import CLINICAL_ENTITY_QUERIES
from pawkeeper.validation import require_choice

# Core entities first, then clinical: the order exports have always listed.
ENTITY_QUERIES: dict[str, str] = {**CORE_ENTITY_QUERIES, **CLINICAL_ENTITY_QUERIES}

EXPORT_FORMATS = ("csv", "json")


def _entity_rows(store: Store, entity: str) -> list[dict[str, Any]]:
    query = ENTITY_QUERIES.get(entity)
    if query is None:
        raise ValidationError(
            f"unknown entity {entity!r}; expected one of {', '.join(sorted(ENTITY_QUERIES))}"
        )
    return [row_dict(row) for row in store.connection.execute(query).fetchall()]


def export_entity(
    store: Store, *, entity: str, export_format: str, out_path: str
) -> dict[str, Any]:
    require_choice(export_format, EXPORT_FORMATS, field="format", include_value=False)
    rows = _entity_rows(store, entity)
    if export_format == "json":
        text = json.dumps(rows, indent=2, sort_keys=True) + "\n"
    else:
        buffer = io.StringIO()
        fieldnames = list(rows[0].keys()) if rows else _columns(store, entity)
        writer = csv.DictWriter(buffer, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_cell(value) for key, value in row.items()})
        text = buffer.getvalue()
    write_private(Path(out_path), text)
    return {"entity": entity, "format": export_format, "rows": len(rows), "path": out_path}


def _columns(store: Store, entity: str) -> list[str]:
    cursor = store.connection.execute(ENTITY_QUERIES[entity] + " LIMIT 0")
    return [str(column[0]) for column in cursor.description]


def export_snapshot(store: Store, *, out_path: str) -> dict[str, Any]:
    """Every table as one JSON document, for archival or migration."""
    tables = {entity: _entity_rows(store, entity) for entity in ENTITY_QUERIES}
    payload = {
        "schema_version": store.schema_version,
        "exported_at": now_iso(),
        "tables": tables,
    }
    write_private(Path(out_path), json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return {
        "path": out_path,
        "schema_version": store.schema_version,
        "rows": {entity: len(rows) for entity, rows in tables.items()},
    }
