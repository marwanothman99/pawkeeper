# Pawkeeper

Pawkeeper is an operations CLI for veterinary practice networks: owners and
animals, staff and rooms, appointment booking and surgery scheduling
with conflict detection across people, rooms and the animal at the
same time. A
practice can run several branches (sites) in one database; a single-site
practice never has to think about them, because everything defaults to
the seeded `MAIN` branch. Data lives in a single SQLite database file,
created with `0600` permissions.

Pawkeeper has no runtime dependencies. It needs Python 3.10 or newer.

Author and maintainer: Marwan Othman <othmanmarwan472@gmail.com>,
[github.com/marwanothman99](https://github.com/marwanothman99).

## Quick start

```bash
pawkeeper --db clinic.db init
pawkeeper --db clinic.db --actor reception owner add \
  --name "Ada Lovelace" --email ada@example.com
pawkeeper --db clinic.db --actor reception animal add \
  --owner-id 1 --name Biscuit --species dog --sex female --neutered \
  --weight-grams 8200
pawkeeper --db clinic.db --actor reception staff add \
  --name "Grace Hopper" --role veterinarian --email grace@example.com
pawkeeper --db clinic.db --actor reception room add \
  --name "Consult 1" --kind consult
pawkeeper --db clinic.db --actor reception appointment book \
  --animal-id 1 --veterinarian-id 1 --room-id 1 \
  --starts-at 2026-01-05T10:00:00Z --duration-minutes 30 \
  --reason "annual check"
pawkeeper --db clinic.db appointment list --date 2026-01-05
pawkeeper --db clinic.db appointment summary --date 2026-01-05
pawkeeper --db clinic.db health
```

Every command accepts `--json` for machine-readable output, including
errors. Mutations require `--actor`; the actor is written to the audit log
with every change. Clinics can register actors with roles and enable
strict mode (`settings strict-actor --on`) so unregistered actors and
wrong roles are refused at the CLI; see SECURITY.md for the honest
limits of that control.

## Operations

`pawkeeper health` checks database integrity, foreign keys and schema
version and exits 1 when degraded, which makes it usable as a container
healthcheck or cron probe. Structured logs go to stderr with
`--log-level INFO --log-format json` (or `--log-file PATH`), leaving
stdout clean for scripts. Configuration can come from the environment
(`PAWKEEPER_DB`, `PAWKEEPER_ACTOR`, `PAWKEEPER_LOG_*`; see `.env.example`); flags
override variables. Pawkeeper does not load a `.env` file itself: copy the
values from `.env.example` into your shell environment, or pass them to
the container with `--env-file`. The included `Dockerfile` runs Pawkeeper
as a non-root user with the database on a `/data` volume; mutations in
the container still need an actor, for example
`docker run --rm -v pawkeeper-data:/data -e PAWKEEPER_ACTOR=reception pawkeeper
owner list` (or pass `--actor` on the command line).

## Exit codes

| code | meaning |
|---|---|
| 0 | the command answered / completed |
| 1 | negative or partial answer (conflict, not found, invalid state) |
| 2 | unusable input or environment (bad values, unreadable database) |

Errors carry a stable code (`validation_error`, `not_found`, `conflict`,
`invalid_state`, `storage_error`) so scripts can branch on the code rather
than the message text.

## Scheduling rules

- An appointment occupies the veterinarian, the room and the animal;
  an overlap on any of the three refuses the booking. Surgery cases
  occupy surgeon, anaesthetist, theatre and animal under the same
  shared conflict rule.
- Overlap is half-open: ending at 10:00 and starting at 10:00 is fine.
- Only veterinarians can be booked, and only while active.
- Status moves `booked -> checked_in -> completed`, or to `cancelled` /
  `no_show` from `booked`. Cancelled and no-show appointments free their
  slot; completed ones keep it.
- Durations run from 5 minutes to 12 hours. Times must carry a timezone;
  naive datetimes are refused rather than assumed to be UTC.
- Booked appointments can be rescheduled; the new slot is conflict-
  checked like a fresh booking. Animals that cannot get a slot join
  the waitlist with an acceptable window, and promotion books them
  atomically when a fitting slot is offered.

## Clinical records

A visit records the encounter for one animal, optionally tied to its
checked-in appointment. Diagnoses and treatments attach to the visit;
closing it refuses while treatments are still planned. Vaccinations
carry a booster interval, and `vaccination due` lists animals whose
latest dose is due for a booster, with owner contact details.
Recurring care plans (`plan add/due/complete`) schedule boosters,
treatments and checkups on a fixed interval grid; completing late does
not drift the series, and skipped occurrences are counted.

```bash
pawkeeper --db clinic.db --actor reception appointment check-in 1
pawkeeper --db clinic.db --actor reception visit open \
  --animal-id 1 --veterinarian-id 1 --appointment-id 1 \
  --started-at 2026-01-05T10:05:00Z --complaint "limping"
pawkeeper --db clinic.db --actor reception diagnosis add \
  --visit-id 1 --code M25.5 --description "joint pain" --severity mild
pawkeeper --db clinic.db --actor reception price add \
  --code CONSULT --name Consultation --unit-price 45.00
pawkeeper --db clinic.db --actor reception treatment add \
  --visit-id 1 --kind procedure --description "annual check" \
  --price-code CONSULT
pawkeeper --db clinic.db --actor reception treatment done 1 --performed-by 1
pawkeeper --db clinic.db --actor reception vaccination record \
  --animal-id 1 --vaccine rabies --administered-on 2026-01-05 \
  --interval-days 365 --administered-by 1 --visit-id 1
pawkeeper --db clinic.db vaccination due --on-or-before 2027-01-05
```

## Billing

Charges come from a coded price list. An invoice can be drafted for an
owner, an appointment, or directly from a visit's completed treatments
(a completed treatment without a price code refuses the draft instead
of being left off the bill). Discount and tax (basis points) apply to
the subtotal; totals and balances are derived from lines and payments,
never stored. The invoice creator cannot issue or credit it, and the
issuer cannot record its payments or refunds. Credit notes and
refunds keep the full money history; boarding stays invoice per night,
exactly once per stay.

```bash
pawkeeper --db clinic.db --actor reception invoice from-visit --visit-id 1
pawkeeper --db clinic.db --actor manager invoice issue 1
pawkeeper --db clinic.db --actor cashier invoice pay 1 \
  --amount 45.00 --method card --reference txn-1
pawkeeper --db clinic.db invoice list --status issued
```

Physical stock counts (`stock-count start/record/complete`) reconcile
one branch's shelves against the movement ledger, applying variances
as audited adjustments; sites can count at the same time. `audit list` reads back the trail every mutation writes.

## Boarding

Kennels have a capacity, an optional weight limit and an isolation
flag. A stay reserves space for one animal; overlapping stays refuse
when the kennel is full, when species would mix, when the animal is
over the weight limit, or when the animal is already boarding
elsewhere. `kennel occupancy` reports animals present per kennel.

```bash
pawkeeper --db clinic.db --actor reception kennel add \
  --name "Ward A" --capacity 4 --max-weight-grams 30000
pawkeeper --db clinic.db --actor reception boarding reserve \
  --animal-id 1 --kennel-id 1 --starts-at 2026-02-01T09:00:00Z \
  --ends-at 2026-02-04T09:00:00Z --feeding-notes "twice daily"
pawkeeper --db clinic.db kennel occupancy --date 2026-02-02
```

## Grooming and daycare

Service areas are a branch's grooming salon and daycare rooms, each
with a concurrent capacity and an optional weight limit. A booking
occupies one animal in one area for 15 minutes to 72 hours;
overlapping bookings refuse when the area is full or the animal is
already booked in another area, and back-to-back bookings never
clash. Prepaid session packages (`package add`) bundle a number of
grooming or daycare sessions valid for a set number of days counting
the purchase day. Buying one for an animal records its expiry; a
booking against the purchase reserves a session, and the session is
spent exactly once when the booking completes - never on check-in,
and a completed booking cannot be cancelled. Exhausted, expired or
cancelled purchases refuse new bookings, the package kind must match
the area kind, and cancelling an unused purchase needs a different
actor than the one who sold it. `service-area occupancy` reports
bookings, peak concurrency and utilisation per area for a date.

```bash
pawkeeper --db clinic.db --actor manager service-area add \
  --name "Grooming salon" --kind grooming --capacity 3 \
  --max-weight-grams 40000
pawkeeper --db clinic.db --actor manager package add \
  --code GROOM5 --name "Five grooms" --kind grooming \
  --sessions 5 --validity-days 90
pawkeeper --db clinic.db --actor reception package-purchase buy \
  --animal-id 1 --package-code GROOM5 --purchased-on 2026-02-01
pawkeeper --db clinic.db --actor reception service-booking book \
  --animal-id 1 --area-id 1 --starts-at 2026-02-05T09:00:00Z \
  --ends-at 2026-02-05T10:00:00Z --package-purchase-id 1
pawkeeper --db clinic.db --actor reception service-booking check-in 1
pawkeeper --db clinic.db --actor reception service-booking complete 1
pawkeeper --db clinic.db service-area occupancy --date 2026-02-05
```

## Nutrition and weight management

A nutrition plan is a veterinarian's weight prescription for one
animal: a goal (`lose`, `gain` or `maintain` within 2%), start and
target weights, a daily calorie allowance with the food and grams
that deliver it, and a review date. The target must match the goal's
direction, and an animal has at most one active plan at a time.
Weight entries are append-only - a second entry on the same day
supersedes the first for progress, and both stay in the history - and
an entry recorded without a plan attaches to the active plan.
`nutrition-plan progress` reports change, percent of the goal
travelled (overshooting reports over 100), the weekly rate between
first and last entry, and the projected date the target is reached
at that rate. Reviews are the only way to adjust the calorie
allowance; a review can also continue, pause or achieve the plan,
and achieving is refused until the latest recorded weight crosses
the target. `nutrition-plan overdue` lists active plans past their
review date.

```bash
pawkeeper --db clinic.db --actor reception nutrition-plan add \
  --animal-id 1 --veterinarian-id 1 --goal lose \
  --start-weight-grams 8200 --target-weight-grams 7000 \
  --daily-kcal 320 --food-name "Weight control" --grams-per-day 95 \
  --starts-on 2026-02-01 --review-on 2026-02-15
pawkeeper --db clinic.db --actor reception weight record \
  --animal-id 1 --recorded-on 2026-02-01 --weight-grams 8200 \
  --body-condition-score 7
pawkeeper --db clinic.db --actor reception weight record \
  --animal-id 1 --recorded-on 2026-02-15 --weight-grams 7900 \
  --body-condition-score 6
pawkeeper --db clinic.db nutrition-plan progress 1 --as-of 2026-02-15
pawkeeper --db clinic.db --actor reception nutrition-plan review 1 \
  --reviewer-id 1 --reviewed-on 2026-02-15 --decision adjust \
  --new-daily-kcal 300 --next-review-on 2026-03-01
pawkeeper --db clinic.db weight list --animal-id 1
pawkeeper --db clinic.db nutrition-plan overdue --as-of 2026-03-02
```

## Dental health

A dental chart is a veterinarian's examination of an animal's mouth
on one day, graded overall 0 (healthy) to 4 (severe), optionally
during a visit. Tooth findings record individual teeth by modified
Triadan code (quadrant 1-4, position 01-11, so `104` is the
upper-right canine) with a finding - `healthy`, `plaque`, `tartar`,
`gingivitis`, `periodontal`, `fracture`, `missing`, `resorption` or
`mobility` - and a severity 0-3. One finding per tooth per chart, so
a missing tooth cannot also be fractured in the same examination,
and a severity may not exceed the chart's overall grade: the grade
must cover its findings. Dental treatments (`scale`, `polish`,
`extraction`, `root_canal`, `crown`, `filling`, `other`) are planned
from a chart, scheduled, then done or cancelled. Extraction, root
canal and crown work is done under general anaesthesia, so marking
one done links the discharged surgery case that provided it - the
same animal's case, never another's. `dental-treatment overdue`
lists pending work past its planned date, and
`dental-treatment summary` reports an animal's latest chart, its
finding counts and pending, overdue and done treatments.

```bash
pawkeeper --db clinic.db --actor reception dental-chart add \
  --animal-id 1 --examined-by 1 --examined-on 2026-02-16 \
  --overall-grade 2
pawkeeper --db clinic.db --actor reception tooth-finding add \
  --chart-id 1 --tooth-code 104 --finding tartar --severity 2
pawkeeper --db clinic.db --actor reception tooth-finding add \
  --chart-id 1 --tooth-code 411 --finding missing
pawkeeper --db clinic.db dental-chart show 1
pawkeeper --db clinic.db --actor reception dental-treatment plan \
  --animal-id 1 --chart-id 1 --tooth-code 104 --procedure scale \
  --planned-on 2026-02-20
pawkeeper --db clinic.db --actor reception dental-treatment schedule 1
pawkeeper --db clinic.db --actor reception dental-treatment done 1 \
  --performed-by 1 --done-on 2026-02-20
pawkeeper --db clinic.db dental-treatment summary --animal-id 1 \
  --as-of 2026-02-21
```

## Chronic disease management

A chronic condition registers a long-lived diagnosis - `diabetes`,
`ckd`, `hyperthyroid`, `epilepsy`, `arthritis` or a labelled
`other` - with the veterinarian who diagnosed it, an optional stage,
a review cadence and, when the clinic manages to a number, a target
range for one monitoring metric. Values are integer milli-units
(value x 1000, so glucose 8.0 mmol/L is `8000`), and a reading is
judged `in_target` only when its metric and unit both match the
target - mmol/L is never silently compared with mg/dL bounds.
Monitoring readings come from the clinic, home or a lab order;
medication schedules prescribe one drug over a window (the same
drug cannot overlap itself), adherence is logged once per due day
taken or missed, and flare episodes record exacerbations, one open
at a time. Conditions move `active <-> remission` and resolve only
with a reason and date; resolved records close to new readings,
schedules and flares. `chronic-condition review-due` lists open
conditions whose review has arrived, and `summary` reports each
condition's latest readings, in-target and adherence percents, open
flares and review overdue days.

```bash
pawkeeper --db clinic.db --actor reception chronic-condition add \
  --animal-id 1 --condition-code diabetes --diagnosed-on 2026-02-21 \
  --diagnosed-by 1 --target-metric glucose --target-unit mmol/L \
  --target-low-milli 4500 --target-high-milli 12000 \
  --review-interval-days 30
pawkeeper --db clinic.db --actor reception monitoring record \
  --condition-id 1 --metric glucose --value-milli 8000 \
  --unit mmol/L --recorded-by owner --source home \
  --recorded-at 2026-02-22T08:00:00Z
pawkeeper --db clinic.db --actor reception medication-schedule add \
  --condition-id 1 --drug-name insulin --dose-text "2 units" \
  --frequency-per-day 2 --starts-on 2026-02-21 --prescribed-by 1
pawkeeper --db clinic.db --actor reception adherence log \
  --schedule-id 1 --due-on 2026-02-22 --taken --recorded-by owner
pawkeeper --db clinic.db adherence report --schedule-id 1 \
  --from-on 2026-02-21 --to-on 2026-02-28
pawkeeper --db clinic.db --actor reception flare start \
  --condition-id 1 --started-on 2026-02-23 --severity mild \
  --signs lethargy --recorded-by owner
pawkeeper --db clinic.db --actor reception flare end 1 \
  --ended-on 2026-02-24
pawkeeper --db clinic.db chronic-condition summary --animal-id 1 \
  --as-of 2026-02-25
pawkeeper --db clinic.db chronic-condition review-due \
  --as-of 2026-03-25
```

## Preventive wellness

A screening protocol is a checklist for one species (or `any`) at
one life stage - `puppy`, `kitten`, `adult`, `senior` or `any` -
repeated every interval: exam, blood, urine, faecal, dental,
weight, vaccination-review and parasite items, each required or
optional. Life stage derives from species and birth date in whole
days (dogs: puppy under a year, senior from seven years; cats:
kitten under a year, senior from ten; other species are juvenile
under a year, then adult, senior from seven), and an animal with
no recorded birth date cannot enrol on a life-stage-specific
protocol rather than having its age guessed. One open enrolment
per animal and protocol; enrolments pause and resume, or complete
and cancel finally, and pausing never moves the due date. A
wellness check works through the checklist: required items must
be recorded, a skipped required item needs its reason, an abnormal
item needs its finding, and a check with an abnormal item cannot
pass overall. Recording a check sets the next due date one
interval after the visit. Parasite treatments record flea, tick,
worm, heartworm or combined cover with the kind's default
interval (monthly, worming quarterly) or a product override; the
same kind cannot be recorded twice on one day, and only the
latest cover of each kind counts as due. `wellness-enrolment
compliance` reports the up-to-date percent per branch and species.

```bash
pawkeeper --db clinic.db --actor reception screening-protocol add \
  --code DOG-SCREEN --name "Dog wellness screen" --species dog \
  --life-stage any --interval-days 365
pawkeeper --db clinic.db --actor reception screening-protocol item-add \
  --protocol-id 1 --kind exam --label "Full exam"
pawkeeper --db clinic.db --actor reception screening-protocol item-add \
  --protocol-id 1 --kind blood --label "Blood panel" --optional
pawkeeper --db clinic.db --actor reception wellness-enrolment add \
  --animal-id 1 --protocol-id 1 --enrolled-by 1 \
  --enrolled-on 2026-02-26
pawkeeper --db clinic.db --actor reception wellness-check record \
  --enrolment-id 1 --checked-by 1 --overall-status pass \
  --checked-on 2026-02-26 --item 1:done --item 2:skipped
pawkeeper --db clinic.db --actor reception parasite-treatment record \
  --animal-id 1 --product SpotOn --kind flea --administered-by 1 \
  --administered-on 2026-02-26
pawkeeper --db clinic.db wellness-enrolment compliance \
  --as-of 2026-02-27
pawkeeper --db clinic.db wellness-enrolment overdue \
  --as-of 2027-03-01
pawkeeper --db clinic.db parasite-treatment due --as-of 2026-03-30
```

## Inpatient hospitalisation

Ward cages are a branch's inpatient places - `standard`, `isolation`
(exactly one animal, reserved for contagious cases, who may go
nowhere else), `oxygen` or intensive-care `ic` - holding up to their
capacity under an optional weight limit. An admission puts one
animal in one cage under an attending veterinarian based at the
ward's branch; concurrent admissions are judged half-open by
discharge, and an animal has at most one open admission. Inpatients
move `admitted -> stable <-> critical`; discharge is the planned
exit and requires the written summary plus no active fluid orders
or fluid plans,
while transfer and death require their reason and are final.
Observation charts record the ward round - temperature (exact
tenths), heart and respiratory rate, pain score 0-10, appetite and
mentation - only inside the stay, with a min/max/latest trend.
Fluid orders run one fluid type at 1-2000 ml per hour; the same
type cannot overlap itself, different fluids may run together, and
the volume given derives from rate and duration. `ward-cage census`
reports capacity and occupancy per branch and kind, and
`admission overdue` lists open admissions past their estimated
discharge date.

```bash
pawkeeper --db clinic.db --actor reception ward-cage add \
  --name "Ward 1" --kind standard --capacity 2
pawkeeper --db clinic.db --actor reception admission admit \
  --animal-id 1 --cage-id 1 --attending-vet-id 1 \
  --reason vomiting --admitted-at 2026-02-27T09:00:00Z \
  --estimated-discharge-on 2026-03-01
pawkeeper --db clinic.db --actor reception observation record \
  --admission-id 1 --recorded-by 1 \
  --recorded-at 2026-02-27T10:00:00Z --temperature-c 38.5 \
  --heart-rate 110 --pain-score 4 --appetite reduced
pawkeeper --db clinic.db --actor reception fluid-order start \
  --admission-id 1 --fluid-type lactated_ringers \
  --rate-ml-per-hour 50 --ordered-by 1 \
  --starts-at 2026-02-27T09:30:00Z
pawkeeper --db clinic.db --actor reception fluid-order stop 1 \
  --stopped-by 1 --at 2026-02-27T13:30:00Z
pawkeeper --db clinic.db --actor reception admission status 1 \
  --status stable
pawkeeper --db clinic.db ward-cage census
pawkeeper --db clinic.db admission overdue --as-of 2026-03-03
pawkeeper --db clinic.db --actor reception admission discharge 1 \
  --summary "Recovered, eating well" --discharged-by 1 \
  --at 2026-02-28T09:00:00Z --follow-up-on 2026-03-07
pawkeeper --db clinic.db discharge-summary show 1
```

## Reproduction and breeding

Heat cycles, matings, pregnancy checks, litters and neonates are
the breeding record. Only an intact female comes into season, is
mated or is checked for pregnancy, and only an intact male of her
own species sires a litter - there is no override, because a
neutered or cross-species mating is a data error. A mating names
exactly one sire, a registered male or an external sire for
insemination (`ai`, `frozen`, `thawed`, a veterinarian's work;
`natural` service needs the male present and any active staff
member may record it). A mating outside a recorded heat cycle is
recorded with its `heat_window` warning (`in_heat`, `near_heat`,
`outside_heat`, `no_heat_recorded`) rather than refused, and an
open cycle blocks the next season until its end is recorded.
Gestation is 63 days for dogs, 65 for cats and 60 for other
species, so a mating and a pregnant check against it derive the
estimated due date; `pregnancy-check due` lists pregnancies due
within a window, overdue included, until a litter or a later
check takes them off it. A litter's alive plus stillborn must
equal its total born, recorded neonates never outnumber the
litter or contradict its counts, and `breeding summary` reports
cycles, matings, pregnancy rate over checked matings, litters and
survival for either parent.

```bash
pawkeeper --db clinic.db --actor reception animal add \
  --owner-id 1 --name Bella --species dog --sex female \
  --birth-date 2023-01-01
pawkeeper --db clinic.db --actor reception animal add \
  --owner-id 1 --name Rex --species dog --sex male \
  --birth-date 2022-01-01
pawkeeper --db clinic.db --actor reception heat-cycle record \
  --animal-id 2 --started-on 2026-01-01 --ended-on 2026-01-20 \
  --recorded-by 1
pawkeeper --db clinic.db --actor reception mating record \
  --female-id 2 --male-id 3 --method natural \
  --mated-on 2026-01-12 --performed-by 1
pawkeeper --db clinic.db --actor reception pregnancy-check record \
  --animal-id 2 --mating-id 1 --checked-on 2026-02-10 \
  --method ultrasound --result pregnant --foetus-count 4 \
  --checked-by 1
pawkeeper --db clinic.db pregnancy-check due --as-of 2026-03-10
pawkeeper --db clinic.db --actor reception litter record \
  --mother-id 2 --mating-id 1 --born-on 2026-03-16 \
  --total-born 4 --born-alive 3 --stillborn 1 --attended-by 1
pawkeeper --db clinic.db --actor reception neonate add \
  --litter-id 1 --sex female --birth-weight-grams 320
pawkeeper --db clinic.db breeding summary --animal-id 2
```

## Behaviour and training

A behaviour assessment scores an animal 0-5 on fear, aggression,
anxiety, sociability and handling in one context (`clinic`, `home`
or `boarding`), because context changes the animal in front of you;
`behaviour-assessment trend` reports first, latest, minimum,
maximum, average and change per dimension, optionally within one
context. Any active staff member may assess, train or report an
incident - there is no behaviourist or trainer role, and the person
who handled the animal is named on the record. A training plan is
one goal pursued by one method (`positive_reinforcement`,
`desensitisation`, `counter_conditioning`, `other`); one open
(active or paused) plan per animal and goal, sessions log only
while the plan is active, 5-240 minutes scored 0-10, and
`training-plan progress` compares the first three sessions with the
last three plus a least-squares slope per session. Open plans past
their review date list under `training-plan overdue`. A behaviour
incident (bite, scratch, lunge, escape, resource guarding, other)
is graded 1-5; severity 4-5 requires explicit follow-up, must be
resolved by a different staff member than the reporter, and while
open it blocks boarding reservations and service bookings for that
animal.

```bash
pawkeeper --db clinic.db --actor reception behaviour-assessment record \
  --animal-id 2 --assessed-by 1 --assessed-on 2026-04-01 \
  --context clinic --fear 4 --aggression 2 --anxiety 3 \
  --sociability 2 --handling 3
pawkeeper --db clinic.db --actor reception behaviour-assessment record \
  --animal-id 2 --assessed-by 1 --assessed-on 2026-04-20 \
  --context clinic --fear 2 --aggression 1 --anxiety 2 \
  --sociability 3 --handling 4
pawkeeper --db clinic.db behaviour-assessment trend --animal-id 2 \
  --context clinic
pawkeeper --db clinic.db --actor reception training-plan add \
  --animal-id 2 --trainer-id 1 --goal "calm handling" \
  --method desensitisation --starts-on 2026-04-02 \
  --review-on 2026-05-01
pawkeeper --db clinic.db --actor reception training-session log \
  --plan-id 1 --session-on 2026-04-03 --duration-minutes 30 \
  --exercises "paw handling" --score 4 --trainer-id 1
pawkeeper --db clinic.db --actor reception training-session log \
  --plan-id 1 --session-on 2026-04-10 --duration-minutes 30 \
  --exercises "paw handling" --score 7 --trainer-id 1
pawkeeper --db clinic.db training-plan progress 1
pawkeeper --db clinic.db training-plan overdue --as-of 2026-05-02
pawkeeper --db clinic.db --actor reception behaviour-incident report \
  --animal-id 2 --occurred-at 2026-04-11T10:00:00Z --kind lunge \
  --severity 3 --reported-by 1 --follow-up
pawkeeper --db clinic.db behaviour-incident list --animal-id 2 --open-only
pawkeeper --db clinic.db --actor reception behaviour-incident resolve 1 \
  --resolved-by 1 --at 2026-04-12T10:00:00Z \
  --resolution "handling plan revised"
pawkeeper --db clinic.db --actor reception training-plan complete 1
```

## Home visits

A home visit sends one active staff member to one animal at the
client's address, dispatched from the staff member's home branch
unless `--branch` names another active branch. The client is the
animal's owner - naming a different `--owner-id` refuses - and the
address snapshots the owner's address on file, or the `--address`
given, so a later house move never rewrites where a past visit
happened. The scheduled window (15 minutes to 12 hours) occupies the
staff member and the animal under the same shared conflict rule as
appointments, surgery and tele consults, half-open as everywhere
else. Travel distance, travel time and the quoted visit fee are
optional planning figures; completion may replace the travel figures
with actuals. The visit moves `scheduled -> en_route -> in_progress
-> completed`, can be cancelled from any non-terminal state, and is a
no-show only before arrival, both with a reason; terminal states are
final. Departing or cancelling a visit that has not started closes
at the scheduled end, a no-show cannot be marked before the scheduled
start, and completion cannot predate the scheduled start.
`home-visit upcoming` lists visits still to happen in a horizon,
completion requires findings and records the outcome in the same
transaction - a `--follow-up-by` date is what makes follow-up
required, and `home-visit follow-up-overdue` lists those whose date
has arrived - and `staff-workload` / `branch-workload` summarise
visits by status with travel and fee totals, zeroes included.

```bash
pawkeeper --db clinic.db --actor reception home-visit add \
  --animal-id 2 --staff-id 1 \
  --scheduled-start 2026-04-21T10:00:00Z \
  --scheduled-end 2026-04-21T11:00:00Z --reason "wound check" \
  --address "1 Rose Lane" --address-notes "side gate" \
  --travel-distance-metres 3200 --travel-minutes 12 \
  --visit-fee 45.00
pawkeeper --db clinic.db home-visit upcoming \
  --as-of 2026-04-21T09:00:00Z --days 7
pawkeeper --db clinic.db --actor reception home-visit depart 1 \
  --at 2026-04-21T09:40:00Z
pawkeeper --db clinic.db --actor reception home-visit arrive 1 \
  --at 2026-04-21T10:05:00Z
pawkeeper --db clinic.db --actor reception home-visit complete 1 \
  --findings "wound healing well" --follow-up-by 2026-04-28 \
  --travel-distance-metres 3400 --travel-minutes 14 \
  --at 2026-04-21T10:40:00Z
pawkeeper --db clinic.db home-visit show 1
pawkeeper --db clinic.db home-visit follow-up-overdue --as-of 2026-04-29
pawkeeper --db clinic.db --actor reception home-visit add \
  --animal-id 1 --staff-id 1 \
  --scheduled-start 2026-04-22T10:00:00Z \
  --scheduled-end 2026-04-22T11:00:00Z --reason "nail trim" \
  --address "1 Rose Lane"
pawkeeper --db clinic.db --actor reception home-visit cancel 2 \
  --reason "client rescheduled" --at 2026-04-21T12:00:00Z
pawkeeper --db clinic.db home-visit staff-workload \
  --from 2026-04-01 --to 2026-04-30
pawkeeper --db clinic.db home-visit branch-workload
```

## Telemedicine

A tele consult books one veterinarian for one animal over video, phone
or chat, for 5 minutes to 4 hours, optionally on a branch's list; it
occupies the veterinarian and the animal, so it cannot double-book an
in-person appointment or a surgery case, and they cannot double-book
it. Consent is append-only: each grant, decline or revocation is a new
row and the latest per type (`treatment`, `recording`, `data_sharing`)
is the current position, recorded for the animal's owner - only that
owner can consent. A consult cannot start until treatment consent is
granted, plus recording consent when `--recording` was booked;
`data_sharing` is recorded but never gates care. Recording consent
moves the consult to `ready` when the gate is met and back to
`consent_pending` when it is not. Withdrawing consent mid-consult sets
a wrap-up flag: no new advice or prescription references until consent
is granted again, only a plain note and then completion (which requires
an outcome and can flag follow-up) or failure. A no-show can only be
marked at or after the scheduled start, and cancellation closes at the
scheduled end. Notes, advice and prescription references (a reference
to a prescription issued through the usual clinical route, not
prescribing itself) form the consult timeline.

```bash
pawkeeper --db clinic.db --actor reception tele-consult book \
  --animal-id 1 --veterinarian-id 1 --channel video \
  --starts-at 2026-03-02T10:00:00Z --duration-minutes 30 \
  --reason "skin check" --recording
pawkeeper --db clinic.db --actor reception tele-consult consent 1 \
  --type treatment --status granted --method electronic
pawkeeper --db clinic.db --actor reception tele-consult consent 1 \
  --type recording --status granted --method verbal
pawkeeper --db clinic.db --actor reception tele-consult start 1 \
  --meeting-ref meet-1 --at 2026-03-02T10:01:00Z
pawkeeper --db clinic.db --actor reception tele-consult note 1 \
  --kind advice --body "Keep the cone on and recheck in a week"
pawkeeper --db clinic.db --actor reception tele-consult complete 1 \
  --outcome "Improving" --follow-up-required --at 2026-03-02T10:20:00Z
pawkeeper --db clinic.db tele-consult list --status completed
pawkeeper --db clinic.db tele-consult consents 1
pawkeeper --db clinic.db tele-consult notes 1
```

Laboratory orders (`lab order/collect/result`) track samples through
to results, flagging numeric analytes against their reference ranges;
`lab abnormal` lists every non-normal result with owner contact.

Reminders are an outbox (`reminder generate/list/mark-sent/
mark-failed`): generation collects booked appointments, due care
plans, unpaid invoices, recent abnormal lab results, expiring
policies and upcoming surgery cases, deduplicated;
an external sender delivers them and the outcome is marked back.

## Insurance claims

Insurers and per-animal policies carry the terms as stated: coverage
percent, annual limit, deductible, per-claim excess and co-pay percent,
plus pre-existing condition exclusions (a diagnosis code matched
exactly, or text matched as a substring of a claim line). A claim is
drafted from the lines of one or more issued invoices for the policy
animal's owner; an invoice line can only ever be on one claim. The
eligible amount is exact integer-cent arithmetic in a fixed order:
excluded lines off, then the policy-year deductible still remaining,
then the excess, then coverage percent and co-pay percent (each
floored, the remainder is the owner's), capped at the annual limit
still remaining. In-flight claims reserve their eligible amount;
denied claims free theirs again. Submission refuses until the
document checklist (invoice, clinical notes, and lab results when the
claim requires them) is attached, and freezes the figures. The claim
creator cannot record the insurer's decision, approved never exceeds
eligible, and a denial needs a reason. A payout reconciles to one of
the claim's invoices as an `insurance` payment, reducing the owner
balance; cumulative payouts cannot exceed the approved amount, the
payout recorder differs from both creator and decision recorder, and
the claim is `paid` when payouts reach the approved amount.
`claim ageing` buckets open claims by days since submission;
`claim insurer-summary` reports submitted/approved/paid, approval
rate and average days to decision per insurer. Active policies
expiring soon join the reminder outbox.

```bash
pawkeeper --db clinic.db --actor reception invoice create --owner-id 1
pawkeeper --db clinic.db --actor reception invoice add-line 2 \
  --description Surgery --unit-price 1000.00
pawkeeper --db clinic.db --actor manager invoice issue 2
pawkeeper --db clinic.db --actor manager insurer add --name PetCover
pawkeeper --db clinic.db --actor manager policy add --insurer-id 1 \
  --animal-id 1 --policy-number PC-100 --coverage-percent 80 \
  --annual-limit 5000.00 --deductible 100.00 --excess 25.00 \
  --copay-percent 10 --starts-on 2026-01-01 --ends-on 2026-12-31 \
  --exclusion-text dental
pawkeeper --db clinic.db --actor reception claim create --policy-id 1 \
  --invoice-id 2 --incident-on 2026-03-01 --description "limp surgery"
pawkeeper --db clinic.db --actor reception claim document 1 \
  --kind invoice --reference inv-2 --received-on 2026-03-02
pawkeeper --db clinic.db --actor reception claim document 1 \
  --kind clinical_notes --reference notes-1 --received-on 2026-03-02
pawkeeper --db clinic.db --actor reception claim submit 1 \
  --submitted-at 2026-03-03T09:00:00Z
pawkeeper --db clinic.db --actor manager claim review 1
pawkeeper --db clinic.db --actor manager claim decide 1 \
  --approved 630.00 --decided-at 2026-03-13T09:00:00Z
pawkeeper --db clinic.db --actor cashier claim payout 1 \
  --invoice-id 2 --amount 630.00 --reference ins-pay-1 \
  --paid-at 2026-03-20T09:00:00Z
pawkeeper --db clinic.db claim insurer-summary
pawkeeper --db clinic.db claim ageing --on 2026-03-21
```

## Medicine inventory

Stock lives in batches with lot numbers and expiry dates and changes
only through movement rows. Dispensing is FEFO (earliest expiry
first), refuses expired batches, and refuses the whole request when
usable stock is short. Controlled medicines need a witness different
from the actor on every movement, and their movements form the
controlled-drug register.

```bash
pawkeeper --db clinic.db --actor reception medicine add \
  --sku AMOX --name Amoxicillin --unit tablets --reorder-level 10
pawkeeper --db clinic.db --actor reception medicine receive \
  --sku AMOX --lot L1 --expires-on 2027-12-01 --quantity 100
pawkeeper --db clinic.db --actor reception medicine dispense \
  --sku AMOX --quantity 14 --animal-id 1
pawkeeper --db clinic.db medicine expiring --within-days 60
pawkeeper --db clinic.db medicine register
pawkeeper --db clinic.db controlled register --from 2026-01-01 --to 2026-01-31
pawkeeper --db clinic.db controlled witness-audit --from 2026-01-01 --to 2026-01-31
```

## Procurement

Suppliers are reference data with a short code and a lead time in
days; each medicine can name a preferred supplier
(`medicine set-supplier`). A purchase order is drafted for one
supplier and one branch, its lines edited only while draft, then
submitted (never empty) and approved by someone who neither created
nor submitted it. Cancelling is possible until goods arrive.
Receiving against an approved order lands stock in a named lot with
a future expiry through the same movement ledger as a manual
receipt - controlled medicines still need a witness - and the order
derives `partially_received` or `received` from its lines;
receiving more than a line has outstanding refuses the whole
receipt and writes nothing. Totals are exact cents derived from the
lines. `purchase-order reorder` lists, per branch, medicines whose
usable stock is at or below their reorder level, with a suggested
quantity that tops stock up to twice the reorder level net of open
orders: `max(0, 2 * reorder_level - on_hand - on_order)`.
`purchase-order generate` drafts an order for one supplier's
preferred medicines from that report at an estimated unit cost,
expected after the supplier's lead time; because the draft itself
counts as on-order, generating twice does not duplicate it.
Suppliers import like other reference data; purchase orders export
for the record only.

```bash
pawkeeper --db clinic.db --actor manager supplier add \
  --code ACME --name "Acme Veterinary" --email orders@acme.example \
  --lead-time-days 3
pawkeeper --db clinic.db --actor reception medicine add \
  --sku BAND --name Bandages --unit rolls --reorder-level 20
pawkeeper --db clinic.db --actor manager medicine set-supplier \
  --sku BAND --supplier ACME
pawkeeper --db clinic.db purchase-order reorder
pawkeeper --db clinic.db --actor alice purchase-order generate \
  --supplier ACME --unit-cost 0.85
pawkeeper --db clinic.db --actor bob purchase-order submit 1
pawkeeper --db clinic.db --actor carol purchase-order approve 1
pawkeeper --db clinic.db --actor nurse purchase-order receive 1 \
  --sku BAND --lot B1 --expires-on 2099-12-01 --quantity 40
pawkeeper --db clinic.db purchase-order show 1
pawkeeper --db clinic.db supplier list
```

## Branches

Rooms, kennels, stock batches and stock counts belong to a branch, and
every staff member has a home branch. Owners and animals are
network-wide: an animal registered at one site can be seen or board at
another without re-registering. Room and kennel names are unique per
branch, so every site can have its own "Consult 1". An appointment's
room must be at the veterinarian's home branch, unless that branch
enforces its rota (below), in which case a published shift there is
the authority. An appointment's branch is its room's branch, and a
boarding stay's is its kennel's. Dispensing draws stock
from the branch named with `--branch`, else the branch of the visit it
is tied to, else `MAIN`. Stock moves between branches with
`medicine transfer`: FEFO, expiry preserved, both sides written to the
movement ledger in one transaction, and expired stock never transfers.
A branch can be deactivated only when it has no future appointments,
active boarding stays, unfinished surgery cases, open stock counts,
open referrals in either direction, open purchase orders or
unlocked timesheet periods; `MAIN` cannot be
deactivated, because it is the default. `branch summary` reports
counts, appointments, stays, stock and revenue per branch, with
revenue that belongs to no branch reported as unattributed instead of
being silently assigned to `MAIN`.

```bash
pawkeeper --db clinic.db --actor manager branch add \
  --code NORTH --name Northgate --timezone Europe/London
pawkeeper --db clinic.db --actor manager staff add \
  --name "Nina North" --role veterinarian --email nina@example.com \
  --branch NORTH
pawkeeper --db clinic.db --actor manager room add \
  --name "Consult 1" --kind consult --branch NORTH
pawkeeper --db clinic.db --actor reception appointment book \
  --animal-id 1 --veterinarian-id 2 --room-id 2 \
  --starts-at 2026-01-06T10:00:00Z --duration-minutes 30 \
  --reason "annual check"
pawkeeper --db clinic.db --actor reception medicine transfer \
  --sku AMOX --quantity 10 --from-branch MAIN --to-branch NORTH
pawkeeper --db clinic.db branch summary
pawkeeper --db clinic.db branch list
```

## Referrals

A referral hands an animal from the referring veterinarian's branch
to exactly one destination: another branch (optionally naming the
receiving veterinarian there, who must be based at that branch) or
an external specialist named in free text. Referring to the origin
branch, or naming both destinations or neither, refuses. Urgency
sets the response window - `expires-on` defaults 2 days out for an
emergency, 14 for urgent and 60 for routine - and the window bounds
the wait for an answer, not the treatment: `referral expire` sweeps
sent referrals past their window to `expired`, accepting late
refuses, and a draft held past its window can no longer be sent.
The clinical summary is always required, and urgent and emergency
referrals need at least one attached document (`history`, `lab`,
`imaging`, `consent` or `other`) before they can be sent; routine
referrals may go with the summary alone. For an internal referral
the actor who sent it cannot accept or decline it - the destination
answers for itself - while an external answer is recorded by the
sending clinic, so that side is exempt. Scheduling links a booked
appointment for the same animal starting after the referral was
sent, with the receiving veterinarian when one is named (otherwise
at the destination branch), and no appointment serves two
referrals. Completion requires an outcome and cannot predate the
appointment; declining and cancelling require a reason, and
cancelling is possible from any non-final state. `referral
awaiting` reports sent referrals still waiting, emergency first,
with counts by urgency and destination and overdue flags.

```bash
pawkeeper --db clinic.db --actor reception referral create \
  --animal-id 1 --referring-vet-id 1 --specialty cardiology \
  --urgency urgent --reason "heart murmur" \
  --clinical-summary "Grade 3 murmur, bright, eating well" \
  --to-branch NORTH --receiving-vet-id 2
pawkeeper --db clinic.db --actor reception referral document 1 \
  --kind history --reference history-1
pawkeeper --db clinic.db --actor reception referral send 1
pawkeeper --db clinic.db referral awaiting
pawkeeper --db clinic.db --actor north-reception referral accept 1
pawkeeper --db clinic.db --actor reception appointment book \
  --animal-id 1 --veterinarian-id 2 --room-id 2 \
  --starts-at 2099-01-06T10:00:00Z --duration-minutes 30 \
  --reason "cardiology referral"
pawkeeper --db clinic.db --actor north-reception referral schedule 1 \
  --appointment-id 3
pawkeeper --db clinic.db --actor north-reception referral note 1 \
  --body "Echo booked with cardiology"
pawkeeper --db clinic.db --actor north-reception referral complete 1 \
  --outcome "Echo normal; recheck in a year" \
  --at 2099-01-06T11:00:00Z
pawkeeper --db clinic.db referral list --status completed
pawkeeper --db clinic.db referral show 1
pawkeeper --db clinic.db referral documents 1
pawkeeper --db clinic.db referral notes 1
```

## Client communications

Each owner has communication preferences (preferred channel, language,
marketing opt-in, appointment/lab toggles, quiet hours) and an
append-only consent record per purpose (`marketing`, `appointment`,
`lab`, `billing`); the latest consent row is the current position.
An owner who has stated nothing reads as the defaults - email,
English, marketing off, appointment and lab messages on, no quiet
hours - flagged `is_default`, never as a stated choice. Marketing is
strict: it needs the opt-in *and* a granted marketing consent.
Transactional purposes are allowed unless the owner explicitly
declined or revoked that purpose, and the appointment/lab toggles
switch those two off. A preferred channel of `none` blocks every
outbound purpose except billing. Quiet hours are a UTC `HH:MM`
window, overnight allowed; a message queued inside them carries
`scheduled_after` at the window's end and cannot be marked sent
before then. `consent check` reports the decision (`allowed`,
`deliverable_now`, `reason`) without queueing anything. The log
records outbound messages (`queued -> sent -> delivered`, or
`failed` with a reason) and inbound ones (`received`, always
recordable); Pawkeeper records messages, it does not send them, so
`mark-sent` is the clinic noting its own channel sent it.
`communication summary` counts by purpose and status, and
`communication stale` lists queued messages nobody sent.
Preferences import like other reference data; consent records and
the log export for the record only.

```bash
pawkeeper --db clinic.db preference show --owner-id 1
pawkeeper --db clinic.db --actor reception preference set --owner-id 1 \
  --preferred-channel sms --marketing-opt-in \
  --quiet-hours-start 22:00 --quiet-hours-end 07:00
pawkeeper --db clinic.db --actor reception consent record --owner-id 1 \
  --purpose marketing --status granted --method electronic
pawkeeper --db clinic.db consent check --owner-id 1 \
  --purpose marketing --channel sms --at 2026-01-05T10:00:00Z
pawkeeper --db clinic.db --actor reception communication queue \
  --owner-id 1 --animal-id 1 --channel sms --purpose marketing \
  --body "Dental month: 20% off scale and polish" \
  --at 2026-01-05T10:00:00Z
pawkeeper --db clinic.db --actor reception communication mark-sent 1 \
  --at 2026-01-05T10:01:00Z
pawkeeper --db clinic.db --actor reception communication mark-delivered 1 \
  --at 2026-01-05T10:02:00Z
pawkeeper --db clinic.db --actor reception communication record-inbound \
  --owner-id 1 --channel phone --purpose appointment \
  --body "Owner rang to move Thursday's visit"
pawkeeper --db clinic.db communication list --owner-id 1
pawkeeper --db clinic.db communication summary --owner-id 1
pawkeeper --db clinic.db communication stale --as-of 2026-01-06T10:00:00Z
```

## Staff rotas

Each branch plans one ISO week (Monday to Sunday, UTC) at a time.
Shifts are added to a draft week as `planned`; publishing the week
locks them - a published shift can only be cancelled with a reason, or
completed once it has ended, and cover added to a published week is
published immediately. A shift's branch need not be the staff
member's home branch: covering another site is the point of a rota.
The role on shift must be the person's registered role.

Working-time rules are refusals, not warnings: no overlapping shifts
for one person, at least 11 hours of rest between shifts, at most 16
hours per shift and 48 hours per ISO week (a Sunday-night shift is
split between the two weeks it touches). Cancelled shifts free the
person; planned, published and completed shifts all count.

Enforcement is opt-in per branch and off by default, so an existing
database keeps booking exactly as before. With
`rota enforcement CODE on`, booking, rescheduling and waitlist
promotion at that branch require a published (or completed)
veterinarian shift covering the whole appointment - which is also
what lets a visiting veterinarian work there; surgery requires cover
for both surgeon and anaesthetist in their own roles. Cancelling a
shift that covers booked appointments or surgery cases at an
enforced branch refuses until they are moved. Two published shifts of the same role can swap people
with the counterpart's acceptance and a manager's approval; approval
re-checks rest, weekly hours and stranded appointments, and the
exchange is atomic. `rota coverage` reports staff and minutes by role
per branch and day plus the minutes of the 08:00-20:00 UTC operating
window with no veterinarian; `rota hours` reports rostered minutes
and overtime past 40 hours per person for a week.

```bash
pawkeeper --db clinic.db --actor manager rota add --staff-id 1 \
  --branch NORTH --starts-at 2026-01-07T08:00:00Z \
  --ends-at 2026-01-07T16:00:00Z
pawkeeper --db clinic.db --actor manager rota publish \
  --branch NORTH --week 2026-01-05
pawkeeper --db clinic.db --actor manager rota enforcement NORTH on
pawkeeper --db clinic.db --actor manager rota add --staff-id 2 \
  --branch NORTH --starts-at 2026-01-08T08:00:00Z \
  --ends-at 2026-01-08T16:00:00Z
pawkeeper --db clinic.db --actor reception rota swap-request \
  --shift-id 1 --counterpart-shift-id 2 --reason "family event"
pawkeeper --db clinic.db --actor reception rota swap-respond 1 \
  --staff-id 2 --accept
pawkeeper --db clinic.db --actor manager rota swap-approve 1
pawkeeper --db clinic.db --actor reception appointment book \
  --animal-id 1 --veterinarian-id 2 --room-id 2 \
  --starts-at 2026-01-07T10:00:00Z --duration-minutes 30 \
  --reason "rota cover check"
pawkeeper --db clinic.db rota coverage \
  --from 2026-01-05 --to 2026-01-11 --branch NORTH
pawkeeper --db clinic.db rota hours --week 2026-01-05
```

## Payroll hours

Timesheets turn the rota into pay. A period is one branch's pay
window (never overlapping another period at that branch) and moves
`open -> submitted -> approved -> exported -> locked`. While open,
`timesheet generate` reconciles entries with the branch's published
and completed shifts overlapping the window - planned and cancelled
shifts pay nobody, a shift's minutes are clipped to the window and
attributed to the UTC day they start, and regenerating updates or
removes entries whose shifts changed or were cancelled while leaving
manual entries (overtime, on-call, leave, corrections) untouched, so
running it twice never duplicates. One day holds at most 1440 minutes
per person across all entries; a manual entry or a generation that
would cross that refuses whole. Submitting an empty period refuses,
and the approver must differ from both the creator and the submitter.

Pay rates are hourly amounts effective from a date (`pay-rate set`;
setting the same date again corrects it). `timesheet report` totals
minutes by kind per person, flags overtime - worked minutes past 8
hours in a day or 40 in an ISO week, the larger figure, never
double-counted, with no premium multiplier - and computes gross in
exact cents: each entry at the rate in force on its work date, summed
per person and rounded half-up once per person. A person with a work
date no rate covers is listed under `missing_rates` with no gross,
never paid zero silently, and `timesheet export` refuses until a
rate covers them. Export writes one CSV row per person
(formula-neutralised, `0600`) and marks the period exported; it can
then only be locked. An unlocked period blocks branch deactivation.
Pay rates, periods and entries export for the record only.

```bash
pawkeeper --db clinic.db --actor manager pay-rate set --staff-id 1 \
  --hourly 60.00 --effective-from 2026-01-01
pawkeeper --db clinic.db --actor manager pay-rate set --staff-id 2 \
  --hourly 30.00 --effective-from 2026-01-01
pawkeeper --db clinic.db --actor alice timesheet create --branch NORTH \
  --starts-on 2026-01-05 --ends-on 2026-01-11
pawkeeper --db clinic.db --actor alice timesheet generate 1
pawkeeper --db clinic.db --actor alice timesheet entry-add 1 \
  --staff-id 1 --work-date 2026-01-09 --minutes 480 --kind leave \
  --note "annual leave"
pawkeeper --db clinic.db timesheet report 1
pawkeeper --db clinic.db --actor bob timesheet submit 1
pawkeeper --db clinic.db --actor carol timesheet approve 1
pawkeeper --db clinic.db --actor manager timesheet export 1 \
  --out payroll.csv
pawkeeper --db clinic.db --actor manager timesheet lock 1
pawkeeper --db clinic.db timesheet show 1
pawkeeper --db clinic.db --actor manager pay-rate list
```

## Surgery and anaesthesia

The procedure catalogue (`procedure add/list/deactivate`) carries a
typical duration and an optional price-list link. A surgery case
occupies four resources at once - surgeon (a veterinarian),
anaesthetist (a veterinarian or nurse, never the surgeon), a theatre
room of kind `surgery`, and the animal - and conflicts are checked
against appointments and other cases through one shared rule, so
neither can double-book the other. The theatre's branch governs both
people: home-branch, or published rota cover in each person's own
role where the branch enforces its rota. Cancelled and postponed
cases (reason required) free the slot; rescheduling re-checks team,
branch and clashes.

The lifecycle is `scheduled -> admitted -> anaesthetised ->
in_progress -> recovery -> discharged`. Anaesthesia refuses until
the pre-op checklist is complete: fasting confirmed, consent signed,
bloodwork done and a weight recorded. Protocol drugs are planned
with an exact Decimal dose (mg/kg x recorded weight; a missing
weight refuses rather than guessing) and administered by dispensing
real stock FEFO from the theatre's branch, so controlled medicines
need their witness and the movement ledger names the case. Vitals
observations are range-checked per metric, with a min/max/latest
trend summary; complications are logged with severity and resolved
explicitly. Discharge needs recovery, written post-op instructions
and an outcome, refuses while planned drugs are unresolved, and can
book the follow-up appointment plus its reminder atomically.
`invoice from-surgery` drafts the procedure charge plus administered
drugs exactly once, refusing any unpriced item instead of dropping
it. Upcoming cases join the reminder outbox, and `report surgery`
shows theatre utilisation and outcomes by procedure and status.

```bash
pawkeeper --db clinic.db --actor reception staff add \
  --name "Alan Turing" --role nurse --email alan@example.com
pawkeeper --db clinic.db --actor reception room add \
  --name "Theatre 1" --kind surgery
pawkeeper --db clinic.db --actor manager price add \
  --code SPAY-FEE --name "Spay" --unit-price 450.00
pawkeeper --db clinic.db --actor manager price add \
  --code KET-FEE --name "Ketamine vial" --unit-price 12.50
pawkeeper --db clinic.db --actor manager procedure add \
  --code SPAY --name Spay --typical-duration-minutes 60 \
  --price-code SPAY-FEE
pawkeeper --db clinic.db --actor reception medicine add \
  --sku KET --name Ketamine --unit vials --controlled
pawkeeper --db clinic.db --actor reception medicine receive \
  --sku KET --lot L1 --expires-on 2027-12-01 --quantity 5 \
  --witness wanda
pawkeeper --db clinic.db --actor reception surgery schedule \
  --animal-id 1 --procedure-code SPAY --surgeon-id 1 \
  --anaesthetist-id 3 --theatre-room-id 3 \
  --starts-at 2026-02-01T09:00:00Z
pawkeeper --db clinic.db --actor reception surgery admit 1
pawkeeper --db clinic.db --actor reception surgery checklist 1 \
  --fasting-confirmed --consent-signed --bloodwork-done
pawkeeper --db clinic.db --actor alan surgery plan-drug 1 --sku KET \
  --dose-mg-per-kg 5.5 --concentration-mg-per-ml 100 \
  --price-code KET-FEE
pawkeeper --db clinic.db --actor alan surgery administer-drug 1 \
  --witness grace --administered-at 2026-02-01T09:05:00Z
pawkeeper --db clinic.db --actor reception surgery anaesthetise 1
pawkeeper --db clinic.db --actor reception surgery start 1
pawkeeper --db clinic.db --actor alan surgery vitals 1 \
  --recorded-at 2026-02-01T09:20:00Z --heart-rate-bpm 110 \
  --spo2-percent 98 --temperature-c 38.4
pawkeeper --db clinic.db surgery vitals-trend 1
pawkeeper --db clinic.db --actor reception surgery recovery 1
pawkeeper --db clinic.db --actor reception surgery discharge 1 \
  --instructions "rest and lead walks" \
  --follow-up-at 2026-02-08T09:00:00Z --follow-up-room-id 1
pawkeeper --db clinic.db --actor reception invoice from-surgery --case-id 1
pawkeeper --db clinic.db report surgery --from 2026-02-01 --to 2026-02-28
```

## Import, export and backup

Any entity (including rota weeks, shifts, swaps, pay rates,
timesheet periods and entries, insurers, policies,
claims, surgery procedures, cases, anaesthesia drugs, vitals and
complications) exports to CSV or
JSON, and `snapshot` writes every table
as one JSON document. Imports (branches, owners, animals, staff, rooms, price
items, medicines, kennels, surgery procedures, suppliers) apply row by row: bad rows are reported
with typed errors, good rows commit, and a partial import exits 1.
Backups are consistent SQLite copies; restore validates the backup
before it replaces the live database.

```bash
pawkeeper --db clinic.db export owners --format csv --out owners.csv
pawkeeper --db clinic2.db init
pawkeeper --db clinic2.db --actor reception import owners \
  --format csv --in owners.csv
pawkeeper --db clinic.db snapshot --out snapshot.json
pawkeeper --db clinic.db backup --out clinic-backup.db
pawkeeper --db clinic.db restore --from clinic-backup.db --force
```

One animal's whole record also exchanges as a FHIR-inspired JSON
bundle (`bundle export/import/validate`): deterministic, references
resolved inside the bundle, unknown types or fields refused, and
financial records exported for the record but reported
not-importable on import (a partial import exits 1). HL7-style
messages cover lab results (`hl7 lab`, an `ORU^R01`) and animal
demographics (`hl7 animal`, an `ADT^A08`), with delimiter escaping
and a strict `hl7 validate`. Neither format claims certification;
`docs/interoperability.md` states exactly what is and is not
guaranteed.

```bash
pawkeeper --db clinic.db --actor reception bundle export \
  --animal-id 1 --out biscuit.json
pawkeeper --db clinic.db bundle validate --in biscuit.json
pawkeeper --db clinic.db --actor reception lab order \
  --animal-id 1 --test-name CBC --sample-type blood --ordered-by 1
pawkeeper --db clinic.db --actor reception lab collect 1
pawkeeper --db clinic.db --actor reception lab result 1 \
  --analyte WBC --value 15.2 --resulted-by 1 --numeric-value 15.2 \
  --unit "10^9/L" --reference-low 6 --reference-high 17
pawkeeper --db clinic.db --actor reception hl7 lab --order-id 1 --out oru.hl7
pawkeeper --db clinic.db hl7 validate --in oru.hl7
pawkeeper --db clinic.db --actor reception hl7 animal --animal-id 1 --out adt.hl7
```

## Reporting

```bash
pawkeeper --db clinic.db report summary --date 2026-01-05
pawkeeper --db clinic.db report revenue --from 2026-01-01 --to 2026-01-31
pawkeeper --db clinic.db report balances
pawkeeper --db clinic.db report utilisation --from 2026-01-01 --to 2026-01-31
pawkeeper --db clinic.db report clinical --from 2026-01-01 --to 2026-01-31
pawkeeper --db clinic.db report vaccinations --on 2026-01-05 --within-days 30
pawkeeper --db clinic.db report surgery --from 2026-01-01 --to 2026-01-31
```

Revenue, balances, utilisation, clinical activity, vaccination
reminders and surgery theatre utilisation/outcomes are aggregated in
SQL over a validated period; money is reported in cents with a
formatted twin.

## Data quality

```bash
pawkeeper --db clinic.db quality list-checks
pawkeeper --db clinic.db quality check --severity info
pawkeeper --db clinic.db --actor manager quality repair --check policy_active_past_end
```

`quality check` runs a declarative registry of set-based checks over
the whole database and reports typed findings (severity
`error`/`warning`/`info`, stable code, entity, entity id, detail,
branch) with summary counts by severity and code. It covers
reference integrity beyond foreign keys (invoice/claim/surgery/
reminder links that resolve but disagree), stale records (booked
appointments in the past, checked-in animals never completed,
planned treatments older than 30 days, boarding past checkout,
published rota shifts never completed, policies active past their
end date, submitted claims ageing past `--claim-ageing-days`
(default 30), overdue unsent reminders), duplicates that slip past
exact-match unique constraints (same name and phone, microchip
case/spacing variants, staff email case variants, same medicine
name and unit under different SKUs - same-named rooms or kennels at
different branches are legal and not flagged), consistency
recomputed from ledgers (invoice totals against lines,
payments and credits (status itself derives in the
`invoice_totals` view, so only money against a draft or void
invoice can disagree); claim lines and payouts against invoices;
batch quantities and balance chains against stock movements, with
the controlled subset reusing the register balance proof; weights
older than a year; overdue boosters by the same latest-dose rule as
the vaccination report) and completeness (owners with no phone or
address, animals missing breed/weight/birth date/microchip, staff
at inactive branches). `--check CODE` and `--severity` filter the
registry (both repeatable); `--branch CODE` runs only checks whose
findings a branch owns, excluding global findings rather than
attributing them to that branch; `--as-of` judges staleness at a
past instant. Exit status: 1 when any error-severity finding is
present, 0 when clean or when only warnings/info are found, 2 for
unusable input such as an unknown check code.

Nothing is auto-mutated. Three checks have a safe repair - lapsing
policies past their end date, cancelling overdue unsent reminders,
expiring waitlist entries past their window - and `quality repair
--check CODE` only lists candidates until `--apply` is given; an
applied repair re-checks under the write lock and audits every row
it changes. Repairs are manager-only in strict mode; checks are
reads. `health` and the daily operations summary carry quality
error/warning/info counts, but stale data does not degrade health:
health judges the database, quality judges the data in it.

## End-of-life care

Every death has one general death record, whatever the manner:
`euthanasia`, `natural`, `inpatient`, `dead_on_arrival` or
`unknown`. Recording a euthanasia requires the client's consent
already on record - a reference, who recorded it and when, at or
before the act - an active attending veterinarian, an optional
staff witness and a reason category, and creates the linked death
record in the same transaction; `death record` records the other
manners (an inpatient death links and closes its admission, and
the hospital deceased exit creates its death record the same way).
The owner is snapshotted from the animal and the branch defaults
to the attending vet's or recorder's home branch. One death record
per animal, immutable once recorded: from that moment the animal
shows as `deceased` (derived from the record, never a stored
status) and new appointments, boarding stays, service bookings,
tele consults, home visits, surgery cases, admissions and waitlist
entries for it refuse. Bookings made before the death that still
lie ahead are never auto-cancelled; `death future-bookings` lists
them (and the `deceased_future_booking` quality check flags them)
for explicit operator cancellation. `death summary` counts deaths
per branch and manner. One body-care
arrangement hangs off each death, and its type decides the
forward-only lifecycle: an individual cremation runs `arranged ->
collected_by_provider -> cremated -> ashes_returned`, a communal
cremation completes after cremation, burial and donation are
collected then completed, and a client collection completes when
the client takes the body. Paw-print and keepsake requests, the
provider and the quoted fee ride on the arrangement;
`body-care collection-overdue` and `body-care ashes-overdue` list
the two waits a client feels, past 3 and 14 days by default.
Condolences are append-only rows against the death - a card and a
call both stay - and `condolence due` lists deaths still owed one
past the deadline (7 days by default). `euthanasia branch-summary`
and `body-care provider-summary` count deaths, arrangements,
condolences and fees per branch and per provider.

```bash
pawkeeper --db clinic.db --actor reception animal add \
  --owner-id 1 --name Mabel --species cat --sex female
pawkeeper --db clinic.db --actor reception euthanasia record \
  --animal-id 4 --attending-staff-id 1 \
  --consent-reference CONSENT-2026-041 --consent-recorded-by 3 \
  --consent-at 2026-05-01T09:00:00Z \
  --performed-at 2026-05-01T10:00:00Z \
  --reason-category terminal_illness --witness-staff-id 3 \
  --owner-present --method-notes "IV pentobarbital"
pawkeeper --db clinic.db euthanasia show 1
pawkeeper --db clinic.db --actor reception body-care arrange \
  --record-id 1 --type individual_cremation \
  --provider-name "Peaceful Paws" \
  --arranged-at 2026-05-01T11:00:00Z --paw-print --fee 180.00
pawkeeper --db clinic.db --actor reception body-care collect 1 \
  --at 2026-05-02T09:00:00Z
pawkeeper --db clinic.db --actor reception body-care cremate 1 \
  --at 2026-05-03T09:00:00Z
pawkeeper --db clinic.db body-care ashes-overdue --as-of 2026-05-25
pawkeeper --db clinic.db --actor reception body-care return-ashes 1 \
  --ashes-return-method collected_by_client \
  --ashes-returned-to "Ada Lovelace" --at 2026-05-26T09:00:00Z
pawkeeper --db clinic.db condolence due --as-of 2026-05-09
pawkeeper --db clinic.db --actor reception condolence record \
  --record-id 1 --channel post --sent-by 3 \
  --sent-at 2026-05-04T09:00:00Z --template-ref card-v1
pawkeeper --db clinic.db condolence list --record-id 1
pawkeeper --db clinic.db euthanasia branch-summary
pawkeeper --db clinic.db body-care provider-summary
pawkeeper --db clinic.db --actor reception animal add \
  --owner-id 1 --name Rex --species dog --sex male
pawkeeper --db clinic.db --actor reception death record \
  --animal-id 5 --manner natural --died-at 2026-05-02T08:00:00Z \
  --recorded-by 3 --cause "heart failure" --notes "died at home"
pawkeeper --db clinic.db death show 2
pawkeeper --db clinic.db death list --manner natural
pawkeeper --db clinic.db death summary
pawkeeper --db clinic.db death future-bookings
```

## Diagnostic imaging

Imaging studies - `radiography`, `ultrasound`, `ct`, `mri` or
`endoscopy`, each for a body region with a clinical indication -
move `requested -> scheduled -> performed -> reported -> closed`,
or are cancelled with a reason before they are performed; an urgent
study may be performed straight from requested. The branch defaults
to the requester's home branch, a study may link the visit that
prompted it, sedation (`sedation` or `general_anaesthesia`) carries
its anaesthesia link note, and a study referred out names the
external provider. A new request for a deceased animal refuses.
The report is one row per study, written by a veterinarian after
the study was performed, with findings, impression and an optional
recommendation; measurements (one label at a time) hang off a
performed study. A critical report must record who was told and
when before the study may close, and
`imaging critical-uncommunicated` lists every critical report still
waiting on that call. `imaging unreported-overdue` lists performed
studies awaiting a report past the window (2 days by default),
`imaging turnaround` reports request-to-performed and
performed-to-reported average and median minutes per modality, and
`imaging modality-summary` / `imaging branch-summary` count studies
by status with critical, unreported and fee totals, zero rows
included. Open studies block branch deactivation, and the quality
registry flags unreported-overdue studies, uncommunicated critical
findings and visit links for another animal. Studies, reports and
measurements export for the record only.

```bash
pawkeeper --db clinic.db --actor reception imaging request \
  --animal-id 1 --modality radiography --body-region thorax \
  --indication "persistent cough" --requested-by 1 --priority urgent \
  --requested-at 2026-05-10T09:00:00Z --fee 120.00
pawkeeper --db clinic.db --actor reception imaging schedule 1 \
  --scheduled-at 2026-05-10T10:30:00Z
pawkeeper --db clinic.db --actor reception imaging perform 1 \
  --performed-by 1 --performed-at 2026-05-10T10:45:00Z
pawkeeper --db clinic.db --actor reception imaging measure 1 \
  --label "mass diameter" --value 31.5 --unit mm --recorded-by 1 \
  --recorded-at 2026-05-10T11:00:00Z
pawkeeper --db clinic.db --actor reception imaging report 1 \
  --reporter-id 1 --findings "soft tissue mass, left caudal lobe" \
  --impression "neoplasia cannot be excluded" \
  --recommendation "CT staging" --critical \
  --reported-at 2026-05-10T15:00:00Z
pawkeeper --db clinic.db imaging critical-uncommunicated --as-of 2026-05-11
pawkeeper --db clinic.db --actor reception imaging communicate 1 \
  --communicated-to "Ada Lovelace" \
  --communicated-at 2026-05-10T16:00:00Z
pawkeeper --db clinic.db --actor reception imaging close 1
pawkeeper --db clinic.db imaging show 1
pawkeeper --db clinic.db --actor reception imaging request \
  --animal-id 1 --modality mri --body-region head \
  --indication "seizures" --requested-by 1 \
  --requested-at 2026-05-11T09:00:00Z --sedation-type sedation \
  --sedation-notes "anaesthesia record 7" --external-referral \
  --external-provider "City Imaging" --fee 650.00
pawkeeper --db clinic.db imaging list --status requested
pawkeeper --db clinic.db imaging unreported-overdue --as-of 2026-05-20
pawkeeper --db clinic.db imaging turnaround
pawkeeper --db clinic.db imaging modality-summary
pawkeeper --db clinic.db imaging branch-summary
```

## Emergency triage and critical care

Triage scores an animal at the door on five categories - 1 red
(resuscitation), 2 orange (emergency), 3 yellow (urgent), 4 green
(standard), 5 blue (non-urgent) - with the vitals snapshot taken
then: heart and respiratory rate, temperature, mucous membrane,
capillary refill time, pain score and mentation, all range-checked.
The disposition (`admit`, `treat_and_discharge`, `refer`,
`euthanasia_discussed`, `dead_on_arrival`) may stay pending while
the animal waits; each category carries a reassessment target
(15/30/60/120/240 minutes) and `triage reassessment-overdue` lists
undispositioned animals past it. A snapshot that reads sicker than
its category surfaces derived `red_flags` warnings for review -
never a refusal, because the assessor may know what the snapshot
does not say. An `admit` disposition may link the admission it led
to. A deceased animal refuses new triage except recording that it
was dead on arrival, which creates (or links) the
`dead_on_arrival` death record in the same transaction, at category
1 with no vitals snapshot. `triage summary` counts assessments per
category with the disposition split and average minutes to
disposition.

Critical-care monitoring charts watch an animal - usually the
admission it belongs to, one active chart per admission - at a
fixed interval of 5 to 1440 minutes. Observations chart heart and
respiratory rate, temperature, SpO2, blood pressure as a pair, pain
and mentation, only while the chart is active; `critical-care
overdue` lists active charts past their interval, `critical-care
trend` summarises first/latest/min/max/average per parameter with a
deterioration verdict (pain up three or more, or heart rate up 30%
and 20 bpm, since the chart began), and closing a chart requires a
reason. Recording a death closes the animal's active charts.
Undispositioned triage and active charts block branch
deactivation, the quality registry flags overdue reassessments and
observations, and assessments, charts and observations export for
the record only.

```bash
pawkeeper --db clinic.db --actor reception triage assess \
  --animal-id 1 --assessed-by 1 \
  --presenting-complaint "collapsed at home" --category 2 \
  --assessed-at 2026-05-12T09:00:00Z --heart-rate 170 \
  --respiratory-rate 36 --temperature-c 39.6 \
  --mucous-membrane pale --crt-seconds 2.5 --pain-score 6 \
  --mentation dull
pawkeeper --db clinic.db triage reassessment-overdue \
  --as-of 2026-05-12T09:45:00Z
pawkeeper --db clinic.db --actor reception admission admit \
  --animal-id 1 --cage-id 1 --attending-vet-id 1 \
  --reason collapsed --admitted-at 2026-05-12T09:20:00Z
pawkeeper --db clinic.db --actor reception triage disposition 1 \
  --disposition admit --disposition-at 2026-05-12T09:25:00Z \
  --admission-id 2
pawkeeper --db clinic.db triage show 1
pawkeeper --db clinic.db triage list --pending-only
pawkeeper --db clinic.db triage summary
pawkeeper --db clinic.db --actor reception critical-care chart-start \
  --admission-id 2 --started-by 1 --interval-minutes 30 \
  --started-at 2026-05-12T09:30:00Z
pawkeeper --db clinic.db --actor reception critical-care observe 1 \
  --observer-id 1 --observed-at 2026-05-12T09:30:00Z \
  --heart-rate 140 --respiratory-rate 28 --temperature-c 39.2 \
  --spo2-percent 97 --systolic-bp 105 --diastolic-bp 65 \
  --pain-score 5 --mentation quiet
pawkeeper --db clinic.db --actor reception critical-care observe 1 \
  --observer-id 1 --observed-at 2026-05-12T10:00:00Z \
  --heart-rate 125 --pain-score 4 --temperature-c 38.9
pawkeeper --db clinic.db critical-care trend 1
pawkeeper --db clinic.db critical-care overdue \
  --as-of 2026-05-12T11:00:00Z
pawkeeper --db clinic.db critical-care summary \
  --as-of 2026-05-12T11:00:00Z
pawkeeper --db clinic.db --actor reception critical-care chart-close 1 \
  --closed-by 1 --reason "stable, stepping down" \
  --closed-at 2026-05-12T11:00:00Z
pawkeeper --db clinic.db critical-care chart-show 1
pawkeeper --db clinic.db critical-care chart-list --status closed
```

## Pharmacy dispensing

A prescription is a veterinarian's authorisation for one animal to
receive one catalogued medicine at one branch: a dose instruction, a
quantity per fill and the repeats authorised, so the total that may
ever be dispensed is `quantity * (repeats + 1)` and dispensing the
last of it completes the prescription. `expired` is derived from the
expiry date rather than stored. Dispensing draws the branch's stock
FEFO through the same movement ledger as manual dispensing - expired
batches refused, controlled medicines witnessed, closed sign-off
periods honoured - in the same transaction as the dispensing event
and its batch snapshot, and prints a deterministic label (animal,
owner, medicine, dose, warnings, lots and expiries, repeats
remaining) that `pharmacy label` reproduces exactly for any past
fill. Clients ask for the next fill with `refill-request` (one
pending per prescription, decided by a veterinarian; approval does
not itself dispense), and `pharmacy refill-due` lists prescriptions
running out soon - judged by the last fill's supply at the prescribed
daily quantity, or the expiry when none was prescribed - flagging an
adherence gap when a linked chronic medication schedule's last 30
days fall below 80% taken. Branch, medicine and prescriber summaries
count prescriptions and fills over an optional period, zeroes
included.

```bash
pawkeeper --db clinic.db --actor reception pharmacy prescribe \
  --animal-id 1 --prescriber-id 1 --sku AMOX \
  --dose-instructions "1 tablet twice daily with food" \
  --quantity 14 --repeats 2 --quantity-per-day 2 \
  --issued-at 2026-05-12T12:00:00Z --expires-on 2027-05-12 \
  --warnings "Give with food"
pawkeeper --db clinic.db --actor reception pharmacy dispense 1 \
  --dispensed-by 1 --dispensed-at 2026-05-12T12:05:00Z
pawkeeper --db clinic.db pharmacy label 1
pawkeeper --db clinic.db pharmacy show 1
pawkeeper --db clinic.db pharmacy list --status active
pawkeeper --db clinic.db pharmacy events --prescription-id 1
pawkeeper --db clinic.db --actor reception pharmacy refill-request 1 \
  --requested-by Ada --channel phone \
  --requested-at 2026-05-19T09:00:00Z
pawkeeper --db clinic.db pharmacy refill-list --status pending
pawkeeper --db clinic.db --actor reception pharmacy refill-approve 1 \
  --decided-by 1 --decided-at 2026-05-19T10:00:00Z
pawkeeper --db clinic.db pharmacy refill-due --as-of 2026-05-19
pawkeeper --db clinic.db --actor reception pharmacy dispense 1 \
  --dispensed-by 1 --dispensed-at 2026-05-19T11:00:00Z \
  --refill-request-id 1
pawkeeper --db clinic.db pharmacy branch-summary
pawkeeper --db clinic.db pharmacy medicine-summary
pawkeeper --db clinic.db pharmacy prescriber-summary
```

## Treatment estimates and client consent

An estimate is a priced proposal for one animal's treatment at one
branch, valid until a named date, carrying the same discount and tax
rate (basis points) an invoice carries - so acceptance converts to a
draft invoice at exactly the estimated total. Lines price from the
price list, a named unit price, or a catalogued medicine; totals and
the deposit due (a fixed amount or a percentage of the total) are
derived in SQL, never stored. Lines and terms are editable only in
draft: once sent, changing them means `revise`, which supersedes the
sent estimate with a new draft and keeps what the client was shown.
Acceptance requires a recorded client consent - who accepted, over
which channel, and the exact consent text snapshotted with its
version and hash - and must land within validity; declining requires
a reason, and a sent estimate past validity reads `expired`.
Deposits are recorded against the estimate, capped at the deposit
due, and `variance` pairs each converted estimate with its invoice
actuals so estimate-versus-actual drift is visible. `expiring` lists
sent estimates nearing validity, and the branch/creator summaries
report acceptance rates with zeroes included. `document` prints the
deterministic client-facing rendering - lines, totals, deposit and
the consent snapshot with its hash - exactly as shown.

```bash
pawkeeper --db clinic.db --actor reception estimate create \
  --animal-id 1 --title "Dental surgery" --valid-until 2027-06-30 \
  --tax-rate-bps 1000 --deposit-percent-bps 2500
pawkeeper --db clinic.db --actor reception estimate add-line 1 \
  --description Anaesthesia --unit-price 200.00
pawkeeper --db clinic.db --actor reception estimate add-line 1 \
  --description Extraction --quantity 2 --unit-price 75.50
pawkeeper --db clinic.db estimate show 1
pawkeeper --db clinic.db estimate document 1
pawkeeper --db clinic.db --actor reception estimate send 1
pawkeeper --db clinic.db --actor reception estimate consent 1 \
  --accepted-by Ada --channel in_person
pawkeeper --db clinic.db --actor reception estimate accept 1
pawkeeper --db clinic.db --actor cashier estimate deposit 1 \
  --amount 96.53 --method card --reference txn-9
pawkeeper --db clinic.db --actor reception estimate convert 1
pawkeeper --db clinic.db estimate variance
pawkeeper --db clinic.db estimate pipeline
pawkeeper --db clinic.db estimate expiring --within-days 14
pawkeeper --db clinic.db estimate branch-summary
pawkeeper --db clinic.db estimate creator-summary
```

## Equipment and facilities maintenance

Every machine a branch relies on - anaesthesia, imaging, lab,
surgical, sterilisation, monitoring and other kit - is registered
as an asset with its manufacturer, model, network-unique serial
number, acquisition and warranty dates, room and location.
Cold-chain assets carry a storage range that temperature logs are
judged against, each log snapshotting the range in force so an
excursion stays an excursion. Maintenance is scheduled per asset
and task (service, calibration, safety test, cleaning); the next
due date derives from the last done date, the interval and any
override on the latest record, never stored. A failed record - or
a critical fault - takes the asset out of service until a passing
record returns it; resolving the fault alone does not. `overdue`,
`due`, `calibration-due` (imaging and lab) and `warranty-expiring`
list what needs attention, and the asset, fault and cost summaries
report per branch and category with zeroes included, fault ageing
buckets included. In-service assets block branch deactivation.

```bash
pawkeeper --db clinic.db --actor manager equipment add \
  --name "Anaesthetic machine" --category anaesthesia \
  --acquired-on 2025-01-15 --serial-number SN-001 \
  --manufacturer Acme --model A1 --warranty-until 2027-01-15
pawkeeper --db clinic.db --actor manager equipment schedule-add \
  --asset-id 1 --task-type safety_test --interval-days 180 \
  --last-done-on 2025-06-01
pawkeeper --db clinic.db equipment overdue --as-of 2026-01-01
pawkeeper --db clinic.db --actor manager equipment record-add \
  --asset-id 1 --schedule-id 1 --result fail \
  --external-provider SafeCo --performed-at 2025-12-20T10:00:00Z \
  --cost 150.00
pawkeeper --db clinic.db equipment show 1
pawkeeper --db clinic.db --actor manager equipment record-add \
  --asset-id 1 --schedule-id 1 --result pass \
  --external-provider SafeCo --performed-at 2025-12-22T10:00:00Z \
  --certificate-reference CERT-1 --next-due-override 2026-06-30
pawkeeper --db clinic.db --actor reception equipment fault-report \
  --asset-id 1 --reported-by-staff-id 1 --severity critical \
  --description "Gas leak" --reported-at 2026-01-06T09:00:00Z
pawkeeper --db clinic.db --actor reception equipment fault-resolve 1 \
  --resolved-by-staff-id 1 --resolution "Seal replaced" \
  --resolved-at 2026-01-06T12:00:00Z
pawkeeper --db clinic.db --actor manager equipment record-add \
  --asset-id 1 --task-type service --result pass \
  --performed-by-staff-id 1 --performed-at 2026-01-06T13:00:00Z
pawkeeper --db clinic.db --actor manager equipment add \
  --name "Vaccine fridge" --category other \
  --acquired-on 2025-02-01 --serial-number SN-Fridge \
  --storage-min-c 2.0 --storage-max-c 8.0
pawkeeper --db clinic.db --actor reception equipment temp-log \
  --asset-id 2 --recorded-by-staff-id 1 --temperature-c 9.5 \
  --recorded-at 2026-01-07T08:00:00Z
pawkeeper --db clinic.db equipment excursions
pawkeeper --db clinic.db equipment temp-summary
pawkeeper --db clinic.db equipment due --as-of 2026-06-01
pawkeeper --db clinic.db equipment calibration-due --as-of 2026-06-01
pawkeeper --db clinic.db equipment warranty-expiring --as-of 2026-12-01
pawkeeper --db clinic.db equipment asset-summary --as-of 2026-01-08
pawkeeper --db clinic.db equipment fault-summary --as-of 2026-01-08
pawkeeper --db clinic.db equipment cost-summary
```

## Staff registration and CPD

Every clinician's standing with their professional body is a
registration row: the number is unique per body, at most one row
per person and body is active, and `overdue` / `expiring` list who
needs renewal attention. CPD activities record exact hours in
tenths against a role-and-year target; `summary` judges every
active staff member (zero-record staff included) and `shortfall`
names who is below target. Standing is flagged by the quality
checks rather than used to block clinical commands, because the
actor name is attribution, not identity.

```bash
pawkeeper --db clinic.db --actor manager registration add \
  --staff-id 1 --body "Veterinary Council" --number VC-1001 \
  --registered-on 2024-01-01 --renews-on 2026-01-01
pawkeeper --db clinic.db registration overdue --as-of 2026-06-01
pawkeeper --db clinic.db --actor manager registration renew 1 \
  --renews-on 2028-01-01
pawkeeper --db clinic.db registration expiring --as-of 2027-12-01
pawkeeper --db clinic.db registration branch-summary --as-of 2026-06-01
pawkeeper --db clinic.db --actor manager cpd requirement-set \
  --role veterinarian --year 2026 --target-hours 35
pawkeeper --db clinic.db --actor reception cpd record \
  --staff-id 1 --title "Anaesthesia update" --provider "CPD College" \
  --completed-on 2026-03-01 --hours 7.5 --category clinical \
  --evidence-reference CERT-9
pawkeeper --db clinic.db cpd summary --year 2026
pawkeeper --db clinic.db cpd shortfall --year 2026
pawkeeper --db clinic.db cpd category-summary --year 2026
```

## Pet health plans

A health plan is a subscription wellness product: a monthly price
for a term of whole months, including counted vaccinations, health
checks and parasite treatments per term year plus a dental
discount. Plans belong to one branch or sell network-wide.
Enrolling an animal generates its whole monthly payment schedule
in one transaction; one open enrolment per animal, entitlement use
cannot exceed the included counts, pausing freezes entitlement
use, and cancelling records the reason and settlement beside the
paid-to-date versus value-used variance. `arrears`,
`renewal-due`, the per-plan and per-branch summaries (zero rows
included) and due-versus-collected `revenue` are the reports a
subscription book is run from.

```bash
pawkeeper --db clinic.db --actor manager health-plan add \
  --code WELL12 --name "Wellness 12" --monthly-price 25.00 \
  --term-months 12 --vaccinations 2 --health-checks 2 \
  --parasite-treatments 4 --dental-discount-percent 10
pawkeeper --db clinic.db --actor reception plan-enrolment add \
  --animal-id 1 --plan-id 1 --started-on 2026-06-01 \
  --payment-method-note "card on file"
pawkeeper --db clinic.db --actor cashier plan-payment pay 1 \
  --paid-on 2026-06-01 --method card
pawkeeper --db clinic.db --actor reception plan-enrolment use 1 \
  --type vaccination --used-on 2026-06-15 --value 40.00 \
  --linked-record-reference vaccination:1
pawkeeper --db clinic.db plan-enrolment entitlements 1
pawkeeper --db clinic.db plan-enrolment arrears --as-of 2026-09-15
pawkeeper --db clinic.db plan-enrolment renewal-due \
  --within-days 30 --as-of 2027-05-15
pawkeeper --db clinic.db health-plan summary --as-of 2026-09-15
pawkeeper --db clinic.db plan-enrolment branch-summary \
  --as-of 2026-09-15
pawkeeper --db clinic.db plan-enrolment revenue \
  --from 2026-01-01 --to 2026-12-31
```



## Complaints, feedback and incidents

A complaint is logged against a client (and optionally their
animal) with a channel, category and severity; the practice owes
an acknowledgement within two days and a substantive response
within fourteen, both derived from receipt. It moves received ->
acknowledged -> investigating -> responded -> closed, can be
escalated from any open state, and is immutable once closed;
closing may agree a goodwill gesture. Clients at three or more
complaints are flagged as repeat clients. Feedback surveys carry
a 1-5 rating and an optional 0-10 NPS score, summarised per
branch and source with SQL-derived NPS. Clinical incidents are
graded by harm, reviewed by a second pair of eyes (never the
reporter, for severe harm or a death), and followed up with
owned corrective actions that must all complete before sign-off.

```bash
pawkeeper --db clinic.db --actor reception complaint add \
  --owner-id 1 --animal-id 1 --category clinical \
  --description "Waited two hours past the appointment" \
  --severity high --received-at 2026-06-01T10:00:00Z
pawkeeper --db clinic.db complaint ack-overdue --as-of 2026-06-04
pawkeeper --db clinic.db --actor reception complaint assign 1 --staff-id 1
pawkeeper --db clinic.db --actor reception complaint acknowledge 1 \
  --at 2026-06-02T09:00:00Z
pawkeeper --db clinic.db --actor reception complaint investigate 1
pawkeeper --db clinic.db --actor manager complaint respond 1 \
  --resolution "Apologised and explained the delay" \
  --at 2026-06-10T09:00:00Z
pawkeeper --db clinic.db --actor manager complaint close 1 --goodwill 25.00
pawkeeper --db clinic.db complaint branch-summary --as-of 2026-06-20
pawkeeper --db clinic.db complaint repeat-clients
pawkeeper --db clinic.db --actor reception feedback record \
  --owner-id 1 --animal-id 1 --rating 5 --nps 10 --source email \
  --visit-reference visit:1
pawkeeper --db clinic.db feedback branch-summary
pawkeeper --db clinic.db feedback source-summary
pawkeeper --db clinic.db feedback detractors
pawkeeper --db clinic.db complaint severity-summary
pawkeeper --db clinic.db complaint sla-summary
pawkeeper --db clinic.db feedback distribution
pawkeeper --db clinic.db complaint assignee-workload
pawkeeper --db clinic.db --actor reception incident report \
  --reported-by 1 --type medication --harm moderate \
  --description "Dose given two hours late" --animal-id 1 \
  --occurred-at 2026-06-01T08:00:00Z
pawkeeper --db clinic.db --actor reception incident action-add 1 \
  --action "Double-check look-alike stock" --owner-id 1 \
  --due-on 2026-06-05
pawkeeper --db clinic.db incident overdue-actions --as-of 2026-06-10
pawkeeper --db clinic.db incident unreviewed --as-of 2026-06-10
pawkeeper --db clinic.db --actor manager incident review 1 \
  --reviewer-id 1 --at 2026-06-11T09:00:00Z
pawkeeper --db clinic.db --actor reception incident action-complete 1 \
  --completed-on 2026-06-12
pawkeeper --db clinic.db --actor manager incident complete 1
pawkeeper --db clinic.db incident harm-summary
pawkeeper --db clinic.db incident type-summary
pawkeeper --db clinic.db incident action-workload
pawkeeper --db clinic.db incident review-timeliness
pawkeeper --db clinic.db incident branch-summary --as-of 2026-06-20
```

## Travel health certificates

Destination entry rules are recorded by the practice, never
seeded: whether rabies cover is required and the wait after the
dose, whether a tapeworm treatment must fall inside a window of
hours before travel, and how many hours before travel the
clinical examination may be. A certificate starts as a draft for
one living animal - client derived, microchip and the rabies
dose relied on snapshotted from the record - gathers its
examination and tapeworm stamps, and `readiness` names every
unmet requirement (exit 1 while any is unmet). Issuing re-checks
readiness and is the veterinarian's act under a unique
certificate number; an issued certificate is immutable, is used
for the journey or cancelled with a reason, and reads as
`expired` once its travel date passes unused.

```bash
pawkeeper --db clinic.db --actor reception animal add \
  --owner-id 1 --name Pepper --species dog --microchip 981020031234567
pawkeeper --db clinic.db --actor reception vaccination record \
  --animal-id 6 --vaccine rabies --administered-on 2026-06-01 \
  --interval-days 365 --administered-by 1
pawkeeper --db clinic.db --actor manager travel-rule set \
  --country GB --tapeworm --tapeworm-window-hours 120
pawkeeper --db clinic.db --actor reception travel-certificate add \
  --animal-id 6 --destination GB --travel-on 2026-07-01
pawkeeper --db clinic.db --actor reception travel-certificate record-exam 1 \
  --veterinarian-id 1 --at 2026-06-29T09:00:00Z
pawkeeper --db clinic.db --actor reception travel-certificate record-tapeworm 1 \
  --staff-id 1 --at 2026-06-29T10:00:00Z
pawkeeper --db clinic.db travel-certificate readiness 1 --as-of 2026-06-29
pawkeeper --db clinic.db --actor grace travel-certificate issue 1 \
  --veterinarian-id 1 --certificate-number GB-2026-001 \
  --at 2026-06-29T11:00:00Z
pawkeeper --db clinic.db travel-certificate expiring --as-of 2026-06-29
pawkeeper --db clinic.db travel-certificate drafts-soon --as-of 2026-06-29
pawkeeper --db clinic.db travel-certificate branch-summary --as-of 2026-06-29
pawkeeper --db clinic.db travel-certificate destination-summary --as-of 2026-06-29
pawkeeper --db clinic.db travel-certificate vet-summary --as-of 2026-06-29
pawkeeper --db clinic.db --actor reception travel-certificate use 1 \
  --at 2026-07-01T08:00:00Z
```

## Fluid therapy plans and treatment sheets

A fluid plan is the weight-based prescription behind the chart:
prescribed by a veterinarian for an animal in the ward (the animal
derived from the admission), at a rate in tenths of a ml/kg/hr
against the weight snapshot in tenths of a kg, with the
dehydration percentage the deficit derives from and the
maintenance and ongoing-losses allowances per day. Charted
administrations record the volume actually given and the losses
seen at the same check, so expected volume, variance and the
per-admission fluid balance all derive from recorded rows.
Stopping a plan requires the reason; completing it is the planned
end, and discharge waits for active plans as it does for orders.
The treatment sheet schedules medication, feeding, walks, wound
care and physio by role - a recurring series generated in one
transaction, each occurrence then done (never before it is due,
late flagged), missed or skipped with a reason - with the overdue
list and per-role ward workload beside it.

```bash
pawkeeper --db clinic.db --actor grace fluid-plan prescribe \
  --admission-id 2 --prescribed-by 1 --fluid-type lactated_ringers \
  --rate-ml-per-kg-hr-tenths 50 --weight-kg-tenths 82 \
  --dehydration-percent 5 --maintenance-ml-per-day 410 \
  --ongoing-losses-ml-per-day 100 --started-at 2026-07-02T09:00:00Z
pawkeeper --db clinic.db --actor reception fluid-plan administer 1 \
  --recorded-by 2 --volume-ml 160 --losses-ml 30 --route iv \
  --recorded-at 2026-07-02T13:00:00Z
pawkeeper --db clinic.db fluid-plan show 1
pawkeeper --db clinic.db fluid-plan administrations 1
pawkeeper --db clinic.db fluid-plan balance --admission-id 2
pawkeeper --db clinic.db --actor reception treatment-task schedule \
  --admission-id 2 --task-type medication \
  --description "maropitant 8 mg IV" \
  --scheduled-at 2026-07-02T10:00:00Z --assigned-role nurse \
  --interval-hours 8 --occurrences 3
pawkeeper --db clinic.db --actor reception treatment-task done 1 \
  --done-by 2 --at 2026-07-02T10:20:00Z
pawkeeper --db clinic.db treatment-task list --admission-id 2
pawkeeper --db clinic.db treatment-task overdue \
  --as-of 2026-07-03T09:00:00Z
pawkeeper --db clinic.db treatment-task workload \
  --as-of 2026-07-03T09:00:00Z
pawkeeper --db clinic.db --actor reception fluid-plan stop 1 \
  --stopped-by 1 --reason "eating and drinking" \
  --at 2026-07-03T09:00:00Z
```

## Credit control and debt management

Each client can carry one credit account: an agreed limit and
payment terms in days, active, on hold (with the reason) or
closed. Debt itself is never stored - it derives from issued
invoice balances - so the account shows the debt, the available
credit and an over-limit flag that cannot drift from the ledger.
Aged debt buckets what is owed by days past terms (current,
1-30, 31-60, 61-90, 90+) per client, across every client, and
per branch with zero rows; an invoice belongs to its anchor's
branch, or the main branch when unanchored. Holding an account
blocks nothing - clinical care and invoicing continue - but an
invoice issued to a held client is flagged by the quality
registry. Debt chases record the pursuit stage by stage
(reminder, first notice, final notice, referral; referral needs
a final notice behind it or a recorded manager override), and a
payment plan snapshots the debt and spreads it over weekly or
monthly instalments summing exactly to the snapshot, the
remainder on the last; an instalment more than fourteen days
overdue defaults the plan until the arrears are paid.

```bash
pawkeeper --db clinic.db --actor manager credit-account set \
  --owner-id 1 --credit-limit 500.00 --terms-days 30
pawkeeper --db clinic.db credit-account show --owner-id 1
pawkeeper --db clinic.db credit-account over-limit
pawkeeper --db clinic.db debt aged --owner-id 1
pawkeeper --db clinic.db debt list
pawkeeper --db clinic.db debt branch-summary
pawkeeper --db clinic.db --actor reception debt-chase record \
  --owner-id 1 --channel email --stage reminder \
  --outcome "statement sent" --next-action-on 2027-01-15
pawkeeper --db clinic.db debt-chase due
pawkeeper --db clinic.db --actor cashier payment-plan create \
  --owner-id 1 --instalments 6 --frequency monthly
pawkeeper --db clinic.db payment-plan instalments 1
pawkeeper --db clinic.db --actor cashier payment-plan pay 1 \
  --sequence 1 --amount 50.00
pawkeeper --db clinic.db --actor manager credit-account hold \
  --owner-id 1 --reason "two missed instalments"
```

## Money

Money is integer USD cents everywhere. Amounts are parsed exactly:
fractional cents, thousands separators and currency symbols are refused
instead of rounded.

## Development

```bash
uv sync --locked --extra dev
uv run pytest
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src
```

### Dependency policy

Every dependency, direct and transitive, is capped at its last release
from December 2024 or earlier (`exclude-newer = "2024-12-31T23:59:59Z"` in
`pyproject.toml`, enforced by the committed lockfile). This is a deliberate
freeze: it trades prompt security updates for a reproducible, auditable
toolchain, and the cost of that trade is documented in `SECURITY.md`.

## Documentation

- `docs/architecture.md` - layering, storage and transaction rules
- `docs/command-reference.md` - every command and flag
- `docs/interoperability.md` - animal bundles and HL7-style messages
- `SECURITY.md` - security posture and the dependency freeze
- `CONTRIBUTING.md` - how to work on Pawkeeper
- `CHANGELOG.md` - release history
