"""Write evdev input_event records (32-bit ARM layout) into the emulator's touch FIFO.

SPDX-License-Identifier: MIT


usage: tap.py tap X Y
       tap.py swipe X1 Y1 X2 Y2 [MS]
       tap.py raw DX DY            (device coordinates, no mapping)
X, Y are screen pixels on the portrait screen (1072x1448 Clara HD, 1440x1920 Forma; emu.sh
sets TAP_MAP and TAP_SCREEN from MODEL). TAP_MAP picks how screen pixels become device
coordinates (the inverse of the plugin's mapper): swap, none, mirrory,
mirrorx (default; Clara HD and Forma, inverse of out.x = M - dy, out.y = dx, where M is
TAP_MIRROR: 1080 on the Clara HD, 1440 on the Forma; emu.sh sets it from MODEL).
TAP_SCREEN (WxH) refuses taps outside the screen. TAP_FIFO is the FIFO path (default: $EMU_STATE/touch, else state/touch in the repository).
"""
import os
import struct
import sys
import time

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIFO = os.environ.get("TAP_FIFO") or os.path.join(os.environ.get("EMU_STATE") or os.path.join(_REPO, "state"), "touch")
MAP = os.environ.get("TAP_MAP", "mirrorx")
MIRROR = int(os.environ.get("TAP_MIRROR", "1080"))  # the mirror-x mapper's constant
SCREEN = os.environ.get("TAP_SCREEN", "")  # WxH: taps outside it are refused, not sent

EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT = 0
BTN_TOUCH = 0x14A
ABS_X, ABS_Y, ABS_PRESSURE = 0x00, 0x01, 0x18
ABS_MT_SLOT, ABS_MT_TOUCH_MAJOR = 0x2F, 0x30
ABS_MT_POSITION_X, ABS_MT_POSITION_Y = 0x35, 0x36
ABS_MT_TRACKING_ID, ABS_MT_PRESSURE = 0x39, 0x3A

_track = int(time.time()) % 30000


def to_device(x, y):
    """Screen pixel -> device coordinate, inverting the plugin's mapper."""
    if SCREEN:
        w, h = map(int, SCREEN.split("x"))
        if not (0 <= x < w and 0 <= y < h):
            raise SystemExit(f"{x},{y} is outside the {SCREEN} screen")
    if MAP == "none":
        return x, y
    if MAP == "swap":  # mapper: (dx, dy) -> (dy, dx)
        return y, x
    if MAP == "mirrorx":  # mapper: out.x = MIRROR - dy, out.y = dx
        return y, MIRROR - x
    if MAP == "mirrory":  # mapper: out = (dy, 1440 - dx)
        return 1440 - y, x
    raise SystemExit("unknown TAP_MAP " + MAP)


def ev(t, c, v):
    now = time.time()
    return struct.pack("<iiHHi", int(now), int((now % 1) * 1e6), t, c, v)


def frame(dx, dy, down, first):
    out = []
    if first:
        out += [ev(EV_ABS, ABS_MT_SLOT, 0), ev(EV_ABS, ABS_MT_TRACKING_ID, _track)]
    out += [
        ev(EV_ABS, ABS_MT_POSITION_X, dx),
        ev(EV_ABS, ABS_MT_POSITION_Y, dy),
        ev(EV_ABS, ABS_MT_PRESSURE, 100),
        ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 10),
        ev(EV_ABS, ABS_X, dx),
        ev(EV_ABS, ABS_Y, dy),
        ev(EV_ABS, ABS_PRESSURE, 100),
    ]
    if first:
        out.append(ev(EV_KEY, BTN_TOUCH, 1))
    out.append(ev(EV_SYN, SYN_REPORT, 0))
    return b"".join(out)


def release():
    return b"".join([
        ev(EV_ABS, ABS_MT_SLOT, 0),
        ev(EV_ABS, ABS_MT_TRACKING_ID, -1),
        ev(EV_ABS, ABS_PRESSURE, 0),
        ev(EV_KEY, BTN_TOUCH, 0),
        ev(EV_SYN, SYN_REPORT, 0),
    ])


def send(f, data):
    os.write(f, data)


def main(argv):
    if len(argv) < 2:
        raise SystemExit(__doc__)
    f = os.open(FIFO, os.O_WRONLY | os.O_NONBLOCK)
    cmd = argv[1]
    if cmd in ("tap", "raw"):
        x, y = int(argv[2]), int(argv[3])
        dx, dy = (x, y) if cmd == "raw" else to_device(x, y)
        send(f, frame(dx, dy, True, True))
        time.sleep(0.12)
        send(f, release())
    elif cmd == "swipe":
        x1, y1, x2, y2 = map(int, argv[2:6])
        ms = int(argv[6]) if len(argv) > 6 else 400
        steps = max(4, ms // 25)
        for i in range(steps + 1):
            x = x1 + (x2 - x1) * i // steps
            y = y1 + (y2 - y1) * i // steps
            send(f, frame(*to_device(x, y), True, i == 0))
            time.sleep(ms / 1000 / steps)
        send(f, release())
    else:
        raise SystemExit(__doc__)
    os.close(f)


if __name__ == "__main__":
    main(sys.argv)
