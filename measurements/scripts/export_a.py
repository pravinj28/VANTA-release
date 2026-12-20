"""Part A read-only exports of the latest committed SIM-KTM-001 run (READ ONLY transaction)."""
import csv, json, os, sys
from pathlib import Path
sys.path.insert(0, os.path.join(os.environ.get("VANTA_REPO", "VANTA"), "Backend"))
from sqlalchemy import text
from db.connection import SessionLocal

OUT = Path(__file__).resolve().parents[1] / "data"
EID = "401b99c2-9aac-44cf-a832-ae4c1926a2f4"
db = SessionLocal()
db.execute(text("SET TRANSACTION READ ONLY"))
q = lambda s, **p: db.execute(text(s), p).all()

def w(name, header, rows):
    with open(OUT / name, "w", newline="", encoding="utf-8") as f:
        c = csv.writer(f); c.writerow(header); c.writerows(rows)
    print(name, len(rows), "rows")

RISK = q("select decision_id, created_at from agent_decisions where agent_name='risk_assessor' and decision_id in "
         "(select distinct decision_id from risk_assessments where disaster_event_id=:e) order by created_at desc limit 1", e=EID)[0]
print("risk decision", RISK)
rows = []
for cf, lvl, sc, conf, lat, lon in q("select contributing_factors, risk_level, risk_score, confidence_score, "
        "ST_Y(ST_Centroid(assessment_area)), ST_X(ST_Centroid(assessment_area)) from risk_assessments where decision_id=:d", d=RISK[0]):
    i = cf.get("infrastructure", {}); c = cf.get("components", {})
    rows.append([cf["cell_id"], round(lat, 5), round(lon, 5), sc, lvl, cf.get("population"), i.get("total"), i.get("damaged"),
                 i.get("destroyed"), i.get("partially_operational"), len(cf.get("field_reports", [])), cf.get("hazard"),
                 c.get("exposure"), c.get("damage"), c.get("reports"), c.get("weather"), cf.get("dist_km"), conf])
rows.sort(key=lambda r: -r[3])
w("risk_cells.csv", ["cell_id", "lat", "lon", "score", "level", "people", "infra_total", "infra_damaged", "infra_destroyed",
   "infra_partially_operational", "field_reports", "hazard", "c_exposure", "c_damage", "c_reports", "c_weather", "dist_km", "confidence"], rows)

w("infra_status.csv", ["infrastructure_type", "operational_status", "count"],
  [list(r) for r in q("select i.infrastructure_type, i.operational_status, count(*) from infrastructure i, disaster_events e "
     "where e.event_id=:e and ST_DWithin(i.location::geography, e.location::geography, 50000) group by 1,2 order by 1,2", e=EID)])

AD = q("select decision_id from resource_allocations where disaster_event_id=:e order by recommended_at desc limit 1", e=EID)[0][0]
rec = {r[0]["resource_type"]: r for r in q("select proposal, status, confidence_score from recommendations where decision_id=:d", d=AD)}
rows = []
for d, conf in q("select details, confidence_score from resource_allocations where decision_id=:d", d=AD):
    p, st, rc = rec.get(d["resource_type"], ({}, None, None))
    rows.append([d["resource_type"], d.get("unit"), d.get("destination"), d.get("quantity"), p.get("need"), p.get("stock"),
                 p.get("unallocated"), p.get("need_coverage"), d.get("eta_min"), d.get("route_km"), d.get("reachable"),
                 d.get("cell_risk_score"), conf, st, rc])
rows.sort(key=lambda r: (r[0], r[2]))
w("allocations.csv", ["resource_type", "unit", "destination", "delivered_quantity", "type_need", "type_stock", "type_unallocated",
   "type_need_coverage", "eta_min", "route_km", "reachable", "cell_risk_score", "row_confidence", "recommendation_status",
   "recommendation_confidence"], rows)
print("allocation decision", AD)

ED = q("select decision_id from evacuation_plans where disaster_event_id=:e order by generated_at desc limit 1", e=EID)[0][0]
rs = {r[0]["cell_id"]: r for r in q("select proposal, status from recommendations where decision_id=:d", d=ED)}
rows = []
for d, pop, dur, conf in q("select details, estimated_population, estimated_duration_hours, confidence_score from evacuation_plans where decision_id=:d", d=ED):
    p, st = rs.get(d["cell_id"], ({}, None))
    rows.append([d["cell_id"], d.get("risk_score"), pop, d.get("assigned_total"), d.get("unsheltered_verified_only", d.get("unsheltered")), d.get("unsheltered"), d.get("shelter_coverage"),
                 p.get("coverage_incl_candidates"), sum(c.get("assigned", 0) for c in d.get("candidate_shelters", [])),
                 d["primary"]["minutes"], d["primary"]["km"], (d.get("alternative") or {}).get("minutes"),
                 (d.get("alternative") or {}).get("overlap_share"), dur, conf, st])
rows.sort(key=lambda r: -r[2])
w("evacuation_plans.csv", ["zone_cell_id", "risk_score", "people", "verified_shelter_places_assigned", "unsheltered_verified_only", "unsheltered_after_candidate_places",
   "verified_shelter_coverage", "coverage_incl_candidates", "candidate_places_assigned", "primary_min", "primary_km",
   "alternative_min", "alternative_overlap", "duration_h", "confidence", "recommendation_status"], rows)
print("evacuation decision", ED)

s = q("select output_data->'sensitivity' from agent_decisions where decision_id=:d", d=RISK[0])[0][0]
rows = [["weight", v["weight"], v["change"], v["cells_changing_level"], v["spearman"], v["max_abs_score_change"]] for v in s["weights"]]
rows += [["threshold", "all levels", f"{v['shift']:+d} points", v["cells_changing_level"], "", ""] for v in s["thresholds"]]
w("sensitivity.csv", ["variant_kind", "item", "change", "cells_changing_level", "spearman_rho", "max_abs_score_change"], rows)

feats = [{"type": "Feature", "geometry": json.loads(g), "properties": {"way_id": i, "state": st, "cost_factor": cf,
          "is_bridge": b, "reason": r, "synthetic": sy}}
         for i, st, cf, b, r, sy, g in q("select d.way_id, d.status, d.cost_factor, w.is_bridge, d.reason, d.synthetic, ST_AsGeoJSON(w.geom, 6) "
             "from routing.edge_damage d join routing.ways w on w.id=d.way_id where d.scenario_id='SIM-KTM-001' order by d.way_id")]
(OUT / "damaged_roads.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": feats}), encoding="utf-8")
print("damaged_roads.geojson", len(feats), "features")

key = json.loads(Path(os.path.join(os.environ.get("VANTA_REPO", "VANTA"), "Backend"), "tests", "section2", "retrieval32_key.json").read_text(encoding="utf-8"))
judg = {}
for line in Path(os.path.join(os.environ.get("VANTA_REPO", "VANTA"), "Backend"), "tests", "section2", "retrieval32_judgments.txt").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if line and not line.startswith("#") and ":" in line:
        h, m = line.split(":", 1); qn, lab = h.split(); judg.setdefault(qn.lstrip("Q"), {})[lab] = m.strip().lower().startswith("y")
rows = []
for n in sorted((k for k in key if k[0] != "_"), key=int):
    for m in ("vector", "hybrid", "hybrid_rerank"):
        rel = [judg[n][lab] for lab in key[n][m]]
        rows.append([int(n), key[n]["query"][:80], key[n]["doc_type"], m, sum(rel) / 5, next((i + 1 for i, r in enumerate(rel) if r), ""),
                     key["_latency_s"][m]["mean"]])
w("retrieval32.csv", ["query_no", "query", "type", "method", "p_at_5", "first_relevant_rank", "method_mean_latency_s"], rows)
db.rollback()
