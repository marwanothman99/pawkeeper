"""CLI surface for bundle/HL7 interoperability; parse and format only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.bundle_files import export_bundle_file, import_bundle_file, validate_bundle_file
from vetora.cli_dispatch import Spec, dispatch_table
from vetora.hl7 import export_animal_message, export_lab_message, validate_message_file
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    bundle = commands.add_parser(
        "bundle", help="FHIR-inspired animal bundle export/import"
    ).add_subparsers(dest="action", required=True)
    export = bundle.add_parser("export", help="export one animal as a bundle file")
    export.add_argument("--animal-id", type=int, required=True)
    export.add_argument("--out", required=True)
    export.add_argument("--since", help="ISO-8601 with timezone; drop older dated records")
    export.add_argument("--branch", help="branch code; keep only that branch's records")
    importing = bundle.add_parser("import", help="import an animal bundle file")
    importing.add_argument("--in", dest="in_path", required=True)
    validate = bundle.add_parser("validate", help="validate a bundle file, importing nothing")
    validate.add_argument("--in", dest="in_path", required=True)

    hl7 = commands.add_parser("hl7", help="HL7-style lab and animal messages").add_subparsers(
        dest="action", required=True
    )
    lab = hl7.add_parser("lab", help="write an ORU^R01 message for a lab order")
    lab.add_argument("--order-id", type=int, required=True)
    lab.add_argument("--out", required=True)
    animal = hl7.add_parser("animal", help="write an ADT^A08 message for an animal")
    animal.add_argument("--animal-id", type=int, required=True)
    animal.add_argument("--out", required=True)
    check = hl7.add_parser("validate", help="validate an HL7 message file")
    check.add_argument("--in", dest="in_path", required=True)


_SPECS: dict[tuple[str, str], Spec] = {
    ("bundle", "export"): (
        export_bundle_file,
        ("animal_id", "out", "since", "branch"),
        False,
    ),
    ("bundle", "import"): (import_bundle_file, ("in_path",), True),
    ("bundle", "validate"): (validate_bundle_file, ("in_path",), False),
    ("hl7", "lab"): (export_lab_message, ("order_id", "out"), False),
    ("hl7", "animal"): (export_animal_message, ("animal_id", "out"), False),
    ("hl7", "validate"): (validate_message_file, ("in_path",), False),
}
_RENAMES = {
    ("bundle", "export"): {"out": "out_path"},
    ("hl7", "lab"): {"out": "out_path"},
    ("hl7", "animal"): {"out": "out_path"},
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS, _RENAMES)
