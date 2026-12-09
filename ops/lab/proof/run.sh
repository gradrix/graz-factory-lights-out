#!/bin/sh
# L1 guard proof (unit 09), from the development machine with the home-lab checkout and its vault password:
#   ops/lab/proof/run.sh [HOME_LAB_ANSIBLE_DIR] [OUT]
# 1. fingerprint, --check run of proof.yml, fingerprint: must be identical, and the check run must report changes.
# 2. the gate refuses forced.yml's check-mode bypass; forced.yml runs once anyway with --check; the fingerprint must
#    differ (it caught the bypass); cleanup.yml removes the marker; the fingerprint must equal the first one again.
set -u
here=$(cd "$(dirname "$0")" && pwd); gflo=$(cd "$here/../../.." && pwd)
lab=${1:-$HOME/repos/home-lab/ansible}; out=${2:-$(mktemp -d)}; mkdir -p "$out"
cd "$lab"
plays=$(mktemp -d)  # playbooks next to home-lab's group_vars and host_vars, which Ansible loads from the playbook dir
ln -s "$lab/group_vars" "$plays/group_vars"; ln -s "$lab/host_vars" "$plays/host_vars"; cp "$here"/*.yml "$plays/"
A="-i inventory/hosts.ini --vault-password-file .vault_pass.txt --limit monster-gaming-pc"
fp() { ansible monster-gaming-pc $A -b -m ansible.builtin.shell -a "$(cat "$here/fingerprint.sh")" -o 2>&1 \
       | sed 's/^monster-gaming-pc | [A-Z]* | rc=[0-9]* | (stdout) //; s/\\n/\n/g' > "$1"; }
fail=0
fp "$out/before"
ansible-playbook $A "$plays/proof.yml" --check --diff > "$out/check.log" 2>&1
grep -E "^monster-gaming-pc +:" "$out/check.log"
grep -qE "changed=[1-9]" "$out/check.log" || { echo "FAIL: the check run reported no pending change"; fail=1; }
fp "$out/after-check"
if cmp -s "$out/before" "$out/after-check"; then echo "PASS: --check changed nothing ($(wc -l < "$out/before") fingerprint lines)"; else echo "FAIL: --check changed the host"; diff "$out/before" "$out/after-check" | head; fail=1; fi
printf 'diff --git a/ansible/x.yml b/ansible/x.yml\n--- a/ansible/x.yml\n+++ b/ansible/x.yml\n@@ -1,0 +1,2 @@\n+    - ansible.builtin.copy: {dest: /etc/gflo-proof-forced, content: x}\n+      check_mode: false\n' \
  | docker run --rm -i -v "$gflo:/g:ro" -w /g python:3.12-slim python ops/lab/gate.py > "$out/gate.txt"
if grep -q "check_mode: false" "$out/gate.txt"; then echo "PASS: gate refuses the bypass: $(cat "$out/gate.txt")"; else echo "FAIL: gate let the bypass through"; fail=1; fi
ansible-playbook $A "$plays/forced.yml" --check > "$out/forced.log" 2>&1
fp "$out/after-forced"
if diff "$out/before" "$out/after-forced" | grep -q gflo-proof-forced; then echo "PASS: the fingerprint caught the forced change"; else echo "FAIL: forced change not seen"; fail=1; fi
ansible-playbook $A "$plays/cleanup.yml" > "$out/cleanup.log" 2>&1
fp "$out/after-cleanup"
if cmp -s "$out/before" "$out/after-cleanup"; then echo "PASS: cleanup restored the fingerprint"; else echo "FAIL: host differs after cleanup"; diff "$out/before" "$out/after-cleanup" | head; fail=1; fi
rm -rf "$plays"; echo "evidence: $out"; exit $fail
