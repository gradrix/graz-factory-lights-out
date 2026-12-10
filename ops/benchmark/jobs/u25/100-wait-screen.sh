# eta_min: 0
# Stage 0: wait for the unit 06 screen (~/rolebench/roster2.sh) to finish its coder role; the GPU has one slot.
# The screen writes a marker at its end; if its script is gone without one, stop instead of waiting forever.
mkdir -p ${GFLO_QUEUE:-$HOME/rolebench/queue}/eta
ETA=${GFLO_QUEUE:-$HOME/rolebench/queue}/eta/100-wait-screen
until grep -qE "ROLE_DONE coder|SCREEN_STOPPED" ~/rolebench/roster2.log; do
  left=$(( 11 - $(grep -c "^[0-9:]* coder .* exit" ~/rolebench/roster2.log) ))  # coder cells take about an hour each
  echo $(( left > 0 ? left * 60 - 30 : 0 )) > $ETA
  ps -eo args= | grep -q "^/bin/bash [^ ]*roster2.sh" || ps -eo args= | grep -q "^bash [^ ]*roster2.sh" || {
    sleep 30; grep -qE "ROLE_DONE coder|SCREEN_STOPPED" ~/rolebench/roster2.log && break
    echo "screen script ended without a marker"; exit 1; }
  sleep 300
done
grep -q SCREEN_STOPPED ~/rolebench/roster2.log && { echo "screen stopped early (GPU)"; exit 1; }
rm -f $ETA; echo "screen done $(date +%T)"
