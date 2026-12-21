#!/bin/bash
# qwen4-35b in vLLM on the rig (2026-12-15, docs/operations.md "vLLM"): the model server in place of the llama.cpp
# router, same port (127.0.0.1:18000) and key. Served as qwen4-35b-nvfp4 (the lab's name: results of this
# quantization stay apart from the llama.cpp GGUF ones) and as qwen4-35b (the factory's name, unchanged).
# Settings and their measurements: the trial table in docs/operations.md.
#   vllm_serve.sh up      create the container gflo-vllm (restarts with Docker) and wait until it answers
#   vllm_serve.sh down    remove it
#   vllm_serve.sh guard   (re)start gflo-vllm-guard (ops/gpu/vllm_guard.py): stops vLLM while an image job holds the
#                         GPU and starts it again afterwards; runs from a copy in ~/.local/share/gflo-vllm, started at boot
set -u
IMG=${VLLM_IMAGE:-vllm/vllm-openai@sha256:dcf6956985060928409ca5a818d8de1a0e40a3c907231ed7ebab1806f15e31e2}  # nightly 2026-12-15
MODEL_DIR=${VLLM_MODEL_DIR:-$HOME/llm-models/qwen4-35b-nvfp4}   # local-inference-lab NVFP4, commit 79ff2f5
KEYF=$HOME/.local/state/gflo-router/api-key
ENVF=$HOME/.local/state/gflo-vllm/env
NAME=gflo-vllm

up() {
  docker rm -f "$NAME" > /dev/null 2>&1
  mkdir -p "$(dirname "$ENVF")" "$HOME/.cache/vllm-trial"
  (umask 077; printf 'VLLM_API_KEY=%s\n' "$(cat "$KEYF")" > "$ENVF")
  # MTP with 3 draft tokens: fastest at 1-4 streams in the trial (344 tok/s alone, 784 in total at 4).
  # Memory share 0.93. The cache is shared across all sequences. Python frontend: the Rust one ignores tool choice.
  docker run -d --name "$NAME" --restart unless-stopped --gpus all --ipc=host --ulimit memlock=-1:-1 \
    -p 127.0.0.1:18000:8000 --env-file "$ENVF" -e HF_HUB_OFFLINE=1 -e VLLM_NO_USAGE_STATS=1 \
    -e VLLM_ENGINE_READY_TIMEOUT_S=3600 \
    -v "$MODEL_DIR:/model:ro" -v "$HOME/.cache/vllm-trial:/root/.cache" "$IMG" \
    --model /model --served-model-name qwen4-35b-nvfp4 qwen4-35b --host 0.0.0.0 --port 8000 --trust-remote-code \
    --quantization modelopt_mixed --tensor-parallel-size 1 --gpu-memory-utilization "${VLLM_GMU:-0.93}" \
    --max-model-len 524288 --max-num-seqs 8 --max-num-batched-tokens 8192 --long-prefill-token-threshold 2304 \
    --enable-prefix-caching --watermark 0.05 --disable-extensible-kv-cache --mamba-ssm-cache-dtype bfloat16 \
    --kv-cache-dtype nvfp4 --attention-config.indexer_kv_dtype fp8 \
    --enable-auto-tool-choice --tool-call-parser qwen4 --reasoning-parser qwen4 \
    --speculative-config '{"method":"mtp","num_speculative_tokens":3,"index_share_for_mtp_iteration":true}' > /dev/null
  local key began=$SECONDS; key=$(cat "$KEYF")
  until curl -s -m 5 -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $key" http://127.0.0.1:18000/v1/models | grep -q 200; do
    docker ps -q -f name="^$NAME$" | grep -q . || { echo "$NAME exited:"; docker logs "$NAME" 2>&1 | grep -E "Error" | tail -3; return 1; }
    [ $((SECONDS - began)) -gt 3600 ] && { echo "$NAME not ready after an hour"; return 1; }
    sleep 10
  done
  echo "$NAME ready after $((SECONDS - began)) s"
}

guard() {
  local here dest=$HOME/.local/share/gflo-vllm
  here=$(cd "$(dirname "$0")/../gpu" && pwd)
  mkdir -p "$dest" && cp "$here/vllm_guard.py" "$here/lease.py" "$dest/"
  # a transient user unit (like gflo-flow): no systemctl daemon-reload, which would cut containers off the GPU
  systemctl --user stop gflo-vllm-guard 2> /dev/null; systemctl --user reset-failed gflo-vllm-guard 2> /dev/null
  systemd-run --user --unit gflo-vllm-guard --property=Restart=always --property=RestartSec=5 \
    /usr/bin/python3 "$dest/vllm_guard.py" > /dev/null
  local line="@reboot sleep 60 && systemd-run --user --unit gflo-vllm-guard --property=Restart=always --property=RestartSec=5 /usr/bin/python3 $dest/vllm_guard.py # gflo-vllm-guard"
  { crontab -l 2> /dev/null | grep -v '# gflo-vllm-guard$'; echo "$line"; } | crontab -
  systemctl --user is-active gflo-vllm-guard
}

case ${1:-} in
  up) up && guard ;;
  down) docker rm -f "$NAME" ;;
  guard) guard ;;
  *) echo "usage: $0 up|down|guard" >&2; exit 2 ;;
esac
