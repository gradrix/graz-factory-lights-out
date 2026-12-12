#!/usr/bin/env bash
# Hybrid master for a last attempt (owner 2026-12-11: the factory should try harder before asking; product decision 006:
# a frontier master on top, local models doing the volume). Runs on acer: Codex CLI reads the target repository and the
# earlier attempts and answers with a step plan; the local factory then builds it step by step on the rig
# (request.py --plan; the engine checks the plan like its own planner's and plans locally when it fails the checks).
#
#   ops/factory/master_plan.sh REPO REQUEST_FILE EARLIER_JSON OUT_JSON
#
# REPO: OWNER/NAME on Forgejo. The checkout has vault files emptied and secret-looking files removed (hosted models may
# see private code, never secrets: owner 2026-12-10). Codex runs in a container whose only way out is a proxy that
# passes TLS to OpenAI hosts, with the owner's ChatGPT login copied in per run (ops/factory/codex_box.sh, read-only).
# Writes OUT_JSON ({steps, dependencies, different}) and exits 0, or exits 1 with the reason on stderr.
set -euo pipefail
REPO=$1 REQUEST=$2 EARLIER=$3 OUT=$4
HERE=$(cd "$(dirname "$0")/../.." && pwd)
API=${FORGEJO_API:-https://git.ts.vpn.lmgx.site/api/v1}
TOKEN_FILE=${FORGEJO_TOKEN_FILE:-$HOME/.local/state/forgejo/gradrix-token}
MODEL=${GFLO_MASTER_MODEL:-gpt-6.1-sol} EFFORT=${GFLO_MASTER_EFFORT:-medium} TIMEOUT_MIN=${GFLO_MASTER_TIMEOUT_MIN:-20}

work=$(mktemp -d "${TMPDIR:-/tmp}/gflo-master.XXXXXX")
cleanup() { rm -rf "$work"; }
trap cleanup EXIT

# the repository as the factory sees it: main, no vault contents, no secret-looking files
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="Authorization: token $(cat "$TOKEN_FILE")" \
  git clone -q --depth 1 --branch main "${API%/api/v1}/$REPO.git" "$work/workspace" 2>/dev/null ||
  { echo "could not clone $REPO" >&2; exit 1; }  # the token in the environment, never on a command line
rm -rf "$work/workspace/.git"
grep -rlZ --exclude-dir=.git '^\$ANSIBLE_VAULT;' "$work/workspace" 2>/dev/null | xargs -0 -r truncate -s 0 || true  # none found: fine
find "$work/workspace" -type f \( \( -name '.env*' ! -name '.env.example' \) -o -name '*.pem' -o -name '*.key' -o -name 'id_rsa*' \
  -o -name 'id_ed25519*' -o -iname '*vault*.yml' -o -name 'credentials*.json' -o -name '*secret*' \) -delete

cat > "$work/prompt.txt" <<EOF
You plan a change; you do not edit files. The repository is in /workspace: read whatever you need, change nothing.
A small local coding model will carry out your plan one step at a time, each step on top of the previous steps'
accepted work, and each step must leave the test suite passing. Earlier attempts at this same request failed as
described in the JSON below: find their real cause in the code and plan around it.

Answer with exactly one JSON object and nothing else:
{"steps": [{"id": a short name (letters, digits, . _ -), "objective": a self-contained instruction for that step,
naming files and functions}], "dependencies": [PyPI requirement strings the change needs that the project does not
declare; [] when none], "different": one or two sentences on what this plan does differently from the earlier
attempts and why that avoids their failures}.
Use 1 to 6 small steps. Steps cannot edit dependency manifests (pyproject.toml, requirements*.txt). Do not plan an
end-to-end test step: one is appended automatically.

The request:
$(cat "$REQUEST")

Earlier attempts:
$(cat "$EARLIER")
EOF

GFLO_CODEX_MODEL=$MODEL GFLO_CODEX_EFFORT=$EFFORT "$HERE/ops/factory/codex_box.sh" ro "$work/workspace" "$work/prompt.txt" \
  "$work/last.md" "$TIMEOUT_MIN"
# the answer: the JSON object in the last message (a fenced block is unwrapped)
answer=$(sed -e '/^```/d' "$work/last.md" 2>/dev/null) || answer=""
jq -e 'type == "object" and (.steps | type == "array" and length > 0) and (.different | type == "string")' <<<"$answer" >/dev/null 2>&1 ||
  { echo "the master's answer is not a plan: $(head -c 300 <<<"$answer")" >&2; exit 1; }
jq '{steps, dependencies: (.dependencies // []), different}' <<<"$answer" > "$OUT"
