#!/usr/bin/env bash
# Download the factory's model, Qwen4-35B-A3B NVFP4 (local-inference-lab), pinned to one commit and checked against
# qwen4-35b-nvfp4.sha256 beside this script. About 33 GB; resumes, and skips files that already match.
#   ops/models/fetch_qwen4.sh [--check]      --check only verifies. Target: VLLM_MODEL_DIR (as vllm_serve.sh)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
sums=${QWEN4_SUMS:-$here/qwen4-35b-nvfp4.sha256}
rev=79ff2f57e1debb9133b79db88fccacb63019268c
url=${QWEN4_URL:-https://huggingface.co/local-inference-lab/Qwen4-35B-A3B-NVFP4/resolve/$rev}
dir=${VLLM_MODEL_DIR:-$HOME/llm-models/qwen4-35b-nvfp4}
mkdir -p "$dir"
cd "$dir"
if [ "${1:-}" != --check ]; then
  while read -r sum file; do
    if [ -f "$file" ] && sha256sum -c --status - <<<"$sum  $file"; then continue; fi
    mkdir -p "$(dirname "$file")"
    echo "fetching $file"
    curl -fsSL --retry 3 -C - -o "$file.part" "$url/$file"
    sha256sum -c --status - <<<"$sum  $file.part" || { rm -f "$file.part"; echo "wrong checksum: $file" >&2; exit 1; }
    mv "$file.part" "$file"
  done < "$sums"
  echo "$rev" > REVISION
fi
sha256sum -c --quiet "$sums" && echo "$(wc -l < "$sums") files verified in $dir"
