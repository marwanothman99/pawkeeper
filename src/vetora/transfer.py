"""Export: CSV/JSON per entity, plus a full JSON snapshot.

Exports read through a closed allowlist of entity queries - identifiers
never come from user input. Branch-scoped rows carry their branch_id;
appointments, boarding stays and surgery cases export the branch of
their room, kennel or theatre, derived at read time like everywhere
else. Rota weeks, shifts, swaps and surgery cases export for the
record; they are not importable, because a
published rota is a decision with approvals behind it, not reference
data to recreate row by row. Controlled-drug investigations,
sign-offs and the movement register likewise export for the record
only; recreating them row by row would forge an audit trail. Service
areas and packages are reference data and import like kennels and
procedures; package purchases and service bookings export for the
record only, because recreating them would forge prepaid-session
usage and attendance history. Nutrition plans, weight entries and
plan reviews likewise export for the record only; recreating them
would forge clinical history and review decisions. Tele consults,
their consent records and notes export for the record only too;
recreating them would forge consent and clinical advice. Referrals,
their documents and notes export for the record only for the same
reason: recreating them would forge a clinical handover, its
response and the segregation of duties behind both. Owner
preferences are reference data and import; consent records and the
communications log export for the record only, because recreating
them would forge consent and contact history. Suppliers are
reference data and import; purchase orders and their lines export
for the record only, because recreating them would forge the
approval segregation and receiving history behind the stock. A
medicine's preferred_supplier_id exports for the record and is
ignored on import (supplier ids are not stable across databases);
relink with ``medicine set-supplier`` after importing suppliers.
Pay rates, timesheet periods and their entries export for the record
only; recreating them would forge pay rates and the approval and
export history behind a payroll file. Dental charts, tooth findings
and dental treatments likewise export for the record only;
recreating them would forge a clinical examination, its findings
and the anaesthesia link behind completed work. Chronic conditions,
monitoring readings, medication schedules, adherence logs and flare
episodes export for the record only too; recreating them would
forge a diagnosis, its target range and the adherence history
behind a management decision. Screening protocols and their
checklist items are reference data and import like procedures;
wellness enrolments, checks, check items and parasite treatments
export for the record only, because recreating them would forge a
clinical examination, its findings and the cover history behind a
compliance figure. Ward cages are reference data and import like
kennels; admissions, observation charts, fluid orders and discharge
summaries export for the record only, because recreating them would
forge an inpatient stay, its charted vitals and the discharge
decision behind both. Heat cycles, matings, pregnancy checks,
litters and neonates likewise export for the record only;
recreating them would forge parentage, a pregnancy diagnosis and
the birth counts behind a survival figure. Behaviour assessments,
training plans and sessions and behaviour incidents export for the
record only too; recreating them would forge dimension scores, a
progress history and the segregation behind a resolved incident.
Home visits and their outcomes export for the record only as well;
recreating them would forge attendance at a client's address and the
findings recorded there. Euthanasia records, body-care arrangements
and condolences likewise export for the record only; recreating them
would forge client consent to a death and the aftercare that
followed. Imaging studies, reports and measurements likewise export
for the record only; recreating them would forge a clinical report
and the critical-findings communication behind it. Equipment
assets, maintenance schedules and records, fault reports and
temperature logs likewise export for the record only; recreating
them would forge the maintenance and safety history behind an
asset's status. Import lives in
``vetora.transfer_import``.
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
from typing import Any

from vetora.common import now_iso, row_dict
from vetora.errors import ValidationError
from vetora.store import Store
from vetora.validation import require_choice

ENTITY_QUERIES: dict[str, str] = {
    "branches": "SELECT id, code, name, address, timezone, status, is_main, rota_enforced,"
    " created_at, deactivated_at FROM branches ORDER BY id",
    "owners": "SELECT id, full_name, email, phone, address, created_at FROM owners ORDER BY id",
    "animals": "SELECT id, owner_id, name, species, breed, sex, neutered, birth_date,"
    " microchip, weight_grams, created_at FROM animals ORDER BY id",
    "staff": "SELECT id, branch_id, full_name, role, email, active, created_at"
    " FROM staff ORDER BY id",
    "rooms": "SELECT id, branch_id, name, kind, created_at FROM rooms ORDER BY id",
    "appointments": "SELECT ap.id, ap.animal_id, ap.veterinarian_id, ap.room_id,"
    " r.branch_id, ap.starts_at, ap.ends_at, ap.reason, ap.status, ap.created_at"
    " FROM appointments ap JOIN rooms r ON r.id = ap.room_id ORDER BY ap.id",
    "visits": "SELECT id, animal_id, veterinarian_id, appointment_id, started_at, ended_at,"
    " status, presenting_complaint, notes, weight_grams, created_at FROM visits ORDER BY id",
    "vaccinations": "SELECT id, animal_id, visit_id, vaccine, batch, administered_on,"
    " due_on, administered_by, created_at FROM vaccinations ORDER BY id",
    "price_items": "SELECT id, code, name, unit_cents, active, created_at"
    " FROM price_items ORDER BY id",
    "invoices": "SELECT i.id, i.owner_id, i.visit_id, i.appointment_id,"
    " i.boarding_stay_id, i.surgery_case_id, t.status, i.discount_cents,"
    " i.tax_rate_bps, i.created_by, i.issued_by, i.issued_at, i.created_at"
    " FROM invoices i JOIN invoice_totals t ON t.id = i.id ORDER BY i.id",
    "kennels": "SELECT id, branch_id, name, capacity, max_weight_grams, isolation,"
    " created_at FROM kennels ORDER BY id",
    "boarding_stays": "SELECT b.id, b.animal_id, b.kennel_id, k.branch_id, b.starts_at,"
    " b.ends_at, b.status, b.feeding_notes, b.medication_notes, b.created_at"
    " FROM boarding_stays b JOIN kennels k ON k.id = b.kennel_id ORDER BY b.id",
    "medicines": "SELECT id, sku, name, unit, controlled, reorder_level,"
    " preferred_supplier_id, created_at FROM medicines ORDER BY id",
    "medicine_batches": "SELECT id, medicine_id, branch_id, lot, expires_on,"
    " quantity_on_hand, created_at FROM medicine_batches ORDER BY id",
    "rota_weeks": "SELECT id, branch_id, week_start, status, created_by, created_at,"
    " published_by, published_at FROM rota_weeks ORDER BY id",
    "shifts": "SELECT id, rota_week_id, branch_id, staff_id, role_on_shift, starts_at,"
    " ends_at, status, cancel_reason, created_by, created_at FROM shifts ORDER BY id",
    "shift_swaps": "SELECT id, shift_id, counterpart_shift_id, requested_by_staff_id,"
    " counterpart_staff_id, status, reason, decided_by, created_at, updated_at"
    " FROM shift_swaps ORDER BY id",
    "insurers": "SELECT id, name, email, phone, active, created_at FROM insurers ORDER BY id",
    "policies": "SELECT id, insurer_id, animal_id, policy_number, coverage_percent,"
    " annual_limit_cents, deductible_cents, excess_cents, copay_percent, starts_on,"
    " ends_on, status, status_reason, created_by, created_at FROM policies ORDER BY id",
    "policy_exclusions": "SELECT id, policy_id, kind, pattern, created_at"
    " FROM policy_exclusions ORDER BY id",
    "claims": "SELECT id, policy_id, visit_id, status, incident_on, diagnosis_code,"
    " description, requires_lab, claimed_cents, excluded_cents,"
    " deductible_applied_cents, excess_applied_cents, eligible_cents, approved_cents,"
    " denial_reason, created_by, submitted_by, submitted_at, reviewed_by, decided_by,"
    " decided_at, closed_by, closed_at, created_at FROM claims ORDER BY id",
    "claim_lines": "SELECT id, claim_id, invoice_id, invoice_line_id, description,"
    " amount_cents, excluded, exclusion_reason, eligible_cents, created_at"
    " FROM claim_lines ORDER BY id",
    "claim_documents": "SELECT id, claim_id, kind, reference, received_on, recorded_by,"
    " created_at FROM claim_documents ORDER BY id",
    "claim_payouts": "SELECT id, claim_id, invoice_id, payment_id, amount_cents,"
    " recorded_by, paid_at, created_at FROM claim_payouts ORDER BY id",
    "surgery_procedures": "SELECT id, code, name, typical_duration_minutes, price_code,"
    " active, created_at FROM surgery_procedures ORDER BY id",
    "surgery_cases": "SELECT c.id, c.animal_id, c.procedure_id, c.surgeon_id,"
    " c.anaesthetist_id, c.theatre_room_id, r.branch_id, c.starts_at, c.ends_at,"
    " c.status, c.fasting_confirmed, c.consent_signed, c.bloodwork_done,"
    " c.weight_grams, c.status_reason, c.post_op_instructions, c.outcome,"
    " c.follow_up_appointment_id, c.created_by, c.created_at, c.admitted_at,"
    " c.anaesthetised_at, c.in_progress_at, c.recovery_at, c.discharged_at"
    " FROM surgery_cases c JOIN rooms r ON r.id = c.theatre_room_id ORDER BY c.id",
    "anaesthesia_drugs": "SELECT id, case_id, medicine_id, status, dose_mg_per_kg,"
    " concentration_mg_per_ml, planned_dose_mg, planned_volume_ml,"
    " administered_dose_mg, quantity_units, price_code, administered_by,"
    " administered_at, witness, created_at FROM anaesthesia_drugs ORDER BY id",
    "surgery_vitals": "SELECT id, case_id, recorded_at, heart_rate_bpm,"
    " respiratory_rate, spo2_percent, temperature_c_tenths, systolic_bp,"
    " diastolic_bp, recorded_by, created_at FROM surgery_vitals ORDER BY id",
    "surgery_complications": "SELECT id, case_id, recorded_at, severity, description,"
    " recorded_by, resolved_at, created_at FROM surgery_complications ORDER BY id",
    "stock_movements": "SELECT id, batch_id, kind, quantity_delta, balance_after,"
    " reason, actor, witness, animal_id, visit_id, surgery_case_id, created_at"
    " FROM stock_movements ORDER BY id",
    "controlled_investigations": "SELECT id, branch_id, medicine_id, source,"
    " stock_count_id, signoff_id, variance_units, status, opened_by, investigator,"
    " resolved_by, resolution, created_at, updated_at, resolved_at"
    " FROM controlled_investigations ORDER BY id",
    "controlled_investigation_notes": "SELECT id, investigation_id, author, note,"
    " created_at FROM controlled_investigation_notes ORDER BY id",
    "controlled_signoffs": "SELECT id, branch_id, medicine_id, period_start,"
    " period_end, counted_quantity, book_quantity, variance_units, unit_cents,"
    " variance_cents, counted_by, signed_by, created_at"
    " FROM controlled_signoffs ORDER BY id",
    "service_areas": "SELECT id, branch_id, name, kind, capacity,"
    " max_weight_grams, active, created_at FROM service_areas ORDER BY id",
    "service_packages": "SELECT id, code, name, kind, sessions_total,"
    " price_code, validity_days, active, created_at FROM service_packages"
    " ORDER BY id",
    "package_purchases": "SELECT id, animal_id, package_id, purchased_on,"
    " expires_on, sessions_used, status, created_by, created_at"
    " FROM package_purchases ORDER BY id",
    "service_bookings": "SELECT s.id, s.animal_id, s.area_id, ar.branch_id,"
    " s.package_purchase_id, s.starts_at, s.ends_at, s.status, s.notes,"
    " s.created_by, s.checked_in_at, s.completed_at, s.created_at"
    " FROM service_bookings s JOIN service_areas ar ON ar.id = s.area_id"
    " ORDER BY s.id",
    "nutrition_plans": "SELECT id, animal_id, veterinarian_id, goal,"
    " start_weight_grams, target_weight_grams, daily_kcal, food_name,"
    " grams_per_day, starts_on, review_on, status, created_by, created_at,"
    " closed_by, closed_at, closed_reason FROM nutrition_plans ORDER BY id",
    "weight_entries": "SELECT id, animal_id, plan_id, recorded_on,"
    " weight_grams, body_condition_score, recorded_by, source, visit_id,"
    " created_at FROM weight_entries ORDER BY id",
    "plan_reviews": "SELECT id, plan_id, reviewed_on, reviewer_id, decision,"
    " new_daily_kcal, next_review_on, notes, created_at"
    " FROM plan_reviews ORDER BY id",
    "tele_consults": "SELECT id, animal_id, veterinarian_id, branch_id, channel,"
    " starts_at, ends_at, status, reason, meeting_ref, recording_requested,"
    " consent_revoked, created_by, created_at, started_at, ended_at, outcome,"
    " follow_up_required, status_reason FROM tele_consults ORDER BY id",
    "tele_consents": "SELECT id, consult_id, owner_id, consent_type, status,"
    " recorded_by, recorded_at, method, notes FROM tele_consents ORDER BY id",
    "tele_notes": "SELECT id, consult_id, author, kind, body, created_at"
    " FROM tele_notes ORDER BY id",
    "referrals": "SELECT id, animal_id, from_branch_id, to_branch_id,"
    " external_specialist, referring_vet_id, receiving_vet_id, specialty,"
    " urgency, reason, clinical_summary, status, sent_at, sent_by,"
    " responded_at, responded_by, appointment_id, outcome, decline_reason,"
    " cancel_reason, created_by, created_at, updated_at, expires_on"
    " FROM referrals ORDER BY id",
    "referral_documents": "SELECT id, referral_id, kind, reference,"
    " recorded_by, created_at FROM referral_documents ORDER BY id",
    "referral_notes": "SELECT id, referral_id, author, body, created_at"
    " FROM referral_notes ORDER BY id",
    "owner_preferences": "SELECT owner_id, preferred_channel, language,"
    " marketing_opt_in, appointment_reminders, lab_notifications,"
    " quiet_hours_start, quiet_hours_end, updated_by, updated_at"
    " FROM owner_preferences ORDER BY owner_id",
    "communication_consents": "SELECT id, owner_id, purpose, status, method,"
    " recorded_by, recorded_at, notes FROM communication_consents ORDER BY id",
    "communications": "SELECT id, owner_id, animal_id, channel, direction,"
    " purpose, subject, body, status, related_entity, related_id, created_by,"
    " created_at, scheduled_after, sent_at, delivered_at, failure_reason"
    " FROM communications ORDER BY id",
    "suppliers": "SELECT id, code, name, email, phone, lead_time_days, active, created_at"
    " FROM suppliers ORDER BY id",
    "purchase_orders": "SELECT id, supplier_id, branch_id, status, created_by, submitted_by,"
    " submitted_at, approved_by, approved_at, expected_on, notes, created_at"
    " FROM purchase_orders ORDER BY id",
    "purchase_order_lines": "SELECT id, order_id, medicine_id, quantity_ordered,"
    " quantity_received, unit_cost_cents, created_at FROM purchase_order_lines ORDER BY id",
    "pay_rates": "SELECT id, staff_id, hourly_cents, effective_from, created_by,"
    " created_at FROM pay_rates ORDER BY id",
    "timesheet_periods": "SELECT id, branch_id, starts_on, ends_on, status, created_by,"
    " submitted_by, submitted_at, approved_by, approved_at, exported_at, created_at"
    " FROM timesheet_periods ORDER BY id",
    "timesheet_entries": "SELECT id, period_id, staff_id, shift_id, work_date, minutes,"
    " kind, source, note, created_by, created_at FROM timesheet_entries ORDER BY id",
    "dental_charts": "SELECT id, animal_id, visit_id, examined_by, examined_on,"
    " overall_grade, notes, created_by, created_at FROM dental_charts ORDER BY id",
    "tooth_findings": "SELECT id, chart_id, tooth_code, finding, severity, note,"
    " created_by, created_at FROM tooth_findings ORDER BY id",
    "dental_treatments": "SELECT id, animal_id, chart_id, tooth_code, procedure,"
    " status, price_code, planned_on, done_on, performed_by,"
    " anaesthesia_case_id, notes, created_by, created_at"
    " FROM dental_treatments ORDER BY id",
    "chronic_conditions": "SELECT id, animal_id, condition_code, label,"
    " diagnosed_on, diagnosed_by, stage, status, status_reason, status_on,"
    " target_metric, target_unit, target_low_milli, target_high_milli,"
    " review_interval_days, next_review_on, notes, created_by, created_at"
    " FROM chronic_conditions ORDER BY id",
    "monitoring_readings": "SELECT id, condition_id, metric, value_milli, unit,"
    " recorded_at, source, recorded_by, lab_order_id, created_at"
    " FROM monitoring_readings ORDER BY id",
    "medication_schedules": "SELECT id, condition_id, medicine_id, drug_name,"
    " dose_text, frequency_per_day, starts_on, ends_on, status, prescribed_by,"
    " created_by, created_at FROM medication_schedules ORDER BY id",
    "adherence_logs": "SELECT id, schedule_id, due_on, taken, recorded_by,"
    " recorded_at, note FROM adherence_logs ORDER BY id",
    "flare_episodes": "SELECT id, condition_id, started_on, ended_on, severity,"
    " signs, treatment_notes, recorded_by, created_at"
    " FROM flare_episodes ORDER BY id",
    "screening_protocols": "SELECT id, code, name, species, life_stage,"
    " interval_days, active, created_by, created_at"
    " FROM screening_protocols ORDER BY id",
    "protocol_items": "SELECT id, protocol_id, kind, label, required,"
    " created_by, created_at FROM protocol_items ORDER BY id",
    "wellness_enrolments": "SELECT id, animal_id, protocol_id, enrolled_on,"
    " next_due_on, status, enrolled_by, created_by, created_at"
    " FROM wellness_enrolments ORDER BY id",
    "wellness_checks": "SELECT id, enrolment_id, checked_on, checked_by,"
    " overall_status, notes, next_due_on, created_by, created_at"
    " FROM wellness_checks ORDER BY id",
    "wellness_check_items": "SELECT id, check_id, protocol_item_id, status,"
    " finding FROM wellness_check_items ORDER BY id",
    "parasite_treatments": "SELECT id, animal_id, product, kind,"
    " administered_on, next_due_on, administered_by, batch, created_by,"
    " created_at FROM parasite_treatments ORDER BY id",
    "ward_cages": "SELECT id, branch_id, name, kind, capacity,"
    " max_weight_grams, active, created_by, created_at"
    " FROM ward_cages ORDER BY id",
    "admissions": "SELECT a.id, a.animal_id, a.cage_id, c.branch_id,"
    " a.attending_vet_id, a.admitted_at, a.discharged_at, a.status,"
    " a.reason, a.diagnosis, a.contagious, a.estimated_discharge_on,"
    " a.outcome_reason, a.created_by, a.created_at"
    " FROM admissions a JOIN ward_cages c ON c.id = a.cage_id ORDER BY a.id",
    "observation_charts": "SELECT id, admission_id, recorded_at, recorded_by,"
    " temperature_tenths, heart_rate, respiratory_rate, pain_score,"
    " appetite, mentation, notes, created_by, created_at"
    " FROM observation_charts ORDER BY id",
    "fluid_orders": "SELECT id, admission_id, fluid_type, rate_ml_per_hour,"
    " starts_at, ends_at, status, ordered_by, stopped_by, stopped_at,"
    " created_by, created_at FROM fluid_orders ORDER BY id",
    "discharge_summaries": "SELECT id, admission_id, summary, medications,"
    " follow_up_on, discharged_by, created_by, created_at"
    " FROM discharge_summaries ORDER BY id",
    "heat_cycles": "SELECT id, animal_id, started_on, ended_on, signs,"
    " recorded_by, created_by, created_at FROM heat_cycles ORDER BY id",
    "matings": "SELECT id, female_id, male_id, external_sire, method,"
    " mated_on, performed_by, notes, created_by, created_at"
    " FROM matings ORDER BY id",
    "pregnancy_checks": "SELECT id, mating_id, animal_id, checked_on,"
    " method, result, estimated_due_on, foetus_count, checked_by,"
    " created_by, created_at FROM pregnancy_checks ORDER BY id",
    "litters": "SELECT id, mother_id, mating_id, born_on, total_born,"
    " born_alive, stillborn, complications, attended_by, created_by,"
    " created_at FROM litters ORDER BY id",
    "neonates": "SELECT id, litter_id, animal_id, sex,"
    " birth_weight_grams, status, notes, created_by, created_at"
    " FROM neonates ORDER BY id",
    "behaviour_assessments": "SELECT id, animal_id, assessed_by, assessed_on,"
    " context, fear_score, aggression_score, anxiety_score, sociability_score,"
    " handling_score, notes, created_by, created_at"
    " FROM behaviour_assessments ORDER BY id",
    "training_plans": "SELECT id, animal_id, trainer_id, goal, method, status,"
    " starts_on, review_on, created_by, created_at FROM training_plans ORDER BY id",
    "training_sessions": "SELECT id, plan_id, session_on, duration_minutes,"
    " location, exercises, score, trainer_id, notes, created_by, created_at"
    " FROM training_sessions ORDER BY id",
    "behaviour_incidents": "SELECT id, animal_id, occurred_at, kind, severity,"
    " context, reported_by, follow_up_required, resolved_at, resolved_by,"
    " resolution, created_by, created_at FROM behaviour_incidents ORDER BY id",
    "home_visits": "SELECT id, animal_id, owner_id, branch_id, staff_id,"
    " reason, visit_address, address_notes, scheduled_start, scheduled_end,"
    " status, travel_distance_metres, travel_minutes, visit_fee_cents,"
    " notes, departed_at, arrived_at, completed_at, status_reason,"
    " created_by, created_at FROM home_visits ORDER BY id",
    "home_visit_outcomes": "SELECT id, home_visit_id, findings,"
    " follow_up_required, follow_up_by, recorded_by, recorded_at,"
    " created_by, created_at FROM home_visit_outcomes ORDER BY id",
    "euthanasia_records": "SELECT id, animal_id, owner_id, branch_id,"
    " attending_staff_id, consent_reference, consent_recorded_by,"
    " consent_at, performed_at, reason_category, reason_notes,"
    " method_notes, witness_staff_id, owner_present, created_by,"
    " created_at FROM euthanasia_records ORDER BY id",
    "death_records": "SELECT id, animal_id, owner_id, branch_id, manner,"
    " died_at, recorded_by, cause, notes, euthanasia_record_id,"
    " admission_id, created_by, created_at FROM death_records ORDER BY id",
    "body_care_arrangements": "SELECT id, death_record_id,"
    " arrangement_type, provider_name, status, arranged_at,"
    " collected_at, cremated_at, ashes_returned_at, ashes_return_method,"
    " ashes_returned_to, completed_at, paw_print_requested,"
    " keepsake_requested, keepsake_description, fee_cents, notes,"
    " created_by, created_at FROM body_care_arrangements ORDER BY id",
    "condolence_communications": "SELECT id, death_record_id,"
    " owner_id, channel, template_ref, sent_at, sent_by, notes,"
    " created_by, created_at FROM condolence_communications ORDER BY id",
    "imaging_studies": "SELECT id, animal_id, branch_id, visit_id, modality,"
    " body_region, indication, priority, status, requested_by, requested_at,"
    " scheduled_at, performed_by, performed_at, sedation_type, sedation_notes,"
    " external_referral, external_provider, fee_cents, cancel_reason,"
    " cancelled_at, notes, created_by, created_at FROM imaging_studies ORDER BY id",
    "imaging_reports": "SELECT id, study_id, reporter_id, reported_at, findings,"
    " impression, recommendation, critical, critical_communicated_to,"
    " critical_communicated_at, created_by, created_at"
    " FROM imaging_reports ORDER BY id",
    "imaging_measurements": "SELECT id, study_id, label, value, unit, recorded_by,"
    " recorded_at, created_by, created_at FROM imaging_measurements ORDER BY id",
    "triage_assessments": "SELECT id, animal_id, branch_id, assessed_by,"
    " assessed_at, presenting_complaint, category, heart_rate,"
    " respiratory_rate, temperature_tenths, mucous_membrane, crt_tenths,"
    " pain_score, mentation, disposition, disposition_at, admission_id,"
    " death_record_id, notes, created_by, created_at"
    " FROM triage_assessments ORDER BY id",
    "monitoring_charts": "SELECT id, animal_id, branch_id, admission_id,"
    " started_by, started_at, interval_minutes, status, closed_by,"
    " closed_at, close_reason, notes, created_by, created_at"
    " FROM monitoring_charts ORDER BY id",
    "monitoring_observations": "SELECT id, chart_id, observed_at, observer_id,"
    " heart_rate, respiratory_rate, temperature_tenths, spo2_percent,"
    " systolic_bp, diastolic_bp, pain_score, mentation, notes,"
    " created_by, created_at FROM monitoring_observations ORDER BY id",
    "prescriptions": "SELECT id, animal_id, branch_id, medicine_id,"
    " prescriber_id, schedule_id, dose_instructions, quantity_per_day,"
    " quantity_prescribed, repeats_authorised, issued_at, expires_on,"
    " status, status_at, status_reason, warnings, notes, created_by,"
    " created_at FROM prescriptions ORDER BY id",
    "dispensing_events": "SELECT id, prescription_id, dispensed_by,"
    " dispensed_at, quantity, label_printed, witness, notes, created_by,"
    " created_at FROM dispensing_events ORDER BY id",
    "dispensing_event_batches": "SELECT id, event_id, batch_id,"
    " movement_id, lot, expires_on, quantity"
    " FROM dispensing_event_batches ORDER BY id",
    "refill_requests": "SELECT id, prescription_id, requested_by,"
    " channel, requested_at, quantity_requested, status, decided_by,"
    " decided_at, decision_reason, dispensing_event_id, notes,"
    " created_by, created_at FROM refill_requests ORDER BY id",
    "estimates": "SELECT id, animal_id, branch_id, title, status,"
    " valid_until, discount_cents, tax_rate_bps, deposit_cents,"
    " deposit_percent_bps, deposit_paid_cents, deposit_method,"
    " deposit_reference, deposit_paid_at, sent_at, decided_at,"
    " decline_reason, superseded_by_id, converted_invoice_id,"
    " converted_at, notes, created_by, created_at"
    " FROM estimates ORDER BY id",
    "estimate_lines": "SELECT id, estimate_id, price_code, medicine_id,"
    " description, quantity, unit_cents, created_at"
    " FROM estimate_lines ORDER BY id",
    "estimate_consents": "SELECT id, estimate_id, accepted_by, channel,"
    " recorded_by, recorded_at, consent_text_version, consent_text,"
    " consent_hash, notes FROM estimate_consents ORDER BY id",
    "equipment_assets": "SELECT id, branch_id, room_id, name, category,"
    " manufacturer, model, serial_number, acquired_on, warranty_until,"
    " status, location, storage_min_tenths, storage_max_tenths, notes,"
    " status_reason, retired_at, created_by, created_at"
    " FROM equipment_assets ORDER BY id",
    "maintenance_schedules": "SELECT id, asset_id, task_type, interval_days,"
    " first_due_on, last_done_on, active, notes, created_by, created_at"
    " FROM maintenance_schedules ORDER BY id",
    "maintenance_records": "SELECT id, asset_id, schedule_id, task_type,"
    " performed_by_staff_id, external_provider, performed_at, result,"
    " cost_cents, certificate_reference, next_due_override, notes,"
    " created_by, created_at FROM maintenance_records ORDER BY id",
    "fault_reports": "SELECT id, asset_id, reported_by_staff_id, reported_at,"
    " severity, description, status, resolved_by_staff_id, resolved_at,"
    " resolution, created_by, created_at FROM fault_reports ORDER BY id",
    "temperature_logs": "SELECT id, asset_id, recorded_by_staff_id, recorded_at,"
    " temperature_tenths, storage_min_tenths, storage_max_tenths, notes,"
    " created_by, created_at FROM temperature_logs ORDER BY id",
    "audit_log": "SELECT id, actor, action, entity, entity_id, detail, created_at"
    " FROM audit_log ORDER BY id",
}

EXPORT_FORMATS = ("csv", "json")


def _entity_rows(store: Store, entity: str) -> list[dict[str, Any]]:
    query = ENTITY_QUERIES.get(entity)
    if query is None:
        raise ValidationError(
            f"unknown entity {entity!r}; expected one of {', '.join(sorted(ENTITY_QUERIES))}"
        )
    return [row_dict(row) for row in store.connection.execute(query).fetchall()]


def export_entity(
    store: Store, *, entity: str, export_format: str, out_path: str
) -> dict[str, Any]:
    require_choice(export_format, EXPORT_FORMATS, field="format", include_value=False)
    rows = _entity_rows(store, entity)
    if export_format == "json":
        text = json.dumps(rows, indent=2, sort_keys=True) + "\n"
    else:
        buffer = io.StringIO()
        fieldnames = list(rows[0].keys()) if rows else _columns(store, entity)
        writer = csv.DictWriter(buffer, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_cell(value) for key, value in row.items()})
        text = buffer.getvalue()
    write_private(Path(out_path), text)
    return {"entity": entity, "format": export_format, "rows": len(rows), "path": out_path}


def csv_cell(value: Any) -> Any:
    """One CSV cell, neutralised against spreadsheet formula injection.

    A free-text value a spreadsheet would evaluate (leading ``= + - @``,
    optionally after spaces/tabs it trims) is prefixed with an apostrophe.
    CSV import strips that apostrophe back off, so exports round-trip.
    Shared by every CSV exporter; JSON needs no neutralisation.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        stripped = value.lstrip(" \t")
        if stripped[:1] in ("=", "+", "-", "@") or value[:1] in ("\t", "\r"):
            return "'" + value
    return value


def _columns(store: Store, entity: str) -> list[str]:
    cursor = store.connection.execute(ENTITY_QUERIES[entity] + " LIMIT 0")
    return [str(column[0]) for column in cursor.description]


def export_snapshot(store: Store, *, out_path: str) -> dict[str, Any]:
    """Every table as one JSON document, for archival or migration."""
    tables = {entity: _entity_rows(store, entity) for entity in ENTITY_QUERIES}
    payload = {
        "schema_version": store.schema_version,
        "exported_at": now_iso(),
        "tables": tables,
    }
    write_private(Path(out_path), json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return {
        "path": out_path,
        "schema_version": store.schema_version,
        "rows": {entity: len(rows) for entity, rows in tables.items()},
    }


def write_private(path: Path, text: str) -> None:
    """Write a private (0600) export file; shared by every exporter."""
    try:
        if path.parent != Path(""):
            path.parent.mkdir(parents=True, exist_ok=True)
        # Create with 0600 from the first byte; chmod-after-write would
        # leave a window at the umask default for client data.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                handle.write(text)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
    except OSError as exc:
        raise ValidationError(f"cannot write {path}: {exc}") from exc


def read_bounded_text(path: Path, *, limit: int) -> str:
    """Read an import/validate file, refusing oversize or non-UTF-8 input.

    The size check runs before the read so a hostile or accidental huge
    file is refused from its metadata, not loaded into memory first.
    """
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ValidationError(f"cannot read {path}: {exc}") from exc
    if size > limit:
        raise ValidationError(f"{path} is {size} bytes; the limit is {limit}")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"cannot read {path}: {exc}") from exc
