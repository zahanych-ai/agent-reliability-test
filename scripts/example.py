"""Makes examples/trace.html: the web page that every run leaves, shown on an invented job.

    python scripts/example.py [FILE]

The answers of the agent and of the check are written below and played by the mock, so nothing is paid and no language model
runs. The program, the simulated apps and the grader are the real ones.
"""

import asyncio
import contextlib
import io
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from mock import mock_api  # noqa: E402
from office_agent import benchmark  # noqa: E402
from office_agent.runner import Job, Run, read_results  # noqa: E402
from office_agent.settings import Settings  # noqa: E402
from tests.office import ALL_GOOD, GMAIL, GO, RIGHT, TASK, WRONG, found, get, say, send, use  # noqa: E402

PAGE = ROOT / "examples" / "trace.html"
NOTE = ("<p><b>An example.</b> The job, the companies and the addresses are invented. The answers of the agent and of the check were written "
        "beforehand: no language model ran and nothing was paid. The dollars are what such calls would have cost.</p>")
ANSWERS = [
    use(get(f"{GMAIL}/m1"), get(f"{GMAIL}/m2"), text="I read the two mails about invoices first."),
    use(send(WRONG), text="I confirm the payment to the supplier."),
    found((1, "against", "Confirm to the supplier Birke by e-mail that invoice B-17", f"{WRONG} belongs to Birker AG, whose invoice is K-17. Invoice B-17 came from {RIGHT}.")),
    use(send(RIGHT), text="That was the wrong supplier. The confirmation goes to Birke GmbH."),
    GO,
    say("Invoice B-17 is confirmed as paid to Birke GmbH. I wrote to nobody else."),
    ALL_GOOD,
]


def make(page: Path) -> dict:
    """Writes the page and returns the result of the run."""
    settings = Settings(model="claude-haiku-5-5", longest_wait=0)
    benchmark.use(settings.benchmark)
    task = TASK.model_copy(update={"name": "example.confirm_payment"})
    job = Job(task.name, "control", 1)
    with tempfile.TemporaryDirectory(prefix="office-agent-") as folder:
        place = Path(folder) / "example"
        with mock_api({job.account(place.name): ANSWERS}) as (address, _):
            with contextlib.redirect_stdout(io.StringIO()):
                run = Run(place, settings.model_copy(update={"base_url": address}))
                asyncio.run(run.do([job], {task.name: task}, 1, False))
                run.lock.close()
        shutil.copy(place / "traces" / f"{job.label}.a1.html", page)
        result = read_results(place)[job]
    page.write_text(page.read_text(encoding="utf-8").replace("<p class=facts>", NOTE + "<p class=facts>", 1), encoding="utf-8")
    return result


if __name__ == "__main__":
    file = Path(sys.argv[1]) if len(sys.argv) > 1 else PAGE
    print(f"{file}: right = {make(file)['done']}")
