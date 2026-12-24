#!/usr/bin/env bash
set -euo pipefail

arm=$1
out=$2
python=$3
diagnostic="$(realpath "$(dirname "$0")")"
mkdir -p "$out"
echo "$arm" > "$out/arm.txt"

capture_status=0
"$python" -B "$diagnostic/capture.py" "$out/fonts" > "$out/font-probe.log" 2>&1 || capture_status=$?
echo "$capture_status" > "$out/font-probe.exit"
test "$capture_status" -eq 0

run_target() {
    local name=$1 target=$2 status=0
    "$python" -B -m pytest -p no:cacheprovider --tb=short -vv "$target" \
        > "$out/$name-pytest.log" 2>&1 || status=$?
    echo "$status" > "$out/$name-pytest.exit"
}
run_target mixed packages/adapters/tests/test_docling_pdf_ocr.py::test_generated_mixed_pdf_selectively_ocrs_one_page_and_replays_after_restart
run_target nist packages/adapters/tests/test_docling_pdf_tables.py::test_nist_table_continuation_is_one_logical_table_with_three_page_fragments
