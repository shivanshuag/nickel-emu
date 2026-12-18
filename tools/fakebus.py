#!/usr/bin/env python3
"""A fake D-Bus system bus with a fake dhcpcd-dbus service on it.

Nickel brings Wi-Fi up through dhcpcd-dbus (name.marples.roy.dhcpcd on the system bus), which
on the device talks to wpa_supplicant and dhcpcd. Neither can run here (no Wi-Fi hardware), so
this script is the bus and the service: Nickel connects to the unix socket named in
DBUS_SYSTEM_BUS_ADDRESS, sees one open network ("NickelEmu"), joins it, and gets a DHCP lease.
The real network is the container's eth0 on an internal Docker network; this only tells
Nickel that it is up.

Written from the interface Nickel and dhcpcd-dbus declare (method and signal names, argument
types) and the D-Bus specification. Stdlib only.

SPDX-License-Identifier: MIT

usage: python3 fakebus.py SOCKET_PATH LOG_PATH [IP GATEWAY DNS]
Env: FAKEBUS_SYSLOG=PATH also binds a datagram socket there (mount it on /dev/log) and writes
     what arrives to PATH.log.
"""
import json
import os
import selectors
import socket
import struct
import sys
import time

SOCK = sys.argv[1]
LOG = open(sys.argv[2], "a", buffering=1)
IP = sys.argv[3] if len(sys.argv) > 3 else "172.31.77.10"
GW = sys.argv[4] if len(sys.argv) > 4 else "172.31.77.2"
DNS = sys.argv[5] if len(sys.argv) > 5 else "172.31.77.2"
SSID = "NickelEmu"
BSSID = "02:00:00:00:00:01"
IFACE = "eth0"
SVC = "name.marples.roy.dhcpcd"
SVC_PATH = "/name/marples/roy/dhcpcd"
SVC_OWNER = ":1.0"


def log(*a):
    LOG.write(time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a) + "\n")


# ---- marshalling -------------------------------------------------------------------------

ALIGN = {"y": 1, "b": 4, "n": 2, "q": 2, "i": 4, "u": 4, "x": 8, "t": 8, "d": 8, "h": 4,
         "s": 4, "o": 4, "g": 1, "v": 1, "a": 4, "(": 8, "{": 8}
FMT = {"n": "<h", "q": "<H", "i": "<i", "u": "<I", "x": "<q", "t": "<Q", "d": "<d", "h": "<I"}


def split_sig(sig):
    """'a{sv}as(ii)' -> ['a{sv}', 'as', '(ii)']"""
    out, i = [], 0
    while i < len(sig):
        j = complete(sig, i)
        out.append(sig[i:j])
        i = j
    return out


def complete(sig, i):
    c = sig[i]
    if c == "a":
        return complete(sig, i + 1)
    if c in "({":
        close = ")" if c == "(" else "}"
        depth, j = 0, i
        while True:
            if sig[j] == c:
                depth += 1
            elif sig[j] == close:
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
    return i + 1


class W:
    def __init__(self, base=0):
        self.b = bytearray()
        self.base = base

    def pad(self, n):
        while (len(self.b) + self.base) % n:
            self.b.append(0)

    def put(self, sig, v):
        c = sig[0]
        if c == "y":
            self.b.append(v & 0xFF)
        elif c == "b":
            self.pad(4)
            self.b += struct.pack("<I", 1 if v else 0)
        elif c in FMT:
            self.pad(ALIGN[c])
            self.b += struct.pack(FMT[c], v)
        elif c in "so":
            e = v.encode()
            self.pad(4)
            self.b += struct.pack("<I", len(e)) + e + b"\0"
        elif c == "g":
            e = v.encode()
            self.b += bytes([len(e)]) + e + b"\0"
        elif c == "v":
            vs, vv = v
            self.put("g", vs)
            self.put(vs, vv)
        elif c == "a":
            self.pad(4)
            at = len(self.b)
            self.b += b"\0\0\0\0"
            el = sig[1:]
            self.pad(ALIGN[el[0]])
            start = len(self.b)
            if el[0] == "{":
                ks, vs = split_sig(el[1:-1])
                for k, val in v.items():
                    self.pad(8)
                    self.put(ks, k)
                    self.put(vs, val)
            else:
                for item in v:
                    self.put(el, item)
            self.b[at:at + 4] = struct.pack("<I", len(self.b) - start)
        elif c == "(":
            self.pad(8)
            for s, item in zip(split_sig(sig[1:-1]), v):
                self.put(s, item)
        else:
            raise ValueError("cannot marshal " + sig)

    def put_all(self, sig, vals):
        for s, v in zip(split_sig(sig), vals):
            self.put(s, v)
        return self


class R:
    def __init__(self, buf, pos=0, base=0):
        self.b = buf
        self.p = pos
        self.base = base

    def pad(self, n):
        while (self.p - self.base) % n:
            self.p += 1

    def get(self, sig):
        c = sig[0]
        if c == "y":
            self.p += 1
            return self.b[self.p - 1]
        if c == "b":
            self.pad(4)
            self.p += 4
            return struct.unpack_from("<I", self.b, self.p - 4)[0] != 0
        if c in FMT:
            self.pad(ALIGN[c])
            n = struct.calcsize(FMT[c])
            self.p += n
            return struct.unpack_from(FMT[c], self.b, self.p - n)[0]
        if c in "so":
            self.pad(4)
            n = struct.unpack_from("<I", self.b, self.p)[0]
            s = self.b[self.p + 4:self.p + 4 + n].decode("utf-8", "replace")
            self.p += 5 + n
            return s
        if c == "g":
            n = self.b[self.p]
            s = self.b[self.p + 1:self.p + 1 + n].decode()
            self.p += 2 + n
            return s
        if c == "v":
            vs = self.get("g")
            return (vs, self.get(vs))
        if c == "a":
            self.pad(4)
            n = struct.unpack_from("<I", self.b, self.p)[0]
            self.p += 4
            el = sig[1:]
            self.pad(ALIGN[el[0]])
            end = self.p + n
            if el[0] == "{":
                ks, vs = split_sig(el[1:-1])
                d = {}
                while self.p < end:
                    self.pad(8)
                    k = self.get(ks)
                    d[k] = self.get(vs)
                return d
            out = []
            while self.p < end:
                out.append(self.get(el))
            return out
        if c == "(":
            self.pad(8)
            return tuple(self.get(s) for s in split_sig(sig[1:-1]))
        raise ValueError("cannot unmarshal " + sig)


METHOD_CALL, METHOD_RETURN, ERROR, SIGNAL = 1, 2, 3, 4
F_PATH, F_IFACE, F_MEMBER, F_ERROR, F_REPLY, F_DEST, F_SENDER, F_SIG = 1, 2, 3, 4, 5, 6, 7, 8
FSIG = {F_PATH: "o", F_IFACE: "s", F_MEMBER: "s", F_ERROR: "s", F_REPLY: "u", F_DEST: "s",
        F_SENDER: "s", F_SIG: "g", 9: "u"}


def build(mtype, serial, fields, sig="", args=(), flags=0, raw_body=None):
    body = raw_body if raw_body is not None else bytes(W().put_all(sig, args).b)
    if sig:
        fields = dict(fields)
        fields[F_SIG] = sig
    w = W()
    w.b += struct.pack("<cBBBII", b"l", mtype, flags, 1, len(body), serial)
    w.put("a(yv)", [(k, (FSIG[k], v)) for k, v in fields.items()])
    w.pad(8)
    return bytes(w.b) + body


def parse(buf):
    """-> (message dict, bytes used) or (None, 0) when incomplete"""
    if len(buf) < 16:
        return None, 0
    if buf[0:1] != b"l":
        raise ValueError("big-endian message")
    _, mtype, flags, _, blen, serial, flen = struct.unpack_from("<cBBBIII", buf, 0)
    hend = 16 + flen
    hend += (-hend) % 8
    total = hend + blen
    if len(buf) < total:
        return None, 0
    r = R(buf, 12)
    fields = {k: v[1] for k, v in r.get("a(yv)")}
    sig = fields.get(F_SIG, "")
    args = []
    if sig:
        rb = R(buf[hend:total])
        try:
            args = [rb.get(s) for s in split_sig(sig)]
        except Exception as e:  # keep going; log what we could not read
            args = ["<unparsed %s: %s>" % (sig, e)]
    m = dict(type=mtype, flags=flags, serial=serial, fields=fields, sig=sig, args=args,
             body=bytes(buf[hend:total]))
    return m, total


# ---- the bus -----------------------------------------------------------------------------

class Client:
    def __init__(self, sock, name):
        self.s = sock
        self.name = name
        self.buf = bytearray()
        self.authed = False
        self.out = bytearray()


clients = {}      # fd -> Client
names = {}        # well-known name -> unique name
serial = [100]
timers = []       # (when, fn)
sel = selectors.DefaultSelector()


def next_serial():
    serial[0] += 1
    return serial[0]


def send(c, data):
    try:
        c.s.sendall(data)
    except OSError as e:
        log("send failed", c.name, e)


def by_name(n):
    n = names.get(n, n)
    for c in clients.values():
        if c.name == n:
            return c
    return None


def reply(c, m, sig="", args=()):
    if m["flags"] & 1:
        return
    f = {F_REPLY: m["serial"], F_DEST: c.name, F_SENDER: m["fields"].get(F_DEST, "org.freedesktop.DBus")}
    send(c, build(METHOD_RETURN, next_serial(), f, sig, args))


def error(c, m, name, text):
    log("  -> error", name, text)
    if m["flags"] & 1:
        return
    f = {F_REPLY: m["serial"], F_DEST: c.name, F_ERROR: name,
         F_SENDER: m["fields"].get(F_DEST, "org.freedesktop.DBus")}
    send(c, build(ERROR, next_serial(), f, "s", [text]))


def signal(member, sig, args, iface=SVC, path=SVC_PATH, sender=SVC_OWNER, dest=None):
    log("signal", member, json.dumps(args, default=str)[:400])
    f = {F_PATH: path, F_IFACE: iface, F_MEMBER: member, F_SENDER: sender}
    for c in list(clients.values()):
        if c.authed and (dest is None or c.name == dest):
            ff = dict(f)
            n = next_serial()
            log("  signal serial", n, "->", c.name)
            send(c, build(SIGNAL, n, ff, sig, args, flags=1))   # NO_REPLY_EXPECTED, as libdbus sets it


def later(secs, fn):
    timers.append((time.time() + secs, fn))


def bus_method(c, m):
    mem = m["fields"].get(F_MEMBER)
    a = m["args"]
    if mem == "Hello":
        reply(c, m, "s", [c.name])
        signal("NameAcquired", "s", [c.name], iface="org.freedesktop.DBus",
               path="/org/freedesktop/DBus", sender="org.freedesktop.DBus", dest=c.name)
    elif mem in ("AddMatch", "RemoveMatch"):
        reply(c, m)
    elif mem == "GetNameOwner":
        if a[0] == SVC:
            reply(c, m, "s", [SVC_OWNER])
        elif a[0] in names or by_name(a[0]):
            reply(c, m, "s", [names.get(a[0], a[0])])
        else:
            error(c, m, "org.freedesktop.DBus.Error.NameHasNoOwner", "no owner for " + a[0])
    elif mem == "NameHasOwner":
        reply(c, m, "b", [a[0] == SVC or a[0] in names or by_name(a[0]) is not None])
    elif mem == "ListNames":
        reply(c, m, "as", [["org.freedesktop.DBus", SVC] + list(names) +
                           [x.name for x in clients.values()]])
    elif mem == "ListActivatableNames":
        reply(c, m, "as", [["org.freedesktop.DBus", SVC]])
    elif mem == "StartServiceByName":
        if a[0] == SVC:
            reply(c, m, "u", [2])
        else:
            error(c, m, "org.freedesktop.DBus.Error.ServiceUnknown", "no service " + a[0])
    elif mem == "RequestName":
        names[a[0]] = c.name
        reply(c, m, "u", [1])
    elif mem == "ReleaseName":
        names.pop(a[0], None)
        reply(c, m, "u", [1])
    elif mem in ("GetConnectionUnixUser", "GetConnectionUnixProcessID"):
        reply(c, m, "u", [0])
    elif mem == "GetId":
        reply(c, m, "s", ["0123456789abcdef0123456789abcdef"])
    else:
        error(c, m, "org.freedesktop.DBus.Error.UnknownMethod", "fake bus: no " + str(mem))


# ---- fake dhcpcd-dbus --------------------------------------------------------------------

# one saved network, as if wpa_supplicant.conf already held it, so Nickel joins it by itself
st = dict(status="disconnected", networks={0: {"ssid": '"%s"' % SSID, "key_mgmt": "NONE"}},
          next_id=1, reason="", up=False)


def ip_u32(ip):
    return struct.unpack("<I", socket.inet_aton(ip))[0]


def iface_map():
    d = {"Interface": ("s", IFACE), "Flags": ("u", 0x1043), "Wireless": ("b", True),
         "Metric": ("u", 0)}
    if st["reason"]:
        d["Reason"] = ("s", st["reason"])
    if st["status"] == "connected":
        d["SSID"] = ("s", SSID)
    if st["reason"] in ("BOUND", "REBOOT", "RENEW"):
        d.update({"IPAddress": ("u", ip_u32(IP)), "SubnetMask": ("u", ip_u32("255.255.255.0")),
                  "SubnetCIDR": ("y", 24), "Routers": ("au", [ip_u32(GW)]),
                  "DomainNameServers": ("au", [ip_u32(DNS)]),
                  "BroadcastAddress": ("u", ip_u32(IP.rsplit(".", 1)[0] + ".255"))})
    return d


def wpa_status():
    if st["status"] == "connected":
        return {IFACE: {"wpa_state": "COMPLETED", "ssid": SSID, "bssid": BSSID, "id": str(st.get("current", 0)),
                        "key_mgmt": "NONE", "ip_address": IP}}
    return {IFACE: {"wpa_state": "DISCONNECTED" if st["up"] else "INACTIVE"}}


def event(reason):
    st["reason"] = reason
    signal("Event", "a{sv}", [iface_map()])


def connect_sequence():
    def assoc():
        st["status"] = "connected"
        st["joining"] = False
        signal("WpaStatus", "a{sa{ss}}", [wpa_status()])
        event("CARRIER")
        signal("StatusChanged", "s", ["connected"])

    def bound():
        event("BOUND")
        strength()

    def strength():
        signal("WpaStatus", "a{sa{ss}}", [wpa_status()])
        signal("SignalStrength", "a{sa{ss}}", [{IFACE: {"qual": "70", "snr": "40", "level": "-40",
                                                        "noise": "-90"}}])
    later(0.5, assoc)
    later(1.5, bound)
    later(4.0, strength)


def scan_result():
    # dhcpcd-dbus declares a(a{sv}), but Nickel's proxy expects QList<QVariantMap> (aa{sv})
    return [{"BSSID": ("s", BSSID), "Frequency": ("i", 2437), "Level": ("i", -40),
             "Noise": ("i", -90), "Quality": ("i", 70), "Flags": ("s", "[ESS]"),
             "SSID": ("s", SSID)}]


def svc_method(c, m):
    mem = m["fields"].get(F_MEMBER)
    iface = m["fields"].get(F_IFACE)
    a = m["args"]
    if iface == "org.freedesktop.DBus.Introspectable":
        return reply(c, m, "s", ['<node name="%s"></node>' % SVC_PATH])
    if iface == "org.freedesktop.DBus.Peer":
        return reply(c, m) if mem == "Ping" else error(c, m, "org.freedesktop.DBus.Error.UnknownMethod", mem)
    if mem == "GetVersion":
        reply(c, m, "s", ["0.6.0"])
    elif mem == "GetDhcpcdVersion":
        reply(c, m, "s", ["6.0.0"])
    elif mem == "GetStatus":
        reply(c, m, "s", [st["status"]])
    elif mem == "ListInterfaces":
        reply(c, m, "as", [[IFACE]])
    elif mem == "GetInterfaces":
        reply(c, m, "a{sa{sv}}", [{IFACE: iface_map()}])
    elif mem == "Scan":
        st["up"] = True
        reply(c, m)
        later(1.0, lambda: signal("ScanResults", "s", [IFACE]))
        # wpa_supplicant joins a saved network it sees in a scan by itself
        if st["networks"] and st["status"] != "connected" and not st.get("joining"):
            st["joining"] = True
            later(1.2, connect_sequence)
    elif mem == "ScanResults":
        reply(c, m, "aa{sv}", [scan_result()])
    elif mem == "ListNetworks":
        # the XML says aa(isss), but Nickel's DhcpcdNetworkList is a(isss): with aa(isss) its
        # list of known networks stays empty and it never counts itself connected
        rows = [(i, n.get("ssid", "").strip('"'), "any",
                 "[CURRENT]" if st["status"] == "connected" and i == st.get("current", 0) else "")
                for i, n in st["networks"].items()]
        reply(c, m, os.environ.get("FAKEBUS_LN_SIG", "a(isss)"),
              [rows if os.environ.get("FAKEBUS_LN_SIG", "a(isss)") == "a(isss)" else [[r] for r in rows]])
    elif mem == "AddNetwork":
        i = st["next_id"]
        st["next_id"] += 1
        st["networks"][i] = {}
        reply(c, m, "i", [i])
    elif mem == "SetNetwork":
        st["networks"].setdefault(a[1], {})[a[2]] = a[3]
        reply(c, m)
    elif mem == "GetNetwork":
        v = st["networks"].get(a[1], {}).get(a[2])
        if v is None:
            error(c, m, "name.marples.roy.dhcpcd.WPASupplicantError", "Failed to get network parameter")
        else:
            reply(c, m, "s", [v])
    elif mem in ("EnableNetwork", "SelectNetwork", "EnableAllNetworks", "Reassociate", "Reconfigure"):
        reply(c, m)
        if mem == "SelectNetwork":
            st["current"] = a[1]
        if st["networks"] and st["status"] != "connected":
            connect_sequence()
    elif mem == "RemoveNetwork":
        st["networks"].pop(a[1], None)
        reply(c, m)
    elif mem in ("DisableNetwork", "Disconnect", "Release", "Stop", "Terminate"):
        st["status"] = "disconnected"
        st["reason"] = ""
        reply(c, m)
    elif mem in ("SaveConfig", "Rebind", "SetConfig", "WpsPbc"):
        reply(c, m)
    elif mem == "GetConfigBlocks":
        reply(c, m, "as", [[]])
    elif mem == "GetConfig":
        reply(c, m, "aa(ss)", [[]])
    else:
        error(c, m, "org.freedesktop.DBus.Error.UnknownMethod", "fake dhcpcd: no " + str(mem))


# ---- main loop ---------------------------------------------------------------------------

def handle(c, m):
    f = m["fields"]
    dest = f.get(F_DEST)
    log("%s %s %s %s.%s %s %s" % (c.name, {1: "call", 2: "return", 3: "error", 4: "signal"}.get(m["type"]),
                                  dest, f.get(F_IFACE), f.get(F_MEMBER), f.get(F_PATH),
                                  json.dumps(m["args"], default=str)[:400]) +
        (" reply_to=%s" % f.get(F_REPLY) if m["type"] in (2, 3) else "") + (" serial=%s" % m["serial"]))
    if m["type"] != METHOD_CALL:
        target = by_name(dest) if dest else None
        if target and target is not c:
            ff = dict(f)
            ff[F_SENDER] = c.name
            send(target, build(m["type"], m["serial"], ff, "", (), m["flags"], m["body"]) if not m["sig"]
                 else build(m["type"], m["serial"], {**ff}, m["sig"], (), m["flags"], m["body"]))
        return
    if dest == "org.freedesktop.DBus":
        return bus_method(c, m)
    if dest in (SVC, SVC_OWNER):
        return svc_method(c, m)
    target = by_name(dest) if dest else None
    if target:
        ff = dict(f)
        ff[F_SENDER] = c.name
        send(target, build(METHOD_CALL, m["serial"], ff, m["sig"], (), m["flags"], m["body"]))
        return
    error(c, m, "org.freedesktop.DBus.Error.ServiceUnknown", "fake bus: no service %s" % dest)


def on_auth(c):
    while b"\r\n" in c.buf:
        line, _, rest = bytes(c.buf).partition(b"\r\n")
        c.buf = bytearray(rest)
        line = line.lstrip(b"\0").decode(errors="replace")
        log(c.name, "auth <", line)
        if line.startswith("AUTH EXTERNAL"):
            send(c, b"OK 0123456789abcdef0123456789abcdef\r\n")
        elif line.startswith("AUTH"):
            send(c, b"REJECTED EXTERNAL\r\n")
        elif line.startswith("NEGOTIATE_UNIX_FD"):
            send(c, b"ERROR\r\n")
        elif line.startswith("BEGIN"):
            c.authed = True
            return
        else:
            send(c, b"ERROR\r\n")


def on_read(sock):
    c = clients[sock.fileno()]
    try:
        data = sock.recv(65536)
    except OSError:
        data = b""
    if not data:
        log(c.name, "disconnected")
        sel.unregister(sock)
        del clients[sock.fileno()]
        sock.close()
        if not clients:   # Nickel went away: the next one starts with Wi-Fi down
            st.update(status="disconnected", reason="", up=False)
        return
    c.buf += data
    if not c.authed:
        on_auth(c)
    while c.authed:
        m, used = parse(c.buf)
        if not m:
            break
        del c.buf[:used]
        try:
            handle(c, m)
        except Exception as e:
            log("handler error", repr(e))


n_clients = [0]


def on_accept(lsock):
    s, _ = lsock.accept()
    n_clients[0] += 1
    c = Client(s, ":1.%d" % n_clients[0])
    clients[s.fileno()] = c
    sel.register(s, selectors.EVENT_READ, on_read)
    log(c.name, "connected")


def main():
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    ls = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    ls.bind(SOCK)
    os.chmod(SOCK, 0o777)
    ls.listen(8)
    sel.register(ls, selectors.EVENT_READ, on_accept)
    log("listening on", SOCK, "pid", os.getpid())
    # also catch Nickel's syslog() lines: a datagram socket bind-mounted on /dev/log
    devlog = os.environ.get("FAKEBUS_SYSLOG")
    if devlog:
        if os.path.exists(devlog):
            os.unlink(devlog)
        ds = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        ds.bind(devlog)
        os.chmod(devlog, 0o777)
        out = open(devlog + ".log", "a", buffering=1)

        def on_syslog(s):
            out.write(time.strftime("%H:%M:%S ") + s.recv(65536).decode("utf-8", "replace").rstrip("\n\0") + "\n")
        sel.register(ds, selectors.EVENT_READ, on_syslog)
    while True:
        timeout = None
        if timers:
            timeout = max(0, min(t for t, _ in timers) - time.time())
        for key, _ in sel.select(timeout):
            key.data(key.fileobj)
        now = time.time()
        due = [t for t in timers if t[0] <= now]
        for t in due:
            timers.remove(t)
            try:
                t[1]()
            except Exception as e:
                log("timer error", repr(e))


if __name__ == "__main__":
    main()
