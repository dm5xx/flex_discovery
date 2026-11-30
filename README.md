# Flex Discovery

**Find your FlexRadio in SmartSDR across a routed VPN.**

Flex Discovery runs next to SmartSDR and makes a remote FlexRadio appear in
SmartSDR's radio chooser, even when the radio sits behind a layer-3 VPN
(WireGuard, IPsec, OpenVPN `tun`, router-to-router VPNs). You only need it on
the SmartSDR side; nothing has to be installed at the radio's location.

Works with **FLEX-6000 and FLEX-8000 series** radios.

![Flex Discovery – main window](docs/images/dashboard.png)

---

## Contents

1. [What it does](#1-what-it-does)
2. [Getting started](#2-getting-started)
3. [The main window](#3-the-main-window)
4. [Status indicator](#4-status-indicator)
5. [Modes: Fetch once and Watch](#5-modes-fetch-once-and-watch)
6. [Tools](#6-tools)
7. [Log](#7-log)
8. [Settings](#8-settings)
9. [How it works](#9-how-it-works)
10. [Network requirements](#10-network-requirements)
11. [Troubleshooting](#11-troubleshooting)
12. [Console mode](#12-console-mode)
13. [Debian server and Raspberry Pi](#13-debian-server-and-raspberry-pi)
14. [macOS](#14-macos)
15. [Configuration file](#15-configuration-file)
16. [Building the apps](#16-building-the-apps)
17. [Technical reference](#17-technical-reference)

---

## 1. What it does

A FlexRadio announces itself on the local network with a **UDP broadcast**
once per second. SmartSDR listens for these broadcasts to fill its list of
radios.

A routed (layer-3) VPN only carries traffic addressed to a specific IP.
**Broadcasts never cross the tunnel.** SmartSDR therefore shows an empty
radio list, even though the radio is reachable by its IP address.

Flex Discovery closes that gap:

```
  Radio network                    L3 VPN                    Local network
 ┌──────────────────┐        (unicast only)        ┌──────────────────────────────┐
 │  FLEX-6000/8000  │◄──── 1× TCP 4992 query ───── │  Flex Discovery              │
 │  192.168.0.118   │                              │       │ UDP broadcast 4992   │
 │                  │◄═════ SmartSDR traffic ═════►│       ▼ every second         │
 └──────────────────┘                              │  SmartSDR → radio appears    │
                                                   └──────────────────────────────┘
```

1. It asks the radio **once** for its identity (model, serial number,
   firmware, nickname, callsign), using the radio's normal network API.
2. It closes that connection immediately.
3. It sends a discovery announcement **on behalf of the radio** on your local
   network every second, in the same format the radio uses itself.

SmartSDR sees the announcement, lists the radio and connects to it directly
through the VPN. From then on Flex Discovery is not involved in the
connection at all; audio, panadapter and control go straight between SmartSDR
and the radio.

---

## 2. Getting started

### 2.1 Choose how to run it

| You have | Start with |
|----------|------------|
| The built Windows app | `FlexDiscovery.exe`: no installation, no Python needed |
| Python 3.9+ | `pip install PySide6`, then `python flex_discovery.py` |
| A Mac | Python from python.org + PySide6, or the built app ([macOS guide](#14-macos)) |
| A Debian server or Raspberry Pi | `python3 flex_discovery.py --nogui` ([setup guide](#13-debian-server-and-raspberry-pi)) |

Run Flex Discovery on the **SmartSDR PC itself** or on any machine in the
**same local network segment** as the SmartSDR PC.

### 2.2 First start

On the very first start there is no configuration yet, so Flex Discovery
asks where your radio is:

![First-time setup](docs/images/setup.png)

1. Enter the **IP address** at which the radio is reachable through the VPN.
2. Leave the **port** at 4992 unless you know otherwise.
3. Click **Test connection**. If the radio answers, its model, nickname and
   response time are shown.
4. Click **Save & start**.

The settings are saved to `flex_discovery.ini` next to the program, and
broadcasting starts right away. Open SmartSDR: the radio appears in the
chooser within a second.

---

## 3. The main window

![Main window](docs/images/dashboard.png)

### Header

| Element | Function |
|---------|----------|
| **Status indicator** | Shows what the program is doing right now; see [Status indicator](#4-status-indicator). |
| **Fetch once / Watch** | Switches the operating mode; see [Modes](#5-modes-fetch-once-and-watch). Takes effect immediately. |
| **Restart** | Stops, fetches the radio data again and resumes broadcasting. Use it after a firmware update or a nickname change on the radio. |
| **Start / Stop** | Starts or stops broadcasting. While stopped, SmartSDR will no longer list the radio (after its usual timeout). |

### Side bar

**Dashboard**, **Tools**, **Log** and **Settings** switch between the pages.
The program version and operating system are shown at the bottom.

### Dashboard

| Card | Meaning |
|------|---------|
| **Packets sent** | Number of discovery announcements sent since the last start, and the send interval. |
| **Uptime** | How long broadcasting has been running, and since when. |
| **Radio link** | Response time of the radio's API when the data was last fetched or tested. *TCP 4992 reachable* means the VPN path to the radio works. |
| **SmartSDR** | In Watch mode: whether a SmartSDR (or Maestro) client is connected to the radio, and which one. In Fetch once mode this is not monitored. |
| **Radio** | The data announced to SmartSDR: model, nickname, address, firmware, serial number, callsign, licence level and the time the data was fetched. **Fetch again** = Restart. |
| **Broadcast** | Destination address, a live graph of the last 60 seconds (one bar per packet; the bright bar is the latest), packet size, plus **Show packet**, **Copy hex** and **Listen on network**. |
| **Tools** | Shortcuts to *Test connection*, *MTU check* and *Open config file*. The dot and text show the last result. |
| **Log** | The latest messages; the full log is on the [Log](#7-log) page. |

### Status bar

At the bottom: the active mode, the path of the configuration file, a hint
when settings have **unsaved changes**, and the version.

---

## 4. Status indicator

![Status indicator](docs/images/states.png)

| Status | Meaning | What to do |
|--------|---------|------------|
| **Broadcasting** | Radio data is known; announcements are sent every second. | Nothing. SmartSDR should list the radio. |
| **Connecting** | The program is fetching the radio data (start, restart or retry). | Wait a moment. |
| **Paused · SmartSDR connected** | Watch mode only: a SmartSDR client is connected to the radio, so no announcements are needed. | Nothing. Broadcasting resumes when SmartSDR disconnects. |
| **Radio not reachable** | The radio did not answer. The program retries automatically, after 10 s at first and then at growing intervals of up to 5 minutes. | Check VPN, radio power and IP address. Use **Test connection**. |
| **Stopped** | Nothing is sent. | Click **Start**. |

---

## 5. Modes: Fetch once and Watch

### Fetch once (default, recommended)

Flex Discovery connects to the radio **once**, reads its data and
disconnects. Afterwards it only broadcasts; it does not contact the radio
again until you click **Restart** or **Fetch again**, change the settings or
restart the program.

- ✔ Minimal load on the radio; no permanent extra client connection.
- ✔ Works even if the radio limits the number of API connections.
- ✘ If the radio is switched off, it stays listed in SmartSDR (connecting
  will simply fail).
- ✘ A firmware update or a new nickname is only picked up after a restart.

### Watch

Flex Discovery keeps **one** connection to the radio open and subscribes to
its client notifications. As soon as SmartSDR (or Maestro) connects to the
radio, broadcasting is paused; when the last client disconnects, it resumes.

![Watch mode – paused while SmartSDR is connected](docs/images/dashboard-watch.png)

- ✔ The **SmartSDR** card shows which client is connected.
- ✔ If the radio goes offline, the connection drops, broadcasting stops and
  the radio disappears from SmartSDR's list.
- ✘ Uses one permanent (non-GUI) API connection to the radio.

Switch modes with **Fetch once / Watch** in the header or on the Settings
page. The change is saved and applied immediately.

---

## 6. Tools

![Tools page](docs/images/tools.png)

Click a tile to run the tool. Results appear on the tile and, in more
detail, in the **Output** box below; you can copy or clear it there.

### Test connection

Opens a connection to the radio, reads its data and closes it again. It shows
the model, nickname and response time, or the error message (for example
*connection refused* or *timed out*). If the test fails, SmartSDR will not be
able to connect either, so fix the VPN routing or firewall first.

### MTU check

Use this when **audio and control work, but the panadapter and waterfall stay
empty**. That is almost always caused by the VPN: the radio sends display data
in large network packets, and these no longer fit through the tunnel once the
VPN has wrapped them.

The MTU check sends test pings with the *don't fragment* flag in increasing
sizes and narrows down the largest size that still gets through. It then
suggests a value for SmartSDR:

> **SmartSDR → Settings → Radio Setup → Network → Advanced → MTU**

Enter the suggested value there, or something slightly lower. The check takes
up to a minute and requires that the radio answers **ping** (ICMP) through the
VPN.

### Listen on network

Shows every discovery announcement arriving on UDP 4992 on this computer,
with its sender and content. Click it again to stop. Run it on a second PC
in the same network to verify that the announcements actually arrive there.

### Show packet

Shows the announcement that is currently being sent, as readable text and as
a hex dump, and lets you copy either one:

![Discovery packet](docs/images/packet.png)

### Open config file / Open folder

Opens `flex_discovery.ini` in your text editor, or the folder that holds the
configuration and the log file.

---

## 7. Log

![Log page](docs/images/log.png)

The log lists everything the program does: connecting, the radio data it
received, sent packets (every 300th packet is logged), mode changes,
warnings and errors.

| Control | Function |
|---------|----------|
| **All / Warnings / Errors** | Filter the list. |
| **Copy** | Copies the visible entries to the clipboard. |
| **Export…** | Saves the visible entries to a text file. |
| **Clear** | Empties the list. |

Colors: **OK** (lime) = packet sent · **INFO** (grey) · **WARN** (amber) ·
**ERROR** (red).

To keep a permanent record, enable **Write log file** in the Settings. The
file `flex_discovery.log` is written next to the configuration file and
rotated at 1 MB, keeping 3 old files.

---

## 8. Settings

![Settings page](docs/images/settings.png)

Changes are applied with **Save & restart**. **Cancel** discards them, and
**Reset to defaults** restores the default values (keeping the radio IP).
While there are unsaved changes, the status bar shows *Unsaved changes*, and
the program asks before quitting.

### Radio

| Setting | Description |
|---------|-------------|
| **IP address** | Address at which the radio is reachable through the VPN. |
| **Port** | API port of the radio, normally `4992`. |
| **Test connection** | Tests the values entered *before* saving. |
| **Mode** | *Fetch once* or *Watch*; see [Modes](#5-modes-fetch-once-and-watch). |

### Broadcast

| Setting | Description |
|---------|-------------|
| **Network adapter** | Where the announcements are sent. *All adapters · 255.255.255.255* works in most cases. If the computer has several network adapters (LAN, Wi-Fi, VPN), pick the adapter that faces SmartSDR; Flex Discovery then sends to that network's broadcast address. |
| **Discovery port** | UDP port SmartSDR listens on; always `4992`. |
| **Interval (s)** | Seconds between announcements (0.2–60). The radio itself uses 1 second. |
| **Radio license ID (MAC)** | Optional: the radio's MAC address (`00-1C-2D-xx-xx-xx`). Fill it in if SmartSDR shows a licence message. |
| **License** | *Auto* derives the licence level from the firmware (v3 / v4). Set it manually only if SmartSDR complains. |

### Manual radio data

For the rare case that the radio's API is not reachable from this computer,
but SmartSDR can still connect. Tick **Don't query radio** and enter at least
**model** and **serial**; firmware version, nickname and callsign are
optional. These values are then announced as they are, and the radio is
never contacted.

### Application

| Setting | Description |
|---------|-------------|
| **Start broadcasting when the app opens** | Starts automatically on launch. If off, click **Start**. |
| **Write log file** | Writes `flex_discovery.log` next to the configuration. |

---

## 9. How it works

### Start-up sequence

1. **Read settings** from `flex_discovery.ini`; if the file is missing, the
   setup dialog is shown first.
2. **Connect** to the radio's API (TCP, port 4992) through the VPN.
3. **Query** the radio with the commands `version` and `info` to get the
   model, serial number, firmware, nickname and callsign.
4. **Disconnect** (Fetch once), or stay connected and subscribe to client
   notifications with `sub client all` (Watch).
5. **Build** the discovery announcement: a VITA-49 packet with exactly the
   fields the radio itself would send, including its real IP address.
6. **Broadcast** it every second on UDP 4992 in the local network.

### What SmartSDR does with it

SmartSDR receives the announcement, adds the radio to its chooser and, when
you click **Connect**, opens its own connection directly to the IP address
contained in the announcement. Audio, panadapter, waterfall and control then
travel through the VPN between SmartSDR and the radio, without Flex Discovery.

### When the radio cannot be reached

The program retries automatically: first after 10 seconds, then with a
doubling wait time of up to 5 minutes. Nothing is broadcast until the radio
has answered once. In Watch mode, broadcasting also stops when the open
connection breaks, so SmartSDR does not show a radio that is gone.

---

## 10. Network requirements

- Flex Discovery and SmartSDR are in the **same local network segment**, or
  on the same PC.
- The VPN routes traffic **in both directions** between your network and the
  radio's network.
- These connections pass the VPN and any firewalls:

| Port | Protocol | Direction | Used for |
|------|----------|-----------|----------|
| 4992 | TCP | PC → radio | API / control (also the one-time query of Flex Discovery) |
| 4991 | UDP | PC ⇄ radio | Audio and meter streams |
| 4993 | UDP | PC ⇄ radio | Panadapter and waterfall streams |
| 4992 | UDP | local broadcast | Discovery announcements (sent by Flex Discovery) |
| ICMP | – | PC → radio | Only for the MTU check |

- The Windows firewall on the SmartSDR PC allows **incoming UDP 4992**, also
  for the *Public* network profile.

Routed VPNs without NAT work best.

---

## 11. Troubleshooting

### The radio does not appear in SmartSDR

1. Is the status **Broadcasting**? If it shows *Radio not reachable*, run
   **Test connection** and fix the VPN routing or firewall for TCP 4992.
2. Do the announcements arrive? Run **Listen on network** on another PC in
   the same network (or `tcpdump -ni any udp port 4992` on Linux).
3. Allow **incoming UDP 4992** in the Windows firewall on the SmartSDR PC.
4. Several network adapters? Select the adapter facing SmartSDR under
   **Settings → Broadcast → Network adapter**.

### The radio appears, but connecting fails

This is not a discovery problem. TCP 4992 or UDP 4991/4993 is blocked or not
routed between SmartSDR and the radio. Check the VPN routes and firewall rules
in both directions.

### Audio and control work, but no panadapter / waterfall

Almost always the **MTU**. Run the [MTU check](#mtu-check) and enter the
suggested value in SmartSDR under *Settings → Radio Setup → Network →
Advanced → MTU*. If unsure, start with **1300**.

On some *M* models the *Advanced* tab is missing. In that case close
SmartSDR and edit the `<MTU>` value in `SSDR.settings`, in SmartSDR's
FlexRadio folder under `%APPDATA%`.

### SmartSDR shows "Update required" or a licence message

Enter the radio's MAC address under **Settings → Broadcast → Radio license
ID**, and set **License** to `v3` or `v4` to match your radio's licence.

### Firmware or nickname changed

Click **Restart** (or **Fetch again**). The new data is fetched and announced.

### The window does not open / the program starts in a console

The graphical interface needs PySide6. When running from source, install it
with `pip install PySide6`. Without it, the program falls back to console
mode automatically. The built `FlexDiscovery.exe` already contains it.

---

## 12. Console mode

The same program runs without a window, for example on a Linux server or a
Raspberry Pi. Console mode needs only Python 3.7+ and no extra packages.

```bash
python3 flex_discovery.py --nogui             # run
python3 flex_discovery.py --nogui --dry-run   # fetch data, show the packet, send nothing
python3 flex_discovery.py --nogui --listen    # show received announcements
python3 flex_discovery.py --nogui --mtu       # measure the path MTU to the radio
```

On Windows, the separate build `flex_discovery_cli.exe` always runs in
console mode.

On first start without a configuration, the radio address is asked on the
console (the port is pre-filled with 4992):

```
 No configuration found - first-time setup
 -----------------------------------------
 Radio IP address: 192.168.0.118
 Radio port [4992]:
 Configuration saved: /opt/flex/flex_discovery.ini
```

### Options

| Option | Description |
|--------|-------------|
| *(none)* | Start the graphical interface (console mode if PySide6 is missing) |
| `--nogui` | Console mode |
| `--dry-run` | Fetch data, print payload and hex dump, send nothing |
| `--watch` | Watch mode for this run |
| `--listen` | Show discovery packets received on UDP 4992 |
| `--mtu` | Measure the path MTU to the radio |
| `-v`, `--verbose` | Debug output (also shows the raw API messages) |
| `-c FILE`, `--config FILE` | Use a different configuration file |
| `--radio-ip IP` | Override the radio IP for this run |
| `--broadcast IP` | Override the broadcast address for this run |

To run it permanently on a Debian server or Raspberry Pi, see
[Debian server and Raspberry Pi](#13-debian-server-and-raspberry-pi).

---

## 13. Debian server and Raspberry Pi

Flex Discovery runs fine headless on a small always-on Linux machine: a
Debian server, a VM or a Raspberry Pi with Raspberry Pi OS. It then
announces the radio around the clock, and no PC has to run the program.

```
  Radio network          L3 VPN          Local network
 ┌──────────────┐                     ┌─────────────────────────────────────┐
 │ FLEX-6000/   │◄──── 1× TCP 4992 ── │ Debian / Raspberry Pi               │
 │ 8000         │                     │   flex_discovery.py --nogui         │
 │              │                     │        │ UDP broadcast 4992         │
 │              │◄══ SmartSDR ═══════►│        ▼                            │
 └──────────────┘                     │ SmartSDR PC(s) → radio appears      │
                                      └─────────────────────────────────────┘
```

### 13.1 Requirements

- Debian 11/12/13, Ubuntu, or Raspberry Pi OS (any Raspberry Pi model; 32- or 64-bit)
- Python 3.7 or newer. It is preinstalled on Debian and Raspberry Pi OS;
  check with `python3 --version`.
- **No extra packages:** console mode only uses the Python standard library.
- The machine sits in the **same network segment as the SmartSDR PCs**,
  connected by cable if possible.
- It can reach the radio through the VPN. Usually the VPN runs on your router,
  so nothing needs to be set up on the Pi itself. Test it with:

  ```bash
  nc -vz 192.168.0.118 4992      # "succeeded" / "open" = OK
  ```

  If `nc` is missing: `sudo apt install netcat-openbsd`.

### 13.2 Install

```bash
sudo mkdir -p /opt/flex-discovery
sudo cp flex_discovery.py /opt/flex-discovery/
```

Copy `flex_discovery.py` to the machine first, for example from your PC with
`scp flex_discovery.py pi@raspberrypi.local:` or with `git clone` of this
repository.

Create a system user for the service, so it does not run as root:

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin flexdiscovery
sudo chown -R flexdiscovery: /opt/flex-discovery
```

### 13.3 First start and test

Run the program once by hand as that user. It asks for the radio address and
writes `/opt/flex-discovery/flex_discovery.ini`:

```bash
cd /opt/flex-discovery
sudo -u flexdiscovery python3 flex_discovery.py --nogui --dry-run
```

`--dry-run` only fetches the radio data and shows the packet; nothing is
sent. If the radio data appears, everything is ready. Optionally, measure the
MTU for SmartSDR:

```bash
sudo -u flexdiscovery python3 flex_discovery.py --nogui --mtu
```

### 13.4 Choose the broadcast address

If the machine has only one network connection, the default
`255.255.255.255` works. With several interfaces (for example Ethernet and
Wi-Fi, or a VPN interface on the Pi itself), set the **broadcast address of
the network the SmartSDR PCs are in**. Show it with:

```bash
ip -4 addr show       # look for "brd", e.g. inet 10.10.10.25/24 brd 10.10.10.255
```

and enter it in `/opt/flex-discovery/flex_discovery.ini`:

```ini
[broadcast]
broadcast_address = 10.10.10.255
```

### 13.5 Run as a service

Create `/etc/systemd/system/flex-discovery.service`:

```ini
[Unit]
Description=Flex Discovery (FlexRadio discovery for L3 VPN)
After=network-online.target
Wants=network-online.target

[Service]
User=flexdiscovery
WorkingDirectory=/opt/flex-discovery
ExecStart=/usr/bin/python3 /opt/flex-discovery/flex_discovery.py --nogui -c /opt/flex-discovery/flex_discovery.ini
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Enable and start it:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now flex-discovery
```

The service now starts automatically at every boot and restarts itself if it
ever stops.

### 13.6 Everyday commands

| Task | Command |
|------|---------|
| Status | `systemctl status flex-discovery` |
| Live log | `journalctl -u flex-discovery -f` |
| Log since boot | `journalctl -u flex-discovery -b` |
| Restart (e.g. after a radio firmware update) | `sudo systemctl restart flex-discovery` |
| Stop / start | `sudo systemctl stop flex-discovery` / `sudo systemctl start flex-discovery` |
| Change settings | `sudo -u flexdiscovery nano /opt/flex-discovery/flex_discovery.ini`, then restart |
| Check packets on the network | `sudo tcpdump -ni any udp port 4992` (`sudo apt install tcpdump`) |

To use **Watch mode** on the server, set `mode = watch` in the configuration
file and restart the service.

### 13.7 Update and uninstall

**Update:** copy the new `flex_discovery.py` to `/opt/flex-discovery/`, then
run `sudo systemctl restart flex-discovery`. The configuration is kept.

**Uninstall:**

```bash
sudo systemctl disable --now flex-discovery
sudo rm /etc/systemd/system/flex-discovery.service
sudo systemctl daemon-reload
sudo rm -r /opt/flex-discovery
sudo userdel flexdiscovery
```

### 13.8 Graphical interface on a Raspberry Pi desktop (optional)

On a Raspberry Pi or Debian machine **with a desktop**, the graphical
interface can be used as well. Current Debian and Raspberry Pi OS versions do
not allow `pip install` into the system Python, so use a virtual environment:

```bash
python3 -m venv ~/flex-venv
~/flex-venv/bin/pip install PySide6
~/flex-venv/bin/python /opt/flex-discovery/flex_discovery.py -c ~/flex_discovery.ini
```

PySide6 needs a 64-bit system (Raspberry Pi OS 64-bit). On 32-bit systems, use
console mode. Do not run the GUI and the service at the same time; one
instance is enough.

---

## 14. macOS

Flex Discovery runs on Macs with Apple Silicon (M1 and newer) and on Intel
Macs. It needs macOS 11 Big Sur or newer for the graphical interface.

### 14.1 Install Python

macOS does not come with a usable Python. Install the current version from
**[python.org](https://www.python.org/downloads/macos/)** (*macOS 64-bit
universal2 installer*) and check it in **Terminal**:

```bash
python3 --version
```

Python from Homebrew works too. It does not allow `pip install` into the
system Python, which is why the following steps use a virtual environment
in either case.

### 14.2 Run from source

Put `flex_discovery.py` in a folder, for example `~/FlexDiscovery`, and run:

```bash
cd ~/FlexDiscovery
python3 -m venv venv
venv/bin/pip install PySide6
venv/bin/python flex_discovery.py
```

The first-time setup dialog opens; see [First start](#22-first-start). From
then on, start the program with:

```bash
~/FlexDiscovery/venv/bin/python ~/FlexDiscovery/flex_discovery.py
```

The configuration `flex_discovery.ini` is stored next to `flex_discovery.py`.

### 14.3 Build a real Mac app

To get a `FlexDiscovery.app` that starts like any other Mac program:

```bash
cd ~/FlexDiscovery            # folder with flex_discovery.py and build.sh
python3 -m venv venv
source venv/bin/activate
./build.sh
```

The result is `dist/FlexDiscovery.app`. Drag it into **Applications**.
The app needs neither Python nor PySide6 on the Mac it runs on. It only runs
on the processor type it was built on (Apple Silicon or Intel).

The app stores its configuration in
`~/Library/Application Support/FlexDiscovery/flex_discovery.ini`.

### 14.4 First start of the app: Gatekeeper

The app you build yourself is not signed by Apple, so macOS blocks it at the
first start with *"FlexDiscovery" cannot be opened*. To allow it once:

1. Try to open the app once and close the message.
2. Open **System Settings → Privacy & Security**.
3. Scroll down to *"FlexDiscovery" was blocked* and click **Open Anyway**.
4. Confirm with your password.

On macOS 14 and older, **right-click** the app → **Open** → **Open** also
works.

If you copied the app from another Mac and it is reported as *damaged*,
remove the download flag in Terminal:

```bash
xattr -dr com.apple.quarantine /Applications/FlexDiscovery.app
```

### 14.5 Local network permission (macOS 15 and newer)

macOS asks whether the app may *"find and connect to devices on your local
network"*. Click **Allow**. Without this permission no announcement reaches
SmartSDR, and the radio cannot be contacted.

If you clicked *Don't Allow* by mistake: **System Settings → Privacy &
Security → Local Network** and switch on **FlexDiscovery**. When running from
source, the switch is for **Terminal** (or the terminal app you use).

When **Listen on network** is used for the first time, the macOS firewall may
ask whether to accept incoming connections. Click **Allow**.

### 14.6 Choose the broadcast address

A Mac often has several network interfaces (Wi-Fi, Ethernet, VPN). If
SmartSDR does not see the radio, select the interface that faces the
SmartSDR PCs under **Settings → Broadcast → Network adapter**. On a Mac,
`en0` is usually Wi-Fi or the built-in Ethernet. In Terminal you can look up
the broadcast address with:

```bash
ifconfig | grep broadcast      # e.g. inet 10.10.10.25 netmask 0xffffff00 broadcast 10.10.10.255
```

### 14.7 Start automatically at login

**App:** **System Settings → General → Login Items** → under *Open at
Login* click **+** and select **FlexDiscovery**. Keep *Start broadcasting
when the app opens* switched on in the Settings.

**Console mode in the background (no window):** first run the program once
by hand so the configuration exists:

```bash
python3 ~/FlexDiscovery/flex_discovery.py --nogui --dry-run
```

Then create `~/Library/LaunchAgents/io.github.flexdiscovery.plist`. Replace
`YOURNAME` with your macOS user name (`whoami`):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>io.github.flexdiscovery</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/local/bin/python3</string>
    <string>/Users/YOURNAME/FlexDiscovery/flex_discovery.py</string>
    <string>--nogui</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardErrorPath</key>
  <string>/Users/YOURNAME/Library/Logs/flex_discovery.log</string>
</dict>
</plist>
```

`/usr/local/bin/python3` is where the python.org installer puts Python;
check yours with `which python3`. Load it:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.github.flexdiscovery.plist
```

| Task | Command |
|------|---------|
| Status | `launchctl print gui/$(id -u)/io.github.flexdiscovery` |
| Live log | `tail -f ~/Library/Logs/flex_discovery.log` |
| Restart | `launchctl kickstart -k gui/$(id -u)/io.github.flexdiscovery` |
| Stop and remove | `launchctl bootout gui/$(id -u)/io.github.flexdiscovery` |

Use either the app or the background service, not both at the same time.

### 14.8 Uninstall

- **App:** quit it and move `FlexDiscovery.app` to the Trash. Delete
  `~/Library/Application Support/FlexDiscovery` to remove the settings.
- **Background service:** run the *Stop and remove* command above and delete
  the `.plist` file.
- **Source version:** delete the `~/FlexDiscovery` folder.

---

## 15. Configuration file

`flex_discovery.ini` lives next to the program (macOS app:
`~/Library/Application Support/FlexDiscovery`). The Settings page edits it
for you; you can also change it in any text editor and restart the program.

```ini
[radio]
radio_ip = 192.168.0.118
radio_port = 4992
; once | watch
mode = once

[broadcast]
broadcast_address = 255.255.255.255
discovery_port = 4992
broadcast_interval = 1.0
; Linux only: send on a specific interface, e.g. eth0 (needs root)
bind_interface =

[discovery]
radio_license_id =
max_licensed_version =

[manual]
no_api = false
model =
serial =
version =
nickname =
callsign =

[app]
start_on_launch = true
log_file = false
```

| Key | Default | Description |
|-----|---------|-------------|
| `radio_ip` | – | IP address of the radio |
| `radio_port` | `4992` | API port of the radio |
| `mode` | `once` | `once` or `watch` |
| `broadcast_address` | `255.255.255.255` | Destination of the announcements |
| `discovery_port` | `4992` | UDP port SmartSDR listens on |
| `broadcast_interval` | `1.0` | Seconds between announcements |
| `bind_interface` | empty | Linux only: send on a specific interface |
| `radio_license_id` | empty | Radio MAC address, announced to SmartSDR |
| `max_licensed_version` | empty (auto) | `v3` / `v4`; derived from the firmware if empty |
| `no_api` | `false` | `true` = never contact the radio, use the manual values |
| `model` … `callsign` | empty | Manual radio data, also used to override fetched values |
| `start_on_launch` | `true` | GUI: start broadcasting when the app opens |
| `log_file` | `false` | Write `flex_discovery.log` (rotating, 3 × 1 MB) |

---

## 16. Building the apps

Two programs are built from the same `flex_discovery.py`:

| Platform | Graphical app | Console app |
|----------|---------------|-------------|
| Windows | `dist\FlexDiscovery.exe` | `dist\flex_discovery_cli.exe` |
| Linux | `dist/FlexDiscovery` | `dist/flex_discovery_cli` |
| macOS | `dist/FlexDiscovery.app` | `dist/flex_discovery_cli` |

- **Windows:** install Python from python.org (tick *Add to PATH*), put
  `build_exe.bat` next to `flex_discovery.py` and double-click it.
- **Linux / macOS:** run `./build.sh` (on macOS inside a virtual environment;
  see [Build a real Mac app](#143-build-a-real-mac-app)).

Both scripts install PyInstaller and PySide6 (about 100–200 MB download on the
first run) and build the programs. To build by hand:

```bash
pip install pyinstaller PySide6
pyinstaller --noconfirm --onefile --windowed --name FlexDiscovery flex_discovery.py   # macOS: --onedir
pyinstaller --noconfirm --onefile --console --exclude-module PySide6 --name flex_discovery_cli flex_discovery.py
```

Each app must be built on the operating system it is meant for. The built
apps need neither Python nor PySide6. The graphical app is about 40–60 MB
because it contains Qt. Some antivirus products wrongly flag PyInstaller
programs; add an exception if needed.

---

## 17. Technical reference

### Discovery packet

| Field | Value |
|-------|-------|
| Packet type | VITA-49 Extension Data with Stream ID, Class ID present |
| Timestamps | TSI = Other, TSF = Sample Count (values 0) |
| Stream ID | `0x00000800` |
| Class ID | OUI `0x001C2D` (FlexRadio), information / packet class `0x534C` / `0xFFFF` |
| Payload | ASCII `key=value` pairs separated by spaces, zero-padded to 32 bits |
| Destination | UDP 4992, broadcast |

Announced fields: `discovery_protocol_version`, `model`, `serial`, `version`,
`nickname`, `callsign`, `ip`, `port`, `status`, `max_licensed_version`,
`radio_license_id`, `licensed_clients`, `available_clients`,
`max_panadapters`, `max_slices` and further fields the radio itself sends.
Spaces in values are replaced by `_`.

### Radio API commands used

| Command | Purpose |
|---------|---------|
| `version` | Firmware version (`SmartSDR-MB`) |
| `info` | Model, serial number, nickname, callsign |
| `sub client all` | Watch mode only: notifications when GUI clients connect or disconnect |

---

## Disclaimer

This is an independent community tool. It is not affiliated with, endorsed by
or supported by FlexRadio Systems. FlexRadio, SmartSDR, Maestro, FLEX-6000 and
FLEX-8000 are trademarks of FlexRadio Systems. Use at your own risk.

## License

MIT – see [LICENSE](LICENSE).
