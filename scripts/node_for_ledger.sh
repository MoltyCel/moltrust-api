#!/bin/sh
# Prints a directory holding a `node` of 22.13 or newer, for the ledger
# invariants (node:sqlite). The server has Node 20 and installing a newer one
# needs root, so the invariant brings its own: a pinned release from
# nodejs.org, checked against a pinned SHA-256, unpacked into the directory
# given as $1. Nothing is installed, the caller removes the directory.
#
# Exit 1 and no output if there is no such node and none can be fetched: the
# caller then says UNREADABLE.
set -eu

dest=$1
version=22.24.0

new_enough() {
  "$1" -e "const [a,b]=process.versions.node.split('.').map(Number); process.exit(a>22||(a===22&&b>=13)?0:1)" \
    >/dev/null 2>&1
}

if own=$(command -v node) && new_enough "$own"; then
  dirname "$own"
  exit 0
fi

# Sums from https://nodejs.org/dist/v22.24.0/SHASUMS256.txt
case "$(uname -s)-$(uname -m)" in
  Linux-x86_64) platform=linux-x64
    sum=d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2 ;;
  Linux-aarch64) platform=linux-arm64
    sum=2c80687029b236cb3db838be270e061391b6cee0bf32ac9aa303a3f15c405152 ;;
  *) echo "no pinned node for $(uname -s)-$(uname -m)" >&2; exit 1 ;;
esac

name=node-v$version-$platform
curl -fsSL --max-time 120 -o "$dest/$name.tar.xz" \
  "https://nodejs.org/dist/v$version/$name.tar.xz"
echo "$sum  $dest/$name.tar.xz" | sha256sum -c - >/dev/null 2>&1 \
  || { echo "checksum of $name.tar.xz does not match" >&2; exit 1; }
tar -xJf "$dest/$name.tar.xz" -C "$dest"
new_enough "$dest/$name/bin/node" || { echo "fetched node does not run" >&2; exit 1; }
echo "$dest/$name/bin"
