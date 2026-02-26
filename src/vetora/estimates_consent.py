"""Recording the client's consent to a sent estimate.

Consent is the evidence acceptance rests on: who accepted, over
which channel, who recorded it and when, and the exact text shown -
the standard wording naming the estimate, animal, total and
validity, or a caller-supplied text - snapshotted with its version
and SHA-256 hash so what was agreed to can be proven later even if
the template moves on. One consent per estimate, recorded only
while the estimate is sent and still within its validity: consent
after expiry does not bind, and a changed estimate is a revision
needing fresh consent.
"""

from __future__ import annotations

import hashlib

from vetora.common import insert_audited
from vetora.errors import InvalidStateError
from vetora.estimates import CONSENT_CHANNELS, CONSENT_TEXT_VERSION, get_estimate
from vetora.estimates_lines import estimate_consent
from vetora.results_estimates import EstimateConsent
from vetora.store import Store
from vetora.validation import (
    optional_text,
    past_instant_or_now,
    require_actor,
    require_choice,
    require_text,
)


def record_estimate_consent(
    store: Store,
    *,
    actor: str,
    estimate_id: int,
    accepted_by: str,
    channel: str,
    recorded_at: str | None = None,
    consent_text: str | None = None,
    consent_text_version: str | None = None,
    notes: str | None = None,
) -> EstimateConsent:
    actor = require_actor(actor)
    client = require_text(accepted_by, field="accepted by", max_length=200)
    require_choice(channel, CONSENT_CHANNELS, field="channel")
    stamp = past_instant_or_now(recorded_at, field="recorded at")
    clean_notes = optional_text(notes, field="notes", max_length=500)
    with store.transaction():
        estimate = get_estimate(store, estimate_id)
        if estimate["status"] != "sent":
            raise InvalidStateError(
                f"estimate {estimate_id} is {estimate['effective_status']};"
                " consent is recorded against a sent estimate"
            )
        if stamp[:10] > estimate["valid_until"]:
            raise InvalidStateError(
                f"estimate {estimate_id} expired on {estimate['valid_until']};"
                " consent after validity does not bind - revise it instead"
            )
        if estimate_consent(store, estimate_id) is not None:
            raise InvalidStateError(f"estimate {estimate_id} already has a recorded consent")
        text = (
            require_text(consent_text, field="consent text", max_length=2000)
            if consent_text is not None
            else (
                f"I, {client}, consent to estimate {estimate_id}"
                f" '{estimate['title']}' for {estimate['animal_name']}"
                f" totalling {estimate['total']}"
                f" (valid until {estimate['valid_until']})"
                f" at branch {estimate['branch_code']}."
            )
        )
        version = (
            require_text(consent_text_version, field="consent text version", max_length=64)
            if consent_text_version is not None
            else (CONSENT_TEXT_VERSION if consent_text is None else "custom")
        )
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        insert_audited(
            store,
            "INSERT INTO estimate_consents (estimate_id, accepted_by, channel,"
            " recorded_by, recorded_at, consent_text_version, consent_text,"
            " consent_hash, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                estimate_id,
                client,
                channel,
                actor,
                stamp,
                version,
                text,
                digest,
                clean_notes,
            ),
            actor=actor,
            action="consent",
            entity="estimate",
            detail=f"{client} via {channel} ({version})",
        )
    consent = estimate_consent(store, estimate_id)
    if consent is None:  # pragma: no cover - the insert above just wrote it
        raise InvalidStateError(f"estimate {estimate_id} consent was not recorded")
    return consent
