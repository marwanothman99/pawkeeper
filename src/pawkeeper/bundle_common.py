"""Shared builders for the animal-bundle export modules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pawkeeper.bundle_profile import PROFILE_URL, reference
from pawkeeper.common import row_dict
from pawkeeper.store import Store


@dataclass
class Candidate:
    resource: dict[str, Any]
    url: str
    when: str | None  # ISO instant/date the --since filter judges
    branch_id: int | None
    keep: bool = False  # identity resources survive both filters


def build_resource(kind: str, source_id: int, **fields: Any) -> dict[str, Any]:
    built: dict[str, Any] = {
        "resourceType": kind,
        "id": f"{kind.lower()}-{source_id}",
        "meta": {"profile": [PROFILE_URL]},
    }
    built.update({key: value for key, value in fields.items() if value is not None})
    return built


def rows(store: Store, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    return [row_dict(row) for row in store.connection.execute(sql, params).fetchall()]


def official_name(text: str) -> list[dict[str, str]]:
    return [{"use": "official", "text": text}]


def telecom(email: str | None, phone: str | None = None) -> list[dict[str, str]] | None:
    items = [
        {"system": system, "value": value}
        for system, value in (("email", email), ("phone", phone))
        if value
    ]
    return items or None


def period(start: str, end: str | None) -> dict[str, str]:
    built = {"start": start}
    if end:
        built["end"] = end
    return built


def patient_ref(animal_id: int) -> dict[str, str]:
    return reference("Patient", animal_id)


def referenced_urls(candidates: list[Candidate]) -> set[str]:
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            ref = value.get("reference")
            if isinstance(ref, str):
                found.add(ref)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for candidate in candidates:
        walk(candidate.resource)
    return found


def close_bundle(candidates: list[Candidate]) -> list[Candidate]:
    """Prune unreferenced identity resources and dangling records.

    Practitioners/organisations nothing references drop, and dated
    resources whose encounter was filtered out drop with it, until
    every remaining reference resolves inside the bundle.
    """
    kept = candidates
    while True:
        urls = {candidate.url for candidate in kept}
        referenced = referenced_urls(kept)
        pruned = [
            candidate
            for candidate in kept
            if candidate.keep
            or (
                candidate.resource["resourceType"] in ("Organization", "Practitioner")
                and candidate.url in referenced
            )
            or (
                candidate.resource["resourceType"] not in ("Organization", "Practitioner")
                and referenced_urls([candidate]) <= urls
            )
        ]
        if len(pruned) == len(kept):
            return kept
        kept = pruned
