#!/usr/bin/env bash
# Install a frozen study on the rig. The existing project binding and local configuration stay private.
set -euo pipefail
rig=${GFLO_RIG:-monster-gaming-pc.lan}
cd "$(dirname "$0")/../.."
sha=$(git rev-parse HEAD)
git archive "$sha" | ssh "$rig" "set -eu; mkdir -p ~/factory/study/code/$sha; cd ~/factory/study/code/$sha; cat >../$sha.tar; tar xf ../$sha.tar"
ssh "$rig" bash -s -- "$sha" <<'REMOTE'
set -eu
cd ~/factory
test -s pi-local34.json
test -s task71.json
src="$HOME/factory/study/code/$1"
cat >study/tick.new <<'TICK'
#!/usr/bin/env bash
set -eu
test ! -e "$HOME/factory/study/STOP" || exit 0
umask 077
cd "$HOME/factory/study"
exec 9>tick.lock
flock -n 9 || exit 0
src=$(cat source)
export PYTHONPATH="$src"
args=("$src/ops/factory/study.py" "$HOME/factory" "$PWD/runs" "$HOME/factory/pi-local34.json" "$HOME/factory/task71.json" "$src.tar")
if /usr/bin/python3 "${args[@]}" --pending; then
    exec "$HOME/.local/bin/gpu-lease" run --class batch --name study:local -- /usr/bin/python3 "${args[@]}"
fi
TICK
chmod 700 study/tick.new
echo "$src" >study/source.new
mv study/source.new study/source
mv study/tick.new study/tick
# Preserve all unrelated entries. No daemon reload during live inference.
old=$(mktemp)
trap 'rm -f "$old"' EXIT
crontab -l >"$old" || { echo 'Cannot read existing crontab' >&2; exit 1; }
{ sed '/# gflo-study$/d' "$old"; echo '17 * * * * "$HOME/factory/study/tick" >>"$HOME/factory/study/tick.log" 2>&1 # gflo-study'; } | crontab -
crontab -l | grep '# gflo-study$'
REMOTE
