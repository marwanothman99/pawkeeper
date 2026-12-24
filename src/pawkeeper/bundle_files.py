"""File boundary for animal bundles: bounded read, private write.

The bundle logic itself lives in ``bundle_export``/``bundle_import``/
``bundle_profile``; this module owns only the filesystem contract the
CLI exposes: exports are written ``0600`` like every other exporter,
imports and validation read at most a bounded size, malformed JSON
and duplicate object keys refuse with a typed error instead of being
silently collapsed by the JSON parser.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from pawkeeper.bundle_export import bundle_text, export_bundle
from pawkeeper.bundle_import import import_bundle
from pawkeeper.bundle_profile import validate_bundle
from pawkeeper.errors import ValidationError
from pawkeeper.store import Store
from pawkeeper.transfer_files import read_bounded_text, write_private

MAX_BUNDLE_BYTES = 10_000_000


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"invalid bundle: duplicate JSON key {key!r}")
        result[key] = value
    return result


def read_bundle(in_path: str) -> Any:
    """Parse a bundle file; structure is validate_bundle's job."""
    text = read_bounded_text(Path(in_path), limit=MAX_BUNDLE_BYTES)
    try:
        return json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"invalid bundle: {in_path} is not valid JSON: {exc}") from exc


def export_bundle_file(
    store: Store,
    *,
    animal_id: int,
    out_path: str,
    since: str | None = None,
    branch: str | None = None,
) -> dict[str, Any]:
    bundle = export_bundle(store, animal_id=animal_id, since=since, branch=branch)
    text = bundle_text(bundle)
    write_private(Path(out_path), text)
    return {
        "path": out_path,
        "animal_id": animal_id,
        "entries": bundle["total"],
        "bytes": len(text.encode("utf-8")),
    }


def validate_bundle_file(store: Store, *, in_path: str) -> dict[str, Any]:
    """Validate a bundle file; the store is unused (file-only check)."""
    del store
    resources = validate_bundle(read_bundle(in_path))
    counts = Counter(str(resource["resourceType"]) for resource in resources)
    return {
        "path": in_path,
        "valid": True,
        "entries": len(resources),
        "resource_types": dict(sorted(counts.items())),
    }


def import_bundle_file(store: Store, *, actor: str, in_path: str) -> dict[str, Any]:
    result = import_bundle(store, actor=actor, bundle=read_bundle(in_path))
    return {"path": in_path, **result}
