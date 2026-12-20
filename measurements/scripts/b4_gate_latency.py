"""B4: latency of POST /api/v1/dash/recommendations/{id}/decide (approve / modify / reject, n=20 each) as the
validation commander of SIM-VAL-S6-001, on the 60 synthetic recommendations of setup_val_s6.py. Order interleaved."""
import csv, json, os, statistics, time, datetime
from pathlib import Path
import requests
ACC = json.loads(Path(os.environ["VAL_ACCOUNTS_FILE"]).read_text())
PW = {a["username"]: a["password"] for a in ACC["accounts"]}
s = requests.Session()
s.post("http://127.0.0.1:8000/api/v1/auth/login", json={"username": "val-s6-commander", "password": PW["val-s6-commander"]}).raise_for_status()
s.get("http://127.0.0.1:8000/api/v1/auth/me").raise_for_status()  # warm
rows = []
acts = ["approve", "modify", "reject"]
for i, rid in enumerate(ACC["recommendations"]):
    act = acts[i % 3]
    body = {"action": act, "reason": "VALIDATION (Section 6 paper measurements) approval latency"}
    if act == "modify":
        body["changes"] = {"note": "modified by the validation commander"}
    t0 = time.perf_counter(); r = s.post(f"http://127.0.0.1:8000/api/v1/dash/recommendations/{rid}/decide", json=body); ms = (time.perf_counter() - t0) * 1000
    rows.append([i + 1, act, rid, r.status_code, r.json().get("status"), round(ms, 2)])
OUT = Path(__file__).resolve().parents[1] / "data" / "approval_latency.csv"
with open(OUT, "w", newline="") as f:
    w = csv.writer(f); w.writerow(["n", "action", "recommendation_id", "http_status", "new_status", "latency_ms"]); w.writerows(rows)
    w.writerow([])
    for a in acts:
        xs = sorted(x[5] for x in rows if x[1] == a)
        w.writerow([f"summary {a}", f"n={len(xs)}", f"median {statistics.median(xs):.2f}", f"p95 {xs[int(0.95*(len(xs)-1))]:.2f}", f"min {xs[0]:.2f}", f"max {xs[-1]:.2f}"])
        print(a, len(xs), "ok", sum(1 for x in rows if x[1] == a and x[3] == 200), "median", round(statistics.median(xs), 1), "min", xs[0], "max", xs[-1])
