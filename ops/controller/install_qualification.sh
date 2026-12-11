#!/usr/bin/env bash
# Owner action only: install checks from an explicitly accepted local commit.
# Never call this installer from the factory or from qualify.sh.
set -euo pipefail
umask 077
[[ $# == 2 && $1 == --revision && $2 =~ ^[0-9a-f]{40}$ ]] || { echo 'usage: install_qualification.sh --revision SHA' >&2; exit 2; }
revision=$2
source_repo=$(git -C "$(dirname "$0")/../.." rev-parse --show-toplevel)
[[ $(git -C "$source_repo" rev-parse "$revision^{commit}") == "$revision" ]]
destination=${GFLO_QUALIFICATION_SUITE:-$HOME/.local/share/gflo/qualification}
[[ ! -e $destination ]] || { echo 'suite exists; owner must move it aside explicitly before replacement' >&2; exit 1; }
image=$(docker image inspect "${GFLO_QUALIFICATION_IMAGE:-gflo-u29-check-tools}" --format '{{.Id}}')
[[ $image =~ ^sha256:[0-9a-f]{64}$ ]] || { echo 'immutable local test image missing' >&2; exit 1; }
mkdir -p "$(dirname "$destination")"
staging=$(mktemp -d "$(dirname "$destination")/.qualification.XXXXXX")
trap 'rm -rf "$staging"' EXIT
mkdir "$staging/tests"
for name in test_engine.py test_queue.py test_serve_apps.py; do
  git -C "$source_repo" show "$revision:tests/$name" > "$staging/tests/$name"
done
# Only the accepted engine fixture locates source by its own file path.
sed -i "s@ROOT = Path(__file__).resolve().parents\[1\]@ROOT = Path('/candidate')@" "$staging/tests/test_engine.py"
printf '' > "$staging/tests/__init__.py"
cat > "$staging/run.py" <<'PY'
import sys
import unittest
# Candidate tests, sitecustomize and environment Python paths are never used.
sys.path[:] = ['/trusted', '/candidate'] + [p for p in sys.path if p not in ('', '/candidate', '/trusted')]
suite = unittest.defaultTestLoader.loadTestsFromNames([
    'tests.test_engine', 'tests.test_queue', 'tests.test_serve_apps'])
result = unittest.TextTestRunner(verbosity=2).run(suite)
if not result.wasSuccessful() or result.testsRun == 0:
    raise SystemExit(1)
print('TRUSTED_OUTCOMES_COMPLETE', flush=True)
PY
printf '%s\n' "$revision" > "$staging/revision"
printf '%s\n' "$image" > "$staging/image"
(cd "$staging"; sha256sum run.py revision image tests/__init__.py tests/test_engine.py tests/test_queue.py tests/test_serve_apps.py > manifest.sha256)
chmod -R a+rX "$staging"
chmod -R a-w "$staging"
mv "$staging" "$destination"
printf 'Installed trusted checks from %s at %s\n' "$revision" "$destination"
