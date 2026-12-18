#!/bin/bash
# Boot online against the local stub, let the sync bring in the books, open the first one in
# My Books, turn a page, close it, and check that Nickel sent its reading position
# (PUT /v1/library/<id>/state) after the book was opened. Each step must change the screen.
# Exits non-zero, with the reason, on the first failure.
# Shots of each step go to $EMU_STATE/shots/example-*.png.
#
# usage: examples/sync-and-read.sh
#   Uses the same settings as emu.sh (NICKEL_ROOT, EMU_STATE, MODEL, BOOKS_DIR...). Nickel must
#   be stopped. A root that never booted gets a first boot (to create its database) first.
#   first-book opens the top book in My Books (sorted by recent): on a root with sideloaded books,
#   that may be one of them, and Nickel sends no reading state for a sideloaded book.
# SPDX-License-Identifier: MIT
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
export EMU_STATE=$(realpath -m "${EMU_STATE:-$here/state}")
emu() { bash "$here/emu.sh" "$@"; }
step() { printf '[%3ds] %s\n' "$SECONDS" "$*"; }
fail() { step "FAIL: $*"; exit 1; }
cleanup() { emu stop >/dev/null 2>&1; emu net-down >/dev/null 2>&1; }
trap cleanup EXIT
trap 'exit 1' INT TERM
[ -n "${NICKEL_ROOT:-}" ] || fail "set NICKEL_ROOT (see README)"
log=$EMU_STATE/requests.jsonl
# wait_for PATTERN SECONDS: until a request logged after this script started matches
wait_for() {
  local end=$((SECONDS + $2))
  while [ $SECONDS -lt $end ]; do
    tail -n +"$((start + 1))" "$log" 2>/dev/null | grep -q "$1" && return 0
    sleep 2
  done
  return 1
}
shots=$EMU_STATE/shots
# changed A B: shots A and B differ (the tap or swipe did something)
changed() { ! cmp -s "$shots/$1.png" "$shots/$2.png"; }
case "${MODEL:-clara-hd}" in forma|frost) W=1440 H=1920 ;; *) W=1072 H=1448 ;; esac

if [ ! -f "$NICKEL_ROOT/mnt/onboard/.kobo/KoboReader.sqlite" ]; then
  step "first boot, to create Nickel's database"
  emu start >/dev/null || fail "start"
  emu wait-updates 1 240 >/dev/null
  emu stop >/dev/null
fi
step "setup-online: test CA, signed-in test user, endpoint = stub"
emu setup-online >/dev/null || fail "setup-online"
step "net-up"
emu net-up >/dev/null || fail "net-up"
start=$(wc -l < "$log")
step "boot-online"
emu boot-online >/dev/null || fail "boot-online"
# Nickel syncs by itself after boot, unless it synced a few minutes ago: then sync by hand
if ! wait_for '/v1/library/sync' 45; then
  step "no sync after boot: sync now"
  emu tap sync >/dev/null; emu wait-updates 1 20 >/dev/null
  emu tap sync-now >/dev/null
  wait_for '/v1/library/sync' 120 || fail "no library sync reached the stub (see $log)"
fi
step "synced"
# books Nickel does not have yet are downloaded right after the sync
wait_for '"/download/' 30 && step "books downloaded"
emu wait-updates 1 20 >/dev/null
emu shot example-1-home >/dev/null

emu tap my-books >/dev/null; emu wait-updates 1 30 >/dev/null
emu shot example-2-my-books >/dev/null
changed example-1-home example-2-my-books || fail "My Books did not open (see $shots)"
# Only reading state sent from here on counts: a sync may also upload state from earlier sessions
start=$(wc -l < "$log")
step "open the first book"
emu tap first-book >/dev/null; emu wait-updates 1 90 >/dev/null
emu shot example-3-opened >/dev/null
changed example-2-my-books example-3-opened || fail "the book did not open (see $shots)"
# The first book opened on a device shows a reading tutorial: close it with its X. Without the
# tutorial the same tap turns a page, which does no harm here.
emu tap close-tip >/dev/null; emu wait-updates 1 30 >/dev/null
step "turn a page"
emu swipe $((W * 85 / 100)) $((H * 55 / 100)) $((W * 20 / 100)) $((H * 55 / 100)) 300 >/dev/null
emu wait-updates 1 30 >/dev/null
emu shot example-4-page >/dev/null
changed example-3-opened example-4-page || fail "the page did not turn (see $shots)"
step "close the book: reader menu, back"
emu tap reader-menu >/dev/null; emu wait-updates 1 20 >/dev/null
emu tap back >/dev/null; emu wait-updates 1 30 >/dev/null
emu shot example-5-closed >/dev/null
changed example-4-page example-5-closed || fail "the book did not close (see $shots)"
if ! wait_for '"PUT".*/state' 45; then
  # Nickel may hold the state until the next sync: ask for one
  step "no PUT yet: sync now"
  emu tap sync >/dev/null; emu wait-updates 1 20 >/dev/null
  emu tap sync-now >/dev/null
  wait_for '"PUT".*/state' 90 || fail "no PUT .../state reached the stub (see $log and the shots)"
fi
step "PASS: Nickel sent its reading state after reading (PUT /v1/library/<id>/state)"
