# Interoperability: animal bundles and HL7-style messages

Pawkeeper can exchange one animal's record as a JSON bundle and emit
HL7-style messages for lab results and animal demographics. Both
formats are **inspired by** their standards, not certified
implementations of them:

- The bundle follows FHIR R4 resource names and reference style, but
  the field set is a closed Pawkeeper profile
  (`urn:pawkeeper:profile:animal-bundle:1`), veterinary fields ride in
  `urn:pawkeeper:extension:` extensions, and no FHIR conformance,
  validation against official profiles, or SMART/OAuth surface is
  claimed. A generic FHIR server will not accept these bundles
  unchanged, and Pawkeeper refuses bundles outside its profile.
- The messages follow HL7 v2 segment/field conventions for
  `ORU^R01` and `ADT^A08`, but there is no MLLP transport, no
  acknowledgement (ACK) handling, no message queue, and the
  segment/field subset below is all that is generated or accepted.
  No HL7 conformance claim is made.

What is guaranteed instead is internal consistency: a file Pawkeeper
writes always validates, exports are deterministic for the same
database state, files are created `0600`, and anything outside the
documented subset refuses with a typed error rather than being
silently dropped or half-read.

## Animal bundle

```bash
pawkeeper --db clinic.db --actor manager bundle export --animal-id 1 --out biscuit.json
pawkeeper --db clinic.db bundle validate --in biscuit.json
pawkeeper --db other.db --actor manager bundle import --in biscuit.json
```

`bundle export` writes every record that belongs to the animal:
`Organization` (branches), `RelatedPerson` (owner), `Patient` (the
animal; species, breed and neutered status are extensions),
`Practitioner` (staff), `Encounter` (visits, appointments and surgery
cases, distinguished by a `kind` extension),
`Condition` (diagnoses), `Immunization` (vaccinations),
`Observation` (lab results and surgery vitals), `MedicationRequest`
(treatments), `MedicationDispense` (dispensing movements),
`Coverage` (insurance policies), `Invoice` and `Claim`. Entries are
ordered by type then identity, references (`urn:pawkeeper:<kind>:<id>`)
always resolve inside the bundle, and money travels as integer-cent
extensions, never floats. `--since` drops dated records before an
instant (identity records stay) and `--branch CODE` keeps only one
branch's records; reference closure then prunes anything left
unreferenced, so the result still validates.

`bundle validate` checks the file alone: profile marker, exactly one
`Patient`, known resource types, the closed field set per type,
required fields, known extensions, unique identities and resolving
references. Unknown types, fields or extensions refuse (exit 2);
duplicate JSON keys and files over 10 MB refuse too.

`bundle import` recreates the clinical record through the same
domain creators the CLI uses, in one transaction with a savepoint
per resource. Duplicates are detected by natural keys (branch code,
owner/staff email, microchip, visit and vaccination identity, lab
analyte) and skipped with the existing row mapped, so re-importing
the same bundle is idempotent. Financial and audit-shaped resources
(`Coverage`, `Invoice`, `Claim`, `MedicationDispense`, and
appointment/surgery encounters and vitals observations) are
exported for the record and reported not-importable: recreating them
row by row would forge approvals, payments and stock history, the
same line entity import draws. Each failure is reported with its
typed error, good resources commit, and a partial import exits 1.
Exporting an imported animal reproduces the bundle semantically
(identities aside).

In strict-actor mode, bundle export needs a manager or veterinarian,
import needs a manager, and validate is a read.

## HL7-style messages

```bash
pawkeeper --db clinic.db --actor manager hl7 lab --order-id 1 --out oru.hl7
pawkeeper --db clinic.db --actor manager hl7 animal --animal-id 1 --out adt.hl7
pawkeeper --db clinic.db hl7 validate --in oru.hl7
```

`hl7 lab` writes an `ORU^R01`: `MSH`, `PID` (animal; species and
breed in PID-35/36, microchip as an MR identifier), `NK1` (owner),
`PV1` when the order is tied to a visit, `ORC`, `OBR` (test, sample
type, priority, ordered/collected times, ordering practitioner,
result status `F`/`P`) and one `OBX` per result (analyte, numeric
or text value, unit, reference range, abnormal flag `N`/`L`/`H`/`A`,
resulted time and practitioner).

`hl7 animal` writes an `ADT^A08` demographics update: `MSH`, `EVN`,
`PID`, `NK1`. Neutered status and weight have no field in this
subset and are not carried; use the bundle for the full record.

Values escape the HL7 delimiters (`|` as `\F\`, `^` as `\S\`, `~` as
`\R\`, `\` as `\E\`, `&` as `\T\`, CR/LF as `\X0D\`/`\X0A\`), segments
are CR-terminated, and message timestamps and control ids derive
from the record, so the same database state produces the same bytes.

`hl7 validate` parses the subset above and refuses anything else:
unknown message types or segments, wrong segment order, a missing
`PID`/`OBR`/`EVN`, bad `MSH-2` encoding characters, unknown or
unterminated escapes, control characters, and files over 1 MB all
exit 2 with a typed error. In strict-actor mode, generating a
message needs a manager or veterinarian; validate is a read.
