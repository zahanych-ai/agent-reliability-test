"""Command line.

    python -m office_agent tasks  --from FOLDER --out FILE       read the tasks out of a copy of the benchmark
    python -m office_agent run    --name NAME --tasks FILE       work on tasks and grade them; the same command goes on after a stop
    python -m office_agent report --name NAME                    the numbers of a run
    python -m office_agent settings | freeze | check-frozen
"""

import argparse
import asyncio
from pathlib import Path

from . import benchmark, frozen
from .runner import ARMS, ROOT, Job, Run, report
from .settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser(prog="office_agent", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("tasks")
    p.add_argument("--from", dest="source", type=Path, required=True, help="folder that holds `automationbench/`")
    p.add_argument("--out", type=Path, required=True)
    p = commands.add_parser("run")
    p.add_argument("--name", required=True)
    p.add_argument("--tasks", type=Path, required=True, help="file made by `tasks`")
    p.add_argument("--list", type=Path, help="text file with the names of the tasks to run; without it all are run")
    p.add_argument("--arms", help=f"one or more of {','.join(ARMS)}; without it the setting OFFICE_AGENT_CONTROL decides between control and bare")
    p.add_argument("--rounds", type=int, default=1)
    p.add_argument("--parallel", type=int, default=4)
    p.add_argument("--retry-broken", action="store_true", help="repeat runs that ended with an error of the API or of the programme")
    p.add_argument("--frozen", action="store_true", help="refuse to run if the code differs from FROZEN.txt")
    p = commands.add_parser("report")
    p.add_argument("--name", required=True)
    for name in ("settings", "freeze", "check-frozen"):
        commands.add_parser(name)
    o = parser.parse_args()

    if o.command == "tasks":
        tasks = benchmark.read_tasks(o.source)
        o.out.write_text("".join(task.model_dump_json() + "\n" for task in tasks), encoding="utf-8")
        print(f"{len(tasks)} tasks written to {o.out}")
    elif o.command == "run":
        run(o)
    elif o.command == "report":
        print(report(ROOT / "runs" / o.name))
    elif o.command == "settings":
        for name, value in Settings().model_dump(mode="json").items():
            print(f"OFFICE_AGENT_{name.upper():22} {value}")
    elif o.command == "freeze":
        frozen.write()
        print(f"{len(frozen.checksums())} files written to {frozen.FILE.name}")
    elif differ := frozen.changed():
        raise SystemExit("Changed since FROZEN.txt: " + ", ".join(differ))
    else:
        print("Nothing changed since FROZEN.txt.")


def run(o: argparse.Namespace) -> None:
    if o.frozen and (differ := frozen.changed()):
        raise SystemExit("Changed since FROZEN.txt: " + ", ".join(differ))
    settings = Settings()
    arms = o.arms.split(",") if o.arms else ["control" if settings.control else "bare"]
    if set(arms) - ARMS.keys():
        raise SystemExit(f"Arms are {', '.join(ARMS)}.")
    benchmark.use(settings.benchmark)
    tasks = benchmark.load_tasks(o.tasks)
    names = o.list.read_text().split() if o.list else list(tasks)
    if missing := [name for name in names if name not in tasks]:
        raise SystemExit(f"Not in {o.tasks}: {', '.join(missing)}")
    jobs = [Job(name, arm, n) for n in range(1, o.rounds + 1) for name in names for arm in arms]
    asyncio.run(Run(ROOT / "runs" / o.name, settings).do(jobs, tasks, o.parallel, o.retry_broken))
    print(report(ROOT / "runs" / o.name))


if __name__ == "__main__":
    main()
