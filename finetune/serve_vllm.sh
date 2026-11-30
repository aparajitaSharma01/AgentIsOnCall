#!/usr/bin/env bash
# Serve the base model AND the LoRA adapter from one vLLM process.
#   setup "agent-small"    -> model name $BASE
#   setup "agent-small-ft" -> model name agentisoncall-lora
set -euo pipefail
BASE=${BASE:-Qwen/Qwen2.5-7B-Instruct}
ADAPTER=${ADAPTER:-adapters/agentisoncall-lora}
PORT=${PORT:-8000}
vllm serve "$BASE" \
  --enable-lora --lora-modules "agentisoncall-lora=$ADAPTER" --max-lora-rank 16 \
  --max-model-len 32768 --gpu-memory-utilization 0.90 --port "$PORT"
