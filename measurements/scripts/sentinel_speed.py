"""B5: SENTINEL local classifier speed on this CPU: 500 random HumAID test tweets (seed 2026), batch 1 and 32, 3 repeats."""
import csv, datetime, os, random, sys, time
from pathlib import Path
sys.path.insert(0, os.path.join(os.environ.get("VANTA_REPO", "VANTA"), "Backend"))
from datasets import load_from_disk
from agents.sentinel_local import classify_batch, _load
from config import settings

test = load_from_disk(os.path.join(os.environ.get("VANTA_REPO", "VANTA"), "data", "humaid"))["test"]
idx = random.Random(2026).sample(range(len(test)), 500)
texts = [test[i]["tweet_text"] for i in idx]
tok, model, meta, torch = _load(settings.sentinel_local_model_dir)
classify_batch(texts[:64], batch_size=32)  # warm-up
d = Path(settings.sentinel_local_model_dir)
size = sum(f.stat().st_size for f in d.iterdir() if f.is_file())
rows = []
for bs in (1, 32):
    for rep in (1, 2, 3):
        t0 = time.perf_counter(); classify_batch(texts, batch_size=bs); s = time.perf_counter() - t0
        rows.append([bs, rep, 500, round(s, 3), round(1000 * s / 500, 2), torch.get_num_threads()])
        print(rows[-1], flush=True)
with open(Path(__file__).resolve().parents[1] / "data" / "sentinel_speed.csv", "w", newline="") as f:
    c = csv.writer(f); c.writerow(["batch_size", "repeat", "n_tweets", "total_s", "ms_per_tweet", "torch_threads"]); c.writerows(rows)
    c.writerow([]); c.writerow(["model_dir_bytes", size]); c.writerow(["model_safetensors_bytes", (d / "model.safetensors").stat().st_size])
    c.writerow(["date_utc", datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")])
print("model dir bytes", size)
