"""Table-driven CLI dispatch shared by the command-surface modules.

A spec is the domain function, the argparse dests it takes, and
whether it is a mutation needing the audited actor; a fourth element
may carry constant keyword arguments the verb itself implies (the
status a ``done`` verb sets, say). Dests that differ from the domain
parameter name are renamed through the caller's rename map, so
handlers stay parse -> call -> format.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable
from typing import Any, cast

from pawkeeper.store import Store

Spec = (
    tuple[Callable[..., Any], tuple[str, ...], bool]
    | tuple[Callable[..., Any], tuple[str, ...], bool, dict[str, Any]]
)


def spec_table(
    command: str,
    rows: Iterable[
        tuple[str, Callable[..., Any], str | tuple[str, ...], bool]
        | tuple[str, Callable[..., Any], str | tuple[str, ...], bool, dict[str, Any]]
    ],
) -> dict[tuple[str, str], Spec]:
    """A dispatch table for one command group, from verb rows.

    Each row is the verb, its domain function, the dests it takes
    (a space-separated string, or a tuple when a shared field set
    is named), whether it mutates, and optionally the constant
    kwargs the verb implies. The ``(command, verb)`` key every
    entry repeated is built here, so a large group reads as a
    table with one row per verb.
    """
    table: dict[tuple[str, str], Spec] = {}
    for verb, function, fields, mutation, *constants in rows:
        names = (
            tuple(fields.split())
            if isinstance(fields, str)
            else tuple(name for chunk in fields for name in chunk.split())
        )
        table[(command, verb)] = (
            (function, names, mutation, constants[0]) if constants else (function, names, mutation)
        )
    return table


def dispatch_spec(
    store: Store,
    args: argparse.Namespace,
    spec: Spec,
    renames: dict[str, str] | None = None,
) -> Any:
    function, names, mutation = spec[0], spec[1], spec[2]
    values = vars(args)
    rename_map = renames or {}
    kwargs = {rename_map.get(name, name): values[name] for name in names}
    if len(spec) == 4:
        kwargs.update(spec[3])
    if mutation:
        kwargs["actor"] = args.actor
    return function(store, **kwargs)


def dispatch_table(
    store: Store,
    args: argparse.Namespace,
    specs: dict[tuple[str, str], Spec],
    renames: dict[tuple[str, str], dict[str, str]] | None = None,
    extra_renames: dict[str, str] | None = None,
) -> Any | None:
    """Run the spec for (command, action), or ``None`` if unhandled.

    The one lookup every table-driven CLI module shares, so an
    unhandled pair falls through to the top-level exhaustiveness
    error identically everywhere instead of five copied variants.
    """
    key = (args.command, args.action or "")
    spec = specs.get(key)
    if spec is None:
        return None
    merged = {**(renames or {}).get(key, {}), **(extra_renames or {})}
    return dispatch_spec(store, args, spec, merged)


def add_status_verbs(
    group: argparse._SubParsersAction[Any],
    verbs: dict[str, str],
    *,
    id_dest: str,
    noun: str,
    at: bool = False,
) -> None:
    """Status-step subcommands carrying their target in parser defaults.

    The shared shape behind appointment, boarding, care-plan and
    service-booking verbs: one positional id, an optional ``--at``
    instant, and ``target_status`` for the dispatch table to rename.
    """
    for verb, target in verbs.items():
        step = group.add_parser(verb, help=f"mark {noun} {target}")
        step.add_argument(id_dest, type=int)
        if at:
            step.add_argument("--at", help="ISO-8601 with timezone")
        step.set_defaults(target_status=target)


def add_id_verbs(
    group: argparse._SubParsersAction[Any],
    verbs: tuple[str, ...],
    *,
    id_dest: str,
    noun: str,
    help_template: str = "{verb} {noun}",
    reason: str | None = None,
) -> dict[str, argparse.ArgumentParser]:
    """Verb subcommands that each take one positional id.

    The loop every command module hand-rolled for its status and
    lifecycle verbs; ``reason`` adds a shared ``--reason`` argument
    (``"required"`` or ``"optional"``), and the parsers come back by
    verb for any verb-specific argument on top.
    """
    parsers = {}
    for verb in verbs:
        step = group.add_parser(verb, help=help_template.format(verb=verb, noun=noun))
        step.add_argument(id_dest, type=int)
        if reason is not None:
            step.add_argument("--reason", required=reason == "required")
        parsers[verb] = step
    return parsers


def status_specs(
    command: str,
    verbs: dict[str, str],
    function: Callable[..., Any],
    fields: tuple[str, ...],
) -> dict[tuple[str, str], Spec]:
    """Dispatch specs for status verbs sharing one guarded move.

    Each verb implies its target status as a constant, so the table
    entry is the move, the shared fields and ``new_status`` - the
    comprehension chronic schedules, dental treatments, nutrition
    plans and wellness enrolments each hand-rolled before.
    """
    return {
        (command, verb): (function, fields, True, {"new_status": status})
        for verb, status in verbs.items()
    }


def transition_specs(
    command: str,
    verbs: dict[str, tuple[str, tuple[str, ...]]],
    function: Callable[..., Any],
    id_field: str,
) -> dict[tuple[str, str], Spec]:
    """Dispatch specs for lifecycle verbs with verb-specific inputs.

    Each verb implies its target status and names the extra dests it
    carries beyond the record id - the table tele consults, referrals
    and home visits each expanded by hand before.
    """
    return {
        (command, verb): (function, (id_field, *extra), True, {"new_status": status})
        for verb, (status, extra) in verbs.items()
    }


def add_group(
    commands: argparse._SubParsersAction[Any], name: str, help_text: str
) -> argparse._SubParsersAction[Any]:
    """One command group whose leaves all carry ``action``."""
    group = commands.add_parser(name, help=help_text).add_subparsers(dest="action", required=True)
    return cast("argparse._SubParsersAction[Any]", group)


def add_branch_argument(parser: argparse.ArgumentParser, *, help_text: str = "branch code") -> None:
    """The shared ``--branch`` code argument list/report commands carry."""
    parser.add_argument("--branch", help=help_text)


def add_limit_argument(parser: argparse.ArgumentParser, default: int = 200) -> None:
    """The shared ``--limit`` every list command carries (default 200)."""
    parser.add_argument("--limit", type=int, default=default)


def add_as_of_argument(parser: argparse.ArgumentParser) -> None:
    """The shared date ``--as-of`` report commands carry (default today)."""
    parser.add_argument("--as-of", help="YYYY-MM-DD (default today, UTC)")


def add_id_argument(parser: argparse.ArgumentParser, name: str, *, required: bool = False) -> None:
    """One integer id argument: positional (``complaint_id``) or an
    option (``--staff-id``), the local helper every command module
    used to define for its own record id."""
    if name.startswith("--"):
        parser.add_argument(name, type=int, required=required)
    else:
        parser.add_argument(name, type=int)


def add_owner_argument(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    """The shared ``--owner-id`` argument client-scoped commands carry."""
    parser.add_argument("--owner-id", type=int, required=required)


def add_animal_argument(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    """The shared ``--animal-id`` filter or target argument."""
    parser.add_argument("--animal-id", type=int, required=required)


def add_date_argument(
    parser: argparse.ArgumentParser,
    name: str,
    *,
    required: bool = False,
    dest: str | None = None,
) -> None:
    """One ``YYYY-MM-DD`` date argument, help text in one place."""
    parser.add_argument(name, dest=dest, required=required, help="YYYY-MM-DD")


def add_period_arguments(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    """The shared ``--from``/``--to`` reporting period pair."""
    add_date_argument(parser, "--from", required=required, dest="from_date")
    add_date_argument(parser, "--to", required=required, dest="to_date")


def add_instant_argument(
    parser: argparse.ArgumentParser, name: str, *, required: bool = False
) -> None:
    """One ISO-8601 instant argument, help text in one place."""
    parser.add_argument(name, required=required, help="ISO-8601 with timezone")


def add_status_argument(
    parser: argparse.ArgumentParser,
    choices: tuple[str, ...],
    *,
    required: bool = False,
    default: str | None = None,
) -> None:
    """The shared ``--status`` choice argument."""
    parser.add_argument("--status", choices=choices, required=required, default=default)


def table_handler(
    specs: dict[tuple[str, str], Spec],
    renames: dict[tuple[str, str], dict[str, str]] | None = None,
    extra_renames: dict[str, str] | None = None,
) -> Callable[[Store, argparse.Namespace], Any | None]:
    """A CLI module's ``handle`` over its dispatch table, in one place.

    Every command-surface module ended with the same two-line
    handler forwarding to ``dispatch_table``; the table and its
    renames are the only part that differs.
    """

    def handle(store: Store, args: argparse.Namespace) -> Any | None:
        return dispatch_table(store, args, specs, renames, extra_renames)

    return handle
