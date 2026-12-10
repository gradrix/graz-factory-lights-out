# eta_min: 2
# Stage 2c, CPU only: grade every distinct coder patch on the rig with its task's hidden tests and keep them as QA items
# (qa_items.py harvest; about 2 minutes a patch, ~2 h for the screen's runs). It runs beside the GPU jobs, at low
# priority, and writes $Q/harvest.done or $Q/harvest.failed; job 135 waits for one of them.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
rm -f $Q/harvest.done $Q/harvest.failed
(cd $CODE && setsid nohup nice -n 15 sh -c "python3 ops/benchmark/qa_items.py harvest ~/gflo-bench ~/rolebench/qa-real ~/rolebench ~/gflo-bench/runs > $Q/logs/harvest.log 2>&1 && touch $Q/harvest.done || touch $Q/harvest.failed" < /dev/null > /dev/null 2>&1 &)
echo "harvest started in the background: $Q/logs/harvest.log"
