# Changelog

All notable changes to Pawkeeper are recorded here. The format follows
Keep a Changelog, and versions follow semantic versioning.

## [Unreleased]

## [0.51.0] - 2026-12-22

### Added

- Inpatient fluid therapy and treatment sheets (schema 45):
  weight-based fluid plans prescribed by a veterinarian for an
  animal in the ward — rate in tenths of a ml/kg/hr against the
  weight snapshot in tenths of a kg, dehydration percentage with
  the deficit derived, maintenance and ongoing-losses allowances
  — with charted administrations (volume, recorded losses,
  IV/SC/IO route) by veterinarian or nurse, expected volume and
  variance derived from elapsed time, stop-with-reason versus
  planned completion, discharge waiting for active plans, and a
  per-admission fluid balance with zeroes included. Treatment
  sheets schedule medication, feeding, walks, wound care and
  physio by role, recurring series generated in one transaction
  capped at 100 occurrences, each task done only in its window
  (late flagged), missed, or skipped with a reason, beside the
  overdue list and per-role ward workload with zero rows.
  Prescribing is veterinarian-only in strict mode; administering
  and working the sheet are veterinarian or nurse acts. Quality
  checks flag active plans on closed admissions, tasks over two
  hours overdue, and active plans over 25% from expected volume;
  plans, administrations and tasks export for the record only.

## [0.50.0] - 2026-12-22

### Added

- Travel and export health certification (schema 44):
  destination entry rules recorded by the operator, never
  seeded — whether rabies cover is required and the wait after
  the dose, whether a tapeworm treatment must fall inside a
  window of hours before travel, and how many hours before
  travel the clinical examination may be. A certificate starts
  as a draft for one living animal with the client derived and
  the microchip and rabies dose relied on snapshotted from the
  record, gathers its examination (veterinarian) and tapeworm
  stamps, and `readiness` names every unmet destination
  requirement, exiting 1 while any is unmet. Issuing re-checks
  readiness at the issue date, is the veterinarian's act in
  strict mode, and carries a unique certificate number; an
  issued certificate is immutable, is used for the journey or
  cancelled with the reason kept, and reads as expired once its
  travel date passes unused. Expiring and drafts-soon validity
  lists plus branch, destination and issuing-veterinarian
  summaries keep zero rows, quality checks flag issued
  certificates expired unused and drafts travelling within
  seven days unissued, and rules and certificates export for
  the record only.

## [0.49.0] - 2026-12-22

### Added

- Complaints (schema 43): client complaints with optional animal,
  branch, channel, category, severity and assignee, moving
  received → acknowledged → investigating → responded → closed,
  with escalation from any open state. Acknowledgement is due in
  two days and the substantive response in fourteen; both due
  instants are stored at intake and judged by calendar date in
  the overdue lists. Responding requires the resolution text and
  stamps acknowledgement if it was skipped; closing is
  manager-only, may record a goodwill gesture in minor units, and
  closed complaints are immutable. Repeat-complaint clients are
  flagged at three complaints, and branch, category, severity,
  SLA-performance and assignee-workload summaries keep zero rows
  or rank the queues that need a manager's attention.
- Feedback surveys: rating 1–5 with an optional NPS score, visit
  reference and source, recorded per client, animal and branch.
  Branch and source summaries derive NPS in SQL (promoters minus
  detractors as a percentage of scored surveys, null when none
  scored) beside rating averages; a distribution report spreads
  each branch over the five ratings and NPS bands so polarised
  branches cannot hide behind averages, and the detractors list
  names unhappy clients to follow up, newest first.
- Clinical incident reports: branch, reporter, type, harm level
  from none to death, optional animal, description and
  contributing factors, moving open → reviewed →
  actions_complete. Severe harm and deaths cannot be reviewed by
  their reporter; corrective actions carry an owner and due date,
  sign-off requires a review and no open actions, and no action
  can be added after sign-off. Overdue-action and unreviewed
  ageing lists, harm and type summaries with zero rows, branch
  summaries, action-owner workload and review-timeliness reports
  surface stale safety work.
- Quality checks for complaints unacknowledged or unanswered
  past their SLA, severe incidents unreviewed for more than
  seven days, and overdue corrective actions. Strict mode makes
  complaint respond/close manager-only and incident
  review/complete manager-or-veterinarian; reporting is open to
  any registered actor. The four new tables export for the
  record and count in health.

### Changed

- Domain mutations open through a shared `@mutating` decorator
  instead of a repeated context-manager block in every mutating
  function: the actor is validated and cleaned, the body and its
  read-back run in the one transaction, and any failure rolls
  the write back.
- CLI dispatch tables are declared as `spec_table` verb rows
  with space-separated dests across twenty-seven command
  modules, replacing repeated `(command, verb)` keys and tuple
  scaffolding.
- Shared builders for period-scoped dimension summaries, quality
  finding SELECT heads, CLI id/owner arguments and optional-id
  validation delete copied shapes in the new and existing
  domains; health-plan revenue and critical-care branch
  summaries run on the shared branch-summary builder.

## [0.48.0] - 2026-12-22

### Added

- Pet health plans (schema 42): subscription wellness products
  priced monthly in integer cents for a term of whole months,
  belonging to one branch or sold network-wide, including counted
  vaccinations, health checks and parasite treatments per term
  year plus a dental discount percent. Plans are retired and
  replaced rather than edited, so enrolments already sold keep
  their terms.
- Plan enrolments: one open enrolment per animal (an ended term
  is swept to completed, audited, at re-enrolment; a deceased
  animal cannot enrol), the monthly price snapshotted and the
  whole monthly payment schedule generated in the enrolment
  transaction with due dates anchored on the start day. Presented
  status derives completed from the term end; pausing freezes
  entitlement use; cancelling requires the reason and settlement
  note beside the derived paid-to-date, value-used and variance
  figures.
- Instalment payments with derived scheduled/due/overdue/paid
  status, an arrears list with days overdue, entitlement usage
  that cannot exceed the included counts per term year, and
  entitlement balances per enrolment.
- Renewal-due lists including the already-ended backlog,
  per-plan and per-branch enrolment summaries with zero rows, and
  due-versus-collected revenue per branch over a period.
- Quality checks for instalments unpaid more than 30 days,
  entitlement overuse beyond the included count (an impossible
  state through the domain, probed with the entitlement module's
  own term-year arithmetic), and open enrolments for deceased
  animals awaiting explicit cancellation.
- Strict-mode classification for the new commands (plans and
  cancellation are manager work, taking an instalment is cashier
  work, enrolling and consuming entitlements are open to any
  registered actor), export-only transfer entities and health
  counts for the new tables.

### Changed

- Month arithmetic is shared: insurance policy years and health
  plan schedules both use the new `calendar_dates` helpers
  (anchor-based month addition with day clamping and anniversary
  windows), and claim eligibility figures are a typed result.

## [0.47.0] - 2026-12-22

### Added

- Staff professional registration and CPD (schema 41):
  registration standing per staff member and professional body
  (number unique per body, at most one active registration per
  person and body, active/lapsed/suspended states with reasons,
  renewal that reactivates a lapsed registration but never a
  suspended one), renewal-overdue and expiring lists with day
  counts, and a per-branch standing summary.
- CPD records with exact hours in tenths, clinical/management/
  welfare/other categories and evidence references; role-and-year
  target hours; per-staff summaries against target (zero-record
  staff included, no target reported as null rather than assumed),
  a worst-first shortfall list and a per-category summary.
- Quality checks for suspended and lapsed registrations, recent
  clinical activity by staff with no active registration, and
  last year's CPD shortfall. Registration standing is flagged
  rather than used to block clinical commands, because the actor
  name is attribution, not identity.
- Strict-mode classification for the new commands (registration
  and CPD targets are manager work, recording CPD is open to any
  registered actor), export-only transfer entities and health
  counts for the new tables.

### Changed

- Split the three largest modules below the size threshold with
  no behaviour change: `common.py` into core helpers plus
  `common_guards.py` and `common_summaries.py`, the permission
  classification tables into `permissions_mutations.py` and
  `permissions_reads.py`, and the export allowlist and file
  helpers into `transfer_queries.py`,
  `transfer_queries_clinical.py` and `transfer_files.py`.
  Imports now name the module that owns each helper; no
  re-export shims were left behind. The unused `fetch_bool_dicts`
  helper was removed.

## [0.46.0] - 2026-12-22

### Added

- Equipment and facilities maintenance (schema 40): equipment
  assets per branch (anaesthesia, imaging, laboratory, surgical,
  sterilisation, monitoring and other categories; manufacturer,
  model and a globally unique serial number; acquisition and
  warranty dates; room and location; an optional storage
  temperature range for fridges and freezers; in-service,
  out-of-service and retired states), maintenance schedules
  (service, calibration, safety test and cleaning tasks on a day
  interval, one active schedule per asset and task, next due
  derived from the latest passing or conditional record or its
  override), maintenance records (staff or external performer,
  pass/fail/conditional result, exact cost, certificate reference
  required for calibration and safety-test passes), fault reports
  (severity, open/in-progress/resolved lifecycle, derived
  downtime) and temperature logs with the storage range snapshotted
  per reading and excursions derived from it.
- Safety rules: a failed record takes the asset out of service
  until a later pass, a critical fault takes an in-service asset
  out and resolving it does not return it, manual return to
  service refuses an open critical fault or a latest failed
  record, and retiring refuses open faults, deactivates schedules
  and is final. Retired assets take no new schedules, records,
  faults or temperature logs.
- Reporting: overdue maintenance with days overdue, due within a
  window, calibration due for imaging and laboratory assets,
  warranty expiring, temperature excursions and per-asset
  temperature summaries, and zero-row asset, fault (ageing buckets,
  oldest open, average resolution, total downtime) and
  maintenance-cost summaries per branch and category.
- Ten equipment data-quality checks (overdue safety tests and
  calibrations, open critical faults, failed-but-in-service and
  retired-with-open-fault assets, active schedules on retired
  assets, recent temperature excursions, expired warranties in
  service, out-of-service assets whose room has future bookings,
  record/schedule mismatches), branch deactivation blocked by
  in-service equipment, health counts and CSV/JSON export for the
  five new entities, and per-leaf permissions for the thirty
  `equipment` CLI leaves.
- Typed reminder, audit and supplier results.

### Changed

- Every mutating domain function now opens with the shared
  `mutation` context manager (actor validated, then the
  transaction) instead of hand-rolling the pair; created-row
  inserts, branch arguments and branch/dimension zero-row
  summaries are likewise shared helpers, and quality checks are
  built from declarative rows by one table builder.

## [0.45.0] - 2026-12-22

### Added

- Treatment estimates and client consent (schema 39): an estimate
  prices one animal's proposed treatment at one branch (the client
  is derived from the animal), valid until a named date, carrying
  the invoice money conventions - integer cents, a discount and a
  tax rate in basis points - with subtotal, tax, total and deposit
  due (a fixed amount or a percentage of the total, never both)
  derived in SQL by the `estimate_totals` view, never stored.
  Lines price from the price list, a named unit price, or a
  catalogued medicine by SKU. Lines and terms are editable only in
  draft; `send` freezes them and a sent estimate past validity
  reads `expired` (derived, never stored). Changing a sent estimate
  means `revise`, which supersedes it with a new draft copy and
  keeps what the client was shown.
- Client consent is recorded once per estimate, only while sent and
  within validity: who accepted, over which channel
  (`in_person|phone|email|portal`), and the exact consent text
  snapshotted with its version and SHA-256 hash. `accept` requires
  that consent and a decision date within validity; `decline`
  requires a reason and refuses once consent is recorded.
  `convert` creates the draft invoice through the billing path,
  copying every line at its estimated price in one transaction,
  exactly once, so the invoice total equals the estimate total.
- Deposit payments are recorded against the estimate itself,
  capped at the deposit due, with due/paid/balance/status derived;
  they do not move onto the invoice at conversion, and `variance`
  pairs each converted estimate with its invoice actuals (deposit
  paid named beside them). `expiring` lists sent estimates nearing
  validity, `pipeline` counts estimates and money by effective
  status with zeroes included, and the branch/creator summaries
  report acceptance rates (accepted over decided, `null` when
  nothing is decided) with zeroes included. `document` renders the
  deterministic client-facing text - lines, totals, deposit state
  and the consent snapshot with its hash. A deceased animal
  refuses a new estimate, open estimates block branch
  deactivation, and in strict mode `deposit` is cashier-or-manager.
  Estimates, lines and consents export for the record only, health
  counts them, and quality checks flag sent estimates past
  validity, accepted estimates without consent or long
  unconverted, overpaid deposits and discounts beyond the
  subtotal.

### Changed

- Consolidation: shared consent-move guard and charge-line pricing
  with communications/telemedicine and billing; a shared estimate
  insert for creation and revision; shared money-totals and
  deposit result bases; one money-movement insert for payments,
  credits and refunds; list functions on the shared filtered-fetch
  helper; branch-scoped and unscoped quality-check builders
  appending the branch clause and ordering once; typed
  `TypedDict` results for communications, telemedicine and
  referrals, deleting their `dict[str, Any]` shapes; and shared
  test helpers for seeded/initialised CLI databases, actor
  defaults with overrides, and issued invoices. Invoice results
  now also carry the formatted `discount` twin beside
  `discount_cents`, like every other money key.

## [0.44.0] - 2026-12-22

### Added

- Pharmacy dispensing (schema 38): `prescriptions` authorise one
  animal to receive one catalogued medicine at one branch - dose
  instructions, a quantity per fill, repeats authorised and an
  optional daily quantity and chronic medication schedule link - so
  the total that may ever be dispensed is
  `quantity * (repeats + 1)`, derived beside the dispensed and
  remaining quantities and repeats remaining. `expired` is derived
  from the expiry date, never stored; dispensing the last of the
  authorised total completes the prescription, and a deceased animal
  refuses a new prescription.
- Dispensing against a prescription draws the branch's stock FEFO
  through the shared stock-decrement core (expired batches refused,
  all-or-nothing usable check, controlled-drug witness distinct from
  the actor, closed sign-off periods honoured) in the same
  transaction as the `dispensing_events` row and its
  `dispensing_event_batches` lot/expiry snapshot lines, so the stock
  decrement and the pharmacy record commit together. A fill may not
  exceed the per-fill quantity or the authorised total remaining,
  and an expired, cancelled or completed prescription refuses.
- Deterministic dispensing labels (animal, owner, medicine, dose,
  warnings, batch lots and expiries, repeats remaining after the
  fill) printed by `pharmacy dispense` and reproduced exactly for
  any past fill by `pharmacy label`; `--no-label-printed` records a
  fill whose label was not printed.
- Refill requests: a client's ask over a named channel
  (`phone|in_person|email|portal`), at most one pending per
  prescription, approved or refused (with a reason) by a
  veterinarian; approval does not itself dispense, and a fill links
  the approved request it fulfils. `pharmacy refill-due` lists
  active prescriptions running out within a window, judged by the
  last fill's supply at the daily quantity, the issue date before
  any fill, or the prescription expiry, flagging an adherence gap
  when a linked schedule's last 30 days fall below 80% taken.
- `pharmacy prescribe/list/show/cancel/dispense/events/label/
  refill-request/refill-list/refill-approve/refill-refuse/
  refill-due/branch-summary/medicine-summary/prescriber-summary`
  commands (prescribe, cancel and refill decisions are
  veterinarian-only in strict mode, dispensing veterinarian-or-nurse;
  refill requests are open to any registered actor). Summaries count
  prescriptions issued and fills dispensed over an optional period,
  zeroes included per branch and medicine.
- Pharmacy quality checks (`prescription_expired_active`,
  `dispensing_without_label`,
  `controlled_dispensing_without_witness`,
  `prescription_over_dispensed`), unexpired active prescriptions
  block branch deactivation, and prescriptions, dispensing events,
  batch lines and refill requests export for the record and count in
  `health`.

### Changed

- Shared helpers replace per-domain copies: `stock.dispense_fefo`
  is the one FEFO stock-decrement path for manual and pharmacy
  dispensing; `common.insert_audited` for the insert-then-audit pair;
  typed controlled sign-off results replace `dict[str, Any]`; shared
  pharmacy result bases, summary SQL fragments and quality-check
  join fragments; and a shared `merged` test-helper overrides helper.
  Duplication ceilings ratchet to 22.98/26/0.

## [0.43.0] - 2026-12-22

### Added

- Emergency triage (schema 37): `triage_assessments` score an animal
  at one branch on the five-category scale (1 red/resuscitation to
  5 blue/non-urgent, reassessment targets 15/30/60/120/240 minutes)
  with the vitals snapshot taken at the door - heart and respiratory
  rate, temperature, mucous membrane, capillary refill time, pain
  score and mentation, range-checked in the domain and mirrored by
  schema CHECKs. The disposition (`admit`, `treat_and_discharge`,
  `refer`, `euthanasia_discussed`, `dead_on_arrival`) may stay
  pending while the animal waits and is then set once, stamped and
  final; an `admit` disposition may link the open admission it led
  to. A snapshot that reads sicker than its category surfaces
  derived `red_flags` warnings, never a refusal. A deceased animal
  refuses new triage except recording that it was dead on arrival,
  which creates or links the `dead_on_arrival` death record in the
  same transaction at category 1 with no vitals snapshot.
- Critical-care monitoring: `monitoring_charts` watch an animal,
  usually through its admission (one active chart per admission),
  at an interval of 5-1440 minutes, and `monitoring_observations`
  chart heart/respiratory rate, temperature, SpO2, blood pressure
  as a pair, pain and mentation only while the chart is active.
  Closing a chart requires a reason; recording a death closes the
  animal's active charts in the same transaction.
- `triage assess/list/show/disposition/reassessment-overdue/summary`
  and `critical-care chart-start/chart-list/chart-show/chart-close/
  observe/observations/trend/overdue/summary` commands (clinical
  mutations are veterinarian-or-nurse in strict mode). The trend
  reports first/latest/min/max/average/count per parameter in SQL
  with a deterioration verdict; overdue lists carry due instants
  and whole minutes overdue; summaries include zero rows.
- Triage and monitoring quality checks
  (`triage_reassessment_overdue`, `triage_admission_mismatch`,
  `monitoring_observation_overdue`,
  `monitoring_chart_admission_closed`), undispositioned triage and
  active charts block branch deactivation, and assessments, charts
  and observations export for the record and count in `health`.

### Changed

- Shared helpers replace per-domain copies: mentation scale,
  blood-pressure pair rule and temperature presentation in
  `validation`; `actual_instant`/`past_instant_or_now` for the
  refuse-the-future stamp; `hospital.admission_ward_row` for
  admission link validation; `common.fetch_filtered` for
  optional-filter lists; `metric_trend` generalised to
  first/latest/min/max/average/count over a named time column
  (surgery and ward trends gain first/average); and shared result
  bases (`CreatedResult`, `NotesResult`, `DaysOverdueResult`,
  `AnimalRefResult`, `OwnerRefResult`, `ActiveResult`) for the
  field groups result shapes redeclared. Duplication ceilings
  ratchet down to 22.98%/28/0.

## [0.42.0] - 2026-12-22

### Added

- Diagnostic imaging (schema 36): `imaging_studies` for
  radiography, ultrasound, CT, MRI and endoscopy across body
  regions, moving requested -> scheduled -> performed -> reported
  -> closed, or cancelled with a reason before performance (an
  urgent study may be performed straight from requested). Studies
  carry priority, sedation/anaesthesia with its link note, external
  referral provider, an optional fee in minor units and an optional
  visit link; new requests refuse a deceased animal. One
  `imaging_reports` row per study (veterinarian reporter, findings,
  impression, recommendation) is written only after performance; a
  critical report must record who was communicated to and when
  before the study may close. `imaging_measurements` record named
  values with units on performed, unclosed studies.
- `imaging request/list/show/schedule/perform/cancel/report/
  measure/communicate/close` commands (reporting is
  veterinarian-only and critical communication veterinarian-or-
  nurse in strict mode), plus `imaging unreported-overdue`,
  `imaging critical-uncommunicated`, `imaging turnaround`
  (request-to-performed and performed-to-reported average/median
  minutes per modality, computed in SQL) and
  `imaging modality-summary`/`branch-summary` with zero rows.
- Imaging quality checks (`imaging_visit_mismatch`,
  `imaging_unreported_overdue`, `imaging_critical_uncommunicated`),
  open studies block branch deactivation, and studies, reports and
  measurements export for the record and count in `health`.

### Changed

- Invoice status is derived in one place: migration 36 recreates
  the `invoice_totals` view so the issued-family status
  (issued/partially_paid/paid) is computed from the ledger, and the
  stored column is only the draft/issued/void lifecycle gate. The
  stored-status refresh in payments is deleted; billing filters,
  bundle and transfer export all read the derived status. A fully
  discounted issued invoice now derives `paid` immediately, and
  `invoice_status_balance_mismatch` now flags money recorded
  against a draft or void invoice.
- Typed result shapes for operational reporting, rota coverage and
  hours, payroll/timesheets and anaesthesia drugs, deleting the
  hand-rolled dict fetching and casts there; shared result bases
  (branch-code, staff, dated, period, audited), a shared imaging
  summary query, shared invoice-totals DDL generation (migration
  9's SQL byte-identical) and a shared overdue working-column
  strip replace repeated declarations. Duplication ceiling
  ratcheted 23.19 -> 23.10.

## [0.41.0] - 2026-12-22

### Added

- General death records (schema 35): one immutable `death_records`
  row per animal for every manner - euthanasia, natural, inpatient,
  dead on arrival, unknown - backfilled from existing euthanasia
  records. Euthanasia recording and the hospital deceased exit
  create the linked death record in the same transaction; an
  inpatient death links and closes its admission. Derived
  `deceased`/`deceased_at` and the living-animal booking guard now
  read the death record, whatever the manner.
- `death record/list/show/summary/future-bookings` commands
  (summary per branch and manner, zero rows included; recording a
  non-euthanasia death is veterinarian-or-nurse in strict mode).
  Body-care arrangements and condolences hang off the death record
  for every manner (`--record-id` names it); branch aftercare
  summaries count all deaths.
- Open future bookings for deceased animals are listed by
  `death future-bookings` and flagged by the new
  `deceased_future_booking` quality check; recording a death never
  auto-cancels - cancellation stays an explicit operator act.
- Death records export for the record and count in `health`.

### Changed

- Typed result shapes for inventory/stock/stock-counts, laboratory
  and actor results, deleting the hand-rolled dict fetching and
  casts there; shared summary count-column SQL and shared
  branch/created result bases replace repeated declarations.
  Migration 34's generated SQL is byte-identical; its body-care and
  condolence DDL is now generated once for versions 34 and 35.

## [0.40.0] - 2026-12-22

### Added

- End-of-life care (schema 34): `euthanasia record/list/show` writes
  the death record - one per animal, with the client's consent
  (reference, who recorded it and when) at or before the act, an
  active attending veterinarian, an optional staff witness, owner
  presence, a reason category and method notes; the owner is
  snapshotted from the animal and the branch defaults to the
  attending vet's home branch. Animals carry no stored status, so
  `deceased`/`deceased_at` on animal results derive from this record
  and a deceased animal refuses new appointments, boarding stays,
  service bookings, tele consults, home visits, surgery cases,
  admissions and waitlist entries through the one shared
  living-animal guard. `body-care arrange/list/show` hangs one
  arrangement off each death; its type (`individual_cremation`,
  `communal_cremation`, `burial`, `client_collection`, `donation`)
  decides the forward-only lifecycle - individual cremation runs
  `arranged -> collected_by_provider -> cremated -> ashes_returned`
  (ashes return method and recipient exist only there), communal
  cremation completes after cremation, burial and donation are
  collected then completed, client collection completes straight
  from arranged - with a stamp per step, no step predating the last,
  paw-print/keepsake flags, provider name and quoted fee.
  `body-care collection-overdue` and `body-care ashes-overdue` list
  bodies still awaiting collection and individual ashes still
  unreturned past their windows. `condolence record/list` keeps
  append-only condolence communications against the death and
  `condolence due` lists deaths still owed one past the deadline.
  `euthanasia branch-summary` and `body-care provider-summary` count
  deaths, arrangements, condolences and fees per branch and per
  provider. Recording a euthanasia is veterinarian-only in strict
  mode. Typed `results_end_of_life` shapes, health counts, and
  euthanasia records, body-care arrangements and condolences export
  for the record only.

### Changed

- Surgery cases and procedures return typed `results_surgery`
  shapes instead of `dict[str, Any]`; the hand-rolled case converter,
  manual list query, duplicated procedure SELECT and the lifecycle's
  copy of the transition guard are deleted in favour of the shared
  helpers, and scheduling/rescheduling share one team-plus-clash
  slot check. Shared `AnimalOwnerBranchResult`/`AuditedResult`
  result bases, a shared optional-fee parser in `money.py`, and the
  condolence-due and body-care overdue lists now run on
  `common.fetch_overdue`.

## [0.39.0] - 2026-12-22

### Added

- Home visits (schema 33): `home-visit add/list/show` schedule one
  active staff member to one animal at the client's address,
  dispatched from the staff member's home branch unless `--branch`
  names another active branch. The client is derived from the animal
  (naming a different owner refuses) and the address snapshots the
  owner's address on file or the `--address` given, so a later house
  move never rewrites where a past visit happened. The scheduled
  window (15 minutes to 12 hours) occupies the staff member and the
  animal under the shared conflict rule, so it cannot double-book an
  appointment, surgery case, tele consult or another home visit;
  travel distance, travel time and the quoted visit fee are optional
  planning figures. The lifecycle `depart -> arrive -> complete`
  moves `scheduled -> en_route -> in_progress -> completed`, with
  cancellation from any non-terminal state and no-show only before
  arrival, both with a reason, and terminal states final; departing
  or cancelling a visit that has not started closes at the scheduled
  end, a no-show cannot predate the scheduled start, and completion
  cannot predate the scheduled start or arrival. Completion requires
  findings and writes the outcome row in the same transaction,
  optionally replacing travel estimates with actuals; a
  `--follow-up-by` date makes follow-up required, and
  `home-visit follow-up-overdue` lists those whose date has arrived.
  `home-visit upcoming` lists visits still to happen in a horizon,
  and `staff-workload` / `branch-workload` summarise visits by
  status with travel and fee totals, zeroes included. Future home
  visits block branch deactivation. Typed `results_home_visits`
  shapes, health counts, and home visits and outcomes export for the
  record only.

### Changed

- Consolidation in the touched code, deleting the copies:
  `common.fetch_overdue` owns the as-of/limit/fetch/days-overdue
  shape the eight due and overdue lists repeated; insurance and
  branches adopt typed result shapes (`results_insurance`,
  `results_branches`) over the shared fetch helpers, with the policy
  status guard and list limit moving onto `require_transition` and
  `fetch_limited`; and `cli_dispatch.transition_specs` /
  `add_period_arguments` own the lifecycle-verb dispatch tables and
  `--from`/`--to` period pairs the CLI modules expanded by hand.

## [0.38.0] - 2026-12-22

### Added

- Behaviour and training (schema 32): behaviour assessments score
  an animal 0-5 on fear, aggression, anxiety, sociability and
  handling in one context (`clinic`, `home`, `boarding`), recorded
  by any active staff member - there is no behaviourist or trainer
  role, so the assessor, trainer and incident reporter are named
  staff of any role - with `behaviour-assessment trend` aggregating
  first, latest, minimum, maximum, average and change per dimension
  in SQL, optionally within one context. Training plans pursue one
  goal by `positive_reinforcement`, `desensitisation`,
  `counter_conditioning` or `other`, one open (active or paused)
  plan per animal and goal, moving `active <-> paused` to
  `completed` or `cancelled`; sessions log only while a plan is
  active, never in the future or before it started, 5-240 minutes
  scored 0-10, and `training-plan progress` compares the first
  three sessions with the last three plus a least-squares slope per
  session, while `training-plan overdue` lists open plans past
  their review date. Behaviour incidents (bite, scratch, lunge,
  escape, resource guarding, other) are graded 1-5; severity 4-5
  requires explicit follow-up, resolves only by a staff member
  other than the reporter, and while open blocks boarding
  reservations and service bookings for that animal through one
  shared guard. Typed `results_behaviour` shapes, health counts,
  and assessments, plans, sessions and incidents export for the
  record only.

### Changed

- Consolidation in the touched code, deleting the copies:
  `common.fetch_limited` owns list limit validation and the LIMIT
  clause for 34 typed list functions, `common.PAUSABLE_TRANSITIONS`
  is the one active/paused/completed/cancelled machine wellness
  enrolments and training plans share, `validation.parse_start_review`
  validates the start/review date pair nutrition and training plans
  carry, and `validation.parse_as_of` takes the due/overdue lists'
  limit so the pair is checked in one place.

## [0.37.0] - 2026-12-22

### Added

- Reproduction and breeding (schema 31): heat cycles for intact
  females, never overlapping and blocked by an open cycle; matings
  naming exactly one sire - a registered intact male of her species
  or an external sire for `ai`, `frozen` or `thawed` insemination by
  a veterinarian, natural service recorded by any active staff -
  with parent age bounds and a `heat_window` warning
  (`in_heat`/`near_heat`/`outside_heat`/`no_heat_recorded`) instead
  of a refusal outside a recorded season. Pregnancy checks by a
  veterinarian (ultrasound, palpation, x-ray, hormone) derive the
  estimated due date from the mating and species gestation (dog 63
  days, cat 65, other species 60); only a pregnant result carries a
  due date or foetus count, and `pregnancy-check due` lists
  pregnancies due within a window, overdue included, until a litter
  or later check removes them. Litters must add up (alive plus
  stillborn equals total, 1-30), sit within gestation plus or minus
  three weeks of a named mating, one litter per mating; neonates
  never outnumber the litter or contradict its stillborn and
  born-alive counts, with birth weights and an optional link to the
  animal record created for the offspring. `breeding summary`
  reports cycles, matings, pregnancy rate over checked matings,
  litters, average litter size and survival for either parent.
  Typed `results_breeding` shapes, health counts, and heat cycles,
  matings, pregnancy checks, litters and neonates export for the
  record only.
- Owner identity is now Marwan Othman
  <othmanmarwan472@gmail.com> (github.com/marwanothman99) in package
  metadata, licence and README; past history is unchanged.

### Changed

- Consolidation in the touched code, deleting the copies:
  `common.result_getter` derives its WHERE clause and id field from
  the SELECT alias and label instead of restating them at all 48
  domain getters, and the transition guard and status audit take
  positional arguments, collapsing their multi-line keyword calls
  across the status movers.

## [0.36.0] - 2026-12-22

### Added

- Inpatient hospitalisation (schema 30): ward cages are a branch's
  inpatient places (`standard`, `isolation` for exactly one
  contagious animal, `oxygen`, intensive-care `ic`) with capacity
  and optional weight limits. Admissions put one animal in one cage
  under an attending veterinarian based at the ward's branch, judged
  half-open by discharge with one open admission per animal, moving
  `admitted -> stable <-> critical`; discharge requires the written
  summary and no active fluid orders, transfer and death require a
  reason, and every admission reports its length of stay.
  Observation charts record temperature (exact tenths), heart and
  respiratory rate, pain score, appetite and mentation inside the
  stay, with a min/max/latest trend; fluid orders run one type at
  1-2000 ml per hour without same-type overlap, volume deriving
  from rate and duration. Ward census and overdue-discharge lists
  report per branch and kind. Ward cages import as reference data;
  admissions, charts, fluid orders and summaries export only, and a
  branch with open admissions cannot deactivate.

### Changed

- Shared helpers replace hand-rolled copies across domains: plain
  inserts, audit-now entries, instant-or-now stamps, vital-sign
  bounds and temperature parsing, the SQL metric trend, active-staff
  and capacity/weight guards, CLI id-verb parsers, and domain
  getters built from the shared result getter.

## [0.35.0] - 2026-12-22

### Added

- Preventive wellness (schema 29): screening protocols are
  reference data for one species (or `any`) at one life stage
  (`puppy`, `kitten`, `adult`, `senior`, `any`) with a repeat
  interval and a checklist of exam, blood, urine, faecal, dental,
  weight, vaccination-review and parasite items, each required or
  optional. Life stage derives from species and birth date in
  whole days (dogs puppy under a year, senior from seven years;
  cats kitten under a year, senior from ten; other species
  juvenile, then adult, senior from seven), and an animal with no
  recorded birth date cannot enrol on a life-stage-specific
  protocol. One open enrolment per animal and protocol;
  enrolments pause and resume or complete and cancel finally, and
  pausing never moves the due date. A wellness check by an active
  veterinarian works through the checklist: required items must
  be recorded, a skipped required item needs its reason, an
  abnormal item needs its finding, and a check with an abnormal
  item cannot pass overall; recording a check sets the next due
  date one interval after the visit. Parasite treatments record
  flea, tick, worm, heartworm or combined cover with the kind's
  default interval (monthly, worming quarterly) or an override,
  never the same kind twice on one day, and only the latest cover
  of each kind counts as due. `wellness-enrolment overdue` lists
  checks that have arrived and `compliance` reports the
  up-to-date percent per branch and species, computed in SQL.
  Typed `results_wellness` shapes from the start, health counts,
  protocols and items importable as reference data, enrolments,
  checks and treatments export-only.
- Consolidation in the touched code, deleting the copies:
  `parse_past_date` and `parse_past_or_today` in `validation`
  replace the hand-rolled parse-then-refuse-future pairs across
  chronic, dental, nutrition and registry dates;
  `common.with_days_overdue` is the one overdue enrichment behind
  chronic, dental, nutrition and wellness due lists;
  `cli_dispatch.status_specs` builds the status-verb dispatch
  entries chronic schedules, nutrition plans and wellness
  enrolments share, and `table_handler` is every CLI module's
  handler over its table; `common.result_getter` builds the typed
  by-id getters chronic, dental and wellness domains repeated,
  and `common.apply_transition` guards, writes and audits the
  plain status moves.

## [0.34.0] - 2026-12-22

### Added

- Chronic disease management (schema 28): a chronic condition
  registers a long-lived diagnosis (`diabetes`, `ckd`,
  `hyperthyroid`, `epilepsy`, `arthritis` or a labelled `other`)
  with the diagnosing veterinarian, an optional stage, a review
  cadence and an all-or-none target range for one monitoring
  metric in integer milli-units. Monitoring readings (clinic, home
  or a same-animal lab order) follow per-metric unit allowlists and
  plausible value ceilings, with `in_target` derived only when
  metric and unit match the target. Medication schedules prescribe
  one drug over a window - the same drug cannot overlap itself,
  paused schedules included - and move active/paused/stopped;
  adherence is logged once per due day inside the window, with the
  report's taken percent computed in SQL plus the current missed
  streak. Flare episodes record exacerbations, one open per
  condition. Conditions move `active <-> remission` and resolve
  only with a reason and date, after which the record closes to
  new readings, schedules and flares. `chronic-condition
  review-due` lists open conditions whose review has arrived and
  `summary` reports latest readings, in-target and adherence
  percents, open flares and review overdue days per condition.
  Typed `results_chronic` shapes from the start, health counts,
  and export-only transfer entities.
- Consolidation in the touched code, deleting the copies: the
  shared `--animal-id`, date, instant, `--status` and defaulted
  `--limit` CLI arguments are `cli_dispatch` helpers used by every
  CLI module; `require_not_future` and `overdue_days` live in
  `validation`, replacing the dental copy, the hand-rolled future
  checks in nutrition and registry birth dates, and the copied
  overdue arithmetic; health counts generate their UNION ALL from
  the closed literal table list; migration-upgrade tests share
  `seed_legacy_owner` from conftest.

## [0.33.0] - 2026-12-22

### Added

- Dental health (schema 27): dental charts are a veterinarian's
  examination of an animal's mouth on one day, graded overall 0-4
  and optionally tied to a visit of the same animal. Tooth findings
  record individual teeth by modified Triadan code (quadrant 1-4,
  position 01-11) with a finding (`healthy`, `plaque`, `tartar`,
  `gingivitis`, `periodontal`, `fracture`, `missing`, `resorption`,
  `mobility`) and severity 0-3; one finding per tooth per chart, so
  a missing tooth cannot carry another finding in the same
  examination, and no severity may exceed the chart's overall
  grade. Dental treatments (`scale`, `polish`, `extraction`,
  `root_canal`, `crown`, `filling`, `other`) are planned from a
  chart, scheduled, then done or cancelled; extraction, root canal
  and crown completion requires linking a discharged surgery case
  for the same animal, the anaesthetic the work was done under.
  `dental-treatment overdue` lists pending work past its planned
  date and `dental-treatment summary` reports the latest chart, its
  finding counts and pending, overdue and done treatments. Typed
  `results_dental` shapes from the start, health counts, and
  export-only transfer entities.
- Consolidation in the touched code, deleting the copies: the
  cross-animal link guard is one shared `require_same_animal`, every
  pure `*_from_row` converter is built by `common.row_converter`
  from its shape (the one Row cast), the report-date default is
  `validation.parse_as_of`, the shared `--limit`/`--as-of` CLI
  arguments have dispatch helpers, CLI command registration loops
  the handler-module map, and the migration-era partition test is
  table-driven over the era modules.

## [0.32.0] - 2026-12-22

### Changed

- Typed domain results, part two (no behaviour change): the
  billing, boarding, grooming/daycare and nutrition domains -
  price items, invoices, invoice lines, payments, credit notes,
  refunds, kennels, boarding stays, service areas, packages,
  package purchases, service bookings, service occupancy,
  nutrition plans, weight entries, plan reviews and plan
  progress, plus their composite records - now return declared
  `TypedDict` shapes from the new `results_finance`,
  `results_services` and `results_nutrition` modules instead of
  `dict[str, Any]`, with keys mirroring the SELECT lists exactly
  plus the derived keys presented beside them (formatted money
  twins, `sessions_remaining`, `days_overdue`), nullable columns
  typed `| None` and 0/1 columns typed `bool`. Row conversion,
  boolean fix-ups and those derivations live once in the
  `*_from_row` converters driven by the shared `fetch_result` /
  `fetch_results` helpers; that SQLite Row boundary is the one
  documented cast, and mypy strict passes with no `Any` escapes
  left in those domains. Runtime payloads stay plain dicts, so
  CLI text and `--json` output are byte-identical, and tests pin
  each result's exact key set against its declared shape.
- Consolidation in the touched code, deleting the copies: the
  kennel/area weight-limit guard is one shared helper, the
  payment/credit/refund status and segregation guards are one
  table-driven check, boarding and service-booking status stamps
  use the closed stamp-column map, the registry/clinical Row
  converters share the common boolean fix-up instead of their
  own copy, and redundant `int()`/`str()` conversions the types
  now make unnecessary are gone throughout these domains and
  their price-code callers.

## [0.31.0] - 2026-12-22

### Changed

- Typed domain results (no behaviour change): the registry,
  scheduling and clinical domains - owners, animals, staff, rooms,
  appointments, waitlist entries, visits, diagnoses, treatments,
  vaccinations and care plans, plus their composite records - now
  return declared `TypedDict` shapes from the new `results` module
  instead of `dict[str, Any]`, with keys mirroring the SELECT lists
  exactly, nullable columns typed `| None` and 0/1 columns typed
  `bool`. Row conversion and boolean fix-ups live once in the
  `*_from_row` converters driven by shared `fetch_result` /
  `fetch_results` helpers; that SQLite Row boundary is the one
  documented cast, and mypy strict passes with no other `Any`
  escapes in those domains. Runtime payloads stay plain dicts, so
  CLI text and `--json` output are byte-identical, and tests pin
  each result's exact key set against its declared shape. The CLI
  renderer accepts any `Mapping`.
- Consolidation in the touched code, deleting the copies: the
  appointment status machine uses the shared transition guard, the
  booking-duration bounds (appointments, waitlist, surgery), the
  booster/plan interval bounds and the positive-weight guard each
  live in one helper, get-by-id lookups share the positive-id
  guard (its message now consistently names the offending value),
  and audit entries use the shared stamped-now helper throughout
  these domains.

## [0.30.0] - 2026-12-22

### Added

- Payroll hours (migration 26): effective-dated pay rates
  (`pay-rate set/list`, same-date setting corrects in place) and
  timesheet periods per branch (`timesheet create/list/show/
  generate/entry-add/entry-remove/submit/approve/export/lock/
  report`) that never overlap another period at the same branch and
  move open -> submitted -> approved -> exported -> locked.
  Generation reconciles entries with the branch's published and
  completed shifts overlapping the window - planned and cancelled
  shifts pay nobody, minutes clip to the window on the day they
  start, changed shifts update their entry, vanished shifts lose
  theirs, manual overtime/on-call/leave entries are preserved - and
  is idempotent. A person's day holds at most 1440 minutes across
  all entries. Submitting an empty period refuses; the approver
  must differ from creator and submitter. The report flags overtime
  past 8 hours a day or 40 a week (larger figure, no premium) and
  computes gross in exact cents at the rate in force per work date,
  rounded half-up once per person; a missing rate is reported
  partial and export refuses naming the staff. Export writes a
  formula-neutralised `0600` CSV and returns the JSON summary;
  locking follows export. Unlocked periods block branch
  deactivation. Pay rates, periods and entries export for the
  record only. In strict mode rates, approve, export and lock need
  a manager.

### Changed

- Purchase-order reads and SQL-derived totals moved to
  `procurement_queries` (re-exported from `procurement`, no
  behaviour change), bringing `procurement.py` from 305 to 236
  lines. The CLI handler table is built from a module-to-commands
  map, and the submit/approve/lock status-step factory shared by
  purchase orders and timesheets lives once in `common`, with both
  local copies deleted.

## [0.29.0] - 2026-12-22

### Added

- Procurement (migration 25): suppliers with a unique code and lead
  time (`supplier add/list/deactivate`), a preferred supplier per
  medicine (`medicine set-supplier`), and purchase orders per
  supplier and branch (`purchase-order create/add-line/remove-line/
  list/show/submit/approve/cancel/receive/reorder/generate`). Lines
  are edited only in draft, submitting an empty draft refuses, and
  the approver must differ from both creator and submitter.
  Receiving against an approved order lands stock in a named lot
  with a future expiry through the movement ledger (controlled
  medicines still need a witness), derives
  `partially_received`/`received` from the lines, and refuses
  over-receipt whole. The reorder report lists medicines at or
  below reorder level per branch with a suggested quantity topping
  up to twice the reorder level net of open orders, and `generate`
  drafts an order for a supplier's preferred medicines from it.
  Suppliers import; purchase orders export for the record only.
  Open orders block supplier and branch deactivation.

### Changed

- Batch creation for a lot at a branch is one shared
  `ensure_batch` behind manual receipt, branch transfer and
  purchase-order receipt; audit entries stamped now and boolean-row
  list queries likewise share one helper each, with no behaviour
  change.

## [0.28.0] - 2026-12-22

### Added

- Client communications (migration 24): owner preferences
  (`preference show/set`, documented defaults flagged `is_default`,
  quiet hours overnight in UTC), append-only consent per purpose
  (`consent record/list/check`, latest row current), and a
  communications log (`communication queue/record-inbound/list/show/
  mark-sent/mark-delivered/mark-failed/summary/stale`). Marketing
  requires opt-in plus granted consent; transactional purposes are
  allowed unless declined/revoked; preferred channel `none` blocks
  all but billing; quiet hours defer via `scheduled_after`.
  Preferences import; consent and log export for the record only.

### Changed

- Referrals split into `referrals` (create/get/list/awaiting),
  `referral_lifecycle` (transitions and expiry) and
  `referral_records` (documents/notes) with no behaviour change;
  the expire sweep is one batched update with batched audit inserts.

## [0.27.0] - 2026-12-22

### Added

- Referrals between branches and to external specialists
  (migration 23). `referral create/list/show` drafts a referral for
  one animal from the referring veterinarian's branch to exactly one
  destination: another branch, optionally naming the receiving
  veterinarian based there, or an external specialist named in free
  text. Naming both destinations or neither, referring to the
  origin branch, an inactive referring or receiving veterinarian,
  or a receiver based at the wrong branch all refuse. Urgency sets
  the response window - `expires-on` defaults 2 days out for an
  emergency, 14 for urgent and 60 for routine, overridable with a
  future date - and the window bounds the wait for an answer, not
  the treatment. `referral document/documents` keeps the document
  checklist (`history`, `lab`, `imaging`, `consent`, `other`): the
  clinical summary is required at creation for every urgency, and
  urgent and emergency referrals need at least one attached
  document before `referral send`; routine referrals may go with
  the summary alone. `referral accept/decline` records the answer
  under segregation of duties: the actor who sent an internal
  referral cannot accept or decline it, while an external answer is
  recorded by the sending clinic and is exempt. Accepting after the
  response window refuses; a late decline is still recorded.
  `referral schedule` links a booked appointment for the same
  animal starting after the referral was sent, with the receiving
  veterinarian when named, otherwise at the destination branch, and
  no appointment serves two referrals. `referral complete`
  requires an outcome at or after the appointment start;
  `referral cancel` works from any non-final state with a reason,
  as does declining. `referral expire` sweeps sent referrals past
  their window to `expired`, and a draft held past its window can
  no longer be sent. `referral note/notes` keeps the timeline,
  including addenda after completion. `referral awaiting` reports
  sent referrals still waiting, emergency first then longest
  waiting, with days waiting, overdue flags and counts by urgency
  and destination. A branch with open referrals in either direction
  cannot be deactivated. Referrals, their documents and notes
  export for the record only; recreating them would forge a
  clinical handover and its response. Health counts cover the new
  tables, and every referral command is classified for strict-mode
  authorisation.

### Fixed

- A missing surgery vitals row now raises the typed
  `NotFoundError` instead of an `AttributeError`: `_get_vitals`
  passed a possibly-`None` row to the row formatter. It now goes
  through the shared fetch-or-not-found helper, with a regression
  test.

### Changed

- Referral documents and notes share one guarded child-insert
  shape instead of two copies, and the coverage floor rises to
  94.95 (measured 95.00).

## [0.26.0] - 2026-12-22

### Added

- Telemedicine consultations with consent records (migration 22).
  `tele-consult book/list/show` books one active veterinarian for one
  animal over video, phone or chat for 5 minutes to 4 hours, optionally
  on a branch's list and optionally with recording planned; the window
  occupies the veterinarian and the animal under the shared conflict
  rule, so tele consults, in-person appointments and surgery cases
  cannot double-book each other (half-open; cancelled, no-show and
  failed consults free their slot, completed ones keep it).
  `tele-consult consent/consents` records the owner's consent decisions
  append-only - the latest row per type (`treatment`, `recording`,
  `data_sharing`) is the current position and the full history stays
  listed - by verbal, written or electronic method, and only the
  animal's owner can consent. A consult cannot start until treatment
  consent is granted, plus recording consent when recording was
  booked; `data_sharing` is recorded but never gates care. Recording
  consent moves the consult between `consent_pending` and `ready` as
  the gate opens and closes, a declined treatment consent blocks the
  start until a later grant supersedes it, and only a granted consent
  can be revoked. Withdrawing consent mid-consult sets a wrap-up flag:
  no new advice or prescription references until consent is granted
  again, only a plain note and then completion or failure.
  `tele-consult start/complete/cancel/no-show/fail` runs the lifecycle:
  video and chat consults need a meeting reference by the start,
  completion requires an outcome and can flag follow-up, failure
  requires a reason, a no-show can only be marked at or after the
  scheduled start, and cancellation closes at the scheduled end.
  `tele-consult note/notes` keeps the timeline of notes, advice and
  prescription references (a reference to a prescription issued
  through the usual clinical route, not prescribing itself). Tele
  consults, consent records and notes export for the record only;
  recreating them would forge consent and clinical advice. Health
  counts cover the new tables.

### Changed

- The one-row getter shape is a shared helper (`common.fetch_dict`,
  with `common.bool_fields` accepting its dicts) instead of a
  fetch-row/convert pair copied into every getter, and the CLI-clinic
  seed, inactive-veterinarian, second-animal and export-only test
  setups are shared conftest helpers.

## [0.25.0] - 2026-12-22

### Added

- Nutrition and weight-management plans (migration 21).
  `nutrition-plan add/list/show/pause/resume/cancel/achieve` starts a
  veterinarian's plan for one animal: a `lose`, `gain` or `maintain`
  goal (maintain within 2%), start and target weights whose direction
  must match the goal, a daily calorie allowance with the food and
  grams that deliver it, and a review date. One plan per animal is
  active at a time, enforced by a partial unique index; a paused plan
  does not block a new one and resuming into a clash refuses.
  Achieved and cancelled plans are final and record who closed them
  and why. `weight record/list` keeps the append-only weight history
  with optional body condition score (1-9) and visit, manual or
  service source; entries are never future-dated, a second entry on
  the same day supersedes the first for progress while both remain
  listed, an entry without a plan attaches to the active plan, and
  the animal's headline weight follows its newest entry.
  `nutrition-plan progress` reports change, percent of goal travelled
  (over 100 when overshot, `null` for maintain), the weekly rate
  between first and last entry, and the projected target date at that
  rate. `nutrition-plan review/reviews` records the reviewing
  veterinarian's decision - continue, adjust, achieve or pause; a
  review is the only way to change the calorie allowance, and
  achieving, by review or directly, is refused until the latest
  recorded weight crosses the target. `nutrition-plan overdue` lists
  active plans past their review date, most overdue first. Plans,
  weight entries and reviews export for the record only; recreating
  them would forge clinical history. Health counts cover the new
  tables.

### Changed

- Bounded-integer validation, the UTC calendar day and CLI command
  groups are shared helpers (`validation.require_bounded_int`,
  `validation.utc_today`, `cli_dispatch.add_group`) instead of
  per-module copies.

## [0.24.0] - 2026-12-22

### Added

- Grooming and daycare services (migration 20). `service-area
  add/list/occupancy` manages a branch's grooming salon and daycare
  rooms, each with a concurrent capacity and optional weight limit;
  occupancy reports bookings, peak concurrency and utilisation per
  area for a date. `package add/list` defines prepaid session
  bundles of one kind with a validity window; `package-purchase
  buy/list/cancel/expire` sells them to an animal with the expiry
  derived from validity counting the purchase day, sweeps purchases
  past expiry, and cancels only unused purchases with no pending
  bookings, never by the actor who sold them. `service-booking
  book/list/check-in/complete/cancel/no-show` books 15-minute to
  72-hour half-open windows: overlapping booked, checked-in and
  completed bookings count against area capacity, an animal cannot
  be in two areas at once, and weight limits refuse overweight or
  unweighed animals. A booking against a purchase reserves one
  session and spends it exactly once on completion, never on
  check-in; exhausted, expired or cancelled purchases, kind
  mismatches and bookings outside the validity window refuse. In
  strict mode, adding areas and packages and cancelling purchases
  need a manager. Service areas and packages export and import as
  reference data; purchases and bookings export for the record
  only. Health counts cover the new tables, and a branch with
  active service bookings cannot be deactivated.

### Changed

- Shared helpers now carry the repeated shapes: row lookup with a
  typed not-found, list fetching, boolean row fields, positive
  list limits, status-transition guards, status audit entries and
  CLI status-verb parsers. Coverage floor raised to 94.30%.

## [0.23.1] - 2026-12-22

### Fixed

- Entity CSV export now neutralises spreadsheet formula injection in
  free-text cells through the same shared `csv_cell` helper the
  controlled-register export uses (leading `= + - @`, including after
  spaces/tabs); CSV import strips the apostrophe back off so exports
  round-trip exactly. Entity import and controlled-register
  verification read files through the bounded reader (10 MB limit,
  checked from metadata before reading), like the bundle and HL7
  paths already did.

## [0.23.0] - 2026-12-22

### Added

- Interoperability export formats (`docs/interoperability.md`, with
  the honest scope stated there: inspired by the standards, not
  certified implementations). `bundle export/import/validate`
  exchanges one animal's record as a deterministic FHIR-inspired
  JSON bundle under a closed Pawkeeper profile: references resolve
  inside the bundle, unknown resource types, fields and extensions
  refuse with typed errors, `--since`/`--branch` filters keep
  reference closure, import recreates the clinical record through
  the domain creators with natural-key duplicate skipping and
  per-resource savepoints, and financial/audit resources are
  exported for the record and reported not-importable (partial
  import exits 1). `hl7 lab` writes an HL7-style `ORU^R01` for a lab
  order, `hl7 animal` an `ADT^A08` demographics message, and
  `hl7 validate` parses that documented subset strictly; delimiter
  escaping (`|^~\&` and CR/LF) round-trips exactly. Export files
  are `0600`; in strict mode exports need a manager or veterinarian
  and bundle import a manager.

### Changed

- Every CLI dispatch chain is table-driven through the shared
  dispatch table; invoice status derivation moved into SQL over the
  `invoice_totals` view; health table counts are one literal
  `UNION ALL` query with no assembled SQL. Coverage floor raised to
  93.1% and the duplication ceiling ratcheted to 23.9%.

## [0.22.0] - 2026-12-22

### Added

- Data-quality checks (`quality check` / `list-checks` / `repair`):
  a declarative registry of 51 set-based checks by area (registry,
  clinical, care, finance, stock, operations) returning typed
  findings (severity error/warning/info, code, entity, entity id,
  detail, branch) with summary counts by severity and code.
  Coverage: reference integrity beyond foreign keys (invoice, claim,
  surgery follow-up, care-plan event, lab, waitlist and polymorphic
  reminder links that resolve but disagree; appointment and shift
  overlaps; kennel over-capacity); stale records (booked or
  checked-in appointments past their end, open visits, planned
  treatments older than 30 days, boarding past checkout, published
  rota shifts never completed, policies active past their end date,
  submitted claims ageing past a configurable threshold, overdue
  unsent reminders, stale lab orders, surgery cases, care plans and
  invoice drafts); duplicates past exact-match unique constraints
  (owner name+phone, microchip and staff-email case/spacing
  variants, animal identity, medicine name+unit, insurer name
  variants - same-named rooms/kennels at different branches are
  legal and not flagged); ledger-recomputed consistency (invoice
  discount/balance/status against lines, payments and credits;
  claim lines, totals and payouts against invoices; batch
  quantities and balance chains against stock movements, the
  controlled subset reusing the register balance proof; weights
  older than a year; overdue boosters by the vaccination report's
  latest-dose rule; expired stock on hand); and completeness
  (owner contact, animal record fields, facilities at inactive
  branches). `--check` and `--severity` filters are repeatable,
  `--branch` runs only branch-scoped checks, `--as-of` judges
  staleness at a past instant. Exit 1 on any error-severity
  finding, 0 when clean or warning/info only, 2 for unusable
  input. Three safe repairs (lapse expired policies, cancel
  overdue unsent reminders, expire stale waitlist entries) are
  dry-run by default; `--apply` re-checks under the write lock and
  audits every changed row. Repairs are manager-only in strict
  mode; checks are reads. Health and the daily operations summary
  carry quality counts without stale data degrading health.

### Changed

- Billing and reporting CLI dispatch is table-driven like the
  registry and surgery CLIs, and all table-driven modules share one
  dispatch-table lookup. Period reporting split from point-in-time
  daily views (`reporting_daily.py`). The command reference now
  states the visiting-veterinarian rota exception correctly.
  Duplication ceiling ratcheted down (filtered duplicate share
  25.1% to 24.9%; repeated blocks held at 30).

## [0.21.0] - 2026-12-22

### Added

- Controlled-drug register audit and reconciliation (migration 19):
  period/branch/medicine register extracts with the running balance
  recomputed in SQL (opening + movements = closing) and typed
  findings for balance-chain breaks and batch mismatches; a
  witness-completeness audit covering surgery administrations and
  administered drugs with no matching movement; waste by
  reason/witness plus expired stock on hand; actor/witness activity
  patterns at documented deterministic thresholds (pair frequency,
  after-hours, witness concentration) reported as review prompts;
  discrepancy investigations opened manually, from a stock-count
  variance or automatically by a sign-off variance, with a notes
  timeline, open -> investigating -> resolved/escalated lifecycle and
  resolution segregated from the investigator; two-person periodic
  reconciliation sign-offs (counted versus ledger-recomputed book,
  variance in units and exact cents) that close the signed period to
  controlled movements through the single movement choke point; and
  a SHA-256 hash-chained register export (CSV/JSON) with offline
  verification naming the first break. Audit findings exit 1.
  Manager-only in strict mode: sign-off, investigation resolution
  and register export. Investigations, sign-offs and the movement
  register export and snapshot for the record; health and the
  operations summary count open investigations and recent sign-offs.

### Changed

- Registry CLI dispatch is table-driven like the surgery CLI, and
  the visit-branch lookup fails typed instead of indexing a possibly
  missing row.

## [0.20.0] - 2026-12-22

### Added

- Surgery scheduling and anaesthesia (migration 18): a procedure
  catalogue (typical duration, optional price link) and surgery cases
  occupying surgeon, anaesthetist (veterinarian or nurse, never the
  surgeon), theatre room (kind `surgery`) and animal at once, with
  half-open conflicts checked against appointments and other cases
  through one shared resource-conflict rule. Theatre branch governs
  the team: home-branch unless rota enforcement is on, when each
  person needs a published shift in their own role. Lifecycle
  scheduled -> admitted -> anaesthetised -> in_progress -> recovery ->
  discharged, plus cancelled/postponed with a reason and rescheduling
  that rechecks team, branch and conflicts; anaesthetising is gated
  on the pre-op checklist (fasting, consent, bloodwork, recorded
  weight). The anaesthesia record plans protocol drugs with exact
  Decimal dose arithmetic (mg/kg x weight, volume from concentration,
  missing weight refused), administers them through FEFO stock
  dispensing with the controlled-medicine witness rule and movements
  naming the case, and keeps a vitals timeline (heart/respiratory
  rate, SpO2, temperature, blood pressure; range-validated, trend
  min/max/latest in SQL) plus a complications log. Discharge requires
  recovery and post-op instructions, refuses with planned drugs
  outstanding, and can book the follow-up appointment and reminder
  atomically. A discharged case invoices once from the procedure
  price plus administered drugs; upcoming cases join the reminder
  outbox, theatre utilisation and case counts by procedure, status
  and outcome report per branch, and surgery rows export, snapshot
  and count in health, branch and daily summaries. Branch
  deactivation and shift cancellation refuse to orphan unfinished
  cases.

### Fixed

- Money formatting is shared instead of near-copied per domain; the
  store refuses a non-regular-file database path before connecting
  or chmodding it; claim eligibility recomputation takes an optional
  claim id instead of a `0` sentinel; booked-minutes aggregates round
  instead of truncating a floating-point minute count; invoice
  drafts, FEFO stock allocation and branch-summary period filters
  share one implementation each instead of per-domain copies.

## [0.19.0] - 2026-12-22

### Added

- Insurance claims (migration 17): insurers and per-animal policies
  (policy number unique per insurer, coverage percent, annual limit,
  deductible, per-claim excess and co-pay percent, active/lapsed/
  cancelled status, pre-existing condition exclusions by diagnosis
  code or line text). A claim is drafted from the lines of one or more
  issued invoices; the eligible amount is exact floored integer-cent
  arithmetic (exclusions, policy-year deductible remaining, excess,
  coverage, co-pay, annual-limit remaining), allocated to lines by
  largest remainder. Lifecycle draft -> submitted -> under_review ->
  approved/partially_approved/denied -> paid -> closed, with
  submission gated on a document checklist (invoice, clinical notes,
  lab results when required) and freezing the figures. Approved never
  exceeds eligible and a denial needs a reason; payouts reconcile to
  the claim's invoices as `insurance` payments reducing the owner
  balance, cannot exceed the approved amount outstanding, and are
  segregated pairwise from claim creation and decision recording.
  `claim ageing` and `claim insurer-summary` report open-claim
  buckets, approval rate and average days to decision; expiring
  policies join the reminder outbox, and insurance rows export,
  snapshot and count in health and the daily summary.

### Fixed

- `operations_summary` counts owners with balances with one SQL
  aggregate instead of fetching a capped owner list to count it; WAL
  `-wal`/`-shm` sidecars are tightened to `0600` on open; CLI dispatch
  is an explicit exhaustive command-to-module map refusing unknown
  commands with a typed error instead of an assertion; authorisation
  classification is fail-closed - every (command, action) pair is
  explicitly a read, any-registered-actor or role-restricted, pinned
  to the parser surface by test, and an unclassified pair is refused
  instead of defaulting to any registered actor.

## [0.18.0] - 2026-12-22

### Added

- Staff rotas (migration 16): weekly shift plans per branch with a
  draft-to-published workflow that locks published shifts, cross-branch
  shifts away from the home branch, and working-time refusals for
  overlap, under 11 hours of rest, shifts over 16 hours and weeks over
  48 hours. Enforcement is opt-in per branch (`rota enforcement CODE
  on`, off by default): when on, booking, rescheduling and waitlist
  promotion require a published veterinarian shift covering the
  appointment, which is what authorises a visiting veterinarian.
  Published shifts swap people with counterpart acceptance and manager
  approval, re-validated at approval. `rota coverage` reports vet
  cover and gaps in the 08:00-20:00 UTC window per branch and day;
  `rota hours` reports weekly minutes and overtime past 40 hours.
  Rota weeks, shifts and swaps export, snapshot and count in health.

### Fixed

- Duplicate `cli_branches` entry removed from CLI dispatch; stock-count
  completion reads current quantities in one batched query instead of
  one per line; the vaccination report splits overdue and due-soon in
  SQL without an arbitrary row cap; a boarding invoice writes its stay
  link in the INSERT instead of an insert-then-UPDATE pair.

## [0.17.0] - 2026-12-22

### Added

- Multi-branch operations (migration 15): a `branches` table seeded
  with a `MAIN` branch that every pre-existing room, staff member,
  kennel, stock batch and stock count is backfilled onto, so existing
  databases and branch-less commands keep working. `branch
  add/list/show/deactivate/activate/summary` manage sites; room and
  kennel names and medicine lots are unique per branch; staff have a
  home branch and appointments refuse a room outside it. Dispensing is
  branch-scoped (explicit `--branch`, else the visit's branch, else
  `MAIN`), `medicine transfer` moves stock between branches FEFO with
  both movement sides in one transaction, stock counts run per branch,
  and branches round-trip through export/import, snapshot and health
  counts. Owners and animals stay network-wide.

### Fixed

- `apply_movement` on a nonexistent batch raises a typed `not_found`
  error instead of an uncaught `TypeError`.
- Backup validation derives expected tables by replaying migration
  renames and drops, so table rebuilds do not leave temporary names a
  backup would be held to.

## [0.16.1] - 2026-12-22

### Changed

- Split the 513-line `migrations.py` at an era seam: versions 1-6 in
  `migrations_early.py`, 7 onwards in `migrations_late.py`, assembled
  by `migrations.py` with identical SQL and order, so existing
  databases upgrade exactly as before (pinned by fresh-database and
  upgrade-from-early-era tests).
- One shared `require_choice` guard in `validation.py` now backs every
  "must be one of" choice check across the domain modules (including
  clinical's former private helper), preserving the exact error
  messages, codes and exit statuses; duplication ceilings ratcheted
  down to the measured level.

### Fixed

- Typed `tmp_path`/`capsys` properly in the lab and reminders CLI flow
  tests instead of `object` with `type: ignore` comments.

## [0.16.0] - 2026-12-22

### Added

- Reminder outbox (migration 14): `reminder generate` collects booked
  appointments, due care plans, unpaid invoices and recent abnormal
  lab results into pending reminders with dedupe keys, so regenerating
  never duplicates; an external sender delivers them and
  `mark-sent`/`mark-failed` records the outcome, failures retryable.

### Fixed

- Removed a duplicated `cli_lab` entry in the CLI dispatch tuple and
  a repeated staff-creation argv block across CLI tests (shared
  `STAFF_ADD` fixture constant), bringing the duplication gate back
  under its ceilings.

## [0.15.0] - 2026-12-22

### Added

- Laboratory orders and results (migration 13): ordered/collected/
  resulted workflow, urgent-first listing, numeric results flagged
  low/high against their reference range by derivation, and an
  abnormal-results list with owner contact.

### Fixed

- `restore` now honours strict-mode authorisation against the
  existing database instead of bypassing it; the active-price check
  lives in one place; the duplication gate measures code blocks
  excluding import declarations and its ceilings were ratcheted to the
  new measured level (26.3%, 58 blocks).


## [0.14.0] - 2026-12-22

### Added

- Docs-examples test executing every `pawkeeper` command in the README
  in order, plus a command-reference completeness check; seeded
  property/fuzz tests over money, date, instant and email parsers and
  CLI garbage input; duplication measurement (`tools/duplication.py`)
  gated in CI at the measured level.
- Coverage floor raised to the measured level (86%).

### Fixed

- README examples that did not actually run (visit before check-in,
  invoice from a visit with no completed priced treatment, import
  duplicating owners, boarding an animal with no recorded weight).
- A visit or appointment can be invoiced only once (migration 12);
  permission-denied message renders the command name correctly.


## [0.13.0] - 2026-12-22

### Added

- Registered actors with roles and opt-in strict-actor mode
  (migration 11): in strict mode the CLI refuses mutations from
  unregistered or inactive actors and enforces a role matrix for
  sensitive commands. Documented honestly as CLI authorisation, not
  authentication.

### Fixed

- A credit note on a paid invoice leaves the invoice `paid` with a
  refundable excess instead of `partially_paid` with a negative
  balance; invoices carrying credit notes cannot be voided; importing
  staff and price items preserves their `active` flag instead of
  silently reactivating them.


## [0.12.0] - 2026-12-22

### Added

- Physical stock counts (migration 10): snapshot expected quantities,
  record counted quantities per batch, and complete by applying one
  audited `adjust` movement per variance in a single transaction.
  Incomplete counts refuse to complete; controlled variances need a
  witness.
- `audit list` reads the audit trail back with actor, entity, action
  and time-window filters.

### Fixed

- Commands other than `init`/`health`/`restore` refuse a database path
  that does not exist instead of silently creating an empty clinic.
- Invoice status derivation lives in one place; the CLI renderer no
  longer special-cases one payload shape.


## [0.11.0] - 2026-12-22

### Added

- Credit notes and refunds (migration 9): credits reduce an issued
  invoice's balance without deleting history and cannot exceed the
  creditable total; refunds are only possible against a refundable
  excess, so they never reopen a balance still owed. Revenue reporting
  now shows refunded and net amounts.
- Boarding billing: `invoice from-boarding` drafts a per-night invoice
  for a stay, exactly once per stay. Invoice draft builders moved to
  their own module.

### Fixed

- Backups are created `0600` before any data is copied into them; the
  veterinarian capability check and UTC-midnight construction each
  live in one place.


## [0.10.0] - 2026-12-22

### Added

- Recurring care plans (migration 8) for vaccination boosters,
  treatments and checkups: fixed interval grid from the start date,
  due list with owner contact, pause/resume/cancel, and completion
  that advances from the scheduled date without drift while counting
  skipped occurrences. Completing a vaccination plan with an
  administrator records the dose in the same transaction.

### Fixed

- Verified 0.9.0 review findings: boarding date arguments validated
  as dates, payment conflict message no longer names a missing
  reference, exports are created `0600` from the first byte, existing
  database files are tightened to `0600`, backup paths are URI-escaped,
  and `uv.lock` records the current release version.


## [0.9.0] - 2026-12-22

### Added

- Appointment rescheduling for booked appointments, conflict-checked
  against veterinarian, room and animal excluding the appointment
  itself.
- Appointment waitlist (migration 7): entries carry an acceptable
  window, duration and optional veterinarian/room preferences;
  promotion books atomically through the normal conflict rules and a
  conflicting slot leaves the entry waiting. Entries can be cancelled
  or expired once their window passes.

### Fixed

- Stock movements refuse to run outside a transaction, where their
  read-then-write balance update could lose a concurrent update.
- Date arguments in appointment listing/summary are validated as dates
  before an instant is built from them.


## [0.8.1] - 2026-12-22

### Fixed

- Invoice money totals now derive
  once in the `invoice_totals` view (migration 6) instead of three
  copies of the tax expression; payments and stock movements split out
  of billing/inventory at real seams; the medicine stock aggregate is
  defined once; dead `split_cents` deleted with its tests; payment ids
  are recorded in the audit detail instead of discarded; reporting
  totals aggregate in SQL; backup validation now requires every table
  the backup's schema version created; migration splitting respects
  semicolons inside literals; a second writer gets a typed
  `storage_error` instead of a raw SQLite traceback; registry and
  appointment CLI moved out of `cli.py`.


## [0.8.0] - 2026-12-22

### Added

- Reporting: revenue by method and day, outstanding balances per
  owner, veterinarian/room utilisation and kennel animal-nights,
  clinical counts with top diagnoses, overdue/due-soon vaccinations,
  and a one-day operations summary. Periods are validated and capped
  at 366 days; aggregation is set-based SQL.
- Coverage floor raised to the measured level (85%).

## [0.7.0] - 2026-12-22

### Added

- Export any entity to CSV or JSON, or a full JSON snapshot of every
  table; files are written `0600`.
- Import owners, animals, staff, rooms, price items, medicines and
  kennels from CSV or JSON with a savepoint per row: bad rows report
  typed errors, good rows commit, and a partial import exits 1.
- `backup` via SQLite's online backup API and `restore` that
  validates integrity, schema and tables before replacing the file.

## [0.6.0] - 2026-12-22

### Added

- Medicine inventory: SKUs with reorder levels, batches with lot and
  expiry, FEFO dispensing that refuses expired or insufficient stock,
  waste/return/adjust movements with reasons, expiring-batch and
  low-stock lists. Stock changes only through movement rows.
- Controlled medicines require a witness distinct from the actor on
  every movement; `medicine register` prints the controlled register
  with running balances.
- Schema migration 5.

## [0.5.0] - 2026-12-22

### Added

- Boarding: kennels with capacity, weight limits and isolation, and
  stays with a reserved/checked-in/checked-out/cancelled machine.
  Overlapping stays refuse on capacity, species mixing, weight and
  the same animal boarding twice; occupancy is reported per kennel.
- Schema migration 4.

## [0.4.0] - 2026-12-22

### Added

- Billing: a coded price list, invoices drafted manually or from a
  visit's completed treatments, discount and tax in basis points,
  payments with unique references, and balances derived in SQL from
  lines and payments in integer cents.
- Segregation of duties: an invoice's creator cannot issue it and its
  issuer cannot record its payments.
- Schema migration 3.

## [0.3.0] - 2026-12-22

### Added

- Clinical records: visits (optionally tied to a checked-in appointment),
  diagnoses with severity and status, treatments with a planned/done/
  cancelled machine, and a full visit record view. Closing a visit
  refuses while treatments are still planned.
- Vaccinations with booster intervals and due dates; the due list uses
  only the latest dose per animal and vaccine.
- Schema migration 2; migrations now live in their own module.

## [0.2.0] - 2026-12-22

### Added

- Structured logging (`--log-level`, `--log-format text|json`,
  `--log-file`, or the matching `PAWKEEPER_LOG_*` variables) on stderr, so
  stdout stays parseable.
- `health` command: SQLite integrity and foreign-key checks, schema
  version and table counts; exit 1 when degraded.
- Configuration from the environment (`PAWKEEPER_DB`, `PAWKEEPER_ACTOR`),
  documented in `.env.example`; flags override variables.
- Dockerfile (non-root, healthcheck, `/data` volume), Dependabot capped
  at the December 2024 freeze, and a tag-driven release workflow that
  verifies the tag, re-runs the gate, smoke-tests the container and
  publishes via OIDC trusted publishing.

## [0.1.0] - 2026-12-22

### Added

- Owner, animal, staff and room registry with validation and audit log.
- Appointment booking with veterinarian/room/animal conflict detection,
  a checked status machine, daily listing and per-veterinarian summary.
- Typed errors with stable codes and a 0/1/2 exit-status contract.
- Exact money parsing in integer USD cents.
- SQLite storage with append-only migrations, `0600` database files and
  one transaction boundary per multi-row write.
