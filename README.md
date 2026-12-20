# VANTA: data and code release

Release for the paper "VANTA: An Offline-Capable, Human-Approved Multi-Agent Platform for
Disaster Response, and a Measurement of What Number Checking Does and Does Not Catch in
Language-Model Text".

VANTA (Verified Agentic Network for Tactical Action) is an offline-capable, multi-agent
disaster-response platform in which software agents recommend and humans decide. Agents read
hazard feeds, population and infrastructure data and humanitarian handbooks, and produce risk
maps, resource and evacuation plans and written assessments. Numbers shown to a user come from
the database, quotes are checked word for word against their source, and no plan is carried out
without a recorded human approval. This repository holds the data, labels, logs and scripts
behind the results in the paper: [arXiv / DOI link].

## System overview
- **Data layer.** PostgreSQL with PostGIS, pgvector and pgRouting. Hazard feeds (USGS, GDACS,
  NASA FIRMS, Open-Meteo), OpenStreetMap infrastructure and roads, WorldPop population.
- **Agent graphs.** Two LangGraph pipelines. (1) Assessment: Situation Analyzer → Response
  Assistant → SENTINEL. (2) Decision: risk map → hazard models → resource allocation →
  evacuation planning → approval gate, in one database transaction that is committed at the
  gate, so a failure in any step writes nothing.
- **Verifier.** Language models write text only. A reply containing a number that is not in the
  facts given to the model is rejected: a rejected situation text is replaced by a template, and
  a rejected Response Assistant answer by the raw facts. A quote is shown only if it matches the
  cited handbook passage word for word; other quotes are dropped.
- **Human approval gate.** Recommendations start as pending, or escalated when confidence is
  low. Only a human can approve, modify or reject; "executed" is refused before approval, both
  in code and by database triggers. Every decision is logged.
- **Communication hub.** WebSocket channels per event (incident, zone rooms, resources,
  commands). Each message is stored before it is delivered; a command broadcast requires an
  approved recommendation.
- **Offline field app.** A progressive web app that keeps reports and messages in an on-device
  outbox, with identifiers created on the device, and sends them on reconnect without creating
  duplicates. A local language model is used when the cloud is unreachable.
- **SENTINEL.** Classifies crisis tweets into 10 HumAID classes (fine-tuned
  all-MiniLM-L6-v2), extracts rescue requests, cross-checks claims against the database and
  geolocates place names.
- **Retrieval.** Hybrid vector and full-text search over the Sphere Handbook, the INSARAG
  Guidelines and the UNDAC Handbook.

## Contents

### Pilot logs and evaluation (top level)
| File | Contents | Paper |
|---|---|---|
| `results.csv` | Guardrail pilot log, 755 rows: llama3.2:3b 600, openai/gpt-oss-20b 85, openai/gpt-oss-120b 60, llama-3.1-8b-instant 10 (error: model not found). 4 scenarios × 5 prompts. One row per model call: raw reply, unsupported numbers, quotes proposed / verified / dropped, verdict, time, tokens. | Guardrail Pilot |
| `diverse.csv` | Pilot on historical USGS / GDACS / NASA FIRMS events, 100 rows (99 ok, 1 error). Situation Analyzer text, llama3.2:3b. | Guardrail Pilot |
| `local_test_notext.json` | SENTINEL on the HumAID test split, n = 15,160: accuracy 0.748 (95% CI 0.741–0.755), macro-F1 0.734 (0.724–0.743), SOS precision 0.745, recall 0.897. True label, predicted label and confidence per tweet; no tweet text. | SENTINEL Intent Classification |
| `guardrail_pilot.py`, `diverse_pilot.py`, `sentinel_eval_compare.py` | The scripts that wrote the three files above. | |

### `labels/`
Paper: Labeled Study of Generated Claims.

| File | Contents |
|---|---|
| `annotation_labeled.xlsx` | Sheet `claims`: 625 claims with the facts, generated text, claim, label and note. Sheet `guardrail`: verifier outcome for each of the 159 generated texts. Sheet `spotcheck`: the 25 audited claims, `model_label` next to `author_label`. |
| `labels_flat.csv` | One row per claim: text id, model, hazard, label, whether the verifier accepted the text. |

### `measurements/`
Paper: Decision Layer; Communication Hub and Offline Field Application.
`scripts/` holds the measurement scripts and `data/` the tables they wrote.

| Script | Output in `data/` | Database |
|---|---|---|
| `export_a.py` | `risk_cells.csv`, `infra_status.csv`, `allocations.csv`, `evacuation_plans.csv`, `sensitivity.csv`, `damaged_roads.geojson`, `retrieval32.csv` | read only |
| `node_timings.py` | `node_timings.csv` (decision-graph step times) | rolled back |
| `sentinel_speed.py` | `sentinel_speed.csv` (classifier speed on CPU) | none |
| `setup_val_s6.py` | creates the inactive validation event SIM-VAL-S6-001 used by the next four rows | dry run unless `--commit` |
| `serve_measure.py` | runs the API for the next four rows (no output file) | writes |
| `b1_hub_load.py` | `hub_load.csv` (WebSocket hub latency) | writes, labelled validation |
| `b2_b3_field.mjs` | `outbox_sync.csv`, `outbox_sync_quick.csv`, `offline_reload.csv`, `b2_b3_run.log` (field app outbox and offline reload) | writes, labelled validation |
| `b2_interrupt.mjs` | `outbox_interrupt.csv` (outbox with the network cut during sync). `outbox_interrupt_attempt1_not_interrupted.csv` is an earlier attempt in which the sync finished before the cut; kept for completeness. | writes, labelled validation |
| `b4_gate_latency.py` | `approval_latency.csv` (approve / modify / reject latency) | writes, labelled validation |
| `c_screens.mjs` | screenshots of the dashboards and the field app (not included) | read only |

## Not included
- the VANTA source repository, which is private;
- API keys;
- model weights;
- the HumAID tweet text;
- the database.

**The results cannot be re-run without the private source repository and its database.** The
scripts are published so that the method can be read and checked; the tables and logs are the
outputs of the runs reported in the paper.

## How the results were produced
The released scripts are the versions used for the paper, with local file paths replaced by
environment variables and one tool-specific label string removed. The results do not depend on
those changes.

All commands ran from `Backend/` of the source repository.

| Result | Command | Input | Output |
|---|---|---|---|
| Guardrail pilot, local model | `python scripts/pilot/guardrail_pilot.py --n 30 --models local` | VANTA database | `results.csv` |
| Guardrail pilot, cloud models | add `--models local,cloud --cloud-n 10 --groq-sleep 20`, and `--cloud-model2 openai/gpt-oss-120b` (needs a Groq key) | VANTA database | `results.csv` |
| Historical events | `python scripts/pilot/diverse_pilot.py --limit 100` (read only, rolled back) | VANTA database | `diverse.csv` |
| SENTINEL accuracy | `python agents/sentinel_eval_compare.py localtest` | HumAID (from CrisisNLP), fine-tuned model | `local_test_notext.json` |
| Measurements | `python measurements/scripts/<script>.py`, `node measurements/scripts/<script>.mjs` | see the table above | `measurements/data/` |

The measurement scripts read three environment variables: `VANTA_REPO` (source checkout),
`VAL_ACCOUNTS_FILE` (accounts written by `setup_val_s6.py --commit`) and `DEMO_ACCOUNTS_FILE`
(for `c_screens.mjs`). The browser scripts use Playwright with the installed Microsoft Edge.

The local model is llama3.2:3b through Ollama (temperature 0.1 for the Situation Analyzer, 0.2
for the Response Assistant). No seed is set, so model text varies between runs. Hardware:
Intel Core i3-1115G4 (2 cores / 4 threads), 16 GB RAM, no GPU, Windows 11, Python 3.11.9.

## Labels
625 claims were extracted from 159 generated texts; 607 were labeled by a language model
following the written rubric, 25 of them audited by an author (see the spotcheck sheet). 18
handbook-quotation claims were left unlabeled. Retrieval relevance (32 queries) and place-name
geolocation correctness (200 tweets) were also judged by a language model, not by human
annotators.

## Licences
- Code: MIT (`LICENSE`).
- Data produced by VANTA: CC BY 4.0 (`LICENSE-DATA.md`).
- HumAID: CC BY-NC-SA 4.0 (CrisisNLP), with X/Twitter terms for the tweet text. The tweets are
  not redistributed; the labels in `local_test_notext.json` stay under HumAID's licence.
- Handbook quotes inside model replies remain under their publishers' terms. Data from
  OpenStreetMap is ODbL; USGS, GDACS, NASA FIRMS and WorldPop keep their attribution terms.

## Citation
    @article{mundada2026vanta,
      author = {Mundada, Kapil G. and Jadhav, Pravin I. and Joshi, Avani S. and Jankar, Kunal S.},
      title  = {{VANTA}: An Offline-Capable, Human-Approved Multi-Agent Platform for Disaster
                Response, and a Measurement of What Number Checking Does and Does Not Catch in
                Language-Model Text},
      year   = {2026},
      doi    = {[DOI]}
    }

## Contact
[NAME, EMAIL]
