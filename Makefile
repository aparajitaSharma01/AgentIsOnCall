.PHONY: install test demo testbed campaign split collect sft eval-large eval-small report api
# Common workflows. `set -a; source .env; set +a` first, or export the variables.
PY ?= python

install:            ## core + Claude + API + MCP + dev
	pip install -e ".[claude,api,mcp,dev]"

test:               ## offline tests (no cluster, no API key)
	$(PY) -m unittest discover -s tests -v

demo:               ## end-to-end offline demo on synthetic incidents with the rule policy
	agentisoncall synth --out data/demo/snapshots --per-scenario 2
	AGENTISONCALL_DATA_DIR=data/demo agentisoncall split
	AGENTISONCALL_DATA_DIR=data/demo agentisoncall eval --setups agent-rules --split test

testbed:            ## create kind cluster + Prometheus + Online Boutique + prober + RBAC
	./testbed/setup.sh

campaign:           ## generate labeled incidents (about 4-5 min each)
	agentisoncall campaign --n $(or $(N),50)

split:
	agentisoncall split

collect:            ## Claude trajectories on the train split (2 samples each)
	agentisoncall collect --samples 2

sft:
	agentisoncall export-sft data/trajectories/train_agent-large.jsonl

eval-large:         ## setups that call Claude (laptop)
	agentisoncall eval --setups baseline,agent-large

eval-small:         ## setups that call vLLM (Colab or a GPU box)
	agentisoncall eval --setups agent-small,agent-small-ft

report:
	agentisoncall report data/eval/*.jsonl

api:
	uvicorn agentisoncall.api.server:app --port 8080 --reload
