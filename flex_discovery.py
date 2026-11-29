#!/usr/bin/env python3
"""
flex_discovery.py  -  FlexRadio discovery over a layer-3 VPN
=============================================================

Broadcasts FlexRadio discovery packets (VITA-49, UDP 4992) on the local
network so SmartSDR can find a radio that is only reachable through a
routed (layer-3) VPN, where the radio's own broadcasts never arrive.

How it works (default mode):
  * Connects ONCE to the radio's TCP API (port 4992), reads model, serial
    number, firmware version, nickname and callsign, then disconnects.
    If the radio is unreachable, it retries with increasing delay until
    the data has been received.
  * After that it broadcasts the discovery packet every second from memory,
    without opening any further connections to the radio.

With --watch, a single connection is kept open instead and broadcasting
pauses while a SmartSDR (GUI) client is connected to the radio.

Settings are read from flex_discovery.ini in the same folder as the script
(or the .exe). If the file is missing, the radio's IP and port are asked for
on the console at first start and the file is created.

Usage:
  python3 flex_discovery.py             run (fetch data once, then broadcast)
  python3 flex_discovery.py --dry-run   fetch data, show packet, send nothing
  python3 flex_discovery.py --watch     keep connection, pause while SmartSDR is connected
  python3 flex_discovery.py --listen    show received discovery packets (test)
  python3 flex_discovery.py -v          verbose output

Python standard library only, Python >= 3.7.
"""

import argparse
import configparser
import logging
import os
import re
import socket
import struct
import sys
import threading
import time

# =====================================================================
#  DEFAULTS
#  The actual settings live in flex_discovery.ini next to the script/.exe.
# =====================================================================
CONFIG_NAME = "flex_discovery.ini"

CONFIG_TEMPLATE = """\
; Settings for flex_discovery
; Lines starting with ; are comments. Restart the program after changes.

[radio]
; IP address at which the radio is reachable (through the VPN)
radio_ip = {radio_ip}
radio_port = {radio_port}

[broadcast]
; 255.255.255.255 or the broadcast address of the local network, e.g. 10.10.10.255
broadcast_address = 255.255.255.255
discovery_port = 4992
; send interval in seconds
broadcast_interval = 1.0
; Linux only: force a network interface, e.g. eth0 (needs root). Empty = automatic
bind_interface =

[discovery]
; MAC address of the radio, format 00-1C-2D-xx-xx-xx (optional)
radio_license_id =
; empty = automatic: "v" + major firmware version (v3, v4)
max_licensed_version =

[manual]
; Only if querying the radio does not work: set no_api = true and
; fill in all five values below
no_api = false
model =
serial =
version =
nickname =
callsign =
"""

SETTINGS = {
    "radio_ip": "192.168.0.118",
    "radio_port": 4992,
    "broadcast_address": "255.255.255.255",
    "discovery_port": 4992,
    "broadcast_interval": 1.0,
    "bind_interface": "",
    "reconnect_min": 10,          # seconds until first retry
    "reconnect_max": 300,         # maximum delay between retries
    "radio_license_id": "",
    "max_licensed_version": "",
    "discovery_protocol_version": "3.0.0.2",
    "licensed_clients": 2,
    "available_clients": 2,
    "max_panadapters": 4,
    "max_slices": 4,
    "min_software_version": "3.0.0.0",
    "no_api": False,
    "model": "", "serial": "", "version": "", "nickname": "", "callsign": "",
}
# =====================================================================

LOG = logging.getLogger("flexdiscovery")
FIELDS = ("model", "serial", "version", "nickname", "callsign")
FROZEN = getattr(sys, "frozen", False)   # True when running as .exe

# ---------------------------------------------------------------- VITA-49
# ExtDataWithStreamId | ClassIdPresent | TSI=Other | TSF=SampleCount
VITA_HEADER = (0x3 << 28) | (0x1 << 27) | (0x3 << 22) | (0x1 << 20)
DISCOVERY_STREAM_ID = 0x00000800
FLEX_OUI = 0x00001C2D
DISCOVERY_CLASS = 0x534CFFFF


def build_packet(payload: str, count: int) -> bytes:
    data = payload.encode("ascii", "replace")
    data += b"\x00" * (4 - (len(data) % 4))      # pad to 32-bit boundary
    words = 7 + len(data) // 4                   # 28-byte header = 7 words
    header = VITA_HEADER | ((count & 0xF) << 16) | (words & 0xFFFF)
    return struct.pack(">IIIIIII", header, DISCOVERY_STREAM_ID,
                       FLEX_OUI, DISCOVERY_CLASS, 0, 0, 0) + data


def clean(v) -> str:
    # spaces separate fields in the payload
    return str(v or "").strip().replace(" ", "_")


def make_payload(radio: dict, c: dict) -> str:
    version = radio["version"]
    major = version.split(".")[0] if version else "3"
    fields = [
        ("discovery_protocol_version", c["discovery_protocol_version"]),
        ("model", radio["model"]), ("serial", radio["serial"]),
        ("version", version), ("nickname", radio["nickname"]),
        ("callsign", radio["callsign"]), ("ip", c["radio_ip"]),
        ("port", c["radio_port"]), ("status", "Available"),
        ("inuse_ip", ""), ("inuse_host", ""),
        ("max_licensed_version", c["max_licensed_version"] or "v" + major),
        ("radio_license_id", c["radio_license_id"]),
        ("requires_additional_license", 0), ("fpc_mac", ""),
        ("wan_connected", 1),
        ("licensed_clients", c["licensed_clients"]),
        ("available_clients", c["available_clients"]),
        ("max_panadapters", c["max_panadapters"]),
        ("available_panadapters", c["max_panadapters"]),
        ("max_slices", c["max_slices"]),
        ("available_slices", c["max_slices"]),
        ("gui_client_ips", ""), ("gui_client_hosts", ""),
        ("gui_client_programs", ""), ("gui_client_stations", ""),
        ("gui_client_handles", ""),
        ("min_software_version", c["min_software_version"]),
        ("external_port_link", 0),
    ]
    return " ".join("%s=%s" % (k, clean(v)) for k, v in fields)


# ---------------------------------------------------------------- Radio API
KV_RE = re.compile(r'([A-Za-z0-9_\-]+)=("([^"]*)"|[^,#\s]*)')


def parse_kv(text: str) -> dict:
    out = {}
    for m in KV_RE.finditer(text):
        out[m.group(1)] = (m.group(3) if m.group(3) is not None else m.group(2)).strip()
    return out


class FlexDiscovery:
    def __init__(self, c: dict):
        self.c = c
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.radio = None          # radio data (dict) or None
        self.online = False        # data available / connection up (--watch)
        self.gui_clients = {}      # handle -> description
        self.my_handle = None

    def overrides(self, r: dict) -> dict:
        r = dict(r)
        for k in FIELDS:
            if self.c.get(k):
                r[k] = self.c[k]
        return r

    # ---------- one API session
    def session(self, keep_open: bool):
        c = self.c
        LOG.info("Connecting to %s:%s ...", c["radio_ip"], c["radio_port"])
        s = socket.create_connection((c["radio_ip"], c["radio_port"]), timeout=10)
        try:
            # TCP keepalive: detects a dead VPN link within ~90 s (--watch)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            for opt, val in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
                if hasattr(socket, opt):
                    try:
                        s.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), val)
                    except OSError:
                        pass
            f = s.makefile("rb")
            cmds = b"C1|version\nC2|info\n"
            if keep_open:
                cmds += b"C3|sub client all\n"
            s.sendall(cmds)

            replies = {}
            while len(replies) < 2:            # wait for version + info (10 s timeout)
                self.handle_line(self.readline(f), replies)

            ver = parse_kv(replies["1"])
            info = parse_kv(replies["2"])
            r = self.overrides({
                "model": info.get("model", ""),
                "serial": info.get("chassis_serial", "") or info.get("serial", ""),
                "nickname": info.get("name", "") or info.get("nickname", ""),
                "callsign": info.get("callsign", ""),
                "version": ver.get("SmartSDR-MB", ""),
            })
            with self.lock:
                self.radio = r
                self.online = True
            LOG.info("Radio: %s '%s'  S/N %s  FW %s  Call %s",
                     r["model"], r["nickname"], r["serial"], r["version"], r["callsign"])
            if not (r["model"] and r["serial"]):
                LOG.warning("model/serial missing - please set them in %s", CONFIG_NAME)

            if not keep_open:
                return

            # --watch: keep the connection open and only read status messages
            s.settimeout(None)
            while not self.stop.is_set():
                self.handle_line(self.readline(f), replies)
        finally:
            try:
                s.close()
            except OSError:
                pass
            if keep_open:
                with self.lock:
                    self.online = False
                    self.gui_clients.clear()

    @staticmethod
    def readline(f) -> str:
        raw = f.readline()
        if not raw:
            raise ConnectionError("connection closed by radio")
        return raw.decode("utf-8", "replace").strip()

    def handle_line(self, line: str, replies: dict):
        if not line:
            return
        LOG.debug("<< %s", line)
        if line.startswith("H"):
            self.my_handle = line[1:].upper().replace("0X", "").lstrip("0")
        elif line.startswith("R"):
            parts = line.split("|", 2)
            if len(parts) >= 2:
                if parts[1] not in ("0", "00000000"):
                    LOG.warning("Radio returned error %s for C%s", parts[1], parts[0][1:])
                replies[parts[0][1:]] = parts[2] if len(parts) > 2 else ""
        elif line.startswith("S") and "|client " in line:
            self.client_status(line.split("|", 1)[1])

    def client_status(self, msg: str):
        # e.g. "client 0x1A2B3C4D connected local_ptt=1 client_id=... program=SmartSDR-Win station=..."
        #      "client 0x1A2B3C4D disconnected forced=0 ..."
        tok = msg.split()
        if len(tok) < 3:
            return
        handle = tok[1].upper().replace("0X", "").lstrip("0")
        state = tok[2]
        kv = parse_kv(msg)
        with self.lock:
            before = bool(self.gui_clients)
            if state == "connected":
                if handle == self.my_handle:
                    return
                # only count GUI clients (SmartSDR, Maestro, ...)
                if "program" in kv or "station" in kv or "client_id" in kv:
                    desc = "%s/%s" % (kv.get("program", "?"), kv.get("station", "?"))
                    if handle not in self.gui_clients:
                        LOG.info("GUI client connected: %s (0x%s)", desc, handle)
                    self.gui_clients[handle] = desc
            elif state == "disconnected" and handle in self.gui_clients:
                LOG.info("GUI client disconnected: %s (0x%s)", self.gui_clients.pop(handle), handle)
            after = bool(self.gui_clients)
        if not before and after:
            LOG.info("SmartSDR connected -> broadcast paused")
        elif before and not after:
            LOG.info("No GUI client left -> broadcast resumed")

    # ---------- API thread
    def api_loop(self, once: bool):
        if self.c["no_api"]:
            with self.lock:
                self.radio = self.overrides({k: "" for k in FIELDS})
                self.online = True
            LOG.info("Radio query disabled (no_api), using manual values: %s", self.radio)
            return
        wait = self.c["reconnect_min"]
        while not self.stop.is_set():
            started = time.time()
            try:
                self.session(keep_open=not once)
                if once:
                    LOG.info("Data received, connection closed")
                    return
            except Exception as e:
                LOG.warning("API connection: %s", e)
            if self.stop.is_set():
                return
            if time.time() - started > 60:      # was up for a while -> reset backoff
                wait = self.c["reconnect_min"]
            LOG.info("Retrying in %d s", wait)
            self.stop.wait(wait)
            wait = min(wait * 2, self.c["reconnect_max"])

    # ---------- broadcast
    def open_socket(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        if self.c["bind_interface"]:
            if sys.platform.startswith("linux"):
                s.setsockopt(socket.SOL_SOCKET, 25,  # SO_BINDTODEVICE
                             self.c["bind_interface"].encode() + b"\0")
            else:
                LOG.warning("bind_interface is only supported on Linux - ignored")
        return s

    def broadcast_loop(self):
        sock = self.open_socket()
        dest = (self.c["broadcast_address"], self.c["discovery_port"])
        count = sent = 0
        while not self.stop.is_set():
            with self.lock:
                ok = self.online and self.radio and not self.gui_clients
                radio = self.radio
            if ok and radio.get("model") and radio.get("serial"):
                pkt = build_packet(make_payload(radio, self.c), count)
                count = (count + 1) & 0xF
                try:
                    sock.sendto(pkt, dest)
                    sent += 1
                    if sent == 1 or sent % 300 == 0:
                        LOG.info("Discovery sent to %s:%d (%d packets)", dest[0], dest[1], sent)
                except OSError as e:
                    LOG.error("Send failed: %s", e)
            self.stop.wait(self.c["broadcast_interval"])

    def run(self, once: bool):
        threading.Thread(target=self.api_loop, args=(once,), daemon=True).start()
        try:
            self.broadcast_loop()
        except KeyboardInterrupt:
            LOG.info("Stopped")
        self.stop.set()


# ---------------------------------------------------------------- helpers
def hexdump(b: bytes) -> str:
    out = []
    for i in range(0, len(b), 16):
        ch = b[i:i + 16]
        out.append("%04x  %-47s  %s" % (i, " ".join("%02x" % x for x in ch),
                                        "".join(chr(x) if 32 <= x < 127 else "." for x in ch)))
    return "\n".join(out)


def listen(port: int):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", port))
    print("Listening on UDP %d ... (Ctrl+C to quit)" % port)
    while True:
        data, addr = s.recvfrom(8192)
        if len(data) >= 28 and (data[0] >> 4) == 3:
            print("%s  %d bytes  %s" % (addr[0], len(data),
                  data[28:].split(b"\x00")[0].decode("ascii", "replace")))
        else:
            print("%s  %d bytes (not a VITA discovery packet)" % (addr[0], len(data)))


def fatal(msg: str):
    print(" ERROR: " + msg)
    if FROZEN:                       # keep the console window open on Windows
        try:
            input(" Press Enter to exit ...")
        except Exception:
            pass
    sys.exit(1)


# ---------------------------------------------------------------- config
def default_config_path() -> str:
    base = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
    return os.path.join(base, CONFIG_NAME)


def ask_radio() -> tuple:
    """Asks for the radio's IP and port on the console (first start)."""
    print("\n No configuration found - first-time setup")
    print(" -----------------------------------------")
    while True:
        ip = input(" Radio IP address: ").strip()
        parts = ip.split(".")
        if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
            break
        print("   Invalid IP address, please enter e.g. 192.168.0.118")
    default_port = SETTINGS["radio_port"]
    while True:
        p = input(" Radio port [%d]: " % default_port).strip()
        if not p:
            port = default_port
            break
        if p.isdigit() and 0 < int(p) < 65536:
            port = int(p)
            break
        print("   Invalid port (1-65535)")
    return ip, port


def load_config(path: str) -> dict:
    c = dict(SETTINGS)
    if not os.path.exists(path):
        if sys.stdin is not None and sys.stdin.isatty():
            try:
                ip, port = ask_radio()
            except (EOFError, KeyboardInterrupt):
                print("\n Aborted.")
                sys.exit(1)
        else:
            ip, port = SETTINGS["radio_ip"], SETTINGS["radio_port"]
            print(" No console available for input - creating configuration "
                  "with defaults (%s:%d)" % (ip, port))
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(CONFIG_TEMPLATE.format(radio_ip=ip, radio_port=port))
            print(" Configuration saved: %s" % path)
        except OSError as e:
            print(" Could not write %s (%s) - using entered values for this run" % (path, e))
            c["radio_ip"], c["radio_port"] = ip, port
            return c

    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    try:
        cp.read(path, encoding="utf-8")
    except configparser.Error as e:
        fatal("invalid configuration file %s: %s" % (path, e))
    for section in cp.sections():
        for key, val in cp.items(section):
            if key not in SETTINGS:
                print(" Note: unknown key '%s' in [%s] ignored" % (key, section))
                continue
            default = SETTINGS[key]
            val = val.strip()
            try:
                if isinstance(default, bool):
                    c[key] = val.lower() in ("1", "true", "yes", "on")
                elif isinstance(default, int):
                    c[key] = int(val)
                elif isinstance(default, float):
                    c[key] = float(val)
                else:
                    c[key] = val
            except ValueError:
                fatal("%s: '%s = %s' is not a number" % (path, key, val))
    return c


def overview(c: dict, cfg_path: str):
    prog = "flex_discovery.exe" if FROZEN else "python3 flex_discovery.py"
    print("""
 FlexRadio Discovery for L3 VPN
 --------------------------------------------------------------
 Config:    {cfg}
 Radio:     {ip}:{port}
 Broadcast: {bc}:{dp}

 Commands:
   {p}                 run (fetch data once, then broadcast)
   {p} --dry-run       fetch data, show packet, send nothing
   {p} --watch         keep connection, pause while SmartSDR is connected
   {p} --listen        show received discovery packets (test)
   {p} -v              verbose output
   {p} -c FILE         use a different config file
   {p} --radio-ip IP   override radio IP
   {p} --broadcast IP  override broadcast address (e.g. 10.10.10.255)

 Press Ctrl+C to quit
 --------------------------------------------------------------
""".format(p=prog, cfg=cfg_path, ip=c["radio_ip"], port=c["radio_port"],
           bc=c["broadcast_address"], dp=c["discovery_port"]))


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="FlexRadio discovery for layer-3 VPNs")
    ap.add_argument("-c", "--config", default=default_config_path(),
                    help="config file (default: %s next to the program)" % CONFIG_NAME)
    ap.add_argument("--radio-ip", help="override radio IP from config")
    ap.add_argument("--broadcast", help="override broadcast address from config")
    ap.add_argument("--watch", action="store_true",
                    help="keep connection open and pause broadcasting "
                         "while SmartSDR is connected")
    ap.add_argument("--dry-run", action="store_true",
                    help="fetch data, show one packet, send nothing")
    ap.add_argument("--listen", action="store_true", help="receive discovery packets (test)")
    ap.add_argument("-v", "--verbose", action="store_true", help="verbose output")
    a = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    c = load_config(a.config)
    if a.radio_ip:
        c["radio_ip"] = a.radio_ip
    if a.broadcast:
        c["broadcast_address"] = a.broadcast
    overview(c, a.config)

    if a.listen:
        try:
            listen(c["discovery_port"])
        except KeyboardInterrupt:
            pass
        except OSError as e:
            fatal("cannot listen on UDP %d: %s" % (c["discovery_port"], e))
        return

    fd = FlexDiscovery(c)
    if a.dry_run:
        if c["no_api"]:
            fd.radio = fd.overrides({k: "" for k in FIELDS})
        else:
            try:
                fd.session(keep_open=False)
            except Exception as e:
                fatal("query failed: %s" % e)
        payload = make_payload(fd.radio, c)
        print(payload)
        print(hexdump(build_packet(payload, 0)))
        return

    LOG.info("Radio %s:%s -> broadcast %s:%s%s", c["radio_ip"], c["radio_port"],
             c["broadcast_address"], c["discovery_port"], "  (--watch)" if a.watch else "")
    fd.run(once=not a.watch)


if __name__ == "__main__":
    main()
