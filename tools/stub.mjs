// A stub store for the emulated e-reader: HTTP on :80 and HTTPS on :443 (every host name), DNS
// on :53/udp (every name answers with this host). It runs in a container on an internal Docker
// network, so the emulated device can reach nothing else. It holds no real account data and
// never forwards anything.
//
// Every request is logged in full (method, url, headers, body) as one JSON line to LOG; every
// DNS question too. Answers are the smallest that Nickel accepted, written from the requests it
// made here and from public descriptions of the store API.
//
// SPDX-License-Identifier: MIT
// usage: node stub.mjs LOG BOOK_DIR [SELF_IP]
// Env: TLS_DIR (stub.crt and stub.key: also serve HTTPS), SYNC_DELAY_MS (hold library-sync replies),
//      CLOUD_LINKS=1 (turn on the Google Drive and Dropbox entries)
import { createServer } from "node:http";
import { createServer as createTls } from "node:https";
import { createSocket } from "node:dgram";
import { appendFileSync, readFileSync, readdirSync, statSync } from "node:fs";
import { createHash } from "node:crypto";
import { inflateRawSync } from "node:zlib";

const [LOG, BOOKS, SELF = "172.31.77.2"] = process.argv.slice(2);
const S = `http://${SELF}`;
const t0 = Date.now();
const log = (o) => appendFileSync(LOG, JSON.stringify({ t: new Date().toISOString(), ms: Date.now() - t0, ...o }) + "\n");

// ---- DNS --------------------------------------------------------------------------------
const dns = createSocket("udp4");
dns.on("message", (q, rinfo) => {
  try {
    let p = 12;
    const labels = [];
    while (q[p]) { labels.push(q.subarray(p + 1, p + 1 + q[p]).toString()); p += q[p] + 1; }
    const qtype = q.readUInt16BE(p + 1);
    const qend = p + 5;
    const name = labels.join(".");
    log({ kind: "dns", from: rinfo.address, name, qtype });
    const head = Buffer.from(q.subarray(0, 12));
    head.writeUInt16BE(0x8180, 2);          // response, recursion available, no error
    head.writeUInt16BE(1, 4); head.writeUInt16BE(qtype === 1 ? 1 : 0, 6);
    head.writeUInt16BE(0, 8); head.writeUInt16BE(0, 10);
    const parts = [head, q.subarray(12, qend)];
    if (qtype === 1) {
      const a = Buffer.alloc(16);
      a.writeUInt16BE(0xc00c, 0); a.writeUInt16BE(1, 2); a.writeUInt16BE(1, 4);
      a.writeUInt32BE(60, 6); a.writeUInt16BE(4, 10);
      SELF.split(".").forEach((x, i) => { a[12 + i] = Number(x); });
      parts.push(a);
    }
    dns.send(Buffer.concat(parts), rinfo.port, rinfo.address);
  } catch (e) { log({ kind: "dns-error", error: String(e) }); }
});
dns.bind(53, "0.0.0.0");

// ---- the library the stub knows ---------------------------------------------------------
const uuid = (s) => {
  const h = createHash("sha1").update(s).digest("hex");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-5${h.slice(13, 16)}-a${h.slice(17, 20)}-${h.slice(20, 32)}`;
};
const T = "2026-01-01T00:00:00Z";

// A minimal zip reader (central directory, stored or deflated members): enough to read an
// EPUB's container.xml and OPF without dependencies.
function zipEntry(buf, name) {
  let e = buf.length - 22;
  while (e >= 0 && buf.readUInt32LE(e) !== 0x06054b50) e--;
  if (e < 0) return null;
  let p = buf.readUInt32LE(e + 16);
  for (let n = buf.readUInt16LE(e + 10); n > 0; n--) {
    const method = buf.readUInt16LE(p + 10), csize = buf.readUInt32LE(p + 20);
    const nlen = buf.readUInt16LE(p + 28), xlen = buf.readUInt16LE(p + 30), clen = buf.readUInt16LE(p + 32);
    const off = buf.readUInt32LE(p + 42);
    if (buf.toString("utf8", p + 46, p + 46 + nlen) === name) {
      const start = off + 30 + buf.readUInt16LE(off + 26) + buf.readUInt16LE(off + 28);
      const data = buf.subarray(start, start + csize);
      return (method === 8 ? inflateRawSync(data) : data).toString("utf8");
    }
    p += 46 + nlen + xlen + clen;
  }
  return null;
}
const unxml = (s) => s.replace(/<[^>]*>/g, "").replace(/&lt;/g, "<").replace(/&gt;/g, ">")
  .replace(/&quot;/g, '"').replace(/&#39;|&apos;/g, "'").replace(/&amp;/g, "&").trim();
// title, author, publisher, description and language from the book's OPF
function opfMeta(file) {
  try {
    const buf = readFileSync(file);
    const opfPath = /full-path="([^"]+)"/.exec(zipEntry(buf, "META-INF/container.xml") ?? "")?.[1];
    const opf = opfPath ? zipEntry(buf, opfPath) ?? "" : "";
    const dc = (tag) => { const m = new RegExp(`<dc:${tag}\\b[^>]*>([\\s\\S]*?)</dc:${tag}>`).exec(opf); return m ? unxml(m[1]) : undefined; };
    return { title: dc("title"), author: dc("creator"), publisher: dc("publisher"), description: dc("description"), language: dc("language") };
  } catch (e) { return {}; }
}
// every .kepub.epub in BOOK_DIR; metadata from its OPF, overridden by NAME.json if present
const books = readdirSync(BOOKS).filter((f) => f.endsWith(".kepub.epub")).sort().map((f) => {
  const file = `${BOOKS}/${f}`, side = `${BOOKS}/${f.replace(/\.kepub\.epub$/, ".json")}`;
  const meta = Object.fromEntries(Object.entries(opfMeta(file)).filter(([, v]) => v));
  try { Object.assign(meta, JSON.parse(readFileSync(side, "utf8"))); } catch {}
  return { title: f.replace(/\.kepub\.epub$/, ""), author: "Unknown", ...meta, file, size: statSync(file).size, id: uuid(f) };
});

const entitlement = (b) => ({
  Accessibility: "Full", ActivePeriod: { From: T }, Created: T, CrossRevisionId: b.id, Id: b.id,
  IsHiddenFromArchive: false, IsLocked: false, IsRemoved: false, LastModified: T,
  OriginCategory: "Imported", RevisionId: b.id, Status: "Active",
});
const metadata = (b) => ({
  Categories: ["00000000-0000-0000-0000-000000000001"],
  ContributorRoles: [{ Name: b.author }], Contributors: [b.author],
  CoverImageId: b.id, CrossRevisionId: b.id,
  CurrentDisplayPrice: { CurrencyCode: "USD", TotalAmount: 0 },
  CurrentLoveDisplayPrice: { TotalAmount: 0 },
  Description: b.description ?? "",
  DownloadUrls: [{ Format: "KEPUB", Size: b.size, Url: `${S}/download/${b.id}/kepub`, Platform: "Generic" }],
  EntitlementId: b.id, ExternalIds: [], Genre: "00000000-0000-0000-0000-000000000001",
  IsEligibleForKoboLove: false, IsInternetArchive: false, IsPreOrder: false, IsSocialEnabled: true,
  Language: b.language ?? "en", PhoneticPronunciations: {}, PublicationDate: T,
  Publisher: { Imprint: "", Name: b.publisher ?? "Stub Press" }, RevisionId: b.id,
  Title: b.title, WorkId: b.id,
});
const states = new Map();   // EntitlementId -> last ReadingState the device sent
const readingState = (b) => states.get(b.id) ?? {
  Created: T, CurrentBookmark: { LastModified: T }, EntitlementId: b.id, LastModified: T,
  PriorityTimestamp: T, Statistics: { LastModified: T },
  StatusInfo: { LastModified: T, Status: "ReadyToRead", TimesStartedReading: 0 },
};

// ---- resources handed out by /v1/initialization -----------------------------------------
const resources = {
  library_sync: `${S}/v1/library/sync`,
  library_book: `${S}/v1/user/library/books/{LibraryItemId}`,
  library_items: `${S}/v1/user/library`,
  library_metadata: `${S}/v1/library/{Ids}/metadata`,
  reading_state: `${S}/v1/library/{Ids}/state`,
  tags: `${S}/v1/library/tags`,
  tag_items: `${S}/v1/library/tags/{TagId}/Items`,
  delete_tag: `${S}/v1/library/tags/{TagId}`,
  delete_tag_items: `${S}/v1/library/tags/{TagId}/items/delete`,
  rename_tag: `${S}/v1/library/tags/{TagId}`,
  delete_entitlement: `${S}/v1/library/{Ids}`,
  image_host: S,
  image_url_template: `${S}/images/{ImageId}/{Width}/{Height}/false/image.jpg`,
  image_url_quality_template: `${S}/images/{ImageId}/{Width}/{Height}/{Quality}/{IsGreyscale}/image.jpg`,
  device_auth: `${S}/v1/auth/device`,
  device_refresh: `${S}/v1/auth/refresh`,
  user_profile: `${S}/v1/user/profile`,
  user_loyalty_benefits: `${S}/v1/user/loyalty/benefits`,
  user_wishlist: `${S}/v1/user/wishlist`,
  get_tests_request: `${S}/v1/analytics/gettests`,
  post_analytics_event: `${S}/v1/analytics/event`,
  reading_services_host: S,
  store_host: SELF,
  // no oauth_host: with it Nickel wants an OpenID login (.well-known/openid-configuration)
  use_one_store: "False",
  kobo_onestorelibrary_enabled: "False",
  kobo_subscriptions_enabled: "False",
  kobo_audiobooks_enabled: "False",
  kobo_wishlist_enabled: "False",
  kobo_shelfie_enabled: "False",
  kobo_superpoints_enabled: "False",
  kobo_redeem_enabled: "False",
  kobo_nativeborrow_enabled: "False",
  // the Google Drive and Dropbox entries under More appear only when these are "True"
  // (CLOUD_LINKS=1); the stub serves no link flow, so their Get started goes nowhere
  kobo_googledrive_link_account_enabled: process.env.CLOUD_LINKS === "1" ? "True" : "False",
  kobo_dropbox_link_account_enabled: process.env.CLOUD_LINKS === "1" ? "True" : "False",
};

const json = (res, code, body, headers = {}) => {
  const s = JSON.stringify(body);
  res.writeHead(code, { "Content-Type": "application/json; charset=utf-8", "Content-Length": Buffer.byteLength(s), ...headers });
  res.end(s);
  return { code, bytes: Buffer.byteLength(s) };
};

function route(req, res, url, body) {
  const p = url.pathname;
  if (p === "/generate_204") { res.writeHead(204); res.end(); return { code: 204 }; }
  if (p === "/hotspot-detect.html") {
    const s = "<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>";
    res.writeHead(200, { "Content-Type": "text/html" }); res.end(s); return { code: 200 };
  }
  if (p === "/buildinfo.xml") {   // Nickel's first reachability probe (Host: www.kobo.com)
    const s = '<?xml version="1.0" encoding="utf-8"?><buildinfo></buildinfo>';
    res.writeHead(200, { "Content-Type": "text/xml" }); res.end(s); return { code: 200 };
  }
  if (/^\/1\.0\/UpgradeCheck\//.test(p)) {   // firmware update check: nothing to offer
    return json(res, 200, { Data: null, ReleaseNoteURL: null, UpgradeType: "None", UpgradeURL: null });
  }
  if (/^\/(g\/)?collect$/.test(p)) { res.writeHead(204); res.end(); return { code: 204 }; }   // analytics
  if (p === "/v1/affiliate") return json(res, 200, { AffiliateName: "Kobo" });
  if (p === "/v1/initialization") {
    return json(res, 200, { Resources: resources }, { "x-kobo-apitoken": "e30=" });
  }
  if (p === "/v1/auth/device" || p === "/v1/auth/refresh") {
    let uk = "";
    try { uk = JSON.parse(body.toString()).UserKey ?? ""; } catch {}
    return json(res, 200, {
      AccessToken: "stub-access-token", RefreshToken: "stub-refresh-token",
      TokenType: "Bearer", TrackingId: uuid("tracking"), UserKey: uk || uuid("userkey"),
    });
  }
  if (p === "/v1/library/sync") {
    const token = req.headers["x-kobo-synctoken"] ?? "";
    // first sync (no token from us yet): every book; later: only changed reading states
    let known = false;
    try { known = JSON.parse(Buffer.from(token, "base64").toString()).stub !== undefined; } catch {}
    const items = known ? [] : books.map((b) => ({
      NewEntitlement: { BookEntitlement: entitlement(b), BookMetadata: metadata(b), ReadingState: readingState(b) },
    }));
    // base64 JSON, the shape real tokens have; the device should send it back on the next sync
    return json(res, 200, items, { "x-kobo-synctoken": Buffer.from(JSON.stringify({ stub: Date.now() })).toString("base64") });
  }
  let m = p.match(/^\/v1\/library\/([^/]+)\/state$/);
  if (m) {
    const b = books.find((x) => x.id === m[1]);
    if (req.method === "PUT") {
      let rs = null;
      try { rs = JSON.parse(body.toString()).ReadingStates?.[0]; } catch {}
      if (rs) states.set(m[1], rs);
      return json(res, 200, {
        RequestResult: "Success",
        UpdateResults: [{ CurrentBookmarkResult: { Result: "Success" }, EntitlementId: m[1],
          StatisticsResult: { Result: "Success" }, StatusInfoResult: { Result: "Success" } }],
      });
    }
    return b ? json(res, 200, [readingState(b)]) : json(res, 404, {});
  }
  m = p.match(/^\/v1\/library\/([^/]+)\/metadata$/);
  if (m) {
    const b = books.find((x) => x.id === m[1]);
    return b ? json(res, 200, [metadata(b)]) : json(res, 404, {});
  }
  m = p.match(/^\/download\/([^/]+)\/kepub$/);
  if (m) {
    const b = books.find((x) => x.id === m[1]);
    if (!b) return json(res, 404, {});
    const data = readFileSync(b.file);
    res.writeHead(200, { "Content-Type": "application/epub+zip", "Content-Length": data.length });
    res.end(data);
    return { code: 200, bytes: data.length };
  }
  if (p === "/v1/user/profile") return json(res, 200, {});
  if (p === "/v1/user/loyalty/benefits") return json(res, 200, { Benefits: {} });
  if (p === "/v1/analytics/gettests") return json(res, 200, { Result: "Success", TestKey: "", Tests: {} });
  if (p === "/v1/analytics/event") return json(res, 200, {});
  if (p === "/v1/library/tags") return json(res, 200, []);
  // a 404 here fails the whole sync (WebRequestErr); an empty success is enough
  if (p === "/v1/user/add-device") return json(res, 200, { Result: "Success" });
  if (p === "/v1/deals") return json(res, 200, {});
  // store shelves (featured lists, recommendations, next reads, wishlist): empty, not 404; a 404
  // on a home-screen refresh shows a "Network Error" dialog over whatever is on screen
  if (/^\/v1\/products\/(featured\/|[^/]+\/(recommendations|nextread)$)/.test(p)) return json(res, 200, { Items: [], TotalCount: 0 });
  if (p === "/v1/user/recommendations" || p === "/v1/user/wishlist") return json(res, 200, { Items: [], TotalCount: 0 });
  return json(res, 404, {});
}

const handler = (req, res) => {
  const chunks = [];
  req.on("data", (c) => chunks.push(c));
  req.on("end", () => {
    const body = Buffer.concat(chunks);
    const url = new URL(req.url, `http://${req.headers.host ?? SELF}`);
    const answer = () => {
      let out;
      try { out = route(req, res, url, body); } catch (e) { out = json(res, 500, { error: String(e) }); }
      const text = body.length && /json|text|form/.test(req.headers["content-type"] ?? "") ? body.toString() : undefined;
      log({ kind: "http", tls: req.socket.encrypted ? true : undefined, host: req.headers.host, from: req.socket.remoteAddress, method: req.method, url: req.url, headers: req.headers,
        body: text, bodyBase64: body.length && text === undefined ? body.toString("base64") : undefined, reply: out });
    };
    // SYNC_DELAY_MS holds the library-sync reply back, so a screenshot can catch a sync running
    const delay = url.pathname === "/v1/library/sync" ? Number(process.env.SYNC_DELAY_MS ?? 0) : 0;
    if (delay > 0) setTimeout(answer, delay); else answer();
  });
};
// Keep idle connections open for minutes, as real servers do. Node closes them after 5 s, and
// Nickel's Qt 5.2 network stack reuses a pooled connection for a form POST without noticing it
// was closed: the POST fails on the device ("Unknown error") and never reaches the server.
const longIdle = (server) => Object.assign(server, { keepAliveTimeout: 600_000, headersTimeout: 601_000, requestTimeout: 0 });
longIdle(createServer(handler)).listen(80, "0.0.0.0");
// HTTPS with a certificate from the local test CA (TLS_DIR/stub.crt, stub.key); the CA is in the
// firmware copy's /etc/ssl/certs, so Nickel trusts it. Only names that resolve here (all of them).
const TLS = process.env.TLS_DIR;
if (TLS) {
  longIdle(createTls({ cert: readFileSync(`${TLS}/stub.crt`), key: readFileSync(`${TLS}/stub.key`), minVersion: "TLSv1" },
    handler)).listen(443, "0.0.0.0");
}

log({ kind: "start", pid: process.pid, books: books.map((b) => ({ id: b.id, title: b.title, size: b.size })) });
