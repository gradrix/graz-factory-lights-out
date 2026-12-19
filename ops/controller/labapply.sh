#!/usr/bin/env bash
# Apply a factory change to home-lab on its own (product decision 007, "home-lab"). Trusted side: runs on acer, called
# by the issue loop for repositories with the topic gflo-autoapply.
#
#   labapply.sh check REF     which playbooks REF changes, and a dry run (--check --diff) of each; prints the playbooks
#   labapply.sh apply REF     REF is merged main: apply them, compare the lab's health before and after, revert on harm
#
# Bounded on purpose:
# - only changes whose effect is known: a top-level playbook, or a role used by at most 3 playbooks other than site.yml;
#   Markdown anywhere needs no apply. Anything else (group_vars, host_vars, inventory, shared tasks and templates,
#   site.yml, services/ code, scripts) is refused and waits for the owner.
# - health: the Prometheus targets that are down (`up == 0`, `probe_success == 0`) and the core names, read before the
#   apply and again after GFLO_LABAPPLY_SETTLE_S; a target that was up and is now down, or a core name that stops
#   answering, is harm. Then the merge is reverted (pushed as a new commit), the playbooks applied again, health read.
# - circuit breaker: after any revert, or more than GFLO_LABAPPLY_DAILY applies in a day, nothing more is applied until
#   the owner removes ~/.local/state/gflo/labapply-paused.
# Exit: 0 done; 1 refused or check failed (nothing changed); 2 harm, reverted and healthy again; 3 harm and the lab did
# not recover after the revert (page the owner).
set -euo pipefail
CLONE=${GFLO_HOMELAB_CLONE:-$HOME/.local/state/gflo/home-lab}
REMOTE=${GFLO_HOMELAB_REMOTE:-ssh://git@git.ts.vpn.lmgx.site:2222/gradrix/home-lab.git}
VAULT=${GFLO_VAULT_PASS:-$HOME/repos/home-lab/ansible/.vault_pass.txt}
PROM=${GFLO_PROMETHEUS:-https://prometheus.ts.vpn.lmgx.site}
CORE=${GFLO_ROUTE_CORE:-https://git.ts.vpn.lmgx.site/api/healthz https://grafana.ts.vpn.lmgx.site/api/health https://prometheus.ts.vpn.lmgx.site/-/ready}
SETTLE_S=${GFLO_LABAPPLY_SETTLE_S:-180}
DAILY=${GFLO_LABAPPLY_DAILY:-4}
ANSIBLE=${GFLO_ANSIBLE:-ansible-playbook}
STATE=${GFLO_LABAPPLY_STATE:-$HOME/.local/state/gflo}
PAUSED=$STATE/labapply-paused
log() { echo "$(date -Is) labapply: $*" >&2; }

[ $# -eq 2 ] && [[ $1 =~ ^(check|apply)$ ]] && [[ $2 =~ ^[0-9a-f]{7,40}$ ]] || { echo "usage: labapply.sh check|apply SHA" >&2; exit 64; }
action=$1 ref=$2
mkdir -p "$STATE"
LOCK="${XDG_RUNTIME_DIR:-/tmp}/gflo-route.lock"
# One lab change at a time, routes included. A caller that already holds the lock on fd 8 (Hermes infrarelease holds
# it from its pause check through the merge) passes it down: flock on that same open file returns at once.
[ "$(readlink -f /proc/$$/fd/8 2>/dev/null)" = "$(readlink -f "$LOCK")" ] || exec 8>"$LOCK"
flock 8
if [ -f "$PAUSED" ]; then log "paused: $(cat "$PAUSED")"; exit 1; fi
if [ ! -d "$CLONE/.git" ]; then mkdir -p "$(dirname "$CLONE")"; git clone -q "$REMOTE" "$CLONE"; fi
git -C "$CLONE" fetch -q origin '+refs/heads/*:refs/remotes/origin/*' '+refs/pull/*/head:refs/remotes/origin/pull/*'
git -C "$CLONE" cat-file -e "$ref^{commit}" 2>/dev/null || { log "unknown commit $ref"; exit 1; }

playbooks() {  # the playbooks REF changes relative to its merge base with main, or "refuse: why"
  local base files f role users out=()
  base=$(git -C "$CLONE" merge-base origin/main "$ref")
  [ "$action" = apply ] && base=$(git -C "$CLONE" rev-parse "$ref^1")  # a merge commit: compare with main before it
  files=$(git -C "$CLONE" diff --name-only "$base" "$ref")
  [ -n "$files" ] || { echo "refuse: no changes"; return; }
  while read -r f; do
    case $f in
      *.md) ;;
      ansible/site.yml) echo "refuse: $f (every host)"; return ;;
      ansible/*/*) if [[ $f =~ ^ansible/roles/([A-Za-z0-9_-]+)/ ]]; then
          role=${BASH_REMATCH[1]}
          users=$(cd "$CLONE/ansible" && grep -lE "^\s*-?\s*(role:\s*)?$role\s*$|role:\s*$role\b" ./*.yml 2>/dev/null | sed 's#^\./##' | grep -vx site.yml || true)
          [ -n "$users" ] || { echo "refuse: role $role is used by no playbook but site.yml"; return; }
          out+=($users)
        else echo "refuse: $f (shared configuration)"; return; fi ;;
      ansible/*.yml) out+=("${f#ansible/}") ;;
      *) echo "refuse: $f (not an Ansible playbook or role)"; return ;;
    esac
  done <<<"$files"
  printf '%s\n' "${out[@]}" | sort -u | grep -v '^$' || true
}

down() {  # the Prometheus targets that are down now, one "job instance" per line (sorted); fails when unreadable
  local q out
  for q in 'up == 0' 'probe_success == 0'; do
    out=$(curl -sf -m 20 --get "$PROM/api/v1/query" --data-urlencode "query=$q") || return 1
    jq -r '.data.result[] | "\(.metric.job) \(.metric.instance) \(.metric.service // "")"' <<<"$out"
  done | sort -u
}
core_ok() { local url code; for url in $CORE; do code=$(curl -s -o /dev/null -m 15 -w '%{http_code}' "$url" || true); [[ $code =~ ^[23] ]] || { log "$url answered ${code:-nothing}"; return 1; }; done; }
run_books() {  # MODE BOOKS...: MODE check (dry run) or apply
  local mode=$1 book; shift
  for book in "$@"; do
    (cd "$CLONE/ansible" && timeout 3600 $ANSIBLE "$book" ${mode/apply/} --vault-password-file "$VAULT") >&2 || { log "$book failed ($mode)"; return 1; }
  done
}

git -C "$CLONE" checkout -q --detach "$ref"
mapfile -t books < <(playbooks)
if [ "${#books[@]}" -gt 0 ] && [[ ${books[0]} == refuse:* ]]; then log "${books[0]}"; echo "${books[0]}"; exit 1; fi
[ "${#books[@]}" -le 3 ] || { echo "refuse: ${#books[@]} playbooks (${books[*]}), at most 3"; exit 1; }

if [ "$action" = check ]; then
  [ "${#books[@]}" -eq 0 ] || run_books "--check --diff" "${books[@]}" || { echo "dry run failed"; exit 1; }
  printf '%s\n' "${books[@]}"; exit 0
fi

# apply
today=$(date +%F); count=$(grep -c "^$today " "$STATE/labapply.log" 2>/dev/null || true)
[ "${count:-0}" -lt "$DAILY" ] || { echo "$today: $DAILY applies today, pausing" > "$PAUSED"; log "daily limit"; exit 1; }
[ "${#books[@]}" -gt 0 ] || { echo "nothing to apply"; exit 0; }
core_ok || { log "the lab does not answer before the change: not applying"; exit 1; }
before=$(down) || { log "Prometheus unreadable: not applying"; exit 1; }
echo "$today $(date +%T) $ref ${books[*]}" >> "$STATE/labapply.log"
ok=1; run_books apply "${books[@]}" || ok=0
sleep "$SETTLE_S"
after=$(down) || after="prometheus unreadable"
harm=$(comm -13 <(printf '%s\n' "$before") <(printf '%s\n' "$after") | grep -v '^$' || true)
if [ "$ok" = 1 ] && [ -z "$harm" ] && core_ok; then printf '%s\n' "${books[@]}"; exit 0; fi
log "harm after applying ${books[*]}: ${harm:-playbook failed or core names down}"
echo "$(date -Is) reverted $ref (${books[*]}): ${harm:-playbook failed or core names down}" > "$PAUSED"
git -C "$CLONE" checkout -q main 2>/dev/null || git -C "$CLONE" checkout -q -B main origin/main
git -C "$CLONE" reset -q --hard origin/main
if git -C "$CLONE" cat-file -e "$ref^2" 2>/dev/null; then revert=(-m 1); else revert=(); fi
git -C "$CLONE" -c user.name=gflo-labapply -c user.email=factory@gflo.local revert --no-edit "${revert[@]}" "$ref" >/dev/null
git -C "$CLONE" push -q origin HEAD:main || log "could not push the revert"
run_books apply "${books[@]}" || true
sleep "$SETTLE_S"
after=$(down) || after="prometheus unreadable"
harm=$(comm -13 <(printf '%s\n' "$before") <(printf '%s\n' "$after") | grep -v '^$' || true)
echo "${harm:-}" | head -20
if [ -z "$harm" ] && core_ok; then exit 2; fi
log "the lab did not recover after the revert"; exit 3
