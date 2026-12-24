"""Mutation classification for strict-actor authorisation.

Every (command, action) pair the parser can produce is classified
exactly once: here for mutations - ``RESTRICTED`` names the roles
that may run each pair (admin may run all of them), ``ANY_ACTOR``
the mutations any registered active actor may run - and in
``pawkeeper.permissions_reads`` for reads. A pair in none of the three
sets is refused outright (fail-closed), so a new command must be
classified before it can run; a test pins the classification to the
parser surface.
"""

from __future__ import annotations


def pairs(spec: dict[str, tuple[str, ...]]) -> frozenset[tuple[str, str]]:
    """Expand a command -> actions table into (command, action) pairs."""
    return frozenset((command, action) for command, actions in spec.items() for action in actions)


# Authorisation classification for every (command, action) the parser
# can produce. Fail-closed: a pair in none of the three sets below is
# refused outright, so a new command cannot silently default to "any
# registered actor" - it must be classified here first, and a test pins
# the classification to the parser surface. Reads are explicit pairs,
# never inferred from the verb; admin can run every restricted pair.
RESTRICTED: dict[tuple[str, str], tuple[str, ...]] = {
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
    # Registration standing and CPD targets are manager-maintained;
    # recording one's own CPD is any registered actor (below).
    ("registration", "add"): ("manager",),
    ("registration", "status"): ("manager",),
    ("registration", "renew"): ("manager",),
    ("cpd", "requirement-set"): ("manager",),
    # Health plans are priced products: putting one on sale,
    # retiring it and cancelling a subscription with its
    # settlement are manager acts; taking an instalment is
    # cashier work, like invoice payment.
    ("health-plan", "add"): ("manager",),
    ("health-plan", "deactivate"): ("manager",),
    ("health-plan", "activate"): ("manager",),
    ("plan-enrolment", "cancel"): ("manager",),
    ("plan-payment", "pay"): ("cashier", "manager"),
    # The substantive complaint response and closing (with any
    # goodwill) are manager acts; logging, acknowledging and
    # investigating are front-desk work. Incident review and the
    # actions sign-off need a manager or the treating veterinarian;
    # reporting an incident is open to everyone, by design.
    ("complaint", "respond"): ("manager",),
    ("complaint", "close"): ("manager",),
    ("incident", "review"): ("manager", "veterinarian"),
    # Destination rules are manager-maintained reference data;
    # issuing a travel certificate and its clinical examination
    # are the veterinarian's acts, tapeworm treatment clinical
    # staff work, and cancelling needs a manager or veterinarian.
    ("travel-rule", "set"): ("manager",),
    ("travel-certificate", "issue"): ("veterinarian",),
    ("travel-certificate", "record-exam"): ("veterinarian",),
    ("travel-certificate", "record-tapeworm"): ("veterinarian", "nurse"),
    ("travel-certificate", "cancel"): ("manager", "veterinarian"),
    # Prescribing fluids is the veterinarian's act; charting
    # administrations, closing plans and working the treatment
    # sheet are veterinarian or nurse work.
    ("fluid-plan", "prescribe"): ("veterinarian",),
    ("fluid-plan", "administer"): ("veterinarian", "nurse"),
    ("fluid-plan", "stop"): ("veterinarian", "nurse"),
    ("fluid-plan", "complete"): ("veterinarian", "nurse"),
    ("treatment-task", "schedule"): ("veterinarian", "nurse"),
    ("treatment-task", "done"): ("veterinarian", "nurse"),
    ("treatment-task", "miss"): ("veterinarian", "nurse"),
    ("treatment-task", "skip"): ("veterinarian", "nurse"),
    ("incident", "complete"): ("manager", "veterinarian"),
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
    # Credit limits and holds are manager acts; agreeing a payment
    # plan is manager or cashier work, taking its instalments
    # cashier work like invoice payment, cancelling a manager act.
    # Chasing debt is any registered actor (below).
    ("credit-account", "set"): ("manager",),
    ("credit-account", "hold"): ("manager",),
    ("credit-account", "release"): ("manager",),
    ("credit-account", "close"): ("manager",),
    ("payment-plan", "create"): ("manager", "cashier"),
    ("payment-plan", "pay"): ("cashier", "manager"),
    ("payment-plan", "cancel"): ("manager",),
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


# Mutations any registered active actor may run in strict mode.
ANY_ACTOR = pairs(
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
        "debt-chase": ("record",),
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
        "cpd": ("record",),
        "plan-enrolment": ("add", "pause", "resume", "use"),
        "complaint": ("add", "assign", "acknowledge", "investigate", "escalate"),
        "feedback": ("record",),
        "incident": ("report", "action-add", "action-complete"),
        "travel-certificate": ("add", "update", "use"),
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
