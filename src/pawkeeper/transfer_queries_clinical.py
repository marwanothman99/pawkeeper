"""Export allowlist, clinical and later entities.

The second half of the closed export SELECT table (nutrition
through equipment, plus the audit log); ``pawkeeper.transfer`` merges
it after ``pawkeeper.transfer_queries`` so entity order is unchanged.
"""

from __future__ import annotations

CLINICAL_ENTITY_QUERIES: dict[str, str] = {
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
    "fluid_plans": "SELECT id, admission_id, animal_id, prescribed_by,"
    " fluid_type, rate_ml_per_kg_hr_tenths, weight_kg_tenths,"
    " dehydration_percent, maintenance_ml_per_day,"
    " ongoing_losses_ml_per_day, started_at, status, stopped_by,"
    " stopped_at, stop_reason, created_by, created_at"
    " FROM fluid_plans ORDER BY id",
    "fluid_administrations": "SELECT id, plan_id, recorded_by,"
    " recorded_at, volume_ml, losses_ml, route, notes, created_by,"
    " created_at FROM fluid_administrations ORDER BY id",
    "treatment_tasks": "SELECT id, admission_id, animal_id, task_type,"
    " description, scheduled_at, interval_hours, assigned_role, status,"
    " done_by, done_at, skip_reason, created_by, created_at"
    " FROM treatment_tasks ORDER BY id",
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
    "staff_registrations": "SELECT id, staff_id, body, registration_number,"
    " registered_on, renews_on, status, status_reason, created_by, created_at"
    " FROM staff_registrations ORDER BY id",
    "cpd_records": "SELECT id, staff_id, title, provider, completed_on,"
    " hours_tenths, category, evidence_reference, created_by, created_at"
    " FROM cpd_records ORDER BY id",
    "cpd_requirements": "SELECT id, role, year, target_hours_tenths,"
    " created_by, created_at, updated_by, updated_at"
    " FROM cpd_requirements ORDER BY id",
    "health_plans": "SELECT id, branch_id, code, name, monthly_price_cents,"
    " term_months, vaccinations_included, health_checks_included,"
    " parasite_treatments_included, dental_discount_percent, active,"
    " created_by, created_at FROM health_plans ORDER BY id",
    "plan_enrolments": "SELECT id, animal_id, plan_id, branch_id, started_on,"
    " ends_on, monthly_price_cents, status, payment_method_note,"
    " cancel_reason, settlement_note, cancelled_on, created_by, created_at"
    " FROM plan_enrolments ORDER BY id",
    "plan_payments": "SELECT id, enrolment_id, sequence, due_on, amount_cents,"
    " paid_on, payment_method, reference, recorded_by, created_at"
    " FROM plan_payments ORDER BY id",
    "plan_entitlement_usage": "SELECT id, enrolment_id, entitlement_type,"
    " used_on, linked_record_reference, value_cents, created_by, created_at"
    " FROM plan_entitlement_usage ORDER BY id",
    "complaints": "SELECT id, owner_id, animal_id, branch_id, received_at,"
    " channel, category, severity, description, status, assigned_to,"
    " acknowledgement_due_at, acknowledged_at, response_due_at,"
    " responded_at, escalated_at, resolution, goodwill_cents,"
    " created_by, created_at FROM complaints ORDER BY id",
    "feedback_surveys": "SELECT id, owner_id, animal_id, branch_id,"
    " visit_reference, rating, nps_score, comment, submitted_at, source,"
    " created_by, created_at FROM feedback_surveys ORDER BY id",
    "incident_reports": "SELECT id, branch_id, reported_by, occurred_at,"
    " incident_type, harm_level, animal_id, description,"
    " contributing_factors, status, reviewer_id, reviewed_at,"
    " review_notes, created_by, created_at"
    " FROM incident_reports ORDER BY id",
    "incident_actions": "SELECT id, incident_id, action, owner_staff_id,"
    " due_on, completed_on, created_by, created_at"
    " FROM incident_actions ORDER BY id",
    "certificate_requirements": "SELECT id, country, rabies_required,"
    " rabies_min_days, tapeworm_required, tapeworm_window_hours,"
    " exam_window_hours, notes, created_by, created_at, updated_by,"
    " updated_at FROM certificate_requirements ORDER BY id",
    "travel_certificates": "SELECT id, animal_id, owner_id, branch_id,"
    " destination_country, travel_on, status, certificate_number,"
    " microchip_number, rabies_vaccination_id, rabies_administered_on,"
    " rabies_due_on, clinical_exam_at, clinical_exam_by,"
    " tapeworm_treated_at, tapeworm_treated_by, issuing_vet_id,"
    " issued_at, used_at, cancelled_at, cancel_reason, notes,"
    " created_by, created_at FROM travel_certificates ORDER BY id",
    "audit_log": "SELECT id, actor, action, entity, entity_id, detail, created_at"
    " FROM audit_log ORDER BY id",
}
