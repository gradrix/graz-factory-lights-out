# Stage 0: wait for the unit 06 screen (~/rolebench/roster2.sh) to finish its coder role; the GPU has one slot.
until grep -qE "ROLE_DONE coder|SCREEN_STOPPED" ~/rolebench/roster2.log; do sleep 300; done
grep -q SCREEN_STOPPED ~/rolebench/roster2.log && { echo "screen stopped early (GPU)"; exit 1; }
echo "screen done $(date +%T)"
