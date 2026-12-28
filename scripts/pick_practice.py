"""Draws the practice tasks: five for each of the six lines of business, by seed.

    python scripts/pick_practice.py TASKS.jsonl                                      writes practice.txt, on which the choices were made
    python scripts/pick_practice.py TASKS.jsonl 20261227 practice-2.txt practice.txt  a second draw without the tasks of the first,
                                                                                     to see whether the choices also hold for new tasks
    python scripts/pick_practice.py TASKS.jsonl 20261228 practice-3.txt practice.txt practice-2.txt  the third draw, without the tasks of both
"""

import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from office_agent.benchmark import DOMAINS, load_tasks  # noqa: E402

EACH = 5
seed, file = (int(sys.argv[2]), sys.argv[3]) if len(sys.argv) > 3 else (20261225, "practice.txt")
used = {name for other in sys.argv[4:] for name in (ROOT / other).read_text().split()}

tasks = load_tasks(Path(sys.argv[1]))
draw = random.Random(seed)
names = [name for domain in DOMAINS for name in draw.sample(sorted(t.name for t in tasks.values() if t.domain == domain and t.name not in used), EACH)]
(ROOT / file).write_text("\n".join(names) + "\n")
print(f"{len(names)} of {len(tasks)} tasks written to {file}")
