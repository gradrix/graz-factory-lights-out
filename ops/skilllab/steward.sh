#!/usr/bin/env bash
# Skills-lab steward on acer (unit 31), run by the user timer gflo-skills (every 15 min):
#   0. ships this checkout's commit (the deploy checkout ~/gflo-live holds only pushed commits) to the rig as
#      ~/skills-lab/code-<sha> and points ~/skills-lab/code at it; the runner picks it up at its next action;
#      the view is reinstalled when anything under ops/skilllab or ops/skills changed (Studio is served by the view too;
#      until 2026-12-15 a studio.py fix was not picked up);
#   1. keeps ops/skilllab/runner.sh alive on the rig, the main one and the build lane (unless ~/skills-lab/STOP exists);
#   2. stages a fresh hosted login for the judge when the runner asks (LAB/state/needs-auth), with
#      ops/controller/hosted_auth.sh (access token only, never the refresh capability);
#   3. pings the phone once per new published skill (promotions.jsonl), the factory's "done" rule;
#   4. pings the phone once per trial-setup health alert (LAB/state/health-alert, written by cell.sh).
#   5. runs checkpoint.py on the rig and pings once per new problem (failing runs, stalled cells, no progress,
#      planner errors, low disk, a stopped screen chain), every 12 h while any lasts, and once when all clear.
# Environment: GFLO_RIG (default monster-gaming-pc.lan), GFLO_NTFY_URLS, GFLO_NTFY_TOPIC, GFLO_NTFY_TOKEN_FILE.
set -uo pipefail
REPO=$(cd "$(dirname "$0")/../.." && pwd)
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
STATE=${GFLO_SKILLS_STATE:-$HOME/.local/state/gflo-skills}
NTFY_URLS=${GFLO_NTFY_URLS:-https://ntfy.lmgx.site}
NTFY_TOPIC=${GFLO_NTFY_TOPIC:-homelab-alerts}
NTFY_TOKEN_FILE=${GFLO_NTFY_TOKEN_FILE:-$HOME/.config/gflo/ntfy-token}
mkdir -p "$STATE"
log() { echo "$(date -Is) $*" >> "$STATE/steward.log"; }
rig() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$RIG" "$@"; }

rig true 2>/dev/null || { log "rig unreachable"; exit 0; }
sha=$(git -C "$REPO" rev-parse --short HEAD)
deployed=$(rig 'basename "$(readlink ~/skills-lab/code)"' 2>/dev/null)
if [ "$deployed" != "code-$sha" ]; then
  git -C "$REPO" archive HEAD | rig "mkdir -p ~/skills-lab/code-$sha && tar -x -C ~/skills-lab/code-$sha && (cd ~/skills-lab/code-$sha && bash tests/skilllab_cleanup.sh) && ln -sfn ~/skills-lab/code-$sha ~/skills-lab/code" &&
    log "rig code $deployed -> code-$sha" || { log "shipping or relay smoke test failed for $sha"; exit 1; }
  if [ -n "$(git -C "$REPO" diff --name-only "${deployed#code-}" HEAD -- ops/skilllab ops/skills 2>/dev/null || echo changed)" ]; then
    "$REPO/ops/skilllab/view_install.sh" >> "$STATE/steward.log" 2>&1 && log "view reinstalled"
  fi
  # Keep the five newest snapshots plus any still referenced by retained trials.
  rig 'bash -s' <<'KEEP' || log "snapshot cleanup skipped"
set -eu
cd ~/skills-lab
shopt -s nullglob
cells=(runs/*/cell.json)
pins=$(jq -r '.code // empty' "${cells[@]}" </dev/null)
while read -r dir; do
  [[ $dir =~ ^code-[0-9a-f]{7,40}$ && ! -L $dir ]] || continue
  [[ $dir != "$(basename "$(readlink -f code)")" ]] || continue
  grep -Fxq "$dir" <<<"$pins" || rm -rf -- "$dir"
done < <(ls -dt code-* | tail -n +6)
KEEP
fi
for lane in "" build; do  # the main runner and the build lane (ops/skilllab/tasks/build experiments)
  rig "L=~/skills-lab; P=\$L/runner${lane:+-$lane}.pid; [ -e \$L/STOP ] && exit 0; [ -s \$P ] && kill -0 \$(cat \$P) 2>/dev/null && exit 0
       SKILLS_LANE=$lane setsid nohup bash \$L/code/ops/skilllab/runner.sh >/dev/null 2>&1 < /dev/null & echo started" | grep -q started &&
    log "runner${lane:+ $lane} started"
done

if rig 'test -e ~/skills-lab/state/needs-auth'; then
  if MIN_TTL=3600 "$REPO/ops/controller/hosted_auth.sh" "$RIG" "/home/gradrix/skills-lab/state/hosted-auth.json" >> "$STATE/steward.log" 2>&1; then
    log "judge login staged"
  else
    log "judge login could not be staged (owner login expired?)"
  fi
fi

seen=$(cat "$STATE/promotions-seen" 2>/dev/null || echo 0)
now=$(rig 'wc -l < ~/skills-lab/promotions.jsonl 2>/dev/null || echo 0')
if [ "${now:-0}" -gt "$seen" ]; then
  new=$(rig "tail -n +$((seen + 1)) ~/skills-lab/promotions.jsonl" | jq -r '.skill' | paste -sd, -)
  token=$(cat "$NTFY_TOKEN_FILE" 2>/dev/null) && for url in $NTFY_URLS; do
    curl -fsS -m 20 -H "Authorization: Bearer $token" -H "Title: Skill published: $new" -H "Tags: factory" \
      -H "Click: https://github.com/gradrix/skills" --data-binary "Measured better than no skill on held-out tasks; see EVIDENCE.md." \
      "$url/$NTFY_TOPIC" >/dev/null && break
  done
  echo "$now" > "$STATE/promotions-seen"; log "published: $new"
fi

# 4. a broken trial setup (cell.sh: a task three times without a model answer) pings the phone once per alert
alert=$(rig 'cat ~/skills-lab/state/health-alert 2>/dev/null')
if [ -n "$alert" ] && [ "$alert" != "$(cat "$STATE/health-alert-seen" 2>/dev/null)" ]; then
  token=$(cat "$NTFY_TOKEN_FILE" 2>/dev/null) && for url in $NTFY_URLS; do
    curl -fsS -m 20 -H "Authorization: Bearer $token" -H "Title: Skills lab: trial setup broken" -H "Tags: warning" \
      -H "Click: https://skills.ts.vpn.lmgx.site/" --data-binary "$alert" "$url/$NTFY_TOPIC" >/dev/null && break
  done
  echo "$alert" > "$STATE/health-alert-seen"; log "health alert: $alert"
fi

# 5. checkpoint (ops/skilllab/checkpoint.py): failing runs, stalled cells, no progress, planner errors, low disk, a
#    stopped screen chain. Ping once per new problem, a reminder every 12 h while any lasts, once when all clear.
ping() {  # title, body, tags
  token=$(cat "$NTFY_TOKEN_FILE" 2>/dev/null) && for url in $NTFY_URLS; do
    curl -fsS -m 20 -H "Authorization: Bearer $token" -H "Title: $1" -H "Tags: $3" \
      -H "Click: https://skills.ts.vpn.lmgx.site/" --data-binary "$2" "$url/$NTFY_TOPIC" >/dev/null && break
  done
}
if found=$(rig 'cd ~/skills-lab/code/ops/skilllab && python3 checkpoint.py' 2>>"$STATE/steward.log"); then
  keys=$(jq -r .key <<<"$found" | sort | paste -sd' ' -)
  old=$(cat "$STATE/checkpoint-keys" 2>/dev/null)
  last=$(cat "$STATE/checkpoint-pinged" 2>/dev/null || echo 0)
  fresh=$(comm -23 <(tr ' ' '\n' <<<"$keys" | grep .) <(tr ' ' '\n' <<<"$old" | grep . | sort))
  if [ -n "$keys" ] && { [ -n "$fresh" ] || [ $(( $(date +%s) - last )) -gt 43200 ]; }; then
    ping "Skills lab: $(wc -l <<<"$found") problem(s)" "$(jq -r .text <<<"$found")" warning
    date +%s > "$STATE/checkpoint-pinged"; log "checkpoint: $keys"
  elif [ -z "$keys" ] && [ -n "$old" ]; then
    ping "Skills lab: all clear" "Earlier problems are gone: $old" white_check_mark
    log "checkpoint: all clear"
  fi
  echo "$keys" > "$STATE/checkpoint-keys"
else
  log "checkpoint could not run"
fi

# Poll independently of long cells. The watcher serializes checks and enforces its six-hour interval.
rig "cd ~/skills-lab/code/ops/skilllab && timeout 180 python3 upstream.py check >/dev/null" 2>>"$STATE/steward.log" || log "upstream check failed"
