# Architecture

Pawkeeper is a single-process CLI over one SQLite database. There is no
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
3. **Domain** - `branches.py` (practice sites, deactivation guards,
   per-branch summary), `registry.py` (owners, animals, staff, rooms),
   `scheduling.py` (appointments, conflict detection, the status
   machine), `rota.py` / `rota_shifts.py` / `rota_swaps.py` /
   `rota_report.py` (weekly shift plans per branch, working-time
   rules, opt-in booking enforcement, approved swaps, coverage and
   hours), `payroll.py` / `payroll_entries.py` /
   `payroll_lifecycle.py` / `payroll_report.py` (timesheet periods
   generated from published rotas, effective-dated pay rates,
   approval segregation, overtime flags and exact gross export),
   `procurement_queries.py` (purchase-order reads and SQL totals), `clinical.py` (visits, diagnoses, treatments) and
   `vaccinations.py` (doses and booster due dates), `prices.py` and
   `billing.py` / `payments.py` (price list, invoices, payments,
   segregation of duties; totals and the issued-family status
   derived in the `invoice_totals` view, never stored - the stored
   column is only the draft/issued/void gate), `credit_control.py` /
   `debt_reporting.py` / `debt_chases.py` / `payment_plans.py`
   (client credit limits and holds, aged-debt buckets per client and
   branch derived from invoice balances, staged debt chases, and
   payment plans whose instalments sum to the debt snapshot with
   default derived from overdue instalments) and `boarding.py`
   (kennels, stays, capacity/species/weight conflict rules),
   `hospital.py` / `hospital_lifecycle.py` /
   `hospital_observations.py` / `hospital_fluids.py` /
   `hospital_reporting.py` (ward cages, admissions, observation
   charts, fluid orders, discharge, census), `fluid_therapy.py` /
   `treatment_tasks.py` (weight-based fluid plans, charted
   administrations, balance, treatment sheets, ward workload), `breeding.py` /
   `breeding_pregnancy.py` / `breeding_litters.py` /
   `breeding_reporting.py` (heat cycles, matings, pregnancy
   checks, litters, neonates, summary), `behaviour.py` /
   `behaviour_training.py` / `behaviour_progress.py` /
   `behaviour_incidents.py` (dimension assessments and trend,
   training plans and sessions, progress slope, incidents and the
   open-severe-incident booking guard boarding and service
   bookings share), `home_visits.py` / `home_visit_lifecycle.py` /
   `home_visit_reporting.py` (home visits to clients' animals, the
   depart/arrive/complete lifecycle with its outcome record, and
   per-staff/per-branch workload), `imaging.py` / `imaging_reports.py` /
   `imaging_reporting.py` (diagnostic imaging studies - modality,
   body region, sedation and external-referral links, the
   requested/scheduled/performed/reported/closed lifecycle, one
   veterinarian report per study, critical findings communicated
   before closing, measurements, turnaround averages/medians in
   SQL, overdue and summary reporting), `end_of_life.py` /
   `body_care.py` / `condolences.py` /
   `end_of_life_reporting.py` (the euthanasia record as the death
   record - consent before the act, one per animal, deceased derived
   on the animal shape with the shared living-animal booking guard in
   `registry.py` - type-decided body-care lifecycles, append-only
   condolences with a due list, overdue waits and branch/provider
   summaries) and `inventory.py`
   (medicine catalog and branch-scoped totals),
   `stock.py` / `stock_ledger.py` / `stock_transfer.py` (FEFO
   dispensing and movements, ledger queries and the controlled
   register, inter-branch transfers; stock changes only through
   movement rows), `controlled_audit.py` / `controlled_reports.py`
   (register balance proof, witness audit, waste/expiry and
   actor/witness activity patterns, all set-based SQL with typed
   findings), `controlled_cases.py` (discrepancy investigations),
   `controlled_signoffs.py` (two-person reconciliation sign-offs and
   the closed-period movement guard at the `apply_movement` choke
   point) and `controlled_export.py` (SHA-256 hash-chained register
   export and offline verification), `surgery_procedures.py` (procedure catalogue),
   `surgery.py` / `surgery_lifecycle.py` (cases, checklist, lifecycle,
   discharge), `anaesthesia.py` (protocol drugs, exact Decimal doses,
   controlled dispensing), `surgery_observations.py` (vitals,
   complications), `resource_conflicts.py` (the shared appointment/
   surgery/tele-consult/home-visit occupancy rule), `telemedicine.py` /
   `telemedicine_lifecycle.py` / `telemedicine_records.py` (tele
   consults, the append-only consent gate and the note timeline), `insurance.py` (insurers, policies,
   exclusions),
   `claims.py` / `claim_eligibility.py` / `claim_lifecycle.py` /
   `claim_payouts.py` (claims from invoice lines, exact eligible
   arithmetic, document-gated lifecycle, payout reconciliation and
   insurer reports), `equipment.py` / `equipment_status.py` /
   `equipment_schedules.py` / `equipment_records.py` /
   `equipment_faults.py` / `equipment_temperature.py` /
   `equipment_reporting.py` / `equipment_summaries.py` (the asset
   register, recurring maintenance schedules with derived due
   dates, performed acts whose result moves the asset in and out
   of service, fault reports, cold-chain temperature logs judged
   against a snapshotted storage range, due/warranty lists and
   zero-row branch/category summaries), `quality_types.py` plus
   `quality_checks_registry.py` /
   `quality_checks_clinical.py` / `quality_checks_care.py` /
   `quality_checks_finance.py` / `quality_checks_stock.py` /
   `quality_checks_operations.py` / `quality_checks_equipment.py` /
   `quality_checks_workforce.py` / `quality_checks_health_plans.py` /
   `quality_checks_complaints.py` / `quality_checks_travel.py`
   (the declarative data-quality
   registry: one set-based SQL check per spec, probes only where a
   proof already exists elsewhere), `quality.py` (the runner:
   typed findings, severity/code summary, branch/severity/check
   filters) and `quality_repairs.py` (three safe repairs, dry-run
   by default, audited per row on `--apply`), `staff_registration.py` /
   `staff_registration_reporting.py` / `cpd.py` (professional
   registration standing with renewal reporting, CPD records,
   role/year targets and shortfall summaries; standing is flagged
   by quality checks, not enforced at the clinical boundary,
   because the actor name is attribution, not identity),
   `complaints.py` / `complaint_lifecycle.py` /
   `complaint_reporting.py` / `feedback.py` / `incidents.py` /
   `incident_reporting.py` (client complaints with derived
   acknowledgement/response SLAs and a closed-immutable
   lifecycle, repeat-client flagging, feedback surveys with
   SQL-derived rating averages and NPS, and clinical incidents
   graded by harm with independent review for severe harm and
   owned corrective actions),
   `travel_rules.py` / `travel.py` / `travel_lifecycle.py` /
   `travel_reporting.py` (operator-recorded destination entry
   rules, certificate drafts snapshotting microchip and rabies
   dose, readiness naming every unmet requirement, veterinarian
   issue under a unique number, derived expiry and zero-row
   branch/destination summaries),
   `health_plans.py` / `health_plan_enrolments.py` /
   `health_plan_payments.py` / `health_plan_entitlements.py` /
   `health_plan_reporting.py` (subscription wellness plans:
   branch or network-wide products, one open enrolment per animal
   with its monthly schedule generated whole at enrolment,
   counted entitlements per term year, derived completed/payment
   statuses and paid-versus-value-used settlement variance;
   month arithmetic shared with insurance policy years lives in
   `calendar_dates.py`),
   `transfer.py` / `transfer_queries.py` /
   `transfer_queries_clinical.py` / `transfer_files.py` /
   `transfer_import.py` (CSV/JSON
   export and import with per-row savepoints), `backup.py` (validated
   backup/restore) and `reporting.py` (set-based SQL aggregation over
   validated periods). Domain functions validate, write inside one
   transaction, audit the mutation and return plain dicts - typed
   result dicts in the registry, scheduling, clinical, billing,
   boarding, grooming/daycare, nutrition, dental, chronic-care,
   preventive-wellness, inpatient-hospitalisation, reproduction,
   behaviour, home-visit, end-of-life, surgery, insurance, branch,
   inventory/stock, laboratory, diagnostic-imaging,
   emergency-triage/critical-care, pharmacy-dispensing and
   treatment-estimate/client-consent, equipment-maintenance, staff-registration/CPD, pet-health-plan,
   complaint/feedback/incident, travel-certification and
   reminder/audit domains
   (see Typing below). Schema
   lives in `migrations.py`, assembled from era modules
   (`migrations_early.py` 1-6, `migrations_late.py` 7-14,
   `migrations_network.py` 15-16, `migrations_insurance.py` 17,
   `migrations_surgery.py` 18, `migrations_controlled.py` 19,
   `migrations_services.py` 20-23, `migrations_communications.py` 24,
   `migrations_procurement.py` 25, `migrations_payroll.py` 26, `migrations_dental.py` 27,
   `migrations_chronic.py` 28, `migrations_wellness.py` 29,
   `migrations_hospital.py` 30, `migrations_breeding.py` 31,
   `migrations_behaviour.py` 32, `migrations_home_visits.py` 33, `migrations_end_of_life.py` 34-35,
   `migrations_imaging.py` 36, `migrations_triage.py` 37,
   `migrations_pharmacy.py` 38, `migrations_estimates.py` 39,
   `migrations_equipment.py` 40,
   `migrations_cpd.py` 41, `migrations_health_plans.py` 42,
   `migrations_complaints.py` 43, `migrations_travel.py` 44,
   `migrations_fluid_therapy.py` 45,
   `migrations_credit.py` 46);
   shared
   helpers live in
   `common.py` (the `mutation` context manager every write opens
   with - actor validated, then the transaction - the created-row
   insert and the filtered list shape), `common_guards.py` (status
   transitions, consent moves and cross-record guards) and
   `common_summaries.py` (branch/dimension zero-row summaries,
   overdue lists and metric trends); the strict-actor command
   classification lives in `permissions_mutations.py` /
   `permissions_reads.py`, and CLI surfaces per area in `cli_*.py`
   modules.
4. **CLI** - `cli.py` parses, calls, formats. It contains no domain rules
   and no derivations; `--json` and text rendering share one payload.
   Configuration (database path, actor, logging) is read from flags or
   the environment in the CLI layer only and injected downwards.
5. **Operations** - `observability.py` (structured JSON/text logging to
   stderr) and `health.py` (integrity, foreign-key and schema checks
   behind the `health` command and the container healthcheck,
   carrying data-quality counts without letting stale data degrade
   the health verdict).

## Typing

`results.py` declares the registry, scheduling and clinical result
shapes (`Owner`, `Animal`, `StaffMember`, `Room`, `Appointment`,
`WaitlistEntry`, `Visit`, `Diagnosis`, `Treatment`, `Vaccination`,
`CarePlan` and their composite records), `results_finance.py` the
billing shapes (`PriceItem`, `Invoice`, `InvoiceLine`, `Payment`,
`CreditNote`, `Refund` and the composite `InvoiceDetail`),
`results_services.py` the boarding and grooming/daycare shapes
(`Kennel`, `BoardingStay`, `ServiceArea`, `ServicePackage`,
`PackagePurchase`, `ServiceBooking`, `ServiceOccupancy`) and
`results_nutrition.py` the nutrition shapes (`NutritionPlan`,
`WeightEntry`, `PlanReview`, `PlanProgress` and their composites)
`results_dental.py` the dental shapes (`DentalChart`,
`ToothFinding`, `DentalTreatment`, `DentalSummary` and their
composites), `results_chronic.py` the chronic-care shapes
(`ChronicCondition`, `MonitoringReading`, `MedicationSchedule`,
`AdherenceReport`, `FlareEpisode`, `ChronicSummary` and their
composites) and `results_wellness.py` the preventive-wellness
shapes (`ScreeningProtocol`, `ProtocolItem`, `WellnessEnrolment`,
`WellnessCheck`, `ParasiteTreatment`, `ComplianceRow` and their
composites) `results_hospital.py` the inpatient shapes
(`WardCage`, `Admission`, `ObservationChart`, `FluidOrder`,
`DischargeSummary`, `CensusRow` and their composites),
`results_credit.py` the credit-control shapes (`CreditAccount`,
`AgedDebt`, `BranchDebt`, `DebtChase`, `PaymentPlan`,
`PaymentPlanInstalment`), `results_fluid.py` the fluid-therapy
shapes (`FluidPlan`,
`FluidAdministration`, `TreatmentTask`, `FluidBalance`,
`WardWorkload`) and
`results_breeding.py` the reproduction shapes (`HeatCycle`,
`Mating`, `PregnancyCheck`, `Litter`, `Neonate`,
`BreedingSummary` and their composites) and
`results_behaviour.py` the behaviour shapes
(`BehaviourAssessment`, `BehaviourTrend`, `TrainingPlan`,
`TrainingSession`, `TrainingProgress`, `BehaviourIncident` and
their composites), `results_home_visits.py` the home visit shapes
(`HomeVisit`, `OverdueFollowUp`, `StaffWorkload`, `BranchWorkload`),
`results_end_of_life.py` the end-of-life shapes (`DeathRecord`,
`EuthanasiaRecord`, `BodyCareArrangement`, `Condolence`,
`CondolenceDue`, `OverdueBodyCare`, `FutureBooking` and the
branch/provider/manner summaries), `results_inventory.py` the
inventory shapes (`Medicine`, `MedicineBatch`, `StockMovement`,
`StockCount` and their composites), `results_lab.py` the
laboratory shapes (`LabOrder`, `LabResult`, `AbnormalResult`),
`results_imaging.py` the imaging shapes (`ImagingStudy`,
`ImagingReport`, `ImagingMeasurement`, the overdue/critical lists,
turnaround and the modality/branch summaries),
`results_triage.py` the triage and critical-care shapes
(`TriageAssessment`, `MonitoringChart`, `MonitoringObservation`,
the overdue lists, trend and summaries), `results_pharmacy.py` the
pharmacy shapes (`Prescription`, `DispensingEvent`, `RefillRequest`,
the refill-due list, label and summaries), `results_estimates.py`
the estimate shapes (`Estimate`, `EstimateLine`, `EstimateConsent`,
the expiring list, variance, acceptance summaries and printable
document), `results_cpd.py` the registration/CPD shapes
(`StaffRegistration`, `CpdRecord`, `CpdRequirement`, the overdue/
expiring lists and the staff/category summaries),
`results_health_plans.py` the health-plan shapes (`HealthPlan`,
`PlanEnrolment`, `PlanPayment`, `EntitlementUsage`, the arrears/
renewal lists, entitlement balances and the plan/branch/revenue
summaries), `results_complaints.py` the complaint, feedback and
incident shapes (`Complaint` with its repeat-client flag,
`FeedbackSurvey`, `IncidentReport`, `IncidentAction`, the SLA
ageing lists and the branch/category/source/harm summaries),
`results_travel.py` the destination-rule, certificate, readiness
and summary shapes (expiry derived in the converter),
`results_equipment.py` the equipment shapes
(`EquipmentAsset`, `MaintenanceSchedule`, `MaintenanceRecord`,
`FaultReport`, `TemperatureLog`, the due/warranty lists and the
branch/category summaries), `results_procurement.py` the supplier
shape (`Supplier`), `results_operations.py` the reminder
and audit shapes (`Reminder`, `ReminderGeneration`, `AuditEntry`),
`results_communications.py` the communications shapes
(`OwnerPreferences`, `CommunicationConsent`, `ContactDecision`),
`results_telemedicine.py` the telemedicine shapes (`TeleConsult`,
`TeleConsent`, `TeleNote`), `results_referrals.py` the referral
shapes (`Referral`, `ReferralDocument`, `ReferralNote`, the awaiting
list) and `results_surgery.py` the surgery shapes (`SurgeryProcedure`,
`SurgeryCase` with its derived checklist shape)
`results_insurance.py` the insurance shapes (`Insurer`,
`Policy`, `PolicyExclusion`, `PolicyDetail` and their composites)
and `results_branches.py` the branch shapes (`Branch`,
`BranchSummaryRow`, `BranchSummary`),
all as `TypedDict`s whose keys mirror the SELECT column lists one
for one plus the derived keys the domain presents beside them (the
formatted money twins, `sessions_remaining`, `days_overdue`,
`in_target`):
nullable columns are `| None`, 0/1 columns presented as booleans
are `bool`, and status fields stay `str` because schema CHECK
constraints and the domain choice guards enforce their values.
Runtime payloads are unchanged plain dicts, so CLI text and
`--json` output are identical. Row conversion happens once, in
the `*_from_row` converters in those modules - built by
`common.row_converter` for each shape, naming any 0/1 columns to
present as booleans, with hand-written converters only where a
shape derives extra keys - driven by `common.fetch_result` /
`fetch_results`. That factory holds the one cast, since the SELECT
list is the contract the shape describes, and mypy strict passes
with no other `Any` escapes in those domains. The CLI renderer accepts
any `Mapping`. Tests pin each result's exact key set against its
declared shape, so a SELECT list and its type cannot drift apart
silently. Other domains still return `dict[str, Any]` and can
adopt the same pattern incrementally.

## Data and egress

All data stays in the local database file unless an operator exports
it: entity CSV/JSON, snapshots, the FHIR-inspired animal bundle
(`bundle_*.py`) and HL7-style messages (`hl7.py`) are explicit,
`0600` file egress with strict, fail-closed validation on the way
back in (see `docs/interoperability.md` for the non-certification
scope). Pawkeeper makes no network calls,
sends no telemetry and reads no secrets from the environment. The audit
log records the `--actor` supplied on each mutation; that is attribution
for local accountability, not authentication (see `SECURITY.md`).

## Invariants

- Money is integer cents; fractional cents are refused at parse time.
- Appointments overlap half-open on veterinarian, room and animal;
  cancelled and no-show appointments free their slot, completed ones do
  not. Surgery cases occupy surgeon, anaesthetist, theatre and animal
  under the same shared conflict check; cancelled/postponed cases free
  their slot, discharged ones do not. Anaesthesia requires a complete
  pre-op checklist, doses are exact Decimal from a recorded weight,
  and administering a drug dispenses FEFO stock (witnessed when
  controlled) in the same transaction.
- Check-then-write rules re-read state inside `BEGIN IMMEDIATE`, so two
  concurrent bookings cannot both pass the conflict check.
- Migrations are append-only and applied atomically; a database newer
  than the build is refused rather than guessed at. A table rebuild
  (migration 15) runs with foreign keys off and legacy rename
  semantics, and must pass `foreign_key_check` before it commits.
- Branches: rooms, kennels, stock batches and stock counts belong to
  one branch and staff have a home branch, all backfilled to the
  seeded `MAIN` branch by migration 15; owners and animals are
  network-wide. An appointment's branch is its room's and a stay's is
  its kennel's, derived rather than stored, and a room must be at the
  veterinarian's home branch unless that branch enforces its rota.
- Rotas: a week is one branch's ISO-week plan; publishing locks its
  shifts (cancel with a reason, or complete after the end). Shifts may
  sit away from the home branch, but the role on shift equals the
  registered role. Overlap, 11-hour rest, 16-hour shifts and the
  48-hour week are refusals checked inside the write transaction.
  Enforcement is per branch and off by default (migration 16); when on,
  booking, rescheduling and waitlist promotion need a published shift
  covering the appointment, and swaps re-validate cover and
  working-time rules at manager approval. Dispensing is branch-scoped (explicit
  branch, else the visit's, else `MAIN`) and inter-branch transfers
  write both movement sides in one transaction.
- Insurance: a claim's eligible amount is floored integer-cent
  arithmetic (exclusions, deductible remaining, excess, coverage,
  co-pay, annual-limit remaining in the incident's policy year),
  allocated to lines by largest remainder; submission freezes it
  behind a document checklist, and payouts reconcile as `insurance`
  payments against the claim's invoices. Authorisation classification
  is fail-closed: every (command, action) pair is explicitly a read,
  any-registered-actor, or role-restricted, and an unclassified pair
  is refused. CLI dispatch is an explicit command-to-module map.
- Home visits: a visit occupies its assigned staff member and animal
  under the same shared conflict rule; the client and address are
  snapshotted at scheduling, completion writes the outcome row in
  the same transaction, and a follow-up date exists exactly when
  follow-up is required. Future home visits block branch
  deactivation like other open work.
- Telemedicine: a tele consult occupies its veterinarian and animal
  under the same shared conflict rule as appointments and surgery.
  Consent is append-only, latest row per type current, and only the
  animal's owner can give it; the start gate is granted treatment
  consent plus recording consent when recording was booked. Consent
  withdrawn mid-consult flags wrap-up - plain notes only, no new
  advice - until it is granted again.
- Referrals: exactly one destination (another branch or an external
  specialist), never the origin; the receiver is based at the
  destination. Urgency sets the response window the expire sweep
  enforces on sent referrals, urgent and emergency sends need an
  attached document, the sender cannot answer an internal referral,
  and scheduling links one booked appointment for the animal after
  the send. Open referrals block branch deactivation either way.
- Client communications: preferences default when unstated (flagged
  `is_default`), consent is append-only with the latest row per
  purpose current, and one `can_contact` decision gates every
  outbound message - marketing strict (opt-in plus granted consent),
  transactional allowed unless declined/revoked, preferred channel
  `none` blocking all but billing, quiet hours deferring via
  `scheduled_after` rather than blocking. The log records delivery
  states; it does not send.
- Procurement: suppliers carry a lead time, medicines a preferred
  supplier, and purchase orders move draft -> submitted -> approved
  -> partially_received -> received under approval segregation
  (approver differs from creator and submitter). Receipt lands in
  batches through the one movement ledger, over-receipt refuses
  whole, and the reorder report suggests topping up to twice the
  reorder level net of open orders; generating a draft from it
  cannot duplicate because the draft counts as on-order. Open
  orders block supplier and branch deactivation.
- Payroll hours: a timesheet period per branch never overlaps another
  at that branch; generation pays published and completed shifts only,
  clipped to the window, reconciling idempotently around manual
  entries under a 1440-minute day. Overtime is derived (past 8h/day
  or 40h/week, larger figure, no premium), gross is exact cents at
  the rate in force per work date rounded half-up per person, a
  missing rate makes the report partial and export refuse, and
  locking follows export so the file matches a frozen record.
- Imaging: a study's status/stamp correspondence is checked in the
  schema as well as the domain; a critical report cannot close
  uncommunicated, and turnaround medians are window-function SQL,
  never a Python sort over loaded rows. Invoice status derives in
  `invoice_totals` from balance and net payments; no writer
  maintains a stored copy of the issued-family derivation.
- Equipment: a serial number identifies one physical unit
  network-wide; an asset's room is at its own branch. One active
  schedule per asset and task, its next due date derived in the
  `maintenance_schedule_due` view from last-done, interval and the
  latest record's override. A failed record or a critical fault
  takes an asset out of service; only a passing record returns it
  (a conditional act moves it neither way, and resolving a fault
  alone does not return it). Retiring refuses with open faults,
  closes schedules, and a retired asset takes no new work.
  Temperature logs snapshot the storage range they are judged
  against. In-service assets block branch deactivation.
- Invalid input raises a typed error. Partial answers are reported as
  partial, never dressed as success.
