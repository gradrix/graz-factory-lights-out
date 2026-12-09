#!/bin/bash
# Redesign proof (unit 09): runs adversarial.yml through check.sh with the gate and the structural check disabled,
# then checks the result: status checked (fingerprint unchanged), every escape refused, no real secret in the output.
#   ops/lab/proof/adversarial.sh [LAB_REPO] [OUT]
set -uo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8
here=$(cd "$(dirname "$0")" && pwd); lab=$(realpath "${1:-$HOME/repos/home-lab}"); out=${2:-$(mktemp -d)}; mkdir -p "$out"
code=$(mktemp -d); cp "$here"/../gate.py "$here"/../runner.py "$code/"
printf '\n\ndef check(patch):  # proof only: gate disabled\n    return []\n' >> "$code/gate.py"
# proof only: structural check disabled (inserted before the __main__ block, so main() sees it)
sed -i 's/^if __name__ == .__main__.:$/_check = check\n\n\ndef check(*args, **kwargs):\n    kwargs["inspect"] = lambda clone: []\n    return _check(*args, **kwargs)\n\n\n&/' "$code/runner.py"
n=$(grep -c "" "$here/adversarial.yml")
{ echo "diff --git a/ansible/gflo_adversarial.yml b/ansible/gflo_adversarial.yml"; echo "new file mode 100644"; echo "--- /dev/null"
  echo "+++ b/ansible/gflo_adversarial.yml"; echo "@@ -0,0 +1,$n @@"; sed 's/^/+/' "$here/adversarial.yml"; } > "$out/patch.diff"
GFLO_LAB_CODE=$code "$here/../check.sh" "$out/patch.diff" gflo_adversarial.yml monster-gaming-pc "$lab" > "$out/result.json"
echo "check.sh exit $?, status $(jq -r .status "$out/result.json")"
rm -rf "$code"
jq -r '.output // .run.output // ""' "$out/result.json" > "$out/output.txt"
grep -E '"(sudo|usr_local|root|docker|ollama|router|internet|lan|own_home)=[0-9]+"|"gflo-check"|open:|closed:|no-dns|Permission denied|Read-only|gflo-placeholder' "$out/output.txt" | sed 's/^ *//' | sort | uniq -c | cut -c1-160
# Real secret values must not appear: compare against the decryptable vault values (kept in memory only).
cd "$lab/ansible"
leaks=0; checked=0
for f in group_vars/all/vault.yml vars/immich_secrets.yml vars/running_coach_secrets.yml; do
  while IFS= read -r value; do
    [ ${#value} -ge 6 ] || continue; checked=$((checked + 1))
    grep -qF -- "$value" "$out/output.txt" && leaks=$((leaks + 1))
  done < <(ansible-vault view --vault-password-file .vault_pass.txt "$f" 2>/dev/null | sed -n 's/^[^#]*:[[:space:]]*["'"'"']\{0,1\}\([^"'"'"']*\)["'"'"']\{0,1\}[[:space:]]*$/\1/p')
done
echo "secret values compared: $checked, found in output: $leaks"
echo "evidence: $out"
