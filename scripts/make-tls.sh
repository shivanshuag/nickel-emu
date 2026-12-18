#!/bin/bash
# Make a throwaway test CA and a certificate for the stub, and make the firmware root trust that
# CA. Nickel calls a few hosts over HTTPS whatever its api_endpoint says (the firmware update
# check and analytics); the stub answers them on the internal network with this certificate.
#
# usage: scripts/make-tls.sh TLS_DIR ROOT [STUB_IP]
#   TLS_DIR gets ca.crt, ca.key, stub.crt, stub.key (kept if ca.crt is already there).
#   ROOT/etc/ssl/certs gets the CA as nickel-emu-ca.pem, its hash link and
#   ca-certificates.crt, which then holds only this CA. Undo: delete ROOT/etc/ssl.
# The keys are generated on your machine and never leave TLS_DIR: do not commit them.
# SPDX-License-Identifier: MIT
set -euo pipefail
[ $# -ge 2 ] || { sed -n 2,10p "$0"; exit 1; }
tls=$1 root=$2 ip=${3:-172.31.77.2}
mkdir -p "$tls"
( umask 077
  if [ ! -s "$tls/ca.crt" ]; then
    openssl req -x509 -newkey rsa:2048 -sha256 -days 365 -nodes -subj "/CN=nickel-emu test CA (local only)" \
      -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
      -keyout "$tls/ca.key" -out "$tls/ca.crt" 2>/dev/null
    names="DNS:api.kobobooks.com,DNS:*.kobobooks.com,DNS:kobobooks.com,DNS:*.kobo.com,DNS:kobo.com"
    names="$names,DNS:ssl.google-analytics.com,DNS:*.google-analytics.com,DNS:*.ereaderupgrade.com,IP:$ip"
    printf 'subjectAltName=%s\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n' "$names" > "$tls/ext.cnf"
    openssl req -newkey rsa:2048 -sha256 -nodes -subj "/CN=nickel-emu stub" \
      -keyout "$tls/stub.key" -out "$tls/stub.csr" 2>/dev/null
    openssl x509 -req -sha256 -days 365 -in "$tls/stub.csr" -CA "$tls/ca.crt" -CAkey "$tls/ca.key" \
      -CAcreateserial -extfile "$tls/ext.cnf" -out "$tls/stub.crt" 2>/dev/null
    rm -f "$tls/stub.csr"
    echo "made test CA and stub certificate in $tls"
  fi )
chmod 644 "$tls/ca.crt" "$tls/stub.crt"
# the stub container runs as your uid and reads the key through a bind mount
chmod 600 "$tls/ca.key"; chmod 640 "$tls/stub.key"

certs=$root/etc/ssl/certs
mkdir -p "$certs"
cp "$tls/ca.crt" "$certs/nickel-emu-ca.pem"
cp "$tls/ca.crt" "$certs/ca-certificates.crt"
# OpenSSL 1.0.x looks certificates up by the (new-style) subject hash
ln -sf nickel-emu-ca.pem "$certs/$(openssl x509 -in "$tls/ca.crt" -noout -subject_hash).0"
echo "root trusts the test CA: $certs"
