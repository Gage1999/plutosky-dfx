#!/usr/bin/env bash
# Fetch every pinned external binary listed in third_party/downloads.lock
# into a download directory, refusing any file whose SHA-256 does not match
# Usage: tools/fetch.sh <download-dir>
# FETCH_MIRROR, if set, names a directory searched by basename before the network

set -euo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
lock_file="$repo_root/third_party/downloads.lock"
download_dir="${1:?usage: fetch.sh <download-dir>}"

verify() {
  local expected="$1" file="$2"
  [ -f "$file" ] && [ "$(sha256sum "$file" | cut -d' ' -f1)" = "$expected" ]
}

while read -r expected name url; do
  case "$expected" in ''|'#'*) continue ;; esac
  target="$download_dir/$name"
  if verify "$expected" "$target"; then
    continue
  fi
  mkdir -p "$(dirname "$target")"
  partial="$target.partial"
  mirror_copy="${FETCH_MIRROR:+$FETCH_MIRROR/$(basename "$name")}"
  if [ -n "$mirror_copy" ] && [ -f "$mirror_copy" ]; then
    cp "$mirror_copy" "$partial"
  else
    echo "fetch: $name"
    curl -fsSL --retry 3 -o "$partial" "$url"
  fi
  # a mismatch is fatal: never fall back to an unverified file
  if ! verify "$expected" "$partial"; then
    echo "fetch: SHA-256 mismatch for $name, refusing it" >&2
    rm -f "$partial"
    exit 1
  fi
  mv "$partial" "$target"
done < "$lock_file"

echo "fetch: all pinned downloads verified in $download_dir"
