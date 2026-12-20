"""
B1: communication hub load on localhost. N WebSocket clients (2, 10, 25, 50) of SIM-VAL-S6-001 in the
incident channel (the event-wide room), each sends 20 messages (waits for its ack before the next),
then resends its first client_msg_id once (must come back 'duplicate' and not be delivered).
Latency = receiver's receipt time - sender's send time (same process, time.perf_counter), per (message, receiver).
All messages are committed to communication_logs (append-only), text starts with the validation label.
"""
import asyncio, csv, json, os, statistics, sys, time, uuid, datetime
from pathlib import Path
import requests, websockets
from sqlalchemy import text

sys.path.insert(0, os.path.join(os.environ.get("VANTA_REPO", "VANTA"), "Backend"))
from db.connection import SessionLocal  # noqa: E402

API = "http://127.0.0.1:8000"
ACC = json.loads(Path(os.environ["VAL_ACCOUNTS_FILE"]).read_text())
EV = ACC["event_id"]
PW = {a["username"]: a["password"] for a in ACC["accounts"]}
LABEL = "VALIDATION (Section 6 paper measurements) hub load"
OUT = Path(__file__).resolve().parents[1] / "data"
COOKIES = {}


def cookie(user):
    if user not in COOKIES:
        r = requests.post(f"{API}/api/v1/auth/login", json={"username": user, "password": PW[user]}, timeout=30)
        r.raise_for_status()
        COOKIES[user] = "; ".join(f"{k}={v}" for k, v in r.cookies.items())
    return COOKIES[user]


def pct(xs, p):
    xs = sorted(xs); k = (len(xs) - 1) * p / 100; f = int(k)
    return xs[f] if f + 1 >= len(xs) else xs[f] + (xs[f + 1] - xs[f]) * (k - f)


async def client(i, user, tag, sent, got, acks, start_evt, done_evt):
    ws = await websockets.connect(f"ws://127.0.0.1:8000/api/v1/ws/{EV}", additional_headers={"Cookie": cookie(user)}, max_queue=None)
    hello = json.loads(await ws.recv())
    assert hello["type"] == "hello", hello
    waiting = {}

    async def reader():
        try:
            async for raw in ws:
                t = time.perf_counter(); m = json.loads(raw)
                if m["type"] == "message":
                    got.append((i, m["message"]["client_msg_id"], t))
                elif m["type"] in ("ack", "error"):
                    acks.append(m)
                    f = waiting.pop(m.get("client_msg_id"), None)
                    if f and not f.done():
                        f.set_result(m)
        except websockets.ConnectionClosed:
            pass
    rt = asyncio.create_task(reader())
    await start_evt.wait()
    first = None
    for k in range(20):
        cid = str(uuid.uuid4()); first = first or cid
        f = asyncio.get_running_loop().create_future(); waiting[cid] = f
        sent[cid] = (i, time.perf_counter())
        await ws.send(json.dumps({"type": "send", "client_msg_id": cid, "channel_type": "incident",
                                  "text": f"{LABEL} {tag} client {i} msg {k + 1}"}))
        await asyncio.wait_for(f, 60)
    f = asyncio.get_running_loop().create_future(); waiting[first] = f      # resend once
    await ws.send(json.dumps({"type": "send", "client_msg_id": first, "channel_type": "incident",
                              "text": f"{LABEL} {tag} client {i} msg 1"}))
    dup = await asyncio.wait_for(f, 60)
    await done_evt.wait()
    await ws.close(); await rt
    return dup


async def one(n, rep):
    tag = f"n={n} rep={rep} {uuid.uuid4().hex[:6]}"
    sent, got, acks = {}, [], []
    start_evt, done_evt = asyncio.Event(), asyncio.Event()
    users = [f"val-s6-c{i:02d}" for i in range(1, n + 1)]
    tasks = [asyncio.create_task(client(i, u, tag, sent, got, acks, start_evt, done_evt)) for i, u in enumerate(users)]
    await asyncio.sleep(1.0 + n * 0.05)       # all connected and said hello
    t0 = time.perf_counter(); start_evt.set()
    while sum(1 for a in acks if a.get("status") == "duplicate") < n and time.perf_counter() - t0 < 600:
        await asyncio.sleep(0.05)
    wall = time.perf_counter() - t0
    await asyncio.sleep(2.0)                  # stragglers
    done_evt.set()
    dups = await asyncio.gather(*tasks)
    stored = [a for a in acks if a.get("status") == "stored"]
    lat = [(t - sent[c][1]) * 1000 for (_, c, t) in got if c in sent]
    pairs = [(r, c) for (r, c, _) in got]
    expected = len(stored) * (n - 1)
    db = SessionLocal()
    in_db = db.execute(text("SELECT count(*) FROM communication_logs WHERE disaster_event_id = :e AND message_text LIKE :p"),
                       {"e": EV, "p": f"{LABEL} {tag} %"}).scalar()
    db.rollback(); db.close()
    row = {"clients": n, "repeat": rep, "messages_sent": len(sent), "stored_acks": len(stored), "rows_in_db": in_db,
           "expected_deliveries": expected, "deliveries": len(pairs), "unique_deliveries": len(set(pairs)),
           "lost": expected - len(set(pairs)), "duplicate_deliveries": len(pairs) - len(set(pairs)),
           "resends": n, "resends_acked_duplicate": sum(1 for d in dups if d.get("status") == "duplicate"),
           "lat_p50_ms": round(pct(lat, 50), 2), "lat_p95_ms": round(pct(lat, 95), 2), "lat_p99_ms": round(pct(lat, 99), 2),
           "lat_max_ms": round(max(lat), 2), "wall_s": round(wall, 2),
           "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    row["resends_delivered"] = row["duplicate_deliveries"]   # a delivered resend would show as a repeated (receiver, id) pair
    print(row, flush=True)
    return row


async def main():
    rows = []
    for n in (2, 10, 25, 50):
        for u in [f"val-s6-c{i:02d}" for i in range(1, n + 1)]:
            cookie(u)
        for rep in range(1, 6):
            rows.append(await one(n, rep))
    with open(OUT / "hub_load.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)

asyncio.run(main())
