# eta_min: 20
# Stage 1b', after job 120 was stopped: tier B was served with n-gpu-layers 99, which switches llama.cpp's fit off, so
# gpt-oss-120b spilled out of VRAM and read prompts at 82 tokens/s (every review would time out). Serves the corrected
# registry (restart in place, the container stays), then measures each tier B model on a long prompt; jobs 128 and 130
# run only the models in $Q/tierb-ok.txt. Waits for the QA harvest first: it uses the CPU the experts in RAM need.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
rm -f $Q/tierb-ok.txt
for i in $(seq 60); do { [ -f $Q/harvest.done ] || [ -f $Q/harvest.failed ]; } && break; sleep 60; done
wait_yield
gpu_ok || { docker restart gflo-router >/dev/null; sleep 15; gpu_ok || exit 90; }
cd $CODE && python3 ops/serve.py reload || exit 1
since=$(date +%s)
python3 ops/benchmark/serve_probe.py speed $Q/tierb-ok.txt $(registry_models B); rc=$?
docker logs --since $since gflo-router 2>&1 | grep -E "failed to fit|no usable GPU found" | cut -c1-200 | tee $Q/logs/127-fit-errors.txt
[ -s $Q/logs/127-fit-errors.txt ] && { echo "GATE FAIL: a model was not fitted to the GPU"; rm -f $Q/tierb-ok.txt; exit 1; }
[ $rc -eq 0 ] || { echo "GATE FAIL: no tier B model is fast enough"; exit 1; }
echo "GATE PASS: $(cat $Q/tierb-ok.txt)"
