#!/usr/bin/env python3
"""Turn the firmware's KoboRoot.tgz into a root directory the emulator can run.

KoboRoot.tgz is an update overlay, not a full root file system, so this:
  1. unpacks it into ROOT (with the system tar);
  2. creates the shared-library soname links that ldconfig would make (lib/, usr/lib/);
  3. rewrites absolute symlinks as relative ones, so they resolve inside ROOT on the host;
  4. links lib/ld-linux.so.3 -> ld-2.x.so and usr/lib/libcrypto.so -> libcrypto.so.0.9.8
     when they are missing (the loader has no soname; OpenSSL is 1.0.1u despite the name);
  5. adds libpng16, which only the factory root file system has: Debian 9's libpng16-16 armhf
     package (libpng licence) is downloaded from archive.debian.org, checked against a known
     SHA-256, and its library put where the firmware's dangling libpng16 link points;
  6. creates the empty directories a running system has (dev, proc, sys, tmp, mnt/onboard);
  7. records the SHA-256 of KOBOROOT_TGZ in ROOT/.nickel-emu-firmware, and warns if it is not the
     tested 4.38.23852 (emu.sh start warns too).

Everything stays under ROOT, which holds the vendor's copyrighted files: keep it out of git.

SPDX-License-Identifier: MIT
usage: prepare-root.py KOBOROOT_TGZ ROOT
Env: LIBPNG_DEB  use this local copy of the .deb instead of downloading it
"""
import hashlib
import io
import lzma
import os
import struct
import subprocess
import sys
import tarfile
import urllib.request

LIBPNG_URL = ("http://archive.debian.org/debian/pool/main/libp/libpng1.6/"
              "libpng16-16_1.6.28-1+deb9u1_armhf.deb")
LIBPNG_SHA256 = "88add3f77598e5f7c6b1edc3de8c52517309505bbe98587dfef95c20a1c49b7b"
LIBPNG_MEMBER = "./usr/lib/arm-linux-gnueabihf/libpng16.so.16.28.0"
# KoboRoot.tgz of firmware 4.38.23852, the only build tested (Clara HD and Forma share it)
TESTED_VERSION = "4.38.23852"
TESTED_SHA256 = "a6d0d03e99cf7a24a8f7e42ccd39d1efe6ef10db8149b225523f1308c515dd6b"


def soname(path):
    """DT_SONAME of a 32-bit little-endian ELF shared object, or None."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        return None
    shoff, = struct.unpack_from("<I", data, 0x20)
    shentsize, shnum = struct.unpack_from("<HH", data, 0x2E)
    secs = [struct.unpack_from("<IIIIIIIIII", data, shoff + i * shentsize) for i in range(shnum)]
    for s in secs:
        if s[1] != 6:  # SHT_DYNAMIC
            continue
        strtab = secs[s[6]]
        for off in range(s[4], s[4] + s[5], 8):
            tag, val = struct.unpack_from("<iI", data, off)
            if tag == 0:
                break
            if tag == 14:  # DT_SONAME
                start = strtab[4] + val
                return data[start:data.index(b"\0", start)].decode()
    return None


def soname_links(root):
    made = 0
    for d in ("lib", "usr/lib"):
        full = os.path.join(root, d)
        if not os.path.isdir(full):
            continue
        for name in sorted(os.listdir(full)):
            p = os.path.join(full, name)
            if os.path.islink(p) or not os.path.isfile(p) or ".so" not in name:
                continue
            so = soname(p)
            if not so or so == name or "/" in so:
                continue
            link = os.path.join(full, so)
            if os.path.lexists(link):
                continue
            os.symlink(name, link)
            made += 1
    return made


def relative_links(root):
    fixed = 0
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            if not os.path.islink(p):
                continue
            target = os.readlink(p)
            if not target.startswith("/"):
                continue
            rel = os.path.relpath(os.path.join(root, target.lstrip("/")), dirpath)
            os.unlink(p)
            os.symlink(rel, p)
            fixed += 1
    return fixed


def deb_data(deb):
    """The data.tar.* member of a .deb (an ar archive) as a tarfile."""
    if deb[:8] != b"!<arch>\n":
        raise SystemExit("not a .deb")
    p = 8
    while p < len(deb):
        name = deb[p:p + 16].decode().strip().rstrip("/")
        size = int(deb[p + 48:p + 58].decode().strip())
        body = deb[p + 60:p + 60 + size]
        if name.startswith("data.tar"):
            if name.endswith(".xz"):
                body = lzma.decompress(body)
            return tarfile.open(fileobj=io.BytesIO(body), mode="r:*")
        p += 60 + size + (size & 1)
    raise SystemExit("no data.tar in the .deb")


def add_libpng(root):
    lib = os.path.join(root, "lib")
    link = os.path.join(lib, "libpng16.so.16")
    if os.path.lexists(link) and os.path.exists(link):
        print("libpng16: already present")
        return
    dest = link
    if os.path.islink(link):  # the firmware ships libpng16.so.16 -> libpng.so, without libpng.so
        dest = os.path.join(lib, os.readlink(link))
    local = os.environ.get("LIBPNG_DEB")
    if local:
        with open(local, "rb") as f:
            deb = f.read()
    else:
        print("libpng16: downloading", LIBPNG_URL)
        with urllib.request.urlopen(LIBPNG_URL, timeout=120) as r:
            deb = r.read()
    got = hashlib.sha256(deb).hexdigest()
    if got != LIBPNG_SHA256:
        raise SystemExit("libpng16 .deb has SHA-256 %s, expected %s" % (got, LIBPNG_SHA256))
    data = deb_data(deb).extractfile(LIBPNG_MEMBER).read()
    with open(dest, "wb") as f:
        f.write(data)
    os.chmod(dest, 0o755)
    if not os.path.lexists(link):
        os.symlink(os.path.basename(dest), link)
    print("libpng16: installed as", os.path.relpath(dest, root))


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main(tgz, root):
    os.makedirs(root, exist_ok=True)
    sha = file_sha256(tgz)
    if sha != TESTED_SHA256:
        print("warning: %s is not the tested firmware %s (SHA-256 %s); it may not work, and the"
              " tap positions may differ" % (tgz, TESTED_VERSION, sha))
    print("unpacking", tgz)
    subprocess.run(["tar", "-xzf", tgz, "-C", root, "--no-same-owner", "--no-same-permissions"],
                   check=True)
    print("absolute symlinks made relative:", relative_links(root))
    print("soname links:", soname_links(root))
    ld = os.path.join(root, "lib/ld-linux.so.3")  # glibc 2.11's ld.so carries no DT_SONAME
    lds = sorted(n for n in os.listdir(os.path.join(root, "lib")) if n.startswith("ld-2.") and n.endswith(".so"))
    if not os.path.lexists(ld) and lds:
        os.symlink(lds[-1], ld)
        print("linked lib/ld-linux.so.3 ->", lds[-1])
    crypto = os.path.join(root, "usr/lib/libcrypto.so")
    if not os.path.lexists(crypto) and os.path.exists(crypto + ".0.9.8"):
        os.symlink("libcrypto.so.0.9.8", crypto)
        print("linked usr/lib/libcrypto.so -> libcrypto.so.0.9.8")
    add_libpng(root)
    for d in ("dev", "proc", "sys", "tmp", "var", "mnt/onboard", "mnt/sd"):
        os.makedirs(os.path.join(root, d), exist_ok=True)
    nickel = os.path.join(root, "usr/local/Kobo/nickel")
    if not os.path.exists(nickel):
        raise SystemExit("warning: %s is missing: is this the right firmware?" % nickel)
    with open(os.path.join(root, ".nickel-emu-firmware"), "w") as f:
        f.write("koboroot_sha256=%s\ntested=%s\n" % (sha, "yes" if sha == TESTED_SHA256 else "no"))
    print("root ready:", root)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], os.path.abspath(sys.argv[2]))
