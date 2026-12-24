"""Export allowlist, core entities: registry to services.

One closed SELECT per exportable entity - identifiers never come
from user input. ``pawkeeper.transfer`` merges this table with
``pawkeeper.transfer_queries_clinical`` into ``ENTITY_QUERIES``; see
that module for which entities import back and which export for
the record only.
"""

from __future__ import annotations

CORE_ENTITY_QUERIES: dict[str, str] = {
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
    "credit_accounts": "SELECT id, owner_id, credit_limit_cents, terms_days, status,"
    " hold_reason, status_changed_at, created_by, created_at"
    " FROM credit_accounts ORDER BY id",
    "debt_chases": "SELECT id, owner_id, chased_at, channel, stage, outcome,"
    " next_action_on, override_reason, created_by, created_at"
    " FROM debt_chases ORDER BY id",
    "payment_plans": "SELECT id, owner_id, total_cents, instalments_count, frequency,"
    " started_on, status, cancel_reason, created_by, created_at"
    " FROM payment_plans ORDER BY id",
    "payment_plan_instalments": "SELECT id, plan_id, sequence, due_on, amount_cents,"
    " paid_on, paid_amount_cents FROM payment_plan_instalments ORDER BY id",
}
