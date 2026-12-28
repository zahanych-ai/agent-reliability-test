"""Starts the mock of the Claude API (the gateway `apigate` in mock mode) on a free port, for tests and rehearsals."""

import contextlib
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "apigate" / "gate.py"


@contextlib.contextmanager
def mock_api(script: dict | None = None, *options: str) -> Iterator[tuple[str, Path]]:
    """Yields (address, ledger file). `script` holds the answers for each run label, see the README of the gateway."""
    with tempfile.TemporaryDirectory(prefix="office-agent-") as folder:
        ledger, answers = Path(folder) / "ledger.jsonl", Path(folder) / "script.json"
        answers.write_text(json.dumps(script or {}))
        gate = subprocess.Popen(
            [sys.executable, str(GATE), "--mode", "mock", "--port", "0", "--limit-usd", "100000", "--ledger", str(ledger),
             "--script", str(answers), *options],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        try:
            first = gate.stdout.readline()
            address = re.search(r"http://127\.0\.0\.1:\d+", first)
            if not address:
                raise RuntimeError(f"The mock did not start: {first}{gate.stdout.read()}")
            yield address[0], ledger
        finally:
            gate.terminate()
            gate.wait(10)
            gate.stdout.close()
