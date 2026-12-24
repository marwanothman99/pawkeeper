"""CLI surface for import/export and backup/restore."""

from __future__ import annotations

import argparse
from typing import Any

from pawkeeper.backup import backup_database
from pawkeeper.cli_dispatch import Spec, spec_table, table_handler
from pawkeeper.transfer import ENTITY_QUERIES, EXPORT_FORMATS, export_entity, export_snapshot
from pawkeeper.transfer_import import import_entity


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    export = commands.add_parser("export", help="export an entity to CSV or JSON")
    export.add_argument("entity", choices=sorted(ENTITY_QUERIES))
    export.add_argument("--format", choices=EXPORT_FORMATS, default="json")
    export.add_argument("--out", required=True)
    snapshot = commands.add_parser("snapshot", help="export every table as one JSON file")
    snapshot.add_argument("--out", required=True)
    importing = commands.add_parser("import", help="import an entity from CSV or JSON")
    importing.add_argument("entity")
    importing.add_argument("--format", choices=EXPORT_FORMATS, default="json")
    importing.add_argument("--in", dest="in_path", required=True)
    backup = commands.add_parser("backup", help="back up the database file")
    backup.add_argument("--out", required=True)
    backup.add_argument("--force", action="store_true")
    restore = commands.add_parser("restore", help="restore the database from a backup")
    restore.add_argument("--from", dest="backup_path", required=True)
    restore.add_argument("--force", action="store_true")


# Actionless commands dispatch on (command, "") like every other pair.
# "restore" is handled in cli.run before the database is opened, so it
# is deliberately absent and falls through to the exhaustiveness error.
_SPECS: dict[tuple[str, str], Spec] = (
    spec_table(
        "export",
        (("", export_entity, "entity format out", False),),
    )
    | spec_table(
        "snapshot",
        (("", export_snapshot, "out", False),),
    )
    | spec_table(
        "import",
        (("", import_entity, "entity format in_path", True),),
    )
    | spec_table(
        "backup",
        (("", backup_database, "out force", False),),
    )
)
_RENAMES = {
    ("export", ""): {"format": "export_format", "out": "out_path"},
    ("snapshot", ""): {"out": "out_path"},
    ("import", ""): {"format": "import_format", "in_path": "in_path"},
    ("backup", ""): {"out": "out_path"},
}


handle = table_handler(_SPECS, _RENAMES)
