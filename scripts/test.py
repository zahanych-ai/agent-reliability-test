"""Runs all tests, those of the gateway too, several at the same time.

    python scripts/test.py
"""

import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GATEWAY = ROOT / "apigate"
sys.path.insert(0, str(ROOT))


def names(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from names(item)
        else:
            yield item.id()


def run(name):
    folder = GATEWAY if name.startswith("test_gate.") else ROOT
    return name, subprocess.run([sys.executable, "-m", "unittest", "-v", name], cwd=folder, capture_output=True, text=True)


start, tests = time.monotonic(), list(names(unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))))
tests += names(unittest.defaultTestLoader.discover(str(GATEWAY), top_level_dir=str(GATEWAY)))
quick = [n for n in tests if ".test_control." in n]
parts = ["tests.test_control", *(n for n in tests if n not in quick)]
with ThreadPoolExecutor(8) as pool:
    ends = list(pool.map(run, parts))
failed = [(name, done.stderr) for name, done in ends if done.returncode]
skipped = [f"{test}: {why}" for _, done in ends for test, why in re.findall(r"^(\w+) .*skipped ['\"](.*)['\"]$", done.stderr, re.M)]
for name, text in failed:
    print(f"FAILED {name}\n{text}")
for text in skipped:
    print(f"SKIPPED {text}")
print(f"{len(tests)} tests, {len(skipped)} skipped, {len(failed)} parts failed, {time.monotonic() - start:.0f} seconds")
sys.exit(bool(failed))
