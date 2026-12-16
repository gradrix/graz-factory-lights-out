#!/usr/bin/env bash
# No input is interpreted by the host. One container per connection.
set -eu
cd "$(dirname "$0")"
exec timeout 25 docker run --rm -i --pull=never --init --network none --read-only \
  --cap-drop ALL --cap-add SETUID --cap-add SETGID --security-opt no-new-privileges \
  --pids-limit 128 --memory 1g --memory-swap 1g --cpus 2 --cpu-shares 128 \
  --tmpfs /tmp:rw,nosuid,nodev,size=128m --tmpfs /workspace:rw,nosuid,nodev,size=64m,mode=755 \
  -w /workspace --env HOME=/tmp --mount "type=bind,src=$PWD/gflo,dst=/worker/gflo,readonly" \
  sha256:fb1118f126b507965df3c46fdfc52312dfd5262e7b6652ef510bd9298f69a6bc \
  python -I -B -c 'import sys; sys.path.insert(0,"/worker"); from gflo.cpu_worker import run; run()'
