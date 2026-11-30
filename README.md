# AgentIsOnCall

An LLM agent that investigates production incidents on a Kubernetes microservice app through read-only tools,
returns an evidence-backed root cause, and a pipeline that distills its successful investigations into a small,
privately hosted LoRA model.

**Research question:** can an agent on a small, privately hosted, fine-tuned model diagnose incidents nearly as
accurately as the same agent on a large external model?

## Project status

| Part | Status |
|---|---|
| Agent loop, tools, safety limits, scoring, splits, SFT export, report | Built and covered by 24 offline tests |
| Testbed, fault injection, campaign, live telemetry | Built, not yet run on a real cluster |
| Claude runs, LoRA training, vLLM serving | Built, not yet run |
| Real incident dataset and C1-C4 results | Pending (Dec 2026) |

The CLI is `agentisoncall` (short alias: `aioc`).

## What is in the repo

| Path | What it does |
|---|---|
| `testbed/` | kind cluster, kube-prometheus-stack, Online Boutique, a synthetic user-journey **prober** that drives alerts, read-only RBAC with short-lived tokens |
| `src/agentisoncall/faults/` | 7 fault types injected as realistic operator actions (randomized parameters, non-revealing change causes) and an overnight **campaign** runner |
| `src/agentisoncall/telemetry/` | `LiveBackend` (kubectl / Prometheus / optional Loki), **snapshot** capture, alert detection, a synthetic generator for offline development |
| `src/agentisoncall/tools/` | 10 read-only tools (overview, probes, pods, events, deployment, recent changes with diffs, metrics, log search, dependency map, knowledge base) + an **MCP server** exposing them |
| `src/agentisoncall/agent/` | ReAct loop (think, act, observe), multi-turn follow-up chat, no-tools baseline |
| `src/agentisoncall/safety/` | step / time / format-error budgets, argument allow-lists, duplicate-call short-circuit, secret redaction, audit log (JSONL or Postgres) |
| `src/agentisoncall/rag/` + `kb/` | runbooks and postmortems; BM25 by default, pgvector + local embeddings with hybrid ranking when `DATABASE_URL` is set |
| `src/agentisoncall/trajectories/` | trajectory store and **distillation export** (correct + evidence-verified runs only) |
| `finetune/` | QLoRA training with assistant-only loss, vLLM serving of base + adapter, a Colab notebook |
| `src/agentisoncall/eval/` | held-out splits, runner for the four setups, scoring (top-1/top-3, verified evidence, steps, time, tokens), report with bootstrap CIs and paired comparison |
| `src/agentisoncall/api/` | FastAPI service + small web UI for running investigations and chatting with the agent |
| `tests/` | 24 offline tests (no cluster, no API key, no GPU) |

## Design decisions worth knowing (and changes from the proposal)

**Snapshot-based evaluation.** After each injected fault the campaign freezes the cluster state (pods, events,
deployment specs, rollout history with diffs, metric series, logs, probe results) into a JSON snapshot with the
ground-truth label. All tools run identically on a snapshot or the live cluster. This means all four setups see
exactly the same evidence for each incident, runs are reproducible, and the small-model evaluation can run inside
Colab next to vLLM with no cluster.

**One text protocol for every model.** Instead of provider-native tool calling, every model answers with one JSON
object per turn (`action` or `final`). Claude's trajectories are therefore already in the format the small model
is trained on, which is what makes distillation clean.

**Verifiable evidence.** Every root cause must cite `{"obs": "obs-3", "quote": "..."}`. The scorer checks the quote
appears verbatim in that observation, so "evidence supports the conclusion" is measured automatically, and the
SFT export keeps only correct *and* grounded runs.

**Generalization split.** Whole (fault, service) pairs are held out of training, so the test set reports accuracy
separately on *seen* and *unseen* fault variants.

**Scope trims to protect the timeline** (the proposal's main risk): a hand-written loop instead of LangGraph
(fewer moving parts, deterministic transcripts), no Redis, no OpenTelemetry, Loki optional (logs come from
`kubectl logs` including crashed containers). The "dependency unavailable" category was dropped because it is
indistinguishable from `no_capacity` on the datastore, which would make labels ambiguous. A prober was added because
Online Boutique exposes no request metrics; alerts page on user-visible symptoms, as SLO alerting does.

## Quickstart (offline, 1 minute)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
make test     # 24 tests
make demo     # synthetic incidents -> split -> agent (rule policy) -> report in data/demo/eval/report.md
```

The synthetic data and the rule policy only exist to exercise the pipeline. They are deliberately not evaluation
data. The rule policy scores near 100% on synthetic data except where a cascading failure misleads it, which is
exactly why the real study needs captured incidents.

## Full workflow

```bash
cp .env.example .env    # fill ANTHROPIC_API_KEY; then: set -a; source .env; set +a
pip install -e ".[claude,api,mcp,dev]"

# 1. Testbed (docker, kind, kubectl, helm; give Docker >= 8 GB RAM)
make testbed
./testbed/port-forward.sh &                      # Prometheus on :9090

# 2. Sanity-check each fault by hand before the campaign
agentisoncall inject bad_image cartservice          # writes label.json
sleep 120 && agentisoncall investigate --live --model large --chat
agentisoncall revert --label label.json

# 3. Generate incidents (about 4-5 min each; run overnight)
agentisoncall campaign --n 120
agentisoncall split                                 # data/splits.json

# 4. Large-model runs: training trajectories + test-set evaluation
agentisoncall collect --samples 2                   # train split, 2 samples per incident at T=0.7
agentisoncall export-sft data/trajectories/train_agent-large.jsonl
agentisoncall eval --setups baseline,agent-large

# 5. Fine-tune and evaluate the small model (Colab: finetune/colab_finetune_and_eval.ipynb)
python finetune/train_lora.py --data data/sft/train.jsonl --qlora
bash finetune/serve_vllm.sh &
agentisoncall eval --setups agent-small,agent-small-ft

# 6. Combine everything into one table
agentisoncall report data/eval/*.jsonl
```

Other entry points: `uvicorn agentisoncall.api.server:app --port 8080` (web UI), `agentisoncall-mcp` (tools over MCP for
Claude Desktop or Claude Code), `agentisoncall eval --no-kb` (ablation without retrieval).

## Things to verify on the real testbed

I could not run a cluster, the Claude API or a GPU while writing this, so these parts are written against the
documented interfaces but untested:

1. **Online Boutique version.** `OB_VERSION` in `testbed/setup.sh` defaults to `v0.10.2`; check the latest release
   tag. Env var names and probe ports in the faults come from those manifests.
2. **Which faults actually page.** Some failures may be absorbed by the frontend. The campaign discards incidents
   whose alert never fires and reports how many; if a (fault, service) pair never pages, drop it from
   `injector.APPLICABLE`.
3. **OOM thresholds.** 8-12Mi should kill every service; confirm `last_termination=OOMKilled` shows up.
4. **Prometheus metric names** in `telemetry/live.py` (cAdvisor and kube-state-metrics). Check one query per
   metric in the Prometheus UI.
5. **Model ids.** `AGENTISONCALL_LARGE_MODEL` and the small base model are env vars. If you switch the small model to a
   family whose chat template is not append-only (e.g. ones that strip earlier reasoning), `train_lora.py` will skip
   those examples and print the count.

## Suggested schedule to Dec 15

| Dates | Work |
|---|---|
| Nov 29 - Dec 1 | Testbed up; inject each fault 2-3 times by hand; tune alert thresholds; fix anything from the list above |
| Dec 1 - 3 | Two overnight campaigns (target 150-200 incidents); split |
| Dec 3 - 5 | Claude trajectories on train; SFT export; baseline and agent-large on test |
| Dec 5 - 7 | QLoRA on Colab; evaluate agent-small and agent-small-ft |
| Dec 8 - 11 | Ablation (`--no-kb`), seen vs unseen analysis, 3-4 failure case studies from transcripts |
| Dec 12 - 15 | Paper and code submission |

Pilot with `--limit 10` before full runs so cost and timing surprises show up early.
