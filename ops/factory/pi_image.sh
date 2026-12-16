#!/usr/bin/env bash
# Build once on the rig using the same pinned runtime as the original Pi study.
set -euo pipefail
cd "$(dirname "$0")/../.."
prefix=${1:-$HOME/skills-lab/agent-cache/pi-1.10.0/.nvm/versions/node/v22.24.0}
pkg=lib/node_modules/@earendil-works/pi-coding-agent
for dir in "$pkg" "$pkg/node_modules/@earendil-works/pi-agent-core"; do
  jq -e '.version=="1.10.0"' "$prefix/$dir/package.json" >/dev/null
done
tag=gflo-atom-pi:1.10.0-$(sha256sum gflo/pi_atom.mjs | cut -c1-16)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp gflo/pi_atom.mjs "$tmp/"
cat >"$tmp/Dockerfile" <<'DOCKER'
FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e
COPY bin/node /opt/pi/bin/node
COPY lib /opt/pi/lib
COPY pi_atom.mjs /opt/atom.mjs
USER 65534:65534
ENV HOME=/tmp
WORKDIR /tmp
RUN ["/opt/pi/bin/node","-e","if(process.version!=='v22.24.0')process.exit(1)"]
ENTRYPOINT ["/opt/pi/bin/node","/opt/atom.mjs","/opt/pi"]
DOCKER
tar cf - -C "$tmp" Dockerfile pi_atom.mjs -C "$prefix" bin/node "$pkg" |
  docker build --network=none --pull=false -t "$tag" -
docker image inspect --format '{{.Id}}' "$tag"
