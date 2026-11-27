"""Generate a realistic 30-day personal health journal dataset into Relate."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from caregraph.db import SAMPLE_DB_PATH, ensure_indexes, log_episode, open_db, run_query
from caregraph.parser import parse_journal_entry

SAMPLE_NOTES: list[tuple[int, int, int, str]] = [
    # (sleep_h_x10, fatigue, condition, note)
    (75, 3, 8, "Slept 7.5h, condition 8/10, morning stretching, feeling steady."),
    (70, 4, 7, "Slept 7.0h, mild neck pain 3/10 after desk work, magnesium before bed."),
    (50, 7, 5, "Slept 5.0h, overwork and 2 coffees, dry eyes 6/10, fatigue 7/10."),
    (45, 8, 4, "Slept 4.5h, loud tinnitus 8/10 and neck pain 7/10, took ibuprofen."),
    (60, 7, 5, "Slept 6.0h, indigestion 6/10 after ibuprofen on skipped meal, warm compress."),
    (80, 3, 8, "Slept 8.0h, rest day, tinnitus 3/10, condition 8/10."),
    (75, 4, 7, "Slept 7.5h, light physical therapy, shoulder pain 3/10, omega-3."),
    (55, 7, 5, "Slept 5.5h, rain and low pressure, headache 7/10 and dizziness 5/10."),
    (50, 8, 4, "Slept 5.0h, late screen time and coffee, tinnitus 8/10, brain fog 7/10."),
    (65, 6, 6, "Slept 6.5h, took magnesium and vitamin b12, tinnitus 5/10, fatigue 6/10."),
    (75, 4, 8, "Slept 7.5h, condition 8/10, stretching, mild neck pain 2/10."),
    (70, 4, 7, "Slept 7.0h, steady day, coffee in morning only, condition 7/10."),
    (45, 8, 4, "Slept 4.5h, overwork deadline, coffee x3, neck pain 8/10, fatigue 8/10."),
    (50, 8, 4, "Slept 5.0h, tinnitus 9/10 and headache 7/10, took ibuprofen and rest."),
    (65, 6, 6, "Slept 6.5h, indigestion 5/10, ent clinic visit for tinnitus checkup."),
    (80, 3, 8, "Slept 8.0h, magnesium and rest, tinnitus 3/10, condition 8/10."),
    (75, 4, 7, "Slept 7.5h, physical therapy, lower back pain 4/10."),
    (60, 6, 6, "Slept 6.0h, alcohol at dinner, poor sleep, fatigue 6/10, dry eyes 5/10."),
    (50, 7, 5, "Slept 5.0h, rain and low pressure, tinnitus 7/10, neck pain 7/10."),
    (55, 7, 5, "Slept 5.5h, high stress and coffee, brain fog 7/10, headache 6/10."),
    (75, 4, 7, "Slept 7.5h, warm compress and stretching, neck pain 3/10."),
    (80, 3, 8, "Slept 8.0h, condition 8/10, magnesium and omega-3."),
    (65, 5, 7, "Slept 6.5h, mild tinnitus 4/10, vitamin b12."),
    (45, 9, 3, "Slept 4.5h, overwork + late screen time + coffee, fatigue 9/10."),
    (50, 8, 4, "Slept 5.0h, loud tinnitus 8/10, dizziness 6/10, took ibuprofen."),
    (60, 6, 5, "Slept 6.0h, indigestion 6/10, skipped meal, took acetaminophen instead."),
    (75, 4, 7, "Slept 7.5h, rest and physical therapy, tinnitus 4/10, shoulder pain 3/10."),
    (80, 3, 8, "Slept 8.0h, condition 8/10, magnesium, #good_morning."),
    (70, 4, 7, "Slept 7.0h, mild dry eyes 4/10 after screen work, stretching."),
    (75, 3, 8, "Slept 7.5h, condition 8/10, stable tinnitus 3/10, ready for clinic review."),
]


def seed_database(db_path: str | Path | None = None, reset: bool = True) -> Path:
    """Populate the Relate .rl file (defaults to committed sample DB) with 30-day episodes."""
    target = Path(db_path) if db_path is not None else SAMPLE_DB_PATH
    if reset and target.exists():
        target.unlink()

    start_date = date(2026, 10, 29)
    with open_db(target) as conn:
        ensure_indexes(conn)
        for idx, (sleep_x10, fat, cond, note) in enumerate(SAMPLE_NOTES):
            day_str = (start_date + timedelta(days=idx)).isoformat()
            parsed = parse_journal_entry(note)
            log_episode(
                conn,
                date=day_str,
                raw_note=note,
                sleep_hours=sleep_x10 / 10.0,
                fatigue=fat,
                condition=cond,
                symptoms=parsed["symptoms"],
                triggers=parsed["triggers"],
                care_items=parsed["care_items"],
                states=parsed["states"],
                tags=parsed["tags"],
            )

        # Medical knowledge / interaction edges
        cautions = [
            ("Care", "Ibuprofen (NSAID)", "Indigestion", "NSAIDs can irritate gastric mucosa, especially on an empty stomach."),
            ("Care", "Ibuprofen (NSAID)", "Tinnitus", "High or frequent NSAID doses can occasionally aggravate tinnitus."),
            ("Trigger", "Caffeine", "Tinnitus", "Excessive caffeine may heighten auditory sensitivity and disrupt sleep."),
        ]
        for label, item_name, sym_name, reason in cautions:
            run_query(
                conn,
                f"""
                MERGE (c:{label} {{name: $item_name}})
                MERGE (s:Symptom {{name: $sym_name}})
                MERGE (c)-[r:CAUTION_WITH]->(s)
                SET r.reason = $reason
                """,
                {"item_name": item_name, "sym_name": sym_name, "reason": reason},
            )

        # Support program reference edges (KR + US examples)
        supports = [
            ("Tinnitus", "KR National Health Insurance ENT / Hearing Aid Support", "KR", "Covers diagnostic audiometry and severe hearing-loss device subsidies."),
            ("Neck & Shoulder Pain", "Hospital Charity Care / Patient Assistance (US)", "US", "Income-based hospital bill reduction and medication copay assistance."),
            ("Lower Back Pain", "KR Catastrophic Medical Expense Support (재난적의료비)", "KR", "Supports high out-of-pocket inpatient/outpatient chronic care costs."),
        ]
        for sym_name, prog_name, region, summary in supports:
            run_query(
                conn,
                """
                MERGE (s:Symptom {name: $sym_name})
                MERGE (p:SupportProgram {name: $prog_name})
                SET p.region = $region, p.summary = $summary
                MERGE (s)-[:ELIGIBLE_INFO]->(p)
                """,
                {"sym_name": sym_name, "prog_name": prog_name, "region": region, "summary": summary},
            )

        # Return resolved path
        from caregraph.db import get_db_path
        return get_db_path(target)


if __name__ == "__main__":
    out = seed_database(reset=True)
    print(f"Seeded Relate graph at: {out}")
