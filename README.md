# Network Watcher Pro

A desktop application for Windows 10 and 11 (x64) that discovers, monitors and diagnoses networks you are allowed to manage. It works without administrator rights, without drivers and without an account. All data stays on your computer.

> Scan only networks that you own or are explicitly permitted to test. Discovery and port checks are limited to the networks you authorize in the application.

## Start

**Portable:** extract `NetworkWatcherPro-1.0.0-portable.zip` to a folder you can write to and start `NetworkWatcherPro.exe`. Data is kept in the `data` folder beside the program. The program is not code-signed, so Windows SmartScreen may show a warning.

**From source** (Python 3.12 or newer):

```powershell
python scripts/setup_environment.py
.venv\Scripts\python main.py
```

`--minimal` leaves out the optional packages, and `--dev` adds the test and build tools.

On first start the application monitors the default gateway, 1.1.1.1, 8.8.8.8 and DNS resolution of example.com. Change this under *Internet Monitor > Targets*. Closing the window keeps monitoring active in the notification area; use the icon's menu to quit.

## Pages

| Page | What it does |
|---|---|
| Dashboard | Connectivity, latency, loss, devices, alerts and traffic. *Customize* selects and orders the widgets |
| Network Discovery | Finds devices with ICMP, ARP and TCP; vendor, name and type; new, known and missing devices |
| Devices | Inventory with names, tags, groups, notes, critical flag and per-device monitoring |
| Live Monitoring | State and charts of all targets, monitored with ICMP, TCP or DNS |
| Internet Monitor | Uptime, outages and degradation, separated into gateway, internet and DNS problems |
| Ping Monitor, Traceroute, DNS Tools | Interactive tools, plus the raw output of the Windows commands |
| Port Scanner | Availability of TCP services (NTP over UDP), profiles, comparison of scans |
| Network Interfaces, Routing Table | Read-only view of addresses, traffic and routes |
| Network Topology | Map with discovered, inferred and manual connections; PNG export |
| Alerts | 11 alert types with thresholds, cooldown and rules for single targets |
| Diagnostics Assistant | Rule-based explanations with evidence, confidence and uncertainty |
| Integrations | SNMP v2c/v3, MikroTik RouterOS API and SSH, all read-only |
| Reports, History | Nine reports as PDF, HTML, CSV or JSON; events, outages and scans |
| Settings | Limits, retention, authorized networks, notifications, capabilities |

## How to read the results

- **Offline** means the target did not answer several times in a row. A device that blocks ICMP looks the same; monitor it with TCP instead.
- **Unknown** means nothing reliable was measured, for example because this computer had no network. It never counts as downtime.
- Uptime covers only the time in which the application was monitoring.
- Windows reports ICMP times in whole milliseconds, so very short times can appear as 0.0 ms.
- Silent traceroute hops are normal. Routers often ignore or limit such probes.
- Dashed topology lines are derived from the subnet. The physical path is unknown.

## Optional components

| Component | Enables | Without it |
|---|---|---|
| `pysnmp` | SNMP monitoring | ICMP and TCP monitoring |
| `paramiko` | SSH diagnostics | Port check of SSH |
| `scapy` and the [Npcap](https://npcap.com) driver | Layer-2 ARP sweep, only when running from source | Discovery with the Windows ARP functions |

Nothing here is installed without you. Npcap is a kernel driver; install it yourself if you need it. The packaged program contains pysnmp and paramiko, but not Scapy.

For MikroTik, create a RouterOS user with only the `read` and `api` policies and enable `api-ssl`.

## Permissions, data and privacy

- No feature requires administrator rights. Windows Firewall does not have to be changed.
- The installed version stores data in `%LOCALAPPDATA%\NetworkWatcherPro`, the portable version in `data`. The environment variable `NWP_DATA_DIR` overrides both.
- SNMP, router and SSH credentials and the webhook address are encrypted with Windows data protection for your Windows account. They cannot be read on another computer or by another user, and they are not written to the log.
- Data leaves the computer only through features you enable: the public IP lookup and the webhook. Both are off by default. Monitoring and DNS lookups naturally contact the targets you configure.
- The application never changes routes, interfaces or router configurations.

## Tests

```powershell
.venv\Scripts\python -X utf8 scripts/run_tests.py
```

The tests use local mock services and loopback and need no internet access. `NetworkWatcherPro.exe --self-test result.json` checks a built program.

## Build

```powershell
python scripts/setup_environment.py --dev
.venv\Scripts\python -X utf8 scripts/build_windows.py
```

This creates the program folder and the portable zip in `dist`. When [Inno Setup 6](https://jrsoftware.org/isinfo.php) is installed, it also creates `NetworkWatcherPro-1.0.0-setup.exe` with a Start menu entry, an optional desktop shortcut and an uninstaller. The installer runs without administrator rights by default and keeps your data when you uninstall.

## Structure

`app/network` contains the probes, `app/monitoring` the engine and outage logic, `app/alerts`, `app/diagnostics`, `app/integrations`, `app/topology` and `app/services` the features, `app/database` the storage, and `app/ui` the interface. `app/core/application.py` connects them. No module outside `app/ui` depends on the window.

## Troubleshooting

| Problem | What to do |
|---|---|
| All devices are missing from a scan | Check the range and the VPN; try *TCP* as well, because many devices ignore ICMP |
| "Already running" | Look for the icon in the notification area |
| Saved credentials cannot be read | They belong to another Windows account; enter them again |
| Database cannot be used | Quit, rename the database file in the data folder and start again |
| Anything else | See `logs` in the data folder (*Settings > Data > Open data folder*) |

## Third-party licences

PySide6 (LGPLv3), paramiko (LGPLv2.1), psutil, pysnmp, dnspython, NumPy and NetworkX (BSD or ISC), pyqtgraph, SQLAlchemy, Pydantic and platformdirs (MIT). Scapy (GPLv2) is optional and not part of the package. `resources/data/oui.tsv.gz` is derived from the Wireshark manufacturer list contained in Scapy (GPLv2). Check these terms before you distribute the application.
