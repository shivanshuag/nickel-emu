#!/bin/bash
# Build the kfb shim (armhf, freestanding) with zig: libkfb.so in $KFB_OUT (default build/ at the
# repository root). Exports only the hooks in kfb.map; without the version script zig's
# compiler-rt exports sqrt, memcmp, __aeabi_* etc. and they would interpose on libc.
# Env: ZIG (default: zig on PATH), KFB_OUT.
# SPDX-License-Identifier: MIT
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=$(realpath -m "${KFB_OUT:-$here/../build}")
mkdir -p "$out"
ZIG=${ZIG:-zig}
# -fno-builtin and volatile copy loops: otherwise clang turns them into calls to memset, which
#   is the shim's own memset (infinite recursion).
# -z lazy: glibc 2.11's ld.so, when binding now, treats .rel.dyn and .rel.plt as one range and
#   reads the gap between them (a crash while loading as soon as .rel.dyn is not empty).
"$ZIG" cc -target arm-linux-gnueabihf -mcpu=cortex_a9 -Os -shared -fPIC \
  -nostdlib -ffreestanding -fno-builtin -fno-stack-protector -Wall \
  -Wl,--version-script="$here/kfb.map" -Wl,--gc-sections -Wl,-z,lazy -s \
  -o "$out/libkfb.so" "$here/kfb.c"
echo "built $out/libkfb.so"
if command -v readelf >/dev/null; then
  readelf --dyn-syms -W "$out/libkfb.so" | awk 'NR>3 && $8 != "" {print "  " $5, $7, $8}'
fi
