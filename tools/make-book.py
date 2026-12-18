#!/usr/bin/env python3
"""Write a small test book that only the stub knows: OUT_DIR/NAME.kepub.epub. The stub reads its
title and author from the OPF. The text is original to this project (no third-party content),
long enough to turn several pages per chapter.

SPDX-License-Identifier: MIT
usage: python3 make-book.py OUT_DIR [NAME [TITLE [AUTHOR]]]
  defaults: stub-book, "The Lighthouse Ledger", "Stub Author"
"""
import os
import sys
import zipfile
import zlib
from xml.sax.saxutils import escape

if len(sys.argv) < 2:
    raise SystemExit(__doc__)
out = sys.argv[1]
os.makedirs(out, exist_ok=True)
NAME = sys.argv[2] if len(sys.argv) > 2 else "stub-book"
TITLE = sys.argv[3] if len(sys.argv) > 3 else "The Lighthouse Ledger"
AUTHOR = sys.argv[4] if len(sys.argv) > 4 else "Stub Author"
UID = "urn:uuid:5e1f0c2a-0000-4000-8000-%012x" % (zlib.crc32(NAME.encode()) & 0xFFFFFFFFFFFF)

sentences = [
    "The keeper wrote the weather in the ledger every morning before the lamp was trimmed.",
    "Gulls argued over the rocks below, and the tide came in grey and patient.",
    "Nobody had sent a letter to the island in three winters, so the ledger was the only company.",
    "She counted the steps of the tower again, as if the number might have changed overnight.",
    "A ship passed far out, too far to signal, and she logged it anyway.",
    "The oil was low, the bread was older than she liked, and the radio only hissed.",
    "In the afternoon the fog lifted long enough to show the mainland, then closed again.",
    "She read the old entries aloud to hear a voice that was not the wind.",
]


def chapter(n):
    paras = []
    for p in range(14):
        s = [sentences[(n * 3 + p + k) % len(sentences)] for k in range(5)]
        paras.append("<p>%s</p>" % " ".join(s))
    return ('<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml">'
            "<head><title>Chapter %d</title></head><body><h1>Chapter %d</h1>%s</body></html>"
            % (n, n, "".join(paras)))


chapters = 6
path = os.path.join(out, NAME + ".kepub.epub")
with zipfile.ZipFile(path, "w") as z:
    z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
    z.writestr("META-INF/container.xml",
               '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
               '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
               "</rootfiles></container>")
    items = "".join('<item id="c%d" href="c%d.xhtml" media-type="application/xhtml+xml"/>' % (i, i)
                    for i in range(1, chapters + 1))
    spine = "".join('<itemref idref="c%d"/>' % i for i in range(1, chapters + 1))
    z.writestr("OEBPS/content.opf",
               '<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">'
               '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>%s</dc:title><dc:creator>%s</dc:creator>'
               '<dc:language>en</dc:language><dc:identifier id="id">%s</dc:identifier>'
               "<dc:publisher>Stub Press</dc:publisher><dc:description>A test book served only by the local stub.</dc:description></metadata>"
               '<manifest><item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>%s</manifest>'
               '<spine toc="ncx">%s</spine></package>' % (escape(TITLE), escape(AUTHOR), UID, items, spine))
    nav = "".join('<navPoint id="n%d" playOrder="%d"><navLabel><text>Chapter %d</text></navLabel><content src="c%d.xhtml"/></navPoint>'
                  % (i, i, i, i) for i in range(1, chapters + 1))
    z.writestr("OEBPS/toc.ncx",
               '<?xml version="1.0" encoding="utf-8"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
               '<head><meta name="dtb:uid" content="%s"/></head>'
               "<docTitle><text>%s</text></docTitle><navMap>%s</navMap></ncx>" % (UID, escape(TITLE), nav))
    for i in range(1, chapters + 1):
        z.writestr("OEBPS/c%d.xhtml" % i, chapter(i))

print(path, os.path.getsize(path))
