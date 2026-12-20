"""
Diverse pilot: the Situation Analyzer's text prompt on many DIFFERENT real events, local model only, to see
whether the guardrail numbers of the 4-scenario pilot (guardrail_pilot.py) hold on other inputs.

  python scripts/pilot/diverse_pilot.py --limit 3       # dry run
  python scripts/pilot/diverse_pilot.py                 # 100 events
  options: --limit K (default 100)  --csv <path> (default scripts/pilot/diverse.csv)

Events: disaster_events rows from real feeds (USGS, GDACS, NASA_FIRMS), without scenario / replay / simulated
rows. Country = the population_zones row that contains the event point ('offshore / no zone' if none).
Selection, deterministic: per hazard type, round-robin over its countries (inside a country ordered by
md5(event_id)), then the two types interleaved, until --limit events. The database holds only two real hazard
types (earthquake, wildfire hotspots); flood / cyclone rows exist only as simulations, so they are not used.

One row per event, the same columns as results.csv (guardrail_pilot.FIELDS): scenario_id =
'hist:<type>:<country>:<first 8 of event id>', rep 1, backend local, agent sa, prompt 0.
The checks are recomputed on the raw reply exactly as in guardrail_pilot.py (its functions are reused).

Database: strictly read-only. Every event runs in a transaction set READ ONLY and rolled back; the session
refuses commit(); the Situation Analyzer's audit row (log_decision) is not written in this process.
Restart: events with an 'ok' row are skipped; 'error' rows are retried.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guardrail_pilot as gp  # noqa: E402  (sets sys.path, patches the agents for capture; changes no file)
from sqlalchemy import text  # noqa: E402

from config import settings  # noqa: E402
from db.connection import SessionLocal  # noqa: E402
from agents import situation_analyzer as sa  # noqa: E402

DEFAULT_CSV = gp.PILOT_DIR / "diverse.csv"
NO_ZONE = "offshore / no zone"

# the audit row would be an INSERT; in this read-only pilot nothing is logged
sa.log_decision = lambda *a, **k: "not-logged (diverse pilot)"

SELECT_EVENTS = text("""
    SELECT e.event_id::text AS event_id, e.event_type, e.source, e.magnitude, e.start_time,
           coalesce(z.city, :nozone) AS country, md5(e.event_id::text) AS h
    FROM disaster_events e
    LEFT JOIN LATERAL (SELECT city FROM population_zones z
                       WHERE ST_Contains(z.zone_boundary, e.location) LIMIT 1) z ON true
    WHERE e.source IN ('USGS', 'GDACS', 'NASA_FIRMS')
      AND NOT (coalesce(e.raw_data, '{}'::jsonb) ?| array['replay', 'scenario_id', 'simulated'])
""")


def read_only(db) -> None:
    db.rollback()
    db.execute(text("SET TRANSACTION READ ONLY"))


def select_events(db, limit: int) -> list[dict]:
    """Round-robin over countries per hazard type, the types interleaved (see the module docstring)."""
    read_only(db)
    rows = [dict(r) for r in db.execute(SELECT_EVENTS, {"nozone": NO_ZONE}).mappings()]
    db.rollback()
    per_type: dict[str, list[dict]] = {}
    for t in sorted({r["event_type"] for r in rows}):
        groups: dict[str, list[dict]] = {}
        for r in sorted((r for r in rows if r["event_type"] == t), key=lambda r: r["h"]):
            groups.setdefault(r["country"], []).append(r)
        order, depth = [], max(len(g) for g in groups.values())
        for i in range(depth):
            order += [groups[c][i] for c in sorted(groups) if i < len(groups[c])]
        per_type[t] = order
    out, i = [], 0
    while len(out) < limit and any(i < len(v) for v in per_type.values()):
        out += [v[i] for v in per_type.values() if i < len(v)]
        i += 1
    return out[:limit]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--csv", default=str(DEFAULT_CSV))
    a = ap.parse_args()
    csv_path = Path(a.csv)
    done = gp.done_keys(csv_path)
    commit_id = gp.git_commit()
    model = settings.local_llm_model
    db = SessionLocal()
    db.commit = gp.no_commit
    written, errors = 0, 0
    try:
        events = select_events(db, a.limit)
        gp.log(f"start: {len(events)} events, model local {model}, csv={csv_path}, already ok={len(done)}")
        for ev in events:
            sid = f"hist:{ev['event_type']}:{ev['country']}:{ev['event_id'][:8]}"
            if f"{sid}|1|local|sa0" in done:
                continue
            read_only(db)
            try:
                row = gp.one_call(db, {"scenario_id": sid}, ev["event_id"], 1, "local", model, "sa", 0, "", commit_id)
            finally:
                db.rollback()
            gp.append_row(csv_path, row)
            written += 1
            errors = errors + 1 if row["status"] == "error" else 0
            gp.log(f"{row['run_key']} {row['status']} {row['wall_s']} s accepted={row['text_accepted']} "
                   f"unsupported={row['n_unsupported']}" + (f" error={row['error'][:120]}" if row["error"] else ""))
            if errors >= gp.MAX_CONSECUTIVE_ERRORS:
                gp.log(f"STOP: {gp.MAX_CONSECUTIVE_ERRORS} errors in a row; check Ollama / the database, then rerun")
                return 2
    finally:
        db.rollback()
        db.close()
    gp.log(f"end: {written} rows written this run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
