"""CLI surface for insurers, policies and claims; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora import claim_lifecycle, claim_payouts, claims, insurance
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    insurer = commands.add_parser("insurer", help="insurance companies").add_subparsers(
        dest="action", required=True
    )
    add = insurer.add_parser("add", help="register an insurer")
    add.add_argument("--name", required=True)
    add.add_argument("--email")
    add.add_argument("--phone")
    listing = insurer.add_parser("list", help="list insurers")
    listing.add_argument("--include-inactive", action="store_true")
    show = insurer.add_parser("show", help="show an insurer")
    show.add_argument("insurer_id", type=int)
    deactivate = insurer.add_parser("deactivate", help="deactivate an insurer")
    deactivate.add_argument("insurer_id", type=int)

    policy = commands.add_parser("policy", help="per-animal insurance policies").add_subparsers(
        dest="action", required=True
    )
    add = policy.add_parser("add", help="record a policy for an animal")
    add.add_argument("--insurer-id", type=int, required=True)
    add.add_argument("--animal-id", type=int, required=True)
    add.add_argument("--policy-number", required=True)
    add.add_argument("--coverage-percent", type=int, required=True)
    add.add_argument("--annual-limit", required=True, help="decimal amount")
    add.add_argument("--deductible", default="0", help="decimal amount")
    add.add_argument("--excess", default="0", help="per-claim excess, decimal amount")
    add.add_argument("--copay-percent", type=int, default=0)
    add.add_argument("--starts-on", required=True, help="YYYY-MM-DD")
    add.add_argument("--ends-on", required=True, help="YYYY-MM-DD")
    add.add_argument("--exclusion-code", action="append", default=[])
    add.add_argument("--exclusion-text", action="append", default=[])
    listing = policy.add_parser("list", help="list policies")
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--insurer-id", type=int)
    listing.add_argument("--status", choices=insurance.POLICY_STATUSES)
    listing.add_argument("--limit", type=int, default=200)
    show = policy.add_parser("show", help="show a policy with exclusions and usage")
    show.add_argument("policy_id", type=int)
    for verb in ("lapse", "cancel"):
        step = policy.add_parser(verb, help=f"mark a policy {verb}d")
        step.add_argument("policy_id", type=int)
        step.add_argument("--reason", required=True)
    activate = policy.add_parser("activate", help="reinstate a lapsed policy")
    activate.add_argument("policy_id", type=int)
    exclusion = policy.add_parser("exclusion-add", help="add a pre-existing exclusion")
    exclusion.add_argument("policy_id", type=int)
    exclusion.add_argument("--kind", choices=insurance.EXCLUSION_KINDS, required=True)
    exclusion.add_argument("--pattern", required=True)

    claim = commands.add_parser("claim", help="insurance claims").add_subparsers(
        dest="action", required=True
    )
    create = claim.add_parser("create", help="draft a claim from issued invoices")
    create.add_argument("--policy-id", type=int, required=True)
    create.add_argument("--invoice-id", type=int, action="append", required=True)
    create.add_argument("--incident-on", required=True, help="YYYY-MM-DD")
    create.add_argument("--description", required=True)
    create.add_argument("--visit-id", type=int)
    create.add_argument("--diagnosis-code")
    create.add_argument("--requires-lab", action="store_true")
    listing = claim.add_parser("list", help="list claims")
    listing.add_argument("--policy-id", type=int)
    listing.add_argument("--insurer-id", type=int)
    listing.add_argument("--status", choices=claims.CLAIM_STATUSES)
    listing.add_argument("--limit", type=int, default=200)
    show = claim.add_parser("show", help="show a claim with lines, checklist and payouts")
    show.add_argument("claim_id", type=int)
    document = claim.add_parser("document", help="attach a checklist document")
    document.add_argument("claim_id", type=int)
    document.add_argument("--kind", choices=claims.DOCUMENT_KINDS, required=True)
    document.add_argument("--reference", required=True)
    document.add_argument("--received-on", required=True, help="YYYY-MM-DD")
    submit = claim.add_parser("submit", help="submit a draft claim to the insurer")
    submit.add_argument("claim_id", type=int)
    submit.add_argument("--submitted-at", help="ISO-8601 with timezone")
    review = claim.add_parser("review", help="mark a submitted claim under review")
    review.add_argument("claim_id", type=int)
    decide = claim.add_parser("decide", help="record the insurer decision")
    decide.add_argument("claim_id", type=int)
    decide.add_argument("--approved", required=True, help="decimal amount; 0 denies")
    decide.add_argument("--denial-reason")
    decide.add_argument("--decided-at", help="ISO-8601 with timezone")
    payout = claim.add_parser("payout", help="reconcile an insurer payout to an invoice")
    payout.add_argument("claim_id", type=int)
    payout.add_argument("--invoice-id", type=int, required=True)
    payout.add_argument("--amount", required=True, help="decimal amount")
    payout.add_argument("--reference")
    payout.add_argument("--paid-at", help="ISO-8601 with timezone")
    close = claim.add_parser("close", help="close a denied or paid claim")
    close.add_argument("claim_id", type=int)
    ageing = claim.add_parser("ageing", help="open claims by days since submission")
    ageing.add_argument("--on", dest="on_date", required=True, help="YYYY-MM-DD")
    summary = claim.add_parser("insurer-summary", help="per-insurer claim outcomes")
    summary.add_argument("--from", dest="from_date", help="YYYY-MM-DD")
    summary.add_argument("--to", dest="to_date", help="YYYY-MM-DD")


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command == "insurer":
        return _handle_insurer(store, args)
    if args.command == "policy":
        return _handle_policy(store, args)
    if args.command != "claim":
        return None
    return _handle_claim(store, args)


def _handle_insurer(store: Store, args: argparse.Namespace) -> Any:
    if args.action == "add":
        return insurance.create_insurer(
            store, actor=args.actor, name=args.name, email=args.email, phone=args.phone
        )
    if args.action == "list":
        return insurance.list_insurers(store, include_inactive=args.include_inactive)
    if args.action == "show":
        return insurance.get_insurer(store, args.insurer_id)
    return insurance.deactivate_insurer(store, actor=args.actor, insurer_id=args.insurer_id)


def _handle_policy(store: Store, args: argparse.Namespace) -> Any:
    if args.action == "add":
        return insurance.create_policy(
            store,
            actor=args.actor,
            insurer_id=args.insurer_id,
            animal_id=args.animal_id,
            policy_number=args.policy_number,
            coverage_percent=args.coverage_percent,
            annual_limit=args.annual_limit,
            deductible=args.deductible,
            excess=args.excess,
            copay_percent=args.copay_percent,
            starts_on=args.starts_on,
            ends_on=args.ends_on,
            exclusion_codes=tuple(args.exclusion_code),
            exclusion_texts=tuple(args.exclusion_text),
        )
    if args.action == "list":
        return insurance.list_policies(
            store,
            animal_id=args.animal_id,
            insurer_id=args.insurer_id,
            status=args.status,
            limit=args.limit,
        )
    if args.action == "show":
        return insurance.policy_detail(store, args.policy_id)
    if args.action == "exclusion-add":
        return insurance.add_exclusion(
            store, actor=args.actor, policy_id=args.policy_id, kind=args.kind, pattern=args.pattern
        )
    status = {"lapse": "lapsed", "cancel": "cancelled", "activate": "active"}[args.action]
    return insurance.set_policy_status(
        store,
        actor=args.actor,
        policy_id=args.policy_id,
        status=status,
        reason=args.reason if args.action in ("lapse", "cancel") else None,
    )


def _handle_claim(store: Store, args: argparse.Namespace) -> Any:
    if args.action == "create":
        return claims.create_claim(
            store,
            actor=args.actor,
            policy_id=args.policy_id,
            invoice_ids=tuple(args.invoice_id),
            incident_on=args.incident_on,
            description=args.description,
            visit_id=args.visit_id,
            diagnosis_code=args.diagnosis_code,
            requires_lab=args.requires_lab,
        )
    if args.action == "list":
        return claims.list_claims(
            store,
            policy_id=args.policy_id,
            insurer_id=args.insurer_id,
            status=args.status,
            limit=args.limit,
        )
    if args.action == "show":
        return claims.claim_detail(store, args.claim_id)
    if args.action == "document":
        return claim_lifecycle.add_document(
            store,
            actor=args.actor,
            claim_id=args.claim_id,
            kind=args.kind,
            reference=args.reference,
            received_on=args.received_on,
        )
    if args.action == "submit":
        return claim_lifecycle.submit_claim(
            store, actor=args.actor, claim_id=args.claim_id, submitted_at=args.submitted_at
        )
    if args.action == "review":
        return claim_lifecycle.review_claim(store, actor=args.actor, claim_id=args.claim_id)
    if args.action == "decide":
        return claim_lifecycle.decide_claim(
            store,
            actor=args.actor,
            claim_id=args.claim_id,
            approved=args.approved,
            denial_reason=args.denial_reason,
            decided_at=args.decided_at,
        )
    if args.action == "payout":
        return claim_payouts.record_payout(
            store,
            actor=args.actor,
            claim_id=args.claim_id,
            invoice_id=args.invoice_id,
            amount=args.amount,
            reference=args.reference,
            paid_at=args.paid_at,
        )
    if args.action == "close":
        return claim_lifecycle.close_claim(store, actor=args.actor, claim_id=args.claim_id)
    if args.action == "ageing":
        return claim_payouts.claim_ageing(store, on_date=args.on_date)
    return claim_payouts.insurer_summary(store, from_date=args.from_date, to_date=args.to_date)
