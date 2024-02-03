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
