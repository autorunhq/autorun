#!/bin/sh
set -eu
root="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
vendor="$root/vendor/box64"
revision=76a690cf67ccdfd45900751873d972954001b12c
if [ ! -d "$vendor/.git" ]; then
    if [ -e "$vendor" ]; then
        echo "Refusing to overwrite $vendor" >&2
        exit 1
    fi
    mkdir -p "$vendor"
    git -C "$vendor" init -q
    git -C "$vendor" remote add origin https://github.com/ptitSeb/box64.git
    git -C "$vendor" fetch --depth=1 origin "$revision"
    git -C "$vendor" checkout -q --detach FETCH_HEAD
fi
# An older checkout moves to the pinned revision, if nothing in it was changed.
if [ "$(git -C "$vendor" rev-parse HEAD)" != "$revision" ] && [ -z "$(git -C "$vendor" status --porcelain)" ]; then
    git -C "$vendor" fetch --depth=1 origin "$revision"
    git -C "$vendor" checkout -q --detach FETCH_HEAD
fi
if [ "$(git -C "$vendor" rev-parse HEAD)" != "$revision" ] ||
   [ -n "$(git -C "$vendor" status --porcelain)" ]; then
    echo "Box64 must be clean at $revision; no files were reset." >&2
    exit 1
fi
printf '%s\n' "$vendor"
