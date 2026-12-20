"""A7: decision graph on SIM-KTM-001, 1 warm-up + 5 timed runs, commit=False, transaction rolled back; commit refused."""
import csv, os, sys, time, datetime
from pathlib import Path
sys.path.insert(0, os.path.join(os.environ.get("VANTA_REPO", "VANTA"), "Backend"))
from sqlalchemy import text
from db.connection import SessionLocal
from agents.decision_graph import run_decision_pipeline

EID = "401b99c2-9aac-44cf-a832-ae4c1926a2f4"
TABLES = ["agent_decisions", "risk_assessments", "resource_allocations", "evacuation_plans", "recommendations"]
def counts():
    s = SessionLocal(); r = {t: s.execute(text(f"select count(*) from {t}")).scalar() for t in TABLES}; s.close(); return r
before = counts()
rows = []
for i in range(6):
    db = SessionLocal()
    db.commit = lambda: (_ for _ in ()).throw(RuntimeError("commit refused"))
    t0 = time.perf_counter()
    out = run_decision_pipeline(EID, db=db, commit=False)
    total = time.perf_counter() - t0
    db.rollback(); db.close()
    t = out["timings"]
    print(i, "warm-up" if i == 0 else "timed", t, round(total, 2), flush=True)
    if i:
        rows.append([i, datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), t.get("risk"), t.get("hazard_models"),
                     t.get("allocation"), t.get("evacuation"), t.get("gate"), round(total, 2)])
after = counts()
print("row counts unchanged:", before == after, before)
with open(Path(__file__).resolve().parents[1] / "data" / "node_timings.csv", "w", newline="") as f:
    c = csv.writer(f); c.writerow(["run", "utc", "risk_s", "hazard_models_s", "allocation_s", "evacuation_s", "gate_s", "total_wall_s"]); c.writerows(rows)
