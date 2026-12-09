#!/bin/sh
# Lab-zone check of a factory patch (unit 09): runs ops/lab/runner.py in the gflo-lab-runner container.
#   ops/lab/check.sh PATCH PLAYBOOK HOST [LAB_REPO]
# The container gets the lab repository and the gflo code read-only, the SSH key and the vault password file
# read-only, and the host network (the lab is on the LAN and the mesh). It runs no model; the model sees only the
# JSON result. Build the image once: see images/runner.Dockerfile.
set -eu
gflo=$(cd "$(dirname "$0")/../.." && pwd)
patch=$(realpath "$1"); playbook=$2; host=$3; lab=$(realpath "${4:-$HOME/repos/home-lab}")
docker run --rm --network host --read-only --tmpfs /tmp --tmpfs /home/runner/.ansible/tmp:uid=$(id -u) --tmpfs /home/runner/.ansible/cp:uid=$(id -u) \
  -v "$gflo:/gflo:ro" -v "$lab:/lab:ro" -v "$HOME/.ssh:/home/runner/.ssh:ro" -v "$patch:/patch.diff:ro" \
  -e PYTHONPATH=/gflo -e ANSIBLE_LOCAL_TEMP=/tmp/ansible -w /tmp gflo-lab-runner \
  python -m ops.lab.runner /lab /patch.diff "$playbook" "$host" /lab/ansible/.vault_pass.txt
