#!/usr/bin/env bash
set -euo pipefail

arm=$1
parent_mount=$2
parent_network=$3
font_inventory=$4

# Refuse to bind anything unless both namespaces are demonstrably new.
test "$parent_mount" != "$(readlink /proc/self/ns/mnt)"
test "$parent_network" != "$(readlink /proc/self/ns/net)"
test "$(findmnt -n -o PROPAGATION --target /)" = private

bind_read_only() {
    local source=$1 target=$2
    test -d "$target"
    test "$(realpath -e "$target")" = "$target"
    /usr/bin/mount --bind -- "$source" "$target"
    /usr/bin/mount -o remount,bind,ro -- "$target"
    case ",$(findmnt -n --mountpoint "$target" -o VFS-OPTIONS)," in
      *,ro,*) ;;
      *) return 1 ;;
    esac
}

case "$arm" in
  ordinary) ;;
  isolated)
    manifest="$(realpath "$(dirname "$0")/fonts.sha256")"
    (cd "$font_inventory" && sha256sum -c "$manifest")
    test "$(find "$font_inventory" -type f | wc -l)" -eq 2
    test -z "$(find "$font_inventory" -type l -print -quit)"
    test -z "$(find "$font_inventory-empty" -mindepth 1 -print -quit)"
    bind_read_only "$font_inventory" /usr/share/fonts
    if [ -e /usr/local/share/fonts ] || [ -L /usr/local/share/fonts ]; then
        bind_read_only "$font_inventory-empty" /usr/local/share/fonts
    fi
    (cd /usr/share/fonts && sha256sum -c "$manifest")
    ;;
  *) exit 2 ;;
esac
