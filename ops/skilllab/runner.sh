#!/usr/bin/env bash
# Skills-lab runner on the rig (unit 31): carries out labplan.py's actions one at a time, forever.
#   cell     cell.sh (blocks; under a batch GPU lease through the relay)
#   judge    judge.py grade once a fresh hosted login is staged at LAB/state/hosted-auth.json (the steward on acer
#            stages it when LAB/state/needs-auth appears); its calls are capped per round
#   promote  labplan.py promote with the skills clone LAB/skills (deploy key LAB/state/forgejo-skills), pushed to Forgejo,
#            which mirrors to GitHub
#   wait / idle / done: sleep
# Stop: touch LAB/STOP (checked between actions). Log: LAB/runner.log. Started and kept alive by steward.sh.
# Lanes: SKILLS_LANE=build runs only the experiments of lane build (pid file LAB/runner-build.pid), next to the main
# runner (lane "", LAB/runner.pid); both take GPU leases per task, so their cells interleave instead of queueing.
set -u
CODE=$(cd "$(dirname "$0")/../.." && pwd)
LAB=${SKILLS_LAB:-$HOME/skills-lab}
PY="python3 $CODE/ops/skilllab"
LANE=${SKILLS_LANE:-}
export SKILLS_RELAY_PORT=${SKILLS_RELAY_PORT:-$([ -n "$LANE" ] && echo 18101 || echo 18100)}  # one relay per lane
PID=$LAB/runner${LANE:+-$LANE}.pid
log() { echo "$(date '+%F %T')${LANE:+ [$LANE]} $*" >> "$LAB/runner.log"; }
echo $$ > "$PID"
log "runner start (code $(basename "$(readlink -f "$CODE")"))"
while [ ! -e "$LAB/STOP" ]; do
  # the build lane also watches the skill sources (upstream.json) and queues a rerun when a watched skill changed
  [ "$LANE" = build ] && { $PY/upstream.py --lab "$LAB" check > /dev/null 2>> "$LAB/runner.log" || log "upstream check failed"; }
  action=$($PY/labplan.py --lab "$LAB" next --lane "$LANE" 2>>"$LAB/runner.log") || { log "plan failed"; sleep 300; continue; }
  kind=$(jq -r .action <<<"$action")
  case $kind in
    cell)
      log "cell $(jq -c '{split, arm, out}' <<<"$action")"
      snapshot=$(jq -r '.snapshot // ""' <<<"$action")
      cell_code=$(readlink -f "$CODE")
      if [ -n "$snapshot" ]; then
        if [[ ! $snapshot =~ ^code-[0-9a-f]{7,40}$ ]] || [ -L "$LAB/$snapshot" ] || [ ! -f "$LAB/$snapshot/ops/skilllab/cell.sh" ]; then
          log "missing or invalid cell snapshot $snapshot; restore it before resuming"
          sleep 300
          continue
        fi
        cell_code=$LAB/$snapshot
      fi
      skills=(); [ "$(jq -r '.skills // ""' <<<"$action")" ] && skills=(--skills "$(jq -r .skills <<<"$action")")
      [ "$(jq -r '.suite // ""' <<<"$action")" ] && skills+=(--suite "$(jq -r .suite <<<"$action")")
      [ "$(jq -r '.model // ""' <<<"$action")" ] && skills+=(--model "$(jq -r .model <<<"$action")")
      if bash "$cell_code/ops/skilllab/cell.sh" --arm "$(jq -r .arm <<<"$action")" --tasks "$(jq -r .tasks <<<"$action")" \
        --out "$(jq -r .out <<<"$action")" --k "$(jq -r .k <<<"$action")" "${skills[@]}" >> "$LAB/runner.log" 2>&1; then
        log "cell completed"
      else
        rc=$?; if [ "$rc" = 76 ]; then log "cell stopped: setup broken (state/health-alert); retry in 1 h"; sleep 3600
          else log "cell stopped (exit $rc); it resumes after a pause"; sleep 300; fi
      fi
      ;;
    propose)
      log "propose $(jq -c '{experiment, generation}' <<<"$action")"
      cls=$(SKILLS_CLASS= bash -c "source <(sed -n '/^lease_class()/,/^}/p' '$CODE/ops/skilllab/cell.sh'); lease_class")
      "${GPU_LEASE_BIN:-$HOME/.local/bin/gpu-lease}" run --name "skills:propose" --class "${cls:-batch}" -- \
        $PY/skillexplore.py --lab "$LAB" propose --experiment "$(jq -r .experiment <<<"$action")" >> "$LAB/runner.log" 2>&1 ||
        { log "propose failed; retry after a pause"; sleep 600; }
      ;;
    judge)
      auth=$LAB/state/hosted-auth.json
      if [ ! -s "$auth" ] || [ $(( $(date +%s) - $(stat -c %Y "$auth") )) -gt 3000 ]; then
        touch "$LAB/state/needs-auth"; log "judge waits for a staged login"; sleep 300; continue
      fi
      rm -f "$LAB/state/needs-auth"
      log "judge $(jq -c '{experiment, arms}' <<<"$action")"
      mapfile -t jobs < <(jq -r '.jobs[]' <<<"$action")  # cells' jobs roots; judge.py finds the job directories
      mapfile -t rows < <(jq -r '.rows[]' <<<"$action")
      ( cd "$CODE" && GFLO_CODEX_AUTH=$auth PATH=$HOME/.local/share/gflo/codex/0.177.3/bin:$PATH \
          $PY/judge.py grade "${jobs[@]}" --suite "$(jq -r .suite <<<"$action")" --rows "${rows[@]}" \
          --out "$(jq -r .out <<<"$action")" --max 150 ) >> "$LAB/runner.log" 2>&1
      rc=$?
      if [ "$rc" = 75 ]; then  # every call failed (usage limit, expired login): retry in an hour, round not spent
        log "judge graded nothing; retry in 1 h"; sleep 3600; continue
      fi
      date -Is >> "$(jq -r .rounds <<<"$action")"  # a round the judge really ran (labplan.py allows three)
      ;;
    promote)
      arm=$(jq -r .arm <<<"$action"); experiment=$(jq -r .experiment <<<"$action")
      log "promote $arm ($experiment)"
      export GIT_SSH_COMMAND="ssh -i $LAB/state/forgejo-skills -o IdentitiesOnly=yes"
      [ -d "$LAB/skills/.git" ] || git clone -q ssh://git@git.ts.vpn.lmgx.site:2222/gradrix/skills.git "$LAB/skills" >> "$LAB/runner.log" 2>&1
      git -C "$LAB/skills" pull -q --rebase origin main >> "$LAB/runner.log" 2>&1 || true
      git -C "$LAB/skills" config user.name "skills lab"; git -C "$LAB/skills" config user.email "skills-lab@users.noreply.github.com"
      $PY/labplan.py --lab "$LAB" promote "$arm" --experiment "$experiment" --repo "$LAB/skills" --private-terms "$LAB/state/private-terms.txt" \
        --push --code "$(basename "$(readlink -f "$CODE")")" >> "$LAB/runner.log" 2>&1 || log "promote $arm failed"
      ;;
    idle)
      if jq -e 'any(.blocked[]?; contains("different snapshots"))' <<<"$action" >/dev/null; then
        log "snapshot conflict $(jq -c .blocked <<<"$action")"
      fi
      sleep 600 ;;
    *) sleep 600 ;;  # idle: nothing to do, or every experiment waits for another one
  esac
done
log "runner stop (STOP file)"
