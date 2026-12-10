# Stage 1e (step 3): publisher sampling with three seeds (repeats) on the leaders of each cheap role, against greedy.
# Leaders: up to 4 per role from the standings so far. Decision rule for the plan: sampled replaces greedy for a role when
# its mean over seeds is not lower and the paired interval vs greedy does not exclude 0 from below.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
QA_OUTS="$HOME/rolebench/u25/s1-constrained"
for r in qa researcher orchestrator; do
  case $r in qa) outs=$QA_OUTS;; *) outs="$HOME/rolebench/u06 $HOME/rolebench/u25/s1-tierb";; esac
  models=$(advance $r 4 $outs)
  echo "$r leaders: $models"
  for seed in 1 2 3; do
    [ $r = qa ] && CFG=$(base_config sampled-qa-$seed 'sampling="recommended"' "seed=$seed" 'constrained=true') \
                || CFG=$(base_config sampled-$seed 'sampling="recommended"' "seed=$seed")
    for m in $models; do run_role ~/rolebench/u25/s1-sampled-$seed $r $m $CFG $(role_args $r); done
  done
  (cd $CODE && python3 ops/benchmark/standings.py $r ~/rolebench/u25/s1-sampled-1 ~/rolebench/u25/s1-sampled-2 ~/rolebench/u25/s1-sampled-3)
done
