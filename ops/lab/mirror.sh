#!/bin/sh
# Guard ladder L2 (unit 09): a bare mirror the factory pushes to. Its pre-receive hook accepts only refs/heads/gflo/*
# (create, update, delete); main, other branches and tags are refused. sync.sh publishes those branches upstream.
#   mirror.sh MIRROR_DIR UPSTREAM_URL
set -eu
mirror=$1; upstream=$2
git init -q --bare -b main "$mirror"
git --git-dir "$mirror" remote add upstream "$upstream"
git --git-dir "$mirror" fetch -q upstream '+refs/heads/main:refs/heads/main'
cat > "$mirror/hooks/pre-receive" <<'HOOK'
#!/bin/sh
# Refuse every ref except gflo/<name> branches (guard ladder L2, gflo ops/lab/mirror.sh).
status=0
while read -r old new ref; do
  case "$ref" in
    refs/heads/gflo/?*) ;;
    *) echo "refused $ref: only gflo/<name> branches may be pushed here" >&2; status=1 ;;
  esac
done
exit $status
HOOK
chmod +x "$mirror/hooks/pre-receive"
