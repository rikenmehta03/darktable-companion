#!/usr/bin/env bash
set -euo pipefail

project_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
dist_root="$project_root/dist"
if [[ "$#" -eq 1 && "$1" == "--fixture" ]]; then
  dist_root="$project_root/dist-fixture"
elif [[ "$#" -gt 0 ]]; then
  echo 'Usage: bash scripts/build.sh [--fixture]' >&2
  exit 2
fi

rm -rf "$dist_root"
mkdir -p "$dist_root/server" "$dist_root/.openai"
cd "$project_root"
assets=$(mktemp -d)
trap 'rm -rf "$assets"' EXIT
node_modules/.bin/esbuild client/main.jsx --bundle --minify --target=es2022 --jsx=automatic --outfile="$assets/gallery.js"
python3 scripts/package-worker.py "$dist_root/server/index.js" "$assets" "$@"

echo "Built $dist_root"
