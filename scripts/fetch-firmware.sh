#!/bin/bash
# Download the e-reader firmware from the vendor's public update check, into a directory you
# choose. The firmware is the vendor's copyrighted software: this project never ships it, and
# you should keep your copy out of any repository.
#
# usage: scripts/fetch-firmware.sh DIR [PLATFORM_ID]
#   PLATFORM_ID defaults to 00000000-0000-0000-0000-000000000376 (Clara HD). Tested: 376
#   (Clara HD), 377 (Forma) and 380 (Forma 32 GB); the update check answers with the newest
#   firmware for that model, and these three share one file. A bare number (377) is padded.
# Env: FIRMWARE_URL  skip the update check and download this URL instead
#
# Only the public update-check endpoint and the firmware file host are contacted, with curl.
# SPDX-License-Identifier: MIT
set -euo pipefail
[ $# -ge 1 ] || { sed -n 2,12p "$0"; exit 1; }
dir=$1
platform=${2:-376}
case "$platform" in *-*) ;; *) platform=$(printf '00000000-0000-0000-0000-%012d' "$((10#$platform))") ;; esac
mkdir -p "$dir"

url=${FIRMWARE_URL:-}
if [ -z "$url" ]; then
  check="https://api.kobobooks.com/1.0/UpgradeCheck/Device/$platform/kobo/4.0.0/N0"
  echo "update check: $check"
  answer=$(curl -fsS --max-time 60 "$check")
  url=$(printf '%s' "$answer" | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("UpgradeURL") or "")')
  [ -n "$url" ] || { echo "no UpgradeURL in the answer: $answer" >&2; exit 1; }
fi
case "$url" in https://*.zip) ;; *) echo "unexpected firmware URL: $url" >&2; exit 1 ;; esac
zip=$dir/$(basename "$url")
if [ -s "$zip" ]; then
  echo "already here: $zip"
else
  echo "downloading $url"
  curl -fL --max-time 1800 -o "$zip.part" "$url"
  mv "$zip.part" "$zip"
fi

sum=$(sha256sum "$zip" | cut -d' ' -f1)
echo "sha256 $sum  $zip"
# The build this project was tested with (Clara HD). Others may work; nothing else is tested.
tested=db8915cd12871bc10dd01097c634a6109f0bda611540d189f77f371a44a5564c
if [ "$(basename "$zip")" = kobo-update-4.38.23852.zip ] && [ "$sum" != "$tested" ]; then
  echo "warning: this is not the tested 4.38.23852 file (expected $tested)" >&2
elif [ "$sum" != "$tested" ]; then
  echo "note: only 4.38.23852 for the Clara HD is tested; this is a different file" >&2
fi

python3 -I - "$zip" "$dir" <<'EOF'
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
z.extract("KoboRoot.tgz", sys.argv[2])
print("extracted %s/KoboRoot.tgz" % sys.argv[2])
EOF
echo "next: scripts/prepare-root.py $dir/KoboRoot.tgz ROOT_DIR"
