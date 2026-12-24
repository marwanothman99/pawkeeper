# Command reference

Global flags come before the command:

```text
pawkeeper [--db PATH] [--json] [--actor NAME]
       [--log-level LEVEL] [--log-format text|json] [--log-file PATH]
       <command> ...
pawkeeper --version
```

- `--db PATH` - database file (default `pawkeeper.db`); created `0600`.
- `--json` - machine-readable output, including errors on stderr.
- `--actor NAME` - required for every mutation; written to the audit log
  (or `$PAWKEEPER_ACTOR`). `--db` likewise falls back to `$PAWKEEPER_DB`.
- `--log-level`, `--log-format`, `--log-file` - structured logging to
  stderr or a file (or `$PAWKEEPER_LOG_LEVEL` / `$PAWKEEPER_LOG_FORMAT` /
  `$PAWKEEPER_LOG_FILE`). Logs never contain client data.

Exit codes: `0` answered, `1` negative/partial answer, `2` unusable
input or environment.

## init

```text
pawkeeper init
```

Creates or migrates the database and reports the schema version.
Every other command (except `health` and `restore`) refuses a database
path that does not exist, so a typo cannot silently start a new clinic.

## health

```text
pawkeeper health
```

Runs SQLite integrity and foreign-key checks, compares the schema
version with this build, and reports table counts. Exit 0 when `ok`,
exit 1 when `degraded`.

## owner

```text
pawkeeper owner add --name NAME --email EMAIL [--phone PHONE] [--address TEXT]
pawkeeper owner list [--search TEXT] [--limit N]
```

Emails are unique and stored lower-case. `--search` matches name or email
literally; LIKE wildcards in the search text have no special meaning.

## animal

```text
pawkeeper animal add --owner-id ID --name NAME --species SPECIES
                  [--breed TEXT] [--sex female|male|unknown] [--neutered]
                  [--birth-date YYYY-MM-DD] [--microchip TEXT]
                  [--weight-grams N]
pawkeeper animal list [--owner-id ID] [--limit N]
```

The owner must exist. Microchip numbers are unique when present. Birth
dates must not be in the future; weight must be positive.

## branch

```text
pawkeeper branch add --code CODE --name NAME [--address TEXT]
                  [--timezone IANA-NAME]
pawkeeper branch list [--status active|inactive]
pawkeeper branch show CODE
pawkeeper branch deactivate CODE
pawkeeper branch activate CODE
pawkeeper branch summary [--from YYYY-MM-DD --to YYYY-MM-DD]
```

Codes are unique and normalise to upper case. Migration seeds one
`MAIN` branch; commands that name no branch mean `MAIN`. Rooms,
kennels, stock batches and stock counts belong to a branch and staff
have a home branch; owners and animals are network-wide. Deactivation
refuses while the branch has future appointments, active boarding
stays or an open stock count, and `MAIN` cannot be deactivated.
Creating rooms, staff, kennels or stock at an inactive branch, booking
or boarding there, and transferring stock to or from it all refuse.
`show` and `list` include `rota_enforced` (see `rota`). Summary counts rooms, staff and kennels, plus appointments, boarding
stays, stock units and revenue per branch over the period (all time
without one); revenue on invoices tied to no appointment, stay or
visit is reported as unattributed. The timezone is recorded for
display and planning; instants are stored and compared in UTC.

## staff

```text
pawkeeper staff add --name NAME --role veterinarian|nurse|receptionist
                 --email EMAIL [--branch CODE]
pawkeeper staff list [--role ROLE] [--branch CODE]
```

`--branch` is the staff member's home branch (default `MAIN`).

## room

```text
pawkeeper room add --name NAME --kind consult|surgery|imaging|isolation
                [--branch CODE]
pawkeeper room list [--branch CODE]
```

Room names are unique per branch, not globally.

## appointment

```text
pawkeeper appointment book --animal-id ID --veterinarian-id ID --room-id ID
                        --starts-at ISO8601 --reason TEXT
                        [--duration-minutes N]
pawkeeper appointment list [--status STATUS] [--veterinarian-id ID]
                        [--date YYYY-MM-DD] [--branch CODE] [--limit N]
pawkeeper appointment check-in ID
pawkeeper appointment complete ID
pawkeeper appointment cancel ID
pawkeeper appointment no-show ID
pawkeeper appointment summary --date YYYY-MM-DD
pawkeeper appointment reschedule ID --starts-at ISO8601 [--duration-minutes N]
```

Only `booked` appointments can move; rescheduling re-checks conflicts
on the veterinarian, room and animal, excluding the appointment itself.

## waitlist

```text
pawkeeper waitlist add --animal-id ID --earliest-at ISO8601 --latest-at ISO8601
                    --reason TEXT [--duration-minutes N]
                    [--veterinarian-id ID] [--room-id ID]
pawkeeper waitlist list [--status waiting|booked|cancelled|expired] [--limit N]
pawkeeper waitlist cancel ID
pawkeeper waitlist promote ID --starts-at ISO8601
                           [--veterinarian-id ID] [--room-id ID]
pawkeeper waitlist expire --before ISO8601
```

An entry records the window the owner can accept. Promotion books a
real appointment through the normal conflict rules, atomically: the
slot must fit inside the window, and a conflicting slot leaves the
entry waiting. Veterinarian and room fall back to the entry's
preferences and are never guessed.

`--starts-at` must carry a timezone offset (for example
`2026-01-05T10:00:00Z`). Duration defaults to 30 minutes and must be
between 5 minutes and 12 hours. Booking refuses overlaps on the
veterinarian, the room or the animal, and refuses staff who are not
active veterinarians. The room must be at the veterinarian's home
branch, unless that branch enforces its rota: then a published shift
covering the appointment authorises a visiting veterinarian there
(see `rota enforcement`). Either way an appointment's branch is its
room's branch. Status moves `booked -> checked_in -> completed`,
or to `cancelled` / `no_show` from `booked`; anything else is an
`invalid_state` error with exit code 1.

## visit / diagnosis / treatment

```text
pawkeeper visit open --animal-id ID --veterinarian-id ID --started-at ISO8601
                  --complaint TEXT [--appointment-id ID] [--notes TEXT]
                  [--weight-grams N]
pawkeeper visit list [--animal-id ID] [--status open|closed] [--limit N]
pawkeeper visit show ID
pawkeeper visit close ID --ended-at ISO8601 [--notes TEXT]
pawkeeper diagnosis add --visit-id ID --code CODE --description TEXT
                     [--severity mild|moderate|severe|critical]
pawkeeper diagnosis status ID --status active|resolved|ruled_out
pawkeeper treatment add --visit-id ID --kind KIND --description TEXT
                     [--quantity N] [--price-code CODE]
pawkeeper treatment done ID --performed-by STAFF_ID [--performed-at ISO8601]
pawkeeper treatment cancel ID
```

A visit tied to an appointment must match its animal and veterinarian,
and the appointment must be checked in (or completed). One visit per
appointment. Diagnoses and treatments only change while the visit is
open; closing refuses while treatments are planned. Treatment kinds:
`procedure`, `medication`, `surgery`, `imaging`, `laboratory`, `other`.

## vaccination

```text
pawkeeper vaccination record --animal-id ID --vaccine NAME
                          --administered-on YYYY-MM-DD --interval-days N
                          --administered-by STAFF_ID [--batch TEXT]
                          [--visit-id ID]
pawkeeper vaccination due --on-or-before YYYY-MM-DD [--limit N]
```

The due date is the administered date plus the interval. The due list
considers only the latest dose per animal and vaccine, so a booster
removes the animal from the list until its own due date.

## plan

```text
pawkeeper plan add --animal-id ID --kind vaccination|treatment|checkup|other
                --name TEXT --interval-days N --starts-on YYYY-MM-DD
                [--ends-on YYYY-MM-DD] [--price-code CODE] [--notes TEXT]
pawkeeper plan list [--animal-id ID] [--status STATUS] [--limit N]
pawkeeper plan due --on-or-before YYYY-MM-DD [--limit N]
pawkeeper plan complete ID --completed-on YYYY-MM-DD [--visit-id ID]
                        [--administered-by STAFF_ID] [--batch TEXT]
pawkeeper plan pause|resume|cancel ID
pawkeeper plan history ID
```

A recurring care plan repeats on a fixed grid from its start date.
Completing late advances from the scheduled date (no drift) and counts
the occurrences skipped. Completing a vaccination plan with
`--administered-by` records the dose itself in the same transaction.

## lab

```text
pawkeeper lab order --animal-id ID --test-name TEXT --sample-type TEXT
                 --ordered-by STAFF_ID [--visit-id ID]
                 [--priority routine|urgent] [--ordered-at ISO8601]
pawkeeper lab list [--animal-id ID] [--status STATUS] [--priority P] [--limit N]
pawkeeper lab show ID
pawkeeper lab collect ID [--collected-at ISO8601]
pawkeeper lab cancel ID
pawkeeper lab result ID --analyte TEXT --value TEXT --resulted-by STAFF_ID
                     [--numeric-value N] [--unit TEXT]
                     [--reference-low N] [--reference-high N] [--abnormal]
pawkeeper lab abnormal [--limit N]
```

Orders move `ordered -> collected -> resulted`; results cannot be
recorded before collection. Numeric results are flagged low/high
against their reference range by derivation, never by hand, and
`lab abnormal` lists every non-normal result with owner contact.

## imaging

```text
pawkeeper imaging request --animal-id ID --modality MODALITY
                       --body-region REGION --indication TEXT
                       --requested-by STAFF_ID [--branch CODE]
                       [--visit-id ID] [--priority routine|urgent]
                       [--requested-at ISO8601]
                       [--sedation-type none|sedation|general_anaesthesia]
                       [--sedation-notes TEXT] [--external-referral]
                       [--external-provider TEXT] [--fee AMOUNT]
                       [--notes TEXT]
pawkeeper imaging list [--animal-id ID] [--branch CODE]
                    [--modality MODALITY] [--status STATUS]
                    [--priority P] [--limit N]
pawkeeper imaging show ID
pawkeeper imaging schedule ID --scheduled-at ISO8601
pawkeeper imaging perform ID --performed-by STAFF_ID [--performed-at ISO8601]
pawkeeper imaging cancel ID --reason TEXT [--cancelled-at ISO8601]
pawkeeper imaging report ID --reporter-id STAFF_ID --findings TEXT
                      --impression TEXT [--recommendation TEXT]
                      [--critical] [--reported-at ISO8601]
pawkeeper imaging measure ID --label TEXT --value N --unit TEXT
                       --recorded-by STAFF_ID [--recorded-at ISO8601]
pawkeeper imaging communicate ID --communicated-to TEXT
                           [--communicated-at ISO8601]
pawkeeper imaging close ID
pawkeeper imaging unreported-overdue [--as-of YYYY-MM-DD] [--days N]
                                  [--limit N]
pawkeeper imaging critical-uncommunicated [--as-of YYYY-MM-DD] [--limit N]
pawkeeper imaging turnaround [--branch CODE]
                          [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper imaging modality-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper imaging branch-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
```

A study moves `requested -> scheduled -> performed -> reported ->
closed`, or is cancelled with a reason before it is performed; an
urgent study may be performed straight from requested, and
`schedule` reschedules a scheduled study. Modalities are
`radiography`, `ultrasound`, `ct`, `mri` and `endoscopy`; body
regions `abdomen`, `thorax`, `head`, `neck`, `spine`, `pelvis`,
`forelimb`, `hindlimb`, `whole_body` and `other`. The branch
defaults to the requester's home branch; `--visit-id` must name a
visit for the same animal; a new request for a deceased animal
refuses. `--sedation-notes` (the anaesthesia link) is required
exactly when `--sedation-type` is not `none`, and
`--external-provider` exactly when `--external-referral` is given.
No stamp predates the request, the report never predates the
performance, and the communication never predates the report. The
report is one row per study, by an active veterinarian;
measurements (positive value, one label per study) belong to a
performed, unclosed study. A critical report must be communicated
(`communicate` records who was told) before `close` succeeds.
`unreported-overdue` lists performed studies still awaiting a
report more than `--days` (default 2) after performance, with
`days_overdue`; `critical-uncommunicated` lists every critical
report not yet communicated, oldest first. `turnaround` reports
per-modality counts with request-to-performed and
performed-to-reported average and median minutes (null when no
study has reached that step), optionally per branch and period
judged by the request; the summaries count studies by status with
critical, unreported and fee totals, zero rows included. In strict
mode `report` is veterinarian-only and `communicate`
veterinarian-or-nurse (admin aside); the other mutations are open
to any registered actor and the lists/summaries are reads. Open
studies block branch deactivation. Studies, reports and
measurements export for the record only. `document` renders the deterministic
client-facing text - lines, totals, deposit state and the consent
snapshot with its hash - from the stored rows, so the copy a client
consented to reproduces exactly. `pipeline` counts estimates and
their money by effective status (draft, sent, expired, accepted,
declined, superseded - zeroes included), with converted counts and
deposit balances per stage, optionally for one branch.

## triage / critical-care

```text
pawkeeper triage assess --animal-id ID --assessed-by STAFF_ID
                     --presenting-complaint TEXT --category 1-5
                     [--branch CODE] [--assessed-at ISO8601]
                     [--heart-rate N] [--respiratory-rate N]
                     [--temperature-c DECIMAL]
                     [--mucous-membrane pink|pale|cyanotic|icteric|injected|muddy]
                     [--crt-seconds DECIMAL] [--pain-score N]
                     [--mentation bright|quiet|dull|stuporous|comatose]
                     [--disposition admit|treat_and_discharge|refer|
                                    euthanasia_discussed|dead_on_arrival]
                     [--admission-id ID] [--cause TEXT] [--notes TEXT]
pawkeeper triage list [--animal-id ID] [--branch CODE] [--category 1-5]
                   [--disposition DISPOSITION] [--pending-only]
                   [--limit N]
pawkeeper triage show ID
pawkeeper triage disposition ID
                     --disposition admit|treat_and_discharge|refer|
                                   euthanasia_discussed
                     [--disposition-at ISO8601] [--admission-id ID]
pawkeeper triage reassessment-overdue [--as-of ISO8601] [--branch CODE]
                                   [--limit N]
pawkeeper triage summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper critical-care chart-start [--animal-id ID] [--admission-id ID]
                     --started-by STAFF_ID --interval-minutes N
                     [--branch CODE] [--started-at ISO8601]
                     [--notes TEXT]
pawkeeper critical-care chart-list [--animal-id ID] [--admission-id ID]
                     [--branch CODE] [--status active|closed]
                     [--limit N]
pawkeeper critical-care chart-show ID
pawkeeper critical-care chart-close ID --closed-by STAFF_ID
                     --reason TEXT [--closed-at ISO8601]
pawkeeper critical-care observe ID --observer-id STAFF_ID
                     [--observed-at ISO8601] [--heart-rate N]
                     [--respiratory-rate N] [--temperature-c DECIMAL]
                     [--spo2-percent N] [--systolic-bp N]
                     [--diastolic-bp N] [--pain-score N]
                     [--mentation MENTATION] [--notes TEXT]
pawkeeper critical-care observations ID [--limit N]
pawkeeper critical-care trend ID
pawkeeper critical-care overdue [--as-of ISO8601] [--branch CODE]
                     [--limit N]
pawkeeper critical-care summary [--as-of ISO8601]
```

Categories run 1 red (resuscitation) to 5 blue (non-urgent) with
reassessment targets of 15/30/60/120/240 minutes; the branch
defaults to the assessor's home branch. The disposition may stay
pending at assessment and is set once, stamped and final, by
`disposition`; `dead_on_arrival` is recorded only at assessment,
at category 1 with no vitals, and creates or links the
`dead_on_arrival` death record - the one triage a deceased animal
accepts. `--admission-id` belongs to an `admit` disposition and
must name an open admission for the same animal at the same branch,
admitted no earlier than the assessment; `--cause` belongs to a
dead-on-arrival assessment. Derived `red_flags` warn when the
snapshot reads sicker than the category (or a category 1-2 has no
snapshot); they never refuse the assessment.
`reassessment-overdue` lists undispositioned assessments past
their category target at `--as-of` (default now) with
`reassessment_due_at` and `minutes_overdue`; `summary` counts
every category, zeroes included, with pending and disposition
counts and average minutes to disposition over an optional period
judged by the assessment.

A chart needs an animal or an admission (an admission supplies
both animal and branch); the interval is 5-1440 minutes and at most
one chart per admission is active. Observations require an active
chart, an instant inside its window and not in the future, at least
one clinical field, and blood pressure as a pair with systolic
above diastolic; a chart whose admission has left the ward refuses
new observations until closed, and recording a death closes active
charts. `trend` reports first/latest/min/max/average/count per
parameter with `deterioration` (pain up three or more, or heart
rate up at least 30% and 20 bpm, first against latest) and its
reasons; `overdue` lists active charts whose next observation is
past due with `minutes_overdue`; `summary` counts charts and
observations per branch, zeroes included, with the overdue count.
In strict mode `assess`, `disposition`, `chart-start`,
`chart-close` and `observe` are veterinarian-or-nurse (admin
aside); the lists, show, trend and summaries are reads.
Undispositioned triage and active charts block branch
deactivation. Assessments, charts and observations export for the
record only.

## price / invoice

```text
pawkeeper price add --code CODE --name NAME --unit-price DECIMAL
pawkeeper price list [--active-only]
pawkeeper price deactivate CODE
pawkeeper invoice create (--owner-id ID | --visit-id ID | --appointment-id ID)
                      [--discount DECIMAL] [--tax-rate-bps N]
pawkeeper invoice from-visit --visit-id ID [--discount DECIMAL]
                          [--tax-rate-bps N]
pawkeeper invoice add-line ID [--price-code CODE]
                           [--description TEXT --unit-price DECIMAL]
                           [--quantity N]
pawkeeper invoice list [--owner-id ID] [--status STATUS] [--limit N]
pawkeeper invoice show ID
pawkeeper invoice issue ID
pawkeeper invoice void ID --reason TEXT
pawkeeper invoice pay ID --amount DECIMAL --method cash|card|transfer|other
pawkeeper invoice from-boarding --stay-id ID (--price-code CODE | --unit-price DECIMAL)
pawkeeper invoice credit ID --amount DECIMAL --reason TEXT [--reference TEXT]
pawkeeper invoice refund ID --amount DECIMAL --method cash|card|transfer|other
                      [--reference TEXT] [--paid-at ISO8601]
```

Money is integer USD cents; amounts are exact decimals. Tax is charged
on the subtotal minus discount, rounded half up to the cent. Statuses:
`draft -> issued -> partially_paid -> paid`, or `void` while unpaid;
the issued-family status derives from the ledger in the
`invoice_totals` view (the stored column is only the
draft/issued/void gate), so it cannot disagree with the balance.
Segregation of duties: the creator cannot issue or credit, the issuer
cannot take payments or record refunds. Overpayment is refused;
payment, credit and refund references are unique. Credit notes reduce
the balance without deleting history; refunds are only possible
against a refundable excess (payments plus credits beyond the total),
so a refund never reopens a balance still owed. A boarding stay can be
invoiced once, priced per calendar night.

## credit-account / debt / debt-chase / payment-plan

```text
pawkeeper credit-account set --owner-id ID --credit-limit AMOUNT [--terms-days N]
pawkeeper credit-account show --owner-id ID
pawkeeper credit-account list [--status active|on_hold|closed] [--limit N]
pawkeeper credit-account hold --owner-id ID --reason TEXT
pawkeeper credit-account release --owner-id ID
pawkeeper credit-account close --owner-id ID
pawkeeper credit-account over-limit [--limit N]
pawkeeper debt aged --owner-id ID [--as-of YYYY-MM-DD]
pawkeeper debt list [--as-of YYYY-MM-DD] [--limit N]
pawkeeper debt branch-summary [--as-of YYYY-MM-DD] [--branch CODE]
pawkeeper debt-chase record --owner-id ID --channel email|phone|letter|sms|in_person
                         --stage reminder|first_notice|final_notice|referral
                         --outcome TEXT [--chased-at ISO8601]
                         [--next-action-on YYYY-MM-DD] [--override-reason TEXT]
pawkeeper debt-chase list --owner-id ID [--limit N]
pawkeeper debt-chase due [--as-of YYYY-MM-DD] [--limit N]
pawkeeper payment-plan create --owner-id ID --instalments N
                           --frequency weekly|monthly [--started-on YYYY-MM-DD]
pawkeeper payment-plan show PLAN_ID [--as-of YYYY-MM-DD]
pawkeeper payment-plan list [--owner-id ID] [--status STATUS]
                         [--as-of YYYY-MM-DD] [--limit N]
pawkeeper payment-plan instalments PLAN_ID [--as-of YYYY-MM-DD] [--limit N]
pawkeeper payment-plan pay PLAN_ID --sequence N --amount AMOUNT [--paid-on YYYY-MM-DD]
pawkeeper payment-plan cancel PLAN_ID --reason TEXT
```

One credit account per client: `set` creates it or revises the limit
and terms (a closed account is final), `hold` requires the reason,
`release` returns it to active, and `close` refuses while debt or an
open payment plan remains. Debt derives from issued invoice balances
in `invoice_totals`, never stored; `show` and `over-limit` present it
against the limit with the available credit. A hold blocks neither
clinical care nor invoicing; the quality registry flags invoices
issued to held clients instead.

`debt aged` buckets one client's debt by days past terms (current,
1-30, 31-60, 61-90, 90+; thirty terms days when no account exists),
`debt list` every client owing, largest first, and
`debt branch-summary` the same buckets per branch with zero rows -
an invoice belongs to its visit, appointment, boarding or surgery
anchor's branch, unanchored invoices to the main branch.

Chases progress reminder -> first notice -> final notice -> referral:
repeating or stepping back is allowed, skipping ahead refuses, and a
referral without a final notice needs `--override-reason`. Chasing a
client who owes nothing refuses. `due` lists latest chases whose next
action date has arrived while debt remains.

A payment plan snapshots the client's debt and spreads it over 1-60
weekly or monthly instalments from `--started-on` (default today; the
first instalment falls due on it), summing exactly to the snapshot
with the remainder on the last. One open plan per client. `pay`
records a full or partial payment against an instalment; settling the
last completes the plan. `defaulted` derives at read time from an
instalment more than fourteen days overdue and cures when the arrears
are paid; `cancel` needs the reason and refuses a completed or
cancelled plan. In strict mode `set`, `hold`, `release`, `close` and
plan `cancel` need a manager, plan `create` a manager or cashier,
plan `pay` a cashier or manager, chase `record` any registered actor,
and the rest are reads.

## insurer / policy / claim

```text
pawkeeper insurer add --name NAME [--email EMAIL] [--phone PHONE]
pawkeeper insurer list [--include-inactive]
pawkeeper insurer show ID
pawkeeper insurer deactivate ID
pawkeeper policy add --insurer-id ID --animal-id ID --policy-number TEXT
                  --coverage-percent N --annual-limit DECIMAL
                  [--deductible DECIMAL] [--excess DECIMAL]
                  [--copay-percent N] --starts-on YYYY-MM-DD
                  --ends-on YYYY-MM-DD [--exclusion-code CODE]...
                  [--exclusion-text TEXT]...
pawkeeper policy list [--animal-id ID] [--insurer-id ID] [--status STATUS]
                   [--limit N]
pawkeeper policy show ID
pawkeeper policy lapse ID --reason TEXT
pawkeeper policy cancel ID --reason TEXT
pawkeeper policy activate ID
pawkeeper policy exclusion-add ID --kind diagnosis_code|text --pattern TEXT
pawkeeper claim create --policy-id ID --invoice-id ID [--invoice-id ID]...
                    --incident-on YYYY-MM-DD --description TEXT
                    [--visit-id ID] [--diagnosis-code CODE] [--requires-lab]
pawkeeper claim list [--policy-id ID] [--insurer-id ID] [--status STATUS]
                  [--limit N]
pawkeeper claim show ID
pawkeeper claim document ID --kind invoice|clinical_notes|lab_results|other
                         --reference TEXT --received-on YYYY-MM-DD
pawkeeper claim submit ID [--submitted-at ISO8601]
pawkeeper claim review ID
pawkeeper claim decide ID --approved DECIMAL [--denial-reason TEXT]
                       [--decided-at ISO8601]
pawkeeper claim payout ID --invoice-id ID --amount DECIMAL
                       [--reference TEXT] [--paid-at ISO8601]
pawkeeper claim close ID
pawkeeper claim ageing --on YYYY-MM-DD
pawkeeper claim insurer-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
```

A policy number is unique per insurer. Policies move
`active <-> lapsed`, or to `cancelled` (final); lapse and cancel need
a reason. Claims move `draft -> submitted -> under_review -> approved
/ partially_approved / denied -> paid -> closed`, with `denied ->
closed` directly. Eligible amount: excluded lines off (diagnosis-code
exclusions match exactly, text exclusions match a case-insensitive
substring of the line description), then the policy-year deductible
still remaining, then the per-claim excess, then coverage and co-pay
percents floored to the cent, capped at the annual limit still
remaining in the policy year containing the incident. Draft figures
are estimates; submission recomputes and freezes them, and refuses
until the checklist (invoice, clinical notes, plus lab results with
`--requires-lab`) is attached. Approved cannot exceed eligible; a
zero approval is a denial and needs `--denial-reason`. Payouts record
an `insurance` payment against one of the claim's invoices, cannot
exceed the approved amount still outstanding or the invoice balance,
and mark the claim `paid` when they reach the approved amount. The
creator cannot record the decision; the payout recorder differs from
both. In strict mode insurer/policy administration, `review`,
`decide` and `close` need a manager (or admin) and `payout` a cashier
or manager; claim reads are open.

## procedure / surgery

- `pawkeeper procedure add --code CODE --name NAME
  --typical-duration-minutes N [--price-code CODE]` - catalogue entry;
  the price link is what `invoice from-surgery` charges.
- `pawkeeper procedure list [--active-only]`,
  `pawkeeper procedure deactivate CODE`.
- `pawkeeper surgery schedule --animal-id ID --procedure-code CODE
  --surgeon-id ID --anaesthetist-id ID --theatre-room-id ID
  --starts-at ISO [--duration-minutes N]` - the theatre must be a
  surgery room; surgeon, anaesthetist, theatre and animal are all
  conflict-checked against appointments and other cases.
- `pawkeeper surgery list [--status S] [--animal-id ID] [--surgeon-id ID]
  [--date YYYY-MM-DD] [--branch CODE] [--limit N]`,
  `pawkeeper surgery show CASE_ID` - case, drugs, vitals, complications.
- `pawkeeper surgery checklist CASE_ID [--fasting-confirmed]
  [--consent-signed] [--bloodwork-done] [--weight-grams N]` - each
  flag also takes a `--no-...` form; anaesthesia refuses until the
  checklist is complete.
- `pawkeeper surgery admit|anaesthetise|start|recovery CASE_ID [--at ISO]`,
  `pawkeeper surgery cancel|postpone CASE_ID --reason TEXT`,
  `pawkeeper surgery reschedule CASE_ID --starts-at ISO
  [--duration-minutes N]`.
- `pawkeeper surgery discharge CASE_ID --instructions TEXT
  [--outcome recovered|complications] [--at ISO]
  [--follow-up-at ISO --follow-up-room-id ID
  [--follow-up-duration-minutes N]]` - from recovery only; a follow-up
  books the appointment and queues its reminder atomically.
- `pawkeeper surgery plan-drug CASE_ID --sku SKU --dose-mg-per-kg DECIMAL
  [--concentration-mg-per-ml DECIMAL] [--quantity-units N]
  [--price-code CODE]` - exact Decimal dose from the recorded weight.
- `pawkeeper surgery administer-drug DRUG_ID [--witness NAME]
  [--administered-at ISO] [--dose-mg-per-kg DECIMAL]
  [--quantity-units N]` - dispenses FEFO from the theatre branch;
  controlled medicines need a witness.
- `pawkeeper surgery cancel-drug DRUG_ID`.
- `pawkeeper surgery vitals CASE_ID --recorded-at ISO
  [--heart-rate-bpm N] [--respiratory-rate N] [--spo2-percent N]
  [--temperature-c DECIMAL] [--systolic-bp N] [--diastolic-bp N]`,
  `pawkeeper surgery vitals-trend CASE_ID` - min/max/latest per metric.
- `pawkeeper surgery complication CASE_ID --description TEXT
  [--severity S] [--recorded-at ISO]`,
  `pawkeeper surgery complication-resolve COMPLICATION_ID
  [--resolved-at ISO]`.
- `pawkeeper invoice from-surgery --case-id ID [--discount D]
  [--tax-rate-bps N]` - procedure plus administered drugs, once.

## kennel / boarding

```text
pawkeeper kennel add --name NAME --capacity N [--max-weight-grams N]
                  [--isolation] [--branch CODE]
pawkeeper kennel list [--branch CODE]
pawkeeper kennel occupancy --date YYYY-MM-DD [--branch CODE]
pawkeeper boarding reserve --animal-id ID --kennel-id ID
                        --starts-at ISO8601 --ends-at ISO8601
                        [--feeding-notes TEXT] [--medication-notes TEXT]
pawkeeper boarding list [--kennel-id ID] [--status STATUS]
                     [--date YYYY-MM-DD] [--branch CODE] [--limit N]
pawkeeper boarding check-in ID [--at ISO8601]
pawkeeper boarding check-out ID [--at ISO8601]
pawkeeper boarding cancel ID [--at ISO8601]
```

Isolation kennels have capacity 1. Stays run at most 90 days and
refuse overlaps that exceed capacity, mix species, exceed the kennel
weight limit (an unrecorded animal weight also refuses), or double-book
the animal. Cancelled and checked-out stays free their space. Kennel
names are unique per branch; a stay's branch is its kennel's.

## service-area / package / package-purchase / service-booking

```text
pawkeeper service-area add --name NAME --kind grooming|daycare
                        --capacity N [--max-weight-grams N]
                        [--branch CODE]
pawkeeper service-area list [--kind grooming|daycare] [--active-only]
                         [--branch CODE]
pawkeeper service-area occupancy --date YYYY-MM-DD
                              [--kind grooming|daycare] [--branch CODE]
pawkeeper package add --code CODE --name NAME --kind grooming|daycare
                   --sessions N --validity-days N [--price-code CODE]
pawkeeper package list [--kind grooming|daycare] [--active-only]
pawkeeper package-purchase buy --animal-id ID --package-code CODE
                            [--purchased-on YYYY-MM-DD]
pawkeeper package-purchase list [--animal-id ID] [--status STATUS]
                             [--limit N]
pawkeeper package-purchase cancel ID
pawkeeper package-purchase expire --as-of YYYY-MM-DD
pawkeeper service-booking book --animal-id ID --area-id ID
                            --starts-at ISO8601 --ends-at ISO8601
                            [--package-purchase-id ID] [--notes TEXT]
pawkeeper service-booking list [--animal-id ID] [--area-id ID]
                            [--status STATUS] [--date YYYY-MM-DD]
                            [--branch CODE] [--limit N]
pawkeeper service-booking check-in ID [--at ISO8601]
pawkeeper service-booking complete ID [--at ISO8601]
pawkeeper service-booking cancel ID [--at ISO8601]
pawkeeper service-booking no-show ID [--at ISO8601]
```

Areas belong to a branch (names unique per branch) and hold up to
`capacity` animals at once; bookings run 15 minutes to 72 hours,
half-open, so back-to-back bookings never clash. Overlapping
`booked`, `checked_in` and `completed` bookings count against
capacity; cancelled and no-show bookings free their space, and an
animal cannot be booked in two areas at once. The weight limit
refuses overweight animals and animals with no recorded weight.
Packages are prepaid session bundles of one kind; validity counts
the purchase day, so `--validity-days 30` bought on 1 February
expires on 2 March. A booking against a purchase reserves one
session (pending bookings plus sessions used may not exceed the
total) and spends it exactly once on completion, never on check-in;
the final session marks the purchase `exhausted`. Exhausted,
expired or cancelled purchases, a kind mismatch between package and
area, and a booking starting outside the validity window all
refuse. `package-purchase expire` sweeps active purchases past
expiry as of a date. Cancelling a purchase needs an unused,
active purchase with no pending bookings, and a different actor
than the seller. `service-area occupancy` reports bookings, peak
concurrency and utilisation percent per area for one UTC date. In
strict mode, adding areas and packages and cancelling purchases
need a manager; bookings and purchase sales are open to any
registered actor.

## nutrition-plan / weight

```text
pawkeeper nutrition-plan add --animal-id ID --veterinarian-id ID
                          --goal lose|gain|maintain
                          --start-weight-grams N --target-weight-grams N
                          --daily-kcal N --food-name TEXT
                          --grams-per-day N --starts-on YYYY-MM-DD
                          --review-on YYYY-MM-DD
pawkeeper nutrition-plan list [--animal-id ID] [--status STATUS]
                           [--goal GOAL] [--limit N]
pawkeeper nutrition-plan show ID
pawkeeper nutrition-plan pause|resume ID
pawkeeper nutrition-plan cancel|achieve ID [--reason TEXT]
pawkeeper nutrition-plan review ID --reviewer-id ID
                             --reviewed-on YYYY-MM-DD
                             --decision continue|adjust|achieve|pause
                             [--new-daily-kcal N]
                             [--next-review-on YYYY-MM-DD] [--notes TEXT]
pawkeeper nutrition-plan reviews ID
pawkeeper nutrition-plan overdue [--as-of YYYY-MM-DD] [--limit N]
pawkeeper nutrition-plan progress ID [--as-of YYYY-MM-DD]
pawkeeper weight record --animal-id ID --recorded-on YYYY-MM-DD
                     --weight-grams N [--body-condition-score 1-9]
                     [--source visit|manual|service]
                     [--plan-id ID] [--visit-id ID]
pawkeeper weight list [--animal-id ID] [--plan-id ID] [--limit N]
```

A plan's target must match its goal: below the start for `lose`,
above for `gain`, within 2% for `maintain`. The veterinarian (and a
reviewer) must be an active veterinarian. One plan per animal is
active at a time; a paused plan does not block a new one, and
resuming into a clash refuses. Plans move `active -> paused ->
active`, or to `achieved`/`cancelled`, which are final and record
who closed them and why. Weight entries are append-only and never
future-dated; a second entry on the same day supersedes the first
for progress while both remain listed, an entry without `--plan-id`
attaches to the active plan, and the animal's headline weight
follows its newest entry. `progress` reports change, percent of
goal (over 100 when overshot; `null` for maintain), weekly rate
between first and last entry, and the projected target date at that
rate (`null` with no rate or the wrong direction). A review is the
only way to change the calorie allowance (`adjust` needs a different
`--new-daily-kcal`; other decisions refuse one) and can continue,
pause or achieve the plan; achieving, by review or directly, needs
the latest recorded weight across the target (within 2% for
maintain). `overdue` lists active plans whose review date has
passed, most overdue first. In strict mode these mutations are open
to any registered actor; the named veterinarian and reviewer carry
the clinical decision.

## dental-chart / tooth-finding / dental-treatment

```text
pawkeeper dental-chart add --animal-id ID --examined-by ID
                        --examined-on YYYY-MM-DD --overall-grade 0-4
                        [--visit-id ID] [--notes TEXT]
pawkeeper dental-chart show ID
pawkeeper dental-chart list [--animal-id ID] [--examined-by ID]
                         [--limit N]
pawkeeper tooth-finding add --chart-id ID --tooth-code CODE
                         --finding FINDING [--severity 0-3]
                         [--note TEXT]
pawkeeper tooth-finding list --chart-id ID
pawkeeper dental-treatment plan --animal-id ID --procedure PROCEDURE
                             --planned-on YYYY-MM-DD
                             [--chart-id ID] [--tooth-code CODE]
                             [--price-code CODE] [--notes TEXT]
pawkeeper dental-treatment list [--animal-id ID] [--status STATUS]
                             [--procedure PROCEDURE] [--limit N]
pawkeeper dental-treatment schedule ID [--planned-on YYYY-MM-DD]
pawkeeper dental-treatment done ID --performed-by ID
                             [--done-on YYYY-MM-DD]
                             [--anaesthesia-case-id ID]
pawkeeper dental-treatment cancel ID
pawkeeper dental-treatment overdue [--as-of YYYY-MM-DD] [--limit N]
pawkeeper dental-treatment summary --animal-id ID [--as-of YYYY-MM-DD]
```

The examiner (and the performer named at completion) must be an
active veterinarian, the examination and done dates are never in the
future, and a chart's visit must be the same animal's. Tooth codes
are modified Triadan numbers - quadrant 1-4, position 01-11, a
species-agnostic superset - and findings are `healthy`, `plaque`,
`tartar`, `gingivitis`, `periodontal`, `fracture`, `missing`,
`resorption` or `mobility`. Healthy and missing teeth carry severity
0, every other finding severity 1-3, and no severity may exceed the
chart's overall grade (0-4): the grade must cover its findings,
though it may sit above them. One finding per tooth per chart, so a
missing tooth cannot carry another finding in the same examination.
Treatments move `planned -> scheduled -> done`, or to `cancelled`;
done and cancelled are final. `extraction`, `root_canal` and `crown`
require `--anaesthesia-case-id` at completion: a discharged surgery
case for the same animal. Other procedures may link a case under
the same checks. A treatment's chart must be the same animal's and
its price code, when given, active. `overdue` lists pending
treatments past their planned date, most overdue first; `summary`
reports the latest chart, its finding counts and pending, overdue
and done treatment counts. In strict mode these mutations are open
to any registered actor; the named veterinarian carries the
clinical decision.

## chronic-condition / monitoring / medication-schedule / adherence / flare

```text
pawkeeper chronic-condition add --animal-id ID --condition-code CODE
                             --diagnosed-on YYYY-MM-DD
                             --diagnosed-by ID [--label TEXT]
                             [--stage TEXT] [--target-metric METRIC
                             --target-unit UNIT
                             --target-low-milli N
                             --target-high-milli N]
                             [--review-interval-days N]
                             [--next-review-on YYYY-MM-DD]
                             [--notes TEXT]
pawkeeper chronic-condition show ID
pawkeeper chronic-condition list [--animal-id ID] [--status STATUS]
                              [--condition-code CODE] [--limit N]
pawkeeper chronic-condition status ID --status STATUS
                                [--reason TEXT] [--on YYYY-MM-DD]
pawkeeper chronic-condition review ID [--reviewed-on YYYY-MM-DD]
pawkeeper chronic-condition review-due [--as-of YYYY-MM-DD] [--limit N]
pawkeeper chronic-condition summary --animal-id ID [--as-of YYYY-MM-DD]
pawkeeper monitoring record --condition-id ID --metric METRIC
                         --value-milli N --unit UNIT
                         --recorded-by NAME [--recorded-at ISO8601]
                         [--source clinic|home|lab]
                         [--lab-order-id ID]
pawkeeper monitoring list --condition-id ID [--metric METRIC]
                       [--limit N]
pawkeeper medication-schedule add --condition-id ID --drug-name NAME
                               --dose-text TEXT
                               --frequency-per-day 1-6
                               --starts-on YYYY-MM-DD
                               [--ends-on YYYY-MM-DD]
                               --prescribed-by ID [--medicine-id ID]
pawkeeper medication-schedule list --condition-id ID
                                [--status STATUS] [--limit N]
pawkeeper medication-schedule pause|resume|stop ID [--on YYYY-MM-DD]
pawkeeper adherence log --schedule-id ID --due-on YYYY-MM-DD
                     --taken|--missed --recorded-by NAME
                     [--note TEXT]
pawkeeper adherence report --schedule-id ID [--from-on YYYY-MM-DD]
                        [--to-on YYYY-MM-DD]
pawkeeper flare start --condition-id ID --started-on YYYY-MM-DD
                   --severity mild|moderate|severe --signs TEXT
                   --recorded-by NAME [--treatment-notes TEXT]
pawkeeper flare end ID --ended-on YYYY-MM-DD [--treatment-notes TEXT]
pawkeeper flare list --condition-id ID [--limit N]
```

Condition codes are `diabetes`, `ckd`, `hyperthyroid`, `epilepsy`,
`arthritis` and `other` (which needs `--label`); one open condition
per animal, code and label. The diagnosing and prescribing
veterinarians must be active, and diagnosis, reading, adherence and
flare dates are never in the future. The target range is all-or-none
- metric, unit and both milli-unit bounds, low below high - and
metrics (`glucose`, `fructosamine`, `creatinine`, `sdma`, `t4`,
`weight`, `seizure_count`, `pain_score`, `other`) each allow only
their own units, with plausible value ceilings. A reading's
`in_target` is derived when metric and unit match the target, else
`null`; a lab-order link needs `--source lab` and the same animal's
order. Conditions move `active <-> remission`, either can resolve
(reason and `--on` required, then final and closed to new readings,
schedules and flares), and `review` advances the next review date
one interval. The same drug cannot be scheduled over overlapping
windows for one condition, paused schedules included; schedules move
`active <-> paused` and stop final, closing the window. Adherence
logs once per due day inside the schedule window; `report` gives the
taken percent of logged days (SQL) and the current missed streak
over the window (default the last 30 days). One flare may be open
per condition. `summary` reports latest reading per metric,
in-target percent, 30-day adherence percent, open flares and review
overdue days per condition. In strict mode these mutations are open
to any registered actor; the named veterinarian carries the
clinical decision.

## screening-protocol / wellness-enrolment / wellness-check / parasite-treatment

```text
pawkeeper screening-protocol add --code CODE --name NAME
                              --species SPECIES|any
                              --life-stage puppy|kitten|adult|senior|any
                              --interval-days N
pawkeeper screening-protocol list [--species SPECIES]
                               [--life-stage STAGE] [--active-only]
                               [--limit N]
pawkeeper screening-protocol show ID
pawkeeper screening-protocol deactivate|activate ID
pawkeeper screening-protocol item-add --protocol-id ID --kind KIND
                                   --label TEXT [--optional]
pawkeeper screening-protocol item-list --protocol-id ID
pawkeeper wellness-enrolment add --animal-id ID --protocol-id ID
                              --enrolled-by ID
                              [--enrolled-on YYYY-MM-DD]
                              [--next-due-on YYYY-MM-DD]
pawkeeper wellness-enrolment list [--animal-id ID] [--status STATUS]
                               [--limit N]
pawkeeper wellness-enrolment show ID
pawkeeper wellness-enrolment pause|resume|complete|cancel ID
pawkeeper wellness-enrolment overdue [--as-of YYYY-MM-DD] [--limit N]
pawkeeper wellness-enrolment compliance [--as-of YYYY-MM-DD]
                                     [--branch CODE|ID]
                                     [--species SPECIES]
pawkeeper wellness-check record --enrolment-id ID --checked-by ID
                             --overall-status pass|follow_up|refer
                             [--checked-on YYYY-MM-DD] [--notes TEXT]
                             [--item ID:STATUS[:FINDING]]...
pawkeeper wellness-check list --enrolment-id ID [--limit N]
pawkeeper wellness-check show ID
pawkeeper parasite-treatment record --animal-id ID --product NAME
                                 --kind flea|tick|worm|heartworm|combined
                                 --administered-by ID
                                 [--administered-on YYYY-MM-DD]
                                 [--interval-days N] [--batch TEXT]
pawkeeper parasite-treatment list --animal-id ID [--kind KIND]
                               [--limit N]
pawkeeper parasite-treatment due [--as-of YYYY-MM-DD] [--limit N]
```

A protocol's code is unique; `puppy` protocols are for dogs and
`kitten` protocols for cats. Checklist item kinds are `exam`,
`blood`, `urine`, `faecal`, `dental`, `weight`,
`vaccination_review` and `parasite`, unique per protocol, kind and
label, required unless `--optional`. Life stage derives from
species and birth date in whole days: dogs are `puppy` under 365
days and `senior` from 2555, cats `kitten` under 365 and `senior`
from 3650, other species `juvenile` under 365 (matching only an
`any` protocol), then `adult`, `senior` from 2555. Enrolment
refuses a species or life-stage mismatch, an inactive protocol,
and a life-stage-specific protocol for an animal whose birth date
is unknown; one open (active or paused) enrolment per animal and
protocol. The first check is due on the enrolment date unless
`--next-due-on` says later. Enrolments move `active <-> paused`,
either can complete or cancel (final), and pausing never moves
the due date. A check needs an active enrolment and an active
veterinarian; required items must be recorded, a skipped required
item needs its reason as the finding, an abnormal item needs its
finding, optional items may be omitted, and a `pass` overall
cannot sit beside an abnormal item. Recording a check sets the
next due date one protocol interval after the visit. Parasite
cover defaults to 30 days (90 for `worm`) unless `--interval-days`
overrides; the same kind cannot be recorded twice on one day for
one animal, and `due` lists only the latest treatment of each
kind whose cover has run out. `compliance` counts active
enrolments per branch (of the enrolling staff member) and species,
up to date when the next check falls after the as-of date, with
the percent computed in SQL. In strict mode protocol creation,
deactivation and checklist changes are manager acts; enrolment,
check and treatment mutations are open to any registered actor,
with the named veterinarian carrying the clinical decision.
Protocols and items import as reference data; enrolments, checks
and treatments export for the record only.

## ward-cage / admission / observation / fluid-order / discharge-summary

```text
pawkeeper ward-cage add --name NAME --kind standard|isolation|oxygen|ic
                     --capacity N [--max-weight-grams N]
                     [--branch CODE|ID] [--inactive]
pawkeeper ward-cage list [--branch CODE|ID] [--kind KIND] [--active-only]
pawkeeper ward-cage census [--branch CODE|ID]
pawkeeper admission admit --animal-id ID --cage-id ID
                       --attending-vet-id ID --reason TEXT
                       [--diagnosis TEXT] [--contagious]
                       [--admitted-at ISO8601]
                       [--estimated-discharge-on YYYY-MM-DD]
pawkeeper admission list [--animal-id ID] [--status STATUS]
                      [--branch CODE|ID] [--limit N]
pawkeeper admission show ID
pawkeeper admission status ID --status stable|critical
pawkeeper admission discharge ID --summary TEXT --discharged-by ID
                           [--medications TEXT]
                           [--follow-up-on YYYY-MM-DD] [--at ISO8601]
pawkeeper admission transfer|deceased ID --reason TEXT [--at ISO8601]
pawkeeper admission overdue [--as-of YYYY-MM-DD] [--branch CODE|ID]
                         [--limit N]
pawkeeper observation record --admission-id ID --recorded-by ID
                          [--recorded-at ISO8601]
                          [--temperature-c DEGREES] [--heart-rate N]
                          [--respiratory-rate N] [--pain-score 0-10]
                          [--appetite normal|reduced|absent]
                          [--mentation bright|quiet|dull|stuporous|comatose]
                          [--notes TEXT]
pawkeeper observation list --admission-id ID [--limit N]
pawkeeper observation trend --admission-id ID
pawkeeper fluid-order start --admission-id ID --fluid-type TYPE
                         --rate-ml-per-hour N --ordered-by ID
                         [--starts-at ISO8601] [--ends-at ISO8601]
pawkeeper fluid-order stop ID --stopped-by ID [--at ISO8601] [--completed]
pawkeeper fluid-order list --admission-id ID [--status STATUS] [--limit N]
pawkeeper discharge-summary show ADMISSION_ID
```

A cage's name is unique per branch; capacity is 1-20 and an
isolation cage holds exactly one. Admission refuses an inactive
cage or branch, an attending veterinarian who is inactive, not a
veterinarian, or based at another branch, a contagious animal
outside isolation (and a non-contagious one inside it), an animal
over the cage's weight limit or with no recorded weight against a
limit, a second open or overlapping admission for the animal, and a
cage already at capacity - concurrency judged half-open by
discharge, so admission at another's discharge instant fits.
Statuses move `admitted -> stable <-> critical`; discharge requires
the summary, an active veterinarian, and no active fluid orders
or fluid plans;
transfer and death require a reason; all three exits are final and
stamp the end of the stay, whose whole-hour length every admission
reports. Observations record only while open, inside the stay and
not in the future, by active staff, with at least one clinical
field; vitals share the surgery bounds and pain is 0-10. Fluid
types are `lactated_ringers`, `normal_saline`, `dextrose_saline`,
`dextrose_5`, `plasma`, `whole_blood` and `other`, at 1-2000 ml per
hour ordered by an active veterinarian; the same type cannot
overlap itself half-open, and `total_ml` derives from rate and
duration (planned end, stop instant, or elapsed so far). Census
counts cages, capacity, occupied, available and critical per branch
and kind; overdue lists open admissions whose estimated discharge
date has passed. A branch with open admissions cannot deactivate.
In strict mode cage creation is a manager act; admission,
observation and fluid mutations are open to any registered actor,
with the named veterinarian or staff member carrying the clinical
decision. Ward cages import as reference data; admissions,
observation charts, fluid orders and discharge summaries export for
the record only (fluid plans, administrations and treatment tasks
likewise, below).

## fluid-plan / treatment-task

```text
pawkeeper fluid-plan prescribe --admission-id ID --prescribed-by ID
                            --fluid-type TYPE
                            --rate-ml-per-kg-hr-tenths N
                            --weight-kg-tenths N
                            [--dehydration-percent 0-15]
                            [--maintenance-ml-per-day N]
                            [--ongoing-losses-ml-per-day N]
                            [--started-at ISO8601]
pawkeeper fluid-plan list --admission-id ID [--status STATUS] [--limit N]
pawkeeper fluid-plan show ID
pawkeeper fluid-plan administer ID --recorded-by ID --volume-ml N
                            [--losses-ml N] [--route iv|sc|io]
                            [--recorded-at ISO8601] [--notes TEXT]
pawkeeper fluid-plan administrations ID [--limit N]
pawkeeper fluid-plan stop ID --stopped-by ID --reason TEXT [--at ISO8601]
pawkeeper fluid-plan complete ID --stopped-by ID [--at ISO8601]
pawkeeper fluid-plan balance --admission-id ID
pawkeeper treatment-task schedule --admission-id ID --task-type TYPE
                            --description TEXT --scheduled-at ISO8601
                            [--assigned-role ROLE]
                            [--interval-hours 1-168] [--occurrences N]
pawkeeper treatment-task list --admission-id ID [--status STATUS]
                            [--assigned-role ROLE] [--limit N]
pawkeeper treatment-task show ID
pawkeeper treatment-task done ID --done-by ID [--at ISO8601]
pawkeeper treatment-task miss ID [--at ISO8601]
pawkeeper treatment-task skip ID --reason TEXT [--at ISO8601]
pawkeeper treatment-task overdue [--as-of ISO8601] [--assigned-role ROLE]
                            [--branch CODE|ID] [--limit N]
pawkeeper treatment-task workload [--as-of ISO8601] [--branch CODE|ID]
```

A plan is prescribed by an active veterinarian only for an open
admission of a living animal, the animal derived from the
admission; the rate is 0.1-100.0 ml/kg/hr in tenths, the weight
snapshot 0.1-2000.0 kg in tenths, and the implied hourly volume
keeps the fluid-order 2000 ml ceiling. `deficit_ml` derives as
weight x dehydration percent x 10; `expected_ml` is the rate over
the elapsed time to the stop or now, beside `administered_ml`,
`variance_ml` and `variance_percent`. Administrations chart
1-10000 ml (losses likewise) by a veterinarian or nurse while the
plan is active and the admission open, never before the plan
starts. Stopping requires the reason, completing takes none, and
discharge refuses while a plan is active. `balance` aggregates
plans, administrations, administered and recorded losses, net,
deficit and the active allowances, zeroes included. Task types
are `medication`, `feeding`, `walk`, `wound_care`, `physio` and
`other`; a series is capped at 100 occurrences at a 1-168 hour
interval, generated in one transaction. Completion is by
veterinarian or nurse, never before the scheduled instant, with
`late` and `minutes_overdue` derived; skipping requires the
reason. Overdue lists pending tasks before the judged instant,
oldest first; workload counts pending, overdue, done, missed and
skipped per role with zero rows. In strict mode prescribing is
veterinarian-only and administering, closing plans and working
the sheet are veterinarian or nurse acts. Plans, administrations
and tasks export for the record only. Quality checks flag an
active plan on a closed admission, tasks over two hours overdue,
and active plans over 25% from expected volume once 50 ml was due.

## heat-cycle / mating / pregnancy-check / litter / neonate / breeding

```text
pawkeeper heat-cycle record --animal-id ID --started-on YYYY-MM-DD
                         [--ended-on YYYY-MM-DD] [--signs TEXT]
                         --recorded-by ID
pawkeeper heat-cycle list [--animal-id ID] [--limit N]
pawkeeper mating record --female-id ID [--male-id ID]
                     [--external-sire NAME]
                     --method natural|ai|frozen|thawed
                     --mated-on YYYY-MM-DD --performed-by ID
                     [--notes TEXT]
pawkeeper mating list [--female-id ID] [--male-id ID]
                   [--method METHOD] [--limit N]
pawkeeper pregnancy-check record --animal-id ID [--mating-id ID]
                              --checked-on YYYY-MM-DD
                              --method ultrasound|palpation|xray|hormone
                              --result pregnant|not_pregnant|uncertain
                              [--estimated-due-on YYYY-MM-DD]
                              [--foetus-count N] --checked-by ID
pawkeeper pregnancy-check list [--animal-id ID] [--result RESULT]
                            [--limit N]
pawkeeper pregnancy-check due [--as-of YYYY-MM-DD]
                           [--within-days N] [--limit N]
pawkeeper litter record --mother-id ID [--mating-id ID]
                     --born-on YYYY-MM-DD --total-born N
                     --born-alive N --stillborn N
                     [--complications TEXT] --attended-by ID
pawkeeper litter list [--mother-id ID] [--limit N]
pawkeeper litter show ID
pawkeeper neonate add --litter-id ID [--animal-id ID]
                   [--sex female|male|unknown]
                   [--status alive|stillborn|deceased|sold|retained]
                   [--birth-weight-grams N] [--notes TEXT]
pawkeeper neonate list --litter-id ID [--status STATUS] [--limit N]
pawkeeper breeding summary --animal-id ID
```

Only an intact female has heat cycles, matings or pregnancy
checks, and only an intact male of her species sires; parents of
known birth date are 180 days to twelve years (female) or fifteen
years (male) at mating, and no override waives any of it. Heat
cycles never overlap and an open cycle blocks the next. A mating
names exactly one sire; natural service needs the registered male
and any active staff recorder, insemination (`ai`, `frozen`,
`thawed`) may name an external sire and is a veterinarian's work.
Every mating reports `heat_window` (`in_heat`, `near_heat` within
seven days, `outside_heat`, `no_heat_recorded`) as a warning, not
a refusal, and an estimated due date one gestation after mating:
63 days dogs, 65 cats, 60 other species. A pregnancy check is a
veterinarian's; against a mating it cannot predate it, only a
pregnant result carries a due date or foetus count (1-30), and a
supplied due date must agree with the mating derivation. `due`
lists the latest-check-pregnant animals due within the window
(default 14 days, overdue included with negative
`days_until_due`) with no litter born since the check. A litter
is 1-30 born with alive plus stillborn equal to total, against a
mating only inside gestation plus or minus three weeks, one
litter per mating; the mother need not still be intact. Neonates
never outnumber the litter, its stillborn or its born-alive by
status, birth weight is 1-10000 grams, and a linked animal must
fit the litter's species, sex and birth date and link once.
`breeding summary` counts cycles, matings, checked and pregnant
matings with the rate over checked matings, litters (the sire's
through their matings), totals, average litter size and survival
percent, null rates until the records exist. In strict mode all
breeding mutations are open to any registered actor, with the
named staff member or veterinarian carrying the clinical act.
Heat cycles, matings, pregnancy checks, litters and neonates
export for the record only.

## behaviour-assessment / training-plan / training-session / behaviour-incident

```text
pawkeeper behaviour-assessment record --animal-id ID --assessed-by ID
                         --assessed-on YYYY-MM-DD
                         --context clinic|home|boarding
                         --fear N --aggression N --anxiety N
                         --sociability N --handling N [--notes TEXT]
pawkeeper behaviour-assessment list [--animal-id ID] [--context CONTEXT]
                         [--limit N]
pawkeeper behaviour-assessment trend --animal-id ID [--context CONTEXT]
pawkeeper training-plan add --animal-id ID --trainer-id ID --goal TEXT
                         --method positive_reinforcement|desensitisation|
                                  counter_conditioning|other
                         --starts-on YYYY-MM-DD --review-on YYYY-MM-DD
pawkeeper training-plan list [--animal-id ID] [--status STATUS]
                         [--trainer-id ID] [--limit N]
pawkeeper training-plan show ID
pawkeeper training-plan pause|resume|complete|cancel ID
pawkeeper training-plan overdue [--as-of YYYY-MM-DD] [--limit N]
pawkeeper training-plan progress ID
pawkeeper training-session log --plan-id ID --session-on YYYY-MM-DD
                         --duration-minutes N [--location TEXT]
                         --exercises TEXT --score N --trainer-id ID
                         [--notes TEXT]
pawkeeper training-session list --plan-id ID [--limit N]
pawkeeper behaviour-incident report --animal-id ID --occurred-at ISO8601
                         --kind bite|scratch|lunge|escape|
                                resource_guarding|other
                         --severity N [--context TEXT]
                         --reported-by ID [--follow-up]
pawkeeper behaviour-incident list [--animal-id ID] [--kind KIND]
                         [--open-only] [--limit N]
pawkeeper behaviour-incident show ID
pawkeeper behaviour-incident resolve ID --resolved-by ID [--at ISO8601]
                         [--resolution TEXT]
```

Dimension scores are 0-5, assessed on a past date by any active
staff member - there is no behaviourist or trainer role, so the
assessor, trainer and reporter are named staff of any role.
`trend` aggregates first, latest, minimum, maximum, average and
change per dimension in SQL, within one context when `--context`
is given, with nulls until an assessment exists. A training plan
moves `active <-> paused` and either state to `completed` or
`cancelled`, which are final; one open (active or paused) plan per
animal and goal (case-insensitive), and the review date never
predates the start. Sessions log only against an active plan, on
a past date no earlier than the plan start, 5-240 minutes, scored
0-10, by any active staff member. `progress` averages the first
three and last three sessions (overlapping below six), reports
the improvement and a least-squares slope per session, null below
two sessions. `overdue` lists open plans whose review date has
arrived with `days_overdue`. Incidents are graded 1-5 and never
future-dated; severity 4-5 refuses without `--follow-up`, resolves
only by a staff member other than the reporter, and while open
blocks `boarding reserve` and `service-booking book` for that
animal. In strict mode all behaviour mutations are open to any
registered actor, with the named staff member carrying the act.
Assessments, plans, sessions and incidents export for the record
only.

## home-visit

```text
pawkeeper home-visit add --animal-id ID --staff-id ID
                         --scheduled-start ISO8601
                         --scheduled-end ISO8601 --reason TEXT
                         [--owner-id ID] [--branch CODE]
                         [--address TEXT] [--address-notes TEXT]
                         [--travel-distance-metres N]
                         [--travel-minutes N] [--visit-fee AMOUNT]
                         [--notes TEXT]
pawkeeper home-visit list [--animal-id ID] [--staff-id ID]
                         [--branch CODE] [--status STATUS]
                         [--limit N]
pawkeeper home-visit show ID
pawkeeper home-visit depart ID [--at ISO8601]
pawkeeper home-visit arrive ID [--at ISO8601]
pawkeeper home-visit complete ID --findings TEXT
                         [--follow-up-by YYYY-MM-DD]
                         [--travel-distance-metres N]
                         [--travel-minutes N] [--at ISO8601]
pawkeeper home-visit cancel ID --reason TEXT [--at ISO8601]
pawkeeper home-visit no-show ID --reason TEXT [--at ISO8601]
pawkeeper home-visit upcoming [--as-of ISO8601] [--days N] [--limit N]
pawkeeper home-visit follow-up-overdue [--as-of YYYY-MM-DD] [--limit N]
pawkeeper home-visit staff-workload [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper home-visit branch-workload [--from YYYY-MM-DD] [--to YYYY-MM-DD]
```

The assigned staff member is any active staff member, dispatched
from their home branch unless `--branch` names another active
branch. The client is derived from the animal: `--owner-id` must be
the animal's owner when given. The address snapshots `--address`, or
the owner's address on file when no address is given; with neither,
scheduling refuses. The window is 15 minutes to 12 hours and
occupies the staff member and the animal under the shared conflict
rule, so it cannot overlap an appointment, surgery case, tele
consult or another home visit for either, half-open; cancelled and
no-show visits free the window, completed ones keep it. Travel
distance (0-500000 metres), travel time (0-720 minutes) and the
visit fee are optional; completion may replace the travel figures
with actuals. The visit moves `scheduled -> en_route ->
in_progress -> completed`; cancellation is possible from any
non-terminal state and a no-show only before arrival, both requiring
`--reason`, and terminal states are final. Departing or cancelling
a visit that has not started closes at the scheduled end, a no-show
cannot be marked before the scheduled start, arrival cannot predate
departure, and completion cannot predate the scheduled start or the
arrival. `upcoming` lists scheduled and en-route visits whose window
has not ended and starts within `--days` (default 14) of `--as-of`
(default now). Completion requires `--findings` and writes the
outcome in the same transaction, recorded by the assigned staff
member; `--follow-up-by` makes follow-up required and cannot predate
the completion date, and `follow-up-overdue` lists completed visits
whose follow-up date has arrived with `days_overdue`. The workload
summaries count visits by status with travel and quoted-fee totals
per staff member (under their home branch) and per dispatching
branch, optionally over a `--from`/`--to` period judged by scheduled
start, with zero rows for staff and branches with no visits. In
strict mode home visit mutations are open to any registered actor,
with the assigned staff member carrying the visit. Home visits and
their outcomes export for the record only.

## euthanasia / death / body-care / condolence

```text
pawkeeper euthanasia record --animal-id ID --attending-staff-id ID
                         --consent-reference TEXT
                         --consent-recorded-by ID
                         --consent-at ISO8601 --performed-at ISO8601
                         --reason-category CATEGORY [--branch CODE]
                         [--reason-notes TEXT] [--method-notes TEXT]
                         [--witness-staff-id ID] [--owner-present]
pawkeeper euthanasia list [--animal-id ID] [--owner-id ID]
                         [--branch CODE] [--reason-category CATEGORY]
                         [--limit N]
pawkeeper euthanasia show ID
pawkeeper euthanasia branch-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper death record --animal-id ID --manner MANNER --died-at ISO8601
                         --recorded-by ID [--branch CODE] [--cause TEXT]
                         [--notes TEXT] [--admission-id ID]
pawkeeper death list [--animal-id ID] [--owner-id ID] [--branch CODE]
                         [--manner MANNER] [--from YYYY-MM-DD]
                         [--to YYYY-MM-DD] [--limit N]
pawkeeper death show ID
pawkeeper death summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper death future-bookings [--animal-id ID] [--as-of ISO8601]
                         [--limit N]
pawkeeper body-care arrange --record-id ID --type TYPE
                         [--provider-name TEXT] [--arranged-at ISO8601]
                         [--paw-print] [--keepsake]
                         [--keepsake-description TEXT] [--fee AMOUNT]
                         [--notes TEXT]
pawkeeper body-care list [--record-id ID] [--branch CODE] [--type TYPE]
                         [--status STATUS] [--provider-name TEXT]
                         [--limit N]
pawkeeper body-care show ID
pawkeeper body-care collect ID [--at ISO8601]
pawkeeper body-care cremate ID [--at ISO8601]
pawkeeper body-care return-ashes ID
                         [--ashes-return-method METHOD]
                         [--ashes-returned-to TEXT] [--at ISO8601]
pawkeeper body-care complete ID [--at ISO8601]
pawkeeper body-care collection-overdue [--as-of YYYY-MM-DD] [--days N]
                         [--limit N]
pawkeeper body-care ashes-overdue [--as-of YYYY-MM-DD] [--days N]
                         [--limit N]
pawkeeper body-care provider-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper condolence record --record-id ID --channel CHANNEL
                         --sent-by ID [--sent-at ISO8601]
                         [--template-ref TEXT] [--notes TEXT]
pawkeeper condolence list [--record-id ID] [--owner-id ID]
                         [--channel CHANNEL] [--limit N]
pawkeeper condolence due [--as-of YYYY-MM-DD] [--within-days N]
                         [--limit N]
```

The death record is general: one per animal, immutable, whatever
the manner - `euthanasia`, `natural`, `inpatient`,
`dead_on_arrival` or `unknown` - with when the animal died, who
recorded it, the branch, and an optional cause and notes. A
euthanasia death is recorded only through `euthanasia record`,
which requires the client's consent (reference, who recorded it
and when) at or before the act, an active attending veterinarian,
an optional active staff witness other than the attending vet, and
a reason category (`terminal_illness`, `chronic_pain`,
`behavioural`, `age_related`, `trauma`, `quality_of_life`,
`other`), and creates the linked death record in the same
transaction; `death record` refuses the euthanasia manner. An
inpatient death requires `--admission-id` for an admission still
in the ward and closes it at the death in the same transaction;
the hospital `admission deceased` exit creates the same linked
record (or links to a death already recorded). Other manners link
no admission. The owner is snapshotted from the animal; the branch
defaults to the attending vet's home branch for euthanasia, the
admission's branch for an inpatient death, and the recorder's home
branch otherwise. Animals carry no stored status: `deceased` and
`deceased_at` on animal results derive from the death record, and
a deceased animal refuses new appointments, boarding stays,
service bookings, tele consults, home visits, surgery cases,
admissions and waitlist entries. Bookings made before the death
that still lie ahead are never auto-cancelled: `death
future-bookings` lists open appointments, boarding stays, service
bookings, tele consults, home visits and surgery cases starting
after the death (and after `--as-of`, default now), and the
`deceased_future_booking` quality check flags the same list, for
explicit operator cancellation. `death summary` counts deaths per
branch and manner, zero rows included, optionally over a period
judged by the death. Died, consent, performed, arranged, lifecycle
and condolence stamps are actuals and cannot lie in the future.
Body-care and condolence `--record-id` names the death record, for
every manner.

One body-care arrangement per death, made at or after it. The type
(`individual_cremation`, `communal_cremation`, `burial`,
`client_collection`, `donation`) decides the forward-only lifecycle:
individual cremation runs `arranged -> collected_by_provider ->
cremated -> ashes_returned` (ashes return, with method
`collected_by_client`, `posted` or `hand_delivered` and who received
them, exists only there), communal cremation completes after
cremation, burial and donation are collected then completed (burial
may also complete straight from arranged), and client collection
completes straight from arranged. No step predates the stamp before
it. `--paw-print` and `--keepsake` (with an optional description)
record keepsake requests, `--fee` the quoted fee and
`--provider-name` the crematorium or other provider when there is
one. `collection-overdue` lists arrangements still `arranged` more
than `--days` (default 3) after arrangement and `ashes-overdue`
individual ashes still unreturned more than `--days` (default 14)
after cremation, each with `days_overdue`. `branch-summary` counts
deaths by arrangement type with open arrangements, ashes awaiting
return, condolences sent and deaths without one per branch (zeroes
included), optionally over a period judged by the death;
`provider-summary` groups arrangements by provider name, the unnamed
group included, by status and cremation type with fee totals,
optionally over a period judged by arrangement.

Condolences are append-only rows against the death - a card and a
call both stay - sent by a named active staff member on a
communications channel (`email`, `sms`, `phone`, `post`) at or after
the death. `condolence due` lists deaths with no condolence at all
whose deadline (`--within-days` after the death, default 7) has
arrived, with `condolence_due_on` and `days_overdue`. In strict mode
recording a euthanasia is veterinarian-only and recording another
death is veterinarian-or-nurse (admin aside); body-care and
condolence mutations are open to any registered actor, with the
named staff member carrying the act. Euthanasia records, death
records, body-care arrangements and condolences export for the
record only.

## tele-consult

```text
pawkeeper tele-consult book --animal-id ID --veterinarian-id ID
                         --channel video|phone|chat
                         --starts-at ISO8601 --duration-minutes N
                         --reason TEXT [--branch CODE]
                         [--meeting-ref TEXT] [--recording]
pawkeeper tele-consult list [--animal-id ID] [--veterinarian-id ID]
                         [--status STATUS] [--channel CHANNEL]
                         [--branch CODE] [--limit N]
pawkeeper tele-consult show ID
pawkeeper tele-consult consent ID
                         --type recording|data_sharing|treatment
                         --status granted|declined|revoked
                         --method verbal|written|electronic
                         [--owner-id ID] [--notes TEXT] [--at ISO8601]
pawkeeper tele-consult consents ID
pawkeeper tele-consult start ID [--meeting-ref TEXT] [--at ISO8601]
pawkeeper tele-consult complete ID --outcome TEXT
                         [--follow-up-required] [--at ISO8601]
pawkeeper tele-consult cancel ID [--reason TEXT] [--at ISO8601]
pawkeeper tele-consult no-show ID [--reason TEXT] [--at ISO8601]
pawkeeper tele-consult fail ID --reason TEXT [--at ISO8601]
pawkeeper tele-consult note ID [--kind note|advice|prescription_ref]
                         --body TEXT
pawkeeper tele-consult notes ID
```

The veterinarian must be active; the branch is optional context, never
a resource, and a consult runs 5 minutes to 4 hours. The window
occupies the veterinarian and the animal under the shared conflict
rule, so tele consults, appointments and surgery cases cannot
double-book each other (half-open; cancelled, no-show and failed
consults free their slot, completed ones keep it). Consent rows are
append-only and the latest per type is current; only the animal's
owner can consent (`--owner-id` naming anyone else refuses), only a
granted consent can be revoked, and a granted consent is withdrawn by
revoking, not by declining after the fact. The start gate is granted
`treatment` consent, plus granted `recording` consent when the consult
was booked with `--recording`; `data_sharing` never gates. Recording
consent moves a consult between `consent_pending` and `ready` as the
gate opens and closes, and starting re-checks it; a declined treatment
consent blocks the start until a later grant supersedes it. Video and
chat consults need a meeting reference by the start; phone does not.
Withdrawing consent mid-consult sets `consent_revoked` (wrap-up): only
plain notes may be added until consent is granted again, then the
consult completes or fails. Completion requires `--outcome` and may
flag `--follow-up-required`; failure requires `--reason`; a no-show
needs `--at` at or after the scheduled start and cancellation closes
at the scheduled end. `advice` and `prescription_ref` notes belong to
a consult under way or completed; a prescription reference points at a
prescription issued through the usual clinical route. In strict mode
these mutations are open to any registered actor; the named
veterinarian carries the clinical decision.

## referral

```text
pawkeeper referral create --animal-id ID --referring-vet-id ID
                       --specialty TEXT
                       --urgency routine|urgent|emergency
                       --reason TEXT --clinical-summary TEXT
                       [--from-branch CODE]
                       [--to-branch CODE | --external-specialist TEXT]
                       [--receiving-vet-id ID] [--expires-on YYYY-MM-DD]
pawkeeper referral list [--animal-id ID] [--status STATUS]
                     [--urgency URGENCY] [--from-branch CODE]
                     [--to-branch CODE] [--limit N]
pawkeeper referral show ID
pawkeeper referral send ID [--at ISO8601]
pawkeeper referral accept ID [--at ISO8601]
pawkeeper referral decline ID --reason TEXT [--at ISO8601]
pawkeeper referral schedule ID --appointment-id ID [--at ISO8601]
pawkeeper referral complete ID --outcome TEXT [--at ISO8601]
pawkeeper referral cancel ID --reason TEXT [--at ISO8601]
pawkeeper referral expire [--on YYYY-MM-DD]
pawkeeper referral document ID
                       --kind history|lab|imaging|consent|other
                       --reference TEXT
pawkeeper referral documents ID
pawkeeper referral note ID --body TEXT
pawkeeper referral notes ID
pawkeeper referral awaiting [--urgency URGENCY] [--to-branch CODE]
                         [--as-of YYYY-MM-DD] [--limit N]
```

Exactly one destination: `--to-branch` for another branch of the
network or `--external-specialist` for an outside clinician, never
both or neither, and never the origin branch. The origin defaults
to the referring veterinarian's home branch; naming a different
`--from-branch` refuses. Referring and receiving veterinarians must
be active, the receiver must be based at the destination branch,
and an external referral names no receiver. `--expires-on` defaults
by urgency (emergency 2 days, urgent 14, routine 60) and bounds the
wait for a response: `expire` sweeps `sent` referrals past that
date to `expired`, accepting after it refuses (a late decline is
still recorded), a draft held past it can no longer be sent, and an
accepted referral may be scheduled and completed after it. The
clinical summary is required at creation; urgent and emergency
referrals also need at least one attached document before `send`,
routine referrals do not. Segregation of duties: the actor who
sent an internal referral cannot `accept` or `decline` it; external
answers are recorded by the sending clinic and are exempt.
`schedule` links a booked or checked-in appointment for the same
animal starting after the referral was sent, with the receiving
veterinarian when named, otherwise at the destination branch for an
internal referral; an appointment serves only one referral.
`complete` requires `--outcome` at or after the appointment start;
`decline` and `cancel` require `--reason`, and cancel works from
any non-final state (`declined`, `completed`, `cancelled` and
`expired` are final). Documents attach until the referral is final;
notes form the timeline and may be added as an addendum after
completion, but not once declined, cancelled or expired.
`awaiting` lists sent referrals emergency-first then longest
waiting, with `days_waiting`, `overdue` flags and counts by urgency
and destination covering every match. A branch with open referrals
in either direction cannot be deactivated. In strict mode these
mutations are open to any registered actor; segregation is enforced
in the domain regardless of mode.

## preference

```text
pawkeeper preference show --owner-id ID
pawkeeper preference set --owner-id ID
                      [--preferred-channel email|sms|phone|post|none]
                      [--language TAG]
                      [--marketing-opt-in | --no-marketing-opt-in]
                      [--appointment-reminders | --no-appointment-reminders]
                      [--lab-notifications | --no-lab-notifications]
                      [--quiet-hours-start HH:MM --quiet-hours-end HH:MM]
                      [--clear-quiet-hours]
```

One row per owner, merged over the current row; an owner with no row
shows the defaults (email, `en`, marketing off, appointment and lab
on, no quiet hours) with `is_default` true. Quiet hours are UTC,
overnight allowed, start and end must differ, and clearing and
setting in one call refuses.

## consent

```text
pawkeeper consent record --owner-id ID
                      --purpose marketing|appointment|lab|billing
                      --status granted|declined|revoked
                      --method verbal|written|electronic
                      [--notes TEXT] [--at ISO8601]
pawkeeper consent list --owner-id ID [--purpose PURPOSE]
pawkeeper consent check --owner-id ID --purpose PURPOSE
                     --channel email|sms|phone|post|none [--at ISO8601]
```

Consent rows are append-only; the latest per purpose is current
(`current` in listings). Re-recording the held position refuses,
only a granted consent can be revoked, and a granted consent is
withdrawn by revoking, not declining. `check` is the outbound
decision: marketing needs the opt-in and a granted consent,
transactional purposes are allowed unless declined/revoked (the
appointment/lab toggles also switch those off), preferred channel
`none` blocks everything except billing, and quiet hours defer
(`deliverable_now` false, `scheduled_after` set) rather than block.

## communication

```text
pawkeeper communication queue --owner-id ID [--animal-id ID]
                           --channel email|sms|phone|post
                           --purpose marketing|appointment|lab|billing
                           [--subject TEXT] --body TEXT
                           [--related-entity TEXT --related-id ID]
                           [--at ISO8601]
pawkeeper communication record-inbound (same options as queue)
pawkeeper communication list [--owner-id ID] [--animal-id ID]
                          [--channel CHANNEL] [--direction outbound|inbound]
                          [--purpose PURPOSE] [--status STATUS] [--limit N]
pawkeeper communication show ID
pawkeeper communication mark-sent ID [--at ISO8601]
pawkeeper communication mark-delivered ID [--at ISO8601]
pawkeeper communication mark-failed ID --failure-reason TEXT [--at ISO8601]
pawkeeper communication summary [--owner-id ID]
pawkeeper communication stale [--older-than-hours N] [--as-of ISO8601]
                           [--limit N]
```

Queueing runs the `consent check` decision: a blocked purpose
refuses with its reason, and a message queued in quiet hours carries
`scheduled_after` and cannot be marked sent before it. Inbound
messages always record, as `received`. Delivery moves
`queued -> sent -> delivered`, `failed` from queued or sent always
with `--failure-reason`; final states do not move. An animal named
must belong to the owner, and `--related-entity`/`--related-id` come
together or not at all. `summary` counts by purpose and status in
SQL, zeros included; `stale` lists queued messages past the
threshold whose quiet-hours deferral is over. Pawkeeper records
messages, it does not send them. In strict mode these mutations are
open to any registered actor.

## medicine

```text
pawkeeper medicine add --sku SKU --name NAME --unit UNIT [--controlled]
                    [--reorder-level N]
pawkeeper medicine list [--low-stock-only] [--branch CODE]
pawkeeper medicine set-supplier --sku SKU (--supplier CODE | --clear)
pawkeeper medicine receive --sku SKU --lot LOT --expires-on YYYY-MM-DD
                        --quantity N [--reason TEXT] [--witness NAME]
                        [--branch CODE]
pawkeeper medicine dispense --sku SKU --quantity N --animal-id ID
                         [--visit-id ID] [--reason TEXT] [--witness NAME]
                         [--branch CODE]
pawkeeper medicine adjust --sku SKU --lot LOT --delta N
                       --kind adjust|waste|return --reason TEXT
                       [--witness NAME] [--branch CODE]
pawkeeper medicine transfer --sku SKU --quantity N
                         --from-branch CODE --to-branch CODE
                         [--reason TEXT] [--witness NAME]
pawkeeper medicine batches --sku SKU [--branch CODE]
pawkeeper medicine expiring --within-days N [--branch CODE]
pawkeeper medicine history --sku SKU [--limit N]
pawkeeper medicine register [--sku SKU] [--branch CODE] [--limit N]
```

`set-supplier` points a medicine at its preferred (active)
supplier or clears the link; medicine rows carry
`preferred_supplier_id` and `preferred_supplier_code`. In strict
mode it needs a manager (or admin). Dispensing is FEFO and all-or-nothing against unexpired stock at one
branch: the `--branch` named, else the branch of the `--visit-id`
visit, else `MAIN`; an explicit branch that contradicts the visit
refuses. A lot is unique per branch, so the same lot can be held at
two sites. Receiving already-expired stock refuses. Controlled
medicines require a witness different from the actor on every
movement, transfers included; the register lists those movements with
running balances and branch codes. A transfer draws FEFO from the
source branch into same-lot, same-expiry batches at the destination,
writing `transfer_out` and `transfer_in` movements in one transaction;
expired stock never transfers.


## pharmacy

```text
pawkeeper pharmacy prescribe --animal-id ID --prescriber-id STAFF_ID
                          --sku SKU --dose-instructions TEXT
                          --quantity N --expires-on YYYY-MM-DD
                          [--repeats N] [--quantity-per-day N]
                          [--branch CODE] [--schedule-id ID]
                          [--issued-at ISO8601] [--warnings TEXT]
                          [--notes TEXT]
pawkeeper pharmacy list [--animal-id ID] [--branch CODE] [--sku SKU]
                     [--prescriber-id ID]
                     [--status active|completed|cancelled|expired]
                     [--limit N]
pawkeeper pharmacy show ID
pawkeeper pharmacy cancel ID --reason TEXT [--cancelled-at ISO8601]
pawkeeper pharmacy dispense ID --dispensed-by STAFF_ID [--quantity N]
                         [--dispensed-at ISO8601] [--witness NAME]
                         [--label-printed|--no-label-printed]
                         [--refill-request-id ID] [--notes TEXT]
pawkeeper pharmacy events [--prescription-id ID] [--animal-id ID]
                       [--branch CODE] [--sku SKU] [--limit N]
pawkeeper pharmacy label EVENT_ID
pawkeeper pharmacy refill-request ID --requested-by TEXT
                               --channel phone|in_person|email|portal
                               [--requested-at ISO8601] [--quantity N]
                               [--notes TEXT]
pawkeeper pharmacy refill-list [--prescription-id ID]
                            [--status pending|approved|refused]
                            [--limit N]
pawkeeper pharmacy refill-approve ID --decided-by STAFF_ID
                                  [--decided-at ISO8601] [--reason TEXT]
pawkeeper pharmacy refill-refuse ID --decided-by STAFF_ID --reason TEXT
                                 [--decided-at ISO8601]
pawkeeper pharmacy refill-due [--as-of YYYY-MM-DD] [--within-days N]
                           [--branch CODE] [--limit N]
pawkeeper pharmacy branch-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper pharmacy medicine-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper pharmacy prescriber-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
```

A prescription authorises `--quantity` per fill plus `--repeats`
further fills of the same quantity, so dispensing can never pass
`quantity * (repeats + 1)` in total or the per-fill quantity at
once; dispensing the last of the authorised total completes it.
`expired` is derived from `--expires-on`, never stored, and an
expired, cancelled or completed prescription - or a deceased animal
- refuses a fill. The branch defaults to the prescriber's home
branch and its stock fills the prescription FEFO through the same
movement ledger as `medicine dispense`, in the same transaction as
the dispensing event and its batch snapshot lines; controlled
medicines need a `--witness` different from the actor, and the
closed-period sign-off guard applies. `--schedule-id` links a
chronic medication schedule for the same animal and medicine.
`dispense` and `label` print the deterministic dispensing label
(animal, owner, medicine, dose, warnings, batch lots and expiries,
repeats remaining after the fill); reprinting an old fill's label
reproduces it exactly. `--no-label-printed` records a fill whose
label was not printed, which the quality registry flags.

A refill request is a client's ask over a named channel, at most
one pending per prescription; approval is a veterinarian's act and
does not itself dispense - the fill links it with
`--refill-request-id`. `refill-due` lists active prescriptions
running out within `--within-days` (default 7) of `--as-of`: judged
by the last fill's supply at `--quantity-per-day` (`due_basis`
`supply`), the issue date before any fill (`first_fill`), or the
prescription expiry when no daily quantity was prescribed
(`expiry`); a linked schedule carries its 30-day adherence percent
and an `adherence_gap` flag below 80%. The summaries count
prescriptions issued in the period and fills against them dispensed
in the period, zeroes included per branch and medicine; the
prescriber summary is per veterinarian. In strict mode `prescribe`,
`cancel`, `refill-approve` and `refill-refuse` are
veterinarian-only and `dispense` is veterinarian-or-nurse (admin
aside); `refill-request` is open to any registered actor and the
lists/summaries are reads. Unexpired active prescriptions block
branch deactivation. Prescriptions, dispensing events, batch lines
and refill requests export for the record only.

## estimate

```text
pawkeeper estimate create --animal-id ID --title TEXT
                       --valid-until YYYY-MM-DD [--branch CODE]
                       [--discount AMOUNT] [--tax-rate-bps N]
                       [--deposit AMOUNT | --deposit-percent-bps N]
                       [--notes TEXT]
pawkeeper estimate list [--animal-id ID] [--owner-id ID] [--branch CODE]
                     [--status draft|sent|accepted|declined|superseded|expired]
                     [--created-by NAME] [--limit N]
pawkeeper estimate show ID
pawkeeper estimate document ID
pawkeeper estimate add-line ID [--description TEXT] [--price-code CODE]
                            [--medicine-sku SKU] [--quantity N]
                            [--unit-price AMOUNT]
pawkeeper estimate remove-line ID --line-id ID
pawkeeper estimate update ID [--title TEXT] [--valid-until YYYY-MM-DD]
                          [--discount AMOUNT] [--tax-rate-bps N]
                          [--deposit AMOUNT | --deposit-percent-bps N]
                          [--clear-deposit] [--notes TEXT]
pawkeeper estimate send ID [--sent-at ISO8601]
pawkeeper estimate consent ID --accepted-by TEXT
                           --channel in_person|phone|email|portal
                           [--recorded-at ISO8601] [--consent-text TEXT]
                           [--consent-text-version TEXT] [--notes TEXT]
pawkeeper estimate accept ID [--decided-at ISO8601]
pawkeeper estimate decline ID --reason TEXT [--decided-at ISO8601]
pawkeeper estimate revise ID [--title TEXT] [--valid-until YYYY-MM-DD]
                          [--notes TEXT]
pawkeeper estimate convert ID [--converted-at ISO8601]
pawkeeper estimate deposit ID --amount AMOUNT
                           --method cash|card|transfer|other
                           [--reference TEXT] [--paid-at ISO8601]
pawkeeper estimate expiring [--as-of YYYY-MM-DD] [--within-days N]
                         [--branch CODE] [--limit N]
pawkeeper estimate variance [--branch CODE] [--limit N]
pawkeeper estimate pipeline [--branch CODE]
pawkeeper estimate branch-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper estimate creator-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
```

An estimate prices one animal's proposed treatment at one branch;
the client is derived from the animal. Money is integer cents with
the invoice conventions: a discount and a tax rate in basis points
on the subtotal, totals derived in SQL by the `estimate_totals`
view. A deposit is a fixed amount or a percentage of the total in
basis points, never both, and deposit payments are recorded against
the estimate itself (capped at the deposit due) because no invoice
exists yet to pay against; they do not move onto the invoice at
conversion, and `variance` names them beside the invoice actuals.
Lines price like invoice lines (a price code snapshots the list
price, or description plus unit price) or reference a medicine by
SKU, whose name defaults the description while the unit price is
still named. Lines and terms change only in draft (`add-line`,
`remove-line`, `update`); `send` freezes them, and `revise`
supersedes a draft or sent estimate with a new draft copy - the
original keeps its history and points at its replacement. A sent
estimate past `--valid-until` reads `expired` (derived, never
stored). `consent` records the client's agreement - who, which
channel, and the exact consent text (standard wording naming the
estimate, animal, total and validity, or `--consent-text`) with its
version and SHA-256 hash, one per estimate and only within
validity. `accept` requires that consent and a decision date within
validity; `decline` requires a reason and refuses once consent is
recorded. `convert` creates the draft invoice through the billing
path, copying every line at its estimated price in one transaction,
exactly once. `expiring` lists sent estimates ending within
`--within-days` (default 7) of `--as-of`; the summaries report
decided counts and acceptance rate (accepted over decided, `null`
when nothing is decided) per branch and per creator over an
optional creation period, zeroes included. A deceased animal
refuses a new estimate, and open estimates block branch
deactivation. In strict mode `deposit` is cashier-or-manager
(admin aside); the other mutations are open to any registered actor
and the lists/reports are reads. Estimates, lines and consents
export for the record only.

## equipment

```text
pawkeeper equipment add --name TEXT
                     --category anaesthesia|imaging|lab|surgical|
                                sterilisation|monitoring|other
                     --acquired-on YYYY-MM-DD [--branch CODE]
                     [--room-id ID] [--manufacturer TEXT] [--model TEXT]
                     [--serial-number TEXT] [--warranty-until YYYY-MM-DD]
                     [--location TEXT]
                     [--storage-min-c DECIMAL --storage-max-c DECIMAL]
                     [--notes TEXT]
pawkeeper equipment list [--branch CODE] [--category CATEGORY]
                      [--status in_service|out_of_service|retired]
                      [--room-id ID] [--search TEXT] [--limit N]
pawkeeper equipment show ID
pawkeeper equipment update ID [--name TEXT] [--manufacturer TEXT]
                           [--model TEXT] [--serial-number TEXT]
                           [--warranty-until YYYY-MM-DD | --clear-warranty]
                           [--room-id ID | --clear-room]
                           [--location TEXT]
                           [--storage-min-c DECIMAL --storage-max-c DECIMAL
                            | --clear-storage-range]
                           [--notes TEXT]
pawkeeper equipment out-of-service ID --reason TEXT
pawkeeper equipment return-to-service ID
pawkeeper equipment retire ID --reason TEXT [--retired-at ISO8601]
pawkeeper equipment schedule-add --asset-id ID
                              --task-type service|calibration|
                                          safety_test|cleaning
                              --interval-days N
                              [--first-due-on YYYY-MM-DD |
                               --last-done-on YYYY-MM-DD]
                              [--notes TEXT]
pawkeeper equipment schedule-list [--asset-id ID] [--branch CODE]
                               [--task-type TYPE] [--active-only]
                               [--limit N]
pawkeeper equipment schedule-deactivate ID
pawkeeper equipment record-add --asset-id ID
                            --result pass|fail|conditional
                            [--task-type TYPE] [--schedule-id ID]
                            [--performed-by-staff-id ID |
                             --external-provider TEXT]
                            [--performed-at ISO8601] [--cost AMOUNT]
                            [--certificate-reference TEXT]
                            [--next-due-override YYYY-MM-DD]
                            [--notes TEXT]
pawkeeper equipment record-list [--asset-id ID] [--branch CODE]
                             [--task-type TYPE] [--result RESULT]
                             [--schedule-id ID]
                             [--from YYYY-MM-DD] [--to YYYY-MM-DD]
                             [--limit N]
pawkeeper equipment fault-report --asset-id ID --reported-by-staff-id ID
                              --severity low|medium|high|critical
                              --description TEXT [--reported-at ISO8601]
pawkeeper equipment fault-list [--asset-id ID] [--branch CODE]
                            [--status open|in_progress|resolved]
                            [--severity SEVERITY] [--limit N]
pawkeeper equipment fault-start ID
pawkeeper equipment fault-resolve ID --resolved-by-staff-id ID
                               --resolution TEXT [--resolved-at ISO8601]
pawkeeper equipment temp-log --asset-id ID --recorded-by-staff-id ID
                          --temperature-c DECIMAL [--recorded-at ISO8601]
                          [--notes TEXT]
pawkeeper equipment temp-list [--asset-id ID] [--branch CODE]
                           [--excursions-only]
                           [--from YYYY-MM-DD] [--to YYYY-MM-DD]
                           [--limit N]
pawkeeper equipment excursions [--asset-id ID] [--branch CODE]
                            [--from YYYY-MM-DD] [--to YYYY-MM-DD]
                            [--limit N]
pawkeeper equipment temp-summary [--branch CODE]
pawkeeper equipment overdue [--branch CODE] [--task-type TYPE]
                         [--category CATEGORY] [--as-of YYYY-MM-DD]
                         [--limit N]
pawkeeper equipment due [--branch CODE] [--task-type TYPE]
                     [--within-days N] [--as-of YYYY-MM-DD] [--limit N]
pawkeeper equipment calibration-due [--branch CODE] [--within-days N]
                                 [--as-of YYYY-MM-DD] [--limit N]
pawkeeper equipment warranty-expiring [--branch CODE] [--within-days N]
                                   [--as-of YYYY-MM-DD] [--limit N]
pawkeeper equipment asset-summary [--as-of YYYY-MM-DD]
pawkeeper equipment category-summary [--as-of YYYY-MM-DD]
pawkeeper equipment fault-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
                               [--as-of YYYY-MM-DD]
pawkeeper equipment fault-category-summary [--from YYYY-MM-DD]
                                        [--to YYYY-MM-DD]
                                        [--as-of YYYY-MM-DD]
pawkeeper equipment cost-summary [--from YYYY-MM-DD] [--to YYYY-MM-DD]
pawkeeper equipment cost-category-summary [--from YYYY-MM-DD]
                                       [--to YYYY-MM-DD]
```

An asset is one physical machine at one branch, optionally in a
room at that branch (naming a room without `--branch` means the
room's branch). Its serial number, when recorded, is unique across
the network: one physical unit, one register entry. Cold-chain
assets carry a storage range in exact tenths of a degree (both
bounds or neither); only they take temperature logs, and each log
snapshots the range in force, so `in_range`/`excursion` judge the
reading against the range at log time. `update` amends register
details (`None` leaves a field alone, an empty string clears a
text field, warranty/room/range clear by flag); a retired asset is
a closed record.

One active schedule per asset and task type. The first due date is
named, or derives from `--last-done-on` (or acquisition) plus the
interval; after that `next_due_on` derives in SQL from the last
done date and any `--next-due-override` on the latest record, never
stored. A record names exactly one performer (staff or external
provider); answering a schedule inherits its task type. A
calibration or safety test that does not fail must name its
certificate, and an override belongs only to a passing or
conditional scheduled act. `fail` takes the asset out of service
until a later `pass` returns it; `conditional` advances the
schedule but moves the asset neither way. A critical fault also
takes an in-service asset out, and resolving it does not return
it - that needs a passing record, so `return-to-service` refuses
while a critical fault is open or the latest record failed.
Retiring refuses while faults are open, closes the asset's
schedules, and a retired asset takes no new schedules, records,
faults or temperature logs. Fault downtime derives from the
reported and resolved instants; an open fault has an age, bucketed
in the fault summaries, not a downtime.

`overdue` lists active schedules past their due date at `--as-of`
(due today is due, not overdue) with `days_overdue`; `due` looks
ahead `--within-days` (default 30) including the overdue with
negative `days_until_due`; `calibration-due` narrows that to
calibration of imaging and lab kit. `warranty-expiring` lists
non-retired assets whose warranty ends within the window (default
90 days). The summaries report per branch and per category with
zeroes included: assets by status with open/critical faults and
overdue schedules, faults by status/severity with ageing buckets
and downtime, and maintenance cost (integer cents, formatted
twins) over an optional performed-date period. In-service assets
block branch deactivation. In strict mode `add`, `update`,
`retire`, `return-to-service`, `schedule-add` and
`schedule-deactivate` need a manager and `record-add` a
veterinarian, nurse or manager (admin aside); `out-of-service`,
`fault-report`, `fault-start`, `fault-resolve` and `temp-log` are
open to any registered actor, and the lists/reports are reads.
Assets, schedules, records, fault reports and temperature logs
export for the record only.

## registration

```text
pawkeeper registration add --staff-id ID --body TEXT --number TEXT
                        --registered-on YYYY-MM-DD --renews-on YYYY-MM-DD
                        [--status active|lapsed|suspended]
                        [--status-reason TEXT]
pawkeeper registration list [--staff-id ID] [--status STATUS] [--body TEXT]
                         [--branch CODE] [--limit N]
pawkeeper registration show ID
pawkeeper registration status ID --status active|lapsed|suspended
                           [--status-reason TEXT]
pawkeeper registration renew ID --renews-on YYYY-MM-DD
pawkeeper registration overdue [--as-of YYYY-MM-DD] [--branch CODE] [--limit N]
pawkeeper registration expiring [--within-days N] [--as-of YYYY-MM-DD]
                             [--branch CODE] [--limit N]
pawkeeper registration branch-summary [--as-of YYYY-MM-DD]
```

One row is one staff member's standing with one professional body
(the body is free text; practices answer to different regulators).
The registration number is unique per body across the network, and
at most one registration per staff member and body is active at a
time. `renews-on` must follow `registered-on`; a suspended
registration requires a reason and an active one carries none.
`renew` moves the renewal date forward (to a future date) and
reactivates a lapsed registration, but never a suspended one -
record the body's reinstatement with `status` first. `overdue`
lists active/lapsed registrations of active staff past renewal
with `days_overdue`; `expiring` lists active registrations
renewing within `--within-days` (default 90) with
`days_until_renewal`; `branch-summary` counts standing per branch,
zeroes included. Standing is reported, not used to block clinical
commands - the actor name is attribution, not identity - so the
quality checks flag lapsed/suspended staff and recent clinical
activity by them instead. In strict mode `add`, `status` and
`renew` need a manager (or admin); the lists are reads.
Registrations export for the record only.

## cpd

```text
pawkeeper cpd record --staff-id ID --title TEXT --provider TEXT
                  --completed-on YYYY-MM-DD --hours DECIMAL
                  --category clinical|management|welfare|other
                  [--evidence-reference TEXT]
pawkeeper cpd list [--staff-id ID] [--category CATEGORY] [--year YYYY]
                [--branch CODE] [--limit N]
pawkeeper cpd show ID
pawkeeper cpd requirement-set --role veterinarian|nurse|receptionist
                           --year YYYY --target-hours DECIMAL
pawkeeper cpd requirement-list [--year YYYY] [--role ROLE] [--limit N]
pawkeeper cpd summary [--year YYYY] [--branch CODE]
pawkeeper cpd shortfall [--year YYYY] [--branch CODE]
pawkeeper cpd category-summary [--year YYYY] [--branch CODE]
```

A record is one completed learning activity; hours are exact
tenths (one decimal place, at most 100 per activity) presented as
both `hours_tenths` and decimal `hours`, with an optional evidence
reference for audit. A requirement is the target hours for a role
in a calendar year (at most 1000); setting one again corrects it
in place, audited. `summary` judges every active staff member
against their role target for the year (default the current year),
zero-record staff included, with per-category tenths; no
requirement row means `target_hours: null`, never an assumed
target. `shortfall` names only staff a target binds who are below
it, worst first. `category-summary` reports records, people and
hours per category, zeroes included. In strict mode
`requirement-set` needs a manager (or admin), `record` is open to
any registered actor, and the reports are reads. CPD records and
requirements export for the record only.

## health-plan

```text
pawkeeper health-plan add --code CODE --name NAME --monthly-price DECIMAL
                       --term-months N [--vaccinations N]
                       [--health-checks N] [--parasite-treatments N]
                       [--dental-discount-percent N] [--branch CODE]
pawkeeper health-plan list [--branch CODE] [--active-only] [--limit N]
pawkeeper health-plan show ID
pawkeeper health-plan deactivate ID
pawkeeper health-plan activate ID
pawkeeper health-plan summary [--as-of YYYY-MM-DD] [--branch CODE]
```

A plan is a subscription wellness product priced monthly in
integer cents for a term of whole months (1-60). Included counts
are per term year; the dental discount percent applies while an
enrolment runs. A plan belongs to one branch or, with no
`--branch`, sells network-wide; `list --branch CODE` answers what
that branch can sell, network-wide plans included. There is no
price or entitlement editing - enrolments already sold keep their
terms - so retire a plan with `deactivate` and create its
successor. `summary` reports every plan's enrolments by status
(completed derived from the term end at `--as-of`), animals, due,
collected and arrears money and usage records, zero rows
included; a branch filter counts only that branch's enrolments.
In strict mode `add`, `deactivate` and `activate` need a manager
(or admin); the lists are reads. Plans export for the record
only.

## plan-enrolment

```text
pawkeeper plan-enrolment add --animal-id ID --plan-id ID
                          [--started-on YYYY-MM-DD] [--branch CODE]
                          [--payment-method-note TEXT]
pawkeeper plan-enrolment list [--animal-id ID] [--plan-id ID]
                           [--status STATUS] [--branch CODE] [--limit N]
pawkeeper plan-enrolment show ID
pawkeeper plan-enrolment pause ID
pawkeeper plan-enrolment resume ID
pawkeeper plan-enrolment cancel ID --reason TEXT --settlement-note TEXT
                             [--cancelled-on YYYY-MM-DD]
pawkeeper plan-enrolment entitlements ID [--as-of YYYY-MM-DD]
pawkeeper plan-enrolment use ID --type vaccination|health_check|parasite_treatment
                          [--used-on YYYY-MM-DD]
                          [--linked-record-reference TEXT] [--value DECIMAL]
pawkeeper plan-enrolment usage [--enrolment-id ID] [--type TYPE] [--limit N]
pawkeeper plan-enrolment arrears [--as-of YYYY-MM-DD] [--branch CODE] [--limit N]
pawkeeper plan-enrolment renewal-due [--within-days N] [--as-of YYYY-MM-DD]
                                  [--branch CODE] [--limit N]
pawkeeper plan-enrolment branch-summary [--as-of YYYY-MM-DD]
pawkeeper plan-enrolment revenue --from YYYY-MM-DD --to YYYY-MM-DD
                              [--branch CODE]
```

Enrolling snapshots the monthly price, derives the term end (the
day before the term anniversary) and generates the whole monthly
payment schedule in one transaction; due dates anchor on the
start day and clamp in short months without drifting. One open
enrolment per animal: a previous term that has ended is swept to
`completed` (audited) to make room, a term still running refuses
the enrolment, and a deceased animal cannot enrol. A branch plan
enrols at its own branch only; a network-wide plan enrols at
`--branch` or MAIN. Presented `status` derives `completed` from
the term end, with `stored_status` beside it. Pausing freezes
entitlement use but neither the schedule nor the term end.
Cancelling requires the reason and the settlement note agreed
with the client; `paid_to_date`, `value_used` and
`settlement_variance` are derived from payments and usage, never
typed in. `use` consumes one included item inside the term,
refusing once the term year's count is exhausted; `--value` is
the list value consumed, for the settlement figures.
`entitlements` shows included, used and remaining for the term
year containing `--as-of`. `arrears` lists unpaid instalments
past due on open enrolments with `days_overdue`; a cancelled
enrolment's schedule is covered by its settlement, not arrears.
`renewal-due` lists open terms ending within the window,
including the already-ended backlog with negative
`days_until_end`. `branch-summary` is the per-branch counterpart
of `health-plan summary`; `revenue` separates what fell due in
the period from what was collected in it, per branch, zeroes
included. In strict mode `cancel` needs a manager (or admin);
`add`, `pause`, `resume` and `use` are open to any registered
actor, and the reports are reads. Enrolments and usage export
for the record only.

## plan-payment

```text
pawkeeper plan-payment list [--enrolment-id ID]
                         [--status scheduled|due|overdue|paid]
                         [--branch CODE] [--limit N]
pawkeeper plan-payment show ID
pawkeeper plan-payment pay ID [--paid-on YYYY-MM-DD] [--method TEXT]
                           [--reference TEXT]
```

One row is one monthly instalment of an enrolment's schedule.
Status is derived from the due and paid dates at read time, never
stored. `pay` settles exactly one instalment for its full
scheduled amount, audited; part-payments and waivers belong on
an invoice, not silently on the schedule. In strict mode `pay`
needs a cashier or manager (or admin); the lists are reads.
Payments export for the record only.


## complaint

```text
pawkeeper complaint add --owner-id ID [--animal-id ID]
                     --category clinical|billing|communication|facilities|other
                     --description TEXT
                     [--channel phone|email|in_person|letter|online|other]
                     [--severity low|medium|high|critical]
                     [--received-at ISO-8601] [--assigned-to STAFF-ID]
                     [--branch CODE]
pawkeeper complaint list [--owner-id ID] [--animal-id ID]
                      [--status STATUS] [--category CATEGORY]
                      [--severity SEVERITY] [--assigned-to STAFF-ID]
                      [--branch CODE] [--limit N]
pawkeeper complaint show ID
pawkeeper complaint assign ID --staff-id ID
pawkeeper complaint acknowledge ID [--at ISO-8601]
pawkeeper complaint investigate ID [--at ISO-8601]
pawkeeper complaint escalate ID [--reason TEXT] [--at ISO-8601]
pawkeeper complaint respond ID --resolution TEXT [--at ISO-8601]
pawkeeper complaint close ID [--goodwill DECIMAL]
pawkeeper complaint ack-overdue [--as-of YYYY-MM-DD] [--branch CODE] [--limit N]
pawkeeper complaint response-overdue [--as-of YYYY-MM-DD] [--branch CODE]
                                  [--limit N]
pawkeeper complaint escalated [--as-of YYYY-MM-DD] [--branch CODE] [--limit N]
pawkeeper complaint repeat-clients [--min-count N]
                                [--from YYYY-MM-DD --to YYYY-MM-DD]
                                [--branch CODE] [--limit N]
pawkeeper complaint branch-summary [--as-of YYYY-MM-DD]
                                [--from YYYY-MM-DD --to YYYY-MM-DD]
pawkeeper complaint category-summary [--from YYYY-MM-DD --to YYYY-MM-DD]
                                  [--branch CODE]
pawkeeper complaint severity-summary [--from YYYY-MM-DD --to YYYY-MM-DD]
                                  [--branch CODE]
pawkeeper complaint sla-summary [--from YYYY-MM-DD --to YYYY-MM-DD]
pawkeeper complaint assignee-workload [--as-of YYYY-MM-DD] [--branch CODE]
                                   [--limit N]
```

A complaint is one client's grievance about one branch,
optionally about one of their animals (another client's animal
is refused). The acknowledgement due instant (receipt + 2 days)
and response due instant (receipt + 14 days) are derived at
intake and stored; `ack-overdue` and `response-overdue` judge
them by calendar date at `--as-of`, with `days_overdue`. The
lifecycle is received -> acknowledged -> investigating ->
responded -> closed, with `escalate` reachable from every open
state (including responded, when the client rejects the
response) and back to investigating or responded; investigating
or responding stamps the acknowledgement if it never happened,
and responding straight from received is allowed. `respond`
records the resolution; `close` may agree a `--goodwill`
gesture, and a closed complaint is immutable - every verb
refuses it. Each complaint carries the client's total complaint
count and a `repeat_client` flag at three or more;
`repeat-clients` names those clients, worst first, optionally
scoped to a receipt period. Summaries keep zero rows per branch,
category and severity. `sla-summary` reports, per branch, the
share acknowledged and responded within SLA (judging only
complaints that reached each stamp), average acknowledgement
hours and response days, the ever-escalated rate and average
goodwill per closed complaint; unstamped branches report nulls,
not flattering zeroes. `assignee-workload` ranks staff holding
complaints by open and response-overdue load, with each queue's
oldest open receipt. In strict mode `respond` and `close` need a
manager (or admin); logging, assigning, acknowledging,
investigating and escalating are open to any registered actor,
and the reports are reads. Complaints export for the record
only.

## feedback

```text
pawkeeper feedback record --owner-id ID [--animal-id ID] --rating 1-5
                       [--nps 0-10] [--comment TEXT]
                       [--visit-reference TEXT]
                       [--source in_clinic|email|sms|phone|online|other]
                       [--submitted-at ISO-8601] [--branch CODE]
pawkeeper feedback list [--owner-id ID] [--animal-id ID]
                     [--source SOURCE] [--min-rating N]
                     [--from YYYY-MM-DD --to YYYY-MM-DD]
                     [--branch CODE] [--limit N]
pawkeeper feedback show ID
pawkeeper feedback branch-summary [--from YYYY-MM-DD --to YYYY-MM-DD]
pawkeeper feedback source-summary [--from YYYY-MM-DD --to YYYY-MM-DD]
                               [--branch CODE]
pawkeeper feedback detractors [--from YYYY-MM-DD --to YYYY-MM-DD]
                           [--branch CODE] [--limit N]
pawkeeper feedback distribution [--from YYYY-MM-DD --to YYYY-MM-DD]
```

A survey is one client's verdict on one branch after a visit: a
1-5 rating always, an optional 0-10 NPS score, and the visit
named as free text (`--visit-reference`), because surveys arrive
from outside systems that do not know visit ids. Summaries
derive everything in SQL per branch and per source, zero rows
included: survey count, rating average (two places, `null` when
none), promoter (9-10), passive (7-8) and detractor (0-6)
counts, scored responses, and NPS as promoters minus detractors
over scored surveys (`null` when none scored, never a
fabricated zero). A period scopes by submission. `detractors`
lists unhappy clients to follow up - rating 1-2 or an NPS
detractor score - newest first. `distribution` spreads each
branch's surveys over the five ratings and NPS bands, with
unhappy and delighted shares. In strict mode
`record` is open to any registered actor and the summaries are
reads. Surveys export for the record only.

## incident

```text
pawkeeper incident report --reported-by STAFF-ID
                       --type medication|anaesthesia|surgical|fall|escape|equipment|other
                       --harm none|near_miss|minor|moderate|severe|death
                       --description TEXT [--contributing-factors TEXT]
                       [--animal-id ID] [--occurred-at ISO-8601]
                       [--branch CODE]
pawkeeper incident list [--status open|reviewed|actions_complete]
                     [--type TYPE] [--harm HARM] [--animal-id ID]
                     [--reported-by STAFF-ID] [--branch CODE] [--limit N]
pawkeeper incident show ID
pawkeeper incident review ID --reviewer-id STAFF-ID [--notes TEXT]
                          [--at ISO-8601]
pawkeeper incident complete ID
pawkeeper incident action-add ID --action TEXT --owner-id STAFF-ID
                              --due-on YYYY-MM-DD
pawkeeper incident action-list [--incident-id ID] [--owner-id STAFF-ID]
                            [--status open|completed] [--limit N]
pawkeeper incident action-show ID
pawkeeper incident action-complete ID [--completed-on YYYY-MM-DD]
pawkeeper incident overdue-actions [--as-of YYYY-MM-DD]
                                [--owner-id STAFF-ID] [--branch CODE]
                                [--limit N]
pawkeeper incident unreviewed [--min-days N] [--as-of YYYY-MM-DD]
                           [--branch CODE] [--limit N]
pawkeeper incident harm-summary [--from YYYY-MM-DD --to YYYY-MM-DD]
                             [--branch CODE]
pawkeeper incident type-summary [--from YYYY-MM-DD --to YYYY-MM-DD]
                             [--branch CODE]
pawkeeper incident action-workload [--as-of YYYY-MM-DD] [--branch CODE]
                                [--limit N]
pawkeeper incident review-timeliness [--from YYYY-MM-DD --to YYYY-MM-DD]
pawkeeper incident branch-summary [--as-of YYYY-MM-DD]
```

An incident is a clinical safety event at one branch, reported
by a named active staff member and graded by harm. `review` is
a second pair of eyes: for `severe` harm or a `death` the
reviewer cannot be the reporter. Corrective actions carry an
owner and a due date; `overdue-actions` lists incomplete actions
past due with `days_overdue`, and `unreviewed` lists open
incidents waiting at least `--min-days` (default 7) with
`days_open`. `complete` signs a reviewed incident's actions
complete only when none is still open, and no new action can be
added after sign-off. `harm-summary` lists every harm level in
severity order and `type-summary` every type, zeroes included; `branch-summary` counts
incidents, severe harm, stale unreviewed incidents and overdue
actions per branch. `action-workload` ranks action owners by
overdue load with on-time completion rates; `review-timeliness`
reports each branch's share reviewed within seven days, average
review days and the severe-harm break-out. In strict mode `review` and `complete` need
a manager or veterinarian (or admin); reporting, adding and
completing actions are open to any registered actor - reporting
must never wait for permission - and the lists are reads.
Incidents and actions export for the record only.


## travel-rule

```text
pawkeeper travel-rule set --country COUNTRY [--rabies|--no-rabies]
                       [--rabies-min-days N]
                       [--tapeworm|--no-tapeworm]
                       [--tapeworm-window-hours N]
                       [--exam-window-hours N] [--notes TEXT]
pawkeeper travel-rule list
pawkeeper travel-rule show --country COUNTRY
```

One destination country's entry requirements, recorded by the
operator and never seeded, because entry rules change and are
the practice's to keep current. `set` states the whole rule
(defaults: rabies required with a 21-day wait after the dose, no
tapeworm treatment, a 240-hour clinical-examination window) and
replaces any rule already recorded for the country; the country
is stored upper-case. The tapeworm window (1-720 hours) is
required exactly when tapeworm treatment is, and the rabies wait
(0-365 days) must be 0 when rabies is not required. In strict
mode `set` needs a manager (or admin); `list` and `show` are
reads. Rules export for the record only.

## travel-certificate

```text
pawkeeper travel-certificate add --animal-id ID --destination COUNTRY
                              --travel-on YYYY-MM-DD
                              [--vaccination-id ID] [--notes TEXT]
                              [--branch CODE]
pawkeeper travel-certificate list [--animal-id ID] [--owner-id ID]
                               [--status draft|issued|used|cancelled|expired]
                               [--destination COUNTRY] [--branch CODE]
                               [--limit N]
pawkeeper travel-certificate show ID
pawkeeper travel-certificate update ID [--destination COUNTRY]
                                    [--travel-on YYYY-MM-DD]
                                    [--vaccination-id ID] [--notes TEXT]
pawkeeper travel-certificate record-exam ID --veterinarian-id ID [--at ISO-8601]
pawkeeper travel-certificate record-tapeworm ID --staff-id ID [--at ISO-8601]
pawkeeper travel-certificate readiness ID [--as-of YYYY-MM-DD]
pawkeeper travel-certificate issue ID --veterinarian-id ID
                                   --certificate-number TEXT [--at ISO-8601]
pawkeeper travel-certificate use ID [--at ISO-8601]
pawkeeper travel-certificate cancel ID --reason TEXT [--at ISO-8601]
pawkeeper travel-certificate expiring [--as-of YYYY-MM-DD] [--within-days N]
                                   [--branch CODE] [--limit N]
pawkeeper travel-certificate drafts-soon [--as-of YYYY-MM-DD] [--within-days N]
                                   [--branch CODE] [--limit N]
pawkeeper travel-certificate branch-summary [--as-of YYYY-MM-DD]
pawkeeper travel-certificate destination-summary [--as-of YYYY-MM-DD]
                                              [--branch CODE]
pawkeeper travel-certificate vet-summary [--as-of YYYY-MM-DD]
```

A certificate is one living animal's journey to one destination.
The client is derived from the animal, the microchip number is
snapshotted from the animal record, and the rabies dose relied
on is `--vaccination-id` (this animal's rabies vaccination) or
the latest rabies dose administered on or before the travel
date, its dates snapshotted beside it. A draft gathers its
clinical-examination stamp (a veterinarian) and tapeworm stamp;
re-stamping corrects a draft, and `update` revises destination,
travel date or notes while re-snapshotting chip and rabies dose
from the record. `readiness` judges the draft against the
destination rule and names every unmet requirement - no rule, a
deceased animal, a missing or mismatched microchip, rabies cover
absent, inside the destination's wait or expired by travel, an
examination or tapeworm treatment outside its window (measured
back from the start of the travel day, UTC), or a travel date
already past - exiting 1 while any is unmet. `issue` re-runs
readiness at the issue date and refuses with the unmet codes;
the certificate number is unique. An issued certificate is
immutable: `use` marks it used for the journey (not after the
travel date) and `cancel` cancels a draft or issued certificate
with the reason kept. Expiry is derived, never stored: an issued
certificate past its travel date reads as `expired` in
`effective_status` and the `--status expired` filter.
`expiring` lists issued certificates travelling within
`--within-days` (default 30) of `--as-of`, and `drafts-soon`
the still-unissued drafts travelling within 7 days by default; summaries keep zero
rows per branch, per destination (every country with a rule
or a certificate) and per issuing veterinarian, with expired
and upcoming counts judged at
`--as-of`. In strict mode `issue` and `record-exam` need a
veterinarian, `record-tapeworm` a veterinarian or nurse,
`cancel` a manager or veterinarian (or admin for each); adding,
updating and using are open to any registered actor, and the
reports are reads. Certificates export for the record only.

## supplier

```text
pawkeeper supplier add --code CODE --name NAME [--email EMAIL]
                    [--phone PHONE] [--lead-time-days N]
pawkeeper supplier list [--active-only]
pawkeeper supplier deactivate CODE
```

A supplier is reference data identified by a short unique code
(upper-cased), with optional contact details and a lead time of
0-365 days (default 0) that reorder generation plans around.
Deactivating refuses while the supplier still has open purchase
orders (draft through partially received). In strict mode `add` and
`deactivate` need a manager (or admin); `list` is a read.

## purchase-order

```text
pawkeeper purchase-order create --supplier CODE [--branch CODE]
                             [--expected-on YYYY-MM-DD] [--notes TEXT]
pawkeeper purchase-order add-line ID --sku SKU --quantity N
                               --unit-cost DECIMAL
pawkeeper purchase-order remove-line ID --sku SKU
pawkeeper purchase-order list [--status STATUS] [--supplier CODE]
                           [--branch CODE] [--limit N]
pawkeeper purchase-order show ID
pawkeeper purchase-order submit ID
pawkeeper purchase-order approve ID
pawkeeper purchase-order cancel ID [--reason TEXT]
pawkeeper purchase-order receive ID --sku SKU --lot LOT
                              --expires-on YYYY-MM-DD --quantity N
                              [--witness NAME]
pawkeeper purchase-order reorder [--branch CODE] [--supplier CODE]
pawkeeper purchase-order generate --supplier CODE --unit-cost DECIMAL
                               [--branch CODE]
                               [--expected-on YYYY-MM-DD] [--notes TEXT]
```

An order belongs to one active supplier and one active branch and
moves `draft -> submitted -> approved -> partially_received ->
received`, or to `cancelled` before any goods arrive. Lines (one per
medicine, quantity 1-1000000, positive unit cost in exact cents) are
added and removed only in draft; submitting an empty draft refuses.
The approver must differ from both the creator and the submitter,
in every mode. `receive` takes one line at a time into a named lot
with an expiry strictly in the future, through the stock movement
ledger (controlled medicines need a witness distinct from the
actor); receiving more than the line has outstanding refuses the
whole receipt and writes nothing, and the status derives from the
lines after each receipt. Header totals (`total_cents`,
`received_cents`, `outstanding_cents`, plus formatted twins) are
derived in SQL from the lines.

`reorder` is per branch (every active branch when `--branch` is
omitted): a medicine with a reorder level set appears when its
usable (unexpired) on-hand at the branch is at or below that level,
with `suggested_quantity = max(0, 2 * reorder_level - on_hand -
on_order)`, where on-order nets the outstanding quantity of open
orders (draft through partially received) at that branch. Rows
carry the preferred supplier code and lead time when set.
`generate` drafts an order for one supplier's preferred medicines
with a positive suggestion at one branch (default `MAIN`), applying
`--unit-cost` as the estimated cost of every line and defaulting
`--expected-on` to today plus the supplier's lead time; when
nothing is suggested it refuses rather than drafting an empty
order, and the new draft itself counts as on-order so generating
twice does not duplicate it. In strict mode `approve` and `cancel`
need a manager (or admin), `receive` a veterinarian, nurse or
manager, and the remaining mutations any registered actor; `list`,
`show` and `reorder` are reads.

## stock-count

```text
pawkeeper stock-count start --counted-on YYYY-MM-DD [--branch CODE]
pawkeeper stock-count list [--status open|completed|cancelled]
                        [--branch CODE] [--limit N]
pawkeeper stock-count lines ID
pawkeeper stock-count record ID --sku SKU --lot LOT --quantity N
pawkeeper stock-count complete ID [--witness NAME]
pawkeeper stock-count cancel ID
```

Starting a count snapshots expected quantities for every batch at the
branch (one open count per branch at a time, so sites can count
concurrently). Recording never changes stock; completing
applies one `adjust` movement per variance in a single transaction and
refuses while any batch is uncounted. Controlled variances need a
witness distinct from the actor.

## controlled

```text
pawkeeper controlled register --from YYYY-MM-DD --to YYYY-MM-DD
                           [--sku SKU] [--branch CODE]
pawkeeper controlled witness-audit --from YYYY-MM-DD --to YYYY-MM-DD
                                [--sku SKU] [--branch CODE]
pawkeeper controlled waste --from YYYY-MM-DD --to YYYY-MM-DD
                        [--sku SKU] [--branch CODE]
pawkeeper controlled activity --from YYYY-MM-DD --to YYYY-MM-DD
                           [--sku SKU] [--branch CODE]
pawkeeper controlled export --from YYYY-MM-DD --to YYYY-MM-DD
                         --format csv|json --out PATH
                         [--sku SKU] [--branch CODE]
pawkeeper controlled verify --in PATH --format csv|json
pawkeeper controlled investigation-open --sku SKU --note TEXT
                                     [--variance-units N]
                                     [--stock-count-id ID] [--branch CODE]
pawkeeper controlled investigation-list [--status STATUS] [--sku SKU]
                                     [--branch CODE] [--limit N]
pawkeeper controlled investigation-show ID
pawkeeper controlled investigation-start ID
pawkeeper controlled investigation-note ID --note TEXT
pawkeeper controlled investigation-escalate ID --reason TEXT
pawkeeper controlled investigation-resolve ID --resolution TEXT
pawkeeper controlled signoff --sku SKU --counted-quantity N
                          --counted-by NAME --unit-price DECIMAL
                          --period-start YYYY-MM-DD
                          --period-end YYYY-MM-DD [--branch CODE]
pawkeeper controlled signoffs [--sku SKU] [--branch CODE] [--limit N]
```

The audit surface over the controlled-drug register. `register`
extracts a period's entries per branch and medicine with a balance
proof recomputed in SQL (opening + movements = closing); breaks in
the recorded per-batch balance chain and batches disagreeing with
their last recorded balance are typed findings. `witness-audit`
flags every controlled movement without a witness distinct from the
actor, surgery administrations included, plus administered drugs
with no matching stock movement. `waste` totals wasted units by
reason and witness and lists expired stock still on hand at the
period end. `activity` reports actor/witness patterns for human
review at fixed thresholds - the same actor/witness pair on 5 or
more movements, 3 or more movements outside 06:00-22:00 UTC by one
actor, or one witness covering at least 80% of an actor's 5 or more
movements; a pattern is a prompt to look, never an accusation. Any
audit command with findings exits 1 (a negative answer), as does a
failed `verify`; unusable input exits 2.

`export` writes the register extract (manager-only in strict mode)
with a SHA-256 hash chain over its entries: each entry's
`chain_hash` covers the previous hash and the entry's canonical
JSON, so editing, deleting or reordering an exported entry breaks
the chain. `verify` recomputes the chain from the file alone and
names the first broken movement. The chain proves the export was
not altered after writing; it cannot prove the database was honest
when exported.

A discrepancy investigation opens manually with `--variance-units`,
or from a stock count with `--stock-count-id` (branch and variance
read from the count's lines, never retyped), and moves
open -> investigating -> resolved or escalated, with a notes
timeline; an escalated case can be picked up again. Resolution is
manager-only in strict mode and always refuses the investigator
resolving their own case. `signoff` is the periodic two-person
reconciliation for one branch and medicine: the signer (`--actor`,
manager in strict mode) differs from `--counted-by`, the book
quantity is recomputed from the ledger to the period end, and the
variance is reported in units and exact cents at `--unit-price`. A
non-zero variance opens an investigation in the same transaction.
Once a period is signed off, controlled movements dated on or
before its period end are refused at the single movement choke
point - receiving, dispensing, waste, transfers, stock-count
adjustments and surgery administrations alike - so a closed period
cannot change underneath the signature; movements after the period
end proceed normally.

## audit

```text
pawkeeper audit list [--by-actor NAME] [--entity NAME] [--entity-id ID]
                  [--audit-action NAME] [--since ISO8601] [--until ISO8601]
                  [--limit N]
```

Every mutation writes an audit entry; this reads them back, newest
first, filtered by any combination of actor, entity and time window.

## export / import / snapshot / backup / restore

```text
pawkeeper export ENTITY [--format csv|json] --out PATH
pawkeeper snapshot --out PATH
pawkeeper import ENTITY [--format csv|json] --in PATH
pawkeeper backup --out PATH [--force]
pawkeeper restore --from PATH [--force]
```

Exportable entities include branches, owners, animals, staff, rooms,
appointments, visits, vaccinations, price_items, invoices, kennels,
boarding_stays, medicines, medicine_batches, service_areas,
service_packages, package_purchases, service_bookings,
nutrition_plans, weight_entries, plan_reviews, tele_consults,
tele_consents, tele_notes, referrals, referral_documents,
referral_notes, owner_preferences, communication_consents,
communications, suppliers, purchase_orders, purchase_order_lines,
pay_rates, timesheet_periods, timesheet_entries, dental_charts,
tooth_findings, dental_treatments, chronic_conditions,
monitoring_readings, medication_schedules, adherence_logs,
flare_episodes, staff_registrations, cpd_records,
cpd_requirements, health_plans, plan_enrolments, plan_payments,
plan_entitlement_usage and audit_log.
Branch-scoped rows carry `branch_id`; appointments, boarding stays
and service bookings export the branch of their room, kennel or
area. Importable entities: branches, owners, animals, staff, rooms,
price_items, medicines, kennels, service_areas, service_packages,
owner_preferences, suppliers.
Package purchases, service bookings, nutrition plans, weight
entries and plan reviews export for the record only; recreating
them would forge prepaid-session usage or clinical history.
Referrals, their documents and notes likewise export for the
record only; recreating them would forge a clinical handover and
its response. Consent records and the communications log likewise
export for the record only; recreating them would forge consent and
contact history. Purchase orders and their lines likewise export
for the record only; recreating them would forge approval
segregation and receiving history. Pay rates, timesheet periods and
their entries likewise export for the record only; recreating them
would forge pay rates and the approval and export history behind a
payroll file. Staff registrations, CPD records and requirements
likewise export for the record only; recreating them would forge a
professional credential and the learning history behind a
compliance figure. Health plans, enrolments, payments and
entitlement usage likewise export for the record only; recreating
them would forge a subscription, its payment history and the
settlement behind a cancellation. A medicine's
`preferred_supplier_id` exports for the record and is ignored on
import; relink with `medicine set-supplier`. Import rows
with unknown fields refuse; each row runs under a savepoint, failures
are reported per row, and any failure makes the exit code 1. Export
and backup files are created `0600`. Restore validates integrity,
schema version and tables before replacing the database, and refuses
to overwrite an existing database without `--force`.

## bundle / hl7

```text
pawkeeper bundle export --animal-id ID --out PATH [--since INSTANT] [--branch CODE]
pawkeeper bundle import --in PATH
pawkeeper bundle validate --in PATH
pawkeeper hl7 lab --order-id ID --out PATH
pawkeeper hl7 animal --animal-id ID --out PATH
pawkeeper hl7 validate --in PATH
```

`bundle export` writes one animal's record as a deterministic
FHIR-inspired JSON bundle (profile
`urn:pawkeeper:profile:animal-bundle:1`); `--since` drops older dated
records and `--branch` keeps one branch's records, with reference
closure keeping the result valid. `bundle validate` checks a bundle
file alone - profile, exactly one Patient, closed field sets, known
extensions, resolving references - and refuses unknown types or
fields with exit 2. `bundle import` recreates the clinical record
through the domain creators, skips natural-key duplicates, reports
financial/audit resources as not-importable per resource, and exits
1 when any resource fails. `hl7 lab` writes an HL7-style `ORU^R01`
for a lab order, `hl7 animal` an `ADT^A08` demographics message, and
`hl7 validate` parses that documented subset strictly. Export files
are created `0600`. In strict mode, exports need a manager or
veterinarian and bundle import a manager; validates are reads. See
`docs/interoperability.md` for the honest non-certification scope.

## actor / settings

```text
pawkeeper actor add --name NAME --role admin|manager|receptionist|veterinarian|nurse|cashier
                 [--staff-id ID]
pawkeeper actor list
pawkeeper actor deactivate NAME
pawkeeper settings strict-actor [--on | --off]
```

By default actor names are attribution only. With strict mode on,
mutations require a registered active actor, and sensitive commands
require specific roles (for example only manager/admin issue or credit
invoices, only cashier/manager/admin take payments). Strict mode needs
an active admin first, and the last active admin cannot be deactivated
while it is on. Reads are never blocked. This is CLI authorisation,
not authentication; see SECURITY.md.

## reminder

```text
pawkeeper reminder generate --on YYYY-MM-DD [--within-days N]
pawkeeper reminder list [--status pending|sent|failed|cancelled] [--limit N]
pawkeeper reminder mark-sent ID
pawkeeper reminder mark-failed ID --error TEXT
pawkeeper reminder cancel ID
```

Generation collects reminders for booked appointments, due care
plans, unpaid invoices, recent abnormal lab results and active
policies expiring in the window into a pending
outbox, deduplicated so regenerating never duplicates. Pawkeeper sends
nothing itself; an external sender delivers pending reminders and the
outcome is marked back, with failures staying retryable.

## rota

```text
pawkeeper rota add --staff-id ID [--branch CODE] --starts-at ISO8601
                --ends-at ISO8601 [--role ROLE]
pawkeeper rota list [--branch CODE] [--staff-id ID] [--status STATUS]
                 [--from YYYY-MM-DD --to YYYY-MM-DD] [--limit N]
pawkeeper rota show ID
pawkeeper rota update ID --starts-at ISO8601 --ends-at ISO8601
pawkeeper rota cancel ID --reason TEXT
pawkeeper rota complete ID
pawkeeper rota weeks [--branch CODE] [--status draft|published]
pawkeeper rota publish [--branch CODE] --week YYYY-MM-DD
pawkeeper rota enforcement CODE on|off
pawkeeper rota coverage --from YYYY-MM-DD --to YYYY-MM-DD [--branch CODE]
pawkeeper rota hours --week YYYY-MM-DD [--branch CODE]
pawkeeper rota swap-request --shift-id ID --counterpart-shift-id ID
                         [--reason TEXT]
pawkeeper rota swaps [--status STATUS] [--staff-id ID]
pawkeeper rota swap-show ID
pawkeeper rota swap-respond ID --staff-id ID --accept|--decline
pawkeeper rota swap-cancel ID --staff-id ID
pawkeeper rota swap-approve ID
pawkeeper rota swap-reject ID
```

A rota week is one branch's ISO week (Monday to Sunday, UTC);
`--week` accepts any date in the week. Shifts start `planned` in a
draft week; `publish` locks them as `published`, after which they can
only be cancelled with a reason or completed once ended. Adding to a
published week creates a published shift immediately. A shift may be
at a branch other than the staff member's home branch, but the role
on shift must equal their registered role, and inactive staff or
branches refuse. Overlapping shifts, less than 11 hours of rest,
shifts over 16 hours and weeks over 48 hours all refuse with a
`conflict` error.

`enforcement` is off by default for every branch. When on, booking,
rescheduling and waitlist promotion at that branch require a
published or completed veterinarian shift covering the whole
appointment; the home-branch rule does not apply there. When off, the
home-branch rule stands and shifts do not affect booking.

Swaps exchange the people on two published shifts of the same role:
the counterpart accepts or declines, then a manager approves or
rejects. Approval re-checks both shifts, working-time rules and
booked appointments that would lose cover. In strict mode, `publish`,
`enforcement`, `swap-approve` and `swap-reject` need a manager (or
admin); rota reads are open.

`coverage` counts published and completed shifts per branch and UTC
day, with staff and minutes by role and the uncovered minutes of the
08:00-20:00 UTC operating window. `hours` totals planned, published
and completed minutes per person for the week, split at the week
boundary, with overtime past 40 hours.

## pay-rate

```text
pawkeeper pay-rate set --staff-id ID --hourly DECIMAL
                    --effective-from YYYY-MM-DD
pawkeeper pay-rate list [--staff-id ID] [--limit N]
```

A pay rate is one staff member's hourly amount in exact cents
(positive, at most 10000.00) effective from a date. The rate in force
on a work date is the latest row effective on or before it; setting a
rate for a staff member and date that already has one corrects it in
place (audited), so a day never has two rates. Rows carry
`hourly_cents` plus the formatted `hourly`. In strict mode both verbs
need a manager (or admin): rates are sensitive to read as well as
write.

## timesheet

```text
pawkeeper timesheet create --starts-on YYYY-MM-DD --ends-on YYYY-MM-DD
                        [--branch CODE]
pawkeeper timesheet list [--branch CODE] [--status STATUS] [--limit N]
pawkeeper timesheet show ID
pawkeeper timesheet generate ID
pawkeeper timesheet entry-add ID --staff-id ID --work-date YYYY-MM-DD
                           --minutes N [--kind KIND] [--note TEXT]
pawkeeper timesheet entry-remove ID ENTRY_ID
pawkeeper timesheet submit ID
pawkeeper timesheet approve ID
pawkeeper timesheet export ID --out PATH
pawkeeper timesheet lock ID
pawkeeper timesheet report ID
```

A period is one branch's pay window, at most 366 days, never
overlapping another period at the same branch in any status. It moves
`open -> submitted -> approved -> exported -> locked`; entries change
only while open, submitting an empty period refuses, the approver
must differ from the creator and the submitter, and locking is only
possible after export. An unlocked period blocks branch deactivation.

`generate` reconciles entries with the branch's published and
completed shifts overlapping the window: planned and cancelled shifts
pay nobody, minutes are clipped to the window and attributed to the
UTC day the clipped part starts, changed shifts update their entry,
shifts that stopped qualifying lose theirs, and manual entries are
preserved. The result counts `created`/`updated`/`removed`/
`unchanged`, so a second run is proof of idempotence. `entry-add`
types one manual row (`regular`, `overtime`, `on_call` or `leave`,
1-1440 minutes, work date inside the period); across all entries a
person's day holds at most 1440 minutes, and a manual entry or a
generation that would cross it refuses and writes nothing.

`report` totals minutes by kind per person and flags overtime:
worked minutes (`regular` plus `overtime`; leave and on-call do not
manufacture it) past 8 hours in a day (`daily_overtime_minutes`) or
40 hours in an ISO week (`weekly_overtime_minutes`), with
`overtime_minutes` the larger so no hour counts twice and no premium
multiplier applied. Gross pays every minute at the rate in force on
its work date, summed as an exact per-person numerator and rounded
half-up once per person (`rounding: half_up_per_staff_total`). A
person with a work date no rate covers appears in `missing_rates`
with `gross_cents: null` and `complete: false` - a partial answer,
labelled partial. `export` (approved periods only) refuses while any
rate is missing, naming the staff; otherwise it writes one
formula-neutralised CSV row per person at `0600`, marks the period
exported and returns the JSON summary. In strict mode `approve`,
`export` and `lock` need a manager (or admin); creating, generating,
entry edits and submitting are any registered actor, and `list`,
`show` and `report` are reads.

## quality

```text
pawkeeper quality check [--as-of ISO8601] [--check CODE ...]
                     [--severity error|warning|info ...] [--branch CODE]
                     [--claim-ageing-days N]
pawkeeper quality list-checks
pawkeeper quality repair --check CODE [--apply] [--as-of ISO8601] [--branch CODE]
```

`check` runs the data-quality registry: declarative, set-based
checks (one SQL statement each, plus probes reusing the controlled
balance proof and the vaccination latest-dose rule) returning typed
findings - severity, code, entity, entity id, detail, branch - with
summary counts by severity and code. Categories: reference
integrity beyond foreign keys, stale records, duplicate variants,
ledger-recomputed consistency, and completeness; `list-checks`
prints the catalogue with each check's severity and repair support.
`--check` and `--severity` are repeatable filters; `--branch` runs
only branch-scoped checks and excludes global findings instead of
attributing them to that branch; `--as-of` defaults to now;
`--claim-ageing-days` (default 30) sets the submitted-claim ageing
threshold. Exit status is 1 if any error-severity finding is
present, 0 if clean or only warnings/info are found, and 2 for
unusable input (unknown check, bad instant, out-of-range threshold).

`repair` is a dry-run candidate listing by default and mutates
nothing; `--apply` performs the repair and audits every changed
row under the actor. Only `policy_active_past_end` (lapse),
`reminder_overdue_unsent` (cancel) and
`waitlist_waiting_past_window` (expire) are repairable; any other
check is refused with exit 2, as is `--branch` for a check whose
findings no branch owns. Repairs need a manager (or admin) in
strict mode, including the dry-run; `check` and `list-checks` are
reads. Judgement-shaped findings (for example a stale booked
appointment) are reported, never auto-mutated.

## report

```text
pawkeeper report revenue --from YYYY-MM-DD --to YYYY-MM-DD
pawkeeper report utilisation --from YYYY-MM-DD --to YYYY-MM-DD
pawkeeper report clinical --from YYYY-MM-DD --to YYYY-MM-DD
pawkeeper report balances [--limit N]
pawkeeper report vaccinations --on YYYY-MM-DD [--within-days N]
pawkeeper report summary --date YYYY-MM-DD
pawkeeper report surgery --from YYYY-MM-DD --to YYYY-MM-DD [--branch CODE]
```

Periods are inclusive, must not run backwards, and are capped at 366
days. Utilisation counts booked minutes per veterinarian and room
plus animal-nights per kennel, each row carrying its branch code. Balances list owners owing money on
issued invoices, largest first.
