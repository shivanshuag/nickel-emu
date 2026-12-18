#!/bin/bash
# NickelEmu: run an e-reader's reading app (Nickel) under qemu-arm user mode in a throwaway
# Docker container, with a fake framebuffer, touchscreen, Wi-Fi and a local stub store.
#
# usage: ./emu.sh COMMAND [ARGS]
#   doctor                check the prerequisites and print a fix for each one that is missing
#   up                    first run: fetch the firmware (unless NICKEL_ROOT is prepared or
#                         FIRMWARE_ZIP is given), prepare the root, build the shim, start, wait
#   build                 build the framebuffer/touch shim (shim/build.sh, needs zig)
#   start [NICKEL ARGS]   start Nickel, detached (ONLINE=1: on the internal network)
#   wait-updates [N] [S]  wait until N more screen updates happened (default 1), at most S s
#   shot NAME             write $EMU_STATE/shots/NAME.png from the framebuffer
#   tap X Y | tap NAME    tap at screen pixel X,Y (portrait; 1072x1448 Clara HD, 1440x1920
#                         Forma), or at a named target for this MODEL (see taps)
#   taps                  list the named tap targets for this MODEL
#   swipe X1 Y1 X2 Y2 [MS]
#   hw MSG                write a hardware event line (e.g. "usb plug add", "usb plug remove")
#   log [N]               the last N lines of Nickel's log
#   stop                  save the log to $EMU_STATE/nickel.log, remove the container, and
#                         give files Nickel wrote (as root) back to you
#   setup-offline         from the first screen to the home screen with no network: English,
#                         "Don't have a Wi Fi network?", USB plug, a local user row, unplug
#   sideload FILE...      copy .kepub.epub files onto the device over the fake USB connection
#   setup-online          with Nickel stopped: test CA and certificate, test book, a made-up
#                         signed-in user and api_endpoint pointing at the stub (or API_ENDPOINT)
#   endpoint URL          with Nickel stopped: point api_endpoint at URL
#   net-up                internal network, stub store (HTTP, HTTPS, DNS) and fake D-Bus
#   attach CONTAINER [IP] connect your own server's container to the internal network
#                         [IP: $EMU_NET_PREFIX.3]
#   add-book FILE...      copy .kepub.epub files into the stub's book folder (restarts the stub)
#   boot-online           restart Nickel online and wait for the home screen
#   stub-restart          recreate only the stub (STUB_ENV="-e SYNC_DELAY_MS=15000" slows syncs)
#   bus-restart           restart only the fake bus (restart Nickel too)
#   net-down              stop the stub and the fake bus, remove the network
#   clean                 remove the qemu image
#
# Env (defaults in brackets):
#   NICKEL_ROOT      the prepared firmware root (scripts/prepare-root.py) [required]
#   EMU_STATE        run-time files: framebuffer, FIFOs, logs, shots, TLS [./state]
#   QEMU_ARM_STATIC  a static qemu-arm binary [qemu-arm-static on PATH]
#   KFB_SO           the built shim [./build/libkfb.so]
#   MODEL            the device to emulate: clara-hd or forma [clara-hd]; sets the defaults of
#                    the settings below (see model_defaults)
#   FIRMWARE_ZIP     for up: a kobo-update-*.zip you already have (no download)
#   FIRMWARE_DIR     for up: where the firmware is downloaded and unpacked [NICKEL_ROOT/..]
#   BOOKS_DIR        the folder of .kepub.epub files the stub serves [$EMU_STATE/books]
#   API_ENDPOINT     for setup-online: Nickel's api_endpoint [http://<stub>]
#   EMU_NET_PREFIX   first three octets of the internal /24 network [172.31.77]
#   STUB_IMAGE       any Docker image with node 18+ [node:22-alpine]
#   EMU_NAME         prefix for the image, containers and network [nickel-emu]
#   EMU_PLATFORM, EMU_PRODUCT  [clara-hd: mx6sll-ntx, nova; forma: mx6sll-ntx, frost]
#   EMU_CPUS, EMU_MEMORY       limits for the Nickel container [1, 1g]
#   ONLINE=1, NET (docker network when not online) [none], KFB_ENV (extra docker flags),
#   QEMU_OPTS (e.g. -strace), STUB_ENV (extra flags for the stub container)
# SPDX-License-Identifier: MIT
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
STATE=$(realpath -m "${EMU_STATE:-$HERE/state}")
export EMU_STATE=$STATE
SHOTS=$STATE/shots
NAME=${EMU_NAME:-nickel-emu}
IMG=$NAME-qemu:local
C=$NAME
NETN=$NAME-net
STUB=$NAME-stub
STUB_IMG=${STUB_IMAGE:-node:22-alpine}
P=${EMU_NET_PREFIX:-172.31.77}
STUB_IP=$P.2
NICKEL_IP=$P.10
KFB_SO=${KFB_SO:-$HERE/build/libkfb.so}
BOOKS=$(realpath -m "${BOOKS_DIR:-$STATE/books}")
# the KoboRoot.tgz this project was tested with: 4.38.23852, the same file for both models
TESTED_FW=4.38.23852
TESTED_SHA=a6d0d03e99cf7a24a8f7e42ccd39d1efe6ef10db8149b225523f1308c515dd6b
cmd=${1:-}; shift || true

# Per-model settings, read from the firmware's own boot scripts (PLATFORM from the hardware
# config's CPU, PRODUCT from bin/kobo_config.sh's PCB table) and found by running it:
#   PANEL  native EPDC panel WxH (landscape); odd rotations swap it
#   MM     physical size WxH in millimetres, portrait (fb_var_screeninfo width/height)
#   TOUCH  ABS maxima of the fake touch panel, device x and y. The touch plugin maps without
#          scaling, so these must cover the screen; it drops points outside them.
#   TMIN   ABS minima, device x and y
#   MAP    tools/tap.py's inverse of the plugin's mapper for this PLATFORM/PRODUCT
#   MIRROR the mirror-x mapper's constant (screen x = MIRROR - device y), measured with taps on
#          the search keyboard: 1080 on the Clara HD, 1440 on the Forma
#   SCREEN portrait screen WxH, as tap coordinates are given
#   PID    the platform id the firmware update check asks for
#   TAPS   named tap targets (./emu.sh taps), "name=x,y" separated by spaces
model_defaults() {
  case "${MODEL:-clara-hd}" in
  clara-hd|clara|nova)
    M_PLATFORM=mx6sll-ntx M_PRODUCT=nova M_PANEL=1448x1072 M_MM=91x123 M_TOUCH=1447x1080
    M_TMIN=0x0 M_MAP=mirrorx M_MIRROR=1080 M_SCREEN=1072x1448 M_PID=376
    M_TAPS="english=165,675 no-wifi=465,960 connect=483,1036 got-it=290,1056
      my-books=400,1400 first-book=400,370 reader-menu=536,724 back=200,90 close-tip=860,222 sync=895,71 sync-now=648,334" ;;
  forma|frost)
    M_PLATFORM=mx6sll-ntx M_PRODUCT=frost M_PANEL=1920x1440 M_MM=122x163 M_TOUCH=1919x1440
    M_TMIN=0x0 M_MAP=mirrorx M_MIRROR=1440 M_SCREEN=1440x1920 M_PID=377
    M_TAPS="english=200,895 no-wifi=520,1215 connect=649,1373 got-it=390,1400
      my-books=537,1850 first-book=537,490 reader-menu=720,960 back=269,119 close-tip=1155,294 sync=1202,95 sync-now=870,443" ;;
  *) die "unknown MODEL ${MODEL}: use clara-hd or forma" ;;
  esac
  export TAP_MAP=${TAP_MAP:-$M_MAP} TAP_MIRROR=${TAP_MIRROR:-$M_MIRROR} TAP_SCREEN=${TAP_SCREEN:-$M_SCREEN}
}
named_tap() { # NAME -> "X Y"
  local t
  for t in $M_TAPS; do
    [ "${t%%=*}" = "$1" ] && { t=${t#*=}; echo "${t%,*} ${t#*,}"; return 0; }
  done
  return 1
}

die() { echo "$*" >&2; exit 1; }
need_root() {
  [ -n "${NICKEL_ROOT:-}" ] || die "set NICKEL_ROOT to the prepared firmware root (see README)"
  R=$(realpath "$NICKEL_ROOT")
  [ -e "$R/usr/local/Kobo/nickel" ] || die "$R/usr/local/Kobo/nickel not found: run scripts/prepare-root.py"
}
check_firmware() { # warn when the prepared root is not the tested build
  local sha
  sha=$(sed -n 's/^koboroot_sha256=//p' "$R/.nickel-emu-firmware" 2>/dev/null)
  if [ -z "$sha" ]; then
    echo "warning: $R has no .nickel-emu-firmware (prepared by an older prepare-root.py?): firmware version unknown; tested: $TESTED_FW" >&2
  elif [ "$sha" != "$TESTED_SHA" ]; then
    echo "warning: this firmware is not the tested $TESTED_FW: taps and the setup flow may differ (README, Firmware version)" >&2
  fi
}
image() {
  docker image inspect "$IMG" >/dev/null 2>&1 && return
  local q=${QEMU_ARM_STATIC:-$(command -v qemu-arm-static || true)}
  [ -n "$q" ] && [ -f "$q" ] || die "qemu-arm-static not found: install qemu-user-static or set QEMU_ARM_STATIC"
  local t; t=$(mktemp -d); cp "$q" "$t/qemu-arm-static"
  # an image holding only the static qemu binary; the firmware root is bind-mounted at run time
  tar -C "$t" -cf - qemu-arm-static | docker import - "$IMG" >/dev/null; rm -rf "$t"
}
mounts() {
  V=()
  for d in bin drivers etc lib libexec mnt sbin usr var tmp; do
    [ -d "$R/$d" ] && V+=(-v "$R/$d:/$d")
  done
}
running() { [ "$(docker inspect -f '{{.State.Running}}' "$C" 2>/dev/null)" = true ]; }
startbus() {
  if [ -f "$STATE/fakebus.pid" ] && kill -0 "$(cat "$STATE/fakebus.pid")" 2>/dev/null; then return; fi
  mkdir -p "$STATE"
  FAKEBUS_SYSLOG="$STATE/devlog" setsid python3 -I "$HERE/tools/fakebus.py" "$STATE/system_bus_socket" \
    "$STATE/dbus.log" "$NICKEL_IP" "$STUB_IP" "$STUB_IP" </dev/null >>"$STATE/dbus.log" 2>&1 &
  echo $! > "$STATE/fakebus.pid"
}
stopbus() {
  [ -f "$STATE/fakebus.pid" ] && kill "$(cat "$STATE/fakebus.pid")" 2>/dev/null
  rm -f "$STATE/fakebus.pid"
}
updates() { wc -l < "$STATE/updates.log" 2>/dev/null || echo 0; }
runstub() {
  docker rm -f "$STUB" >/dev/null 2>&1
  local tls=()
  [ -s "$STATE/tls/stub.crt" ] && tls=(-e TLS_DIR=/out/tls)
  mkdir -p "$BOOKS"
  # shellcheck disable=SC2086
  docker run -d --name "$STUB" --network "$NETN" --ip "$STUB_IP" --user "$(id -u):$(id -g)" \
    --memory 256m "${tls[@]}" ${STUB_ENV:-} -v "$HERE/tools:/src:ro" -v "$STATE:/out" -v "$BOOKS:/books:ro" \
    --entrypoint node "$STUB_IMG" /src/stub.mjs /out/requests.jsonl /books "$STUB_IP" >/dev/null
}
fixown() { # files Nickel (root in the container) and Docker created; hand them back to the user
  docker run --rm "${V[@]}" -v "$STATE:/kfb" "$IMG" /qemu-arm-static /bin/busybox \
    chown -R "$(id -u):$(id -g)" /mnt /tmp /var /kfb \
    >/dev/null 2>&1 || true
}
own_onboard() { # while Nickel runs: let your user write the onboard storage, which Nickel owns
  docker exec "$C" /qemu-arm-static /bin/busybox chown -R "$(id -u):$(id -g)" /mnt/onboard >/dev/null 2>&1 || true
}
conf_path() { echo "$R/mnt/onboard/.kobo/Kobo/Kobo eReader.conf"; }
emu() { bash "$HERE/emu.sh" "$@"; }
model_defaults

case "$cmd" in
build) bash "$HERE/shim/build.sh" ;;
start)
  need_root; check_firmware; image; mounts
  [ -f "$KFB_SO" ] || die "$KFB_SO not found: run ./emu.sh build"
  mkdir -p "$STATE" "$SHOTS"
  rm -f "$STATE/fb0.txt"; : > "$STATE/updates.log"
  # a plain file, big enough for any geometry the shim reports (Forma: 1920*1920*4*2 < 32 MiB)
  rm -f "$STATE/fb0"; truncate -s 32M "$STATE/fb0"
  rm -f "$STATE/touch"; mkfifo "$STATE/touch"
  # on the device the boot script makes this FIFO and hotplug scripts write to it
  mkdir -p "$R/tmp"; rm -f "$R/tmp/nickel-hardware-status"; mkfifo "$R/tmp/nickel-hardware-status"
  # a full battery: without it Nickel shows only "battery empty, please charge"
  for b in mc13892_bat battery; do
    mkdir -p "$STATE/sys/power_supply/$b"
    echo 100 > "$STATE/sys/power_supply/$b/capacity"; echo Discharging > "$STATE/sys/power_supply/$b/status"
  done
  cp "$KFB_SO" "$STATE/libkfb.so"
  docker rm -f "$C" >/dev/null 2>&1
  ON=()
  if [ "${ONLINE:-}" = 1 ]; then
    docker network inspect "$NETN" >/dev/null 2>&1 || die "run ./emu.sh net-up first"
    NET=$NETN
    ON=(--ip "$NICKEL_IP" --dns "$STUB_IP" -e DBUS_SYSTEM_BUS_ADDRESS=unix:path=/kfb/system_bus_socket)
    [ -S "$STATE/devlog" ] && ON+=(-v "$STATE/devlog:/dev/log")   # Nickel's syslog -> devlog.log
  fi
  # shellcheck disable=SC2086
  docker run -d --name "$C" --network "${NET:-none}" "${ON[@]}" --memory "${EMU_MEMORY:-1g}" \
    --cpus "${EMU_CPUS:-1}" "${V[@]}" \
    -v "$STATE:/kfb" -v "$STATE/fb0:/dev/fb0" -v "$STATE/touch:/dev/input/event1" \
    -v "$STATE/sys/power_supply:/sys/class/power_supply:ro" \
    -e NICKEL_HOME=/mnt/onboard/.kobo -e LD_LIBRARY_PATH=/usr/local/Kobo -e LANG=en_US.UTF-8 \
    -e PLATFORM="${EMU_PLATFORM:-$M_PLATFORM}" -e PRODUCT="${EMU_PRODUCT:-$M_PRODUCT}" -e INTERFACE=eth0 \
    -e WIFI_MODULE=8189fs -e KOBO_DEBUG_STDOUT=1 -e QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS=/dev/input/event1 \
    -e PATH=/bin:/sbin:/usr/bin:/usr/sbin \
    -e LD_PRELOAD=/kfb/libkfb.so -e KFB_LOG=1 -e KFB_GEOM=/kfb/fb0.txt -e KFB_UPDATES=/kfb/updates.log \
    -e KFB_PANEL="${KFB_PANEL:-$M_PANEL}" -e KFB_MM="${KFB_MM:-$M_MM}" \
    -e KFB_TOUCH_XMAX="${KFB_TOUCH_XMAX:-${M_TOUCH%x*}}" -e KFB_TOUCH_YMAX="${KFB_TOUCH_YMAX:-${M_TOUCH#*x}}" \
    -e KFB_TOUCH_XMIN="${KFB_TOUCH_XMIN:-${M_TMIN%x*}}" -e KFB_TOUCH_YMIN="${KFB_TOUCH_YMIN:-${M_TMIN#*x}}" \
    ${KFB_ENV:-} \
    "$IMG" /qemu-arm-static ${QEMU_OPTS:-} /usr/local/Kobo/nickel -platform kobo "$@" >/dev/null \
    && echo "started $C"
  ;;
hw) # a hardware event line, as the device's hotplug scripts send it
  need_root
  python3 -I -c 'import os,sys; f=os.open(sys.argv[1], os.O_WRONLY|os.O_NONBLOCK); os.write(f,(sys.argv[2]+"\n").encode())' \
    "$R/tmp/nickel-hardware-status" "$*" ;;
shot)
  [ $# -ge 1 ] || die "usage: shot NAME"
  mkdir -p "$SHOTS"
  python3 -I "$HERE/tools/fb2png.py" "$STATE/fb0" "$STATE/fb0.txt" "$SHOTS/$1.png" ;;
tap)
  [ $# -ge 1 ] || die "usage: tap X Y, or tap NAME (./emu.sh taps lists the names)"
  case "$1" in
  -*|[0-9]*) python3 -I "$HERE/tools/tap.py" tap "$@" ;;
  *) xy=$(named_tap "$1") || die "no tap named $1 for MODEL=${MODEL:-clara-hd}; ./emu.sh taps lists them"
     # shellcheck disable=SC2086
     python3 -I "$HERE/tools/tap.py" tap $xy ;;
  esac ;;
taps) for t in $M_TAPS; do echo "${t%%=*} ${t#*=}" | tr , ' '; done ;;
swipe) python3 -I "$HERE/tools/tap.py" swipe "$@" ;;
wait-updates)
  n0=$(updates); want=$((n0 + ${1:-1})); end=$((SECONDS + ${2:-120}))
  while [ "$(updates)" -lt $want ] && [ $SECONDS -lt $end ]; do sleep 1; done
  # then let the screen settle: no new update for 3 s
  last=-1; while [ "$(updates)" != "$last" ] && [ $SECONDS -lt $end ]; do last=$(updates); sleep 3; done
  echo "updates $n0 -> $(updates)" ;;
log) docker logs "$C" 2>&1 | grep -av -e 'no version information' -e fontSizeForRect | tail -"${1:-30}" ;;
stop)
  need_root; mounts
  mkdir -p "$STATE"
  docker logs "$C" > "$STATE/nickel.log" 2>&1
  docker rm -f "$C" >/dev/null 2>&1
  image; fixown
  echo stopped ;;
setup-offline)
  # The offline path through the first-boot screens (README, Offline setup).
  need_root
  db=$R/mnt/onboard/.kobo/KoboReader.sqlite
  if [ -f "$db" ] && python3 -I -c 'import sqlite3,sys; sys.exit(0 if sqlite3.connect(sys.argv[1]).execute("select count(*) from user").fetchone()[0] else 1)' "$db" 2>/dev/null; then
    die "$db already has a user: this root is set up (scripts/prepare-root.py again to start fresh)"
  fi
  if ! running; then
    emu start || exit 1
    emu wait-updates 1 "${BOOT_WAIT:-240}"
  fi
  emu tap english;  emu wait-updates 1 60      # the language picker; nothing is there on the
                                                # welcome screen, so a root past it is fine
  emu tap no-wifi;  emu wait-updates 1 60      # "Don't have a Wi Fi network?": asks for USB
  emu hw usb plug add; emu wait-updates 1 60   # "connected": Nickel lets go of its database
  sleep 2; own_onboard
  # What the desktop app does over USB: add a user. An all-zero UserID is a local user, with no
  # account and no token.
  python3 -I - "$db" <<'EOF' || exit 1
import sqlite3, sys, time
for attempt in range(20):
    try:
        db = sqlite3.connect(sys.argv[1], timeout=5)
        db.execute("insert into user (UserID, UserKey, UserDisplayName, UserEmail)"
                   " values ('00000000-0000-0000-0000-000000000000', '', '', '')")
        db.commit()
        print("user row added")
        break
    except sqlite3.OperationalError as e:
        print("database busy (%s), retrying" % e)
        time.sleep(2)
else:
    raise SystemExit("could not add the user row")
EOF
  emu hw usb plug remove; emu wait-updates 1 120
  echo "set up: ./emu.sh shot home shows the home screen" ;;
sideload)
  # Copy books onto the device as a USB connection does: plug, Connect, copy, unplug.
  need_root
  [ $# -ge 1 ] || die "usage: sideload FILE.kepub.epub..."
  for f in "$@"; do
    case "$f" in *.kepub.epub) [ -f "$f" ] || die "$f not found" ;; *) die "$f: only .kepub.epub imports (README, Known gaps)" ;; esac
  done
  running || die "start Nickel and set it up first"
  emu hw usb plug add; emu wait-updates 1 60     # "Computer detected": Connect or Cancel
  emu tap connect;     emu wait-updates 1 60     # "connected": the storage is the computer's
  sleep 2; own_onboard
  cp "$@" "$R/mnt/onboard/" && sync
  emu hw usb plug remove; emu wait-updates 1 120 # Nickel imports the new files
  echo "sideloaded $#: see My Books" ;;
setup-online)
  need_root
  docker inspect "$C" >/dev/null 2>&1 && die "stop Nickel first (./emu.sh stop)"
  db=$R/mnt/onboard/.kobo/KoboReader.sqlite
  [ -f "$db" ] || die "$db not found: boot Nickel once (start, wait-updates, stop) so it creates it"
  bash "$HERE/scripts/make-tls.sh" "$STATE/tls" "$R" "$STUB_IP" || exit 1
  if [ -z "${BOOKS_DIR:-}" ] && ! ls "$BOOKS"/*.kepub.epub >/dev/null 2>&1; then
    python3 -I "$HERE/tools/make-book.py" "$BOOKS"
  fi
  python3 -I "$HERE/tools/sign-in.py" "$db" "$STATE/KoboReader-before-sign-in.sqlite"
  python3 -I "$HERE/tools/set-endpoint.py" "$(conf_path)" "${API_ENDPOINT:-http://$STUB_IP}" ;;
endpoint)
  need_root
  [ $# -eq 1 ] || die "usage: endpoint URL (e.g. http://$P.3:8080)"
  docker inspect "$C" >/dev/null 2>&1 && die "stop Nickel first (./emu.sh stop): it rewrites its settings on exit"
  python3 -I "$HERE/tools/set-endpoint.py" "$(conf_path)" "$1" ;;
net-up)
  docker network inspect "$NETN" >/dev/null 2>&1 || \
    docker network create --internal --subnet "$P.0/24" "$NETN" >/dev/null
  runstub
  startbus
  for _ in 1 2 3 4 5 6 7 8 9 10; do grep -q '"kind":"start"' "$STATE/requests.jsonl" 2>/dev/null && break; sleep 1; done
  echo "net up: stub $(docker inspect -f '{{.State.Status}}' "$STUB"), fakebus pid $(cat "$STATE/fakebus.pid")" ;;
attach)
  # Your own server on the internal network (README, Your own server). The network has no route
  # out, and the stub answers DNS for every name, so Nickel reaches your server by its IP.
  [ $# -ge 1 ] || die "usage: attach CONTAINER [IP]"
  docker network inspect "$NETN" >/dev/null 2>&1 || die "run ./emu.sh net-up first"
  ip=${2:-$P.3}
  case "$ip" in "$STUB_IP"|"$NICKEL_IP") die "$ip is taken by the stub or Nickel" ;; esac
  docker network connect --ip "$ip" "$NETN" "$1" || exit 1
  others=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$1" | tr ' ' '\n' | grep -vx -e "$NETN" -e '' | tr '\n' ' ')
  echo "attached $1 at $ip"
  [ -n "$others" ] && echo "note: $1 is also on: $others(it can reach those; Nickel cannot, its only route is the stub)"
  echo "next, with Nickel stopped: ./emu.sh endpoint http://$ip[:PORT]" ;;
add-book)
  [ $# -ge 1 ] || die "usage: add-book FILE.kepub.epub..."
  mkdir -p "$BOOKS"
  for f in "$@"; do
    case "$f" in *.kepub.epub) ;; *) die "$f: the stub serves only .kepub.epub files" ;; esac
    cp "$f" "$BOOKS/" || exit 1; echo "added $(basename "$f") to $BOOKS"
  done
  if docker inspect "$STUB" >/dev/null 2>&1; then runstub; echo "stub restarted: the books arrive with the next sync"; fi ;;
boot-online)
  # Nickel on the internal network with a default route via the stub (inside the container
  # only; that needs NET_ADMIN on the Nickel container), then the home screen
  emu stop
  emu bus-restart
  ONLINE=1 KFB_ENV="--cap-add NET_ADMIN ${KFB_ENV:-}" emu start || exit 1
  sleep 2
  docker exec "$C" /qemu-arm-static /bin/busybox route add default gw "$STUB_IP"
  emu wait-updates 3 "${BOOT_WAIT:-300}"
  emu tap got-it                                # "Got it" on the press-and-hold tip, if shown
  emu wait-updates 1 20
  echo booted ;;
stub-restart) runstub; echo "stub $(docker inspect -f '{{.State.Status}}' "$STUB")" ;;
bus-restart) stopbus; sleep 0.5; startbus; echo "fakebus pid $(cat "$STATE/fakebus.pid")" ;;
net-down)
  mkdir -p "$STATE"
  docker logs "$STUB" > "$STATE/stub.log" 2>&1
  docker rm -f "$STUB" >/dev/null 2>&1
  stopbus
  docker network rm "$NETN" >/dev/null 2>&1 || echo "network $NETN not removed: is an attached container still on it?"
  echo "net down" ;;
clean) docker rmi "$IMG" >/dev/null 2>&1; echo "removed $IMG" ;;
doctor) exec bash "$HERE/scripts/doctor.sh" ;;
up)
  [ -n "${NICKEL_ROOT:-}" ] || die "set NICKEL_ROOT to where the firmware root goes (e.g. ~/nickel-fw/root)"
  root=$(realpath -m "$NICKEL_ROOT")
  if [ ! -e "$root/usr/local/Kobo/nickel" ]; then
    fw=$(realpath -m "${FIRMWARE_DIR:-$(dirname "$root")}")
    mkdir -p "$fw"
    if [ -n "${FIRMWARE_ZIP:-}" ]; then
      python3 -I -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract("KoboRoot.tgz", sys.argv[2])' \
        "$FIRMWARE_ZIP" "$fw" || die "could not read KoboRoot.tgz from $FIRMWARE_ZIP"
      echo "extracted $fw/KoboRoot.tgz from $FIRMWARE_ZIP"
    elif [ ! -s "$fw/KoboRoot.tgz" ]; then
      bash "$HERE/scripts/fetch-firmware.sh" "$fw" "$M_PID" || exit 1
    fi
    python3 "$HERE/scripts/prepare-root.py" "$fw/KoboRoot.tgz" "$root" || exit 1
  fi
  [ -f "$KFB_SO" ] || emu build || exit 1
  emu start || exit 1
  emu wait-updates 1 "${BOOT_WAIT:-240}"
  emu shot first
  echo "Nickel is up: see $SHOTS/first.png; next ./emu.sh setup-offline, or ./emu.sh stop" ;;
*) sed -n 2,55p "$0"; exit 1 ;;
esac
