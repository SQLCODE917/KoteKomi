#!/usr/bin/env bash
set -euo pipefail
out=$(realpath -m "$1")
diagnostic=$(realpath "$2")
python=$3
test -x "$python"
mkdir -p "$out"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$diagnostic:$(printf '%s:' "$PWD"/packages/*/src)"
"$python" -B "$diagnostic/capture_runtime.py" "$out"
while IFS=$'\t' read -r name node; do
    mkdir -p "$out/$name"
    rc=0
    KOTEKOMI_PUBLIC_BOUNDARY_FIXTURE="$name" KOTEKOMI_PUBLIC_BOUNDARY_DIR="$out/$name" \
        "$python" -B -m pytest -p no:cacheprovider --tb=short -vv "$node" \
        > "$out/$name/pytest.log" 2>&1 || rc=$?
    printf '%s\n' "$rc" > "$out/$name/pytest.exit"
done < "$out/nodes.tsv"
