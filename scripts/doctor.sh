#!/bin/bash
# Check what NickelEmu needs and print a fix for each thing that is missing (./emu.sh doctor).
# Reads the same settings as emu.sh (NICKEL_ROOT, EMU_STATE, QEMU_ARM_STATIC, ZIG, STUB_IMAGE).
# Exits non-zero if something required is missing. It downloads nothing.
# SPDX-License-Identifier: MIT
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
fails=0
ok()   { printf '  ok    %s\n' "$1"; }
bad()  { printf '  FAIL  %s\n        fix: %s\n' "$1" "$2"; fails=$((fails + 1)); }
warn() { printf '  warn  %s\n        %s\n' "$1" "$2"; }

echo "NickelEmu doctor"
[ "$(uname -m)" = x86_64 ] && ok "x86-64 Linux" || warn "$(uname -s) $(uname -m)" "only x86-64 Linux is tested"

if ! command -v docker >/dev/null; then
  bad "docker not found" "install Docker Engine (https://docs.docker.com/engine/install/)"
elif ! docker info >/dev/null 2>&1; then
  bad "docker is installed, but this user cannot use it" "sudo usermod -aG docker \$USER, then log in again (or start the Docker daemon)"
else
  ok "docker $(docker version -f '{{.Server.Version}}' 2>/dev/null)"
  case "$(command -v docker)" in /snap/*)
    warn "docker is the snap" "it cannot bind-mount /tmp or hidden directories in your home: keep the firmware root, EMU_STATE and BOOKS_DIR elsewhere" ;;
  esac
  img=${STUB_IMAGE:-node:22-alpine}
  if docker image inspect "$img" >/dev/null 2>&1; then ok "stub image $img"
  else warn "stub image $img is not pulled yet" "needed for the online steps: docker pull $img (or set STUB_IMAGE to any image with node 18+)"; fi
fi

q=${QEMU_ARM_STATIC:-$(command -v qemu-arm-static || true)}
if [ -z "$q" ] || [ ! -f "$q" ]; then
  bad "qemu-arm-static not found" "sudo apt-get install qemu-user-static, or without installing: apt-get download qemu-user-static && dpkg-deb -x qemu-user-static_*.deb q, then export QEMU_ARM_STATIC=\$PWD/q/usr/bin/qemu-arm-static"
elif file -b "$q" 2>/dev/null | grep -q dynamically; then
  bad "$q is not static" "use the qemu-arm-static from qemu-user-static, not qemu-user's qemu-arm"
else
  ok "qemu-arm-static: $q"
fi

zig=${ZIG:-zig}
if ! command -v "$zig" >/dev/null; then
  bad "zig not found" "get zig 0.13 or newer from https://ziglang.org/download/, unpack it and put it on PATH (or set ZIG)"
else
  v=$("$zig" version 2>/dev/null)
  case "$v" in 0.[0-9].*|0.1[0-2].*) bad "zig $v is too old" "zig 0.13 or newer (https://ziglang.org/download/)" ;; *) ok "zig $v" ;; esac
fi

if command -v python3 >/dev/null && python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))'; then
  ok "python3 $(python3 -c 'import platform; print(platform.python_version())')"
else
  bad "python3 3.8 or newer not found" "sudo apt-get install python3"
fi
for t in openssl curl tar; do
  command -v "$t" >/dev/null && ok "$t" || bad "$t not found" "sudo apt-get install $t"
done
command -v node >/dev/null && ok "node (for scripts/check.sh only)" || true

state=$(realpath -m "${EMU_STATE:-$here/state}")
for d in "${NICKEL_ROOT:-}" "$state" "$here"; do
  [ -n "$d" ] || continue
  p=$d; while [ ! -e "$p" ]; do p=$(dirname "$p"); done
  free=$(df -Pk "$p" | awk 'NR==2 {print int($4 / 1024 / 1024)}')
  [ "$free" -ge 2 ] && ok "${free} GB free for $d" || bad "only ${free} GB free for $d" "the firmware and its root take about 1 GB; free some space or pick another disk"
done
p=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null)
if [ -n "$p" ] && [ -e "$p" ]; then
  free=$(df -Pk "$p" | awk 'NR==2 {print int($4 / 1024)}')
  [ "$free" -ge 500 ] && ok "${free} MB free for Docker ($p)" || bad "only ${free} MB free for Docker ($p)" "Docker writes container logs there; free some space"
fi

if command -v findmnt >/dev/null && findmnt -no OPTIONS -T "$here" | grep -qw noexec; then
  warn "this checkout is on a noexec mount" "run the scripts with bash (bash emu.sh ...), not ./emu.sh"
fi

if [ -n "${NICKEL_ROOT:-}" ]; then
  if [ -e "$NICKEL_ROOT/usr/local/Kobo/nickel" ]; then ok "firmware root $NICKEL_ROOT"
  else warn "NICKEL_ROOT=$NICKEL_ROOT is not prepared yet" "./emu.sh up, or scripts/fetch-firmware.sh and scripts/prepare-root.py"; fi
  case "$NICKEL_ROOT" in /tmp/*) command -v docker | grep -q ^/snap/ && bad "NICKEL_ROOT is under /tmp" "snap Docker cannot mount it: move it under your home directory" ;; esac
else
  warn "NICKEL_ROOT is not set" "export NICKEL_ROOT=~/nickel-fw/root (where the prepared firmware root is, or will be)"
fi
[ -f "${KFB_SO:-$here/build/libkfb.so}" ] && ok "shim built" || warn "shim not built yet" "./emu.sh build (needs zig)"

if [ $fails = 0 ]; then echo "all required checks passed"; else echo "$fails required check(s) failed"; fi
exit $((fails > 0))
