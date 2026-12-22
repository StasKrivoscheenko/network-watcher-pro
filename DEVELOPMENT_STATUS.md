# Development status

Version 1.0.0, 2026-12-22. Legend: **done** = implemented and exercised; **partly verified** = implemented, with the gap stated.

| Phase | State |
|---|---|
| 1 Core, settings, database, logging | done |
| 2 Network tools: ICMP, traceroute, TCP, DNS, interfaces, routes, discovery | done |
| 3 Monitoring engine, outages, statistics | done |
| 4 Interface: 18 pages, dark and light theme, tray | done |
| 5 Alerts, reports, diagnostics, topology | done |
| 6 Integrations: SNMP, MikroTik, SSH | partly verified: tested against local mock servers, not real equipment |
| 7 Quality | done, except a multi-day run |
| 8 Packaging | portable build done; installer script written but never compiled, because Inno Setup is not installed here |

## Verification

- Automated: 194 tests in 15 files, all passing, with local mock services only.
- Live on Windows 11 (Python 3.14): ping, traceroute, DNS and all pages. Discovery ran only on this computer's own virtual networks and port scans only on 127.0.0.1. The physical LAN was never scanned.
- Portable program: self test passed; start, second start, close to notification area and restart after a forced stop checked.

| Measurement | Result |
|---|---|
| 300 loopback targets, checked every second | about 270 MB of memory, stable over 40 s; about 60 % of one CPU core |
| Longest pause of the interface in that load | about 0.1 s on an open page, up to 0.3 s when Live Monitoring is first opened |
| Database with 2 million results | 0.4 GB; 7-day chart 0.2 s; 7-day report 1.9 s |

## Known limitations

- Not tested: Windows 10, real SNMP, RouterOS or SSH devices, the Scapy ARP sweep (no Npcap), a real webhook service, operation over several days.
- The program is not code-signed.
- Windows reports ICMP times in whole milliseconds.
- ARP and therefore vendor detection work only on directly connected networks.
- Physical switch topology is known only from MikroTik neighbours or manual connections; LLDP/CDP over SNMP is not implemented.
- Port 123 is the only UDP service that is checked.
- A changed theme or number of simultaneous checks applies after a restart.
- The interface is in English.
