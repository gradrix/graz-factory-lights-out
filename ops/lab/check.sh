#!/bin/bash
# Lab check of a factory patch (unit 09, guard ladder L1): the trusted side around runner.py.
#   ops/lab/check.sh PATCH PLAYBOOK HOST [LAB_REPO]    # prints JSON; exit 0 only when checked
# Untrusted container: a bare clone of the committed base (never the checkout, which holds .vault_pass.txt), the
# placeholder vault, the gflo-check key and the target's host key; its only network is an internal Docker network
# whose single route is a forwarder to HOST's SSH port. Trusted side (this script, with the user's credentials):
# placeholder vault from the base, host fingerprints before and after with become, comparison, cleanup.
# Statuses beyond runner.py's: unreachable (fingerprint failed), guard-breach (the host changed: stop using L1).
set -euo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8
here=$(cd "$(dirname "$0")" && pwd)
patch=$(realpath "$1"); playbook=$2; host=$3; lab=$(realpath "${4:-$HOME/repos/home-lab}")
key=${GFLO_CHECK_KEY:-$HOME/.local/state/gflo-lab/gflo_check_ed25519}
image=gflo-lab-runner; socat=alpine/socat@sha256:beb4a68d9e4fe6b0f21ea774a0fde6c31f580dde6368939ed70100c5385b015e
work=$(mktemp -d); net=gflo-labcheck-$$; proxy=gflo-labcheck-ssh-$$
cleanup() { docker rm -f "$proxy" >/dev/null 2>&1 || true; docker network rm "$net" >/dev/null 2>&1 || true
            docker run --rm -v "$work:/w" "$image" sh -c 'rm -rf /w/* /w/.[!.]*' >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT
mkdir -p "$work/code/ops/lab" "$work/overlay" "$work/keys" "$work/out"
cp "${GFLO_LAB_CODE:-$here}"/gate.py "${GFLO_LAB_CODE:-$here}"/runner.py "$work/code/ops/lab/"  # GFLO_LAB_CODE: proofs only
git clone -q --bare --no-local "$lab" "$work/lab.git"
docker run --rm --network none --read-only --tmpfs /tmp -e ANSIBLE_LOCAL_TEMP=/tmp/ansible -e LANG=C.UTF-8 -e LC_ALL=C.UTF-8 --user "$(id -u)" -v "$lab/ansible:/lab:ro" -v "$work/overlay:/out" \
  -v "$here/checkvault.py:/checkvault.py:ro" "$image" python /checkvault.py /lab /lab/.vault_pass.txt /out > /dev/null 2> "$work/out/checkvault.log" || { cat "$work/out/checkvault.log" >&2; exit 1; }
cd "$lab/ansible"
address=$(ansible-inventory -i inventory/hosts.ini --vault-password-file .vault_pass.txt --host "$host" | jq -r '.ansible_host // empty')
address=${address:-$host}
ssh-keygen -F "$address" -f "$HOME/.ssh/known_hosts" | grep -v '^#' | awk '{ $1 = "lab-ssh"; print }' > "$work/keys/known_hosts"
[ -s "$work/keys/known_hosts" ] || { echo '{"status": "unreachable", "output": "no known host key for the target"}'; exit 1; }
cp "$key" "$work/keys/id"; chmod 600 "$work/keys/id"
fingerprint() { ansible "$host" -i inventory/hosts.ini --vault-password-file .vault_pass.txt -b -m ansible.builtin.shell \
                -a "$(cat "$here/proof/fingerprint.sh")" -o 2>&1 | sed 's/^[^ ]* | [A-Z]* | rc=[0-9]* | (stdout) //; s/\\n/\n/g'; }
fingerprint > "$work/before" || { jq -n --rawfile o "$work/before" '{status: "unreachable", output: $o}'; exit 1; }
docker network create --internal -o com.docker.network.bridge.gateway_mode_ipv4=isolated "$net" >/dev/null
docker run -d --name "$proxy" --network bridge "$socat" TCP-LISTEN:22,fork,reuseaddr "TCP:$address:22" >/dev/null
docker network connect --alias lab-ssh "$net" "$proxy"
set +e
docker run --rm --network "$net" --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 512 \
  --tmpfs /tmp --tmpfs /home/runner/.ansible/tmp:uid="$(id -u)" --tmpfs /home/runner/.ansible/cp:uid="$(id -u)" \
  -v "$work/code:/gflo:ro" -v "$work/lab.git:/lab.git:ro" -v "$work/overlay:/overlay:ro" -v "$work/keys:/keys:ro" \
  -v "$patch:/patch.diff:ro" -e PYTHONPATH=/gflo -e ANSIBLE_LOCAL_TEMP=/tmp/ansible -e LANG=C.UTF-8 -e LC_ALL=C.UTF-8 -w /tmp "$image" \
  python -m ops.lab.runner /lab.git /patch.diff "$playbook" "$host" /overlay /keys > "$work/out/result.json"
set -e
fingerprint > "$work/after" || true
if ! cmp -s "$work/before" "$work/after"; then
  diff "$work/before" "$work/after" > "$work/out/changed" || true
  jq -n --slurpfile r "$work/out/result.json" --rawfile d "$work/out/changed" '{status: "guard-breach", run: $r[0], fingerprint_diff: $d}'
  exit 2
fi
cat "$work/out/result.json"
[ "$(jq -r .status "$work/out/result.json")" = checked ]
