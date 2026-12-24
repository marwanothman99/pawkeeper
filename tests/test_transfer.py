import json
import sys
from pathlib import Path

import pytest

from pawkeeper.backup import backup_database, restore_database
from pawkeeper.errors import ValidationError
from pawkeeper.prices import create_price_item, list_price_items
from pawkeeper.registry import list_animals, list_owners
from pawkeeper.store import Store
from pawkeeper.transfer import export_entity, export_snapshot
from pawkeeper.transfer_import import import_entity
from tests.conftest import ACTOR


def test_export_csv_and_json_round_trip(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    csv_path = tmp_path / "owners.csv"
    result = export_entity(store, entity="owners", export_format="csv", out_path=str(csv_path))
    assert result["rows"] == 1
    if sys.platform != "win32":
        assert csv_path.stat().st_mode & 0o777 == 0o600
    assert "ada@example.com" in csv_path.read_text(encoding="utf-8")
    json_path = tmp_path / "animals.json"
    export_entity(store, entity="animals", export_format="json", out_path=str(json_path))
    with Store(tmp_path / "second.db") as other:
        import_entity(
            other, actor=ACTOR, entity="owners", import_format="csv", in_path=str(csv_path)
        )
        imported = import_entity(
            other, actor=ACTOR, entity="animals", import_format="json", in_path=str(json_path)
        )
        assert imported == {"entity": "animals", "imported": 1, "failed": 0, "errors": []}
        assert list_animals(other)[0]["name"] == "Biscuit"
        assert list_owners(other)[0]["email"] == "ada@example.com"


def test_import_reports_bad_rows_and_imports_good_ones(store: Store, tmp_path: Path) -> None:
    path = tmp_path / "owners.json"
    path.write_text(
        json.dumps(
            [
                {"full_name": "Bo", "email": "bo@example.com"},
                {"full_name": "Bad", "email": "not-an-email"},
                {"full_name": "Cy", "email": "cy@example.com", "nickname": "cy"},
                {"full_name": "Bo Again", "email": "bo@example.com"},
            ]
        ),
        encoding="utf-8",
    )
    result = import_entity(
        store, actor=ACTOR, entity="owners", import_format="json", in_path=str(path)
    )
    assert result["imported"] == 1
    assert result["failed"] == 3
    assert [error["row"] for error in result["errors"]] == [2, 3, 4]
    assert result["errors"][1]["error"] == "validation_error"
    assert [owner["email"] for owner in list_owners(store)] == ["bo@example.com"]


def test_price_export_round_trips_through_cents(store: Store, tmp_path: Path) -> None:
    create_price_item(store, actor=ACTOR, code="CONSULT", name="Consultation", unit_price="45.50")
    path = tmp_path / "prices.json"
    export_entity(store, entity="price_items", export_format="json", out_path=str(path))
    with Store(tmp_path / "second.db") as other:
        result = import_entity(
            other, actor=ACTOR, entity="price_items", import_format="json", in_path=str(path)
        )
        assert result["imported"] == 1
        assert list_price_items(other)[0]["unit_price"] == "45.50"


def test_snapshot_and_unknown_entity(store: Store, clinic: dict[str, int], tmp_path: Path) -> None:
    path = tmp_path / "snapshot.json"
    result = export_snapshot(store, out_path=str(path))
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["tables"]["owners"][0]["email"] == "ada@example.com"
    assert result["rows"]["animals"] == 1
    with pytest.raises(ValidationError, match="unknown entity"):
        export_entity(
            store, entity="secrets", export_format="json", out_path=str(tmp_path / "x.json")
        )
    with pytest.raises(ValidationError, match="not importable"):
        import_entity(
            store, actor=ACTOR, entity="invoices", import_format="json", in_path=str(path)
        )


def test_backup_and_restore(store: Store, clinic: dict[str, int], tmp_path: Path) -> None:
    backup = tmp_path / "backup.db"
    result = backup_database(store, out_path=str(backup))
    assert result["bytes"] > 0
    if sys.platform != "win32":
        assert backup.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValidationError, match="already exists"):
        backup_database(store, out_path=str(backup))
    restored = tmp_path / "restored.db"
    outcome = restore_database(database_path=str(restored), backup_path=str(backup))
    assert outcome["schema_version"] == store.schema_version
    with Store(restored) as reopened:
        assert list_owners(reopened)[0]["email"] == "ada@example.com"
    with pytest.raises(ValidationError, match="--force"):
        restore_database(database_path=str(restored), backup_path=str(backup))
    junk = tmp_path / "junk.db"
    junk.write_text("not a database", encoding="utf-8")
    with pytest.raises(ValidationError):
        restore_database(database_path=str(tmp_path / "x.db"), backup_path=str(junk))


def test_csv_row_with_more_fields_than_header_refuses(store: Store, tmp_path: Path) -> None:
    path = tmp_path / "owners.csv"
    path.write_text("full_name,email\nBo,bo@example.com,extra\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="more fields than the header"):
        import_entity(store, actor=ACTOR, entity="owners", import_format="csv", in_path=str(path))
    assert list_owners(store) == []


def test_import_animals_staff_rooms_medicines_kennels(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    cases = {
        "animals": [
            {
                "owner_id": clinic["owner_id"],
                "name": "Miso",
                "species": "cat",
                "sex": "female",
                "neutered": False,
            }
        ],
        "staff": [{"full_name": "Nia", "role": "nurse", "email": "nia@example.com"}],
        "rooms": [{"name": "Surgery 1", "kind": "surgery"}],
        "medicines": [
            {
                "sku": "amox",
                "name": "Amoxicillin",
                "unit": "tablets",
                "controlled": False,
                "reorder_level": 5,
            }
        ],
        "kennels": [{"name": "Ward B", "capacity": 2, "isolation": False}],
    }
    for entity, rows in cases.items():
        path = tmp_path / f"{entity}.json"
        path.write_text(json.dumps(rows), encoding="utf-8")
        result = import_entity(
            store, actor=ACTOR, entity=entity, import_format="json", in_path=str(path)
        )
        assert result["imported"] == 1, (entity, result)
        assert result["failed"] == 0, (entity, result)


def test_csv_export_neutralises_formula_cells_and_round_trips(store: Store, tmp_path: Path) -> None:
    from pawkeeper.registry import create_owner

    create_owner(store, actor=ACTOR, full_name="=2+5+cmd|' /C calc'!A0", email="evil@example.com")
    create_owner(store, actor=ACTOR, full_name="  @SUM(1+1)", email="space@example.com")
    create_owner(store, actor=ACTOR, full_name="Normal Name", email="normal@example.com")
    csv_path = tmp_path / "owners.csv"
    export_entity(store, entity="owners", export_format="csv", out_path=str(csv_path))
    text = csv_path.read_text(encoding="utf-8")
    assert "'=2+5" in text
    assert "'@SUM(1+1)" in text
    assert "Normal Name" in text and "'Normal" not in text
    with Store(tmp_path / "second.db") as other:
        result = import_entity(
            other, actor=ACTOR, entity="owners", import_format="csv", in_path=str(csv_path)
        )
        assert result["failed"] == 0
        names = {owner["full_name"] for owner in list_owners(other)}
        assert names == {"=2+5+cmd|' /C calc'!A0", "@SUM(1+1)", "Normal Name"}


def test_import_refuses_oversize_file_before_reading(store: Store, tmp_path: Path) -> None:
    from pawkeeper.transfer_import import MAX_IMPORT_BYTES

    path = tmp_path / "huge.json"
    with path.open("wb") as handle:
        handle.truncate(MAX_IMPORT_BYTES + 1)
    with pytest.raises(ValidationError, match="limit"):
        import_entity(store, actor=ACTOR, entity="owners", import_format="json", in_path=str(path))


def test_register_verify_refuses_oversize_file(tmp_path: Path) -> None:
    from pawkeeper.controlled_export import MAX_REGISTER_BYTES, verify_register_export

    path = tmp_path / "huge.csv"
    with path.open("wb") as handle:
        handle.truncate(MAX_REGISTER_BYTES + 1)
    with pytest.raises(ValidationError, match="limit"):
        verify_register_export(in_path=str(path), export_format="csv")
