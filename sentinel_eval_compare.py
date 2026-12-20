# ================================================
# VANTA - SENTINEL evaluation: Groq few-shot vs local fine-tuned MiniLM
#
#   python agents/sentinel_eval_compare.py local100      local model, the 100 tweets
#   python agents/sentinel_eval_compare.py localtest     local model, full HumAID test split
#   python agents/sentinel_eval_compare.py groq100       Groq classifier, the 100 tweets (100 API calls)
#   python agents/sentinel_eval_compare.py report        table from the saved predictions
#
# The 100 tweets are drawn exactly as agents/sentinel_eval.py does (seed 7,
# 10 per class, same iteration order), i.e. the set behind the recorded 71%.
# Predictions are saved per tweet in data/models/sentinel_eval/<run>.json.
#
# Metrics: accuracy with a Wilson 95% interval; macro-F1 over the 10
# classes with a bootstrap 95% interval (1,000 resamples, seed 0);
# urgent (SOS) precision/recall as in sentinel_eval.py.
# ================================================

import json
import math
import os
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "models" / "sentinel_eval"
HUMAID = ROOT / "data" / "humaid"
SOS = {"requests_or_urgent_needs", "injured_or_dead_people", "missing_or_found_people"}


def sample_100() -> list[tuple[str, str]]:
    """Same draw as sentinel_eval.run_eval (PER_CLASS 10, SEED 7)."""
    from datasets import load_from_disk
    test = load_from_disk(str(HUMAID))["test"]
    by_label = defaultdict(list)
    for item in test:
        by_label[item["class_label"]].append(item["tweet_text"])
    random.seed(7)
    samples = []
    for label, texts in by_label.items():
        for t in random.sample(texts, min(10, len(texts))):
            samples.append((t, label))
    return samples


def full_test() -> list[tuple[str, str]]:
    from datasets import load_from_disk
    test = load_from_disk(str(HUMAID))["test"]
    return list(zip(test["tweet_text"], test["class_label"]))


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (c - h, c + h)


def macro_f1(y: list[str], p: list[str]) -> float:
    from sklearn.metrics import f1_score
    labels = sorted(set(y))
    return float(f1_score(y, p, labels=labels, average="macro", zero_division=0))


def metrics(rows: list[dict]) -> dict:
    y = [r["true"] for r in rows]
    p = [r["pred"] for r in rows]
    n, k = len(rows), sum(a == b for a, b in zip(y, p))
    rng = random.Random(0)
    boots = []
    for _ in range(1000):
        idx = [rng.randrange(n) for _ in range(n)]
        boots.append(macro_f1([y[i] for i in idx], [p[i] for i in idx]))
    boots.sort()
    tp = sum(a in SOS and b in SOS for a, b in zip(y, p))
    fp = sum(a not in SOS and b in SOS for a, b in zip(y, p))
    fn = sum(a in SOS and b not in SOS for a, b in zip(y, p))
    lo, hi = wilson(k, n)
    return {"n": n, "accuracy": k / n, "acc_ci95": (lo, hi), "macro_f1": macro_f1(y, p),
            "f1_ci95": (boots[25], boots[974]), "sos_precision": tp / (tp + fp) if tp + fp else 0.0,
            "sos_recall": tp / (tp + fn) if tp + fn else 0.0,
            "failed_calls": sum(1 for r in rows if r.get("failed"))}


def save(run: str, rows: list[dict], extra: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    m = metrics(rows)
    (OUT / f"{run}.json").write_text(json.dumps({"run": run, "metrics": m, **extra, "rows": rows}, indent=1),
                                     encoding="utf-8")
    print(f"{run}: n={m['n']} accuracy {m['accuracy']:.3f} (95% CI {m['acc_ci95'][0]:.3f}-{m['acc_ci95'][1]:.3f}), "
          f"macro-F1 {m['macro_f1']:.3f} (95% CI {m['f1_ci95'][0]:.3f}-{m['f1_ci95'][1]:.3f}), "
          f"SOS precision {m['sos_precision']:.3f} recall {m['sos_recall']:.3f}")


def run_local(run: str, data: list[tuple[str, str]]) -> None:
    from agents.sentinel_local import classify_batch, model_info
    t0 = time.time()
    preds = classify_batch([t for t, _ in data])
    secs = time.time() - t0
    rows = [{"text": t, "true": y, "pred": p["classification"], "conf": p["confidence"]} for (t, y), p in zip(data, preds)]
    save(run, rows, {"model": model_info(), "seconds": round(secs, 1), "ms_per_tweet": round(1000 * secs / len(data), 2)})


def run_groq(run: str, data: list[tuple[str, str]]) -> None:
    from agents.sentinel_detection import classify_message, load_humaid_sample, LLM_MODEL
    few = load_humaid_sample()
    rows = []
    t0 = time.time()
    for i, (t, y) in enumerate(data, 1):
        r = classify_message(t, few)
        rows.append({"text": t, "true": y, "pred": r["classification"], "conf": r.get("confidence"),
                     "failed": bool(r.get("failed"))})
        if i % 20 == 0:
            print(f"  {i}/{len(data)}", flush=True)
        time.sleep(0.5)
    save(run, rows, {"model": LLM_MODEL, "seconds": round(time.time() - t0, 1),
                     "date": time.strftime("%Y-%m-%d")})


def report() -> None:
    for f in sorted(OUT.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or "metrics" not in d:   # SOS / geo samples share the folder
            continue
        m = d["metrics"]
        print(f"{d['run']:<12} n={m['n']:<6} acc {m['accuracy']:.3f} [{m['acc_ci95'][0]:.3f}, {m['acc_ci95'][1]:.3f}]  "
              f"macro-F1 {m['macro_f1']:.3f} [{m['f1_ci95'][0]:.3f}, {m['f1_ci95'][1]:.3f}]  "
              f"SOS P {m['sos_precision']:.3f} R {m['sos_recall']:.3f}  failed {m['failed_calls']}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    if cmd == "local100":
        run_local("local_100", sample_100())
    elif cmd == "localtest":
        run_local("local_test", full_test())
    elif cmd == "groq100":
        run_groq("groq_100_" + time.strftime("%Y%m%d"), sample_100())
    else:
        report()
