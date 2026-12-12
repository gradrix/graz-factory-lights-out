#!/usr/bin/env bash
# Trusted owner controller only: stage a disposable OAuth access profile.
# Usage: MIN_TTL=600 hosted_auth.sh RIG /absolute/private/run/auth.json
# GFLO_CODEX_AUTH_SOURCE defaults to the owner's ~/.codex/auth.json.
# No model-supplied arguments, refresh capability, owner config, or copy-back.
set -euo pipefail
umask 077
die() { echo "$1" >&2; exit 2; }
[ "$#" = 2 ] || die 'usage: hosted_auth.sh RIG ABSOLUTE_OUT_AUTH'
rig=$1 destination=$2
[[ $rig =~ ^[A-Za-z0-9][A-Za-z0-9_.@-]{0,253}$ ]] || die 'invalid rig destination'
[[ $destination =~ ^/[A-Za-z0-9_./-]+$ && $destination != */ && $destination != *//* ]] || die 'invalid runtime auth path'
[[ /${destination#/}/ != */./* && /${destination#/}/ != */../* && /${destination#/}/ != */.codex/* ]] || die 'invalid runtime auth path'
minimum=${MIN_TTL:-600}
[[ $minimum =~ ^[0-9]{1,6}$ ]] || die 'invalid credential lifetime requirement'
minimum=$((10#$minimum))
[ "$minimum" -ge 60 ] && [ "$minimum" -le 604800 ] || die 'invalid credential lifetime requirement'
source=${GFLO_CODEX_AUTH_SOURCE:-$HOME/.codex/auth.json}
[ -r "$source" ] && [ -f "$source" ] || die 'owner OAuth profile unavailable'
work=$(mktemp -d)
cleanup() { rm -rf -- "$work"; }
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
now=$(date +%s)
# Project an explicit narrow schema before transport. JWT exp is a freshness
# preflight, not signature verification; the provider still authenticates it.
# stderr is intentionally suppressed so malformed owner values cannot leak.
if ! jq -se --argjson earliest "$((now + minimum))" '
  select(length == 1) | .[0] |
  select(.auth_mode == "chatgpt" and (.OPENAI_API_KEY == null)) |
  select(.tokens | type == "object") |
  select(all(.tokens.access_token, .tokens.id_token, .tokens.account_id;
    type == "string" and length > 0 and (test("\\s") | not))) |
  .tokens as $tokens |
  ($tokens.access_token | split(".")) as $jwt |
  select(($jwt | length) == 3 and all($jwt[]; test("^[A-Za-z0-9_-]+$"))) |
  ($jwt[1] | gsub("-"; "+") | gsub("_"; "/") | @base64d | fromjson | .exp) as $expiry |
  select(($expiry | type) == "number" and ($expiry | floor) == $expiry and $expiry >= $earliest) |
  # Codex 0.177 reads a login without last_refresh as "Not logged in" (2026-12-12: every staged run failed so)
  {auth_mode:"chatgpt", OPENAI_API_KEY:null, tokens:{access_token:$tokens.access_token,
    id_token:$tokens.id_token,account_id:$tokens.account_id,refresh_token:""},
    last_refresh:(if (.last_refresh | type) == "string" and (.last_refresh | test("^[0-9T:.Z+-]{10,40}$")) then .last_refresh else (now | todate) end)}
' "$source" > "$work/access.json" 2>/dev/null; then
  die 'owner OAuth access credential invalid or insufficient lifetime'
fi
chmod 600 "$work/access.json"
# POSIX quoting crosses SSH's outer login shell before the explicit Bash;
# SSH receives no credential in argv/environment, only the sanitized stdin.
remote_script=$(cat <<'REMOTE'
set -euo pipefail
umask 077
destination=$1
directory=$(dirname -- "$destination")
# Reject symlink ancestors or destinations before any write/chmod.
[ "$(realpath -m -- "$destination")" = "$destination" ]
mkdir -p -- "$directory"
[ -O "$directory" ] && [ ! -L "$directory" ]
chmod 700 "$directory"
[ ! -e "$destination" ] || { [ -f "$destination" ] && [ -O "$destination" ]; }
temporary=$(mktemp "$destination.tmp.XXXXXX")
trap 'rm -f -- "$temporary"' EXIT
cat > "$temporary"
chmod 600 "$temporary"
mv -fT -- "$temporary" "$destination"
REMOTE
)
posix_quote() {
  local value=$1
  printf "'%s'" "${value//\'/\'\\\'\'}"
}
remote_command="bash -c $(posix_quote "$remote_script") -- $(posix_quote "$destination")"
if ! ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=2 \
  "$rig" "$remote_command" < "$work/access.json" >/dev/null 2>/dev/null; then
  die 'runtime access credential staging failed'
fi
