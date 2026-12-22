"""Rebuild ``resources/data/oui.tsv.gz``, the offline MAC vendor database.

    python scripts/update_oui.py                 use the registry shipped with the scapy package
    python scripts/update_oui.py oui.csv ...     use CSV files you downloaded from standards-oui.ieee.org
"""

from __future__ import annotations

import csv
import gzip
import re
import sys
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "resources" / "data" / "oui.tsv.gz"


def from_scapy() -> dict[str, str]:
    from scapy.libs.manuf import DATA

    entries = {}
    text = DATA if isinstance(DATA, str) else DATA.decode("utf-8", "replace")
    for line in text.splitlines():
        fields = line.split("\t")
        if line.startswith("#") or len(fields) < 2:
            continue
        prefix, _, bits = fields[0].strip().partition("/")
        digits = re.sub(r"[^0-9A-Fa-f]", "", prefix).upper()
        length = int(bits) // 4 if bits else len(digits)
        if length in (6, 7, 9):
            entries[digits[:length]] = fields[-1].strip()
    return entries


def from_csv(paths: list[str]) -> dict[str, str]:
    entries = {}
    for path in paths:
        with open(path, encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                entries[row["Assignment"].strip().upper()] = row["Organization Name"].strip()
    return entries


def main() -> int:
    entries = from_csv(sys.argv[1:]) if len(sys.argv) > 1 else from_scapy()
    if len(entries) < 10_000:
        print(f"Only {len(entries)} entries found; the existing database was kept.", file=sys.stderr)
        return 1
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(f"{k}\t{v}" for k, v in sorted(entries.items()))
    OUTPUT.write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
    print(f"{len(entries)} vendor prefixes written to {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
