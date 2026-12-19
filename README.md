# NickelEmu

Run Nickel, the reading app on Kobo e-readers, on an ordinary x86-64 Linux machine. It runs
under qemu-arm user mode in a throwaway Docker container, with a fake screen, touchscreen and
Wi-Fi, and a small stub store on a private Docker network. With it you can watch and script
what the stock reading app does: tap through its screens, open a book, and see each HTTP
request a sync makes. This is useful when you build or test a server that speaks the same
protocol.

The repository, the Docker image and the containers are called `nickel-emu`. The project is
not affiliated with Rakuten Kobo (see Legal).

![My Books with two test books, and one of them open, on an emulated Clara HD](docs/images/nickelemu-clara-hd-library-and-page.png)

More: [sync and read, step by step](docs/images/nickelemu-sync-and-read.gif) and [the home
screen after `setup-offline` on both models](docs/images/nickelemu-setup-offline-clara-hd-and-forma.png).
The books in these pictures are test books made by `tools/make-book.py`.

## What works

Tested with firmware 4.38.23852 for the Kobo Clara HD and the Kobo Forma (`MODEL=forma`; see
[Models](#models)):

- **Boot.** Nickel starts and draws its out-of-box screens into a fake framebuffer. `emu.sh
  shot` saves a PNG of the screen.
- **Touch.** Taps and swipes at screen pixels reach Nickel's own touch driver.
- **Home screen.** `./emu.sh setup-offline` gets there with no network, over the fake USB
  cable. `setup-online` and `boot-online` get there over the fake Wi-Fi.
- **Books.** A KEPUB (`.kepub.epub`) opens in Nickel's renderer and its pages turn.
- **Sync.** A sync against the local stub works: device auth, initialization, profile, library
  sync, then the book downloads. The stub serves every KEPUB in a folder, so your own books
  appear in My Books.
- **Reading state.** Closing a book makes Nickel send its reading position as
  `PUT /v1/library/<id>/state`. The stub logs every request to `$EMU_STATE/requests.jsonl`.
- **Your own server.** Nickel can sync against a server you run instead of the stub, on the
  same private network.

## Requirements

- Linux on x86-64, with Docker. The user must be allowed to run `docker`; sudo is not needed.
- A static `qemu-arm` binary (`qemu-arm-static`). The `qemu-user-static` package of Debian or
  Ubuntu has one. You can also unpack it without installing:
  `apt-get download qemu-user-static && dpkg-deb -x qemu-user-static_*.deb q`, then
  `export QEMU_ARM_STATIC=$PWD/q/usr/bin/qemu-arm-static`. You do not need to register binfmt.
  The emulator copies the binary into a Docker image and calls it there.
- [zig](https://ziglang.org/download/) 0.13 or newer, to cross-compile the shim for armhf. Put
  it on `PATH`, or set `ZIG` to the binary.
- Python 3.8+ (standard library only), `openssl`, `curl`, `tar`.
- A Docker image with Node 18+ for the stub (default `node:22-alpine`; set `STUB_IMAGE`).
  Docker pulls it the first time you run `net-up`.
- About 1 GB of disk for the firmware and 1 GB of RAM for the container. The first boot takes
  a minute or more; an online boot to the home screen takes a few minutes.

`./emu.sh doctor` checks all of this and prints a fix for anything missing.

## Quick start

```sh
git clone https://github.com/shivanshuag/nickel-emu && cd nickel-emu
./emu.sh doctor

export NICKEL_ROOT=~/nickel-fw/root EMU_STATE=~/nickel-fw/state
./emu.sh up               # downloads the firmware (about 130 MB), prepares the root, builds
                          # the shim and boots Nickel: see $EMU_STATE/shots/first.png
./emu.sh setup-offline    # English, "no Wi-Fi", a local user over USB: the home screen
./emu.sh shot home        # $EMU_STATE/shots/home.png
./emu.sh stop
```

`up` downloads nothing when `NICKEL_ROOT` is already prepared, or when you give it an update
zip you have: `FIRMWARE_ZIP=~/Downloads/kobo-update-4.38.23852.zip ./emu.sh up`. For the
Forma, set `MODEL=forma` first (see [Models](#models)).

Then online, against the stub:

```sh
./emu.sh setup-online     # Nickel stopped: test CA, a made-up signed-in user, endpoint = stub
./emu.sh net-up           # private network, stub store, fake D-Bus
./emu.sh boot-online      # boots online; a sync runs by itself after boot
./emu.sh tap my-books
./emu.sh tap first-book   # opens the first book
./emu.sh tap close-tip    # closes the reading tutorial, shown the first time
./emu.sh swipe 900 800 200 800 300                # next page (Clara HD pixels)
./emu.sh tap reader-menu; ./emu.sh tap back       # reader menu, back to My Books
grep '"PUT"' "$EMU_STATE/requests.jsonl"          # the reading state
./emu.sh stop; ./emu.sh net-down; ./emu.sh clean
```

[`examples/sync-and-read.sh`](examples/sync-and-read.sh) runs those steps and checks them; it
exits non-zero on the first failure: a step that leaves the screen unchanged, or no reading
state sent after the book was opened. With a set-up root it takes about three minutes on a
4-core machine, on the Clara HD and on the Forma.

`./emu.sh` with no arguments lists every command and setting. Take a `shot` whenever you want
to see where Nickel is.

The first part by hand, if you prefer it to `up`:

```sh
scripts/fetch-firmware.sh ~/nickel-fw            # Clara HD by default; 377 for the Forma
scripts/prepare-root.py ~/nickel-fw/KoboRoot.tgz ~/nickel-fw/root
./emu.sh build
./emu.sh start
./emu.sh wait-updates 1 240
./emu.sh shot first
```

Notes:
- `prepare-root.py` downloads one small package, libpng for armhf, from archive.debian.org
  (see Legal). If you already have `libpng16-16_1.6.28-1+deb9u1_armhf.deb`, set `LIBPNG_DEB` to
  its path and nothing is downloaded.
- Docker installed as a snap cannot bind-mount paths under `/tmp` or hidden directories in
  your home. Keep the firmware root, `EMU_STATE` and `BOOKS_DIR` elsewhere.
- On a disk mounted `noexec`, run the scripts with `bash emu.sh ...` instead of `./emu.sh`.
- Nickel runs as root in the container. `stop` hands the files it wrote back to your user.
- The firmware root is your working copy. Nickel writes its database, settings and books into
  `mnt/onboard`, and `setup-online` adds the test CA under `etc/ssl/certs`. Run
  `prepare-root.py` again to start fresh.

## Named taps

`./emu.sh tap NAME` taps a named place for the current `MODEL`, and `./emu.sh taps` lists them.
`./emu.sh tap X Y` still taps any screen pixel (portrait: 1072x1448 on the Clara HD, 1440x1920
on the Forma).

| name | what | Clara HD | Forma |
| --- | --- | --- | --- |
| `english` | English, on the language picker | 165 675 | 200 895 |
| `no-wifi` | "Don't have a Wi Fi network?" | 465 960 | 520 1215 |
| `connect` | Connect, when a computer is plugged in | 483 1036 | 649 1373 |
| `got-it` | Got it on the first-start tip; also Close on "Got time to sync?" | 290 1056 | 390 1400 |
| `my-books` | My Books, in the tab bar | 400 1400 | 537 1850 |
| `first-book` | the first book in My Books | 400 370 | 537 490 |
| `reader-menu` | the middle of a page: shows the reader menu | 536 724 | 720 960 |
| `back` | the back arrow in the reader menu | 200 90 | 269 119 |
| `close-tip` | the X on the reading tutorial a first book shows | 860 222 | 1155 294 |
| `sync` | the sync icon at the top right: opens the sync panel | 895 71 | 1202 95 |
| `sync-now` | Sync now, in that panel | 648 334 | 870 443 |

## Offline setup

`./emu.sh setup-offline` takes a fresh root from the first screen to the home screen with no
network, as a user without Wi-Fi would: it taps English and "Don't have a Wi Fi network?",
plugs in the fake USB cable, adds a local user (an all-zero UserID, no account, no token) to
Nickel's database while the storage is "connected", and unplugs. It starts Nickel if it is not
running. [docs/notes.md](docs/notes.md) has the details.

## Your own books

The stub serves every `.kepub.epub` in `BOOKS_DIR` (default `$EMU_STATE/books`). It reads each
book's title, author, publisher, description and language from its OPF; a `NAME.json` next to
`NAME.kepub.epub` can override them (`{"title": "...", "author": "..."}`). Books reach Nickel
with the next sync.

```sh
./emu.sh add-book ~/books/*.kepub.epub     # copies them into BOOKS_DIR, restarts the stub
# or: export BOOKS_DIR=~/books before net-up
```

`setup-online` makes a small test book (`tools/make-book.py`) only when `BOOKS_DIR` is unset
and the folder is empty. Make more with `python3 tools/make-book.py DIR NAME "Title" "Author"`.

Offline, `./emu.sh sideload FILE.kepub.epub...` copies books onto the device the way a USB
connection does: plug in, Connect, copy, unplug. Nickel imports them when the cable is
unplugged, and they appear in My Books.

Only KEPUB works. Convert a plain `.epub` first, for example with
[kepubify](https://github.com/pgaskin/kepubify).

## Your own server

To point Nickel at a server you are building instead of the stub, run your server in a Docker
container and join it to the emulator's private network:

```sh
./emu.sh net-up
./emu.sh attach my-server                      # container my-server joins at 172.31.77.3
./emu.sh endpoint http://172.31.77.3:8080      # with Nickel stopped
./emu.sh boot-online
./emu.sh tap sync; ./emu.sh tap sync-now      # a sync by hand, any time
docker logs -f my-server
```

Or set `API_ENDPOINT=http://172.31.77.3:8080` before `setup-online`.

- The network is created with `--internal`: it has no route out of the machine, and attaching
  your container does not give Nickel one. Nickel's only route is the stub.
- `attach` connects your container to that network as well as its own. If your container's
  own network reaches the internet, your server can, but Nickel still cannot. Create your
  server's network with `docker network create --internal` if it should stay offline too.
- The stub's DNS answers every name with the stub's own address, so use your server's IP in
  the endpoint and in every URL your server hands out (download URLs, for example), not a
  name.
- Plain HTTP is simplest. For HTTPS, your server needs a certificate signed by the test CA in
  `$EMU_STATE/tls` (`scripts/make-tls.sh` shows how the stub's is made).
- Nickel keeps HTTP connections open for minutes. Set your server's keep-alive timeout to
  several minutes, or forms in Nickel's web views fail ([docs/notes.md](docs/notes.md)).
- The stub stays up as Nickel's DNS server and default route, and still logs whatever reaches
  it.

## Models

`MODEL` picks the device; it sets `PLATFORM`/`PRODUCT`, the panel, the touch ranges, the tap
mapping and the named taps (`model_defaults` in `emu.sh`). Use one firmware root and one
`EMU_STATE` per model.

| | Clara HD (`clara-hd`, default) | Forma (`forma`) |
| --- | --- | --- |
| update-check platform id | 376 | 377, or 380 for 32 GB (same file) |
| `PLATFORM` / `PRODUCT` | mx6sll-ntx / nova | mx6sll-ntx / frost |
| screen, portrait | 1072x1448 | 1440x1920 |
| rotation Nickel sets | 3 | 1 |
| touch range (device x, y) | 0..1447, 0..1080 | 0..1919, 0..1440 |
| touch mapping (screen x, y) | 1080 - device y, device x | 1440 - device y, device x |

```sh
export MODEL=forma EMU_NAME=nickel-emu-forma NICKEL_ROOT=~/nickel-fw-forma/root EMU_STATE=~/nickel-fw-forma/state
./emu.sh up
```

`EMU_NAME` keeps the Forma's containers apart from the Clara HD's. To run both online at once,
also give the second one its own `EMU_NET_PREFIX` (for example `172.31.78`). The Forma reports
platform id 380 in its requests: Nickel picks 377 or 380 itself, apparently from the size of
the onboard storage, which here is the host's disk.

The Google Drive and Dropbox entries under More appear only when `/v1/initialization` turns
them on; start the stub with `STUB_ENV="-e CLOUD_LINKS=1"` to see them. The stub serves no
link flow.

## Firmware version

Everything here is tested with firmware 4.38.23852. `scripts/fetch-firmware.sh` asks Kobo's
public update check for the newest firmware, which may be a later one. `prepare-root.py` and
`emu.sh start` warn when the root is not the tested build: its screens, and so the named taps
and `setup-offline`, may differ. To get the tested file, while Kobo still hosts it:

```sh
FIRMWARE_URL=https://ereaderfiles.kobo.com/firmwares/kobo7/Oct2026/kobo-update-4.38.23852.zip \
  scripts/fetch-firmware.sh ~/nickel-fw
```

The zip's SHA-256 is `db8915cd12871bc10dd01097c634a6109f0bda611540d189f77f371a44a5564c`, and the
`KoboRoot.tgz` inside it is `a6d0d03e99cf7a24a8f7e42ccd39d1efe6ef10db8149b225523f1308c515dd6b`.
The Clara HD and the Forma use the same file. `$NICKEL_ROOT/.nickel-emu-firmware` records which
one a root was prepared from.

## How it works

- **qemu-arm user mode, in a container.** Nickel's ARM binaries run on the host kernel
  through qemu-arm. The container image holds only `qemu-arm-static`. The firmware's own
  directories are bind-mounted as `/`, so Nickel sees its own libraries and nothing from the
  host. Plain `qemu-arm -L root` outside a container is unsafe: without binfmt, Nickel's
  `system()` calls would run the host's `/bin/sh`.
- **Shim (`shim/kfb.c`).** A small LD_PRELOAD library, freestanding, for the firmware's glibc
  2.11. It answers framebuffer ioctls for `/dev/fb0`, which is a plain file the host reads for
  screenshots. It answers evdev ioctls for `/dev/input/event1`, which is a FIFO that `tools/tap.py`
  writes touch events into.
- **Fake D-Bus (`tools/fakebus.py`).** It is the system bus, and it plays the dhcpcd D-Bus
  service Nickel uses for Wi-Fi. It offers one open network that is already joined.
- **Stub store (`tools/stub.mjs`).** It serves HTTP, HTTPS (with a locally generated test CA)
  and DNS on an `--internal` Docker network. DNS answers every name with the stub itself, so
  every request Nickel makes lands there. `setup-online` points Nickel's `api_endpoint` at the
  stub.

Details, the request sequence and the problems met along the way: [docs/notes.md](docs/notes.md).

## Known gaps

- **Sync token.** Nickel never sends the sync token back (`x-kobo-synctoken`), so every sync is
  a full one. Why is not known yet.
- **Tested hardware.** Only firmware 4.38.23852 on the Clara HD and the Forma has been tested.
- **Not exercised yet.** Plain EPUBs (Adobe's importer) do not import; use KEPUB. Covers,
  annotations, deletions, collections and reading states sent from the server are not tested.
- **Speed.** Everything runs under qemu-user, so it is slow: minutes to boot online, seconds
  for a sync.
- **Sync after boot.** Nickel skips its sync after boot when it synced a few minutes before.
  Tap `sync`, then `sync-now`, to force one.
- **Sideloaded books** (`sideload`) show up in My Books but send no reading state to the server.
- **Reading tutorial.** The first book opened on a device shows a tutorial over the page; `tap
  close-tip` closes it.
- **No real-time clock.** There is no `/dev/rtc0`, so Nickel logs a warning once a second.
- **Helper programs.** Nickel's calls to other programs (`ifconfig`, `killall` and others) fail
  in the container with "After execve: Permission denied". That is expected and harmless.

## Contributing

Issues and pull requests are welcome.

- **Never attach or commit the firmware or anything taken from it**: no update zips, no
  `KoboRoot.tgz`, no files from a prepared root, no `KoboReader.sqlite`, no strings dumps,
  disassembly or extracted images. Describe what you saw in words, with your own logs and short
  excerpts of Nickel's log where they help. `.gitignore` keeps the usual files out; check `git
  status` before you commit.
- Keep the emulator offline. Changes that reach Kobo's services, or that need a real account,
  cannot be accepted.
- Run `scripts/check.sh` before you send a change. It checks the shell, Python and Node files,
  and builds the shim if zig is installed.
- In a bug report, give the model, the firmware version, your host OS and the output of
  `./emu.sh doctor`; the issue template asks for them.
- Contributions are under the MIT License, like the rest of the code.

## Safety

The emulator is built to stay off the internet. This is by design.

- The online setup uses a Docker network created with `--internal`, so it has no route out of
  the machine. The stub's DNS answers every name with the stub itself.
- Nothing in this project talks to real Kobo servers, and it uses no real account. The
  signed-in user is made up and exists only in the stub (`tools/sign-in.py`). Never put a real
  account's tokens into the emulator.
- The TLS CA is generated on your machine (`scripts/make-tls.sh`). It is installed only in your
  copy of the firmware root, never on the host. Keep its keys out of version control
  (`.gitignore` does this).
- The only request to Kobo is `scripts/fetch-firmware.sh`, which `up` runs when it has no
  firmware. It asks Kobo's public update-check URL for the firmware download link, then
  downloads the file, as a device update or a manual download would. The emulator itself never
  makes it.
- If you point `api_endpoint` or the network at anything else, that is your own choice and your
  own responsibility. Do not use this to reach Kobo's services.

## Legal

- **Firmware.** The firmware is Kobo's copyrighted software. It is **not included** in this
  repository, and nothing extracted from it is either. Each user downloads it from Kobo with
  `scripts/fetch-firmware.sh`. Kobo's terms apply to it. The firmware also contains open-source
  components under their own licences; Kobo publishes their sources at
  https://github.com/kobolabs/Kobo-Reader.
- **libpng.** `scripts/prepare-root.py` downloads libpng 1.6 for armhf from the Debian archive,
  because the update image lacks it. libpng is under its own licence and is not included here.
- **Affiliation.** This project is not affiliated with, endorsed by or sponsored by Rakuten
  Kobo Inc. "Kobo", "Kobo Clara" and related names are trademarks of Rakuten Kobo Inc. Other
  trademarks belong to their owners. They are used here only to say what this software works
  with.
- **Purpose.** This is an interoperability and testing tool. It contains no Kobo code. It
  describes facts about how the firmware behaves, learned by running it. It does not bypass any
  copy protection, and it does not reach Kobo's services.
- **Licence.** The code in this repository is under the MIT License (see `LICENSE`). The
  licence covers this project's code only, not the firmware or anything in it.

NickelEmu was built while working on [Vermicell](https://vermicell.com), which sends books, PDFs and articles to e-readers.
