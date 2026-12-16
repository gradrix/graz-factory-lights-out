#!/usr/bin/env bash
# Issue loop (decision 005; protocol docs/factory-protocol.md): runs on acer (trusted controller), user timer
# gflo-issues every 2 minutes. Works on every Forgejo repository with the topic `gflo-factory`, on open issues labelled
# `factory` (the "Ask the factory" template sets it; its dropdown sets the kind when no kind label is given).
# Questions whose thread waits for the factory (no factory reply after the latest owner message) are answered on the
# rig with ops/factory/answer.py, reading the repositories and a live read-only lab view (infra_snapshot.sh, unit 23a).
# Change and app requests are built in the background on the rig (ops/factory/request.py, unit 23c) and end in a
# pull request for the owner to approve. The owner sees plain milestone comments
# (ack, queued, building, reply, stuck) and gets a phone ping only when done or when the factory needs them (decision 005,
# "Owner experience"). Factory comments carry a machine marker (<!-- gflo:KIND -->) so clients (the Forgejo UI, the
# control-plane pane) can read the state without parsing prose. Labels: `working` while it runs, `stuck` on failure,
# `web` = web tools only.
# Usage: issues.sh   Environment: FORGEJO_API, FORGEJO_TOKEN_FILE, GFLO_RIG, GFLO_RIG_HOME, GFLO_FACTORY_MODEL,
# GFLO_IGNORE_BUSY=1 (manual test while a benchmark holds the GPU), GFLO_NTFY_URLS, GFLO_NTFY_TOPIC, GFLO_NTFY_TOKEN_FILE,
# GFLO_INFRA_SNAPSHOT, PROMETHEUS_URL.
set -euo pipefail
# A round that dies says where (2026-12-12: a run folder that had gone ended every round silently with exit 1).
set -E
trap 'LOOP_FAILED="line $LINENO: $BASH_COMMAND"' ERR
trap 'rc=$?; [ "$rc" = 0 ] || echo "$(date -Iseconds) issue loop round failed (exit $rc) at ${LOOP_FAILED:-an unknown command}"; ship_round "$rc"' EXIT
# Observability (unit 30): each round's events (the issue lines it logs, without "running") and a summary (time, exit
# code, where it failed, interventions per issue) go to the rig in one call, ~/factory/loop/{round.json,events.jsonl},
# where the metrics collector (home-lab gflo-metrics.sh) reads them. Events wait locally while the rig is unreachable.
ROUND=0
EVENTS=${GFLO_EVENTS:-${XDG_RUNTIME_DIR:-/tmp}/gflo-issues.events}
INTERVENTIONS_FILE=${GFLO_INTERVENTIONS:-$HOME/.local/state/gflo-issues/interventions.json}
INTERVENTIONS=""  # one {"repo#n": count} per issue seen this round
# An intervention: a comment someone posted for the owner (Claude or Codex, labelled as such), or a hand action
# recorded with `issues.sh --intervention REPO N TEXT`. Deliveries of issues with any intervention count as rescued.
RESCUE_RE='(?i)posted by (claude|codex)|on the owner.s behalf|for the owner\.\)'
ship_round() {
  [ "$ROUND" = 1 ] || return 0
  local summary known
  known=$(cat "$INTERVENTIONS_FILE" 2>/dev/null || echo '{}')
  # per issue {comments: the most seen in its thread, hand: recorded hand actions}; reported as their sum
  known=$(jq -c -n --argjson k "$known" --argjson now "$(printf '%s' "$INTERVENTIONS" | jq -s 'add // {}')" \
    'reduce ($now | to_entries[]) as $e ($k; .[$e.key].comments = ([.[$e.key].comments // 0, $e.value] | max))' 2>/dev/null) || known='{}'
  mkdir -p "$(dirname "$INTERVENTIONS_FILE")" && printf '%s\n' "$known" > "$INTERVENTIONS_FILE"
  summary=$(jq -nc --arg at "$(date -Is)" --argjson rc "$1" --arg failed "${LOOP_FAILED:-}" \
    --argjson iv "$(jq -c 'map_values((.comments // 0) + (.hand // 0))' <<<"$known")" \
    '{at: $at, rc: $rc, failed_at: (if $rc == 0 then null else $failed end), interventions: $iv}')
  { printf '%s\n' "$summary"; cat "$EVENTS" 2>/dev/null; } | timeout 30 ssh -o BatchMode=yes -o ConnectTimeout=10 "$RIG" \
    'mkdir -p ~/factory/loop && read -r s && printf "%s\n" "$s" > ~/factory/loop/round.json.new && mv ~/factory/loop/round.json.new ~/factory/loop/round.json && cat >> ~/factory/loop/events.jsonl && f=~/factory/loop/events.jsonl && { [ $(stat -c %s $f) -lt 4000000 ] || { tail -n 10000 $f > $f.new && mv $f.new $f; }; }' \
    && : > "$EVENTS" || true
}
API=${FORGEJO_API:-https://git.ts.vpn.lmgx.site/api/v1}
TOKEN=$(cat "${FORGEJO_TOKEN_FILE:-$HOME/.local/state/forgejo/gradrix-token}")
TOPIC=${GFLO_TOPIC:-gflo-factory}
BOT=factory
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
RIG_HOME=${GFLO_RIG_HOME:-/home/gradrix}
MODEL=${GFLO_FACTORY_MODEL:-qwen4-35b}  # researcher model until the role comparison picks one
FACTORY_CONFIG=${GFLO_FACTORY_CONFIG:-$RIG_HOME/rolebench/base.json}
GFLO=$(cd "$(dirname "$0")/../.." && pwd)
STATE=${XDG_RUNTIME_DIR:-/tmp}
ERR=$STATE/gflo-issues.err
# a round already running: this one is skipped; a hand action (--intervention, --finish) waits for it instead (2026-12-12:
# two --intervention calls during a round exited silently and were never counted)
exec 9>"$STATE/gflo-issues.lock"
case ${1:-} in --intervention|--finish|--stop) flock -w "${GFLO_HAND_WAIT_S:-900}" 9 || { echo "the issue loop is busy; try again" >&2; exit 1; } ;; *) flock -n 9 || exit 0 ;; esac

api() { curl -sf -H "Authorization: token $TOKEN" -H 'Content-Type: application/json' "$@"; }
as_bot() { api -H "Sudo: $BOT" "$@"; }
rig() { ssh -n -o BatchMode=yes "$RIG" "$@"; }  # -n: never read the caller's stdin
record_release() {  # TARGET RUN COMMIT CHECKS: facts from the trusted delivery controller, not an engine claim
  jq -nc --arg repo "$1" --arg run "$2" --arg commit "$3" --arg checks "$4" \
    '{event:"release",at:(now|floor),repo:$repo,run:$run,outcome:"released",evidence:{commit:$commit,checks:$checks}}' |
    ssh -o BatchMode=yes "$RIG" "mkdir -p $RIG_HOME/factory && cat >> $RIG_HOME/factory/ledger.jsonl" ||
    log "$1 could not retain successful delivery evidence" >&2
}
# one id even when a name was created twice (countdown got 26 of each label, 2026-12-14: the setup ran every round)
label_id() { api "$API/repos/$1/labels?limit=100" | jq -r --arg n "$2" 'first(.[] | select(.name == $n) | .id) // empty'; }
ensure_label() {  # REPO NAME COLOR: create the label only when the repository has none of that name
  [ -n "$(label_id "$1" "$2")" ] || api -X POST "$API/repos/$1/labels" -d "$(jq -n --arg n "$2" --arg c "#$3" '{name: $n, color: $c}')" >/dev/null 2>&1 || true
}
add_label() { as_bot -X POST "$API/repos/$1/issues/$2/labels" -d "{\"labels\":[$(label_id "$1" "$3")]}" >/dev/null || log "$1#$2 could not add label $3"; }
drop_label() { as_bot -X DELETE "$API/repos/$1/issues/$2/labels/$(label_id "$1" "$3")" >/dev/null 2>&1 || true; }
comment() {  # REPO N KIND TEXT: a factory comment with its machine marker
  # a failed post is logged and reported (exit 1), never fatal: one issue must not stop the round for the others
  as_bot -X POST "$API/repos/$1/issues/$2/comments" -d "$(jq -n --arg b "<!-- gflo:$3 -->"$'\n'"$4" '{body: $b}')" >/dev/null || { log "$1#$2 could not post a $3 comment"; return 1; }
}
log() {
  echo "$(date -Is) $*"
  case "$*" in *" running"|*" waiting for "*) ;; *"#"[0-9]*)  # progress repeated every round is not an event
    jq -nc --arg at "$(date -Is)" --arg m "$*" '{at: $at, issue: ($m | split(" ")[0]), text: ($m | split(" ")[1:] | join(" "))}' \
      >> "$EVENTS" 2>/dev/null || true ;;
  esac
}
close_issue() {  # REPO N: done with it; reopening it (and replying) brings the factory back
  as_bot -X PATCH "$API/repos/$1/issues/$2" -d '{"state": "closed"}' >/dev/null || log "$1#$2 could not close the issue"
}
CLOSE_ANSWERED_S=$(( ${GFLO_CLOSE_ANSWERED_DAYS:-3} * 86400 ))  # an answered question with no follow-up this long is closed
# Phone (decision 005 "Owner experience"): only "needs you" (high) and "done" (default), never progress.
NTFY_URLS=${GFLO_NTFY_URLS:-https://ntfy.lmgx.site}
NTFY_TOPIC=${GFLO_NTFY_TOPIC:-homelab-alerts}
NTFY_TOKEN_FILE=${GFLO_NTFY_TOKEN_FILE:-$HOME/.config/gflo/ntfy-token}
WEB=${API%/api/v1}
notify() {  # PRIORITY TITLE MESSAGE LINK: the first server that accepts gets it; failures only logged
  local token url; token=$(cat "$NTFY_TOKEN_FILE" 2>/dev/null) || { log "no ntfy token"; return 0; }
  for url in $NTFY_URLS; do
    curl -fsS -m 20 -H "Authorization: Bearer $token" -H "Priority: $1" -H "Title: $2" -H "Click: $4" -H "Tags: factory" \
      --data-binary "$3" "$url/$NTFY_TOPIC" >/dev/null && return 0
  done
  log "ntfy failed"
}
INFRA=${GFLO_INFRA_SNAPSHOT:-$GFLO/ops/controller/infra_snapshot.sh}  # read-only lab view (unit 23a)
# The "Ask the factory" issue template (.forgejo/ISSUE_TEMPLATE/ask.yaml) asks one dropdown question; its answer
# decides the kind when the owner set no kind label.
CHANGE_CHOICE='Something changed or built'
PROJECT_CHOICE="A new app or project (its own repository)"
LEASE=$RIG_HOME/.local/bin/gpu-lease  # GPU lease (unit 28); without it the old yield file and skip-while-busy apply
LEASED=$(rig "test -x $LEASE && echo 1" 2>/dev/null || true)
LEASE_WAIT_S=${GFLO_LEASE_WAIT_S:-3000}  # longer than one benchmark task (features tasks run up to ~40 min), so the handover
# is not missed between rounds; then give up this round (exit 75) and retry on the next one; the lock is not held for hours

repos() { api "$API/repos/search?q=$TOPIC&topic=true&limit=50" | jq -r '.data[].full_name'; }

thread() {  # REPO N → every comment of the issue as one JSON array. Forgejo serves at most 50, oldest first, and
  # ignores `page` (2026-12-12: paging by page read control-plane#1's first 50 forever and hung the loop), so the next
  # batch starts at the last one's time (`since` is inclusive: known ids are dropped); at most 40 batches
  # the comments read so far go through stdin, never --argjson: one argument may hold at most 128 KiB, and
  # control-plane#1's thread passed that (2026-12-14: "could not read its thread" every round)
  local all='[]' page new since="" n=0
  while [ "$n" -lt 40 ]; do
    n=$((n + 1))
    page=$(api "$API/repos/$1/issues/$2/comments${since:+?since=$since}") || return 1
    new=$(printf '%s\n%s\n' "$all" "$page" | jq -cs '(.[0] | map(.id)) as $known | [.[1][] | select(.id as $i | $known | index($i) | not)]') || return 1
    [ "$(jq length <<<"$new")" -gt 0 ] || break
    all=$(printf '%s\n%s\n' "$all" "$new" | jq -cs '.[0] + .[1]') || return 1
    [ "$(jq length <<<"$page")" -ge 50 ] || break
    since=$(jq -r '.[-1].created_at // empty | @uri' <<<"$page"); [ -n "$since" ] || break
  done
  echo "$all"
}

gpu_busy() {  # "lease NAME" (the gpu-lease holder, unit 28) or "unleased JOB" (a job in the rig metrics with no lease)
  local holder="" job=""
  [ "$LEASED" = 1 ] && holder=$(rig "$LEASE status" | jq -r '.holder.name // empty' || true)
  if [ -n "$holder" ]; then echo "lease $holder"; return 0; fi
  # a benchmark, Harbor or gflo worker job on the rig (rig metrics, written every 30 s); gflo covers the model gate.
  # Seen with no lease holder, it is a GPU user outside the lease (a hand-started gate, an old queue): skip as before.
  job=$(rig "grep -E '^gflo_job\\{kind=\"(rolebench|harbor|skillsearch|gflo)\"' /var/lib/prometheus/node-exporter/gflo.prom" 2>/dev/null | head -1 || true)
  if [ -n "$job" ]; then echo "unleased $job"; fi
  return 0
}

code_on_rig() {  # this checkout's committed code, once per commit, as the rig's other runs use it
  local sha; sha=$(git -C "$GFLO" rev-parse --short HEAD)
  if ! rig "test -d ~/gflo-mm/$sha/ops/factory"; then
    git -C "$GFLO" archive HEAD | ssh -o BatchMode=yes "$RIG" "mkdir -p ~/gflo-mm/$sha && tar -x -C ~/gflo-mm/$sha"
  fi
  echo "$sha"
}

snapshot() {  # main of a Forgejo repository on the rig; encrypted vault files emptied
  local repo=$1 dir=$2
  api "$API/repos/$repo/archive/main.tar.gz" | ssh -o BatchMode=yes "$RIG" \
    "rm -rf $dir && mkdir -p $dir && tar -xz -C $dir --strip-components=1 && grep -rlZ '^.ANSIBLE_VAULT' $dir | xargs -0 -r truncate -s 0"
}

answer() {  # REPO N ISSUE_JSON WEB(0|1) → "rc\n{result json}"
  local repo=$1 n=$2 issue=$3 web=$4 sha run r snaps=() mode=()
  sha=$(code_on_rig)
  run="$RIG_HOME/factory/runs/${repo//\//-}-$n-$(date +%s)"
  # the model works at its registry reasoning level, as in the benchmark (rolebench cell_config): qwen4-35b refuses the
  # base level "medium" (home-lab#3 stuck on 2026-12-10)
  rig "mkdir -p $run && jq --arg m \"$MODEL\" --slurpfile r ~/gflo-mm/$sha/ops/models/registry.json '.model = \$m | .reasoning = (\$r[0].models[\$m].reasoning // .reasoning)' ~/rolebench/base.json > $run/config.json"
  ssh -o BatchMode=yes "$RIG" "cat > $run/issue.json" <<<"$issue"
  if [ "$web" = 1 ]; then
    mode=(--web)
  else
    while read -r r; do snapshot "$r" "$run/snap/${r#*/}"; snaps+=(--snapshot "${r#*/}=$run/snap/${r#*/}"); done < <(repos)
    local view; view=$(mktemp -d)  # the live lab view, taken here on the trusted side (unit 23a)
    if bash "$INFRA" "$view" >/dev/null 2>&1; then
      tar -C "$view" -c . | ssh -o BatchMode=yes "$RIG" "mkdir -p $run/snap/lab-now && tar -x -C $run/snap/lab-now"
      snaps+=(--snapshot "lab-now=$run/snap/lab-now")
    fi
    rm -r -- "$view"
  fi
  local hold=""; [ "$LEASED" = 1 ] && hold="$LEASE run --name issue:${repo//\//-}-$n --class factory --wait-max $LEASE_WAIT_S --"
  rig "cd ~/gflo-mm/$sha && $hold timeout 3600 python3 ops/factory/answer.py $run/issue.json --config $run/config.json ${snaps[*]:-} ${mode[*]:-} > $run/answer.json 2> $run/answer.log; echo \$?; cat $run/answer.json; tail -c 600 $run/answer.log >&2"
}

kind_of() {  # REPO N LABELS BODY → question | change, labelling a template request that carries no kind label yet
  local repo=$1 n=$2 labels=$3 body=$4 kind
  if grep -qx question <<<"$labels"; then echo question; return 0; fi
  if grep -qx project <<<"$labels"; then echo project; return 0; fi
  if grep -qxE 'change|app' <<<"$labels"; then echo change; return 0; fi
  # the dropdown answer is the first line after its heading (not any mention of the phrase in the free text)
  local choice; choice=$(awk '/^### What do you need\?/ {f = 1; next} f && NF {print; exit}' <<<"${body//$'\r'/}")
  kind=question; [ "$choice" = "$CHANGE_CHOICE" ] && kind=change; [ "$choice" = "$PROJECT_CHOICE" ] && kind=project
  add_label "$repo" "$n" "$kind"
  echo "$kind"
}

PROJECT_LABELS=(factory:1f6feb change:d29922 question:3fb950 app:8250df project:0e8a16 working:fb8500 stuck:d1242f web:0969da self-improvement:8957e5)
slug() { tr '[:upper:]' '[:lower:]' <<<"$1" | sed -E 's/[^a-z0-9]+/-/g; s/^-+//; s/-+$//' | cut -c1-40 | sed -E 's/-+$//'; }
project() {  # REPO N ISSUE_JSON COMMENTS TITLE LINK: a new project gets its own repository, then is built there
  # The repository is created here on the trusted controller with the owner's token (the rig never sees it): private,
  # `main` protected (only the owner pushes or merges, one approval), the factory a collaborator that pushes branches
  # and opens pull requests, the "Ask the factory" template and labels, topic gflo-factory (so its own issues are
  # handled too). Its description carries the marker [gflo:REPO#N]: a retry finds and reuses it, and an existing
  # repository without the marker is never touched (the next free NAME-2 ... NAME-9 is used instead).
  local repo=$1 n=$2 it=$3 comments=$4 title=$5 link=$6 name base target="" owner marker desc i l
  owner=$(api "$API/user" | jq -r .login) || { log "$repo#$n could not read the owner"; return 0; }
  marker="[gflo:$repo#$n]"
  name=$(awk '/^### Repository name/ {f = 1; next} f && NF {print; exit}' <<<"$(jq -r '.body // ""' <<<"$it" | tr -d '\r')")
  [ "$name" = "_No response_" ] && name=""
  base=$(slug "${name:-$title}"); [ ${#base} -ge 2 ] || base=project-$n
  for i in "" -2 -3 -4 -5 -6 -7 -8 -9; do
    if desc=$(api "$API/repos/$owner/$base$i" | jq -r '.description // ""'); then
      [[ $desc == *"$marker"* ]] && { target=$owner/$base$i; break; }
    else
      api -X POST "$API/user/repos" -d "$(jq -n --arg name "$base$i" --arg d "$title (built by the GFLO factory, asked in $repo#$n) $marker" \
        '{name: $name, description: $d, private: true, auto_init: true, default_branch: "main", readme: "Default"}')" >/dev/null \
        || { log "$repo#$n could not create $base$i"; return 0; }
      target=$owner/$base$i; log "$repo#$n created $target"; break
    fi
  done
  [ -n "$target" ] || { comment "$repo" "$n" stuck "Every repository name I tried for this (\`$base\` to \`$base-9\`) is taken. Add a line \"### Repository name\" with a free name and the name on the next line, then reply here." && add_label "$repo" "$n" stuck; return 0; }
  # set up every round until the build starts (each call is idempotent), so an interrupted setup completes
  if ! jq -e '[.[].kind] | index("building")' <<<"$comments" >/dev/null; then
    api -X PUT "$API/repos/$target/topics" -d '{"topics":["gflo-factory","gflo-automerge"]}' >/dev/null &&
    api -X PUT "$API/repos/$target/collaborators/$BOT" -d '{"permission":"write"}' >/dev/null || { log "$repo#$n could not set up $target"; return 0; }
    for l in "${PROJECT_LABELS[@]}"; do ensure_label "$target" "${l%:*}" "${l#*:}"; done
    api "$API/repos/$target/contents/.forgejo/ISSUE_TEMPLATE/ask.yaml" >/dev/null 2>&1 ||
      api -X POST "$API/repos/$target/contents/.forgejo/ISSUE_TEMPLATE/ask.yaml" -d "$(jq -n --arg c "$(base64 -w0 "$GFLO/.forgejo/ISSUE_TEMPLATE/ask.yaml")" \
        '{content: $c, message: "Ask the factory: issue template", branch: "main"}')" >/dev/null || { log "$repo#$n could not add the template to $target"; return 0; }
    api "$API/repos/$target/branch_protections/main" >/dev/null 2>&1 ||
      api -X POST "$API/repos/$target/branch_protections" -d "$(jq -n --arg o "$owner" '{branch_name: "main", enable_push: true,
        enable_push_whitelist: true, push_whitelist_usernames: [$o], enable_merge_whitelist: true, merge_whitelist_usernames: [$o],
        required_approvals: 1}')" >/dev/null || { log "$repo#$n could not protect $target"; return 0; }
  fi
  # CI: the loop merges only after "CI / test (pull_request)" passed, and a new repository had none (gflo#4 2026-12-14: its
  # first pull request waited for a check that could never run). Checked every round, so a repository made before this
  # gets it too; the owner's token commits it to main, and a factory change to it is guarded (trusted/paths).
  api "$API/repos/$target/contents/.forgejo/workflows/ci.yml" >/dev/null 2>&1 ||
    api -X POST "$API/repos/$target/contents/.forgejo/workflows/ci.yml" -d "$(jq -n --arg c "$(base64 -w0 "$GFLO/ops/controller/project-ci.yml")" \
      '{content: $c, message: "CI: run the tests (factory project setup)", branch: "main"}')" >/dev/null || { log "$repo#$n could not add CI to $target"; return 0; }
  change "$repo" "$n" "$it" "$comments" "$title" "$link" "$target"
}

AUTOMERGE_TOPIC=gflo-automerge
AUTOAPPLY_TOPIC=gflo-autoapply  # infrastructure repositories (home-lab): ops/controller/labapply.sh
LABAPPLY=${GFLO_LABAPPLY:-$GFLO/ops/controller/labapply.sh}
LABAPPLY_RESULTS=${GFLO_LABAPPLY_RESULTS:-$HOME/.local/state/gflo/labapply-results}
ROUTE=${GFLO_ROUTE:-$GFLO/ops/controller/route.sh}  # https names for deployed services (trusted, acer)
CI_GRACE_S=${GFLO_CI_GRACE_S:-600}  # a pull request with no status after this long has no CI to wait for
CI_WAIT_S=${GFLO_CI_WAIT_S:-3600}  # checks still pending this long after the pull request opened: reported, not merged
deployed() {  # TARGET RUNDIR COMMIT: deploy the exact merged commit, never a later main.
  # prints merged (nothing to deploy) | waiting (deploy running or just started) | live URL | deploy-failed
  local target=$1 dir=$2 release=${3:-} out phase sha
  [ -n "$release" ] || { echo waiting; return 0; }
  api "$API/repos/$target/contents/deploy.json?ref=$release" >/dev/null 2>&1 || { echo merged; return 0; }
  out=$(rig "jq -c . $dir/deploy/status.json 2>/dev/null || echo '{}'; kill -0 \$(cat $dir/deploy/pid 2>/dev/null) 2>/dev/null && echo alive || echo dead") || { echo waiting; return 0; }
  phase=$(sed -n 1p <<<"$out" | jq -r '.phase // ""')
  case $phase in
    live) local st rc=0 name=${target##*/}
      st=$(sed -n 1p <<<"$out")
      [ "$(jq -r '.commit // ""' <<<"$st")" = "$release" ] || { echo deploy-failed; return 0; }
      name=$(jq -r --arg fallback "$name" '.service // $fallback' <<<"$st")
      # the https name through Caddy on node-1 (route.sh: applied with checks, reverted when the lab stops answering)
      "$ROUTE" add "$name" "$(jq -r .host_port <<<"$st")" "$(jq -r '.health // "/"' <<<"$st")" \
        "$(jq -c '.smoke // null' <<<"$st")" 2>>"$ERR" || rc=$?
      case $rc in
        0) record_release "$target" "$dir" "$release" 'CI, trusted paths, staging, mesh and HTTPS readiness/user operation'
           echo "live https://$name.ts.vpn.lmgx.site/" ;;
        2) notify high "Needs you: lab check failed" "Routing $name changed node-1 and the lab did not answer after the automatic revert." "$WEB" >&2
           echo deploy-failed ;;
        *) log "$target routing or operation verification failed (rc $rc); not a completed release" >&2
           # the route check's last reason (route.sh logs why) goes with the failure to the next attempt
           local why; why=$(grep -E '^[0-9T:+-]+ route: ' "$ERR" 2>/dev/null | grep -v ' failed$' | tail -1 | sed 's/^[^ ]* route: //' | tr -d '"\\`$')
           rig "jq --arg why \"$why\" '.phase = \"failed\" | .error = (\"HTTPS routing or user-operation verification failed\" + (if \$why == \"\" then \"\" else \": \" + \$why end))' $dir/deploy/status.json > $dir/deploy/status.new && mv $dir/deploy/status.new $dir/deploy/status.json" >/dev/null || true
           echo deploy-failed ;;
      esac
      return 0 ;;
    failed) echo deploy-failed; return 0 ;;
    deploying) [ "$(sed -n 2p <<<"$out")" = alive ] && { echo waiting; return 0; }; echo deploy-failed; return 0 ;;
  esac
  sha=$(code_on_rig) || { echo waiting; return 0; }
  rig "mkdir -p $dir/deploy && cd ~/gflo-mm/$sha && { nohup python3 ops/apps/serve.py deploy ${target##*/} --repo $target --commit $release --out $dir/deploy > $dir/deploy/log 2>&1 < /dev/null & echo \$! > $dir/deploy/pid; }" \
    && log "$target deploying" >&2 || log "$target could not start its deploy" >&2
  echo waiting
}

finish() {  # REPO N TITLE LINK PR RUNDIR: merge a factory pull request on its own (owner 2026-12-11) when the target
  # repository carries the topic gflo-automerge and the pull request's checks passed, then deploy it when it has deploy.json;
  # prints merged | live URL | deploy-failed | waiting | ci-failed | review
  local repo=$1 n=$2 pr=$5 dir=$6 target idx info head state count age accepted=${7:-} since required context
  [ "${8:-0}" -ge 1 ] 2>/dev/null || { echo 'review this build predates mandatory final verification; rebuild with the current engine'; return 0; }
  target=$(sed -E 's#^https?://[^/]+/([^/]+/[^/]+)/pulls/[0-9]+$#\1#' <<<"$pr"); idx=${pr##*/}
  [[ $target =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ && $idx =~ ^[0-9]+$ ]] || { echo review; return 0; }
  local topics mode result=$LABAPPLY_RESULTS/${target/\//-}-$idx check out rc=0 sha
  topics=$(api "$API/repos/$target/topics" | jq -r '.topics[]') || { echo waiting; return 0; }
  if grep -qx "$AUTOAPPLY_TOPIC" <<<"$topics"; then mode=apply  # infrastructure: dry run, merge, apply with health checks
  elif grep -qx "$AUTOMERGE_TOPIC" <<<"$topics"; then mode=merge
  else echo review; return 0; fi
  info=$(api "$API/repos/$target/pulls/$idx") || { echo waiting; return 0; }
  if [ "$(jq -r .merged <<<"$info")" = true ]; then
    if [ "$mode" = apply ]; then cat "$result" 2>/dev/null || echo merged; else deployed "$target" "$dir" "$(jq -r '.merge_commit_sha // ""' <<<"$info")"; fi
    return 0
  fi
  [ "$(jq -r '.user.login' <<<"$info")" = "$BOT" ] && [ "$(jq -r .state <<<"$info")" = open ] || { echo review; return 0; }
  head=$(jq -r .head.sha <<<"$info")
  # only what the final check accepted merges on its own: that commit, or one built on it without file changes (a commit
  # that only re-runs CI). Forgejo reports no real tree ids, so: accepted...head changes no file, head...accepted adds no
  # commit (the accepted commit is in the head's history; a force-push to an older state would also show no files)
  [ -n "$accepted" ] && { [ "$head" = "$accepted" ] || {
    [ "$(api "$API/repos/$target/compare/$accepted...$head" | jq -r '.files | length')" = 0 ] &&
    [ "$(api "$API/repos/$target/compare/$head...$accepted" | jq -r '.total_commits')" = 0 ]; }; } ||
    { echo "review its files changed after the final check"; return 0; }
  state=$(api "$API/repos/$target/commits/$head/status") || { echo waiting; return 0; }
  since=$(api "$API/repos/$target/git/commits/$head" | jq -r '.commit.committer.date // empty') || since=""  # new commits restart the clock
  [ -n "$since" ] || since=$(jq -r .created_at <<<"$info")
  count=$(jq -r '.total_count // 0' <<<"$state"); age=$(( $(date +%s) - $(date -d "$since" +%s) ))
  case "$(jq -r '.state // ""' <<<"$state")" in
    failure|error) echo ci-failed; return 0 ;;
    success) ;;
    *) if [ "$count" -gt 0 ] && [ "$age" -ge "$CI_WAIT_S" ]; then echo ci-failed; return 0; fi  # a CI that never runs
       if [ "$count" -gt 0 ] || [ "$age" -lt "$CI_GRACE_S" ]; then echo waiting; return 0; fi ;;
  esac
  # force_merge bypasses Forgejo's protections, so enforce trusted checks here on this exact head.
  # No statuses is never permission. Only a controller-configured CI-free repo may omit its CI context.
  required="trusted/paths,${GFLO_CI_CHECKS:-CI / test (pull_request)}"
  case " ${GFLO_CI_FREE_REPOS:-} " in *" $target "*) required=trusted/paths ;; esac
  while IFS= read -r context; do
    [ -n "$context" ] || continue
    if ! jq -e --arg c "$context" '[.statuses[]? | select(.context == $c)][0] | (.status // .state) == "success"' \
        <<<"$state" >/dev/null; then
      if [ "$age" -ge "$CI_WAIT_S" ]; then echo ci-failed; else echo waiting; fi
      return 0
    fi
  done < <(tr ',' '\n' <<<"$required")
  if [ "$target" = "${GFLO_SELF_REPO:-gradrix/gflo}" ] && ! jq -e \
      '[.statuses[]? | select(.context == "trusted/outcomes")][0] | (.status // .state) == "success"' \
      <<<"$state" >/dev/null; then
    "${GFLO_QUALIFY:-$GFLO/ops/controller/qualify.sh}" "$target" "$head" >>"$ERR" 2>&1 || { echo ci-failed; return 0; }
    echo waiting; return 0  # observe its recorded exact-head status on the next pass
  fi
  if [ "$mode" = apply ]; then  # what it would change, and a dry run of it, before anything is merged
    check=$("$LABAPPLY" check "$head" 2>>"$ERR") || { echo "review $(tail -1 <<<"${check:-the dry run failed}")"; return 0; }
  fi
  api -X POST "$API/repos/$target/pulls/$idx/merge" -d "$(jq -n --arg t "$(jq -r .title <<<"$info")" \
    '{Do: "merge", MergeTitleField: $t, force_merge: true, delete_branch_after_merge: true}')" >/dev/null || { echo waiting; return 0; }
  if [ "$mode" = merge ]; then
    sha=$(api "$API/repos/$target/pulls/$idx" | jq -r '.merge_commit_sha // ""') || { echo waiting; return 0; }
    deployed "$target" "$dir" "$sha"; return 0
  fi
  sha=$(api "$API/repos/$target/pulls/$idx" | jq -r '.merge_commit_sha // empty')
  mkdir -p "$LABAPPLY_RESULTS"
  [[ $sha =~ ^[0-9a-f]{7,40}$ ]] || { echo "not-applied the merge commit is unknown" | tee "$result"; return 0; }
  out=$("$LABAPPLY" apply "$sha" 2>>"$ERR") || rc=$?
  case $rc in
    0) echo "applied $(tr '\n' ' ' <<<"$out")" ;;
    2) echo "reverted $(tr '\n' ' ' <<<"$out")" ;;
    3) echo "lab-down $(tr '\n' ' ' <<<"$out")" ;;
    *) echo "not-applied $(tail -1 "$ERR")" ;;
  esac | tee "$result"
}

start_run() {  # REPO N TARGET DIR SHA [PLANNED]: request.py in the background on the rig under a factory GPU lease (a new run, or a
  # resumed one: request.py and the engine carry on from what DIR already holds)
  local hold="" details seconds hosted mode auth=$4/hosted-auth.json
  details=$(rig "jq -c '{hosted: ([.model, .review_model, .roles[]?] | any(type == \"string\" and startswith(\"codex:\"))), seconds:(.request_budget.seconds // 5400), mode:(.mode // \"local\")}' $4/config.json") || return 1
  [ -n "$details" ] || details='{}'
  hosted=$(jq -r '.hosted // false' <<<"$details"); mode=$(jq -r '.mode // "local"' <<<"$details")
  if [ "$hosted" = true ]; then
    seconds=$(jq -r '.seconds // 5400' <<<"$details")
    [[ $seconds =~ ^[0-9]{1,6}$ && $seconds -gt 0 && $seconds -le 604740 ]] || return 1
    MIN_TTL=$((10#$seconds + 60)) "${GFLO_HOSTED_AUTH:-$GFLO/ops/controller/hosted_auth.sh}" "$RIG" "$auth" || return 1
  fi
  [ "$LEASED" != 1 ] || [ "$mode" = frontier-only ] || hold="$LEASE run --name change:${1//\//-}-$2 --class factory --"
  rig "cd ~/gflo-mm/$5 && echo $5 > $4/code.sha && { nohup env PATH=$RIG_HOME/.local/share/gflo/codex/0.177.3/bin:$RIG_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin GFLO_CODEX_AUTH=$auth $hold python3 ops/factory/request.py run --repo $3 --thread $1#$2 --issue $2 --title=\"\$(cat $4/title.txt)\" --request $4/request.txt --out $4 --config $4/config.json $([ "${6:-0}" = 1 ] && echo "--plan $4/plan.json") >> $4/request.log 2>&1 < /dev/null & echo \$! > $4/pid; }"
}
MASTER_ON=${GFLO_MASTER_ON:-0}  # legacy fallback is outside the shared budget; use budgeted hosted role slots instead
MASTER=${GFLO_MASTER:-$GFLO/ops/factory/master_plan.sh}
MASTER_DIR=${GFLO_MASTER_DIR:-$HOME/.local/state/gflo-issues/master}
MASTER_WAIT_MIN=${GFLO_MASTER_WAIT_MIN:-40}
MASTER_LAUNCH=${GFLO_MASTER_LAUNCH-systemd-run --user --collect --quiet --}  # outside this oneshot unit, which kills its children on exit
MAX_BUILDS=${GFLO_MAX_BUILDS:-1}  # builds running on the rig at once (one GPU)
MIN_FREE_GB=${GFLO_MIN_FREE_GB:-30}  # no new build while the rig's home disk has less free
RESUMES=${GFLO_RESUMES:-2}  # a run whose process vanished without an outcome (the rig restarted) carries on, this often
FORGE_HOST=${GFLO_FORGE_HOST:-node-1}  # where Forgejo keeps CI logs (its API has no log endpoint; its web one needs a session)
ci_log() {  # TARGET SINCE_EPOCH: the failing lines of TARGET's CI logs written since SINCE (newest two jobs)
  [[ $1 =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ && $2 =~ ^[0-9]+$ ]] || return 0
  ssh -o BatchMode=yes -o ConnectTimeout=10 "$FORGE_HOST" "sudo find /data/forgejo/data/actions_log/$1 -type f -name '*.log.zst' -newermt @$2 -printf '%T@ %p\\n' | sort -rn | head -2 | cut -d' ' -f2 |
    while read -r f; do sudo cat \"\$f\" | sudo docker run --rm -i alpine sh -c 'apk add -q zstd >/dev/null 2>&1; zstd -dc'; done" 2>/dev/null |
    sed -E 's/^[0-9T:.-]+Z //' | grep -E 'FAILED|ERROR|Error|error:|assert|Traceback| failed| passed' | awk '!seen[$0]++' | tail -30 || true
}
LIMIT_WAIT_S=${GFLO_LIMIT_WAIT_S:-1800}  # a build stopped by the hosted model's usage limit waits this long, then resumes
LIMIT_RESUMES=${GFLO_LIMIT_RESUMES:-8}
AUTO_ATTEMPTS=${GFLO_AUTO_ATTEMPTS:-2}  # further attempts the factory starts on its own per owner message, before asking
retries() { jq -r '[.[].kind] as $k | (($k | rindex("owner")) // -1) as $o | [$k[$o + 1:][] | select(. == "retry")] | length' <<<"$1"; }
autoretry() {  # REPO N COMMENTS WHAT DETAILS: another attempt on its own (owner 2026-12-11: fewer stops, different
  # tries, each knowing what failed before; request.py hands the earlier runs to the planner). 1 when the budget is spent.
  local used; used=$(retries "$3")
  [ "$used" -lt "$AUTO_ATTEMPTS" ] || return 1
  comment "$1" "$2" retry "$4 I'm trying again on my own with a different approach (attempt $((used + 2)) of $((AUTO_ATTEMPTS + 1))). What failed:"$'\n\n```\n'"$(tail -c 3000 <<<"$5")"$'\n```' || return 0
  log "$1#$2 trying again on its own ($((used + 2)) of $((AUTO_ATTEMPTS + 1)))"
}
# Self-healing (unit 30 slice C, product decision 008): a build that failed because of the factory itself (heal.py
# classify on the rig) gets a factory fix before anything else. The rig runs heal.py (Codex writes a failing test and the
# fix; the new tests must fail on main and pass with it, the suite must pass, a fresh hosted review must approve and find
# no weakened safeguard and nothing copied from the evidence) and offers a patch; it cannot push. Here, on the trusted
# side, the patch's paths are checked again and it is committed to Forgejo main (the loop's own checkout ~/gflo-live
# follows it next round, then the issue is built again). The same failure after a fix reverts it; two reverted fixes in a
# row pause self-healing (HEAL_STATE/paused, the owner removes it). At most GFLO_HEAL_PER_DAY fixes a day.
HEAL_ON=${GFLO_HEAL_ON:-1}
HEAL_STATE=${GFLO_HEAL_STATE:-$HOME/.local/state/gflo-heal}
HEAL_REMOTE=${GFLO_HEAL_REMOTE:-ssh://git@git.ts.vpn.lmgx.site:2222/gradrix/gflo.git}
HEAL_MIRROR=${GFLO_HEAL_MIRROR-git@github.com:gradrix/graz-factory-lights-out.git}
HEAL_PER_DAY=${GFLO_HEAL_PER_DAY:-3}
HEAL_MINUTES=${GFLO_HEAL_MINUTES:-120}
HEAL_SOURCE=${GFLO_HEAL_SOURCE:-$GFLO}  # the checkout whose main the fixer gets: the loop's own (~/gflo-live)
HEAL_PROTECTED='^(ops/lab/|\.githooks/|docs/decisions/|ops/controller/pathguard\.sh$|ops/controller/hosted_auth\.sh$|ops/factory/heal\.py$|tests/test_heal\.py$|ops/factory/codex_box\.sh$)'
heal_ledger() { mkdir -p "$HEAL_STATE" && jq -nc --arg k "$1" --arg s "$2" --arg i "$3" --arg c "$4" '{t: now | floor, kind: $k, signature: $s, issue: $i, commit: $c}' >> "$HEAL_STATE/heals.jsonl"; }
heal_bad_in_a_row() {  # the latest fixes that had to be reverted, newest first
  jq -s '([.[] | select(.kind == "reverted") | .commit]) as $r | [.[] | select(.kind == "fixed") | .commit] | reverse
    | (map(. as $c | $r | index($c) != null) | index(false)) // length' < <(cat "$HEAL_STATE/heals.jsonl" 2>/dev/null)
}
heal_git() { git -c user.name='GFLO self-heal' -c user.email=factory@gflo.invalid "$@"; }
heal_publish() {  # RUNDIR TITLE ISSUE → the short commit on stdout; 1 with the reason on stderr
  local dir=$1 title=$2 issue=$3 tmp files rc=0 commit
  tmp=$(mktemp -d)
  (  # a subshell: an early `exit` ends only this, so the reason reaches stderr and tmp is removed
    ssh -o BatchMode=yes "$RIG" "cat $dir/heal/fix.patch" > "$tmp/fix.patch" && [ -s "$tmp/fix.patch" ] || { echo "no patch on the rig"; exit 1; }
    git clone -q --branch main "$HEAL_REMOTE" "$tmp/gflo" 2>&1 || { echo "could not clone gflo"; exit 1; }
    files=$(git -C "$tmp/gflo" apply --numstat "$tmp/fix.patch" | cut -f3) || { echo "the patch does not apply to main"; exit 1; }
    grep -qE '^tests/test_[A-Za-z0-9_]+\.py$' <<<"$files" || { echo "the patch has no test module"; exit 1; }
    grep -qvE '^tests/' <<<"$files" || { echo "the patch changes only tests"; exit 1; }
    ! grep -E "$HEAL_PROTECTED" <<<"$files" || { echo "the patch changes protected paths"; exit 1; }
    git -C "$tmp/gflo" apply --index "$tmp/fix.patch" &&
      heal_git -C "$tmp/gflo" commit -qm "Self-heal: $title"$'\n\n'"Found on a factory build ($issue); fixed and verified by ops/factory/heal.py (failing test first, full suite, independent review)." &&
      git -C "$tmp/gflo" push -q origin HEAD:main 2>&1 || { echo "could not commit or push (main moved?)"; exit 1; }
    [ -z "$HEAL_MIRROR" ] || timeout 120 git -C "$tmp/gflo" push -q "$HEAL_MIRROR" HEAD:main >/dev/null 2>&1 || true
    git -C "$tmp/gflo" rev-parse --short HEAD
  ) > "$tmp/out" 2>&1 < /dev/null || rc=$?
  commit=$(tail -1 "$tmp/out"); [ "$rc" = 0 ] && echo "$commit" || tail -c 400 "$tmp/out" >&2
  rm -rf "$tmp"; return "$rc"
}
heal_revert() {  # COMMIT SIGNATURE ISSUE: the fix did not help; undo it, count it, and pause after two in a row
  local tmp; tmp=$(mktemp -d)
  if git clone -q --branch main "$HEAL_REMOTE" "$tmp/gflo" >/dev/null 2>&1 && heal_git -C "$tmp/gflo" revert --no-edit "$1" >/dev/null 2>&1 &&
     git -C "$tmp/gflo" push -q origin HEAD:main >/dev/null 2>&1; then
    [ -z "$HEAL_MIRROR" ] || timeout 120 git -C "$tmp/gflo" push -q "$HEAL_MIRROR" HEAD:main >/dev/null 2>&1 || true
    heal_ledger reverted "$2" "$3" "$1"; log "$3 self-heal $1 did not help ($2): reverted"
    if [ "$(heal_bad_in_a_row)" -ge 2 ]; then
      touch "$HEAL_STATE/paused"
      notify high "Self-healing paused" "Two factory fixes in a row did not help and were reverted (last: $2). Remove $HEAL_STATE/paused on acer to resume." "$WEB/gradrix/gflo/commits/branch/main"
      log "self-healing paused after two reverted fixes"
    fi
  else
    log "$3 could not revert self-heal $1"
  fi
  rm -rf "$tmp"
}
healing() {  # REPO N COMMENTS DIR ID: 0 when self-healing took this round (started, running, or fixed and building again)
  local repo=$1 n=$2 comments=$3 dir=$4 id=$5 state sha cls sig result title commit fixed
  [ "$HEAL_ON" = 1 ] || return 1
  state=$(rig "if [ -s $dir/heal/heal.json ]; then jq -c . $dir/heal/heal.json; elif [ -s $dir/heal/pid ] && kill -0 \$(cat $dir/heal/pid) 2>/dev/null; then echo running; elif [ -e $dir/heal/given-up ]; then echo given-up; else echo none; fi" 2>/dev/null) || return 1
  case $state in
    running) log "$repo#$n healing the factory: running"; return 0 ;;
    given-up) return 1 ;;
    none)
      sha=$(code_on_rig) || return 1
      cls=$(rig "mkdir -p $dir/heal && cd ~/gflo-mm/$sha && python3 ops/factory/heal.py classify --run $dir > $dir/heal/classify.json && jq -r .evidence $dir/heal/classify.json > $dir/heal/evidence.txt && jq -r .signature $dir/heal/classify.json > $dir/heal/signature.txt && jq -c '{cause, signature}' $dir/heal/classify.json" 2>/dev/null) || return 1
      [ "$(jq -r .cause <<<"$cls")" = factory ] || { rig "touch $dir/heal/given-up" >/dev/null 2>&1 || true; return 1; }
      sig=$(jq -r .signature <<<"$cls")
      # the same failure came back after a fix for it (since the owner last wrote): that fix did not help
      fixed=$(jq -r --arg s "$sig" '([.[].kind] | rindex("owner") // -1) as $o | [.[$o + 1:][] | select(.kind == "healed")
        | .body | select(contains("`" + $s + "`")) | capture("commit `(?<c>[0-9a-f]{7,40})`").c] | last // empty' <<<"$comments")
      if [ -n "$fixed" ]; then
        jq -e --arg c "$fixed" 'select(.kind == "reverted" and .commit == $c)' "$HEAL_STATE/heals.jsonl" >/dev/null 2>&1 || heal_revert "$fixed" "$sig" "$repo#$n"
        rig "touch $dir/heal/given-up" >/dev/null 2>&1 || true; return 1
      fi
      if [ -e "$HEAL_STATE/paused" ]; then log "$repo#$n factory failure ($sig), self-healing is paused"; rig "touch $dir/heal/given-up" >/dev/null 2>&1 || true; return 1; fi
      if [ "$(cat "$HEAL_STATE/heals.jsonl" 2>/dev/null | jq -s '[.[] | select(.kind == "fixed" and .t > (now - 86400))] | length')" -ge "$HEAL_PER_DAY" ]; then
        log "$repo#$n factory failure ($sig), but $HEAL_PER_DAY fixes were made today"; rig "touch $dir/heal/given-up" >/dev/null 2>&1 || true; return 1
      fi
      # main as Forgejo has it (the loop's own checkout follows it) goes to the rig as a bundle: the rig has no Forgejo access
      git -C "$HEAL_SOURCE" bundle create - HEAD 2>/dev/null | ssh -o BatchMode=yes "$RIG" "cat > $dir/heal/main.bundle" &&
        rig "rm -rf $dir/heal/ws && git clone -q $dir/heal/main.bundle $dir/heal/ws" &&
        MIN_TTL=$((HEAL_MINUTES * 60 + 600)) "${GFLO_HOSTED_AUTH:-$GFLO/ops/controller/hosted_auth.sh}" "$RIG" "$dir/heal/auth.json" ||
        { log "$repo#$n could not prepare self-healing"; rig "touch $dir/heal/given-up" >/dev/null 2>&1 || true; return 1; }
      rig "cd ~/gflo-mm/$sha && { nohup env PATH=$RIG_HOME/.local/share/gflo/codex/0.177.3/bin:$RIG_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin GFLO_CODEX_AUTH=$dir/heal/auth.json timeout $((HEAL_MINUTES * 60)) python3 ops/factory/heal.py run --workspace $dir/heal/ws --signature \"\$(cat $dir/heal/signature.txt)\" --evidence $dir/heal/evidence.txt --issue $repo#$n --out $dir/heal > $dir/heal/log 2>&1 < /dev/null & echo \$! > $dir/heal/pid; }" ||
        { log "$repo#$n could not start self-healing"; return 1; }
      comment "$repo" "$n" heal "This build failed because of the factory itself (\`$sig\`), not because of your request. I'm fixing the factory first: a hosted model writes a test that shows the failure and the fix; it goes in only when that test passes, the whole suite passes and an independent review approves. Then I build this again."
      log "$repo#$n healing the factory: $sig"; return 0 ;;
  esac
  jq -e 'type == "object"' <<<"$state" >/dev/null 2>&1 || return 1
  rig "rm -f -- $dir/heal/auth.json" >/dev/null 2>&1 || true
  sig=$(jq -r .signature <<<"$state")
  if [ "$(jq -r .outcome <<<"$state")" != verified ]; then
    # nothing to fix on today's main, and the build ran on older factory code: main has most likely fixed it already
    # (2026-12-12: gflo#1 spent its last attempt on a bug fixed an hour before); one more build that counts as no attempt
    local built now
    if [ "$(jq -r '.reason // ""' <<<"$state")" = "the fix changed nothing" ] && built=$(rig "cat $dir/code.sha 2>/dev/null") &&
       [ -n "$built" ] && now=$(code_on_rig) && [ "$built" != "$now" ]; then
      rig "touch $dir/heal/given-up" >/dev/null 2>&1 || true
      comment "$repo" "$n" healed "This build failed because of the factory itself (\`$sig\`). It ran on factory code \`$built\`; on today's \`$now\` self-healing found nothing left to fix, so I'm building this again on it. This does not count as one of the attempts." || return 1
      log "$repo#$n main already has a fix for $sig ($built, now $now): building again"; return 0
    fi
    log "$repo#$n self-healing found no safe fix ($(jq -r '.reason // ""' <<<"$state" | head -c 200))"
    rig "touch $dir/heal/given-up" >/dev/null 2>&1 || true; return 1
  fi
  [ -e "$HEAL_STATE/paused" ] && { log "$repo#$n self-healing is paused: the verified fix is not applied"; rig "touch $dir/heal/given-up" >/dev/null 2>&1 || true; return 1; }
  title=$(jq -r '.title // "factory failure"' <<<"$state")
  if ! commit=$(heal_publish "$dir" "$title" "$repo#$n" 2> "$ERR.heal"); then
    log "$repo#$n self-heal not applied: $(head -c 300 "$ERR.heal" | tr "\n" " ")"; rig "touch $dir/heal/given-up" >/dev/null 2>&1 || true; return 1
  fi
  heal_ledger fixed "$sig" "$repo#$n" "$commit"
  comment "$repo" "$n" healed "I fixed the factory (\`$sig\`): commit \`$commit\` in gflo, $title. $(jq -r '.explanation // "" | gsub("\\s+"; " ") | .[-600:]' <<<"$state") Building this again with the fix."
  notify default "Factory fixed itself" "$title, found on $repo#$n (commit $commit)." "$WEB/gradrix/gflo/commit/$commit"
  log "$repo#$n self-healed the factory: $commit ($sig)"; return 0
}
# Proposals (unit 30 slice D, decision 008): an exploration that finds the request met also suggests what to do next.
# Each becomes an issue in the app's repository. A low-risk one (only how existing information is shown; explore.py never
# rates anything that writes, sends, deletes, restarts or exposes as low) is built on its own, at most one a day per
# repository, through every usual check; the others carry `factory-proposed` and wait for the owner (remove the label to
# build, close to drop), at most GFLO_PROPOSALS_OPEN_MAX open. A title proposed once is never proposed again.
PROPOSE_ON=${GFLO_PROPOSE_ON:-1}
PROPOSALS=${GFLO_PROPOSALS:-$HOME/.local/state/gflo-issues/proposals.jsonl}
PROPOSALS_OPEN_MAX=${GFLO_PROPOSALS_OPEN_MAX:-5}
propose_next() {  # REPO (where the app lives) FROM (the issue it was built for, REPO#N) DIR
  [ "$PROPOSE_ON" = 1 ] || return 0
  local repo=$1 n=$2 dir=$3 rows row title risk open built ids body made number mode
  rows=$(rig "jq -c '.proposals // [] | .[]' $dir/explore/explore.json" 2>/dev/null) || return 0
  [ -n "$rows" ] || return 0
  ensure_label "$repo" factory-proposed 8957e5
  open=$(api "$API/repos/$repo/issues?state=open&type=issues&labels=factory-proposed&limit=50" | jq length 2>/dev/null) || open=0
  mkdir -p "$(dirname "$PROPOSALS")"; touch "$PROPOSALS"
  while IFS= read -r row; do
    title=$(jq -r .title <<<"$row"); risk=$(jq -r .risk <<<"$row")
    jq -e --arg r "$repo" --arg t "$title" 'select(.repo == $r and (.title | ascii_downcase) == ($t | ascii_downcase))' "$PROPOSALS" >/dev/null 2>&1 && continue
    built=$(jq -s --arg r "$repo" '[.[] | select(.repo == $r and .built and .t > (now - 86400))] | length' "$PROPOSALS")
    if [ "$risk" = low ] && [ "$built" -lt 1 ]; then
      mode=build; ids=$(for l in factory change; do label_id "$repo" "$l"; done | jq -sc .)
      body="Low risk, so the factory builds this on its own (at most one a day per repository) with the usual checks, review and exploration. Close this issue to stop it."
    else
      [ "${open:-0}" -lt "$PROPOSALS_OPEN_MAX" ] || continue
      mode=wait; open=$((open + 1)); ids=$(for l in factory change factory-proposed; do label_id "$repo" "$l"; done | jq -sc .)
      body="This waits for you: remove the \`factory-proposed\` label to have the factory build it, or close the issue."
    fi
    body="$(jq -r '.why' <<<"$row")"$'\n\n### Acceptance\n\n'"$(jq -r '.criteria | map("- " + .) | join("\n")' <<<"$row")"$'\n\n'"Proposed by the factory after it used the live app for $n. Risk: $risk ($(jq -r '.risk_reason // ""' <<<"$row")). $body"
    made=$(as_bot -X POST "$API/repos/$repo/issues" -d "$(jq -nc --arg t "$title" --arg b "$body" --argjson l "${ids:-[]}" '{title: $t, body: $b, labels: $l}')") ||
      { log "$repo could not file the proposal \"$title\""; continue; }
    number=$(jq -r '.number // "?"' <<<"$made")
    jq -nc --arg r "$repo" --arg t "$title" --arg k "$risk" --arg f "$n" --arg i "$number" --argjson b "$([ $mode = build ] && echo true || echo false)" \
      '{t: now | floor, repo: $r, from: $f, number: $i, title: $t, risk: $k, built: $b}' >> "$PROPOSALS"
    log "$repo#$number proposed ($risk, $([ $mode = build ] && echo "building it on its own" || echo "waits for the owner")): $title"
  done <<<"$rows"
}
# Live exploration (unit 30 slice B, decision 008): before a deployed change is called done, explore.py uses the live
# app (Playwright on the rig, read-only) and judges it against the request. Gaps start another build on their own with
# the findings in its request, at most GFLO_EXPLORE_ROUNDS times since the owner last wrote; then the issue is stuck.
EXPLORE_ROUNDS=${GFLO_EXPLORE_ROUNDS:-2}
explore_rounds() { jq -r '[.[].kind] as $k | (($k | rindex("owner")) // -1) as $o | [$k[$o + 1:][] | select(. == "explore")] | length' <<<"$1"; }
explored() {  # REPO N DIR URL → running | ok | gaps | error; starts the exploration the first time
  local st sha hold=""
  st=$(rig "if [ -s $3/explore/explore.json ]; then jq -r .verdict $3/explore/explore.json; elif kill -0 \$(cat $3/explore.pid 2>/dev/null) 2>/dev/null; then echo running; elif [ -e $3/explore.pid ]; then echo error; else echo none; fi") || { echo running; return 0; }
  [ "$st" = none ] || { echo "$st"; return 0; }
  [[ $4 =~ ^https?://[A-Za-z0-9.:/_-]+$ ]] || { echo error; return 0; }
  sha=$(code_on_rig) || { echo error; return 0; }
  [ "$LEASED" != 1 ] || hold="$LEASE run --name explore:${1//\//-}-$2 --class factory --"
  rig "mkdir -p $3/explore && cd ~/gflo-mm/$sha && { nohup $hold python3 ops/factory/explore.py run --url $4 --request $3/request.txt --record $3/engine/record.json --config $3/config.json --out $3/explore > $3/explore/log 2>&1 < /dev/null & echo \$! > $3/explore.pid; }" \
    || { echo error; return 0; }
  log "$1#$2 exploring $4" >&2
  echo running
}
tried() { local used; used=$(retries "$1"); [ "$used" -gt 0 ] && echo " I tried $((used + 1)) times on my own; what each attempt ran into is above." || true; }

change() {  # REPO N ISSUE_JSON COMMENTS TITLE LINK: build a change request in the background on the rig (unit 23c)
  # The first round starts ops/factory/request.py (engine → branch → pull request) under a factory GPU lease and says
  # so once (`building`, carrying the run id); later rounds read the run's status and report its outcome once.
  local repo=$1 n=$2 it=$3 comments=$4 title=$5 link=$6 target=${7:-$1} id dir sha text out status alive record outcome pr where=""
  # The latest build still without an outcome (no reply or stuck after its note), whatever the owner said since: a
  # comment during a build must not start a second one (QA 23c F1).
  id=$(jq -r '([.[].kind] | rindex("building")) as $b | if $b == null or ([.[$b + 1:][] | select(.kind == "reply" or .kind == "stuck" or .kind == "retry" or .kind == "explore" or .kind == "healed")] | length) > 0
    then empty else (.[$b].body | capture("run `(?<id>[^`]+)`").id // empty) end' <<<"$comments")
  # a reply to a "checks" note (CI failed or never ran on the factory's pull request) checks that pull request again before
  # building anew: the cause is often outside the change (a runner, a guard), and the build itself was accepted
  [ -n "$id" ] || id=$(jq -r '([.[] | select(.kind == "stuck" or .kind == "reply" or .kind == "building" or .kind == "retry")] | last | select(.kind == "stuck")
    | .body | select(test("gflo:checks")) | (try capture("run `(?<id>[^`]+)`").id catch null)) as $r | select($r)
    | if ([.[] | select(.kind == "stuck" and (.body | contains("gflo:checks · run `" + $r + "`")))] | length) < 2 then $r else empty end' <<<"$comments") || true
  # the id comes from a comment, which collaborators can edit: only this shape ever reaches a rig command (QA 23c F2)
  if [ -n "$id" ] && ! [[ $id =~ ^[A-Za-z0-9._-]+/[0-9]+$ ]]; then  # said once (stuck ends the wait), never silently
    comment "$repo" "$n" stuck "The build note in this thread was edited, so I cannot follow that build. Reply here to start a new one." && add_label "$repo" "$n" stuck
    log "$repo#$n malformed run id"; return 0
  fi
  if [ -z "$id" ]; then
    # one build at a time on the rig's one GPU (owner, 2026-12-13): three builds sharing it each took 10-40 h, mostly
    # waiting for one another; a new build waits for a round in which none runs
    local busy free; read -r busy free < <(rig 'n=0; for f in ~/factory/changes/*/*/pid; do kill -0 "$(cat "$f")" 2>/dev/null && n=$((n + 1)); done; echo $n $(df -BG --output=avail ~ | tail -1 | tr -dc 0-9)' 2>/dev/null) || busy=0
    [[ $busy =~ ^[0-9]+$ ]] || busy=0
    if [ "$busy" -ge "$MAX_BUILDS" ]; then log "$repo#$n waiting: $busy build(s) running"; return 0; fi
    # a build needs room (clones, environments, images); below this the rig's disk is left to the owner (2026-12-15:
    # 87% full after 138 GB of image models)
    if [[ ${free:-} =~ ^[0-9]+$ ]] && [ "$free" -lt "$MIN_FREE_GB" ]; then log "$repo#$n waiting: the rig has $free GB free (a build needs $MIN_FREE_GB)"; return 0; fi
    id="${repo//\//-}-$n/$(date +%s)"; dir=$RIG_HOME/factory/changes/$id
    sha=$(code_on_rig)
    text=$(jq -r --argjson it "$it" '"\($it.title)\n\n\($it.body // "")" + ([.[] | select(.kind == "owner" or .kind == "explore" or (.kind == "reply" and (.body | contains("Before building this, one question:")))) | (if .kind == "owner" then "Owner: " elif .kind == "explore" then "Found when the factory used the live app (fix these): " else "Factory clarification: " end) + (.body | sub("^<!-- gflo:[a-z]+ -->\n"; ""))] | if length > 0 then "\n\nLater requirements and clarifications:\n\n" + join("\n\n---\n\n") else "" end)' <<<"$comments")
    # the last attempt the factory makes on its own gets its plan from the hybrid master (Codex on acer, in the background:
    # the master's plan is waited for, and a master that fails or times out leaves the plan to the local planner)
    local planned=0 attempt; attempt=$(( $(retries "$comments") + 1 ))
    if [ "$MASTER_ON" = 1 ] && [ "$AUTO_ATTEMPTS" -gt 0 ] && [ "$attempt" -eq $((AUTO_ATTEMPTS + 1)) ]; then
      local mdir=$MASTER_DIR/${repo//\//-}-$n-$(jq -r '[.[] | select(.kind == "owner" or .kind == "retry")] | length' <<<"$comments")
      if [ ! -e "$mdir/done" ]; then
        if [ ! -e "$mdir/started" ]; then
          mkdir -p "$mdir" && printf '%s\n' "$text" > "$mdir/request.txt" &&
            rig "cd ~/gflo-mm/$sha && python3 ops/factory/request.py earlier --out $dir" > "$mdir/earlier.json" ||
            { log "$repo#$n could not prepare the master's plan"; return 0; }
          date +%s > "$mdir/started"
          $MASTER_LAUNCH bash -c '"$0" "$1" "$2" "$3" "$4" 2> "$5/error"; touch "$5/done"' \
            "$MASTER" "$target" "$mdir/request.txt" "$mdir/earlier.json" "$mdir/plan.json" "$mdir" ||
            touch "$mdir/done"
          log "$repo#$n asking the master for the last attempt's plan"; return 0
        fi
        [ $(( $(date +%s) - $(cat "$mdir/started") )) -lt $((MASTER_WAIT_MIN * 60)) ] && { log "$repo#$n waiting for the master"; return 0; }
        echo "no answer within $MASTER_WAIT_MIN minutes" > "$mdir/error"; touch "$mdir/done"
      fi
      if [ -s "$mdir/plan.json" ]; then planned=1; else log "$repo#$n the master gave no plan ($(head -c 200 "$mdir/error" 2>/dev/null)), planning locally"; fi
    fi
    local generation; generation=$(jq '[.[] | select(.kind == "owner")] | length' <<<"$comments")
    rig "mkdir -p $dir && jq --arg m \"$MODEL\" --arg b \"$RIG_HOME/factory/changes/${repo//\//-}-$n/request-budget-$generation.json\" --slurpfile r ~/gflo-mm/$sha/ops/models/registry.json '.model = \$m | .reasoning = (\$r[0].models[\$m].reasoning // .reasoning) | .budget_file = \$b | .budget_attempt = \"$id\"' '$FACTORY_CONFIG' > $dir/config.json" || { log "$repo#$n could not prepare a build"; return 0; }
    ssh -o BatchMode=yes "$RIG" "cat > $dir/request.txt" <<<"$text" &&
      ssh -o BatchMode=yes "$RIG" "cat > $dir/title.txt" <<<"$title" || { log "$repo#$n could not upload the request"; return 0; }
    [ "$planned" = 0 ] || ssh -o BatchMode=yes "$RIG" "cat > $dir/plan.json" < "$mdir/plan.json" || { log "$repo#$n could not upload the master's plan"; return 0; }
    # the note first: a lost note must not let the next round start a second build (a lost start is reported as died)
    [ "$target" != "$repo" ] && where="I created the repository $WEB/$target for it; "
    local ending="then opens a pull request for you to approve"
    api "$API/repos/$target/topics" 2>/dev/null | jq -e --arg t "$AUTOMERGE_TOPIC" '.topics | index($t)' >/dev/null &&
      ending="then opens a pull request and merges it on its own once its checks pass (decision 007)"
    comment "$repo" "$n" building "Got it: ${where}building this on the rig. The factory plans small steps, builds and tests each one, checks the whole change against what you asked, $ending. This usually takes from 30 minutes to a few hours (it shares the GPU with other work). I'll post the outcome here."$'\n\n'"<sub>GFLO factory · $MODEL · run \`$id\`</sub>" || return 0
    start_run "$repo" "$n" "$target" "$dir" "$sha" "$planned" || { log "$repo#$n could not start a build"; return 0; }
    log "$repo#$n building $id"; return 0
  fi
  dir=$RIG_HOME/factory/changes/$id
  out=$(rig "jq -c . $dir/status.json 2>/dev/null || echo '{}'; kill -0 \$(cat $dir/pid 2>/dev/null) 2>/dev/null && echo alive || echo dead; jq -c '{summary: (.final.summary // \"\"), question: (.intent.question // \"\"), stopped: (.outcome.stopped_at // \"\")}' $dir/engine/record.json 2>/dev/null || echo '{}'") \
    || { log "$repo#$n could not read build $id"; return 0; }
  status=$(sed -n 1p <<<"$out"); alive=$(sed -n 2p <<<"$out"); record=$(sed -n 3p <<<"$out")
  [ "$(jq -r '.phase // ""' <<<"$status")" = failed ] && outcome=failed || outcome=$(jq -r 'if .phase == "done" then .outcome else "" end' <<<"$status")
  [ -z "$outcome" ] || rig "rm -f -- $dir/hosted-auth.json" >/dev/null 2>&1 || true
  if [ "$outcome" = failed ] && { grep -qi 'usage limit' <<<"$(jq -r '.error // ""' <<<"$status")" ||
       [ -n "$(rig "grep -rlis 'hit your usage limit' $dir/engine 2>/dev/null | head -1" 2>/dev/null)" ]; }; then
    # the hosted model's usage limit (2026-12-14, twice): not the request's fault nor the factory's, so no attempt is spent
    # and nothing is healed; the same run resumes once the limit has had time to lift (at most LIMIT_RESUMES times)
    local hit resumes; hit=$(rig "cat $dir/limit-at 2>/dev/null" 2>/dev/null) || hit=""
    resumes=$(rig "cat $dir/limit-resumes 2>/dev/null" 2>/dev/null) || resumes=""
    if [ "${resumes:-0}" -lt "$LIMIT_RESUMES" ] 2>/dev/null; then
      if [ -z "$hit" ]; then rig "date +%s > $dir/limit-at" >/dev/null || true; hit=$(date +%s); fi
      if [ $(( $(date +%s) - hit )) -lt "$LIMIT_WAIT_S" ]; then
        log "$repo#$n build $id waiting for the hosted model's usage limit (no attempt spent)"; return 0
      fi
      if sha=$(code_on_rig) && rig "echo $((${resumes:-0} + 1)) > $dir/limit-resumes && rm -f $dir/limit-at" &&
          start_run "$repo" "$n" "$target" "$dir" "$sha"; then
        log "$repo#$n resumed $id after the hosted model's usage limit ($((${resumes:-0} + 1)) of $LIMIT_RESUMES)"; return 0
      fi
    fi
  fi
  if [ -z "$outcome" ]; then
    [ "$alive" = alive ] && { log "$repo#$n build $id running"; return 0; }
    # gone without an outcome (2026-12-11: the rig's WSL restarted under two builds): the same run carries on where it
    # stopped, without spending an attempt; only a run that keeps vanishing counts as died
    local resumed; resumed=$(rig "cat $dir/resumes 2>/dev/null" 2>/dev/null) || resumed=""
    if [ "${resumed:-0}" -lt "$RESUMES" ] 2>/dev/null && sha=$(code_on_rig) && rig "echo $((${resumed:-0} + 1)) > $dir/resumes" &&
        start_run "$repo" "$n" "$target" "$dir" "$sha"; then
      log "$repo#$n resumed $id ($((${resumed:-0} + 1)) of $RESUMES)"; return 0
    fi
    if jq -e '.phase == "reconciling" or .phase == "publishing"' <<<"$status" >/dev/null; then
      log "$repo#$n publication unresolved for $id. Inspect the branch and pull request before resuming."
      return 0
    fi
    outcome=died
  fi
  case $outcome in
    delivered)
      pr=$(jq -r .pr <<<"$status")
      # a release is done once: later rounds (while the live app is explored) do not merge, deploy or route again
      local done; done=$(rig "cat $dir/released 2>/dev/null" 2>/dev/null) || done=""
      if [ -z "$done" ]; then
        done=$(finish "$repo" "$n" "$title" "$link" "$pr" "$dir" "$(jq -r '.head // ""' <<<"$status")" \
          "$(jq -r '.verification_version // 0' <<<"$status")")
        case $done in live\ *) ssh -o BatchMode=yes "$RIG" "cat > $dir/released" <<<"$done" || true ;; esac
      fi
      case $done in
        live\ *)
          local url=${done#live } ex report seen
          ex=$(explored "$repo" "$n" "$dir" "$url")
          [ "$ex" = running ] && { log "$repo#$n live at $url, exploring: running"; return 0; }
          report=$(rig "cd ~/gflo-mm/$(code_on_rig) && python3 ops/factory/explore.py show $dir/explore" 2>/dev/null) || report=""
          if [ "$ex" = gaps ]; then
            local rounds; rounds=$(explore_rounds "$comments")
            if [ "$rounds" -lt "$EXPLORE_ROUNDS" ]; then
              comment "$repo" "$n" explore "It is live at $url, but when I used it I found gaps, so I'm building a fix on my own (round $((rounds + 1)) of $EXPLORE_ROUNDS):"$'\n\n'"$report" &&
                log "$repo#$n explored $url: gaps, building a fix"
              return 0
            fi
            comment "$repo" "$n" stuck "It is live at $url, but when I used it I still found gaps after $EXPLORE_ROUNDS rounds of fixes:"$'\n\n'"$report"$'\n\n'"Reply here with what matters most and I'll build it." && {
              add_label "$repo" "$n" stuck; notify high "Needs you: $title" "The factory's change for $repo#$n is live but still has gaps." "$url"; }
            log "$repo#$n explored $url: gaps remain"; return 0
          fi
          if [ "$ex" = ok ]; then seen="I used it in a browser and checked it against your request: ${report:-every criterion met}"
          else seen="I could not check it in a browser this time (${report:-the exploration failed}); please look yourself."; fi
          comment "$repo" "$n" reply "Done: built, tested, merged and live at $url"$'\n\n'"$(jq -r .summary <<<"$record")"$'\n\n'"$seen"$'\n\n'"Pull request: $pr. Its checks passed, so the factory merged it on its own (topic \`$AUTOMERGE_TOPIC\`) and deployed it: staged without backing systems, then switched with an automatic rollback. I closed this issue; reopen it and reply if something should change." &&
            { notify default "Live: $title" "The factory built, merged and deployed $repo#$n." "${done#live }"; close_issue "$repo" "$n"; }
          log "$repo#$n live $url (explored: $ex)"
          [ "$ex" != ok ] || propose_next "$target" "$repo#$n" "$dir"
          return 0 ;;
        applied\ *)
          comment "$repo" "$n" reply "Done: built, tested, merged and applied to the lab (${done#applied }) by $pr"$'\n\n'"$(jq -r .summary <<<"$record")"$'\n\n'"A dry run passed before the merge; after applying, every monitored target that was up stayed up and Forgejo, Grafana and Prometheus answered (decision 007). I closed this issue; reopen it and reply if something should change." &&
            { notify default "Applied: $title" "The factory changed the lab for $repo#$n; health checks passed." "$pr"; close_issue "$repo" "$n"; }
          log "$repo#$n applied"; return 0 ;;
        reverted\ *|lab-down\ *|not-applied\ *)
          case $done in
            reverted*) text="I merged and applied $pr, but it took something down (${done#reverted }), so I reverted it and applied the previous version; the lab is healthy again. Changes to the lab are paused until you remove ~/.local/state/gflo/labapply-paused on acer." ;;
            lab-down*) text="I merged and applied $pr, it took something down, and the lab did not recover after the automatic revert (${done#lab-down }). Please look now. Changes to the lab are paused." ;;
            *) text="I merged $pr but did not apply it: ${done#not-applied }. Apply it by hand or reply here." ;;
          esac
          comment "$repo" "$n" stuck "$text" && { add_label "$repo" "$n" stuck; notify high "Needs you: $title" "$text" "$pr"; }
          log "$repo#$n ${done%% *}"; return 0 ;;
        review\ *)
          comment "$repo" "$n" reply "Ready for review: $pr"$'\n\n'"$(jq -r .summary <<<"$record")"$'\n\n'"Not applied on its own: ${done#review }. Merge it to accept (then apply it), or close it and say here what should change." &&
            notify default "Ready to review: $title" "The factory opened a pull request for $repo#$n." "$pr"
          log "$repo#$n needs review: ${done#review }"; return 0 ;;
        deploy-failed)
          local why; why=$(rig "jq -r '.error // empty' $dir/deploy/status.json 2>/dev/null | tail -c 1500" 2>/dev/null) || why=""
          [ -n "$why" ] || why=$(rig "tail -c 1200 $dir/deploy/log" 2>/dev/null) || why=""
          autoretry "$repo" "$n" "$comments" "I built and merged $pr, but deploying it failed (the previous version, if any, stays live)." "$why" && return 0
          comment "$repo" "$n" stuck "I built and merged $pr, but deploying it failed, so the previous version (if any) stays live.$(tried "$comments") Reply here to have the factory try again."$'\n\n<details><summary>Technical details</summary>\n\n```\n'"$why"$'\n```\n</details>' && {
            add_label "$repo" "$n" stuck; notify high "Needs you: $title" "Deploying the factory's change for $repo#$n failed." "$link"; }
          log "$repo#$n deploy failed"; return 0 ;;
        waiting) log "$repo#$n $pr waiting for its checks"; return 0 ;;
        merged)
          comment "$repo" "$n" reply "Done: built, tested and merged $pr"$'\n\n'"$(jq -r .summary <<<"$record")"$'\n\n'"Its checks passed, so the factory merged it (this repository has the topic \`$AUTOMERGE_TOPIC\`). I closed this issue; reopen it and reply if something should change." &&
            { notify default "Done: $title" "The factory built and merged $repo#$n." "$pr"; close_issue "$repo" "$n"; }
          log "$repo#$n merged $pr"; return 0 ;;
        ci-failed)
          local where_pr=${pr#*//*/} checks; where_pr=${where_pr%/pulls/*}
          checks=$(api "$API/repos/$where_pr/pulls/${pr##*/}" | jq -r .head.sha | { read -r sha; api "$API/repos/$where_pr/commits/$sha/status"; } |
            jq -r '.statuses[]? | select(.status != "success") | "\(.context): \(.status) \(.description // "")"') || checks=""
          local head_sha since; head_sha=$(api "$API/repos/$where_pr/pulls/${pr##*/}" | jq -r .head.sha) || head_sha=""
          since=$(api "$API/repos/$where_pr/git/commits/$head_sha" | jq -r '.commit.committer.date // empty') || since=""
          [ -z "$since" ] || since=$(date -d "$since" +%s 2>/dev/null) || since=""  # (date -d "" would be midnight)
          [ -z "$since" ] || checks="$checks"$'\n\n'"$(ci_log "$where_pr" "$since")"  # what failed, for the next attempt
          ssh -o BatchMode=yes "$RIG" "cat > $dir/checks.txt" <<<"$checks" || true  # kept with the run: later attempts read it
          if autoretry "$repo" "$n" "$comments" "I built this and opened $pr, but its checks failed or did not run within an hour, so I closed it unmerged." "${checks:-no checks reported}"; then
            as_bot -X PATCH "$API/repos/$where_pr/pulls/${pr##*/}" -d '{"state": "closed"}' >/dev/null || log "$repo#$n could not close $pr"
            return 0
          fi
          comment "$repo" "$n" stuck "I built this and opened $pr, but its checks failed or did not run within an hour, so I did not merge it.$(tried "$comments") Reply here and I'll check it again (and build anew if it still fails)."$'\n\n'"<sub>gflo:checks · run \`$id\`</sub>" && {
            add_label "$repo" "$n" stuck; notify high "Needs you: $title" "Checks failed on the factory's pull request for $repo#$n." "$pr"; }
          log "$repo#$n checks failed on $pr"; return 0 ;;
      esac
      comment "$repo" "$n" reply "Ready for review: $pr"$'\n\n'"$(jq -r .summary <<<"$record")"$'\n\n'"Merge it to accept, or close it and say here what should change. Messages written here while it was building did not reach this build; repeat them in a new comment if they still apply." &&
        notify default "Ready to review: $title" "The factory opened a pull request for $repo#$n." "$pr"
      log "$repo#$n delivered $pr" ;;
    "needs owner")
      comment "$repo" "$n" reply "Before building this, one question: $(jq -r .question <<<"$record")"$'\n\n'"Reply here with the answer and I'll start." &&
        notify high "Needs you: $title" "The factory has a question on $repo#$n before it builds." "$link"
      log "$repo#$n needs owner" ;;
    *)
      case $outcome in
        stopped) if [ "$(jq -r .stopped <<<"$record")" = "queue did not start" ]; then
            text="I couldn't set up a build environment for this repository, so no step ran and nothing was proposed. This is a gap in the factory, not in your request."
          else text="I couldn't build this: step \`$(jq -r .stopped <<<"$record")\` did not pass its tests and review, so nothing was proposed."; fi ;;
        rejected) text="I built it, but the final check against your request failed, so nothing was proposed: $(jq -r .summary <<<"$record")" ;;
        *) text="The build stopped before it finished, so nothing was proposed." ;;
      esac
      local tail; tail=$( { jq -r '.error // empty' <<<"$status"; rig "tail -c 600 $dir/request.log" 2>/dev/null || true; } | tail -c 800)
      local evidence; evidence=$(jq -r '[(.final.summary // empty), ((.repairs // [])[] | "repair: " + (.diagnosis // ""))] | join("\n")' <<<"$(rig "cat $dir/engine/record.json" 2>/dev/null || echo '{}')" 2>/dev/null) || evidence=""
      healing "$repo" "$n" "$comments" "$dir" "$id" && return 0
      autoretry "$repo" "$n" "$comments" "$text" "$evidence"$'\n'"$tail" && return 0
      text="$text$(tried "$comments")"
      if comment "$repo" "$n" stuck "$text Reply here to retry; details that narrow the request help."$'\n\n<details><summary>Technical details</summary>\n\n'"Run \`$id\`, $outcome."$'\n\n```\n'"$tail"$'\n```\n</details>' ; then  # no ping for a lost note (QA 23c F4)
        add_label "$repo" "$n" stuck
        notify high "Needs you: $title" "The factory could not build $repo#$n. Reply in the thread to retry." "$link"
      fi
      log "$repo#$n build $outcome" ;;
  esac
}

handle() {  # REPO ISSUE_JSON
  local repo=$1 it=$2 n title labels comments waiting since busy issue out rc result text meta kind link web=0
  n=$(jq -r .number <<<"$it"); title=$(jq -r .title <<<"$it"); labels=$(jq -r '.labels[].name' <<<"$it")
  link="$WEB/$repo/issues/$n"
  grep -qx web <<<"$labels" && web=1
  comments=$(thread "$repo" "$n" | jq -c --arg bot "$BOT" \
    '[.[] | {user: .user.login, body, at: .created_at, kind: (if .user.login == $bot then (.body | capture("^<!-- gflo:(?<k>[a-z]+) -->").k // "note") else "owner" end)}]') \
    || { log "$repo#$n could not read its thread, next round"; return 0; }
  INTERVENTIONS+=$(jq -c --arg i "$repo#$n" --arg re "$RESCUE_RE" '{($i): [.[] | select(.kind == "owner" and (.body | test($re)))] | length}' <<<"$comments" 2>/dev/null || true)$'\n'
  # Waiting for the factory: no factory reply or stuck report after the latest owner message (the issue body counts).
  waiting=$(jq -r '[.[].kind] as $k | (($k | rindex("owner")) // -1) > ([($k | rindex("reply")) // -2, ($k | rindex("stuck")) // -2] | max)' <<<"$comments")
  # The factory's comments since the latest owner message: each milestone is said once per owner message.
  since=$(jq -r '[.[].kind] as $k | (($k | rindex("owner")) // -1) as $o | $k[$o + 1:][]' <<<"$comments")
  if grep -qx working <<<"$labels"; then  # the lock is ours, so a `working` label is left over from a crashed run
    drop_label "$repo" "$n" working; log "$repo#$n cleared a stale working label"
  fi
  if [ "$waiting" != true ]; then  # answered, nothing new from the owner: close it once the answer has stood a while
    local last; last=$(jq -r '[.[] | select(.kind != "owner")][-1] | "\(.kind) \(.at // "")"' <<<"$comments")
    if grep -qx question <<<"$labels" && [ "${last%% *}" = reply ] && [ -n "${last#* }" ] &&
       [ $(( $(date +%s) - $(date -d "${last#* }" +%s 2>/dev/null || date +%s) )) -ge "$CLOSE_ANSWERED_S" ]; then
      close_issue "$repo" "$n"; log "$repo#$n closed: answered, no follow-up"
    fi
    return 0
  fi
  grep -qx factory-proposed <<<"$labels" && return 0  # the factory's own proposals wait for the owner to accept them
  kind=$(kind_of "$repo" "$n" "$labels" "$(jq -r '.body // ""' <<<"$it")")
  grep -qx stuck <<<"$labels" && drop_label "$repo" "$n" stuck
  if [ "$kind" = change ]; then change "$repo" "$n" "$it" "$comments" "$title" "$link"; return 0; fi
  if [ "$kind" = project ]; then project "$repo" "$n" "$it" "$comments" "$title" "$link"; return 0; fi
  busy=""; [ -z "${GFLO_IGNORE_BUSY:-}" ] && busy=$(gpu_busy || true)
  if [ "${busy%% *}" = lease ]; then
    # GPU lease (unit 28): the answer below waits for a factory lease, which the benchmark hands over at its next
    # checkpoint (between items); say so once, then wait instead of skipping
    grep -qx queued <<<"$since" || comment "$repo" "$n" queued "Got it. The GPU is busy with a benchmark right now; it hands the GPU over when its current task ends (usually minutes, up to about 40 minutes for the longest tasks). I'll answer here then." || true
    log "$repo#$n waiting for the GPU lease"
  elif [ -n "$busy" ]; then
    busy=${busy#unleased }
    YIELD=1  # a benchmark under no lease: it is asked to give way while a question waits
    grep -qx queued <<<"$since" && return 0
    comment "$repo" "$n" queued "Got it. The GPU is busy with a benchmark right now (\`${busy%% *}\`); I'll answer here as soon as it is free." || true
    log "$repo#$n queued"; return 0
  elif ! grep -qxE 'ack|queued' <<<"$since"; then
    comment "$repo" "$n" ack "Got it, looking into it now. The answer will appear here, usually within a few minutes." || true
  fi
  add_label "$repo" "$n" working; log "$repo#$n answering"
  issue=$(jq --arg repo "$repo" --argjson it "$it" \
    '{repo: $repo, number: $it.number, title: $it.title, body: $it.body,
      comments: [.[] | select(.kind == "owner" or .kind == "reply") | {user, body: (.body | sub("^<!-- gflo:[a-z]+ -->\n"; ""))}]}' \
    <<<"$comments")  # stdin: a long thread passes the 128 KiB limit of one argument
  out=$(answer "$repo" "$n" "$issue" "$web" 2>"$ERR") || true
  rc=$(head -1 <<<"$out"); result=$(tail -n +2 <<<"$out")
  text=$(jq -r '.answer // empty' <<<"$result" 2>/dev/null || true)
  drop_label "$repo" "$n" working
  if [ "$rc" = 75 ] && [ "$LEASED" = 1 ]; then  # the GPU was not handed over in time: still queued, retry next round
    log "$repo#$n no GPU lease within ${LEASE_WAIT_S}s, retrying later"; return 0
  fi
  if [ "$rc" = 0 ] && [ -n "$text" ]; then
    meta=$(jq -r '"researcher · \(.mode) tools · \(.calls) tool calls · \(.seconds) s\(if .forced then " · answered at the tool budget" else "" end)"' <<<"$result")
    if comment "$repo" "$n" reply "$text"$'\n\n'"<sub>GFLO factory · $MODEL · $meta</sub>"; then  # no "Answered" ping for a lost reply
      notify default "Answered: $title" "The factory answered $repo#$n. Reply in the thread to ask more; it closes after a few days without follow-up." "$link"
      log "$repo#$n answered"
    fi
  else
    comment "$repo" "$n" stuck "I couldn't finish this one. Reply here (anything, for example \"retry\") and I'll try again."$'\n\n<details><summary>Technical details</summary>\n\n'"Exit ${rc:-?}. Error tail:"$'\n\n```\n'"$(tail -c 800 "$ERR")"$'\n```\n</details>' || true
    add_label "$repo" "$n" stuck
    notify high "Needs you: $title" "The factory got stuck on $repo#$n. Reply in the thread to retry." "$link"
    log "$repo#$n stuck rc=$rc"
  fi
}

YIELD=0
hand_action() {  # REPO N: one more recorded hand action on the issue
  local known; known=$(cat "$INTERVENTIONS_FILE" 2>/dev/null || echo '{}')
  mkdir -p "$(dirname "$INTERVENTIONS_FILE")"
  jq -c --arg i "$1#$2" '.[$i].hand = ((.[$i].hand // 0) + 1)' <<<"$known" > "$INTERVENTIONS_FILE.new" && mv "$INTERVENTIONS_FILE.new" "$INTERVENTIONS_FILE"
}
if [ "${1:-}" = --intervention ]; then  # REPO N TEXT: a hand action on an issue, for the rescue counter
  shift
  [[ $# = 3 && $1 =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && $2 =~ ^[0-9]+$ && -n $3 ]] || { echo "usage: issues.sh --intervention OWNER/REPO N TEXT" >&2; exit 2; }
  hand_action "$1" "$2"; ROUND=1; log "$1#$2 intervention: $3"; exit 0
fi
if [ "${1:-}" = --stop ]; then  # REPO N TEXT: by hand, stop every process of the issue's builds on the rig (an intervention)
  # 2026-12-13: killing a build's request.py left its change queue running, holding the GPU for 45 minutes while the
  # next build waited; every process whose command line names the issue's run folders goes. The loop resumes a stopped
  # build on its next round (up to GFLO_RESUMES); close the issue to park it.
  shift
  [[ $# = 3 && $1 =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && $2 =~ ^[0-9]+$ && -n $3 ]] || { echo "usage: issues.sh --stop OWNER/REPO N TEXT" >&2; exit 2; }
  folder="factory/change[s]/${1//\//-}-$2/"  # the bracket keeps the pattern from matching the shell that runs it
  # pkill, not kill $pids: the rig's login shell is zsh, which passes "$pids" as one word, so kill refused it and the
  # build kept running while the log said stopped (control-plane#1, 2026-12-13)
  stopped=$(rig "pgrep -f '$folder' | tr '\n' ' '; pkill -TERM -f '$folder'; sleep 3; pkill -KILL -f '$folder'; true" 2>/dev/null) || stopped=
  hand_action "$1" "$2"; ROUND=1; log "$1#$2 stopped by hand (processes: ${stopped:-none}): $3"; exit 0
fi
if [ "${1:-}" = --finish ]; then  # by hand: a release the loop did not finish; its outcome is an event and an intervention
  shift
  out=$(finish "$@"); echo "$out"
  hand_action "$1" "$2"; ROUND=1; log "$1#$2 ${out:-nothing} (released by hand with --finish)"
  exit 0
fi

ROUND=1
# Publish only repository names, never the API response or owner credentials.
if catalog=$(repos); then
  printf '%s\n' "$catalog" | ssh -o BatchMode=yes "$RIG" 'mkdir -p ~/factory/loop && cat > ~/factory/loop/repos.tmp && mv ~/factory/loop/repos.tmp ~/factory/loop/repos.txt' || log "catalog refresh failed"
else
  catalog=
fi
while read -r repo; do
  [ -n "$repo" ] || continue
  # every open issue, filtered here by its factory label: Forgejo answers a label filter from its search index, which
  # can lag (2026-12-14: control-plane#22 and #23 went unseen for 55 minutes after they were filed)
  while read -r it; do handle "$repo" "$it"; done < <(api "$API/repos/$repo/issues?state=open&type=issues&limit=50" |
    jq -c '.[] | select(any(.labels[]?; .name == "factory"))')
done <<< "$catalog"
# Self-improvement (owner 2026-12-11: "factory has to be autonomous"): at most every GFLO_IMPROVE_EVERY_S, once the rig
# has a ledger of finished builds, ops/factory/improve.py looks for a problem in the factory itself that recurs across
# them and may file one change request on the factory's own repository (label self-improvement); the loop above then
# builds it into a pull request like any other change. Merging stays with the owner.
# Off unless GFLO_IMPROVE_EVERY_S is set to a number of seconds (owner 2026-12-13: the factory builds apps, not itself;
# 2026-12-14 a very long interval did not keep it off: with no stamp yet it ran at once and filed gradrix/gflo#3).
IMPROVE_EVERY_S=${GFLO_IMPROVE_EVERY_S:-off}
IMPROVE_STAMP=${GFLO_IMPROVE_STAMP:-$HOME/.local/state/gflo-issues/improve.stamp}
improve() {
  local sha dir hold=""
  [[ $IMPROVE_EVERY_S =~ ^[0-9]+$ ]] || return 0
  if [ -f "$IMPROVE_STAMP" ] && [ $(( $(date +%s) - $(stat -c %Y "$IMPROVE_STAMP") )) -lt "$IMPROVE_EVERY_S" ]; then return 0; fi
  [ "$(rig 'test -s ~/factory/ledger.jsonl && echo ledger' 2>/dev/null || true)" = ledger ] || return 0
  # one at a time: a batch-class run can wait hours behind factory builds, and every 6 h another was queued behind it
  # (2026-12-13: two waiting at once); the next one starts once the last has finished
  [ "$(rig "pgrep -f 'factory/improve[.]py run' >/dev/null && echo busy" 2>/dev/null || true)" = busy ] && return 0
  mkdir -p "$(dirname "$IMPROVE_STAMP")" && touch "$IMPROVE_STAMP"
  sha=$(code_on_rig) || { log "self-improvement: code not on the rig"; return 0; }
  dir="~/factory/improve/$(date +%s)"
  [ "$LEASED" = 1 ] && hold="$LEASE run --name factory-improve --class batch --"
  if rig "mkdir -p $dir && jq --arg m \"$MODEL\" --slurpfile r ~/gflo-mm/$sha/ops/models/registry.json '.model = \$m | .reasoning = (\$r[0].models[\$m].reasoning // .reasoning)' ~/rolebench/base.json > $dir/config.json && cd ~/gflo-mm/$sha && { nohup $hold python3 ops/factory/improve.py run --config $dir/config.json > $dir/result.json 2> $dir/improve.log < /dev/null & }"; then
    log "self-improvement started ($dir)"
  else log "self-improvement could not start"; fi
}
improve || true
# Branch sweep (owner 2026-12-12: "many branches appearing"): merged pull requests delete their branch; a factory
# branch whose pull request was closed without merging (a newer attempt replaced it) or that never got one is deleted
# once it is a day old (a running build pushes its branch shortly before opening the pull request). Hourly.
SWEEP_EVERY_S=${GFLO_SWEEP_EVERY_S:-3600}
SWEEP_STAMP=${GFLO_SWEEP_STAMP:-$HOME/.local/state/gflo-issues/sweep.stamp}
sweep_branches() {
  local repo open branch stamp
  [ "$SWEEP_EVERY_S" -gt 0 ] || return 0  # 0: off
  if [ -f "$SWEEP_STAMP" ] && [ $(( $(date +%s) - $(stat -c %Y "$SWEEP_STAMP") )) -lt "$SWEEP_EVERY_S" ]; then return 0; fi
  mkdir -p "$(dirname "$SWEEP_STAMP")" && touch "$SWEEP_STAMP"
  while read -r repo; do
    open=$(api "$API/repos/$repo/pulls?state=open&limit=50" | jq -r '.[].head.ref') || continue
    while read -r branch stamp; do
      [ -n "$branch" ] && ! grep -qxF "$branch" <<<"$open" || continue
      [ $(( $(date +%s) - $(date -d "$stamp" +%s 2>/dev/null || date +%s) )) -ge 86400 ] || continue
      as_bot -X DELETE "$API/repos/$repo/branches/${branch//\//%2F}" >/dev/null && log "$repo deleted branch $branch (no open pull request)" ||
        log "$repo could not delete branch $branch"
    done < <(api "$API/repos/$repo/branches?limit=100" | jq -r '.[] | select(.name | startswith("gflo/issue-")) | "\(.name) \(.commit.timestamp // "")"' || true)
  done < <(repos)
}
sweep_branches || true
# Yield flag for the rig queue: present while a question waits behind a benchmark, removed once none does.
if [ "$YIELD" = 1 ]; then rig "mkdir -p ~/rolebench/queue && touch ~/rolebench/queue/yield" || true
else rig "rm -f ~/rolebench/queue/yield" || true; fi
