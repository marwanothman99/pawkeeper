# Security

## Reporting

Report suspected vulnerabilities privately to the maintainer named in
`pyproject.toml`. Please include the Pawkeeper version, the command that
triggered the issue and a minimal reproduction. Do not open a public issue
for an unpatched vulnerability.

## Posture

- The database file and its `-wal`/`-shm` sidecars are tightened to
  `0600` on open; they hold client contact details and medical notes.
- Every mutation requires a non-blank `--actor` and is written to the
  audit log in the same transaction as the change. By default the
  actor is attribution, not authentication: Pawkeeper trusts the local
  user who can already read the database file, and says so rather than
  pretending otherwise.
- Clinics can register actors with roles (`actor add`) and enable
  strict mode (`settings strict-actor --on`). In strict mode the CLI
  refuses mutations from unregistered or inactive actors and enforces
  a role matrix for sensitive commands (issuing/crediting invoices,
  taking payments and refunds, dispensing, exports, actor and settings
  administration, insurer/policy administration, claim decisions and
  payouts, surgery procedure administration and anaesthesia drug
  administration). Every command is classified read / any-registered-actor /
  role-restricted, and an unclassified command is refused fail-closed
  rather than defaulting to any registered actor. This is CLI authorisation, still not authentication:
  anyone who can read or write the database file directly can bypass
  it, so file permissions remain the real boundary.
- SQL values are always bound parameters. IN-lists are bound as one JSON
  parameter via `json_each`; identifiers never come from user input.
- LIKE wildcards in search text are escaped, so `%` searches literally.
- Money is parsed exactly with `Decimal`; fractional cents are refused.
  Invoice totals are derived from lines and payments, and segregation
  of duties separates invoice creation, issuing and payment recording
  by actor name. Controlled medicines require a second named witness
  on every stock movement, including anaesthesia administration,
  whose movement rows name the surgery case. The controlled-drug
  audit layer adds segregation on top: an investigation's resolver
  differs from its investigator, a reconciliation sign-off's signer
  differs from its counter (both manager-only in strict mode, as is
  register export), and a signed-off period is closed - controlled
  movements dated inside it are refused, so the register a manager
  signed cannot be quietly rewritten through the CLI. The register
  export carries a SHA-256 hash chain over its entries and `verify`
  recomputes it offline, so an exported register altered after
  writing is detected at the first broken entry. The honest limits:
  the chain cannot prove the database was honest at export time, a
  person with direct database write access can rewrite history and
  re-export a clean chain, and actor/witness names remain
  attribution, not authentication. Activity-pattern findings are
  deterministic review prompts, not evidence of wrongdoing. Exports
  are written `0600`, and CSV cells that could execute as spreadsheet
  formulas are neutralised.
- Invalid input fails loudly with a typed error. Nothing is clamped,
  defaulted or skipped silently.
- Pawkeeper makes no network calls and reads no secrets from the
  environment. There is nothing to leak to a third party. The only
  environment variables read are non-secret configuration
  (`PAWKEEPER_DB`, `PAWKEEPER_ACTOR`, `PAWKEEPER_LOG_*`).
- Logs carry the command, exit status and duration only - never client
  data or actor names.

## Dependency freeze

Every library, direct and transitive, is capped at its last release from
December 2024 or earlier. `pyproject.toml` sets
`[tool.uv] exclude-newer = "2024-12-31T23:59:59Z"`, the lockfile is committed, and CI
installs with `uv sync --locked`.

The freeze is a deliberate trade: a reproducible toolchain that can be
audited once and trusted, at the cost of slower security updates. Shipped
code has no runtime dependencies at all, which keeps the exposed surface
small; development dependencies are audited in CI with `pip-audit`. If an
advisory affects a shipped dependency and its fix is newer than the cap,
the cap yields for that package and the exception is recorded here.
