#!/bin/bash
# Static checks, no CI needed: shell scripts (shellcheck if installed, else bash -n), Python
# syntax, the stub's JavaScript syntax (if node is installed) and the shim (if zig is installed).
# Run it before you send a change. It needs no firmware and starts no container.
#
# usage: scripts/check.sh
# SPDX-License-Identifier: MIT
set -u
cd "$(dirname "$0")/.." || exit 1
fail=0
run() { echo "+ $*"; "$@" || fail=1; }

shells=(emu.sh scripts/*.sh shim/build.sh examples/*.sh)
if command -v shellcheck >/dev/null; then
  run shellcheck "${shells[@]}"
else
  echo "shellcheck not installed: bash -n only"
  for f in "${shells[@]}"; do run bash -n "$f"; done
fi

for f in scripts/*.py tools/*.py; do
  run python3 -I -c 'import ast, sys; ast.parse(open(sys.argv[1]).read(), sys.argv[1])' "$f"
done

if command -v node >/dev/null; then run node --check tools/stub.mjs; else echo "node not installed: skipped stub.mjs"; fi

if command -v "${ZIG:-zig}" >/dev/null; then
  out=$(mktemp -d)
  run env KFB_OUT="$out" bash shim/build.sh >/dev/null
  rm -rf "$out"
else
  echo "zig not installed: skipped the shim build"
fi

[ $fail = 0 ] && echo "all checks passed" || echo "some checks failed"
exit $fail
