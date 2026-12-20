"""
Validation event SIM-VAL-S6-001 for the paper measurements (Part B), labelled validation evidence.

Creates in ONE transaction (rolled back unless --commit):
  - disaster_events: SIM-VAL-S6-001, inactive, source SIMULATION, raw_data.validation_id / purpose
  - comm_members: val-s6-commander (commander), val-s6-responder (responder, field app),
    val-s6-c01..c50 (responders, hub clients; incident channel)
  - app_users: one account per member, random passwords (argon2id). Passwords are never printed;
    with --commit they are written to ACCOUNTS_FILE (a local file outside the repository, deleted after the measurements).
  - agent_decisions: 1 synthetic risk_assessor row (labelled validation evidence)
  - recommendations: 60 risk_assessment recommendations (confidence 80 -> pending) for the
    approve / modify / reject latency test (20 each), filed through agents/approval_gate.create.
Dry run also tries one approve, one modify and one reject through the gate, then rolls back.
Set VANTA_REPO (source checkout) and VAL_ACCOUNTS_FILE, then: python <this> [--commit]
"""
import argparse, json, os, secrets, sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(os.environ.get("VANTA_REPO", "VANTA"), "Backend")
sys.path.insert(0, str(BACKEND))
from sqlalchemy import text  # noqa: E402
from db.connection import SessionLocal  # noqa: E402
from api.auth import hash_password  # noqa: E402
from agents import approval_gate  # noqa: E402
from agents.audit import log_decision  # noqa: E402
from models.agent_output import AgentName, AgentOutput, SourceRef, make_confidence_level  # noqa: E402

VAL_ID = "SIM-VAL-S6-001"
LABEL = "VALIDATION (Section 6 paper measurements)"
ACCOUNTS_FILE = Path(os.environ["VAL_ACCOUNTS_FILE"])
TABLES = ["disaster_events", "comm_members", "app_users", "agent_decisions", "recommendations", "recommendation_events",
          "communication_logs", "field_reports", "device_heartbeats"]


def counts(db):
    return {t: db.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in TABLES}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--commit", action="store_true"); a = ap.parse_args()
    db = SessionLocal()
    before = counts(db)
    if db.execute(text("SELECT 1 FROM disaster_events WHERE raw_data->>'validation_id' = :v"), {"v": VAL_ID}).first():
        raise SystemExit(f"refused: {VAL_ID} already exists")
    raw = {"validation_id": VAL_ID, "synthetic": True, "purpose": "validation evidence (Section 6 paper measurements)",
           "note": "Synthetic inactive validation event for hub load, offline outbox and approval-gate latency. Not a real event."}
    ev = db.execute(text("""INSERT INTO disaster_events (event_type, magnitude, location, start_time, last_updated, source, raw_data, is_active)
        VALUES ('earthquake', 6.0, ST_SetSRID(ST_MakePoint(85.35, 27.67), 4326), now(), now(), 'SIMULATION', CAST(:r AS jsonb), false)
        RETURNING event_id::text"""), {"r": json.dumps(raw)}).scalar()
    members = [("val-s6-commander", "commander"), ("val-s6-responder", "responder")] + \
              [(f"val-s6-c{i:02d}", "responder") for i in range(1, 51)]
    accounts = []
    for m, role in members:
        db.execute(text("""INSERT INTO comm_members (disaster_event_id, member_id, role, display_name, added_by)
                           VALUES (:e, :m, :r, :n, 'paper-measurements')"""),
                   {"e": ev, "m": m, "r": role, "n": f"VALIDATION S6 {m}"})
        pw = secrets.token_urlsafe(18)
        db.execute(text("""INSERT INTO app_users (username, display_name, password_hash, role, disaster_event_id, member_id)
                           VALUES (:u, :d, :h, :r, :e, :m)"""),
                   {"u": m, "d": f"VALIDATION S6 {m}", "h": hash_password(pw), "r": role, "e": ev, "m": m})
        accounts.append({"username": m, "password": pw, "role": role, "member": m})
    now = datetime.now(timezone.utc)
    out = AgentOutput(agent_name=AgentName.RISK_ASSESSOR, disaster_event_id=ev, confidence_score=80.0,
                      confidence_level=make_confidence_level(80.0),
                      confidence_definition="fixed value 80 for a synthetic validation recommendation (not a measurement)",
                      data_sources=[SourceRef(kind="table", name="disaster_events", record_count=1, ids=[ev], fetched_at=now,
                                              note=f"{VAL_ID}, synthetic validation event")],
                      reasoning=f"{LABEL}: synthetic agent decision that the 60 approval-latency recommendations point to",
                      output={"validation_id": VAL_ID, "validation_evidence": True}, requires_human_review=True, processing_time_ms=0)
    dec = log_decision(db, out, {"validation_id": VAL_ID}, None, commit=False)
    recs = []
    for i in range(60):
        r = approval_gate.create(db, "risk_assessment", dec, ev, 80.0,
                                 {"validation_evidence": True, "label": LABEL, "n": i + 1, "note": "synthetic proposal for latency test"})
        recs.append(r["recommendation_id"])
    if not a.commit:
        for rid, act in zip(recs[:3], ["approve", "modify", "reject"]):
            res = approval_gate.decide(db, rid, act, actor="val-s6-commander", role="commander", reason=f"{LABEL} dry run",
                                       changes={"note": "modified"} if act == "modify" else None, commit=False)
            print("dry-run gate", act, res["status"])
    after = counts(db)
    print("event", ev)
    print("rows added in this transaction:", {t: after[t] - before[t] for t in TABLES})
    if a.commit:
        db.commit()
        ACCOUNTS_FILE.write_text(json.dumps({"event_id": ev, "recommendations": recs, "accounts": accounts}), encoding="utf-8")
        print("COMMITTED; passwords written to the accounts file (not printed)")
    else:
        db.rollback()
        print("ROLLED BACK; check:", counts(db) == before)
    db.close()


if __name__ == "__main__":
    main()
