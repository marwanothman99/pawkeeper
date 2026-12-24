"""Equipment and facilities maintenance schema (version 40).

An asset is one physical machine at one branch: anaesthesia,
imaging, lab, surgical, sterilisation, monitoring or other kit,
with manufacturer, model and a serial number that is unique across
the whole network when recorded - a manufacturer's serial identifies
one physical unit, so the same machine cannot be registered at two
sites. An asset may name the room it lives in (which must be at its
branch; the domain enforces that, no CHECK can) beside a free-text
location. Cold-chain assets (fridges, freezers) carry their storage
range in exact tenths of a degree; both bounds or neither.

Maintenance is scheduled per asset and task (service, calibration,
safety test, cleaning) at an interval in days, at most one active
schedule per asset and task. ``next_due_on`` is derived in the
``maintenance_schedule_due`` view, never stored: the latest record's
next-due override wins, else the last done date plus the interval,
else the first due date. A maintenance record is one performed act,
by a staff member or an external provider, never both, with a
pass/fail/conditional result and its cost in integer cents. A
calibration or safety test that does not fail must name its
certificate; a failed act carries no next-due override, because a
failure does not push the next due date out.

A fault report is an append-only incident on an asset: severity,
reporter, and a resolution that exists exactly when the fault is
resolved. A temperature log snapshots the asset's storage range at
log time, so an excursion stays judged against the range in force
when it was recorded even if the range later changes.
"""

from __future__ import annotations

EQUIPMENT_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        40,
        """
        CREATE TABLE equipment_assets (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            room_id INTEGER REFERENCES rooms(id),
            name TEXT NOT NULL,
            category TEXT NOT NULL
                CHECK (category IN ('anaesthesia', 'imaging', 'lab',
                                    'surgical', 'sterilisation',
                                    'monitoring', 'other')),
            manufacturer TEXT,
            model TEXT,
            serial_number TEXT UNIQUE,
            acquired_on TEXT NOT NULL,
            warranty_until TEXT,
            status TEXT NOT NULL DEFAULT 'in_service'
                CHECK (status IN ('in_service', 'out_of_service', 'retired')),
            location TEXT,
            storage_min_tenths INTEGER
                CHECK (storage_min_tenths IS NULL
                       OR storage_min_tenths BETWEEN -1000 AND 1000),
            storage_max_tenths INTEGER
                CHECK (storage_max_tenths IS NULL
                       OR storage_max_tenths BETWEEN -1000 AND 1000),
            notes TEXT,
            status_reason TEXT,
            retired_at TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (warranty_until IS NULL OR warranty_until >= acquired_on),
            CHECK ((storage_min_tenths IS NULL)
                   = (storage_max_tenths IS NULL)),
            CHECK (storage_min_tenths IS NULL
                   OR storage_min_tenths < storage_max_tenths),
            CHECK ((status = 'retired') = (retired_at IS NOT NULL))
        );
        CREATE INDEX equipment_asset_branch_idx
            ON equipment_assets(branch_id, status, category, id);
        CREATE INDEX equipment_asset_room_idx
            ON equipment_assets(room_id, status, id);
        CREATE INDEX equipment_asset_warranty_idx
            ON equipment_assets(warranty_until, status, id);
        CREATE TABLE maintenance_schedules (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES equipment_assets(id),
            task_type TEXT NOT NULL
                CHECK (task_type IN ('service', 'calibration',
                                     'safety_test', 'cleaning')),
            interval_days INTEGER NOT NULL
                CHECK (interval_days BETWEEN 1 AND 3650),
            first_due_on TEXT NOT NULL,
            last_done_on TEXT,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX maintenance_schedule_active_idx
            ON maintenance_schedules(asset_id, task_type) WHERE active = 1;
        CREATE INDEX maintenance_schedule_asset_idx
            ON maintenance_schedules(asset_id, active, task_type, id);
        CREATE TABLE maintenance_records (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES equipment_assets(id),
            schedule_id INTEGER REFERENCES maintenance_schedules(id),
            task_type TEXT NOT NULL
                CHECK (task_type IN ('service', 'calibration',
                                     'safety_test', 'cleaning')),
            performed_by_staff_id INTEGER REFERENCES staff(id),
            external_provider TEXT,
            performed_at TEXT NOT NULL,
            result TEXT NOT NULL
                CHECK (result IN ('pass', 'fail', 'conditional')),
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            certificate_reference TEXT,
            next_due_override TEXT,
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((performed_by_staff_id IS NULL)
                   != (external_provider IS NULL)),
            CHECK (result != 'fail' OR next_due_override IS NULL),
            CHECK (task_type NOT IN ('calibration', 'safety_test')
                   OR result = 'fail'
                   OR certificate_reference IS NOT NULL)
        );
        CREATE INDEX maintenance_record_asset_idx
            ON maintenance_records(asset_id, performed_at, id);
        CREATE INDEX maintenance_record_schedule_idx
            ON maintenance_records(schedule_id, performed_at, id);
        CREATE TABLE fault_reports (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES equipment_assets(id),
            reported_by_staff_id INTEGER NOT NULL REFERENCES staff(id),
            reported_at TEXT NOT NULL,
            severity TEXT NOT NULL
                CHECK (severity IN ('low', 'medium', 'high', 'critical')),
            description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'in_progress', 'resolved')),
            resolved_by_staff_id INTEGER REFERENCES staff(id),
            resolved_at TEXT,
            resolution TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'resolved') = (resolved_at IS NOT NULL)),
            CHECK ((status = 'resolved')
                   = (resolved_by_staff_id IS NOT NULL)),
            CHECK ((status = 'resolved') = (resolution IS NOT NULL)),
            CHECK (resolved_at IS NULL OR resolved_at >= reported_at)
        );
        CREATE INDEX fault_report_asset_idx
            ON fault_reports(asset_id, status, severity, id);
        CREATE INDEX fault_report_open_idx
            ON fault_reports(status, severity, reported_at, id);
        CREATE TABLE temperature_logs (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES equipment_assets(id),
            recorded_by_staff_id INTEGER NOT NULL REFERENCES staff(id),
            recorded_at TEXT NOT NULL,
            temperature_tenths INTEGER NOT NULL
                CHECK (temperature_tenths BETWEEN -1000 AND 1000),
            storage_min_tenths INTEGER NOT NULL
                CHECK (storage_min_tenths BETWEEN -1000 AND 1000),
            storage_max_tenths INTEGER NOT NULL
                CHECK (storage_max_tenths BETWEEN -1000 AND 1000),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (storage_min_tenths < storage_max_tenths)
        );
        CREATE INDEX temperature_log_asset_idx
            ON temperature_logs(asset_id, recorded_at, id);
        CREATE VIEW maintenance_schedule_due AS
        SELECT s.id, s.asset_id, a.name AS asset_name, a.branch_id,
            a.category, a.status AS asset_status, s.task_type,
            s.interval_days, s.first_due_on, s.last_done_on, s.active,
            s.notes, s.created_by, s.created_at,
            COALESCE(
                (SELECT r.next_due_override FROM maintenance_records r
                 WHERE r.schedule_id = s.id
                 ORDER BY r.performed_at DESC, r.id DESC LIMIT 1),
                CASE WHEN s.last_done_on IS NOT NULL
                     THEN date(s.last_done_on,
                               '+' || s.interval_days || ' days')
                     ELSE s.first_due_on END
            ) AS next_due_on
        FROM maintenance_schedules s
        JOIN equipment_assets a ON a.id = s.asset_id;
        """,
    ),
)
