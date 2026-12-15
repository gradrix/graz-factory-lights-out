#!/bin/bash
# vLLM trial for qwen4-35b on the rig's RTX 5090 (2026-12-15, docs/operations.md "vLLM trial").
# Serves Qwen4-35B-A3B NVFP4 (local-inference-lab, ModelOpt mixed precision, ~/llm-models/qwen4-35b-nvfp4) with vLLM
# in place of the llama.cpp router, on the same port, model name and key, so the skills lab relay and Pi work unchanged;
# measures what the router was measured on (parallel_bench.py levels 1-4, long contexts, three and four ~100k prompts at
# once, one Pi trial through cell.sh) and always starts the router again at the end.
# Run on the rig under a GPU lease:  gpu-lease run --name vllm-trial --class factory -- bash vllm_trial.sh [CONFIG...]
# CONFIG: mtp1 (default), mtp3, nomtp. Each config starts vLLM once and runs the benchmark; the first also runs the
# long-context, overflow and Pi checks. Results in ~/vllm-trial/<time>/.
set -u
CODE=$(cd "$(dirname "$0")/../.." && pwd)
# tag qwen4 (2026-12-04) cannot load this build: its MXFP8 lm_head has weight scales that image does not know
# (2026-12-15); nightly of 2026-12-15 by default, VLLM_IMAGE to try another.
IMG=${VLLM_IMAGE:-vllm/vllm-openai@sha256:dcf6956985060928409ca5a818d8de1a0e40a3c907231ed7ebab1806f15e31e2}
MODEL_DIR=${VLLM_MODEL_DIR:-$HOME/llm-models/qwen4-35b-nvfp4}
KEYF=$HOME/.local/state/gflo-router/api-key
OUT=$HOME/vllm-trial/$(date +%Y%m%d-%H%M)
GMU=${VLLM_GMU:-0.93}
mkdir -p "$OUT" "$HOME/.cache/vllm-trial"
log() { echo "$(date +%T) $*" | tee -a "$OUT/trial.log"; }
smi() { /usr/lib/wsl/lib/nvidia-smi --query-gpu=memory.used,power.draw --format=csv,noheader; }

restore() {
  docker logs gflo-vllm-trial > "$OUT/vllm-last.log" 2>&1
  docker rm -f gflo-vllm-trial > /dev/null 2>&1
  rm -f "$OUT/env"
  log "router start"
  docker start gflo-router > /dev/null
  local key; key=$(cat "$KEYF")
  for _ in $(seq 60); do
    curl -s -m 5 -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $key" http://127.0.0.1:18000/v1/models | grep -q 200 && break
    sleep 5
  done
  curl -s -m 600 -H "Authorization: Bearer $key" -H 'Content-Type: application/json' http://127.0.0.1:18000/v1/chat/completions \
    -d '{"model":"qwen4-35b","max_tokens":200,"ignore_eos":true,"messages":[{"role":"user","content":"Count."}],"chat_template_kwargs":{"enable_thinking":false}}' \
    | jq -c '{router_back: .timings.predicted_per_second}' | tee -a "$OUT/trial.log"
  log "router back, GPU $(smi)"
}
trap restore EXIT

start_vllm() {  # $1 config name
  local spec=()
  case $1 in
    mtp1) spec=(--speculative-config '{"method":"mtp","num_speculative_tokens":1}') ;;
    mtp3) spec=(--speculative-config '{"method":"mtp","num_speculative_tokens":3,"index_share_for_mtp_iteration":true}') ;;
    nomtp) ;;
    *) log "unknown config $1"; return 1 ;;
  esac
  docker rm -f gflo-vllm-trial > /dev/null 2>&1
  (umask 077; printf 'VLLM_API_KEY=%s\n' "$(cat "$KEYF")" > "$OUT/env")
  local began=$SECONDS
  # Settings: the vLLM recipe for Qwen4-35B-A3B (prefix caching, NVFP4 KV cache with an FP8 indexer cache, qwen4 tool
  # and reasoning parsers, MTP) with the single-RTX-5090 values from discuss.vllm.ai/t/3281 (ModelOpt mixed NVFP4,
  # fixed KV pool, BF16 SSM state, watermark 0.05); context 262144 as the router; at most 8 sequences (lab + factory);
  # 8192-token prefill chunks for few long prompts; memory share 0.93: under WSL CUDA sees 29.98 of 31.82 GiB free
  # with nothing loaded (0.95 failed at start, 2026-12-15). The Python frontend: the Rust one (VLLM_USE_RUST_FRONTEND)
  # ignores --enable-auto-tool-choice, and Pi needs tool calls.
  docker run -d --name gflo-vllm-trial --gpus all --ipc=host --ulimit memlock=-1:-1 -p 127.0.0.1:18000:8000 \
    --env-file "$OUT/env" -e HF_HUB_OFFLINE=1 -e VLLM_NO_USAGE_STATS=1 \
    -e VLLM_ENGINE_READY_TIMEOUT_S=3600 \
    -v "$MODEL_DIR:/model:ro" -v "$HOME/.cache/vllm-trial:/root/.cache" "$IMG" \
    --model /model --served-model-name qwen4-35b --host 0.0.0.0 --port 8000 --trust-remote-code \
    --quantization modelopt_mixed --tensor-parallel-size 1 --gpu-memory-utilization "$GMU" \
    --max-model-len 262144 --max-num-seqs 8 --max-num-batched-tokens 8192 \
    --enable-prefix-caching --watermark 0.05 --disable-extensible-kv-cache --mamba-ssm-cache-dtype bfloat16 \
    --kv-cache-dtype nvfp4 --attention-config.indexer_kv_dtype fp8 \
    --enable-auto-tool-choice --tool-call-parser qwen4 --reasoning-parser qwen4 "${spec[@]}" > /dev/null
  local key; key=$(cat "$KEYF")
  while :; do
    if ! docker ps -q -f name=gflo-vllm-trial | grep -q .; then
      docker logs gflo-vllm-trial > "$OUT/vllm-$1.log" 2>&1
      log "$1: vLLM exited at start (log vllm-$1.log)"; tail -20 "$OUT/vllm-$1.log" | tee -a "$OUT/trial.log"; return 1
    fi
    curl -s -m 5 -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $key" http://127.0.0.1:18000/v1/models | grep -q 200 && break
    [ $((SECONDS - began)) -gt 3600 ] && { log "$1: not ready after an hour"; return 1; }
    sleep 10
  done
  docker logs gflo-vllm-trial > "$OUT/vllm-$1.log" 2>&1
  log "$1: ready after $((SECONDS - began)) s, GPU $(smi)"
  grep -i -E "KV cache size|maximum concurrency|model weights took|memory profiling|cuda graph|attention backend" \
    "$OUT/vllm-$1.log" | cut -c1-250 | tee -a "$OUT/trial.log"
}

bench() {  # $1 config name
  log "$1: parallel_bench levels 1-4 (12k context, 3 turns, 600 tokens)"
  python3 "$CODE/ops/skilllab/parallel_bench.py" --levels 1,2,3,4 2>&1 | tee "$OUT/bench-$1.jsonl" | tee -a "$OUT/trial.log"
  log "$1: GPU $(smi)"
}

long_checks() {
  log "long contexts: one 100k prompt, then 3 and 4 at once (each ~100k + 2000 generated)"
  for n in 1 3 4; do
    python3 - "$CODE" "$n" <<'PY' 2>&1 | tee -a "$OUT/trial.log"
import json, random, sys, threading, time
sys.path.insert(0, sys.argv[1] + '/ops/skilllab')
import parallel_bench as pb
n, out = int(sys.argv[2]), {}
def one(i):
    rng = random.Random(500 + 10 * n + i)
    msgs = [{'role': 'user', 'content': f'Session {n}-{i} {rng.random()}: ' + pb.filler(134000, rng) + '\nSummarize.'}]
    t0 = time.time()
    try:
        r = pb.call('qwen4-35b', msgs, 2000)
        gen_s = r['end'] - r['first']
        out[i] = dict(prompt=r['prompt'], gen=r['gen'], first_s=round(r['first'] - t0, 1),
                      decode_tok_s=round(r['gen'] / gen_s, 1) if gen_s > 0 else None, total_s=round(r['end'] - t0, 1))
    except Exception as e:
        out[i] = dict(error=f'{type(e).__name__}: {e} {getattr(e, "read", lambda: b"")()[:200]!r}')
ts = [threading.Thread(target=one, args=(i,)) for i in range(n)]
[t.start() for t in ts]; [t.join() for t in ts]
print(json.dumps({'at_once': n, 'runs': [out[i] for i in sorted(out)]}))
PY
  done
  docker logs --since 30m gflo-vllm-trial 2>&1 | grep -i -c "preempt" | sed 's/^/preemption log lines: /' | tee -a "$OUT/trial.log"
}

pi_trial() {
  log "Pi trial: alterlab-networkx, 2 runs, through cell.sh and the relay"
  echo task_alterlab-networkx_7aphpv6f > "$OUT/task.txt"
  SKILLS_CLASS=factory SKILLS_RELAY_PORT=18109 bash "$CODE/ops/skilllab/cell.sh" --arm none --tasks "$OUT/task.txt" \
    --out "$HOME/skills-lab/runs/_vllm-trial" --k 2 >> "$OUT/pi-cell.log" 2>&1
  for r in $(find "$HOME/skills-lab/runs/_vllm-trial/jobs" -mindepth 3 -maxdepth 3 -name result.json); do
    jq -c '{trial: .trial_name[-8:], reward: .verifier_result.rewards, error: .exception_info.exception_type,
            input: .agent_result.n_input_tokens, output: .agent_result.n_output_tokens,
            run: [.agent_execution.started_at[11:19], .agent_execution.finished_at[11:19]]}' "$r" | tee -a "$OUT/trial.log"
  done
  jq -r 'select(.status) | .status' "$HOME/skills-lab/runs/_vllm-trial/calls.jsonl" | sort | uniq -c | sed 's/^/relay calls /' | tee -a "$OUT/trial.log"
}

log "trial start: GPU $(smi); configs ${*:-mtp1}"
docker stop gflo-router > /dev/null && log "router stopped, GPU $(smi)"
first=1
for config in "${@:-mtp1}"; do
  start_vllm "$config" || continue
  bench "$config"
  if [ $first = 1 ]; then long_checks; pi_trial; first=0; fi
done
log "trial done"
