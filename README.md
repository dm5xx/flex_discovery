# FlexRadio Discovery for Layer-3 VPNs

Make **SmartSDR find your FlexRadio across a routed VPN** – with a single
Python script (or Windows `.exe`) running on the SmartSDR side only.
Nothing needs to be installed at the radio's location.

```
  Radio network                    L3 VPN                    Local network
 ┌──────────────────┐        (unicast only)        ┌──────────────────────────────┐
 │  FLEX-6xxx       │◄────── TCP 4992 (1x) ─────── │  flex_discovery.py / .exe    │
 │  192.168.0.118   │                              │          │ UDP broadcast 4992│
 │                  │◄═════ SmartSDR traffic ═════►│          ▼                   │
 └──────────────────┘                              │  SmartSDR  → radio appears   │
                                                   └──────────────────────────────┘
```

---

## The problem

A FlexRadio announces itself with a **UDP broadcast** to `255.255.255.255:4992`.
SmartSDR listens for these packets to fill its radio chooser.

Layer-3 VPNs (WireGuard, IPsec, OpenVPN `tun`, site-to-site router VPNs, …)
only route unicast traffic. **Broadcasts never cross the tunnel**, so SmartSDR
shows an empty radio list – even though the radio itself is perfectly reachable
by IP.

## The solution

`flex_discovery.py` runs on any machine in the **same subnet as SmartSDR**
(a Linux server, a Raspberry Pi, or the SmartSDR PC itself):

1. It connects **once** to the radio's TCP API (port 4992) through the VPN and
   reads model, serial number, firmware version, nickname and callsign.
2. It closes that connection immediately.
3. From then on it broadcasts a genuine-format VITA-49 discovery packet
   every second on the local network – **no further connections to the radio**.

SmartSDR sees the packet, lists the radio and connects to it directly via its
routed IP address.

Because the data comes from the radio itself, firmware updates and nickname
changes are picked up automatically on the next start – no hard-coded versions.

## Features

- ✅ Single file, **Python standard library only** (Python 3.7+)
- ✅ Runs on **Linux, Windows and macOS**; can be built into a standalone **Windows `.exe`**
- ✅ Only **one** short API connection to the radio – no permanent client sessions
- ✅ **First-time setup on the console** – asks for the radio IP/port and writes the config file
- ✅ Simple, commented **INI config file**
- ✅ Automatic retry with back-off if the radio is not reachable at start
- ✅ Optional `--watch` mode: pause broadcasting while SmartSDR is connected
- ✅ Test tools built in: `--dry-run` (show packet) and `--listen` (show received packets)
- ✅ Manual fallback mode without any API query

---

## Requirements

- Python 3.7 or newer (not needed when using the `.exe`)
- The machine running the script must be in the **same subnet / broadcast
  domain** as the SmartSDR PC (or be the SmartSDR PC)
- Routing in **both directions** between your local network and the radio
  network through the VPN
- These ports must pass the VPN and firewalls:

| Port | Protocol | Direction | Purpose |
|------|----------|-----------|---------|
| 4992 | TCP | PC → radio | API / control (also used once by this script) |
| 4991 | UDP | PC ⇄ radio | VITA-49 streams (audio, meters) |
| 4993 | UDP | PC ⇄ radio | VITA-49 streams (panadapter, waterfall) |
| 4992 | UDP | local broadcast | Discovery (sent by this script) |

Quick reachability test from the script host:

```bash
nc -vz 192.168.0.118 4992          # Linux
Test-NetConnection 192.168.0.118 -Port 4992   # Windows PowerShell
```

---

## Quick start

### Linux / macOS

```bash
python3 flex_discovery.py --dry-run   # first test: query radio, show packet, send nothing
python3 flex_discovery.py             # run
```

### Windows (Python installed)

```bat
python flex_discovery.py --dry-run
python flex_discovery.py
```

### Windows (.exe)

Double-click `flex_discovery.exe`, or run it from a command prompt to use options:

```bat
flex_discovery.exe --dry-run
```

### First start

If no `flex_discovery.ini` exists next to the script/.exe, you are asked for
the radio's address. The default port is pre-filled – just press Enter:

```
 No configuration found - first-time setup
 -----------------------------------------
 Radio IP address: 192.168.0.118
 Radio port [4992]:
 Configuration saved: /opt/flex/flex_discovery.ini
```

Then start SmartSDR – the radio should appear in the chooser within a second.

---

## Command-line options

A short overview is printed every time the program starts.

| Option | Description |
|--------|-------------|
| *(none)* | Fetch radio data once, then broadcast |
| `--dry-run` | Fetch data, print payload and hex dump, send nothing |
| `--watch` | Keep one API connection open; pause broadcasting while a SmartSDR/GUI client is connected |
| `--listen` | Show discovery packets received on UDP 4992 (for testing on another machine) |
| `-v`, `--verbose` | Debug output |
| `-c FILE`, `--config FILE` | Use a different config file |
| `--radio-ip IP` | Override the radio IP for this run |
| `--broadcast IP` | Override the broadcast address for this run |

---

## Configuration

`flex_discovery.ini` is created automatically on first start in the same
folder as the script or `.exe`. Edit it with any text editor and restart the
program.

```ini
[radio]
; IP address at which the radio is reachable (through the VPN)
radio_ip = 192.168.0.118
radio_port = 4992

[broadcast]
; 255.255.255.255 or the broadcast address of the local network, e.g. 10.10.10.255
broadcast_address = 255.255.255.255
discovery_port = 4992
broadcast_interval = 1.0
; Linux only: force a network interface, e.g. eth0 (needs root)
bind_interface =

[discovery]
; MAC address of the radio, format 00-1C-2D-xx-xx-xx (optional)
radio_license_id =
; empty = automatic: "v" + major firmware version (v3, v4)
max_licensed_version =

[manual]
; Only if querying the radio does not work
no_api = false
model =
serial =
version =
nickname =
callsign =
```

| Key | Default | Description |
|-----|---------|-------------|
| `radio_ip` | – | IP of the radio (asked on first start) |
| `radio_port` | `4992` | TCP API port of the radio |
| `broadcast_address` | `255.255.255.255` | Where discovery packets are sent |
| `discovery_port` | `4992` | UDP discovery port SmartSDR listens on |
| `broadcast_interval` | `1.0` | Seconds between packets |
| `bind_interface` | empty | Linux only – send on a specific interface |
| `radio_license_id` | empty | Radio MAC, included in the discovery packet |
| `max_licensed_version` | auto | `v3` / `v4`; derived from firmware if empty |
| `no_api` | `false` | `true` = never contact the radio, use the manual values |

---

## Running as a service (Linux, optional)

Create `/etc/systemd/system/flex-discovery.service`:

```ini
[Unit]
Description=FlexRadio Discovery for L3 VPN
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/bin/python3 /opt/flex/flex_discovery.py -c /opt/flex/flex_discovery.ini
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

> Run the script once by hand first so the config file exists – a service has
> no console for the first-time setup.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now flex-discovery
journalctl -u flex-discovery -f
```

---

## Building the Windows .exe

On a Windows machine with Python installed, put `build_exe.bat` next to
`flex_discovery.py` and double-click it. It installs PyInstaller and creates:

```
dist\flex_discovery.exe
```

Or manually:

```bat
python -m pip install pyinstaller
python -m PyInstaller --onefile --console --name flex_discovery flex_discovery.py
```

The `.exe` needs no Python installation. Some antivirus products flag
PyInstaller executables as false positives – add an exception if needed.

---

## Troubleshooting

### The radio does not appear in SmartSDR

- Run `--dry-run` – does the query succeed? If not, fix routing/firewall for TCP 4992 first.
- Check that the packets arrive: `--listen` on another machine in the same
  subnet, or `tcpdump -ni any udp port 4992`.
- **Windows firewall** on the SmartSDR PC: allow inbound UDP 4992 (also for the *Public* profile).
- **Several network adapters** (LAN, Wi-Fi, VPN): the broadcast may leave via
  the wrong one. Use the subnet broadcast address, e.g. `--broadcast 10.10.10.255`.

### The radio appears, but connecting fails

That is a routing or firewall issue for TCP 4992 or UDP 4991/4993 – not a
discovery issue. Routed VPNs without NAT work best.

### Audio and control work, but no panadapter / waterfall

Almost always an **MTU problem**. Panadapter and waterfall data is sent in
large UDP packets which do not fit through the VPN tunnel once encapsulated.

1. Find the path MTU from the SmartSDR PC:
   ```bat
   ping -f -l 1372 192.168.0.118
   ```
   Adjust the size until the largest value without *"Packet needs to be
   fragmented"* is found. MTU = that value + 28.
2. In SmartSDR: **Settings → Radio Setup → Network → Advanced → MTU** and set
   a lower value (start with **1300** if unsure).
   On some *M* models the *Advanced* tab is missing – edit `<MTU>` in
   `SSDR.settings` under `%APPDATA%\FlexRadio Systems\` while SmartSDR is closed.

### "Update required" or licence message

Set `radio_license_id` (radio MAC, `00-1C-2D-xx-xx-xx`) and, if needed,
`max_licensed_version` (`v3` or `v4`) in the config.

### Radio data changed (firmware update, new nickname)

Simply restart the program – it fetches the data again on start.

---

## Technical details

The discovery packet follows FlexRadio's published discovery protocol:

| Field | Value |
|-------|-------|
| Packet type | VITA-49 Extension Data with Stream ID, Class ID present |
| Timestamps | TSI = Other, TSF = Sample Count (values 0) |
| Stream ID | `0x00000800` |
| Class ID | OUI `0x001C2D` (FlexRadio), info/packet class `0x534C` / `0xFFFF` |
| Payload | ASCII `key=value` pairs separated by spaces, zero-padded to 32 bits |
| Destination | UDP 4992, broadcast |

The radio data is read via the SmartSDR TCP API commands `version` and
`info`. In `--watch` mode, `sub client all` is used to detect GUI client
connects and disconnects.

---

## Credits

- Inspired by [cdub89/FlexRadio-Discovery-Proxy](https://github.com/cdub89/FlexRadio-Discovery-Proxy),
  which relays the real discovery packets from a server at the radio site.
  This project needs no machine at the radio site.
- [FlexRadio SmartSDR API documentation – Discovery Protocol](https://github.com/flexradio/smartsdr-api-docs/wiki/Discovery-Protocol)

## Disclaimer

This is an independent community tool. It is not affiliated with, endorsed by
or supported by FlexRadio Systems. FlexRadio, SmartSDR and FLEX-6000 are
trademarks of FlexRadio Systems. Use at your own risk.

## License

MIT – see [LICENSE](LICENSE).
