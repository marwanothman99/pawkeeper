"""Append-only schema migrations, assembled from era modules.

Never edit a shipped entry; add the next version to the latest era
module (``migrations_credit``). ``Store`` checks the assembled versions
are contiguous from 1 and applies each atomically, so an existing
database upgrades through exactly the same SQL in the same order as
a fresh one.
"""

from __future__ import annotations

from pawkeeper.migrations_behaviour import BEHAVIOUR_MIGRATIONS
from pawkeeper.migrations_breeding import BREEDING_MIGRATIONS
from pawkeeper.migrations_chronic import CHRONIC_MIGRATIONS
from pawkeeper.migrations_communications import COMMUNICATIONS_MIGRATIONS
from pawkeeper.migrations_complaints import COMPLAINT_MIGRATIONS
from pawkeeper.migrations_controlled import CONTROLLED_MIGRATIONS
from pawkeeper.migrations_cpd import CPD_MIGRATIONS
from pawkeeper.migrations_credit import CREDIT_MIGRATIONS
from pawkeeper.migrations_dental import DENTAL_MIGRATIONS
from pawkeeper.migrations_early import EARLY_MIGRATIONS
from pawkeeper.migrations_end_of_life import END_OF_LIFE_MIGRATIONS
from pawkeeper.migrations_equipment import EQUIPMENT_MIGRATIONS
from pawkeeper.migrations_estimates import ESTIMATES_MIGRATIONS
from pawkeeper.migrations_fluid_therapy import FLUID_THERAPY_MIGRATIONS
from pawkeeper.migrations_health_plans import HEALTH_PLAN_MIGRATIONS
from pawkeeper.migrations_home_visits import HOME_VISITS_MIGRATIONS
from pawkeeper.migrations_hospital import HOSPITAL_MIGRATIONS
from pawkeeper.migrations_imaging import IMAGING_MIGRATIONS
from pawkeeper.migrations_insurance import INSURANCE_MIGRATIONS
from pawkeeper.migrations_late import LATE_MIGRATIONS
from pawkeeper.migrations_network import NETWORK_MIGRATIONS
from pawkeeper.migrations_payroll import PAYROLL_MIGRATIONS
from pawkeeper.migrations_pharmacy import PHARMACY_MIGRATIONS
from pawkeeper.migrations_procurement import PROCUREMENT_MIGRATIONS
from pawkeeper.migrations_services import SERVICES_MIGRATIONS
from pawkeeper.migrations_surgery import SURGERY_MIGRATIONS
from pawkeeper.migrations_travel import TRAVEL_MIGRATIONS
from pawkeeper.migrations_triage import TRIAGE_MIGRATIONS
from pawkeeper.migrations_wellness import WELLNESS_MIGRATIONS

MIGRATIONS: tuple[tuple[int, str], ...] = (
    EARLY_MIGRATIONS
    + LATE_MIGRATIONS
    + NETWORK_MIGRATIONS
    + INSURANCE_MIGRATIONS
    + SURGERY_MIGRATIONS
    + CONTROLLED_MIGRATIONS
    + SERVICES_MIGRATIONS
    + COMMUNICATIONS_MIGRATIONS
    + PROCUREMENT_MIGRATIONS
    + PAYROLL_MIGRATIONS
    + DENTAL_MIGRATIONS
    + CHRONIC_MIGRATIONS
    + WELLNESS_MIGRATIONS
    + HOSPITAL_MIGRATIONS
    + BREEDING_MIGRATIONS
    + BEHAVIOUR_MIGRATIONS
    + HOME_VISITS_MIGRATIONS
    + END_OF_LIFE_MIGRATIONS
    + IMAGING_MIGRATIONS
    + TRIAGE_MIGRATIONS
    + PHARMACY_MIGRATIONS
    + ESTIMATES_MIGRATIONS
    + EQUIPMENT_MIGRATIONS
    + CPD_MIGRATIONS
    + HEALTH_PLAN_MIGRATIONS
    + COMPLAINT_MIGRATIONS
    + TRAVEL_MIGRATIONS
    + FLUID_THERAPY_MIGRATIONS
    + CREDIT_MIGRATIONS
)
