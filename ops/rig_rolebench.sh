#!/bin/sh
# Role benchmark on the rig (docs/operations.md, "Role benchmark"): snapshot HEAD to ~/gflo-mm/<rev>, then run
# ops/benchmark/rolebench.py there in the background with GFLO_CODE set, so OUT is bound to this commit.
#   ops/rig_rolebench.sh NAME --role coder --models A,B --skills none,sflo,matt [--items screen|pilot|all]
# Results: ~/rolebench/NAME (report.md, summary.json; log run.log there). Rerun the same command at the same commit
# to resume. Needs the router up (python3 ops/serve.py up) and ~/rolebench/base.json (BASE config) on the rig.
set -eu
rig=${GFLO_RIG:-monster-gaming-pc.lan}
name=${1:?usage: ops/rig_rolebench.sh NAME --role ROLE --models LIST --skills LIST [--items SUBSET]}
shift
git diff --quiet HEAD -- || { echo "uncommitted changes: rig-rolebench runs committed HEAD only; commit first"; exit 1; }
rev=$(git rev-parse --short HEAD)
busy=$(ssh "$rig" 'ps -eo pid,cmd | grep -E "python3 -m gflo|ops/delivery/drive.py|ops/benchmark/(gate|rolebench).py" | grep -v grep' || true)
if [ -n "$busy" ]; then echo "model slot in use on $rig:"; echo "$busy"; exit 1; fi
git archive --format=tar HEAD | ssh "$rig" "mkdir -p ~/gflo-mm/$rev && tar -x -C ~/gflo-mm/$rev"
out="\$HOME/rolebench/$name"
ssh "$rig" "mkdir -p $out && cd ~/gflo-mm/$rev && GFLO_CODE=$rev nohup sh -c 'python3 ops/benchmark/rolebench.py run $out \
  --bench ~/gflo-bench --config ~/rolebench/base.json $* && python3 ops/benchmark/rolebench.py report $out' \
  >> $out/run.log 2>&1 < /dev/null &"
echo "started on $rig: code $rev, results in ~/rolebench/$name (run.log, report.md)"
