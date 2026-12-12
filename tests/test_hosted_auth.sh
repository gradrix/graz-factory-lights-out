#!/usr/bin/env bash
# Offline transport fixture: no real SSH, login, backend, or credential reads.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin" "$work/run"
cat > "$work/bin/ssh" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' called >> "$MOCK_CALLS"
if [ "${MOCK_FAIL:-0}" = 1 ]; then
  cat >&2
  exit 1
fi
command=${!#}
exec "${MOCK_OUTER_SHELL:-dash}" -c "$command"
MOCK
chmod +x "$work/bin/ssh"
export PATH="$work/bin:$PATH" MOCK_CALLS="$work/calls"
export GFLO_CODEX_AUTH_SOURCE="$work/owner.json"
make_profile() {
  local exp=$1
  local payload jwt
  payload=$(jq -nc --argjson exp "$exp" '{exp:$exp}' | base64 -w0 | tr '+/' '-_' | tr -d '=')
  jwt="eyJhbGciOiJub25lIn0.$payload.synthetic"
  jq -n --arg token "$jwt" '{auth_mode:"chatgpt",tokens:{access_token:$token,id_token:"synthetic-id-token",account_id:"synthetic-account",refresh_token:"SENSITIVE_REFRESH_NEVER_TRANSFER"},OPENAI_API_KEY:null,last_refresh:"2026-12-12T00:00:00Z"}' > "$GFLO_CODEX_AUTH_SOURCE"
}
make_profile "$(($(date +%s) + 3600))"
before=$(sha256sum "$GFLO_CODEX_AUTH_SOURCE")
"$repo/ops/controller/hosted_auth.sh" fixture "$work/run/auth.json" > "$work/stdout" 2> "$work/stderr"
test ! -s "$work/stdout"
test ! -s "$work/stderr"
test "$before" = "$(sha256sum "$GFLO_CODEX_AUTH_SOURCE")"
test "$(stat -c %a "$work/run")" = 700
test "$(stat -c %a "$work/run/auth.json")" = 600
jq -e '.auth_mode == "chatgpt" and .tokens.refresh_token == "" and .tokens.id_token == "synthetic-id-token" and .tokens.account_id == "synthetic-account" and (keys == ["OPENAI_API_KEY","auth_mode","last_refresh","tokens"]) and .OPENAI_API_KEY == null and .last_refresh == "2026-12-12T00:00:00Z" and (.tokens|keys == ["access_token","account_id","id_token","refresh_token"])' "$work/run/auth.json" >/dev/null
if grep -rq SENSITIVE_REFRESH "$work/run" "$work/stdout" "$work/stderr"; then exit 1; fi
test -z "$(find "$work/run" -name '*.tmp.*' -print)"
# Existing file refresh is atomic and still private.
"$repo/ops/controller/hosted_auth.sh" fixture "$work/run/auth.json"
test "$(stat -c %a "$work/run/auth.json")" = 600
reject() {
  : > "$MOCK_CALLS"
  if "$repo/ops/controller/hosted_auth.sh" "$@" > "$work/stdout" 2> "$work/stderr"; then
    echo unexpected-acceptance >&2; exit 1
  fi
  test ! -s "$MOCK_CALLS"
  if grep -Eq 'SENSITIVE_REFRESH|synthetic-id-token|eyJhbGci' "$work/stdout" "$work/stderr"; then exit 1; fi
}
reject fixture "$work/run/../auth.json"
reject fixture "$work/run/auth.json;touch-injection"
reject fixture "$work/.codex/auth.json"
reject '-oProxyCommand=bad' "$work/run/auth.json"
make_profile "$(($(date +%s) - 1))"
reject fixture "$work/run/auth.json"
make_profile "$(($(date +%s) + 120))"
reject fixture "$work/run/auth.json"
printf '{"auth_mode":"apikey","OPENAI_API_KEY":"SENSITIVE_REFRESH_NEVER_TRANSFER"}' > "$GFLO_CODEX_AUTH_SOURCE"
reject fixture "$work/run/auth.json"
printf '{"auth_mode":"chatgpt","tokens":{"access_token":"broken","id_token":"id","account_id":"acct"}}' > "$GFLO_CODEX_AUTH_SOURCE"
reject fixture "$work/run/auth.json"
make_profile "$(($(date +%s) + 3600))"
MIN_TTL=4000 reject fixture "$work/run/auth.json"
remote_before=$(sha256sum "$work/run/auth.json")
export MOCK_FAIL=1
if "$repo/ops/controller/hosted_auth.sh" fixture "$work/run/auth.json" > "$work/stdout" 2> "$work/stderr"; then exit 1; fi
if grep -Eq 'SENSITIVE_REFRESH|synthetic-id-token|eyJhbGci' "$work/stdout" "$work/stderr"; then exit 1; fi
test "$remote_before" = "$(sha256sum "$work/run/auth.json")"
echo 'hosted auth offline fixture: PASS'
