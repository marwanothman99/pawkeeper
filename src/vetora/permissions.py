"""Registered actors, roles and strict-actor authorisation.

By default the actor name is attribution only (see SECURITY.md): any
non-blank name is accepted and audited. A clinic can register actors
with roles and switch on strict mode, after which the CLI refuses
mutations from unregistered or inactive actors and enforces the role
matrix below at the command boundary. This is authorisation for the
CLI surface, not authentication - anyone who can read the database
file can bypass it, and the docs say so.
"""

from __future__ import annotations

from typing import TypedDict

from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    row_converter,
)
from vetora.errors import InvalidStateError, NotFoundError, PermissionDeniedError
from vetora.registry import get_staff
from vetora.store import Store
from vetora.validation import require_actor, require_choice, require_text

ACTOR_ROLES = ("admin", "manager", "receptionist", "veterinarian", "nurse", "cashier")
STRICT_KEY = "strict_actor"


class Actor(TypedDict):
    id: int
    name: str
    role: str
    staff_id: int | None
    active: bool
    created_at: str


class StrictActorSetting(TypedDict):
    strict_actor: bool


_actor_from_row = row_converter(Actor, "active")
_ACTOR_SELECT = "SELECT id, name, role, staff_id, active, created_at FROM actors"

# Authorisation classification for every (command, action) the parser
# can produce. Fail-closed: a pair in none of the three sets below is
# refused outright, so a new command cannot silently default to "any
# registered actor" - it must be classified here first, and a test pins
# the classification to the parser surface. Reads are explicit pairs,
# never inferred from the verb; admin can run every restricted pair.
_RESTRICTED: dict[tuple[str, str], tuple[str, ...]] = {
    ("actor", "add"): ("admin",),
    ("actor", "deactivate"): ("admin",),
    ("settings", "strict-actor"): ("admin",),
    ("branch", "add"): ("manager",),
    ("branch", "deactivate"): ("manager",),
    ("branch", "activate"): ("manager",),
    ("rota", "publish"): ("manager",),
    ("rota", "enforcement"): ("manager",),
    ("rota", "swap-approve"): ("manager",),
    ("rota", "swap-reject"): ("manager",),
    ("staff", "add"): ("manager",),
    ("room", "add"): ("manager",),
    ("service-area", "add"): ("manager",),
    ("package", "add"): ("manager",),
    ("package-purchase", "cancel"): ("manager",),
    ("price", "add"): ("manager",),
    ("price", "deactivate"): ("manager",),
    ("invoice", "issue"): ("manager",),
    ("invoice", "credit"): ("manager",),
    ("invoice", "void"): ("manager",),
    ("invoice", "pay"): ("cashier", "manager"),
    ("invoice", "refund"): ("cashier", "manager"),
    # Taking a client's deposit is cashier work, like invoice payment.
    ("estimate", "deposit"): ("cashier", "manager"),
    # The asset register and its schedules are manager work; recording
    # a maintenance act is clinical staff work, vet or nurse.
    ("equipment", "add"): ("manager",),
    ("equipment", "update"): ("manager",),
    ("equipment", "retire"): ("manager",),
    ("equipment", "return-to-service"): ("manager",),
    ("equipment", "schedule-add"): ("manager",),
    ("equipment", "schedule-deactivate"): ("manager",),
    ("equipment", "record-add"): ("veterinarian", "nurse", "manager"),
    ("medicine", "receive"): ("veterinarian", "nurse", "manager"),
    ("medicine", "dispense"): ("veterinarian", "nurse"),
    ("medicine", "adjust"): ("veterinarian", "nurse", "manager"),
    ("medicine", "transfer"): ("veterinarian", "nurse", "manager"),
    ("medicine", "set-supplier"): ("manager",),
    ("supplier", "add"): ("manager",),
    ("supplier", "deactivate"): ("manager",),
    ("purchase-order", "approve"): ("manager",),
    ("purchase-order", "cancel"): ("manager",),
    ("purchase-order", "receive"): ("veterinarian", "nurse", "manager"),
    # Payroll: rates are sensitive to read as well as write, and the
    # approval/export/lock steps are manager acts in strict mode.
    ("pay-rate", "set"): ("manager",),
    ("pay-rate", "list"): ("manager",),
    ("timesheet", "approve"): ("manager",),
    ("timesheet", "export"): ("manager",),
    ("timesheet", "lock"): ("manager",),
    ("stock-count", "complete"): ("veterinarian", "nurse", "manager"),
    ("controlled", "investigation-resolve"): ("manager",),
    ("controlled", "signoff"): ("manager",),
    ("controlled", "export"): ("manager",),
    ("procedure", "add"): ("manager",),
    ("screening-protocol", "add"): ("manager",),
    ("screening-protocol", "deactivate"): ("manager",),
    ("screening-protocol", "activate"): ("manager",),
    ("screening-protocol", "item-add"): ("manager",),
    ("ward-cage", "add"): ("manager",),
    ("procedure", "deactivate"): ("manager",),
    ("surgery", "administer-drug"): ("veterinarian", "nurse"),
    # Recording a death is the attending veterinarian's act; a death
    # of another manner is clinical staff work, vet or nurse.
    ("euthanasia", "record"): ("veterinarian",),
    ("death", "record"): ("veterinarian", "nurse"),
    # An imaging report is the reporting veterinarian's act; telling
    # the client about critical findings is clinical staff work.
    ("imaging", "report"): ("veterinarian",),
    # Triage and critical-care charting are clinical staff work;
    # the disposition (which may record a dead-on-arrival death)
    # likewise.
    ("triage", "assess"): ("veterinarian", "nurse"),
    ("triage", "disposition"): ("veterinarian", "nurse"),
    ("critical-care", "chart-start"): ("veterinarian", "nurse"),
    ("critical-care", "chart-close"): ("veterinarian", "nurse"),
    ("critical-care", "observe"): ("veterinarian", "nurse"),
    # Prescribing, cancelling and deciding refills are the
    # veterinarian's acts; dispensing against a prescription is
    # clinical staff work, vet or nurse.
    ("pharmacy", "prescribe"): ("veterinarian",),
    ("pharmacy", "cancel"): ("veterinarian",),
    ("pharmacy", "dispense"): ("veterinarian", "nurse"),
    ("pharmacy", "refill-approve"): ("veterinarian",),
    ("pharmacy", "refill-refuse"): ("veterinarian",),
    ("imaging", "communicate"): ("veterinarian", "nurse"),
    ("insurer", "add"): ("manager",),
    ("insurer", "deactivate"): ("manager",),
    ("policy", "add"): ("manager",),
    ("policy", "lapse"): ("manager",),
    ("policy", "cancel"): ("manager",),
    ("policy", "activate"): ("manager",),
    ("policy", "exclusion-add"): ("manager",),
    ("claim", "review"): ("manager",),
    ("claim", "decide"): ("manager",),
    ("claim", "payout"): ("cashier", "manager"),
    ("claim", "close"): ("manager",),
    ("export", ""): ("manager",),
    ("snapshot", ""): ("manager",),
    ("import", ""): ("manager",),
    ("backup", ""): ("manager",),
    ("restore", ""): ("admin",),
    ("quality", "repair"): ("manager",),
    # Interop exports carry the full clinical record: manager or the
    # treating veterinarian in strict mode; import recreates records,
    # so manager only, like entity import.
    ("bundle", "export"): ("manager", "veterinarian"),
    ("bundle", "import"): ("manager",),
    ("hl7", "lab"): ("manager", "veterinarian"),
    ("hl7", "animal"): ("manager", "veterinarian"),
}


def _pairs(spec: dict[str, tuple[str, ...]]) -> frozenset[tuple[str, str]]:
    return frozenset((command, action) for command, actions in spec.items() for action in actions)


# Mutations any registered active actor may run in strict mode.
_ANY_ACTOR = _pairs(
    {
        "owner": ("add",),
        "animal": ("add",),
        "appointment": ("book", "check-in", "complete", "cancel", "no-show", "reschedule"),
        "waitlist": ("add", "cancel", "promote", "expire"),
        "visit": ("open", "close"),
        "diagnosis": ("add", "status"),
        "treatment": ("add", "done", "cancel"),
        "vaccination": ("record",),
        "plan": ("add", "complete", "pause", "resume", "cancel"),
        "nutrition-plan": ("add", "pause", "resume", "cancel", "achieve", "review"),
        "weight": ("record",),
        "dental-chart": ("add",),
        "tooth-finding": ("add",),
        "dental-treatment": ("plan", "schedule", "done", "cancel"),
        "chronic-condition": ("add", "status", "review"),
        "monitoring": ("record",),
        "medication-schedule": ("add", "pause", "resume", "stop"),
        "adherence": ("log",),
        "flare": ("start", "end"),
        "wellness-enrolment": ("add", "pause", "resume", "complete", "cancel"),
        "wellness-check": ("record",),
        "parasite-treatment": ("record",),
        "admission": ("admit", "status", "discharge", "transfer", "deceased"),
        "observation": ("record",),
        "fluid-order": ("start", "stop"),
        "heat-cycle": ("record",),
        "mating": ("record",),
        "pregnancy-check": ("record",),
        "litter": ("record",),
        "neonate": ("add",),
        "behaviour-assessment": ("record",),
        "training-plan": ("add", "pause", "resume", "complete", "cancel"),
        "training-session": ("log",),
        "behaviour-incident": ("report", "resolve"),
        "home-visit": ("add", "depart", "arrive", "complete", "cancel", "no-show"),
        "body-care": ("arrange", "collect", "cremate", "return-ashes", "complete"),
        "condolence": ("record",),
        "referral": (
            "create",
            "send",
            "accept",
            "decline",
            "schedule",
            "complete",
            "cancel",
            "expire",
            "document",
            "note",
        ),
        "tele-consult": (
            "book",
            "consent",
            "start",
            "complete",
            "cancel",
            "no-show",
            "fail",
            "note",
        ),
        "invoice": ("create", "from-visit", "add-line", "from-boarding", "from-surgery"),
        "estimate": (
            "convert",
            "revise",
            "decline",
            "accept",
            "consent",
            "send",
            "update",
            "remove-line",
            "add-line",
            "create",
        ),
        "kennel": ("add",),
        # Anyone may stop unsafe kit, report a fault or log a fridge.
        "equipment": (
            "out-of-service",
            "fault-report",
            "fault-start",
            "fault-resolve",
            "temp-log",
        ),
        "boarding": ("reserve", "check-in", "check-out", "cancel"),
        "package-purchase": ("buy", "expire"),
        "service-booking": ("book", "check-in", "complete", "cancel", "no-show"),
        "medicine": ("add",),
        "pharmacy": ("refill-request",),
        "purchase-order": ("create", "add-line", "remove-line", "submit", "generate"),
        "timesheet": ("create", "generate", "entry-add", "entry-remove", "submit"),
        "stock-count": ("start", "record", "cancel"),
        "controlled": (
            "investigation-open",
            "investigation-start",
            "investigation-note",
            "investigation-escalate",
        ),
        "lab": ("order", "collect", "cancel", "result"),
        "imaging": ("request", "schedule", "perform", "cancel", "measure", "close"),
        "reminder": ("generate", "mark-sent", "mark-failed", "cancel"),
        "preference": ("set",),
        "consent": ("record",),
        "communication": ("queue", "record-inbound", "mark-sent", "mark-delivered", "mark-failed"),
        "rota": (
            "add",
            "update",
            "cancel",
            "complete",
            "swap-request",
            "swap-respond",
            "swap-cancel",
        ),
        "claim": ("create", "document", "submit"),
        "surgery": (
            "schedule",
            "checklist",
            "admit",
            "anaesthetise",
            "start",
            "recovery",
            "discharge",
            "cancel",
            "postpone",
            "reschedule",
            "plan-drug",
            "cancel-drug",
            "vitals",
            "complication",
            "complication-resolve",
        ),
    }
)

# Reads: never role-restricted, listed pair by pair.
_READS = _pairs(
    {
        "init": ("",),
        "health": ("",),
        "branch": ("list", "show", "summary"),
        "owner": ("list",),
        "animal": ("list",),
        "staff": ("list",),
        "room": ("list",),
        "appointment": ("list", "summary"),
        "waitlist": ("list",),
        "visit": ("list", "show"),
        "vaccination": ("due",),
        "plan": ("list", "due", "history"),
        "nutrition-plan": ("list", "show", "reviews", "overdue", "progress"),
        "weight": ("list",),
        "dental-chart": ("show", "list"),
        "tooth-finding": ("list",),
        "dental-treatment": ("list", "overdue", "summary"),
        "chronic-condition": ("show", "list", "review-due", "summary"),
        "monitoring": ("list",),
        "medication-schedule": ("list",),
        "adherence": ("report",),
        "flare": ("list",),
        "screening-protocol": ("list", "show", "item-list"),
        "wellness-enrolment": ("list", "show", "overdue", "compliance"),
        "wellness-check": ("list", "show"),
        "parasite-treatment": ("list", "due"),
        "ward-cage": ("list", "census"),
        "admission": ("list", "show", "overdue"),
        "observation": ("list", "trend"),
        "fluid-order": ("list",),
        "discharge-summary": ("show",),
        "heat-cycle": ("list",),
        "mating": ("list",),
        "pregnancy-check": ("list", "due"),
        "litter": ("list", "show"),
        "neonate": ("list",),
        "breeding": ("summary",),
        "behaviour-assessment": ("list", "trend"),
        "training-plan": ("list", "show", "overdue", "progress"),
        "training-session": ("list",),
        "behaviour-incident": ("list", "show"),
        "home-visit": (
            "list",
            "show",
            "upcoming",
            "follow-up-overdue",
            "staff-workload",
            "branch-workload",
        ),
        "tele-consult": ("list", "show", "consents", "notes"),
        "euthanasia": ("list", "show", "branch-summary"),
        "death": ("list", "show", "summary", "future-bookings"),
        "body-care": ("list", "show", "collection-overdue", "ashes-overdue", "provider-summary"),
        "condolence": ("list", "due"),
        "referral": ("list", "show", "documents", "notes", "awaiting"),
        "preference": ("show",),
        "consent": ("list", "check"),
        "communication": ("list", "show", "summary", "stale"),
        "price": ("list",),
        "invoice": ("list", "show"),
        "estimate": (
            "list",
            "show",
            "document",
            "expiring",
            "variance",
            "pipeline",
            "branch-summary",
            "creator-summary",
        ),
        "kennel": ("list", "occupancy"),
        "equipment": (
            "list",
            "show",
            "schedule-list",
            "record-list",
            "fault-list",
            "temp-list",
            "excursions",
            "temp-summary",
            "overdue",
            "due",
            "calibration-due",
            "warranty-expiring",
            "asset-summary",
            "category-summary",
            "fault-summary",
            "fault-category-summary",
            "cost-summary",
            "cost-category-summary",
        ),
        "boarding": ("list",),
        "service-area": ("list", "occupancy"),
        "package": ("list",),
        "package-purchase": ("list",),
        "service-booking": ("list",),
        "medicine": ("list", "batches", "expiring", "history", "register"),
        "pharmacy": (
            "list",
            "show",
            "events",
            "label",
            "refill-list",
            "refill-due",
            "branch-summary",
            "medicine-summary",
            "prescriber-summary",
        ),
        "supplier": ("list",),
        "purchase-order": ("list", "show", "reorder"),
        "timesheet": ("list", "show", "report"),
        "stock-count": ("list", "lines"),
        "controlled": (
            "register",
            "witness-audit",
            "waste",
            "activity",
            "verify",
            "investigation-list",
            "investigation-show",
            "signoffs",
        ),
        "lab": ("list", "show", "abnormal"),
        "triage": ("list", "show", "reassessment-overdue", "summary"),
        "critical-care": (
            "chart-list",
            "chart-show",
            "observations",
            "trend",
            "overdue",
            "summary",
        ),
        "imaging": (
            "list",
            "show",
            "unreported-overdue",
            "critical-uncommunicated",
            "turnaround",
            "modality-summary",
            "branch-summary",
        ),
        "actor": ("list",),
        "quality": ("check", "list-checks"),
        "report": (
            "revenue",
            "utilisation",
            "clinical",
            "balances",
            "vaccinations",
            "summary",
            "surgery",
        ),
        "audit": ("list",),
        "reminder": ("list",),
        "rota": ("list", "show", "weeks", "coverage", "hours", "swaps", "swap-show"),
        "insurer": ("list", "show"),
        "policy": ("list", "show"),
        "claim": ("list", "show", "ageing", "insurer-summary"),
        "procedure": ("list",),
        "surgery": ("list", "show", "vitals-trend"),
        "bundle": ("validate",),
        "hl7": ("validate",),
    }
)


def classified_commands() -> frozenset[tuple[str, str]]:
    """Every (command, action) pair authorisation knows how to judge."""
    return _READS | _ANY_ACTOR | frozenset(_RESTRICTED)


def create_actor(
    store: Store,
    *,
    actor: str,
    name: str,
    role: str,
    staff_id: int | None = None,
) -> Actor:
    actor = require_actor(actor)
    clean_name = require_text(name, field="actor name", max_length=80)
    require_choice(role, ACTOR_ROLES, field="role")
    with store.transaction():
        if staff_id is not None:
            get_staff(store, staff_id)
        actor_id = insert_or_conflict(
            store,
            "INSERT INTO actors (name, role, staff_id, active, created_at)"
            " VALUES (?, ?, ?, 1, ?)",
            (clean_name, role, staff_id, now_iso()),
            conflict=f"actor {clean_name} already exists",
        )
        audit_now(store, actor, "create", "actor", actor_id, role)
    return get_actor(store, clean_name)


def get_actor(store: Store, name: str) -> Actor:
    clean_name = require_text(name, field="actor name", max_length=80)
    return fetch_result(
        store,
        _ACTOR_SELECT + " WHERE name = ?",
        (clean_name,),
        missing=f"actor {clean_name} is not registered",
        convert=_actor_from_row,
    )


def list_actors(store: Store) -> list[Actor]:
    return fetch_results(store, _ACTOR_SELECT + " ORDER BY name", (), convert=_actor_from_row)


def deactivate_actor(store: Store, *, actor: str, name: str) -> Actor:
    actor = require_actor(actor)
    with store.transaction():
        registered = get_actor(store, name)
        if not registered["active"]:
            raise InvalidStateError(f"actor {name} is already inactive")
        if registered["role"] == "admin" and strict_actor_enabled(store):
            admins = store.connection.execute(
                "SELECT COUNT(*) FROM actors WHERE role = 'admin' AND active = 1"
            ).fetchone()[0]
            if int(admins) <= 1:
                raise InvalidStateError(
                    "cannot deactivate the last active admin while strict mode is on"
                )
        store.connection.execute("UPDATE actors SET active = 0 WHERE id = ?", (registered["id"],))
        audit_now(store, actor, "deactivate", "actor", registered["id"], "")
    return get_actor(store, name)


def strict_actor_enabled(store: Store) -> bool:
    row = store.connection.execute(
        "SELECT value FROM clinic_settings WHERE key = ?", (STRICT_KEY,)
    ).fetchone()
    return row is not None and str(row[0]) == "on"


def set_strict_actor(store: Store, *, actor: str, enabled: bool) -> StrictActorSetting:
    actor = require_actor(actor)
    with store.transaction():
        if enabled:
            admins = store.connection.execute(
                "SELECT COUNT(*) FROM actors WHERE role = 'admin' AND active = 1"
            ).fetchone()[0]
            if int(admins) == 0:
                raise InvalidStateError(
                    "register an active admin actor before enabling strict mode"
                )
        store.connection.execute(
            "INSERT INTO clinic_settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (STRICT_KEY, "on" if enabled else "off"),
        )
        audit_now(store, actor, "strict_actor", "clinic_settings", 0, "on" if enabled else "off")
    return {"strict_actor": enabled}


def authorize(store: Store, *, actor: str, command: str, action: str | None) -> None:
    """Enforce strict mode for one CLI command; a no-op when it is off.

    Bootstrap: while no actor is registered, ``actor add`` is allowed so
    the first admin can be created. Enabling strict mode itself requires
    an admin to exist, and in strict mode only an admin can change it.
    An unclassified (command, action) pair is refused in every mode:
    classification is part of adding a command, not an afterthought.
    """
    verb = action or ""
    pair = (command, verb)
    if pair in _READS:
        return
    if pair not in _ANY_ACTOR and pair not in _RESTRICTED:
        raise PermissionDeniedError(
            f"unclassified command {(command + ' ' + verb).strip()!r} refused (fail-closed)"
        )
    registered_count = int(store.connection.execute("SELECT COUNT(*) FROM actors").fetchone()[0])
    if pair == ("actor", "add") and registered_count == 0:
        return
    if not strict_actor_enabled(store):
        return
    if not actor.strip():
        raise PermissionDeniedError("strict mode: mutations require a registered --actor")
    try:
        registered = get_actor(store, actor)
    except NotFoundError as exc:
        raise PermissionDeniedError(f"strict mode: actor {actor!r} is not registered") from exc
    if not registered["active"]:
        raise PermissionDeniedError(f"strict mode: actor {actor!r} is inactive")
    allowed = _RESTRICTED.get(pair)
    if allowed is not None and registered["role"] not in (*allowed, "admin"):
        raise PermissionDeniedError(
            f"strict mode: role {registered['role']} cannot run"
            f" '{(command + ' ' + verb).strip()}'; needs {' or '.join(allowed)}"
        )
