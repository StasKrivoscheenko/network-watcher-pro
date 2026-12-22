"""Run every test file in its own process, several at a time. Arguments are passed on to pytest."""

from __future__ import annotations

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(path: Path) -> tuple[Path, int, str, float]:
    begin = time.monotonic()
    done = subprocess.run([sys.executable, "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", str(path), *sys.argv[1:]],
                          cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return path, done.returncode, done.stdout + done.stderr, time.monotonic() - begin


def main() -> int:
    failed = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        for path, code, output, seconds in pool.map(run, sorted((ROOT / "tests").glob("test_*.py"))):
            lines = output.strip().splitlines()
            print(f"{'ok  ' if code == 0 else 'FAIL'} {path.name:26} {seconds:5.1f}s  {lines[-1] if lines else ''}")
            if code:
                failed += 1
                print(output)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
