# eta_min: 2
# Stage 0b: serve the new registry (tier B models; sampling notes) from the pinned code. Restarts the router, so it runs
# only after the screen has finished (job 100).
CODE=__CODE__
ls ${GFLO_QUEUE:-$HOME/rolebench/queue}/done/100-*.sh >/dev/null 2>&1 || { echo "screen not finished"; exit 1; }
cd $CODE && python3 ops/serve.py up && python3 ops/serve.py status
