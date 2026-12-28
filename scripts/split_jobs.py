"""Splits the jobs of the older benchmark version that were never used, before anything new is built.

    python scripts/split_jobs.py ALL.jsonl OUT_OPEN.jsonl OUT_SCREEN.jsonl LOCKED_FOLDER

open      the 90 used jobs and every job that resembles one of them: for learning and building
screening 42 jobs, seven for each line of business, by seed: for choosing between the new versions
locked    all others that do not resemble a screening job: for a later test, opened once

Two jobs resemble each other if they share more than a tenth of their rarer sequences of five words, either in the text of
the job (rarer: in at most 60 jobs) or in the records of the apps (in at most 20 jobs).
"""

import collections
import hashlib
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED, EACH, LIKE, LONG = 20261229, 7, 0.10, 5
RARE = {"text": 60, "records": 20}


def main() -> None:
    source, out_open, out_screen, locked = (Path(a) for a in sys.argv[1:5])
    lines = {json.loads(line)["name"]: line for line in source.read_text().splitlines() if line.strip()}
    jobs = {name: json.loads(line) for name, line in lines.items()}
    used = {name for f in ("practice.txt", "practice-2.txt", "practice-3.txt") for name in (ROOT / f).read_text().split()}
    assert used <= jobs.keys() and len(used) == 90
    like = resembling(jobs)

    named = {"sales.docusign_void_resend"} & jobs.keys()  # the README names it
    open_ = used | named | {b for a in used for b in like[a]}
    names, screen = sorted(set(jobs) - open_), set()
    random.Random(SEED).shuffle(names)
    for domain in sorted({job["domain"] for job in jobs.values()}):
        for name in [n for n in names if jobs[n]["domain"] == domain]:
            if sum(jobs[n]["domain"] == domain for n in screen) < EACH and not like[name] & screen:
                screen.add(name)
    assert len(screen) == 6 * EACH
    near = {b for a in screen for b in like[a]} - open_ - screen

    def write(path: Path, part: set[str]) -> None:
        text = "".join(lines[n] + "\n" for n in sorted(part))
        path.write_text(text)
        counts = collections.Counter(jobs[n]["domain"] for n in part)
        print(f"{len(part):4} {path.name}  {dict(sorted(counts.items()))}  sha256 {hashlib.sha256(text.encode()).hexdigest()[:16]}")

    locked.mkdir(parents=True)
    write(out_open, open_)
    write(out_screen, screen)
    write(locked / "jobs.jsonl", set(jobs) - open_ - screen - near)
    print(f"{len(near):4} resemble a screening job: in no part")
    (locked / "jobs.jsonl").chmod(0o400)
    locked.chmod(0o500)


def resembling(jobs: dict[str, dict]) -> dict[str, set[str]]:
    like = collections.defaultdict(set)
    for part, rare in RARE.items():
        has = {name: pieces(job["text"] if part == "text" else json.dumps(job["info"]["initial_state"], ensure_ascii=False)) for name, job in jobs.items()}
        where = collections.defaultdict(list)
        for name, ps in has.items():
            for p in ps:
                where[p].append(name)
        size = {name: sum(len(where[p]) <= rare for p in ps) for name, ps in has.items()}
        shared = collections.Counter((a, b) for names in where.values() if len(names) <= rare for i, a in enumerate(names) for b in names[i + 1:])
        for (a, b), n in shared.items():
            if n > LIKE * max(1, min(size[a], size[b])):
                like[a].add(b)
                like[b].add(a)
    return like


def pieces(text: str) -> set[str]:
    words = re.findall(r"\w+", text.lower())
    return {" ".join(words[i:i + LONG]) for i in range(len(words) - LONG + 1)}


if __name__ == "__main__":
    main()
