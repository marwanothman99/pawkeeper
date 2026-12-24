"""The per-animal breeding summary, aggregated in SQL.

One summary serves either parent: for a female, her heat cycles,
matings, litters whelped; for a male, the matings he sired and the
litters those matings produced (a litter with no mating named
credits no sire). Pregnancy rate is over matings that were actually
checked - distinct matings with at least one check, and of those
the ones a check found pregnant - so unchecked matings neither
flatter nor sink the rate, and with none checked the rate is null,
not zero. Survival is born alive over total born across the
animal's litters, null until a litter exists; average litter size
likewise. Every count is a subquery over the record tables, never
a Python tally of loaded rows.
"""

from __future__ import annotations

from pawkeeper.common import fetch_result
from pawkeeper.registry import get_animal
from pawkeeper.results_breeding import BreedingSummary, summary_from_row
from pawkeeper.store import Store

_SUMMARY_SQL = (
    "SELECT a.id AS animal_id, a.name AS animal_name, a.species, a.sex,"
    " (SELECT COUNT(*) FROM heat_cycles h WHERE h.animal_id = a.id)"
    "  AS heat_cycles,"
    " (SELECT COUNT(*) FROM matings m"
    "   WHERE m.female_id = a.id OR m.male_id = a.id) AS matings,"
    " (SELECT COUNT(DISTINCT p.mating_id) FROM pregnancy_checks p"
    "   JOIN matings m ON m.id = p.mating_id"
    "   WHERE m.female_id = a.id OR m.male_id = a.id) AS matings_checked,"
    " (SELECT COUNT(DISTINCT p.mating_id) FROM pregnancy_checks p"
    "   JOIN matings m ON m.id = p.mating_id"
    "   WHERE (m.female_id = a.id OR m.male_id = a.id)"
    "   AND p.result = 'pregnant') AS matings_pregnant,"
    " CASE WHEN (SELECT COUNT(DISTINCT p.mating_id)"
    "    FROM pregnancy_checks p JOIN matings m ON m.id = p.mating_id"
    "    WHERE m.female_id = a.id OR m.male_id = a.id) = 0 THEN NULL"
    "  ELSE ROUND(100.0 * (SELECT COUNT(DISTINCT p.mating_id)"
    "    FROM pregnancy_checks p JOIN matings m ON m.id = p.mating_id"
    "    WHERE (m.female_id = a.id OR m.male_id = a.id)"
    "    AND p.result = 'pregnant')"
    "   / (SELECT COUNT(DISTINCT p.mating_id)"
    "    FROM pregnancy_checks p JOIN matings m ON m.id = p.mating_id"
    "    WHERE m.female_id = a.id OR m.male_id = a.id), 2)"
    "  END AS pregnancy_rate_percent,"
    " (SELECT COUNT(*) FROM litters l"
    "   LEFT JOIN matings m ON m.id = l.mating_id"
    "   WHERE l.mother_id = a.id OR m.male_id = a.id) AS litters,"
    " COALESCE((SELECT SUM(l.total_born) FROM litters l"
    "   LEFT JOIN matings m ON m.id = l.mating_id"
    "   WHERE l.mother_id = a.id OR m.male_id = a.id), 0) AS total_born,"
    " COALESCE((SELECT SUM(l.born_alive) FROM litters l"
    "   LEFT JOIN matings m ON m.id = l.mating_id"
    "   WHERE l.mother_id = a.id OR m.male_id = a.id), 0) AS born_alive,"
    " COALESCE((SELECT SUM(l.stillborn) FROM litters l"
    "   LEFT JOIN matings m ON m.id = l.mating_id"
    "   WHERE l.mother_id = a.id OR m.male_id = a.id), 0) AS stillborn,"
    " (SELECT COUNT(*) FROM neonates n JOIN litters l ON l.id = n.litter_id"
    "   LEFT JOIN matings m ON m.id = l.mating_id"
    "   WHERE l.mother_id = a.id OR m.male_id = a.id) AS neonates_recorded,"
    " (SELECT ROUND(AVG(l.total_born), 2) FROM litters l"
    "   LEFT JOIN matings m ON m.id = l.mating_id"
    "   WHERE l.mother_id = a.id OR m.male_id = a.id) AS average_litter_size,"
    " CASE WHEN COALESCE((SELECT SUM(l.total_born) FROM litters l"
    "    LEFT JOIN matings m ON m.id = l.mating_id"
    "    WHERE l.mother_id = a.id OR m.male_id = a.id), 0) = 0 THEN NULL"
    "  ELSE ROUND(100.0 * (SELECT SUM(l.born_alive) FROM litters l"
    "    LEFT JOIN matings m ON m.id = l.mating_id"
    "    WHERE l.mother_id = a.id OR m.male_id = a.id)"
    "   / (SELECT SUM(l.total_born) FROM litters l"
    "    LEFT JOIN matings m ON m.id = l.mating_id"
    "    WHERE l.mother_id = a.id OR m.male_id = a.id), 2)"
    "  END AS survival_percent"
    " FROM animals a WHERE a.id = ?"
)


def breeding_summary(store: Store, *, animal_id: int) -> BreedingSummary:
    """Cycles, matings, pregnancy rate and litter survival for one animal."""
    get_animal(store, animal_id)
    return fetch_result(
        store,
        _SUMMARY_SQL,
        (animal_id,),
        missing=f"animal {animal_id} does not exist",
        convert=summary_from_row,
    )
