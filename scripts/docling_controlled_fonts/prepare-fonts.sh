#!/usr/bin/env bash
set -euo pipefail

manifest="$(realpath "$(dirname "$0")/fonts.sha256")"
source_fonts=$1
destination=$2
test ! -e "$destination"
(cd "$source_fonts" && sha256sum -c "$manifest")

mkdir -p "$destination/truetype/dejavu" "$destination-empty"
while read -r _ relative; do
    install -m 0444 "$source_fonts/$relative" "$destination/$relative"
done < "$manifest"
(cd "$destination" && sha256sum -c "$manifest")
test "$(find "$destination" -type f | wc -l)" -eq 2
