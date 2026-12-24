"""HL7 v2-style message generation and a strict parser subset.

Two messages are generated, both deterministic for the same database
state: ``ORU^R01`` for one lab order with its results and ``ADT^A08``
for one animal's demographics. This is an HL7-*style* subset, not a
certified HL7 interface: no MLLP transport, no acknowledgement
handling, and the segment/field set is the closed list documented in
``docs/interoperability.md``. The parser accepts exactly that subset
and refuses anything else with a typed error, so a file Pawkeeper wrote
always parses and a file it cannot interpret fails loudly instead of
being half-read. Field values escape the HL7 delimiters
(``| ^ ~ \\ &``) plus CR/LF, and unescaping is the exact inverse.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pawkeeper.errors import ValidationError
from pawkeeper.lab import lab_order_detail
from pawkeeper.registry import get_animal, get_owner
from pawkeeper.results import Animal, Owner
from pawkeeper.store import Store
from pawkeeper.transfer_files import read_bounded_text, write_private

MAX_MESSAGE_BYTES = 1_000_000
MESSAGE_TYPES = ("ORU^R01", "ADT^A08")
# Segment order each message type may carry; anything else refuses.
_SEGMENTS = {
    "ORU^R01": ("MSH", "PID", "NK1", "PV1", "ORC", "OBR", "OBX"),
    "ADT^A08": ("MSH", "EVN", "PID", "NK1"),
}
_ESCAPES = {"\\": "\\E\\", "|": "\\F\\", "^": "\\S\\", "~": "\\R\\", "&": "\\T\\"}
_UNESCAPES = {value[1]: key for key, value in _ESCAPES.items()}
_UNESCAPES.update({"X0D": "\r", "X0A": "\n"})
_ESCAPE_RE = re.compile(r"\\([^\\]{1,3})\\")
_FLAGS = {"normal": "N", "low": "L", "high": "H", "abnormal": "A"}


def escape(value: object) -> str:
    """Escape one field/component value for the wire."""
    text = "" if value is None else str(value)
    # Backslash first via the map walk: each source char maps once, so
    # an escape introduced here is never re-escaped.
    return "".join(
        _ESCAPES.get(char, "\\X0D\\" if char == "\r" else "\\X0A\\" if char == "\n" else char)
        for char in text
    )


def unescape(text: str) -> str:
    """Inverse of :func:`escape`; unknown escape sequences refuse."""

    def replace(match: re.Match[str]) -> str:
        code = match.group(1).upper()
        if code not in _UNESCAPES:
            raise ValidationError(f"invalid HL7 message: unknown escape \\{match.group(1)}\\")
        return _UNESCAPES[code]

    if "\\" in _ESCAPE_RE.sub("", text):
        raise ValidationError("invalid HL7 message: unterminated escape sequence")
    return _ESCAPE_RE.sub(replace, text)


def _segment(name: str, fields: list[str]) -> str:
    while fields and fields[-1] == "":
        fields.pop()
    return "|".join([name, *fields])


def _placed(name: str, values: dict[int, str]) -> str:
    """Segment from 1-based field numbers; gaps stay empty."""
    fields = [""] * max(values)
    for number, value in values.items():
        fields[number - 1] = value
    return _segment(name, fields)


def _stamp(instant: str | None) -> str:
    """ISO instant/date to HL7 DTM (YYYYMMDDHHMMSS), digits only."""
    return re.sub(r"\D", "", instant or "")[:14]


def _components(*values: object) -> str:
    parts = [escape(value) for value in values]
    while parts and parts[-1] == "":
        parts.pop()
    return "^".join(parts)


def _msh(message_type: str, control_id: str, when: str | None) -> str:
    # MSH-1 is the separator itself, so the field list starts at MSH-2.
    return _segment(
        "MSH",
        [
            r"^~\&",
            "PAWKEEPER",
            "PAWKEEPER",
            "",
            "",
            _stamp(when),
            "",
            message_type,
            control_id,
            "P",
            "2.5.1",
        ],
    )


def _pid(animal: Animal) -> str:
    sex = {"female": "F", "male": "M"}.get(animal["sex"], "U")
    values = {
        1: "1",
        3: _components(animal["id"], "", "", "PAWKEEPER", "PI"),
        5: escape(animal["name"]),
        7: _stamp(animal.get("birth_date"))[:8],
        8: sex,
        # PID-35/36 are the HL7 animal-patient species and breed codes.
        35: escape(animal["species"]),
        36: escape(animal.get("breed")),
    }
    if animal.get("microchip"):
        values[4] = _components(animal["microchip"], "", "", "PAWKEEPER", "MR")
    return _placed("PID", values)


def _nk1(owner: Owner) -> str:
    telecom = "~".join(
        part
        for part in (
            _components(owner["phone"], "PRN", "PH") if owner.get("phone") else "",
            _components("", "NET", "Internet", owner["email"]),
        )
        if part
    )
    return _segment(
        "NK1",
        [
            "1",
            escape(owner["full_name"]),
            _components("OWN", "Owner"),
            escape(owner.get("address")),
            telecom,
        ],
    )


def _message(segments: list[str]) -> str:
    return "\r".join(segments) + "\r"


def lab_message(store: Store, order_id: int) -> str:
    """ORU^R01 text for one lab order and its results."""
    detail = lab_order_detail(store, order_id)
    order, results = detail["order"], detail["results"]
    animal = get_animal(store, order["animal_id"])
    owner = get_owner(store, animal["owner_id"])
    when = results[-1]["resulted_at"] if results else order["ordered_at"]
    segments = [
        _msh("ORU^R01", f"PAWKEEPER-ORU-{order_id}", when),
        _pid(animal),
        _nk1(owner),
    ]
    provider = _components(order["ordered_by"], order["ordered_by_name"])
    if order["visit_id"] is not None:
        segments.append(_placed("PV1", {1: "1", 2: "O", 7: provider}))
    placer = _components(order_id, "", "PAWKEEPER")
    segments.append(_placed("ORC", {1: "RE", 2: placer, 9: _stamp(order["ordered_at"])}))
    segments.append(
        _placed(
            "OBR",
            {
                1: "1",
                2: placer,
                4: _components(order["test_name"], order["sample_type"]),
                5: _components(order["priority"]),
                6: _stamp(order["ordered_at"]),
                7: _stamp(order["collected_at"]),
                16: provider,
                25: "F" if order["status"] == "resulted" else "P",
            },
        )
    )
    for index, result in enumerate(results, start=1):
        numeric = result["numeric_value"]
        reference_low, reference_high = result["reference_low"], result["reference_high"]
        reference = ""
        if reference_low is not None or reference_high is not None:
            low = "" if reference_low is None else _number(reference_low)
            high = "" if reference_high is None else _number(reference_high)
            reference = f"{low}-{high}"
        segments.append(
            _placed(
                "OBX",
                {
                    1: str(index),
                    2: "NM" if numeric is not None else "ST",
                    3: escape(result["analyte"]),
                    5: escape(_number(numeric) if numeric is not None else result["value_text"]),
                    6: escape(result["unit"]),
                    7: reference,
                    8: _FLAGS.get(result["flag"], "A"),
                    11: "F",
                    14: _stamp(result["resulted_at"]),
                    16: _components(result["resulted_by"]),
                },
            )
        )
    return _message(segments)


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def animal_message(store: Store, animal_id: int) -> str:
    """ADT^A08 text for one animal's demographics."""
    animal = get_animal(store, animal_id)
    owner = get_owner(store, animal["owner_id"])
    return _message(
        [
            _msh("ADT^A08", f"PAWKEEPER-ADT-{animal_id}", animal["created_at"]),
            _segment("EVN", ["A08", _stamp(animal["created_at"])]),
            _pid(animal),
            _nk1(owner),
        ]
    )


def parse_message(text: str) -> dict[str, Any]:
    """Parse the documented subset; refuse anything outside it.

    Returns the message type plus segments as unescaped field lists
    (MSH fields start at MSH-2, matching the wire). Raises
    ValidationError (exit 2) on malformed or unsupported input.
    """
    if not text.strip():
        raise ValidationError("invalid HL7 message: empty")
    if any(ord(char) < 32 and char not in "\r\n\t" for char in text):
        raise ValidationError("invalid HL7 message: control character in message")
    lines = [line for line in re.split(r"\r\n|\r|\n", text) if line]
    if not lines[0].startswith("MSH|"):
        raise ValidationError("invalid HL7 message: first segment must be MSH")
    segments: list[dict[str, Any]] = []
    for line in lines:
        name, _, rest = line.partition("|")
        if not re.fullmatch(r"[A-Z][A-Z0-9]{2}", name):
            raise ValidationError(f"invalid HL7 message: bad segment name {name!r}")
        # MSH-2 declares the escape character itself; it is not escaped.
        raw = rest.split("|") if rest else []
        fields = raw if name == "MSH" else [unescape(field) for field in raw]
        segments.append({"name": name, "fields": fields})
    header = segments[0]["fields"]
    if len(header) < 9 or header[0] != r"^~\&":
        raise ValidationError(r"invalid HL7 message: MSH-2 must be ^~\&")
    message_type = header[7]  # MSH-9; fields start at MSH-2
    if message_type not in MESSAGE_TYPES:
        raise ValidationError(f"unsupported HL7 message type {message_type!r}")
    allowed = _SEGMENTS[message_type]
    names = [segment["name"] for segment in segments]
    for name in names:
        if name not in allowed:
            raise ValidationError(f"unsupported segment {name} in {message_type}")
    positions = [allowed.index(name) for name in names]
    if positions != sorted(positions) or names.count("MSH") != 1 or names.count("PID") != 1:
        raise ValidationError(f"invalid HL7 message: segment order for {message_type}")
    if message_type == "ORU^R01" and names.count("OBR") != 1:
        raise ValidationError("invalid HL7 message: ORU^R01 needs exactly one OBR")
    if message_type == "ADT^A08" and names.count("EVN") != 1:
        raise ValidationError("invalid HL7 message: ADT^A08 needs exactly one EVN")
    return {"message_type": message_type, "segments": segments}


def export_lab_message(store: Store, *, order_id: int, out_path: str) -> dict[str, Any]:
    text = lab_message(store, order_id)
    write_private(Path(out_path), text)
    return {"path": out_path, "message_type": "ORU^R01", "order_id": order_id, "bytes": len(text)}


def export_animal_message(store: Store, *, animal_id: int, out_path: str) -> dict[str, Any]:
    text = animal_message(store, animal_id)
    write_private(Path(out_path), text)
    return {"path": out_path, "message_type": "ADT^A08", "animal_id": animal_id, "bytes": len(text)}


def validate_message_file(store: Store, *, in_path: str) -> dict[str, Any]:
    """Validate an HL7 file against the subset; the store is unused."""
    del store  # file-only check, like controlled-export verification
    parsed = parse_message(read_bounded_text(Path(in_path), limit=MAX_MESSAGE_BYTES))
    return {
        "path": in_path,
        "valid": True,
        "message_type": parsed["message_type"],
        "segments": [segment["name"] for segment in parsed["segments"]],
    }
