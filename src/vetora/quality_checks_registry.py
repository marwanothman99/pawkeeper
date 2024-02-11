"""Data-quality checks over the registry: duplicates and completeness.

Duplicate detection looks past the exact-match unique constraints:
case, spacing and punctuation variants of an email, microchip or
phone number are the duplicates that actually reach a practice
database through imports and re-registration. Same-named rooms and
kennels at different branches are legal and deliberately not flagged;
the unique constraint already covers the same-branch case.
"""

from __future__ import annotations

from vetora.quality_types import CheckSpec

CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec(
        code="owner_duplicate_phone_name",
        severity="warning",
        entity="owner",
        description="Owners sharing a name (case-insensitive) and phone number",
        sql=(
            "WITH dup AS (SELECT lower(trim(full_name)) AS n,"
            " replace(replace(replace(replace(replace(phone, ' ', ''), '-', ''),"
            " '(', ''), ')', ''), '+', '')"
            " AS p, COUNT(*) AS c FROM owners WHERE phone IS NOT NULL"
            " GROUP BY n, p HAVING c > 1)"
            " SELECT o.id AS entity_id,"
            " 'same name and phone as ' || (dup.c - 1) || ' other owner(s)' AS detail,"
            " NULL AS branch_id FROM owners o JOIN dup"
            " ON dup.n = lower(trim(o.full_name)) AND dup.p ="
            " replace(replace(replace(replace(replace(o.phone, ' ', ''), '-', ''),"
            " '(', ''), ')', ''), '+', '')"
            " WHERE :branch_id IS NULL ORDER BY o.id"
        ),
    ),
    CheckSpec(
        code="animal_microchip_variant",
        severity="warning",
        entity="animal",
        description="Animals whose microchips differ only by case, spaces or hyphens",
        sql=(
            "WITH dup AS (SELECT upper(replace(replace(trim(microchip), ' ', ''), '-', ''))"
            " AS chip, COUNT(*) AS c FROM animals WHERE microchip IS NOT NULL"
            " GROUP BY chip HAVING c > 1)"
            " SELECT a.id AS entity_id,"
            " 'microchip ' || a.microchip || ' matches ' || (dup.c - 1)"
            " || ' other animal(s) ignoring case/spacing' AS detail,"
            " NULL AS branch_id FROM animals a JOIN dup ON dup.chip ="
            " upper(replace(replace(trim(a.microchip), ' ', ''), '-', ''))"
            " WHERE :branch_id IS NULL ORDER BY a.id"
        ),
    ),
    CheckSpec(
        code="animal_duplicate_identity",
        severity="warning",
        entity="animal",
        description="Same owner, name, species and birth date registered twice",
        sql=(
            "WITH dup AS (SELECT owner_id, lower(trim(name)) AS n,"
            " lower(trim(species)) AS s, birth_date, COUNT(*) AS c FROM animals"
            " WHERE birth_date IS NOT NULL GROUP BY owner_id, n, s, birth_date"
            " HAVING c > 1)"
            " SELECT a.id AS entity_id,"
            " 'same owner, name, species and birth date as ' || (dup.c - 1)"
            " || ' other animal(s)' AS detail, NULL AS branch_id"
            " FROM animals a JOIN dup ON dup.owner_id = a.owner_id"
            " AND dup.n = lower(trim(a.name)) AND dup.s = lower(trim(a.species))"
            " AND dup.birth_date = a.birth_date"
            " WHERE :branch_id IS NULL ORDER BY a.id"
        ),
    ),
    CheckSpec(
        code="staff_duplicate_email_variant",
        severity="warning",
        entity="staff",
        description="Staff emails that collide once case is folded",
        branch_scoped=True,
        sql=(
            "WITH dup AS (SELECT lower(email) AS e, COUNT(*) AS c FROM staff"
            " GROUP BY e HAVING c > 1)"
            " SELECT s.id AS entity_id,"
            " 'email ' || s.email || ' matches ' || (dup.c - 1)"
            " || ' other staff member(s) ignoring case' AS detail,"
            " s.branch_id AS branch_id FROM staff s JOIN dup ON dup.e = lower(s.email)"
            " WHERE (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY s.id"
        ),
    ),
    CheckSpec(
        code="medicine_duplicate_name_unit",
        severity="warning",
        entity="medicine",
        description="Medicines with the same name and unit under different SKUs",
        sql=(
            "WITH dup AS (SELECT lower(trim(name)) AS n, lower(trim(unit)) AS u,"
            " COUNT(*) AS c FROM medicines GROUP BY n, u HAVING c > 1)"
            " SELECT m.id AS entity_id,"
            " 'name/unit ' || m.name || ' / ' || m.unit || ' also used by '"
            " || (dup.c - 1) || ' other SKU(s)' AS detail, NULL AS branch_id"
            " FROM medicines m JOIN dup ON dup.n = lower(trim(m.name))"
            " AND dup.u = lower(trim(m.unit))"
            " WHERE :branch_id IS NULL ORDER BY m.id"
        ),
    ),
    CheckSpec(
        code="insurer_duplicate_name_variant",
        severity="warning",
        entity="insurer",
        description="Insurer names that collide once case is folded",
        sql=(
            "WITH dup AS (SELECT lower(trim(name)) AS n, COUNT(*) AS c FROM insurers"
            " GROUP BY n HAVING c > 1)"
            " SELECT i.id AS entity_id,"
            " 'name ' || i.name || ' matches ' || (dup.c - 1)"
            " || ' other insurer(s) ignoring case' AS detail, NULL AS branch_id"
            " FROM insurers i JOIN dup ON dup.n = lower(trim(i.name))"
            " WHERE :branch_id IS NULL ORDER BY i.id"
        ),
    ),
    CheckSpec(
        code="owner_no_contact",
        severity="info",
        entity="owner",
        description="Owners with neither a phone number nor an address on file",
        sql=(
            "SELECT id AS entity_id, 'no phone or address; email only' AS detail,"
            " NULL AS branch_id FROM owners"
            " WHERE phone IS NULL AND address IS NULL AND :branch_id IS NULL ORDER BY id"
        ),
    ),
    CheckSpec(
        code="animal_incomplete_record",
        severity="info",
        entity="animal",
        description="Animals missing breed, weight, birth date or microchip",
        sql=(
            "SELECT id AS entity_id, 'missing:'"
            " || CASE WHEN breed IS NULL THEN ' breed' ELSE '' END"
            " || CASE WHEN weight_grams IS NULL THEN ' weight' ELSE '' END"
            " || CASE WHEN birth_date IS NULL THEN ' birth_date' ELSE '' END"
            " || CASE WHEN microchip IS NULL THEN ' microchip' ELSE '' END"
            " || CASE WHEN trim(species) = '' THEN ' species' ELSE '' END AS detail,"
            " NULL AS branch_id FROM animals"
            " WHERE (breed IS NULL OR weight_grams IS NULL OR birth_date IS NULL"
            " OR microchip IS NULL OR trim(species) = '') AND :branch_id IS NULL"
            " ORDER BY id"
        ),
    ),
    CheckSpec(
        code="staff_at_inactive_branch",
        severity="warning",
        entity="staff",
        description="Active staff whose home branch is inactive",
        branch_scoped=True,
        sql=(
            "SELECT s.id AS entity_id,"
            " 'home branch ' || br.code || ' is inactive' AS detail,"
            " s.branch_id AS branch_id FROM staff s"
            " JOIN branches br ON br.id = s.branch_id"
            " WHERE s.active = 1 AND br.status = 'inactive'"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY s.id"
        ),
    ),
    CheckSpec(
        code="room_at_inactive_branch",
        severity="warning",
        entity="room",
        description="Rooms belonging to an inactive branch",
        branch_scoped=True,
        sql=(
            "SELECT r.id AS entity_id,"
            " 'room at inactive branch ' || br.code AS detail,"
            " r.branch_id AS branch_id FROM rooms r"
            " JOIN branches br ON br.id = r.branch_id"
            " WHERE br.status = 'inactive'"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id) ORDER BY r.id"
        ),
    ),
    CheckSpec(
        code="kennel_at_inactive_branch",
        severity="warning",
        entity="kennel",
        description="Kennels belonging to an inactive branch",
        branch_scoped=True,
        sql=(
            "SELECT k.id AS entity_id,"
            " 'kennel at inactive branch ' || br.code AS detail,"
            " k.branch_id AS branch_id FROM kennels k"
            " JOIN branches br ON br.id = k.branch_id"
            " WHERE br.status = 'inactive'"
            " AND (:branch_id IS NULL OR k.branch_id = :branch_id) ORDER BY k.id"
        ),
    ),
)
