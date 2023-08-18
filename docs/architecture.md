# Architecture

Vetora is a single-process CLI over one SQLite database. There is no
server, no network surface and no runtime dependency beyond the Python
standard library.

## Layers

1. **Declarations** - `errors.py` (typed errors, stable codes, the 0/1/2
   exit-status contract), `money.py` (integer USD cents, exact parsing),
   `validation.py` (text, email, phone, instants, LIKE escaping).
2. **Store** - `store.py` owns the SQLite connection: append-only
   migrations checked for contiguity, `0600` file creation, foreign keys,
   WAL journalling, and the transaction boundary. Nested `transaction()`
   calls join the outer transaction; only depth zero commits.
3. **Domain** - `registry.py` (owners, animals, staff, rooms),
   `scheduling.py` (appointments, conflict detection, the status machine,
   daily summary), `clinical.py` (visits, diagnoses, treatments) and
   `vaccinations.py` (doses and booster due dates), `prices.py` and
   `billing.py` (price list, invoices, payments, segregation of
   duties; totals derived in SQL, never stored) and `boarding.py`
   (kennels, stays, capacity/species/weight conflict rules) and
   `inventory.py` (medicine batches, FEFO dispensing, controlled
   register; stock changes only through movement rows),
   `transfer.py` (CSV/JSON import/export with per-row savepoints) and
   `backup.py` (validated backup/restore) and `reporting.py`
   (set-based SQL aggregation over validated periods). Domain functions
   validate, write inside one transaction, audit the mutation and return
   plain dicts. Schema lives in `migrations.py` (assembled from the
   `migrations_early.py` / `migrations_late.py` era modules), shared
   helpers in `common.py`; CLI surfaces per area live in `cli_*.py` modules.
4. **CLI** - `cli.py` parses, calls, formats. It contains no domain rules
   and no derivations; `--json` and text rendering share one payload.
   Configuration (database path, actor, logging) is read from flags or
   the environment in the CLI layer only and injected downwards.
5. **Operations** - `observability.py` (structured JSON/text logging to
   stderr) and `health.py` (integrity, foreign-key and schema checks
   behind the `health` command and the container healthcheck).

## Data and egress

All data stays in the local database file. Vetora makes no network calls,
sends no telemetry and reads no secrets from the environment. The audit
log records the `--actor` supplied on each mutation; that is attribution
for local accountability, not authentication (see `SECURITY.md`).

## Invariants

- Money is integer cents; fractional cents are refused at parse time.
- Appointments overlap half-open on veterinarian, room and animal;
  cancelled and no-show appointments free their slot, completed ones do
  not.
- Check-then-write rules re-read state inside `BEGIN IMMEDIATE`, so two
  concurrent bookings cannot both pass the conflict check.
- Migrations are append-only and applied atomically; a database newer
  than the build is refused rather than guessed at.
- Invalid input raises a typed error. Partial answers are reported as
  partial, never dressed as success.
