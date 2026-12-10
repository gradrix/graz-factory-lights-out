# eta_min: 840
# Stage 1e (step 3): publisher sampling with three seeds (repeats) on the leaders of each cheap role, against greedy.
# Leaders: up to 4 per role from the standings so far (QA from the constrained run if stage 1a passed, else the screen).
# Decision rule for the plan, per model: `standings.py ROLE sampled-1 sampled-2 sampled-3 --against MODEL BASE` (BASE: the
# OUT holding the model's current cell without sampling: s1-devstral, s1-tierb or s1-qa-fit for the models rerun there,
# else the screen) has a 90% lower bound > 0 to adopt sampling, an upper bound < 0 to reject it, otherwise undecided (more seeds).
# For researcher and orchestrator the base is the server's default sampling
# (not greedy): those requests never set a temperature.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
if ls $Q/done/110-*.sh >/dev/null 2>&1; then QA_OUTS=$HOME/rolebench/u25/s1-constrained; QA_KEYS='constrained=true'
else QA_OUTS="$HOME/rolebench/u06 $HOME/rolebench/u25/s1-qa-fit"; QA_KEYS='constrained=false'; fi
fails=0
for r in qa researcher orchestrator; do
  case $r in qa) outs=$QA_OUTS;; *) outs=$(cheap_outs);; esac
  models=$(advance $r 4 $outs)
  [ -n "$models" ] || { echo "$r: no leaders"; fails=$((fails+1)); continue; }
  echo "$r leaders: $models"
  for seed in 1 2 3; do
    if [ $r = qa ]; then CFG=$(base_config sampled-qa-$seed 'sampling="recommended"' "seed=$seed" "$QA_KEYS")
    else CFG=$(base_config sampled-$seed 'sampling="recommended"' "seed=$seed"); fi
    for m in $models; do run_role ~/rolebench/u25/s1-sampled-$seed $r $m $CFG $(role_args $r) || fails=$((fails+1)); done
  done
  (cd $CODE && python3 ops/benchmark/standings.py $r ~/rolebench/u25/s1-sampled-1 ~/rolebench/u25/s1-sampled-2 ~/rolebench/u25/s1-sampled-3)
done
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
