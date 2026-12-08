# Connect on LinkedIn: https://www.linkedin.com/in/aparajitasharmaa
# AgentIsOnCall

**An AI on-call engineer for production outages.** When an alert fires, AgentIsOnCall investigates a Kubernetes
system the way an SRE would, names the root cause with evidence quoted from real telemetry, and proposes a safe
fix that runs only after a human approves it. It runs on Claude or on a private, fine-tuned 7B model that keeps
operational data inside your own infrastructure.

> Over 90% of mid-size and large enterprises report that one hour of downtime costs more than $300,000
> (ITIC 2024 Hourly Cost of Downtime Survey). Finding the cause means correlating metrics, logs, events and
> deploys across many services, and the service showing errors is often not the one that broke.

**Author:** Aparajita Sharma · **Faculty Advisor:** Guanzhou Ji · Northeastern University, Seattle

---

## Highlights

- **Evidence-backed diagnosis.** Every root cause cites quotes from tool output, and each quote is checked
  verbatim against what the tools actually returned. Unverifiable claims are rejected.
- **Private deployment.** A Qwen2.5-7B model fine-tuned on Claude's verified investigations matches Claude's
  top-1 accuracy (19/21) with 4× fewer tokens per incident.
- **Safe by design.** Investigation is strictly read-only. Fixes are limited to rollback, restart or scale,
  require human approval, are verified against user-facing probes, and are undone automatically if the system
  does not recover.
- **Reproducible evaluation.** Faults are injected into a live 11-service application, frozen as snapshots with
  ground-truth labels, and every model is scored on identical evidence.

## Results

Evaluated on **21 held-out incidents** (7 fault types; 14 of the 21 are fault–service combinations never seen
in training), captured from a live Kubernetes testbed.

| Setup | Model | Runbooks | Top-1 | Top-3 | Median time |
|---|---|---|---|---|---|
| C1 | Claude Sonnet 5.5 | ✓ | **19/21 (90%)** | 21/21 (100%) | 40 s |
| C2 | Qwen2.5-7B, base | ✓ | 6/21 (29%) | 8/21 (38%) | 60 s |
| C3 | Qwen2.5-7B, fine-tuned | ✓ | **19/21 (90%)** | 19/21 (90%) | 53 s |
| C4 | Qwen2.5-7B, fine-tuned | ✗ | 16/21 (76%) | 17/21 (81%) | 53 s |

| Metric | C1 Claude | C2 7B base | C3 7B fine-tuned |
|---|---|---|---|
| Quotes verified against tool output | 100% | 54% | 92% |
| Runs without a final answer | 0% | 10% | 0% |
| Tool calls that succeeded | 100% | 85% | 98% |
| Tool calls per incident | 8.4 | 7.1 | 5.0 |
| Tokens per incident | 51k | 20k | 12k |

**Takeaways**

1. An off-the-shelf 7B model diagnoses only 29% of incidents correctly: it blames symptoms, invents services and
   cites evidence that does not exist.
2. Fine-tuning on 194 verified teacher investigations raises it to 90%, matching Claude. On the same incidents
   the fine-tuned model fixed 13 cases the base model missed and lost none.
3. Runbook retrieval adds 3 correct diagnoses on top of fine-tuning (16 → 19).

Top-1 means the first-ranked diagnosis names both the correct service and the correct fault type. Time is the
median wall-clock time per investigation, including model latency (Claude API vs. a single L4 GPU).

## How it works

```mermaid
flowchart LR
    P[User probes<br/>5 shopper journeys] --> A[Alert rule<br/>errors > 50% or p95 > 1.5 s]
    A --> R[ReAct agent<br/>reason → call tool → observe]
    L[LLM backend<br/>Claude or Qwen2.5-7B + LoRA] <--> R
    R <--> T[10 read-only tools]
    R <--> K[Runbook search<br/>BM25]
    R --> Q[Quote check]
    Q --> O{Outcome}
    O -->|cause found| F[Propose fix]
    O -->|weak evidence| H[Human review]
    O -->|out of budget| E[Page engineer]
    F --> AP[Human approval] --> X[Apply + verify] --> U[Auto-undo<br/>if probes fail]
```

### The investigation loop

1. **Receive the alert.** A synthetic prober exercises five user journeys (home, product, add to cart, view
   cart, checkout) every 15 s. An alert fires when an endpoint's error rate exceeds 50% or its p95 latency exceeds
   1.5 s over two minutes. Alerting on user impact, not on causes, is what real SLO-based paging does.
2. **Survey the cluster** with `cluster_overview` and `probe_status`.
3. **Form a hypothesis** about which service failed and why.
4. **Test it with tools:** pods, events, deployment specs, rollout history with field-level diffs, metrics, logs
   and the service dependency map. Steps 2–4 repeat, up to 15 tool calls.
5. **Check runbooks and past postmortems** for similar symptoms.
6. **Verify every quote.** Each cited line must appear verbatim in the tool output it references.
7. **Report** the top three causes with explanations, evidence and recommended actions.
8. **Choose an outcome and, if confident, propose a fix** for human approval.

### Tools

All tools are read-only and validate their arguments against an allow-list of services.

| Tool | Returns |
|---|---|
| `cluster_overview` | ready/desired replicas, restarts, pod states and warning events for every service |
| `probe_status` | user-journey success rate and latency before vs. during the alert |
| `get_pods` | phase, readiness, restarts, current state and last termination reason |
| `get_events` | recent Kubernetes events (scheduling, pulls, probe failures, back-offs, scaling) |
| `get_deployment` | image, command, environment, resources and readiness probe |
| `recent_changes` | rollouts with field-level diffs and change causes |
| `query_metric` | CPU, CPU throttling, memory, memory-limit ratio, restarts, ready replicas |
| `search_logs` | filtered, de-duplicated log lines, including crashed containers |
| `service_dependencies` | which services a service calls and is called by |
| `search_knowledge_base` | runbooks and postmortems ranked by BM25 (hybrid pgvector search optional) |

### Three outcomes

| Outcome | Condition | Action |
|---|---|---|
| **Cause found** | top cause has at least one verified quote and confidence ≥ 0.5 | propose a fix |
| **Weak evidence** | the agent answered, but its evidence did not verify or confidence is low | hand findings to a human |
| **Out of budget** | no final answer within the tool or time budget | page the on-call engineer with a summary of every check performed |

### Human-approved remediation

- **Allow-listed actions only:** `rollback` (undo the latest rollout), `restart`, or `scale` to 1–3 replicas.
  Anything else is rejected as unsafe.
- **Approval required.** The engineer sees the exact change and must confirm it, in the terminal or with the
  Approve / Reject buttons in the web UI.
- **Separate write identity.** Fixes use a dedicated Kubernetes service account that can only patch and scale
  deployments; the investigating agent never holds write permissions.
- **Verification.** After applying, the executor watches the user-facing probes for up to four minutes.
- **Automatic undo.** If the probes do not recover, the previous deployment spec is restored.
- **Audit trail.** Every proposal, approval, change, verification and undo is logged.

### Incident console

```bash
aioc console --watch --model large      # opens http://localhost:8080/console
```

A browser console for the on-call engineer. Incidents detected by the watcher appear automatically. Each
incident shows the alert, the root cause, every evidence quote marked as verified, the full list of tool calls
with their output, and the proposed fix with **Approve** and **Reject** buttons. Approving applies the fix,
verifies recovery on the user probes and undoes it automatically if they do not recover; the timeline records
every step. Saved incidents can also be replayed for review or demos without touching the cluster.

### Always-on mode

`aioc watch` runs continuously: it polls the user-facing probes, and when an alert fires it investigates,
reports the diagnosis and outcome, proposes a fix and asks the engineer for approval. After each incident it
waits for the alert to clear before watching again. `--approve never` runs it in diagnose-only mode.

### Safety and privacy

- Read-only Kubernetes RBAC for investigation, with short-lived (8 h) tokens and no access to secrets.
- Secrets, tokens, e-mail addresses and card-like numbers are redacted from tool output before any model sees it.
- Per-investigation budgets: at most 15 tool calls, 300 seconds and 3 malformed replies; repeated calls are blocked.
- Tool output is truncated to a fixed size to keep prompts small and predictable.
- Every model step and tool call is written to an audit log (JSONL, or PostgreSQL when configured).

## Private model: trajectory distillation

1. **Teacher runs.** Claude Sonnet 5.5 investigates 99 generated training scenarios, twice each.
2. **Filtering.** Only runs whose top-1 diagnosis is correct *and* whose evidence verifies are kept:
   **194 of 198** trajectories.
3. **Fine-tuning.** Qwen2.5-7B-Instruct is trained with QLoRA (4-bit, rank 16, α 32, 2 epochs), with the loss
   computed only on the agent's own turns. Training takes about 35 minutes on one NVIDIA L4 GPU.
4. **Serving.** vLLM serves the base model and the LoRA adapter from one process behind an OpenAI-compatible API.

Every model speaks the same JSON action protocol, so teacher transcripts are directly usable as training data.

## Evaluation methodology

1. **Testbed:** Google's Online Boutique (11 microservices) on a local `kind` cluster with kube-prometheus-stack.
2. **Fault injection:** seven realistic operator mistakes with randomized parameters: crash on start, missing
   image, bad configuration, memory exhaustion, CPU starvation, scaled to zero and broken health check. Each
   change carries a plausible, non-revealing change cause, so the agent must diagnose rather than read a label.
3. **Capture:** when the user-facing alert fires, the full system state (pods, events, deployments, rollout
   history, metrics, logs and probe results) is frozen into a snapshot together with the injected ground truth.
   Incidents without user-visible impact are discarded.
4. **Split:** whole fault–service combinations are held out, so the test set measures generalization, not
   memorization: 49 incidents, 28 for training and 21 for testing.
5. **Scoring:** every setup sees identical snapshots. The scorer checks top-1 and top-3 accuracy against ground
   truth, verifies every cited quote, and records steps, tokens, time and outcome.

## Quick start

```bash
git clone https://github.com/aparajitaSharma01/AgentIsOnCall.git
cd AgentIsOnCall
conda create -n aioc python=3.11 -y && conda activate aioc
pip install -e ".[claude,api,mcp,dev]"

make test     # offline test suite
make demo     # end-to-end pipeline on synthetic incidents
```

## Full workflow

```bash
cp .env.example .env              # add ANTHROPIC_API_KEY
set -a; source .env; set +a

# 1. Testbed (Docker with ≥ 8 GB RAM, kind, kubectl, helm)
./testbed/setup.sh
./testbed/port-forward.sh &       # Prometheus on localhost:9090

# 2. Investigate a live incident
aioc inject no_capacity paymentservice && sleep 120
aioc investigate --live --model large -v

# 3. Investigate and fix with approval
./testbed/make-remediator-kubeconfig.sh
aioc investigate --live --model large --remediate

# 3b. Always-on: detect alerts, investigate, ask the engineer, fix, verify
aioc watch --model large

# 4. Collect labeled incidents and split them
caffeinate -i aioc campaign --n 50
aioc split

# 5. Teacher trajectories and training data
aioc collect --samples 2
aioc export-sft data/trajectories/train_agent-large.jsonl

# 6. Fine-tune and serve the 7B model (GPU; see finetune/colab_finetune_and_eval.ipynb)
python finetune/train_lora.py --data data/sft/train.jsonl --qlora --max-len 8192
bash finetune/serve_vllm.sh

# 7. Evaluate all setups and build the report
aioc eval --setups agent-large
aioc eval --setups agent-small,agent-small-ft
aioc eval --setups agent-small-ft --no-kb --out data/eval_c4
aioc report data/eval/*.jsonl

# 8. Measure remediation end to end
aioc fix-eval --n 14 --model large --yes
```

`aioc` is shorthand for `agentisoncall`. Other entry points: `uvicorn agentisoncall.api.server:app` (web UI) and
`agentisoncall-mcp` (all tools over the Model Context Protocol, for Claude Desktop or Claude Code).

## Repository layout

| Path | Contents |
|---|---|
| `src/agentisoncall/agent/` | ReAct loop, prompts, JSON parsing, outcome classification, no-tools baseline |
| `src/agentisoncall/tools/` | the 10 read-only tools and the MCP server |
| `src/agentisoncall/telemetry/` | live backend (kubectl, Prometheus, optional Loki), snapshots, alerting, synthetic incidents |
| `src/agentisoncall/remediation/` | fix policy and allow-list, executor with verification and auto-undo, fix evaluation |
| `src/agentisoncall/safety/` | redaction and audit log |
| `src/agentisoncall/rag/` | BM25 and pgvector retrieval over `kb/` |
| `src/agentisoncall/faults/` | fault injector and incident campaign |
| `src/agentisoncall/eval/` | splits, runner, scoring, reports |
| `src/agentisoncall/trajectories/` | trajectory store and fine-tuning data export |
| `src/agentisoncall/api/` | FastAPI service, incident console and web UI |
| `finetune/` | QLoRA training, vLLM serving, Colab notebook |
| `testbed/` | kind cluster, Prometheus, prober, read-only and remediator RBAC |
| `kb/` | runbooks and postmortems |
| `tests/` | offline test suite |

## Configuration

| Variable | Purpose | Default |
|---|---|---|
| `ANTHROPIC_API_KEY` | Claude API key | — |
| `AGENTISONCALL_LARGE_MODEL` | teacher / large model | `claude-sonnet-5-5` |
| `AGENTISONCALL_SMALL_MODEL` | student base model | `Qwen/Qwen2.5-7B-Instruct` |
| `AGENTISONCALL_SMALL_FT_MODEL` | LoRA adapter name in vLLM | `agentisoncall-lora` |
| `AGENTISONCALL_SMALL_BASE_URL` | OpenAI-compatible endpoint | `http://localhost:8000/v1` |
| `AGENTISONCALL_AGENT_KUBECONFIG` | read-only identity for investigation | — |
| `AGENTISONCALL_REMEDIATOR_KUBECONFIG` | fix-only identity for approved changes | — |
| `PROMETHEUS_URL` | Prometheus endpoint | `http://localhost:9090` |
| `DATABASE_URL` | PostgreSQL + pgvector for retrieval and audit (optional) | — |
| `AGENTISONCALL_MAX_STEPS` | tool-call budget per investigation | `15` |
| `AGENTISONCALL_MAX_SECONDS` | time budget per investigation | `300` |

## References

1. ITIC. *2024 Hourly Cost of Downtime Survey.*
2. Yao et al. *ReAct: Synergizing Reasoning and Acting in Language Models.* ICLR 2023.
3. Hinton, Vinyals and Dean. *Distilling the Knowledge in a Neural Network.* 2015.
4. Chen et al. *FireAct: Toward Language Agent Fine-tuning.* 2023.
5. Hu et al. *LoRA: Low-Rank Adaptation of Large Language Models.* ICLR 2022.
6. Dettmers et al. *QLoRA: Efficient Finetuning of Quantized LLMs.* NeurIPS 2023.
7. Kwon et al. *Efficient Memory Management for Large Language Model Serving with PagedAttention.* SOSP 2023.
