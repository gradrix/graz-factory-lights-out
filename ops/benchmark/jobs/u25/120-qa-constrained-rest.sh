# eta_min: 420
# Stage 1b: QA on every other registered model. If stage 1a passed, with constrained verdicts (s1-constrained, the new
# QA standard); if it failed, the models the screen never measured (tier B, and seed-oss after its context fix) still
# get QA with the screen's json_object verdicts (s1-qa-new), so tier B is never left out because a gate failed.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
fails=0
if ls $Q/done/110-*.sh >/dev/null 2>&1; then
  OUT=~/rolebench/u25/s1-constrained; CFG=$Q/configs/constrained.json
  models=$(for m in $(registry_models); do case $m in gpt-oss-20b|qwen4-35b) ;; *) echo $m;; esac; done)
else
  OUT=~/rolebench/u25/s1-qa-new; CFG=$HOME/rolebench/base.json
  models="$(registry_models B) seed-oss-36b"
fi
echo "QA in $OUT: $models"
for m in $models; do run_role $OUT qa $m $CFG $(role_args qa) || fails=$((fails+1)); done
(cd $CODE && python3 ops/benchmark/standings.py qa $OUT)
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
