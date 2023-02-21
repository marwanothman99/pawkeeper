# Contributing

## Setup

```bash
uv sync --locked --extra dev
uv run pytest
```

Python 3.10, 3.11 and 3.12 are supported. Dependencies are frozen at
December 2024 or earlier; see `SECURITY.md` for the policy and the reason.

## Ground rules

- **Clean code over volume.** Search before adding a helper; one home per
  piece of knowledge. Delete dead code in the commit that replaces it.
- **Tests assert outcomes**, not shapes: exact values, error codes and
  exit codes. Seed test data through domain creators, not raw inserts,
  unless the domain cannot express the state - and say why at the call
  site when it cannot.
- **Fail loudly.** Invalid input, missing references and unparseable rows
  raise typed errors. Never clamp, zero, default or skip silently.
- **Layering:** declarations -> store -> domain rules -> thin CLI.
  Renderers format only; derivations live in the domain layer.
- **No queries in loops.** Set-based SQL, batched reference checks,
  grouped counts.
- **One transaction per multi-row write**, with check-then-write rules
  re-read inside the lock.
- Comments explain the decision or invariant, never the line below.
- Modules stay under roughly 300 lines; split at real seams.

## Commits

One real, self-contained change per commit, with the tree green at every
commit. Conventional-commit prefixes (`feat:`, `fix:`, `refactor:`,
`test:`, `docs:`, `chore:`) where natural. Deletions are first-class:
superseded code leaves in the commit that replaces it.

## Before opening a pull request

```bash
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src
uv run pytest --cov
```
