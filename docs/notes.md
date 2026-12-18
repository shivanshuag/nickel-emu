# How NickelEmu works, in detail

These notes describe firmware 4.38.23852 (Qt 5.2.1, glibc 2.11.1) on the Kobo Clara HD
(`PLATFORM=mx6sll-ntx PRODUCT=nova`, platform id `00000000-0000-0000-0000-000000000376`).
Everything here was learned by running the firmware and watching what it does: its log, its
system calls (`QEMU_OPTS=-strace`), its D-Bus traffic and its HTTP requests.

## The firmware root

The update package (`kobo-update-<version>.zip`) holds `KoboRoot.tgz`. That is an overlay for a
device that is already installed, not a complete root file system. `scripts/prepare-root.py`
turns it into something that runs:

- It untars without owners or special permissions, and rewrites absolute symlinks as relative
  ones, so they resolve inside the root.
- It creates the soname links `ldconfig` would make. It also adds `lib/ld-linux.so.3 ->
  ld-2.11.1.so` (the loader has no SONAME, so it needs its own link) and
  `usr/lib/libcrypto.so -> libcrypto.so.0.9.8` (it is OpenSSL 1.0.1u).
- libpng16 exists only in the factory image; the overlay has a dangling
  `libpng16.so.16 -> libpng.so`. Debian 9's `libpng16-16` for armhf works there, because it needs
  only GLIBC 2.4/2.11 symbols. The script downloads it from archive.debian.org, checks its
  SHA-256 and puts the library at the link's target.

## Running it: qemu-user in a container

`emu.sh start` imports a Docker image that holds only `qemu-arm-static`. It bind-mounts the
firmware's directories (`bin drivers etc lib libexec mnt sbin usr var tmp`) at `/` and runs
`/qemu-arm-static /usr/local/Kobo/nickel -platform kobo`. The environment is `PLATFORM`,
`PRODUCT`, `INTERFACE=eth0`, `NICKEL_HOME=/mnt/onboard/.kobo`,
`LD_LIBRARY_PATH=/usr/local/Kobo` and `KOBO_DEBUG_STDOUT=1`. The last one sends Nickel's
categorised log to `docker logs`.

Why a container: without binfmt, a plain `qemu-arm -L root` run would send every `system()` or
`execve` Nickel makes to the host's `/bin/sh` (it calls `ifconfig`, `killall` and others). Files
missing from the root would also fall back to host paths. In the container those calls fail
harmlessly, with "After execve: Permission denied" about once a second.

On its first boot Nickel creates `.kobo/KoboReader.sqlite` (plain SQLite) and
`.kobo/Kobo/Kobo eReader.conf`. `emu.sh start` provides:
- A fake battery: `/sys/class/power_supply/{mc13892_bat,battery}/{capacity,status}`. Without it,
  Nickel shows only the "battery empty" screen.
- The FIFO `/tmp/nickel-hardware-status`. On a device, hotplug scripts write lines such as
  `usb plug add` into it. Here `emu.sh hw` writes them.

## The framebuffer

- `/dev/fb0` is a bind-mounted 32 MiB plain file. The `kobo` QPA plugin's `open`, `access` and
  `mmap` work on it natively, and the host reads the pixels (`tools/fb2png.py`).
- The shim exports `ioctl`, which interposes on `ioctl@GLIBC_2.4`. It answers a request with
  type byte `'F'` on a regular file. Any other request goes to the kernel as a raw system call.
- `FBIOGET_VSCREENINFO` and `FSCREENINFO` describe an `mxc_epdc_fb` panel, 1448x1072
  landscape on the Clara HD (`KFB_PANEL`, set per model by `emu.sh`). An odd `rotate` swaps the sides. `xres_virtual` is aligned to 32 (1088),
  `yres_virtual` is two screens, and `line_length` is 1088 * 4. `FBIOPUT_VSCREENINFO` takes the
  caller's bpp, rotate and yoffset, and recomputes the rest.
- The Clara HD asks for 32 bpp and rotate 3. Memory is then upright portrait XRGB8888,
  1072x1448.
- Each `MXCFB_SEND_UPDATE` adds a line to `$EMU_STATE/updates.log`. `emu.sh wait-updates`
  counts these lines. A tap that changes nothing gives no update, so check a shot instead.
  Every other `'F'` ioctl succeeds as a no-op, with its outputs zeroed.

Shim build notes: zig's `cc` links compiler-rt and exports hundreds of helper symbols, so a
version script (`kfb.map`) keeps only the hooks. The code is compiled with `-fno-builtin`;
otherwise clang turns copy loops into calls to `memset`, and the shim's own `memset` recursed.
The shim links with `-z lazy`, because glibc 2.11's loader mishandles `-z now` objects whose
`.rel.dyn` is not empty.

## Touch

- The touch driver is Qt's evdev touch handler as Kobo ships it (`generic/libkevdevtouch.so`).
  It opens only the device named in `QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS`, which `emu.sh` sets
  to `/dev/input/event1`.
- That device is a FIFO, `$EMU_STATE/touch`. The shim's `open` hook opens it read-write, so it
  never reports EOF when the host writer closes. Its `open64` hook returns ENOENT for that path,
  so the keys plugin (which opens event1-4 with `open64`) leaves it alone.
- The shim answers `'E'` ioctls on a FIFO:
  - `EVIOCGBIT`: EV_SYN/KEY/ABS, BTN_TOUCH, and the MT slot, position, tracking id, pressure and
    touch-major axes, so the handler uses multi-touch protocol B.
  - `EVIOCGABS`: x 0..1447, y 0..1080 on the Clara HD (per model, from `KFB_TOUCH_*`),
    pressure 0..255, slot 0..9.
  - `EVIOCGNAME`: `cyttsp5_mt`.
  - `EVIOCGRAB`: 0.
- Records are 16 bytes, the 32-bit ARM `input_event`. `tools/tap.py` writes a tap as one frame
  (slot, tracking id, position, pressure, BTN_TOUCH 1, SYN), then the release 120 ms later. A
  swipe adds a position frame every 25 ms.
- Axis mapping on the Clara HD: the plugin maps device (x, y) to screen (1080 - y, x), with no
  scaling. So `tap.py` sends device x = Y and device y = 1080 - X for screen pixel (X, Y).
  `TAP_MAP=swap|mirrory` selects the other mappers the plugin has, for other models (untested).
  The ABS maxima matter: with an x maximum of 1071, taps on the bottom tab bar were dropped.
- The plugin picks its mapper from `PLATFORM`/`PRODUCT`; its constants do not come from the
  ABS ranges. On the Forma (frost) the mirror-x constant is 1440: screen x = 1440 - device y.
  This was measured by tapping the search keyboard at known points and reading the letters
  typed (with 1080, every tap left of x = 1080 landed 360 px to the right). `TAP_MIRROR` sets
  it, and the Forma's ABS y range is 0..1440 so no point is dropped. After the mapper the plugin applies a transform Nickel sets for the
  rotation; in portrait it was the identity on both models.

## The Forma

- Firmware: the update check gives the same 4.38.23852 file for platform ids 376, 377 and 380.
  `bin/kobo_config.sh` maps the Forma's board (PCB E80K0*) to product `frost`; its upgrade
  directory is `mx6sll-ntx`; its device tree has the same cyttsp5 touch controller as the
  Clara HD.
- Screen: Nickel asks for rotate 1 (the Clara HD asks for 3), 32 bpp, 1440x1920, line length
  5760. The fake framebuffer file is 32 MiB, enough for the virtual 1440x3840 at 4 bytes.
  The panel is reported as 1920x1440 and 122x163 mm.
- Setup, battery, fake Wi-Fi, the stub sync and the upgrade check ("None") work as on the
  Clara HD. Requests carry `x-kobo-devicemodel: Kobo Forma` and platform id 380, which Nickel
  writes into `.kobo/version` itself.
- More shows My Dropbox and My Google Drive only when `/v1/initialization` has
  `kobo_dropbox_link_account_enabled` and `kobo_googledrive_link_account_enabled` set to
  "True" (`CLOUD_LINKS=1` for the stub). A signed-in user alone does not show them. Each opens
  an intro page with Get Started, which starts the account link; that flow is not served.

## Offline setup over USB

1. Tap "Don't have a Wi Fi network?". Nickel asks for a USB cable.
2. `emu.sh hw usb plug add`. Nickel shows "Download Kobo Desktop".
3. While "connected", insert a minimal `user` row from the host:
   `UserID='00000000-0000-0000-0000-000000000000'`, with an empty key, name and email.
4. `emu.sh hw usb plug remove`. Nickel logs "USB Unplug: User found" and shows the home screen.

To sideload a book (`emu.sh sideload`): `usb plug add`, tap Connect, copy a `.kepub.epub` into
the root's `mnt/onboard/`, then `usb plug remove`. Nickel imports it in-process on the unplug
and it shows in My Books; the "After execve: Permission denied" lines around it come from
Nickel's helper calls and do not affect the import. Two things matter: the files must be
writable by your user while "connected" (Nickel, as root, owns `mnt/onboard`, so `sideload`
hands it to your user first), and the tap must land on Connect (`emu.sh tap connect`), or the
storage is never handed over. A plain `.epub` is not imported: Adobe's parser finds
no metadata, and its helper process cannot run under qemu-user anyway. The shim has an opt-in
`execve` hook (`KFB_EXEC=<path prefixes>`) that re-runs allowed ARM programs through qemu, but
it did not fix this.

## Online: Wi-Fi over D-Bus

Nickel drives Wi-Fi through dhcpcd's D-Bus service (`name.marples.roy.dhcpcd`, path
`/name/marples/roy/dhcpcd`). It does not use a wpa_supplicant socket or a DHCP line on the
hardware FIFO.
- `tools/fakebus.py` runs on the host. It is both the system bus (`$EMU_STATE/system_bus_socket`,
  mounted as `/kfb`) and that service.
- It offers one open, already saved network, "NickelEmu". A scan auto-joins it and replays what
  dhcpcd would send: WpaStatus COMPLETED, CARRIER, then BOUND with the container's address.
- It also binds `/dev/log` to catch syslog lines.

The wire types that matter differ from what the dhcpcd-dbus XML declares. `ScanResults` is
`aa{sv}`. `ListNetworks` must be `a(isss)` (id, ssid, bssid, flags); with `aa(isss)` Nickel
finds no known networks, and Sync asks you to join a network although the Wi-Fi icon is on.
Signals carry the NO_REPLY_EXPECTED flag.

Nickel counts as connected when all of these hold:
- dhcpcd reports status `connected`;
- `QNetworkInterface::interfaceFromName("eth0")` is valid and has an address;
- WpaStatus carries the ssid;
- ListNetworks has a known network with that ssid.

## Online: network, DNS, TLS, account

- **Network.** `emu.sh net-up` creates `nickel-emu-net` with `docker network create --internal`
  (172.31.77.0/24 by default, `EMU_NET_PREFIX`). It runs the stub at .2 and starts fakebus.
  Nickel runs at .10 with `--dns` pointing at the stub. `boot-online` also adds a default route
  via the stub, inside the container only.
- **DNS.** The stub answers every A query with its own address. Names Nickel asks for include
  www.kobo.com, api.kobobooks.com, ssl.google-analytics.com and captive.apple.com.
- **TLS.** Whatever `api_endpoint` says, Nickel calls `https://api.kobobooks.com`
  (UpgradeCheck) and `https://ssl.google-analytics.com`. If they are refused, the sync fails.
  - `scripts/make-tls.sh` makes a local test CA, and a stub certificate for `*.kobobooks.com`,
    `*.kobo.com`, `*.google-analytics.com`, `*.ereaderupgrade.com` and the stub's IP.
  - It installs the CA in the firmware root's `etc/ssl/certs/`: a PEM file, its hash link, and
    `ca-certificates.crt`. The firmware's OpenSSL and Qt trust it without patching.
  - All other traffic is plain http to `api_endpoint=http://<stub>`, set by
    `tools/set-endpoint.py`.
- **Account.** `tools/sign-in.py` replaces the `user` row with a made-up user that only the stub
  knows: a made-up UserID, the access token `stub-access-token`, and the migration flags
  set. Without a user, Nickel syncs as the zero user and stops early.
- **OAuth.** If the initialization resources contain `oauth_host`, Nickel wants an OpenID
  login. The stub leaves it out, and `set-endpoint.py` removes it from the conf, so Nickel uses
  the legacy bearer token.

## The request sequence (one sync, after sign-in)

The `/v1` calls carry `Authorization: Bearer <AccessToken>`, except add-device. The library
calls also send these headers:
- `x-kobo-deviceid` (64 hex characters)
- `x-kobo-devicemodel: Kobo Clara HD`
- `x-kobo-appversion: 4.38.23852`
- `x-kobo-platformid`
- `x-kobo-affiliatename`

1. At boot, with Wi-Fi up: `GET /buildinfo.xml`, `GET /hotspot-detect.html` (the captive-portal
   check), then `GET /v1/initialization`. The stub answers with a resources map that holds its
   own address in every URL.
2. On a fresh token: `POST /v1/auth/device`, which returns AccessToken, RefreshToken, TokenType
   and UserKey.
3. Then:
   - https `GET /1.0/UpgradeCheck/Device/<platform>/Kobo/<version>/<serial>`, twice;
   - `GET /v1/initialization`, `/v1/user/profile`, `/v1/user/loyalty/benefits`, `/v1/deals`;
   - `POST /v1/analytics/gettests`;
   - `POST /v1/user/add-device`, with `x-kobo-userkey` and no Authorization.
   A 404 on deals or add-device fails the whole sync.
4. `GET /v1/library/sync?Filter=ALL&DownloadUrlFilter=Generic,Android&PrioritizeRecentReads=true`
   returns a JSON array of `{NewEntitlement: {BookEntitlement, BookMetadata, ReadingState}}`.
5. For a new book:
   - the cover, `GET /images/<id>/1072/1448/80/False/image.jpg` (if it is missing, Nickel
     generates one);
   - `GET /v1/library/<id>/metadata`;
   - the `DownloadUrls` entry (`/download/<id>/kepub`), sent **without** Authorization, so a
     real server's download URL must carry its own secret;
   - `GET /api/v3/content/<id>/annotations?limit=100`.
6. Store pages (wishlist, recommendations, featured, prices): 404 is harmless.
7. All the while: https `ssl.google-analytics.com/collect` every few seconds (the stub answers
   204).
8. Closing a book: `PUT /v1/library/<id>/state` with
   `{ReadingStates: [{EntitlementId, LastModified, CurrentBookmark: {ProgressPercent,
   ContentSourceProgressPercent, Location: {Source, Type: "KoboSpan", Value}}, Statistics,
   StatusInfo: {Status: "Reading"}}]}`.

The stub writes every request (method, path, headers, body) to `$EMU_STATE/requests.jsonl`. It
also writes a `{"kind":"start"}` line once it is listening; `net-up` waits for that line.

## Problems met, and what fixed them

- `docker import` of a file in `/tmp` failed with snap Docker. Piping the tar on stdin works.
- The shim must not have an init function or import data symbols that need relocations at load
  time, and it must link lazily (see the shim build notes above).
- The first touch calibration tap chose the wrong language, because the mapper mirrors one axis
  as well as swapping.
- The Wi-Fi icon was on, but Nickel was "not connected", because of the `ListNetworks`
  signature.
- The sync failed on https UpgradeCheck, so the test CA was added.
- The sync failed on 404s for deals and add-device, so the stub returns empty successes.
- Forms in Nickel's web views (a sign-in page, say) never submitted: Continue went grey and no
  POST reached the server. Nickel's log (`docker logs`, `packetdump.warning`) showed the POST
  failing with "Unknown error" after `QIODevice::write: device not open` and
  `QHttpNetworkConnectionChannel::sendRequest() called without QHttpNetworkReply`. Qt 5.2 had
  reused a pooled keep-alive connection that the server had already closed: Node's HTTP server
  closes idle connections after 5 s, and typing a password on the on-screen keyboard takes
  longer. Qt retries a GET on a dead connection but not a POST. Any server or proxy in the
  path must keep idle connections open for minutes (`keepAliveTimeout`); the stub now keeps
  them for 10 minutes. With that, a form in a web view submits normally.
- The web views' JavaScript console goes to Nickel's log as `ui.debug` lines
  (`docker logs <container>`): the first place to look when a page misbehaves.
- A sync is too fast to catch in a screenshot. `STUB_ENV="-e SYNC_DELAY_MS=15000" ./emu.sh
  stub-restart` holds the library sync reply.

## Open questions

- **Sync token.** Nickel never sent `x-kobo-synctoken` back, whether the token was a plain
  string or base64 JSON, so every sync was a full one. Nickel coped: it made no duplicate and
  kept the local reading state. What makes it keep the token is not known yet.
- **Not exercised.** Paging (`x-kobo-sync: continue`), covers, annotations, deletions,
  collections, and a reading state sent from the server.
- **Other models.** Models beyond the Clara HD and the Forma need their own entry in
  `model_defaults`: `PLATFORM`/`PRODUCT`, panel, touch ranges and mapping.
- **Forma back arrow.** The top-left back arrow on the Forma's setup screens did not answer
  taps at (90, 92) or (90, 100); other taps in that column did.
