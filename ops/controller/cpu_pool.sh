#!/usr/bin/env bash
# Keep the two worker endpoints behind controller-initiated SSH. No TCP listener.
set -euo pipefail
base=$HOME/.local/share/gflo-pool
rig=monster-gaming-pc.lan
remote=/home/gradrix/factory/cpu-pool
opts=(-o BatchMode=yes -o ConnectTimeout=6 -o ServerAliveInterval=10 -o ServerAliveCountMax=2 -o ControlPath=none)
case ${1:-run} in
  install)
    cd "$(dirname "$0")/../.."
    mkdir -p "$base" "$HOME/.config/systemd/user"
    for host in acer azure-vm; do
      if [[ $host == acer ]]; then unpack=(bash -c); else unpack=(ssh "${opts[@]}" azure-vm); fi
      git archive HEAD gflo/{__init__,cpu_pool,cpu_worker,code_graph}.py gflo/recipes/repo_map.py ops/factory/cpu_worker.sh ops/skilllab/lab.py |
        "${unpack[@]}" 'set -e; mkdir -p ~/.local/share/gflo-pool; cd ~/.local/share/gflo-pool; tar xf -; cp ops/skilllab/lab.py gflo/_bench.py; cp ops/factory/cpu_worker.sh ./worker; docker image inspect sha256:fb1118f126b507965df3c46fdfc52312dfd5262e7b6652ef510bd9298f69a6bc >/dev/null'
    done
    git show HEAD:ops/controller/cpu_pool.sh >"$base/pool.new"
    chmod 700 "$base/pool.new"
    mv "$base/pool.new" "$base/pool"
    ssh "${opts[@]}" "$rig" "mkdir -p -m 700 $remote; cd $remote; if [ ! -e nodes.json ];then cat > nodes.json;fi" <<'JSON'
{"rig":{"slots":3,"kinds":["index","python","comparison"]},"acer":{"slots":2,"kinds":["index","python","comparison"]},"azure-vm":{"slots":3,"kinds":["index","python","comparison"]}}
JSON
    cat >"$HOME/.config/systemd/user/gflo-cpu-pool.service" <<'UNIT'
[Unit]
Description=Factory private CPU worker relay
[Service]
ExecStart=%h/.local/share/gflo-pool/pool
Restart=always
RestartSec=10
UMask=0077
[Install]
WantedBy=default.target
UNIT
    systemctl --user daemon-reload
    systemctl --user enable gflo-cpu-pool.service
    systemctl --user restart gflo-cpu-pool.service
    exit ;;
  azure) exec ssh -T "${opts[@]}" azure-vm '.local/share/gflo-pool/worker' ;;
  run) ;;
  *) exit 2 ;;
esac
umask 077
dir=$(mktemp -d)
trap 'jobs -pr | xargs -r kill; rm -f "$dir/acer" "$dir/azure"; rmdir "$dir"' EXIT
ssh -n "${opts[@]}" "$rig" "cd $remote && for s in acer.sock azure-vm.sock; do if test -S \$s; then unlink \$s; fi; done"
socat -T30 UNIX-LISTEN:"$dir/acer",fork,max-children=3 EXEC:"$base/worker" &
acer=$!
socat -T30 UNIX-LISTEN:"$dir/azure",fork,max-children=4 EXEC:"$base/pool azure" &
azure=$!
probe='awk -v cores=$(nproc) '\''FILENAME=="/proc/loadavg"{load=$1} $1=="MemAvailable:"{printf "%s %s %d\n",cores,load,$2/1024}'\'' /proc/loadavg /proc/meminfo'
while kill -0 "$acer" "$azure"; do
  echo "acer $(bash -c "$probe")"
  if state=$(timeout 10 ssh -n "${opts[@]}" azure-vm "$probe"); then echo "azure-vm $state"; fi
  sleep 15
done | ssh -T "${opts[@]}" -o ExitOnForwardFailure=yes -o StreamLocalBindUnlink=yes \
    -R "$remote/acer.sock:$dir/acer" -R "$remote/azure-vm.sock:$dir/azure" "$rig" \
    "cd $remote && "'while read -r host cores load free; do
      case "$host" in acer|azure-vm) ;; *) exit 1 ;; esac
      printf "{\"cores\":%d,\"load\":%s,\"free_mb\":%d,\"at\":%d}\n" "$cores" "$load" "$free" "$(date +%s)" >"$host.tmp" && mv "$host.tmp" "$host.json"
    done'
