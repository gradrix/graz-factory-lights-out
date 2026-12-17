#!/usr/bin/env bash
# Run the real lease child shell with a long-lived relay and stubbed Harbor.
set -eu
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export HOME=$tmp SKILLS_LAB=$tmp GPU_LEASE_BIN=$tmp/lease SKILLS_HOSTED=0
mkdir -p "$tmp/.local/bin"
export PATH="$tmp/.local/bin:$PATH"
echo example > "$tmp/tasks"
cat > "$tmp/lease" <<'STUB'
#!/bin/bash
if [[ $1 == checkpoint ]]; then [[ $2 == --no-wait ]] && touch "$HOME/parked"; exit $?; fi
export GPU_LEASE_ID=fake
while [[ $1 != -- ]]; do shift; done
shift
exec "$@"
STUB
cat > "$tmp/.local/bin/python3" <<'STUB'
#!/bin/bash
if [[ $1 == */relay.py ]]; then
  if [[ $RESULT == 42 ]]; then trap "" TERM; fi
  echo $$ > "$HOME/pid"
  exec sleep 15
fi
STUB
echo 'if [[ "$*" == *18000/health* ]]; then echo 200; else test -s "$HOME/pid"; fi' > "$tmp/.local/bin/curl"
echo 'exit "$RESULT"' > "$tmp/.local/bin/harbor"
echo "echo 0" > "$tmp/.local/bin/jq"
chmod +x "$tmp/lease" "$tmp"/.local/bin/*
for result in 42 0; do
  rm -f "$tmp/pid"
  rc=0
  RESULT=$result timeout -k 1 6 bash ops/skilllab/cell.sh --arm none --tasks "$tmp/tasks" --out "$tmp/out" || rc=$?
  [[ $rc == "$result" ]] || { echo "expected $result, got $rc"; exit 1; }
  pid=$(cat "$tmp/pid")
  if kill -0 "$pid" 2>/dev/null; then echo "relay survived"; exit 1; fi
done
test -f "$tmp/out/done/example"
test -f "$tmp/parked"
