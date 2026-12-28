"""Checksums of everything that decides how the agent behaves, to show that nothing was changed after the practice."""

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "FROZEN.txt"


def checksums() -> dict[str, str]:
    files = sorted([*ROOT.glob("office_agent/*.py"), *ROOT.glob("office_agent/*.md"), ROOT / "practice.txt", ROOT / "practice-2.txt", ROOT / "requirements.txt"])
    return {str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}


def checksum() -> str:
    """One checksum for the code of the agent and the guide it is given."""
    return hashlib.sha256("".join(f"{v}  {k}\n" for k, v in checksums().items() if k.startswith("office_agent/")).encode()).hexdigest()


def write() -> None:
    FILE.write_text("".join(f"{value}  {name}\n" for name, value in checksums().items()))


def changed() -> list[str]:
    """Files that differ from FROZEN.txt."""
    if not FILE.exists():
        return ["FROZEN.txt is missing"]
    then = {name: value for value, name in (line.split("  ", 1) for line in FILE.read_text().splitlines())}
    now = checksums()
    return sorted(name for name in then.keys() | now.keys() if then.get(name) != now.get(name))
