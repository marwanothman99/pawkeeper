"""Table-driven CLI dispatch shared by the command-surface modules.

A spec is the domain function, the argparse dests it takes, and
whether it is a mutation needing the audited actor. Dests that
differ from the domain parameter name are renamed through the
caller's rename map, so handlers stay parse -> call -> format.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from vetora.store import Store

Spec = tuple[Callable[..., Any], tuple[str, ...], bool]


def dispatch_spec(
    store: Store,
    args: argparse.Namespace,
    spec: Spec,
    renames: dict[str, str] | None = None,
) -> Any:
    function, names, mutation = spec
    values = vars(args)
    rename_map = renames or {}
    kwargs = {rename_map.get(name, name): values[name] for name in names}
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
    spec = specs.get((args.command, args.action))
    if spec is None:
        return None
    merged = {**(renames or {}).get((args.command, args.action), {}), **(extra_renames or {})}
    return dispatch_spec(store, args, spec, merged)
