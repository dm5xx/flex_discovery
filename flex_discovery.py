#!/usr/bin/env python3
"""
flex_discovery.py  -  FlexRadio discovery over a layer-3 VPN
=============================================================

Broadcasts FlexRadio discovery packets (VITA-49, UDP 4992) on the local
network so SmartSDR can find a radio that is only reachable through a
routed (layer-3) VPN, where the radio's own broadcasts never arrive.
Works with FLEX-6000 and FLEX-8000 series radios.

How it works ("Fetch once" mode, default):
  * Connects ONCE to the radio's TCP API (port 4992), reads model, serial
    number, firmware version, nickname and callsign, then disconnects.
    If the radio is unreachable, it retries with increasing delay.
  * After that it broadcasts the discovery packet every second from memory,
    without opening any further connections to the radio.

"Watch" mode keeps a single connection open instead and pauses
broadcasting while a SmartSDR (GUI) client is connected to the radio.

User interface:
  * Graphical UI (PySide6 / Qt) - started by default if PySide6 is installed.
  * Console mode with --nogui (or automatically if PySide6 is missing).

Settings are kept in flex_discovery.ini next to the script (or the .exe).

Usage:
  python3 flex_discovery.py                    start the GUI
  python3 flex_discovery.py --nogui            console mode
  python3 flex_discovery.py --nogui --dry-run  fetch data, show packet, send nothing
  python3 flex_discovery.py --nogui --watch    console mode, Watch mode
  python3 flex_discovery.py --nogui --listen   show received discovery packets
  python3 flex_discovery.py --nogui --mtu      measure the path MTU to the radio

Requirements: Python 3.7+, standard library only for console mode;
PySide6 for the GUI (pip install PySide6).
"""

import argparse
import collections
import configparser
import html
import logging
import logging.handlers
import os
import platform
import re
import socket
import struct
import subprocess
import sys
import threading
import time

APP_NAME = "Flex Discovery"
APP_VERSION = "1.0.0"
CONFIG_NAME = "flex_discovery.ini"
LOG_NAME = "flex_discovery.log"

# =====================================================================
#  DEFAULTS
# =====================================================================
SETTINGS = {
    "radio_ip": "",
    "radio_port": 4992,
    "mode": "once",                     # once | watch
    "broadcast_address": "255.255.255.255",
    "discovery_port": 4992,
    "broadcast_interval": 1.0,
    "bind_interface": "",
    "reconnect_min": 10,
    "reconnect_max": 300,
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
    "start_on_launch": True,
    "log_file": False,
}

CONFIG_TEMPLATE = """\
; Settings for {app}
; Lines starting with ; are comments. Restart the program after changes
; (the GUI does this for you when you press "Save & restart").

[radio]
; IP address at which the radio is reachable (through the VPN)
radio_ip = {radio_ip}
radio_port = {radio_port}
; once  = connect once, fetch data, then broadcast from memory
; watch = keep one connection, pause broadcasting while SmartSDR is connected
mode = {mode}

[broadcast]
; 255.255.255.255 or the broadcast address of the local network, e.g. 10.10.10.255
broadcast_address = {broadcast_address}
discovery_port = {discovery_port}
; send interval in seconds
broadcast_interval = {broadcast_interval}
; Linux only: force a network interface, e.g. eth0 (needs root). Empty = automatic
bind_interface = {bind_interface}

[discovery]
; MAC address of the radio, format 00-1C-2D-xx-xx-xx (optional)
radio_license_id = {radio_license_id}
; empty = automatic: "v" + major firmware version (v3, v4)
max_licensed_version = {max_licensed_version}

[manual]
; Only if querying the radio does not work: set no_api = true and
; fill in the values below
no_api = {no_api}
model = {model}
serial = {serial}
version = {version}
nickname = {nickname}
callsign = {callsign}

[app]
; GUI: start broadcasting automatically when the program opens
start_on_launch = {start_on_launch}
; write {log} next to the config file
log_file = {log_file}
"""

LOG = logging.getLogger("flexdiscovery")
FIELDS = ("model", "serial", "version", "nickname", "callsign")
FROZEN = getattr(sys, "frozen", False)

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
    return str(v or "").strip().replace(" ", "_")


def licensed_version(radio: dict, c: dict) -> str:
    version = radio.get("version") or ""
    major = version.split(".")[0] if version else "3"
    return c["max_licensed_version"] or "v" + major


def make_payload(radio: dict, c: dict) -> str:
    fields = [
        ("discovery_protocol_version", c["discovery_protocol_version"]),
        ("model", radio["model"]), ("serial", radio["serial"]),
        ("version", radio["version"]), ("nickname", radio["nickname"]),
        ("callsign", radio["callsign"]), ("ip", c["radio_ip"]),
        ("port", c["radio_port"]), ("status", "Available"),
        ("inuse_ip", ""), ("inuse_host", ""),
        ("max_licensed_version", licensed_version(radio, c)),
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


def hexdump(b: bytes) -> str:
    out = []
    for i in range(0, len(b), 16):
        ch = b[i:i + 16]
        out.append("%04x  %-47s  %s" % (i, " ".join("%02x" % x for x in ch),
                                        "".join(chr(x) if 32 <= x < 127 else "." for x in ch)))
    return "\n".join(out)


def valid_ip(ip: str) -> bool:
    parts = (ip or "").strip().split(".")
    return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)


# ---------------------------------------------------------------- Radio API
KV_RE = re.compile(r'([A-Za-z0-9_\-]+)=("([^"]*)"|[^,#\s]*)')


def parse_kv(text: str) -> dict:
    out = {}
    for m in KV_RE.finditer(text):
        out[m.group(1)] = (m.group(3) if m.group(3) is not None else m.group(2)).strip()
    return out


class FlexDiscovery:
    """Discovery engine. One instance per run; create a new one to restart."""

    def __init__(self, c: dict):
        self.c = c
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.radio = None          # radio data (dict) or None
        self.online = False        # data available / connection up (watch)
        self.gui_clients = {}      # handle -> description
        self.my_handle = None
        self.sock_api = None
        # statistics for the GUI
        self.running = False
        self.started_at = None
        self.sent = 0
        self.send_times = collections.deque(maxlen=200)
        self.packet_size = 0
        self.latency_ms = None
        self.fetched_at = None
        self.last_error = ""
        self.threads = []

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
        t0 = time.time()
        s = socket.create_connection((c["radio_ip"], int(c["radio_port"])), timeout=10)
        self.latency_ms = (time.time() - t0) * 1000.0
        self.sock_api = s
        try:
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
            while len(replies) < 2:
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
                self.fetched_at = time.time()
                self.last_error = ""
            LOG.info("Radio: %s '%s'  S/N %s  FW %s  Call %s",
                     r["model"], r["nickname"], r["serial"], r["version"], r["callsign"])
            if not (r["model"] and r["serial"]):
                LOG.warning("model/serial missing - please set them in %s", CONFIG_NAME)

            if not keep_open:
                return

            s.settimeout(None)
            while not self.stop_event.is_set():
                self.handle_line(self.readline(f), replies)
        finally:
            self.sock_api = None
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
                self.fetched_at = time.time()
            LOG.info("Radio query disabled, using manual values")
            return
        wait = self.c["reconnect_min"]
        while not self.stop_event.is_set():
            started = time.time()
            try:
                self.session(keep_open=not once)
                if once:
                    LOG.info("Data received, connection closed")
                    return
            except Exception as e:
                if self.stop_event.is_set():
                    return
                with self.lock:
                    self.last_error = str(e)
                LOG.warning("API connection: %s", e)
            if self.stop_event.is_set():
                return
            if time.time() - started > 60:
                wait = self.c["reconnect_min"]
            LOG.info("Retrying in %d s", wait)
            self.stop_event.wait(wait)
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
        try:
            sock = self.open_socket()
        except OSError as e:
            self.last_error = "cannot open broadcast socket: %s" % e
            LOG.error(self.last_error)
            return
        dest = (self.c["broadcast_address"], int(self.c["discovery_port"]))
        count = 0
        try:
            while not self.stop_event.is_set():
                with self.lock:
                    ok = self.online and self.radio and not self.gui_clients
                    radio = self.radio
                if ok and radio.get("model") and radio.get("serial"):
                    pkt = build_packet(make_payload(radio, self.c), count)
                    count = (count + 1) & 0xF
                    try:
                        sock.sendto(pkt, dest)
                        with self.lock:
                            self.sent += 1
                            self.send_times.append(time.time())
                            self.packet_size = len(pkt)
                            sent = self.sent
                        if sent == 1 or sent % 300 == 0:
                            LOG.info("Discovery sent to %s:%d (%d packets)", dest[0], dest[1], sent)
                    except OSError as e:
                        LOG.error("Send failed: %s", e)
                self.stop_event.wait(float(self.c["broadcast_interval"]))
        finally:
            sock.close()

    # ---------- control
    def start(self, once: bool):
        self.running = True
        self.started_at = time.time()
        self.threads = [
            threading.Thread(target=self.api_loop, args=(once,), daemon=True),
            threading.Thread(target=self.broadcast_loop, daemon=True),
        ]
        for t in self.threads:
            t.start()

    def stop(self):
        self.stop_event.set()
        s = self.sock_api
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass
        for t in self.threads:
            t.join(timeout=2)
        self.running = False

    def current_packet(self):
        with self.lock:
            radio = self.radio
        if not radio:
            return None, None
        payload = make_payload(radio, self.c)
        return payload, build_packet(payload, 0)


def query_radio(c: dict) -> tuple:
    """One-off query (used by 'Test connection'). Returns (radio, latency_ms)."""
    fd = FlexDiscovery(dict(c, no_api=False))
    fd.session(keep_open=False)
    return fd.radio, fd.latency_ms


# ---------------------------------------------------------------- MTU probe
def ping_df(ip: str, size: int) -> bool:
    """One ping with the don't-fragment bit set. True if a reply came back."""
    system = platform.system()
    if system == "Windows":
        cmd = ["ping", "-n", "1", "-f", "-l", str(size), "-w", "1500", ip]
    elif system == "Darwin":
        cmd = ["ping", "-c", "1", "-D", "-s", str(size), "-t", "2", ip]
    else:
        cmd = ["ping", "-c", "1", "-M", "do", "-s", str(size), "-W", "2", ip]
    kwargs = {}
    if system == "Windows":
        kwargs["creationflags"] = 0x08000000          # CREATE_NO_WINDOW
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=6, **kwargs)
    except (OSError, subprocess.TimeoutExpired):
        return False
    out = (p.stdout + p.stderr).decode("utf-8", "replace").lower()
    return "ttl=" in out


def mtu_probe(ip: str, progress=None) -> tuple:
    """Binary search for the path MTU. Returns (ok, mtu_or_None, message)."""
    def say(msg):
        if progress:
            progress(msg)

    say("Ping %s with 56 bytes ..." % ip)
    if not ping_df(ip, 56):
        return False, None, ("No ping reply from %s. ICMP may be blocked by a firewall, "
                             "so the MTU cannot be measured this way." % ip)
    lo, hi = 56, 1472
    say("Testing 1472 bytes (MTU 1500) ...")
    if ping_df(ip, hi):
        lo = hi
    else:
        while hi - lo > 1:
            mid = (lo + hi) // 2
            ok = ping_df(ip, mid)
            say("  %4d bytes -> %s" % (mid, "ok" if ok else "too big"))
            if ok:
                lo = mid
            else:
                hi = mid
    mtu = lo + 28
    suggest = max(576, mtu - 20)
    msg = ("Path MTU to %s: %d bytes. Suggested SmartSDR MTU: %d "
           "(Settings > Radio Setup > Network > Advanced)." % (ip, mtu, suggest))
    return True, mtu, msg


# ---------------------------------------------------------------- config
def app_dir() -> str:
    d = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
    # macOS app bundle: keep settings outside the (read-only) bundle
    if FROZEN and sys.platform == "darwin" and ".app/Contents/MacOS" in d:
        d = os.path.expanduser("~/Library/Application Support/FlexDiscovery")
        os.makedirs(d, exist_ok=True)
    return d


def default_config_path() -> str:
    return os.path.join(app_dir(), CONFIG_NAME)


def read_config(path: str) -> dict:
    c = dict(SETTINGS)
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    cp.read(path, encoding="utf-8")
    for section in cp.sections():
        for key, val in cp.items(section):
            if key not in SETTINGS:
                LOG.warning("unknown key '%s' in [%s] ignored", key, section)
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
                raise ValueError("%s: '%s = %s' is not a number" % (path, key, val))
    if c["mode"] not in ("once", "watch"):
        c["mode"] = "once"
    return c


def write_config(path: str, c: dict):
    vals = {}
    for k, v in c.items():
        vals[k] = ("true" if v else "false") if isinstance(v, bool) else v
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(CONFIG_TEMPLATE.format(app=APP_NAME, log=LOG_NAME, **vals))


def setup_file_log(cfg_path: str, enabled: bool):
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_flexfile", False):
            root.removeHandler(h)
            h.close()
    if enabled:
        p = os.path.join(os.path.dirname(os.path.abspath(cfg_path)), LOG_NAME)
        h = logging.handlers.RotatingFileHandler(p, maxBytes=1_000_000, backupCount=3,
                                                 encoding="utf-8")
        h._flexfile = True
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        root.addHandler(h)


# =====================================================================
#  CONSOLE MODE
# =====================================================================
def cli_fatal(msg: str):
    print(" ERROR: " + msg)
    if FROZEN:
        try:
            input(" Press Enter to exit ...")
        except Exception:
            pass
    sys.exit(1)


def cli_ask_radio() -> tuple:
    print("\n No configuration found - first-time setup")
    print(" -----------------------------------------")
    while True:
        ip = input(" Radio IP address: ").strip()
        if valid_ip(ip):
            break
        print("   Invalid IP address, please enter e.g. 192.168.0.118")
    default_port = SETTINGS["radio_port"]
    while True:
        p = input(" Radio port [%d]: " % default_port).strip()
        if not p:
            return ip, default_port
        if p.isdigit() and 0 < int(p) < 65536:
            return ip, int(p)
        print("   Invalid port (1-65535)")


def cli_load_config(path: str) -> dict:
    if not os.path.exists(path):
        if sys.stdin is None or not sys.stdin.isatty():
            cli_fatal("no configuration file %s and no console for the setup" % path)
        try:
            ip, port = cli_ask_radio()
        except (EOFError, KeyboardInterrupt):
            print("\n Aborted.")
            sys.exit(1)
        c = dict(SETTINGS, radio_ip=ip, radio_port=port)
        try:
            write_config(path, c)
            print(" Configuration saved: %s" % path)
        except OSError as e:
            print(" Could not write %s (%s) - using entered values for this run" % (path, e))
            return c
    try:
        return read_config(path)
    except (configparser.Error, ValueError) as e:
        cli_fatal("invalid configuration file: %s" % e)


def cli_overview(c: dict, cfg_path: str):
    prog = "flex_discovery_cli.exe" if FROZEN else "python3 flex_discovery.py --nogui"
    print("""
 {app} {ver} - console mode
 --------------------------------------------------------------
 Config:    {cfg}
 Radio:     {ip}:{port}   (mode: {mode})
 Broadcast: {bc}:{dp}

 Commands:
   {p}                 run
   {p} --dry-run       fetch data, show packet, send nothing
   {p} --watch         keep connection, pause while SmartSDR is connected
   {p} --listen        show received discovery packets (test)
   {p} --mtu           measure the path MTU to the radio
   {p} -v              verbose output
   {p} -c FILE         use a different config file
   {p} --radio-ip IP   override radio IP
   {p} --broadcast IP  override broadcast address

 Press Ctrl+C to quit
 --------------------------------------------------------------
""".format(app=APP_NAME, ver=APP_VERSION, p=prog, cfg=cfg_path, ip=c["radio_ip"],
           port=c["radio_port"], mode=c["mode"], bc=c["broadcast_address"],
           dp=c["discovery_port"]))


def cli_listen(port: int):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", port))
    print("Listening on UDP %d ... (Ctrl+C to quit)" % port)
    while True:
        data, addr = s.recvfrom(8192)
        print("%s  %s" % (addr[0], describe_packet(data)))


def describe_packet(data: bytes) -> str:
    if len(data) >= 28 and (data[0] >> 4) == 3:
        return "%d bytes  %s" % (len(data), data[28:].split(b"\x00")[0].decode("ascii", "replace"))
    return "%d bytes (not a VITA discovery packet)" % len(data)


def run_cli(a):
    if sys.stderr is not None:
        logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s")
    c = cli_load_config(a.config)
    if a.radio_ip:
        c["radio_ip"] = a.radio_ip
    if a.broadcast:
        c["broadcast_address"] = a.broadcast
    if a.watch:
        c["mode"] = "watch"
    setup_file_log(a.config, c["log_file"])
    cli_overview(c, a.config)

    if a.listen:
        try:
            cli_listen(c["discovery_port"])
        except KeyboardInterrupt:
            pass
        except OSError as e:
            cli_fatal("cannot listen on UDP %d: %s" % (c["discovery_port"], e))
        return

    if a.mtu:
        ok, mtu, msg = mtu_probe(c["radio_ip"], progress=print)
        print(msg)
        return

    if not valid_ip(c["radio_ip"]) and not c["no_api"]:
        cli_fatal("invalid radio_ip '%s' in %s" % (c["radio_ip"], a.config))

    fd = FlexDiscovery(c)
    if a.dry_run:
        if c["no_api"]:
            fd.radio = fd.overrides({k: "" for k in FIELDS})
        else:
            try:
                fd.session(keep_open=False)
            except Exception as e:
                cli_fatal("query failed: %s" % e)
        payload, pkt = fd.current_packet()
        print(payload)
        print(hexdump(pkt))
        return

    LOG.info("Radio %s:%s -> broadcast %s:%s  (mode: %s)", c["radio_ip"], c["radio_port"],
             c["broadcast_address"], c["discovery_port"], c["mode"])
    fd.start(once=(c["mode"] == "once"))
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        LOG.info("Stopping ...")
    fd.stop()


# =====================================================================
#  GRAPHICAL USER INTERFACE (PySide6)
# =====================================================================
def run_gui(a):
    from PySide6.QtCore import Qt, QTimer, Signal, QObject, QUrl, QRectF, QSize
    from PySide6.QtGui import (QIcon, QPixmap, QPainter, QColor, QPen, QFont,
                               QDesktopServices, QGuiApplication)
    from PySide6.QtWidgets import (
        QApplication, QMainWindow, QWidget, QLabel, QPushButton, QVBoxLayout,
        QHBoxLayout, QGridLayout, QFrame, QStackedWidget, QLineEdit, QComboBox,
        QCheckBox, QRadioButton, QButtonGroup, QPlainTextEdit, QDialog,
        QFileDialog, QMessageBox, QSizePolicy, QScrollArea)
    from PySide6.QtNetwork import QNetworkInterface, QAbstractSocket

    # ------------------------------------------------------------ theme
    BG, BG2, SURF, LINE, LINE2 = "#050605", "#0B0D0B", "#121412", "#1B1F1B", "#2E352E"
    TEXT, TEXT2, MUTED, FAINT = "#E6E9E4", "#C4CAC2", "#9BA39A", "#6E776D"
    LIME, LIME_HI, LIME_LO = "#A3E635", "#BEF264", "#4D7C0F"
    AMBER, RED = "#F5B83D", "#F87171"

    QSS = """
    QWidget { background: %(BG2)s; color: %(TEXT)s; font-size: 13px; }
    QMainWindow, QDialog { background: %(BG2)s; }
    QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: 0; }
    QLabel { background: transparent; }
    QLabel#h1 { font-size: 20px; font-weight: 700; }
    QLabel#h2 { font-size: 14px; font-weight: 600; }
    QLabel#brand { font-size: 17px; font-weight: 700; letter-spacing: 1px; }
    QLabel#muted { color: %(MUTED)s; font-size: 12px; }
    QLabel#caps { color: %(MUTED)s; font-size: 11px; font-weight: 600; letter-spacing: 1px; }
    QLabel#big { font-size: 24px; font-weight: 700; }
    QLabel#stat { font-size: 24px; }
    QLabel#statlime { font-size: 24px; color: %(LIME)s; }
    QLabel#eyebrow { color: %(LIME)s; font-size: 11px; font-weight: 600; letter-spacing: 2px; }
    QFrame#card { background: %(SURF)s; border: 1px solid %(LINE)s; border-radius: 10px; }
    QFrame#card QLabel, QFrame#card QCheckBox, QFrame#card QRadioButton { background: transparent; }
    QFrame#header { background: %(BG2)s; border-bottom: 1px solid %(LINE)s; }
    QFrame#nav { background: %(BG2)s; border-right: 1px solid %(LINE)s; }
    QFrame#footer { background: #080908; border-top: 1px solid %(LINE)s; }
    QFrame#footer QLabel { color: %(MUTED)s; font-size: 11px; }
    QFrame#logo { background: %(LIME)s; border-radius: 8px; }
    QFrame#sep { background: %(LINE)s; max-height: 1px; min-height: 1px; border: 0; }
    QFrame#banner { background: rgba(163,230,53,0.08); border: 1px solid rgba(163,230,53,0.30); border-radius: 8px; }
    QFrame#bannerbad { background: rgba(248,113,113,0.08); border: 1px solid rgba(248,113,113,0.35); border-radius: 8px; }

    QPushButton { background: transparent; color: %(TEXT2)s; border: 1px solid %(LINE2)s;
                  border-radius: 6px; padding: 0 12px; min-height: 34px; }
    QPushButton:hover { border-color: %(LIME)s; color: %(TEXT)s; }
    QPushButton:pressed { background: %(LINE)s; }
    QPushButton:disabled { color: %(FAINT)s; border-color: %(LINE)s; }
    QPushButton#primary { background: %(LIME)s; color: #0B0D0B; border: 0; font-weight: 700;
                          min-height: 42px; padding: 0 20px; font-size: 14px; }
    QPushButton#primary:hover { background: %(LIME_HI)s; }
    QPushButton#danger { color: %(RED)s; border: 1px solid %(RED)s; font-weight: 600;
                         min-height: 42px; padding: 0 18px; font-size: 14px; }
    QPushButton#danger:hover { background: rgba(248,113,113,0.10); }
    QPushButton#tall { min-height: 42px; padding: 0 16px; font-size: 14px; color: %(TEXT)s; background: %(SURF)s; }
    QPushButton#flat { border: 0; color: %(MUTED)s; }
    QPushButton#flat:hover { color: %(TEXT)s; }
    QPushButton#seg { border: 0; border-radius: 6px; min-height: 36px; padding: 0 14px; color: %(MUTED)s; }
    QPushButton#seg:checked { background: #232823; color: %(TEXT)s; }
    QPushButton#pill { border: 0; border-radius: 6px; min-height: 28px; padding: 0 10px; color: %(MUTED)s; font-size: 12px; }
    QPushButton#pill:checked { background: #232823; color: %(TEXT)s; }
    QPushButton#small { min-height: 28px; font-size: 12px; padding: 0 10px; }
    QPushButton#nav { text-align: left; border: 0; border-radius: 8px; min-height: 44px;
                      padding: 0 14px; color: %(TEXT2)s; font-size: 14px; }
    QPushButton#nav:hover { background: %(SURF)s; }
    QPushButton#nav:checked { background: rgba(163,230,53,0.10); color: %(LIME)s; font-weight: 600; }
    QPushButton#tile { text-align: left; background: %(BG2)s; border: 1px solid #232823;
                       border-radius: 8px; padding: 12px; min-height: 64px; }
    QPushButton#tile:hover { border-color: %(LIME)s; }
    QFrame#segbox { background: %(SURF)s; border: 1px solid #232823; border-radius: 8px; }

    QLineEdit, QComboBox { background: %(BG2)s; border: 1px solid %(LINE2)s; border-radius: 6px;
                           padding: 0 10px; min-height: 38px; color: %(TEXT)s;
                           selection-background-color: %(LIME_LO)s; }
    QLineEdit:focus, QComboBox:focus { border-color: %(LIME)s; }
    QLineEdit:disabled { color: %(FAINT)s; border-color: %(LINE)s; }
    QComboBox::drop-down { border: 0; width: 26px; }
    QComboBox QAbstractItemView { background: %(SURF)s; border: 1px solid %(LINE2)s;
                                  selection-background-color: #232823; color: %(TEXT)s; }
    QCheckBox, QRadioButton { spacing: 10px; }
    QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid %(LINE2)s;
                           border-radius: 4px; background: %(BG2)s; }
    QCheckBox::indicator:checked { background: %(LIME)s; border-color: %(LIME)s; }
    QRadioButton::indicator { width: 16px; height: 16px; border: 1px solid %(LINE2)s;
                              border-radius: 8px; background: %(BG2)s; }
    QRadioButton::indicator:checked { background: %(LIME)s; border-color: %(LIME)s; }
    QPlainTextEdit { background: %(BG2)s; border: 0; color: %(TEXT2)s;
                     selection-background-color: %(LIME_LO)s; }
    QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
    QScrollBar::handle:vertical { background: %(LINE2)s; border-radius: 4px; min-height: 30px; }
    QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
    QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
    QScrollBar::handle:horizontal { background: %(LINE2)s; border-radius: 4px; min-width: 30px; }
    QToolTip { background: %(SURF)s; color: %(TEXT)s; border: 1px solid %(LINE2)s; }
    QMessageBox QLabel { color: %(TEXT)s; }
    """ % dict(BG=BG, BG2=BG2, SURF=SURF, LINE=LINE, LINE2=LINE2, TEXT=TEXT, TEXT2=TEXT2,
               MUTED=MUTED, FAINT=FAINT, LIME=LIME, LIME_HI=LIME_HI, LIME_LO=LIME_LO, RED=RED)

    def mono_font(size=10):
        f = QFont()
        f.setFamilies(["Cascadia Mono", "Consolas", "JetBrains Mono", "SF Mono", "Menlo",
                       "DejaVu Sans Mono", "Liberation Mono", "monospace"])
        f.setStyleHint(QFont.StyleHint.Monospace)
        f.setPointSize(size)
        return f

    def app_icon(size=64, bg=LIME, fg="#0B0D0B"):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if bg:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(bg))
            p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
        pen = QPen(QColor(fg))
        pen.setWidthF(size * 0.085)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        c = size / 2.0
        p.drawEllipse(QRectF(c - size * 0.07, c - size * 0.07, size * 0.14, size * 0.14))
        for r, span in ((0.22, 100), (0.36, 100)):
            rect = QRectF(c - size * r, c - size * r, 2 * size * r, 2 * size * r)
            p.drawArc(rect, int((180 - span / 2) * 16), int(span * 16))
            p.drawArc(rect, int((-span / 2) * 16), int(span * 16))
        p.end()
        return QIcon(pm), pm

    def label(text="", name=None, mono=False, size=None, wrap=False):
        lb = QLabel(text)
        if name:
            lb.setObjectName(name)
        if mono:
            lb.setFont(mono_font(size or 10))
        if wrap:
            lb.setWordWrap(True)
        if mono:
            lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return lb

    def card():
        f = QFrame()
        f.setObjectName("card")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(18, 16, 18, 18)
        lay.setSpacing(12)
        return f, lay

    def sep():
        f = QFrame()
        f.setObjectName("sep")
        return f

    def restyle(w, name):
        w.setObjectName(name)
        w.style().unpolish(w)
        w.style().polish(w)

    def dot(color, size=8):
        d = QLabel()
        d.setFixedSize(size, size)
        d.setStyleSheet("background:%s; border-radius:%dpx;" % (color, size // 2))
        return d

    def field(caption, widget):
        box = QVBoxLayout()
        box.setSpacing(6)
        box.addWidget(label(caption, "muted"))
        box.addWidget(widget)
        return box

    # ------------------------------------------------------------ bridge
    class Bridge(QObject):
        log = Signal(float, str, str)
        test_done = Signal(str, bool, str, object)   # tag, ok, text, radio
        mtu_progress = Signal(str)
        mtu_done = Signal(bool, str)
        listen_packet = Signal(str)
        listen_stopped = Signal(str)

    bridge = Bridge()

    class QtLogHandler(logging.Handler):
        def emit(self, record):
            try:
                bridge.log.emit(record.created, record.levelname, record.getMessage())
            except Exception:
                pass

    # ------------------------------------------------------------ widgets
    class ActivityBars(QWidget):
        """60 bars = last 60 seconds; lit where a packet was sent."""

        def __init__(self):
            super().__init__()
            self.setMinimumHeight(72)
            self.times = []

        def set_times(self, times):
            self.times = times
            self.update()

        def paintEvent(self, ev):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            r = self.rect()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(BG2))
            p.drawRoundedRect(QRectF(r), 6, 6)
            n, pad, gap = 60, 8, 3
            w = (r.width() - 2 * pad - gap * (n - 1)) / n
            h = r.height() - 2 * pad
            now = time.time()
            slots = [0] * n
            for t in self.times:
                age = int(now - t)
                if 0 <= age < n:
                    slots[n - 1 - age] += 1
            for i in range(n):
                x = pad + i * (w + gap)
                if slots[i]:
                    color = LIME_HI if i == n - 1 else LIME_LO
                    bh = h * (0.72 if i < n - 1 else 1.0)
                else:
                    color, bh = LINE, h * 0.12
                p.setBrush(QColor(color))
                p.drawRoundedRect(QRectF(x, pad + h - bh, max(1.0, w), bh), 1, 1)
            p.end()

    class Tile(QPushButton):
        def __init__(self, title, sub, color=FAINT):
            super().__init__()
            self.setObjectName("tile")
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(4)
            row = QHBoxLayout()
            row.setSpacing(8)
            self.dot = dot(color)
            t = QLabel(title)
            t.setStyleSheet("font-weight:600; background:transparent;")
            row.addWidget(self.dot)
            row.addWidget(t)
            row.addStretch(1)
            self.sub = QLabel(sub)
            self.sub.setObjectName("muted")
            self.sub.setWordWrap(True)
            for w in (t, self.sub, self.dot):
                w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            lay.addLayout(row)
            lay.addWidget(self.sub)
            self.setMinimumHeight(70)

        def set_state(self, text, color):
            self.sub.setText(text)
            self.dot.setStyleSheet("background:%s; border-radius:4px;" % color)

    class LogView(QWidget):
        """Log list with level filter, copy, export, clear."""
        LEVELS = {"DEBUG": ("DEBUG", FAINT), "INFO": ("INFO", MUTED), "OK": ("OK", LIME),
                  "WARNING": ("WARN", AMBER), "ERROR": ("ERROR", RED), "CRITICAL": ("ERROR", RED)}

        def __init__(self, entries, title="Log", min_height=180):
            super().__init__()
            self.entries = entries
            self.filter = "all"
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            frame = QFrame()
            frame.setObjectName("card")
            outer.addWidget(frame)
            lay = QVBoxLayout(frame)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
            bar = QHBoxLayout()
            bar.setContentsMargins(18, 10, 12, 10)
            bar.setSpacing(6)
            bar.addWidget(label(title, "h2"))
            bar.addStretch(1)
            self.group = QButtonGroup(self)
            for key, text in (("all", "All"), ("warn", "Warnings"), ("error", "Errors")):
                b = QPushButton(text)
                b.setObjectName("pill")
                b.setCheckable(True)
                b.setChecked(key == "all")
                b.clicked.connect(lambda _=False, k=key: self.set_filter(k))
                self.group.addButton(b)
                bar.addWidget(b)
            bar.addSpacing(8)
            for text, fn in (("Copy", self.copy), ("Export…", self.export), ("Clear", self.clear)):
                b = QPushButton(text)
                b.setObjectName("small")
                b.clicked.connect(fn)
                bar.addWidget(b)
            lay.addLayout(bar)
            lay.addWidget(sep())
            self.view = QPlainTextEdit()
            self.view.setReadOnly(True)
            self.view.setFont(mono_font(10))
            self.view.setMinimumHeight(min_height)
            self.view.setMaximumBlockCount(3000)
            self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.view.document().setDocumentMargin(12)
            lay.addWidget(self.view)

        def visible(self, lvl):
            if self.filter == "warn":
                return lvl in ("WARNING", "ERROR", "CRITICAL")
            if self.filter == "error":
                return lvl in ("ERROR", "CRITICAL")
            return True

        def fmt(self, e):
            t, lvl, msg = e
            name, color = self.LEVELS.get(lvl, (lvl, MUTED))
            return ('<span style="color:%s">%s</span>&nbsp;&nbsp;'
                    '<span style="color:%s">%s</span>&nbsp;&nbsp;'
                    '<span style="color:%s">%s</span>'
                    % (FAINT, time.strftime("%H:%M:%S", time.localtime(t)),
                       color, name.replace(" ", "&nbsp;") + "&nbsp;" * (5 - len(name)),
                       TEXT2, html.escape(msg)))

        def add(self, e):
            if self.visible(e[1]):
                sb = self.view.verticalScrollBar()
                at_end = sb.value() >= sb.maximum() - 4
                self.view.appendHtml(self.fmt(e))
                if at_end:
                    sb.setValue(sb.maximum())

        def set_filter(self, key):
            self.filter = key
            self.view.clear()
            for e in self.entries:
                if self.visible(e[1]):
                    self.view.appendHtml(self.fmt(e))

        def plain(self):
            return "\n".join("%s %-7s %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)),
                                             lvl, msg) for t, lvl, msg in self.entries
                             if self.visible(lvl))

        def copy(self):
            QGuiApplication.clipboard().setText(self.plain())

        def export(self):
            path, _ = QFileDialog.getSaveFileName(self, "Export log", "flex_discovery_log.txt",
                                                  "Text files (*.txt);;All files (*)")
            if path:
                try:
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(self.plain() + "\n")
                except OSError as e:
                    QMessageBox.warning(self, APP_NAME, "Could not write file:\n%s" % e)

        def clear(self):
            self.entries.clear()
            for v in LOG_VIEWS:
                v.view.clear()

    LOG_ENTRIES = collections.deque(maxlen=3000)
    LOG_VIEWS = []

    # ------------------------------------------------------------ helpers
    def run_bg(fn):
        threading.Thread(target=fn, daemon=True).start()

    def test_connection(tag, ip, port):
        def work():
            try:
                c = dict(SETTINGS, radio_ip=ip, radio_port=int(port))
                radio, ms = query_radio(c)
                text = "%s “%s” · %d ms" % (radio.get("model") or "?",
                                             radio.get("nickname") or "?", ms)
                bridge.test_done.emit(tag, True, text, (radio, ms))
            except Exception as e:
                bridge.test_done.emit(tag, False, str(e), None)
        run_bg(work)

    def broadcast_choices():
        items = [("All adapters · 255.255.255.255", "255.255.255.255")]
        for iface in QNetworkInterface.allInterfaces():
            flags = iface.flags()
            if not (flags & QNetworkInterface.InterfaceFlag.IsUp):
                continue
            if flags & QNetworkInterface.InterfaceFlag.IsLoopBack:
                continue
            for entry in iface.addressEntries():
                ip = entry.ip()
                if ip.protocol() != QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                    continue
                bc = entry.broadcast().toString()
                if not bc:
                    continue
                items.append(("%s · %s → %s" % (iface.humanReadableName(), ip.toString(), bc), bc))
        return items

    # ------------------------------------------------------------ dialogs
    class PacketDialog(QDialog):
        def __init__(self, parent, payload, pkt):
            super().__init__(parent)
            self.setWindowTitle("Discovery packet")
            self.resize(760, 560)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(20, 20, 20, 20)
            lay.setSpacing(12)
            lay.addWidget(label("Discovery packet", "h2"))
            lay.addWidget(label("%d bytes · VITA-49 · stream 0x800 · class 0x534CFFFF" % len(pkt), "muted"))
            box = QFrame()
            box.setObjectName("card")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            view = QPlainTextEdit()
            view.setReadOnly(True)
            view.setFont(mono_font(10))
            view.setStyleSheet("background:%s;" % SURF)
            view.document().setDocumentMargin(12)
            view.setPlainText("PAYLOAD\n" + payload.replace(" ", "\n") + "\n\nHEX\n" + hexdump(pkt))
            bl.addWidget(view)
            lay.addWidget(box, 1)
            row = QHBoxLayout()
            row.addStretch(1)
            b1 = QPushButton("Copy hex")
            b1.clicked.connect(lambda: QGuiApplication.clipboard().setText(pkt.hex()))
            b2 = QPushButton("Copy payload")
            b2.clicked.connect(lambda: QGuiApplication.clipboard().setText(payload))
            b3 = QPushButton("Close")
            b3.setObjectName("primary")
            b3.clicked.connect(self.accept)
            for b in (b1, b2, b3):
                row.addWidget(b)
            lay.addLayout(row)

    class SetupDialog(QDialog):
        def __init__(self, ip="", port=4992):
            super().__init__()
            self.setWindowTitle("%s – Setup" % APP_NAME)
            self.setWindowIcon(app_icon()[0])
            self.setFixedWidth(520)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(28, 26, 28, 26)
            lay.setSpacing(16)
            lay.addWidget(label("WELCOME", "eyebrow"))
            t = label("Where is your radio?", "h1")
            lay.addWidget(t)
            lay.addWidget(label("Enter the address at which the FlexRadio is reachable through "
                                "your VPN. You can change it later in Settings.", "muted", wrap=True))
            row = QHBoxLayout()
            row.setSpacing(12)
            self.ip = QLineEdit(ip)
            self.ip.setPlaceholderText("e.g. 192.168.0.118")
            self.ip.setFont(mono_font(11))
            self.port = QLineEdit(str(port))
            self.port.setFont(mono_font(11))
            row.addLayout(field("Radio IP address", self.ip), 3)
            row.addLayout(field("Port", self.port), 1)
            lay.addLayout(row)
            self.banner = QFrame()
            self.banner.setObjectName("banner")
            bl = QHBoxLayout(self.banner)
            bl.setContentsMargins(12, 10, 12, 10)
            self.banner_text = label("", wrap=True)
            bl.addWidget(self.banner_text)
            self.banner.hide()
            lay.addWidget(self.banner)
            btns = QHBoxLayout()
            self.test = QPushButton("Test connection")
            self.test.setObjectName("tall")
            self.test.clicked.connect(self.do_test)
            ok = QPushButton("Save && start")
            ok.setObjectName("primary")
            ok.setDefault(True)
            ok.clicked.connect(self.do_ok)
            btns.addWidget(self.test)
            btns.addStretch(1)
            btns.addWidget(ok)
            lay.addSpacing(4)
            lay.addLayout(btns)
            bridge.test_done.connect(self.on_test)

        def values(self):
            ip = self.ip.text().strip()
            p = self.port.text().strip()
            if not valid_ip(ip):
                return None, "Please enter a valid IPv4 address, e.g. 192.168.0.118."
            if not (p.isdigit() and 0 < int(p) < 65536):
                return None, "Please enter a port between 1 and 65535."
            return (ip, int(p)), ""

        def show_banner(self, ok, text):
            restyle(self.banner, "banner" if ok else "bannerbad")
            self.banner_text.setText(text)
            self.banner.show()

        def do_test(self):
            v, err = self.values()
            if not v:
                self.show_banner(False, err)
                return
            self.test.setEnabled(False)
            self.test.setText("Testing …")
            test_connection("setup", *v)

        def on_test(self, tag, ok, text, data):
            if tag != "setup":
                return
            self.test.setEnabled(True)
            self.test.setText("Test connection")
            self.show_banner(ok, ("Radio found: " + text) if ok else ("Not reachable: " + text))

        def do_ok(self):
            v, err = self.values()
            if not v:
                self.show_banner(False, err)
                return
            self.result_values = v
            self.accept()

    # ------------------------------------------------------------ main window
    class MainWindow(QMainWindow):
        def __init__(self, cfg_path, c):
            super().__init__()
            self.cfg_path = cfg_path
            self.c = c
            self.engine = None
            self.listen_sock = None
            self.dirty = False
            self.loading = False
            self.radio_cache = None
            self.setWindowTitle(APP_NAME)
            self.setWindowIcon(app_icon()[0])
            self.resize(1240, 900)
            self.setMinimumSize(980, 700)

            root = QWidget()
            self.setCentralWidget(root)
            v = QVBoxLayout(root)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(0)
            v.addWidget(self.build_header())
            body = QHBoxLayout()
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(0)
            body.addWidget(self.build_nav())
            self.pages = QStackedWidget()
            self.pages.addWidget(self.scroll(self.build_dashboard()))
            self.pages.addWidget(self.scroll(self.build_tools()))
            self.pages.addWidget(self.build_log_page())
            self.pages.addWidget(self.scroll(self.build_settings()))
            body.addWidget(self.pages, 1)
            v.addLayout(body, 1)
            v.addWidget(self.build_footer())

            bridge.log.connect(self.on_log)
            bridge.test_done.connect(self.on_test)
            bridge.mtu_progress.connect(self.on_mtu_progress)
            bridge.mtu_done.connect(self.on_mtu_done)
            bridge.listen_packet.connect(self.on_listen_packet)
            bridge.listen_stopped.connect(self.on_listen_stopped)

            self.load_settings_fields()
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self.timer.start(500)
            if self.c["start_on_launch"]:
                QTimer.singleShot(200, self.start_engine)
            self.refresh()

        # ---------- layout pieces
        def scroll(self, w):
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setFrameShape(QFrame.Shape.NoFrame)
            sa.setWidget(w)
            return sa

        def build_header(self):
            h = QFrame()
            h.setObjectName("header")
            lay = QHBoxLayout(h)
            lay.setContentsMargins(24, 16, 24, 16)
            lay.setSpacing(12)
            logo = QLabel()
            logo.setPixmap(app_icon(36)[1])
            logo.setFixedSize(36, 36)
            lay.addWidget(logo)
            tv = QVBoxLayout()
            tv.setSpacing(0)
            tv.addWidget(label("FLEX DISCOVERY", "brand"))
            tv.addWidget(label("Discovery relay for layer-3 VPNs", "muted"))
            lay.addLayout(tv)
            lay.addSpacing(14)
            self.pill = QLabel("STOPPED")
            self.pill.setMinimumHeight(28)
            lay.addWidget(self.pill)
            lay.addStretch(1)

            segbox = QFrame()
            segbox.setObjectName("segbox")
            sl = QHBoxLayout(segbox)
            sl.setContentsMargins(3, 3, 3, 3)
            sl.setSpacing(2)
            self.mode_group = QButtonGroup(self)
            self.seg_once = QPushButton("Fetch once")
            self.seg_watch = QPushButton("Watch")
            for b, mode in ((self.seg_once, "once"), (self.seg_watch, "watch")):
                b.setObjectName("seg")
                b.setCheckable(True)
                b.clicked.connect(lambda _=False, m=mode: self.set_mode(m))
                self.mode_group.addButton(b)
                sl.addWidget(b)
            self.seg_once.setToolTip("Connect once, then broadcast from memory")
            self.seg_watch.setToolTip("Keep one connection, pause while SmartSDR is connected")
            lay.addWidget(segbox)

            self.btn_restart = QPushButton("  Restart")
            self.btn_restart.setObjectName("tall")
            self.btn_restart.setToolTip("Fetch radio data again and restart broadcasting")
            self.btn_restart.clicked.connect(self.restart_engine)
            lay.addWidget(self.btn_restart)
            self.btn_start = QPushButton("Start")
            self.btn_start.setObjectName("primary")
            self.btn_start.setMinimumWidth(100)
            self.btn_start.clicked.connect(self.toggle_engine)
            lay.addWidget(self.btn_start)
            return h

        def build_nav(self):
            nav = QFrame()
            nav.setObjectName("nav")
            nav.setFixedWidth(210)
            lay = QVBoxLayout(nav)
            lay.setContentsMargins(12, 16, 12, 16)
            lay.setSpacing(4)
            self.nav_group = QButtonGroup(self)
            self.nav_buttons = []
            for i, text in enumerate(("Dashboard", "Tools", "Log", "Settings")):
                b = QPushButton(text)
                b.setObjectName("nav")
                b.setCheckable(True)
                b.setChecked(i == 0)
                b.clicked.connect(lambda _=False, n=i: self.goto(n))
                self.nav_group.addButton(b)
                self.nav_buttons.append(b)
                lay.addWidget(b)
            lay.addStretch(1)
            info = label("v%s\n%s %s" % (APP_VERSION, platform.system(), platform.release()), "muted")
            lay.addWidget(info)
            return nav

        def goto(self, n):
            self.nav_buttons[n].setChecked(True)
            self.pages.setCurrentIndex(n)

        def build_footer(self):
            f = QFrame()
            f.setObjectName("footer")
            f.setFixedHeight(30)
            lay = QHBoxLayout(f)
            lay.setContentsMargins(16, 0, 16, 0)
            lay.setSpacing(20)
            self.foot_dot = dot(LIME, 6)
            self.foot_mode = QLabel("")
            self.foot_cfg = QLabel("Config: %s" % self.cfg_path)
            lay.addWidget(self.foot_dot)
            lay.addWidget(self.foot_mode)
            lay.addWidget(self.foot_cfg)
            lay.addStretch(1)
            self.foot_dirty = QLabel("")
            self.foot_dirty.setStyleSheet("color:%s;" % AMBER)
            lay.addWidget(self.foot_dirty)
            lay.addWidget(QLabel("v%s" % APP_VERSION))
            return f

        def stat_card(self, caps, value_name="stat"):
            f, lay = card()
            lay.setSpacing(4)
            lay.addWidget(label(caps, "caps"))
            val = label("—", value_name, mono=(value_name != "plain"), size=18)
            if value_name == "plain":
                val.setStyleSheet("font-size:18px; font-weight:600;")
            sub = label("", "muted")
            lay.addWidget(val)
            lay.addWidget(sub)
            return f, val, sub

        def build_dashboard(self):
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(24, 20, 24, 24)
            lay.setSpacing(16)

            grid = QGridLayout()
            grid.setSpacing(12)
            c1, self.st_sent, self.st_sent_sub = self.stat_card("PACKETS SENT", "statlime")
            c2, self.st_up, self.st_up_sub = self.stat_card("UPTIME")
            c3, self.st_link, self.st_link_sub = self.stat_card("RADIO LINK")
            c4, self.st_sdr, self.st_sdr_sub = self.stat_card("SMARTSDR", "plain")
            for i, cw in enumerate((c1, c2, c3, c4)):
                grid.addWidget(cw, 0, i)
                grid.setColumnStretch(i, 1)
            lay.addLayout(grid)

            row = QHBoxLayout()
            row.setSpacing(16)
            # radio card
            rc, rl = card()
            hdr = QHBoxLayout()
            hdr.addWidget(label("Radio", "h2"))
            hdr.addStretch(1)
            b = QPushButton("Fetch again")
            b.setObjectName("small")
            b.setToolTip("Restart: connect to the radio once more and refresh its data")
            b.clicked.connect(self.restart_engine)
            hdr.addWidget(b)
            rl.addLayout(hdr)
            nm = QHBoxLayout()
            self.r_model = label("—", "big")
            self.r_nick = label("", "muted")
            self.r_nick.setStyleSheet("font-size:14px;")
            nm.addWidget(self.r_model)
            nm.addSpacing(8)
            nm.addWidget(self.r_nick)
            nm.addStretch(1)
            rl.addLayout(nm)
            g = QGridLayout()
            g.setHorizontalSpacing(16)
            g.setVerticalSpacing(10)
            self.r_vals = {}
            for i, (key, cap) in enumerate((("addr", "ADDRESS"), ("fw", "FIRMWARE"),
                                            ("serial", "SERIAL"), ("call", "CALLSIGN"),
                                            ("lic", "LICENSE"), ("fetched", "DATA FETCHED"))):
                box = QVBoxLayout()
                box.setSpacing(2)
                box.addWidget(label(cap, "caps"))
                val = label("—", mono=True, size=10)
                box.addWidget(val)
                self.r_vals[key] = val
                g.addLayout(box, i // 2, i % 2)
            g.setColumnStretch(0, 1)
            g.setColumnStretch(1, 1)
            rl.addLayout(g)
            rl.addStretch(1)
            row.addWidget(rc, 1)

            # broadcast card
            bc, bl = card()
            hdr = QHBoxLayout()
            hdr.addWidget(label("Broadcast", "h2"))
            hdr.addStretch(1)
            self.b_target = label("", "muted", mono=True, size=9)
            hdr.addWidget(self.b_target)
            bl.addLayout(hdr)
            self.bars = ActivityBars()
            bl.addWidget(self.bars)
            self.b_sub = label("Last 60 s", "muted")
            bl.addWidget(self.b_sub)
            bl.addStretch(1)
            brow = QHBoxLayout()
            brow.setSpacing(8)
            b1 = QPushButton("Show packet")
            b1.clicked.connect(self.show_packet)
            b2 = QPushButton("Copy hex")
            b2.clicked.connect(self.copy_hex)
            self.btn_listen_dash = QPushButton("Listen on network")
            self.btn_listen_dash.clicked.connect(self.toggle_listen)
            for x in (b1, b2, self.btn_listen_dash):
                brow.addWidget(x)
            brow.addStretch(1)
            bl.addLayout(brow)
            row.addWidget(bc, 1)
            lay.addLayout(row)

            # tools
            tc, tl = card()
            tl.addWidget(label("Tools", "h2"))
            tg = QGridLayout()
            tg.setSpacing(12)
            self.tiles_test, self.tiles_mtu = [], []
            t1 = Tile("Test connection", "TCP %s · not tested yet" % self.c["radio_port"])
            t1.clicked.connect(self.run_test)
            t2 = Tile("MTU check", "Finds the path MTU for panadapter / waterfall", AMBER)
            t2.clicked.connect(self.run_mtu)
            t3 = Tile("Open config file", CONFIG_NAME)
            t3.clicked.connect(self.open_config)
            self.tiles_test.append(t1)
            self.tiles_mtu.append(t2)
            for i, t in enumerate((t1, t2, t3)):
                tg.addWidget(t, 0, i)
                tg.setColumnStretch(i, 1)
            tl.addLayout(tg)
            lay.addWidget(tc)

            lv = LogView(LOG_ENTRIES, "Log", 170)
            LOG_VIEWS.append(lv)
            lay.addWidget(lv, 1)
            return w

        def build_tools(self):
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(24, 20, 24, 24)
            lay.setSpacing(16)
            lay.addWidget(label("Tools", "h1"))

            g = QGridLayout()
            g.setSpacing(12)
            t1 = Tile("Test connection", "Connects once to the radio API and reads its data")
            t1.clicked.connect(self.run_test)
            t2 = Tile("MTU check", "Finds the largest packet that passes the VPN unfragmented", AMBER)
            t2.clicked.connect(self.run_mtu)
            self.tile_listen = Tile("Listen on network",
                                    "Shows discovery packets arriving on UDP %d" % self.c["discovery_port"])
            self.tile_listen.clicked.connect(self.toggle_listen)
            t4 = Tile("Show packet", "Payload and hex dump of the packet being sent")
            t4.clicked.connect(self.show_packet)
            t5 = Tile("Open config file", CONFIG_NAME)
            t5.clicked.connect(self.open_config)
            t6 = Tile("Open folder", "Folder with config and log file")
            t6.clicked.connect(self.open_folder)
            self.tiles_test.append(t1)
            self.tiles_mtu.append(t2)
            for i, t in enumerate((t1, t2, self.tile_listen, t4, t5, t6)):
                g.addWidget(t, i // 3, i % 3)
            for i in range(3):
                g.setColumnStretch(i, 1)
            lay.addLayout(g)

            oc, ol = card()
            hdr = QHBoxLayout()
            hdr.addWidget(label("Output", "h2"))
            hdr.addStretch(1)
            b = QPushButton("Copy")
            b.setObjectName("small")
            b.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.out.toPlainText()))
            b2 = QPushButton("Clear")
            b2.setObjectName("small")
            b2.clicked.connect(lambda: self.out.clear())
            hdr.addWidget(b)
            hdr.addWidget(b2)
            ol.addLayout(hdr)
            self.out = QPlainTextEdit()
            self.out.setReadOnly(True)
            self.out.setFont(mono_font(10))
            self.out.setMinimumHeight(260)
            self.out.setPlaceholderText("Results of the tools appear here.")
            ol.addWidget(self.out)
            lay.addWidget(oc, 1)

            hint = label("Tip: if audio works but panadapter and waterfall stay empty, run the "
                         "MTU check and lower the MTU in SmartSDR under Settings › Radio Setup › "
                         "Network › Advanced.", "muted", wrap=True)
            lay.addWidget(hint)
            return w

        def build_log_page(self):
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(24, 20, 24, 24)
            lay.setSpacing(16)
            lv = LogView(LOG_ENTRIES, "Log", 300)
            LOG_VIEWS.append(lv)
            lay.addWidget(lv, 1)
            return w

        def build_settings(self):
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(24, 20, 24, 24)
            lay.setSpacing(16)
            top = QHBoxLayout()
            top.addWidget(label("Settings", "h1"))
            top.addStretch(1)
            top.addWidget(label("Saved to %s" % CONFIG_NAME, "muted"))
            lay.addLayout(top)

            row1 = QHBoxLayout()
            row1.setSpacing(16)
            # radio
            rc, rl = card()
            rl.addWidget(label("Radio", "h2"))
            r = QHBoxLayout()
            r.setSpacing(12)
            self.f_ip = QLineEdit()
            self.f_ip.setFont(mono_font(11))
            self.f_ip.setPlaceholderText("e.g. 192.168.0.118")
            self.f_port = QLineEdit()
            self.f_port.setFont(mono_font(11))
            r.addLayout(field("IP address", self.f_ip), 3)
            r.addLayout(field("Port", self.f_port), 1)
            rl.addLayout(r)
            tr = QHBoxLayout()
            self.btn_test_settings = QPushButton("Test connection")
            self.btn_test_settings.clicked.connect(self.run_test_settings)
            self.lbl_test_settings = label("", "muted")
            tr.addWidget(self.btn_test_settings)
            tr.addSpacing(8)
            tr.addWidget(self.lbl_test_settings, 1)
            rl.addLayout(tr)
            rl.addWidget(sep())
            rl.addWidget(label("Mode", "muted"))
            self.f_once = QRadioButton("Fetch once — connect once, then broadcast from memory")
            self.f_watch = QRadioButton("Watch — keep one connection, pause while SmartSDR is connected")
            self.f_mode_group = QButtonGroup(self)
            self.f_mode_group.addButton(self.f_once)
            self.f_mode_group.addButton(self.f_watch)
            rl.addWidget(self.f_once)
            rl.addWidget(self.f_watch)
            rl.addStretch(1)
            row1.addWidget(rc, 1)
            # broadcast
            bc, bl = card()
            bl.addWidget(label("Broadcast", "h2"))
            self.f_adapter = QComboBox()
            bl.addLayout(field("Network adapter", self.f_adapter))
            r2 = QHBoxLayout()
            r2.setSpacing(12)
            self.f_dport = QLineEdit()
            self.f_dport.setFont(mono_font(11))
            self.f_interval = QLineEdit()
            self.f_interval.setFont(mono_font(11))
            r2.addLayout(field("Discovery port", self.f_dport), 1)
            r2.addLayout(field("Interval (s)", self.f_interval), 1)
            bl.addLayout(r2)
            bl.addWidget(sep())
            r3 = QHBoxLayout()
            r3.setSpacing(12)
            self.f_license = QLineEdit()
            self.f_license.setFont(mono_font(11))
            self.f_license.setPlaceholderText("00-1C-2D-xx-xx-xx")
            self.f_licver = QComboBox()
            self.f_licver.addItems(["Auto", "v3", "v4"])
            r3.addLayout(field("Radio license ID (MAC)", self.f_license), 2)
            r3.addLayout(field("License", self.f_licver), 1)
            bl.addLayout(r3)
            bl.addStretch(1)
            row1.addWidget(bc, 1)
            lay.addLayout(row1)

            row2 = QHBoxLayout()
            row2.setSpacing(16)
            mc, ml = card()
            mh = QHBoxLayout()
            mh.addWidget(label("Manual radio data", "h2"))
            mh.addStretch(1)
            self.f_noapi = QCheckBox("Don’t query radio")
            mh.addWidget(self.f_noapi)
            ml.addLayout(mh)
            ml.addWidget(label("Only if the radio’s API is not reachable. The values below are "
                               "then broadcast as they are.", "muted", wrap=True))
            mg = QGridLayout()
            mg.setSpacing(10)
            self.f_manual = {}
            for i, (k, ph) in enumerate((("model", "Model, e.g. FLEX-6600"), ("serial", "Serial"),
                                         ("version", "Firmware version"), ("nickname", "Nickname"),
                                         ("callsign", "Callsign"))):
                e = QLineEdit()
                e.setPlaceholderText(ph)
                self.f_manual[k] = e
                mg.addWidget(e, i // 2, i % 2)
            ml.addLayout(mg)
            self.f_noapi.toggled.connect(self.update_manual_enabled)
            row2.addWidget(mc, 1)

            ac, al = card()
            al.addWidget(label("Application", "h2"))
            self.f_autostart = QCheckBox("Start broadcasting when the app opens")
            self.f_logfile = QCheckBox("Write log file (%s)" % LOG_NAME)
            al.addWidget(self.f_autostart)
            al.addWidget(self.f_logfile)
            al.addStretch(1)
            row2.addWidget(ac, 1)
            lay.addLayout(row2)

            br = QHBoxLayout()
            br.setSpacing(10)
            reset = QPushButton("Reset to defaults")
            reset.setObjectName("flat")
            reset.clicked.connect(self.reset_settings)
            cancel = QPushButton("Cancel")
            cancel.setObjectName("tall")
            cancel.clicked.connect(self.cancel_settings)
            save = QPushButton("Save && restart")
            save.setObjectName("primary")
            save.clicked.connect(self.save_settings)
            br.addWidget(reset)
            br.addStretch(1)
            br.addWidget(cancel)
            br.addWidget(save)
            lay.addLayout(br)
            lay.addStretch(1)

            for e in [self.f_ip, self.f_port, self.f_dport, self.f_interval, self.f_license] + \
                    list(self.f_manual.values()):
                e.textChanged.connect(self.mark_dirty)
            for cb in (self.f_noapi, self.f_autostart, self.f_logfile, self.f_once, self.f_watch):
                cb.toggled.connect(self.mark_dirty)
            self.f_adapter.currentIndexChanged.connect(self.mark_dirty)
            self.f_licver.currentIndexChanged.connect(self.mark_dirty)
            return w

        # ---------- settings handling
        def load_settings_fields(self, c=None):
            c = c or self.c
            self.loading = True
            self.f_ip.setText(c["radio_ip"])
            self.f_port.setText(str(c["radio_port"]))
            (self.f_watch if c["mode"] == "watch" else self.f_once).setChecked(True)
            self.f_adapter.clear()
            choices = broadcast_choices()
            if c["broadcast_address"] not in [b for _, b in choices]:
                choices.append(("Custom · %s" % c["broadcast_address"], c["broadcast_address"]))
            for text, bcast in choices:
                self.f_adapter.addItem(text, bcast)
            self.f_adapter.setCurrentIndex([b for _, b in choices].index(c["broadcast_address"]))
            self.f_dport.setText(str(c["discovery_port"]))
            self.f_interval.setText(str(c["broadcast_interval"]))
            self.f_license.setText(c["radio_license_id"])
            lv = c["max_licensed_version"]
            self.f_licver.setCurrentIndex({"": 0, "v3": 1, "v4": 2}.get(lv, 0))
            self.f_noapi.setChecked(bool(c["no_api"]))
            for k, e in self.f_manual.items():
                e.setText(c[k])
            self.f_autostart.setChecked(bool(c["start_on_launch"]))
            self.f_logfile.setChecked(bool(c["log_file"]))
            self.update_manual_enabled()
            self.loading = False
            self.set_dirty(False)

        def update_manual_enabled(self):
            for e in self.f_manual.values():
                e.setEnabled(self.f_noapi.isChecked())

        def mark_dirty(self, *_):
            if not self.loading:
                self.set_dirty(True)

        def set_dirty(self, d):
            self.dirty = d
            self.foot_dirty.setText("● Unsaved changes" if d else "")

        def collect_settings(self):
            c = dict(self.c)
            ip = self.f_ip.text().strip()
            noapi = self.f_noapi.isChecked()
            if not valid_ip(ip):
                return None, "Please enter a valid radio IP address."
            for name, txt in (("Port", self.f_port.text()), ("Discovery port", self.f_dport.text())):
                if not (txt.strip().isdigit() and 0 < int(txt) < 65536):
                    return None, "%s must be a number between 1 and 65535." % name
            try:
                interval = float(self.f_interval.text().replace(",", "."))
                if not 0.2 <= interval <= 60:
                    raise ValueError
            except ValueError:
                return None, "Interval must be a number between 0.2 and 60 seconds."
            if noapi and not (self.f_manual["model"].text().strip() and
                              self.f_manual["serial"].text().strip()):
                return None, "Manual mode needs at least model and serial."
            c.update({
                "radio_ip": ip,
                "radio_port": int(self.f_port.text()),
                "mode": "watch" if self.f_watch.isChecked() else "once",
                "broadcast_address": self.f_adapter.currentData() or "255.255.255.255",
                "discovery_port": int(self.f_dport.text()),
                "broadcast_interval": interval,
                "radio_license_id": self.f_license.text().strip(),
                "max_licensed_version": ["", "v3", "v4"][self.f_licver.currentIndex()],
                "no_api": noapi,
                "start_on_launch": self.f_autostart.isChecked(),
                "log_file": self.f_logfile.isChecked(),
            })
            for k, e in self.f_manual.items():
                c[k] = e.text().strip()
            return c, ""

        def save_settings(self):
            c, err = self.collect_settings()
            if not c:
                QMessageBox.warning(self, APP_NAME, err)
                return
            try:
                write_config(self.cfg_path, c)
            except OSError as e:
                QMessageBox.warning(self, APP_NAME, "Could not save %s:\n%s" % (self.cfg_path, e))
                return
            self.c = c
            setup_file_log(self.cfg_path, c["log_file"])
            self.set_dirty(False)
            LOG.info("Settings saved to %s", self.cfg_path)
            self.restart_engine(force_start=True)
            self.goto(0)

        def cancel_settings(self):
            self.load_settings_fields()

        def reset_settings(self):
            d = dict(SETTINGS, radio_ip=self.f_ip.text().strip(),
                     radio_port=SETTINGS["radio_port"])
            self.load_settings_fields(d)
            self.set_dirty(True)

        def set_mode(self, mode):
            if mode == self.c["mode"]:
                return
            self.c["mode"] = mode
            try:
                write_config(self.cfg_path, self.c)
            except OSError as e:
                LOG.error("Could not save config: %s", e)
            self.loading = True
            (self.f_watch if mode == "watch" else self.f_once).setChecked(True)
            self.loading = False
            LOG.info("Mode changed to %s", "Watch" if mode == "watch" else "Fetch once")
            if self.engine and self.engine.running:
                self.restart_engine()
            self.refresh()

        # ---------- engine control
        def start_engine(self):
            if self.engine and self.engine.running:
                return
            if not valid_ip(self.c["radio_ip"]) and not self.c["no_api"]:
                QMessageBox.warning(self, APP_NAME, "Please set the radio IP address in Settings.")
                self.goto(3)
                return
            self.engine = FlexDiscovery(dict(self.c))
            LOG.info("Starting: radio %s:%s -> broadcast %s:%s (%s)", self.c["radio_ip"],
                     self.c["radio_port"], self.c["broadcast_address"], self.c["discovery_port"],
                     "Watch" if self.c["mode"] == "watch" else "Fetch once")
            self.engine.start(once=(self.c["mode"] == "once"))
            self.refresh()

        def stop_engine(self):
            if self.engine and self.engine.running:
                eng = self.engine
                eng.stop()
                LOG.info("Stopped")
            self.refresh()

        def toggle_engine(self):
            if self.engine and self.engine.running:
                self.stop_engine()
            else:
                self.start_engine()

        def restart_engine(self, force_start=False):
            was = bool(self.engine and self.engine.running)
            self.stop_engine()
            if was or force_start:
                self.start_engine()

        # ---------- periodic refresh
        def refresh(self):
            e = self.engine
            running = bool(e and e.running)
            if running:
                with e.lock:
                    radio = e.radio
                    online = e.online
                    clients = dict(e.gui_clients)
                    sent = e.sent
                    times = list(e.send_times)
                    size = e.packet_size
                    err = e.last_error
                if radio:
                    self.radio_cache = (radio, e.fetched_at, e.latency_ms)
                if clients:
                    state, color = "PAUSED · SMARTSDR CONNECTED", AMBER
                elif online and radio:
                    state, color = "BROADCASTING", LIME
                elif err:
                    state, color = "RADIO NOT REACHABLE", RED
                else:
                    state, color = "CONNECTING", AMBER
            else:
                radio, online, clients, sent, times, size, err = None, False, {}, 0, [], 0, ""
                state, color = "STOPPED", FAINT

            rgb = QColor(color)
            self.pill.setText("  ●  " + state + "  ")
            self.pill.setStyleSheet(
                "color:%s; font-size:12px; font-weight:600; letter-spacing:1px; padding:0 6px;"
                "background: rgba(%d,%d,%d,0.10); border:1px solid rgba(%d,%d,%d,0.40);"
                "border-radius:14px;" % (color, rgb.red(), rgb.green(), rgb.blue(),
                                         rgb.red(), rgb.green(), rgb.blue()))
            if running:
                if self.btn_start.objectName() != "danger":
                    self.btn_start.setText("■  Stop")
                    restyle(self.btn_start, "danger")
            elif self.btn_start.objectName() != "primary":
                self.btn_start.setText("▶  Start")
                restyle(self.btn_start, "primary")
            elif self.btn_start.text() == "Start":
                self.btn_start.setText("▶  Start")
            self.btn_restart.setEnabled(running)
            self.seg_watch.setChecked(self.c["mode"] == "watch")
            self.seg_once.setChecked(self.c["mode"] != "watch")
            self.foot_mode.setText("Mode: %s" % ("Watch" if self.c["mode"] == "watch" else "Fetch once"))
            self.foot_dot.setStyleSheet("background:%s; border-radius:3px;" % color)

            # stats
            self.st_sent.setText("{:,}".format(sent) if running else "—")
            self.st_sent_sub.setText("every %s s" % self.c["broadcast_interval"])
            if running and e.started_at:
                up = int(time.time() - e.started_at)
                self.st_up.setText("%02d:%02d:%02d" % (up // 3600, up % 3600 // 60, up % 60))
                self.st_up_sub.setText("since " + time.strftime("%H:%M:%S", time.localtime(e.started_at)))
            else:
                self.st_up.setText("—")
                self.st_up_sub.setText("not running")
            lat = self.radio_cache[2] if self.radio_cache else None
            if running and err and not online:
                self.st_link.setText("—")
                self.st_link_sub.setText("not reachable")
            elif lat is not None:
                self.st_link.setText("%d ms" % lat)
                self.st_link_sub.setText("TCP %s reachable" % self.c["radio_port"])
            else:
                self.st_link.setText("—")
                self.st_link_sub.setText("not tested yet")
            if self.c["mode"] == "watch" and running:
                if clients:
                    self.st_sdr.setText("Connected")
                    self.st_sdr_sub.setText(", ".join(clients.values()))
                else:
                    self.st_sdr.setText("Not connected")
                    self.st_sdr_sub.setText("monitored (Watch mode)")
            else:
                self.st_sdr.setText("Not monitored")
                self.st_sdr_sub.setText("only in Watch mode")

            # radio card
            rc = self.radio_cache
            if rc:
                r, fetched, _ = rc
                self.r_model.setText(r.get("model") or "?")
                self.r_nick.setText("“%s”" % r["nickname"] if r.get("nickname") else "")
                self.r_vals["fw"].setText(r.get("version") or "—")
                self.r_vals["serial"].setText(r.get("serial") or "—")
                self.r_vals["call"].setText(r.get("callsign") or "—")
                self.r_vals["lic"].setText(licensed_version(r, self.c))
                self.r_vals["fetched"].setText(
                    time.strftime("%H:%M:%S", time.localtime(fetched)) if fetched else "—")
            self.r_vals["addr"].setText("%s:%s" % (self.c["radio_ip"] or "—", self.c["radio_port"]))

            self.b_target.setText("%s:%s" % (self.c["broadcast_address"], self.c["discovery_port"]))
            self.bars.set_times(times)
            if clients:
                self.b_sub.setText("Paused while SmartSDR is connected")
            elif size:
                self.b_sub.setText("Last 60 s · one packet every %s s · %d bytes"
                                   % (self.c["broadcast_interval"], size))
            else:
                self.b_sub.setText("Last 60 s")

        # ---------- log
        def on_log(self, t, lvl, msg):
            if lvl == "INFO" and msg.startswith("Discovery sent"):
                lvl = "OK"
            ent = (t, lvl, msg)
            LOG_ENTRIES.append(ent)
            for v in LOG_VIEWS:
                v.add(ent)

        def tool_out(self, text):
            self.out.appendPlainText(time.strftime("%H:%M:%S  ") + text)

        # ---------- tools
        def run_test(self):
            if not valid_ip(self.c["radio_ip"]):
                QMessageBox.warning(self, APP_NAME, "Please set the radio IP address in Settings.")
                return
            for t in self.tiles_test:
                t.set_state("Testing %s:%s …" % (self.c["radio_ip"], self.c["radio_port"]), AMBER)
            self.tool_out("Test connection to %s:%s ..." % (self.c["radio_ip"], self.c["radio_port"]))
            test_connection("main", self.c["radio_ip"], self.c["radio_port"])

        def run_test_settings(self):
            ip = self.f_ip.text().strip()
            p = self.f_port.text().strip()
            if not valid_ip(ip) or not (p.isdigit() and 0 < int(p) < 65536):
                self.lbl_test_settings.setText("Enter a valid IP and port first.")
                self.lbl_test_settings.setStyleSheet("color:%s;" % RED)
                return
            self.btn_test_settings.setEnabled(False)
            self.lbl_test_settings.setText("Testing …")
            self.lbl_test_settings.setStyleSheet("color:%s;" % MUTED)
            test_connection("settings", ip, int(p))

        def on_test(self, tag, ok, text, data):
            if tag == "main":
                for t in self.tiles_test:
                    t.set_state(("OK · " + text) if ok else ("Failed · " + text), LIME if ok else RED)
                self.tool_out(("Reachable: " + text) if ok else ("Not reachable: " + text))
                if ok and data:
                    radio, ms = data
                    fetched = self.radio_cache[1] if self.radio_cache else None
                    if self.radio_cache is None:
                        self.radio_cache = (radio, time.time(), ms)
                    else:
                        self.radio_cache = (self.radio_cache[0], fetched, ms)
                    LOG.info("Connection test OK: %s", text)
                else:
                    LOG.warning("Connection test failed: %s", text)
            elif tag == "settings":
                self.btn_test_settings.setEnabled(True)
                self.lbl_test_settings.setText(("● Reachable · " + text) if ok else ("● " + text))
                self.lbl_test_settings.setStyleSheet("color:%s;" % (LIME if ok else RED))

        def run_mtu(self):
            if not valid_ip(self.c["radio_ip"]):
                QMessageBox.warning(self, APP_NAME, "Please set the radio IP address in Settings.")
                return
            for t in self.tiles_mtu:
                t.set_state("Measuring … (takes up to a minute)", AMBER)
                t.setEnabled(False)
            self.goto(1)
            self.tool_out("MTU check to %s ..." % self.c["radio_ip"])
            ip = self.c["radio_ip"]

            def work():
                ok, mtu, msg = mtu_probe(ip, progress=bridge.mtu_progress.emit)
                bridge.mtu_done.emit(ok, msg)
            run_bg(work)

        def on_mtu_progress(self, text):
            self.tool_out(text)

        def on_mtu_done(self, ok, msg):
            for t in self.tiles_mtu:
                t.setEnabled(True)
                t.set_state(msg if ok else "Failed · see Tools output", LIME if ok else RED)
            self.tool_out(msg)
            (LOG.info if ok else LOG.warning)("MTU check: %s", msg)

        def toggle_listen(self):
            if self.listen_sock is not None:
                s, self.listen_sock = self.listen_sock, None
                try:
                    s.close()
                except OSError:
                    pass
                return
            port = int(self.c["discovery_port"])
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("", port))
                s.settimeout(1.0)
            except OSError as e:
                QMessageBox.warning(self, APP_NAME, "Cannot listen on UDP %d:\n%s" % (port, e))
                return
            self.listen_sock = s
            for b in (self.btn_listen_dash,):
                b.setText("Stop listening")
            self.tile_listen.set_state("Listening on UDP %d … click to stop" % port, LIME)
            self.tool_out("Listening on UDP %d ..." % port)
            self.goto(1)

            def work():
                while self.listen_sock is s:
                    try:
                        data, addr = s.recvfrom(8192)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    bridge.listen_packet.emit("%s  %s" % (addr[0], describe_packet(data)))
                bridge.listen_stopped.emit("Stopped listening")
            run_bg(work)

        def on_listen_packet(self, text):
            self.tool_out(text)

        def on_listen_stopped(self, text):
            self.btn_listen_dash.setText("Listen on network")
            self.tile_listen.set_state("Shows discovery packets arriving on UDP %d"
                                       % self.c["discovery_port"], FAINT)
            self.tool_out(text)

        def show_packet(self):
            payload, pkt = (self.engine.current_packet() if self.engine else (None, None))
            if not payload and self.radio_cache:
                payload = make_payload(self.radio_cache[0], self.c)
                pkt = build_packet(payload, 0)
            if not payload:
                QMessageBox.information(self, APP_NAME, "No radio data yet. Start broadcasting "
                                        "or run “Test connection” first.")
                return
            PacketDialog(self, payload, pkt).exec()

        def copy_hex(self):
            payload, pkt = (self.engine.current_packet() if self.engine else (None, None))
            if pkt:
                QGuiApplication.clipboard().setText(pkt.hex())
                LOG.info("Packet hex copied to clipboard (%d bytes)", len(pkt))

        def open_config(self):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.cfg_path))

        def open_folder(self):
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(os.path.abspath(self.cfg_path))))

        # ---------- close
        def closeEvent(self, ev):
            if self.dirty:
                r = QMessageBox.question(self, APP_NAME, "Settings have unsaved changes. Quit anyway?")
                if r != QMessageBox.StandardButton.Yes:
                    ev.ignore()
                    return
            if self.listen_sock is not None:
                self.toggle_listen()
            if self.engine and self.engine.running:
                self.engine.stop()
            ev.accept()

    # ------------------------------------------------------------ start
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Inter", "SF Pro Text",
                      "Helvetica Neue", "Ubuntu", "Cantarell", "Noto Sans", "sans-serif"])
    font.setPointSize(10)
    app.setFont(font)
    app.setStyleSheet(QSS)
    app.setWindowIcon(app_icon()[0])

    handler = QtLogHandler()
    handler.setLevel(logging.DEBUG if a.verbose else logging.INFO)
    root_log = logging.getLogger()
    root_log.setLevel(logging.DEBUG if a.verbose else logging.INFO)
    root_log.addHandler(handler)
    if sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        root_log.addHandler(sh)

    cfg_path = a.config
    if not os.path.exists(cfg_path):
        dlg = SetupDialog("", SETTINGS["radio_port"])
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return 0
        ip, port = dlg.result_values
        c = dict(SETTINGS, radio_ip=ip, radio_port=port)
        try:
            write_config(cfg_path, c)
        except OSError as e:
            QMessageBox.warning(None, APP_NAME, "Could not save %s:\n%s\n\nThe settings are used "
                                "for this session only." % (cfg_path, e))
    else:
        try:
            c = read_config(cfg_path)
        except (configparser.Error, ValueError) as e:
            QMessageBox.critical(None, APP_NAME, "Invalid configuration file:\n%s" % e)
            return 1
    if a.radio_ip:
        c["radio_ip"] = a.radio_ip
    if a.broadcast:
        c["broadcast_address"] = a.broadcast
    setup_file_log(cfg_path, c["log_file"])

    win = MainWindow(cfg_path, c)
    win.show()
    return app.exec()


# =====================================================================
#  MAIN
# =====================================================================
def main():
    ap = argparse.ArgumentParser(description="FlexRadio discovery for layer-3 VPNs")
    ap.add_argument("--nogui", action="store_true", help="console mode instead of the GUI")
    ap.add_argument("-c", "--config", default=default_config_path(),
                    help="config file (default: %s next to the program)" % CONFIG_NAME)
    ap.add_argument("--radio-ip", help="override radio IP from config")
    ap.add_argument("--broadcast", help="override broadcast address from config")
    ap.add_argument("--watch", action="store_true", help="console: use Watch mode")
    ap.add_argument("--dry-run", action="store_true", help="console: fetch data, show packet, send nothing")
    ap.add_argument("--listen", action="store_true", help="console: show received discovery packets")
    ap.add_argument("--mtu", action="store_true", help="console: measure the path MTU to the radio")
    ap.add_argument("-v", "--verbose", action="store_true", help="verbose output")
    a = ap.parse_args()

    console_only = a.nogui or a.dry_run or a.listen or a.mtu or a.watch
    # the console build (flex_discovery_cli.exe) always runs in console mode
    if FROZEN and "cli" in os.path.basename(sys.executable).lower():
        console_only = True
    if not console_only:
        try:
            import PySide6  # noqa: F401
        except ImportError:
            print("PySide6 is not installed - starting in console mode.\n"
                  "For the GUI: pip install PySide6")
            console_only = True
    if console_only:
        run_cli(a)
    else:
        sys.exit(run_gui(a))


if __name__ == "__main__":
    main()
