"""
Guardrail pilot: how often does RAW LLM output carry numbers or quotes that the database facts or the
cited chunk do not support, and how often does the guardrail reject the text?

  python scripts/pilot/guardrail_pilot.py --n 30                      # all 4 scenarios, both models
  python scripts/pilot/guardrail_pilot.py --n 2 --scenarios ktm_m72   # dry run
  options: --models local,cloud[,cloud2]  --groq-sleep 20  --csv <path>
           --cloud-n K            repetitions for the cloud models (default = --n); local keeps --n
           --cloud-model2 NAME    a second Groq model, run as 'cloud2' when --models lists cloud2;
                                  its rows have backend 'cloud', the model NAME and run_key part 'cloud:NAME'

What one row is: ONE LLM call = (scenario, repetition, model, prompt). Per scenario and repetition there are
5 prompts per model, the ones the live analysis uses (api/analysis_jobs.py): the Situation Analyzer text, and
the 4 standard questions of the hazard type through the Response Assistant. The live analysis answers the
4 questions WITHOUT the model (use_llm=False, defect 23); here they are asked WITH the model, to measure it.

For every call the row holds the raw reply the agent checked, the numbers / number words in it that are not
in the facts (recomputed with the agent's own functions on the raw reply, so every problem is counted, not
only the first one the agent stopped at), the quotes proposed / verified / dropped (Response Assistant only;
the Situation Analyzer does not quote), the agent's text_source and text_accepted, and the times.

The decision pipeline (risk map, allocation, evacuation) is NOT run: the LLM prompts do not read its output,
except the Response Assistant's general path, which none of the 4 standard questions takes.

Database: every scenario run happens in ONE session that is always rolled back, and that session refuses
commit(). The constructed scenario events (Kerala replay; Türkiye USGS replay if not stored yet) exist only
inside that transaction. Nothing is written to the database.

Restart: rows are appended and flushed one by one; a key with status 'ok' is skipped on the next start. A row
with status 'error' (e.g. Ollama not answering) is retried on the next start. Analyse the last 'ok' row per key.

Groq: at least --groq-sleep seconds between the starts of two cloud calls. A 429 is not retried by the agents'
own backoff here: a per-minute limit waits (retry-after, else 65 s) up to 4 times; a daily limit ('per day' in
the error) or 4 failed waits stops the CLOUD calls of this process cleanly (no row written for that call); the
local calls go on. Run the same command the next day to fill in the cloud rows.
"""
from __future__ import annotations

import argparse
import csv
import functools
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")          # embedding model from the local cache, no hub requests
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from config import settings  # noqa: E402
from db.connection import SessionLocal  # noqa: E402
from agents import llm_router  # noqa: E402
from agents import llm_utils  # noqa: E402
from agents import response_assistant as ra  # noqa: E402
from agents import situation_analyzer as sa  # noqa: E402
from agents.llm_utils import (allowed_numbers, is_rate_limit, loads_llm_json, source_pages,  # noqa: E402
                              strip_exempt_citations, unsupported_numbers, unsupported_word_numbers)
from api.analysis_jobs import QUESTIONS  # noqa: E402
import run_scenario as rs  # noqa: E402

PILOT_DIR = Path(__file__).resolve().parent
DEFAULT_CSV = PILOT_DIR / "results.csv"
SCENARIOS = ["ktm_m72", "tur_2023_m78", "ind_kerala_2018_flood", "tur_sim_m65_kmaras"]
FIELDS = ["run_key", "status", "scenario_id", "rep", "backend", "model", "agent", "prompt_no", "question",
          "event_id", "started_utc", "wall_s", "groq_wait_s", "llm_s", "attempts", "finish_reason", "total_tokens", "parse_ok",
          "raw_text", "unsupported_numbers", "unsupported_number_words", "n_unsupported",
          "quotes_proposed", "quotes_verified", "quotes_dropped", "dropped_quotes",
          "text_source", "text_accepted", "guardrail_rejected_numbers", "error", "git_commit"]
PER_MINUTE_WAITS = 4
MAX_CONSECUTIVE_ERRORS = 5


class CloudStop(Exception):
    """Groq rate limit that this process does not wait out (daily cap, or per-minute after the waits)."""


def log(msg: str) -> None:
    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


# ------------------------------------------------------------------ LLM call wrapper (no file is changed)

_state = {"exc": None, "last_cloud_start": 0.0, "groq_sleep": 20.0, "waited": 0.0}


def _retry_after(exc: Exception) -> float:
    try:
        return float(getattr(exc, "response", None).headers.get("retry-after"))
    except Exception:  # noqa: BLE001 - header missing or not a number
        return 65.0


def pilot_chat(create, sleep=time.sleep, **kwargs):
    """Replaces chat_with_retry inside the two agents for this process only: pacing between cloud calls,
    our own 429 handling, and the exception is kept for the loop (the agents swallow it into a template)."""
    is_cloud = getattr(getattr(create, "__self__", None), "backend", None) == "cloud"   # create = route.create
    for wait_no in range(PER_MINUTE_WAITS + 1):
        if is_cloud:
            gap = _state["groq_sleep"] - (time.time() - _state["last_cloud_start"])
            if gap > 0:
                time.sleep(gap)
                _state["waited"] += gap
            _state["last_cloud_start"] = time.time()
        try:
            return create(**kwargs)
        except Exception as exc:  # noqa: BLE001 - re-raised, the agent turns it into its fallback text
            if is_rate_limit(exc):
                if "per day" in str(exc).lower() or wait_no == PER_MINUTE_WAITS:
                    _state["exc"] = CloudStop(f"{type(exc).__name__}: {str(exc)[:300]}")
                    raise
                w = _retry_after(exc)
                log(f"  429 per-minute limit, wait {w:.0f} s ({wait_no + 1}/{PER_MINUTE_WAITS})")
                time.sleep(w)
                _state["waited"] += w
                continue
            _state["exc"] = exc
            raise


sa.chat_with_retry = pilot_chat
ra.chat_with_retry = pilot_chat
rs.usgs_event = functools.lru_cache(maxsize=None)(rs.usgs_event)   # one USGS fetch per process

# capture what the agents checked: the facts and passages handed to their text check
_captured: dict = {}
_orig_sa_write, _orig_ra_write = sa.write_text, ra.write_answer


def _sa_write(facts, nums, chunks):
    _captured.update(facts=facts, chunks=chunks)
    return _orig_sa_write(facts, nums, chunks)


def _ra_write(prompt, facts, chunks, use_llm, has_data=False):
    _captured.update(facts=facts, chunks=chunks)
    return _orig_ra_write(prompt, facts, chunks, use_llm, has_data)


sa.write_text = _sa_write
ra.write_answer = _ra_write


# ------------------------------------------------------------------ recomputing the checks on the raw reply

def number_problems(text_: str, facts: str, chunks: list[dict], quotes: list[str]) -> tuple[list, list]:
    titles = [c.get("title") or "" for c in chunks]
    checked = strip_exempt_citations(text_, len(chunks), source_pages(titles), titles)
    return (unsupported_numbers(checked, facts, quotes),
            unsupported_word_numbers(checked, allowed_numbers(facts, quotes)))


def analyse_sa(raw: str | None, facts: str, chunks: list[dict]) -> dict:
    out = loads_llm_json(raw) if raw else None
    if not out:
        return {"parse_ok": 0, "nums": [], "words": [], "q": (0, 0, 0, [])}
    summary = str(out.get("assessment_summary", "")).strip()
    prios = [str(p).strip() for p in out.get("immediate_priorities", []) if str(p).strip()][:3]
    nums, words = number_problems(summary + " " + " ".join(prios), facts, chunks, [])
    return {"parse_ok": 1, "nums": nums, "words": words, "q": (0, 0, 0, [])}


def analyse_ra(raw: str | None, facts: str, chunks: list[dict]) -> dict:
    parsed = ra.parse_model_json(raw) if raw else None
    if parsed is None:
        return {"parse_ok": 0, "nums": [], "words": [], "q": (0, 0, 0, [])}
    guidance = parsed.get("guidance", [])
    verified, dropped = ra.verify_quotes(guidance, chunks)
    kept = {(v["n"], v["quote"]) for v in verified}
    dropped_list = []
    for g in guidance if isinstance(guidance, list) else []:
        try:
            key = (int(g.get("source")), str(g.get("quote", "")).strip())
        except (AttributeError, TypeError, ValueError):
            dropped_list.append({"source": None, "quote": str(g)[:300]})
            continue
        if key not in kept:
            dropped_list.append({"source": key[0], "quote": key[1][:300]})
    situation = str(parsed.get("answer", "")).strip()
    nums, words = number_problems(situation, facts, chunks, [v["quote"] for v in verified])
    proposed = len(verified) + dropped
    return {"parse_ok": 1, "nums": nums, "words": words, "q": (proposed, len(verified), dropped, dropped_list)}


# ------------------------------------------------------------------ CSV

def done_keys(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open(newline="", encoding="utf-8") as f:
        return {r["run_key"] for r in csv.DictReader(f) if r.get("status") == "ok"}


def append_row(path: Path, row: dict) -> None:
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)
        f.flush()
        os.fsync(f.fileno())


def git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=BACKEND, capture_output=True,
                              text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


# ------------------------------------------------------------------ one call

def no_commit() -> None:
    raise RuntimeError("guardrail pilot: this session never commits")


def one_call(db, scen: dict, event_id: str, rep: int, backend: str, model: str, agent: str, prompt_no: int,
             question: str, commit_id: str, label: str | None = None) -> dict | None:
    """Run one agent call; returns the CSV row, or None after a cloud rate-limit stop (CloudStop raised)."""
    _captured.clear()
    _state["exc"] = None
    _state["waited"] = 0.0
    started = datetime.now(timezone.utc)
    t0 = time.perf_counter()
    route, text_source, accepted = None, "", ""
    try:
        with llm_router.force(backend, model):
            if agent == "sa":
                out, _ = sa.run_situation_analyzer(event_id, db=db, commit=False)
                text_source, accepted = out.output["text_source"], out.output["text_accepted"]
            else:
                r = ra.run_response_assistant(question, event_id=event_id, db=db, commit=False, use_llm=True)
                text_source, accepted = r["text_source"], r["confidence_parts"]["text_accepted"]
            route = llm_router.last_route()
    except Exception as exc:  # noqa: BLE001 - an agent error becomes an 'error' row, retried on the next start
        if _state["exc"] is None:
            _state["exc"] = exc
    wall = time.perf_counter() - t0 - _state["waited"]     # wall-clock of the call, Groq pacing / 429 waits excluded
    if isinstance(_state["exc"], CloudStop):
        raise _state["exc"]
    attempts = getattr(route, "attempts", None) or []
    raw = attempts[-1]["raw_reply"] if attempts else None
    tokens = 0
    for a in attempts:
        u = a.get("usage") or {}
        tokens += int((u.get("total_tokens") if isinstance(u, dict) else 0) or 0)
    facts, chunks = _captured.get("facts", ""), _captured.get("chunks", [])
    res = (analyse_sa if agent == "sa" else analyse_ra)(raw, facts, chunks)
    proposed, verified, dropped, dropped_list = res["q"]
    err = _state["exc"]
    return {
        "run_key": f"{scen['scenario_id']}|{rep}|{label or backend}|{agent}{prompt_no}",
        "status": "error" if err is not None or not attempts else "ok",
        "scenario_id": scen["scenario_id"], "rep": rep, "backend": backend, "model": model, "agent": agent,
        "prompt_no": prompt_no, "question": question, "event_id": event_id, "started_utc": started.isoformat(),
        "wall_s": round(wall, 2), "groq_wait_s": round(_state["waited"], 1), "llm_s": round(getattr(route, "seconds", 0.0) or 0.0, 2),
        "attempts": len(attempts), "finish_reason": attempts[-1].get("finish_reason") if attempts else "",
        "total_tokens": tokens, "parse_ok": res["parse_ok"], "raw_text": raw or "",
        "unsupported_numbers": json.dumps(res["nums"]), "unsupported_number_words": json.dumps(res["words"]),
        "n_unsupported": len(res["nums"]) + len(res["words"]),
        "quotes_proposed": proposed, "quotes_verified": verified, "quotes_dropped": dropped,
        "dropped_quotes": json.dumps(dropped_list, ensure_ascii=False),
        "text_source": text_source, "text_accepted": accepted,
        "guardrail_rejected_numbers": int("numbers not in the facts" in text_source or "number words" in text_source),
        "error": f"{type(err).__name__}: {str(err)[:300]}" if err is not None else ("" if attempts else "no LLM reply"),
        "git_commit": commit_id,
    }


# ------------------------------------------------------------------ main loop

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, required=True, help="repetitions per scenario")
    ap.add_argument("--scenarios", default=",".join(SCENARIOS))
    ap.add_argument("--models", default="local,cloud", help="local, cloud, cloud2 (comma separated)")
    ap.add_argument("--cloud-n", type=int, default=None, help="repetitions for the cloud models (default = --n)")
    ap.add_argument("--cloud-model2", default=None, help="second Groq model name, used by 'cloud2' in --models")
    ap.add_argument("--groq-sleep", type=float, default=20.0, help="minimum seconds between two cloud calls")
    ap.add_argument("--csv", default=str(DEFAULT_CSV))
    a = ap.parse_args()
    _state["groq_sleep"] = a.groq_sleep
    csv_path = Path(a.csv)
    cloud_n = a.n if a.cloud_n is None else a.cloud_n
    # label -> (router backend, model, run_key part); the existing labels keep their keys, so old rows still count
    backends = {"local": ("local", settings.local_llm_model, "local"),
                "cloud": ("cloud", settings.cloud_llm_model, "cloud")}
    if a.cloud_model2:
        backends["cloud2"] = ("cloud", a.cloud_model2, f"cloud:{a.cloud_model2}")
    asked = [m for m in a.models.split(",") if m]
    if "cloud2" in asked and not a.cloud_model2:
        log("STOP: --models lists cloud2 but --cloud-model2 is not given")
        return 2
    models = [m for m in asked if m in backends]
    reps_for = {m: (a.n if m == "local" else cloud_n) for m in models}
    scen_ids = [s for s in a.scenarios.split(",") if s]
    done = done_keys(csv_path)
    commit_id = git_commit()
    log(f"start: n={a.n} cloud_n={cloud_n} scenarios={scen_ids} "
        f"models={[(m, backends[m][1]) for m in models]} csv={csv_path} already ok={len(done)}")
    stopped, errors, written = set(), {m: 0 for m in models}, 0
    from db import regions as regmod
    regmod.refresh()
    for rep in range(1, max(reps_for.values(), default=0) + 1):
        for sid in scen_ids:
            scen = json.loads((BACKEND / "scenarios" / f"{sid}.json").read_text(encoding="utf-8"))
            calls = [("sa", 0, "")] + [("ra", i, q) for i, q in enumerate(QUESTIONS[scen["hazard_type"]], 1)]
            todo = [(m, c) for m in models for c in calls
                    if rep <= reps_for[m] and m not in stopped
                    and f"{sid}|{rep}|{backends[m][2]}|{c[0]}{c[1]}" not in done]
            if not todo:
                continue
            db = SessionLocal()
            db.commit = no_commit
            try:
                event_id, _ = rs.ensure_event(scen, db, network=True)
                for m, (agent, no, q) in todo:
                    if m in stopped:
                        continue
                    backend, model, key_part = backends[m]
                    try:
                        row = one_call(db, scen, event_id, rep, backend, model, agent, no, q, commit_id, key_part)
                    except CloudStop as stop:
                        stopped.add(m)       # Groq limits are per model: only this model stops
                        log(f"CLOUD STOPPED for {model} (rate limit; no row written for {sid}|{rep}|{agent}{no}): {stop}")
                        log("  other models go on; run the same command later to fill in these rows")
                        continue
                    finally:
                        db.rollback()        # back to the start of the scenario transaction (nothing kept)
                        event_id, _ = rs.ensure_event(scen, db, network=True)
                    append_row(csv_path, row)
                    written += 1
                    errors[m] = errors[m] + 1 if row["status"] == "error" else 0
                    log(f"{row['run_key']} {row['status']} {row['wall_s']} s accepted={row['text_accepted']} "
                        f"unsupported={row['n_unsupported']} quotes {row['quotes_verified']}/{row['quotes_proposed']}"
                        + (f" error={row['error'][:120]}" if row["error"] else ""))
                    if errors[m] >= MAX_CONSECUTIVE_ERRORS:
                        log(f"STOP: {MAX_CONSECUTIVE_ERRORS} errors in a row on {m}; check the backend, then rerun")
                        return 2
            finally:
                db.rollback()
                db.close()
    log(f"end: {written} rows written this run; stopped by rate limit: {sorted(stopped) or 'none'}")
    return 3 if stopped else 0

if __name__ == "__main__":
    sys.exit(main())
