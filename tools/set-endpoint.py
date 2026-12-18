"""Point Nickel at a store endpoint: set api_endpoint in [OneStoreServices] of
"Kobo eReader.conf" and drop oauth_host (with it, Nickel wants an OpenID login the stub does
not offer). Line-based, so Qt's @Variant values and key order are kept. Stop Nickel first: it
rewrites the file on exit.

SPDX-License-Identifier: MIT
usage: python3 set-endpoint.py CONF URL
"""
import os
import sys


def main(conf, url):
    lines = []
    if os.path.exists(conf):
        with open(conf, encoding="utf-8") as f:
            lines = f.read().splitlines()
    out, section, done, found = [], None, False, False
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if section == "OneStoreServices" and not done:
                out.append("api_endpoint=" + url)
                done = True
            section = s[1:-1]
            found = found or section == "OneStoreServices"
            out.append(line)
            continue
        if section == "OneStoreServices":
            key = s.split("=", 1)[0]
            if key == "oauth_host":
                continue
            if key == "api_endpoint":
                if not done:
                    out.append("api_endpoint=" + url)
                    done = True
                continue
        out.append(line)
    if section == "OneStoreServices" and not done:
        out.append("api_endpoint=" + url)
        done = True
    if not found:
        if out and out[-1].strip():
            out.append("")
        out += ["[OneStoreServices]", "api_endpoint=" + url]
    os.makedirs(os.path.dirname(os.path.abspath(conf)), exist_ok=True)
    with open(conf, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print("%s: api_endpoint=%s" % (conf, url))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
