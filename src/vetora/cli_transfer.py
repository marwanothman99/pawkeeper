"""CLI surface for import/export and backup/restore."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.backup import backup_database
from vetora.store import Store
from vetora.transfer import ENTITY_QUERIES, EXPORT_FORMATS, export_entity, export_snapshot
from vetora.transfer_import import import_entity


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


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command == "export":
        return export_entity(
            store, entity=args.entity, export_format=args.format, out_path=args.out
        )
    if args.command == "snapshot":
        return export_snapshot(store, out_path=args.out)
    if args.command == "import":
        return import_entity(
            store,
            actor=args.actor,
            entity=args.entity,
            import_format=args.format,
            in_path=args.in_path,
        )
    if args.command == "backup":
        return backup_database(store, out_path=args.out, force=args.force)
    # "restore" is handled in cli.run before the database is opened.
    return None
