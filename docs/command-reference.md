# Command reference

Global flags come before the command:

```text
vetora [--db PATH] [--json] [--actor NAME] <command> ...
vetora --version
```

- `--db PATH` - database file (default `vetora.db`); created `0600`.
- `--json` - machine-readable output, including errors on stderr.
- `--actor NAME` - required for every mutation; written to the audit log.

Exit codes: `0` answered, `1` negative/partial answer, `2` unusable
input or environment.

## init

```text
vetora init
```

Creates or migrates the database and reports the schema version.

## owner

```text
vetora owner add --name NAME --email EMAIL [--phone PHONE] [--address TEXT]
vetora owner list [--search TEXT] [--limit N]
```

Emails are unique and stored lower-case. `--search` matches name or email
literally; LIKE wildcards in the search text have no special meaning.

## animal

```text
vetora animal add --owner-id ID --name NAME --species SPECIES
                  [--breed TEXT] [--sex female|male|unknown] [--neutered]
                  [--birth-date YYYY-MM-DD] [--microchip TEXT]
                  [--weight-grams N]
vetora animal list [--owner-id ID] [--limit N]
```

The owner must exist. Microchip numbers are unique when present. Birth
dates must not be in the future; weight must be positive.

## staff

```text
vetora staff add --name NAME --role veterinarian|nurse|receptionist --email EMAIL
vetora staff list [--role ROLE]
```

## room

```text
vetora room add --name NAME --kind consult|surgery|imaging|isolation
vetora room list
```

Room names are unique.

## appointment

```text
vetora appointment book --animal-id ID --veterinarian-id ID --room-id ID
                        --starts-at ISO8601 --reason TEXT
                        [--duration-minutes N]
vetora appointment list [--status STATUS] [--veterinarian-id ID]
                        [--date YYYY-MM-DD] [--limit N]
vetora appointment check-in ID
vetora appointment complete ID
vetora appointment cancel ID
vetora appointment no-show ID
vetora appointment summary --date YYYY-MM-DD
```

`--starts-at` must carry a timezone offset (for example
`2026-01-05T10:00:00Z`). Duration defaults to 30 minutes and must be
between 5 minutes and 12 hours. Booking refuses overlaps on the
veterinarian, the room or the animal, and refuses staff who are not
active veterinarians. Status moves `booked -> checked_in -> completed`,
or to `cancelled` / `no_show` from `booked`; anything else is an
`invalid_state` error with exit code 1.
