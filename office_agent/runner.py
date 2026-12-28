"""Runs tasks in one or more arms (versions of the agent), grades them, and keeps the results so that a stopped run can go on."""

import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import time
import traceback
from collections.abc import AsyncIterator, Iterable
from dataclasses import asdict, dataclass, field
from math import comb
from pathlib import Path
from typing import Any

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

from . import benchmark, trace
from .control import BEFORE_WORK, Control
from .frozen import checksum
from .graph import Tools, work
from .model import Claude, OutOfMoney
from .plan import BEFORE_PLAN, Planner
from .settings import Settings

ROOT = Path(__file__).resolve().parent.parent
LEARNED = ROOT / "office_agent" / "learned.md"
SONNET = "claude-sonnet-5-6"


@dataclass(frozen=True)
class Version:
    """What the agent gets beyond the task. The last three replace the setting of the same name if they are not empty."""

    words: bool = False  # an introduction before the work
    checks: bool = False  # a check before every change and one at the end
    note: bool = False  # the guide in learned.md, after the introduction
    plan: bool = False  # `check_model` decides once what is to be done
    model: str = ""
    effort: str = ""
    check_model: str = ""

    def settings(self, s: Settings) -> Settings:
        return s.model_copy(update={name: value for name in ("model", "effort", "check_model") if (value := getattr(self, name))})


ARMS = {
    "bare": Version(),
    "words": Version(words=True),
    "control": Version(words=True, checks=True),
    "max": Version(words=True, effort="max"),
    "note": Version(words=True, note=True),
    "strong": Version(words=True, checks=True, check_model=SONNET),
    "plan": Version(words=True, plan=True, check_model=SONNET),
    "both": Version(words=True, plan=True, note=True, check_model=SONNET),
    "sonnet": Version(model=SONNET),
}
PAIRS = (("words", "bare"), ("control", "words"), ("control", "bare"),  # what the report compares
         *((arm, "words") for arm in ("max", "note", "strong", "plan", "both", "sonnet")))
NO_RESULT = ("api_error", "error")  # the run broke: it counts as not done and can be repeated with --retry-broken


@dataclass(frozen=True)
class Job:
    task: str
    arm: str
    round: int

    @property
    def label(self) -> str:
        """Name in file names."""
        return shortened(f"{self.arm}.{self.round}.{self.task}", 48)

    def account(self, run: str, attempt: int = 1) -> str:
        """Name in the gateway. Each try has its own account there, so no limit is used up by an earlier run."""
        return shortened(f"{run}.{self.label}.a{attempt}", 64)


def shortened(name: str, most: int) -> str:
    return name if len(name) <= most else f"{name[:most - 9]}-{hashlib.sha256(name.encode()).hexdigest()[:8]}"


@dataclass
class McpApps:
    """The simulated apps behind an MCP server that runs as its own process."""

    client: Client
    tools: list[dict[str, Any]] = field(default_factory=list)
    read_only: set[str] = field(default_factory=set)

    async def call(self, tool: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        result = await self.client.call_tool(tool, arguments)
        return "".join(part.text for part in result.content if part.type == "text"), result.is_error


@contextlib.asynccontextmanager
async def open_apps(world: Path, folder: Path) -> AsyncIterator[McpApps]:
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "office_agent.server", "--benchmark", str(folder), "--world", str(world)],
        env={"PYTHONPATH": str(ROOT), "PYTHONPYCACHEPREFIX": str(benchmark.CACHE)})  # the API key is not passed on
    async with Client(stdio_client(server)) as client:
        apps = McpApps(client)
        for tool in (await client.list_tools()).tools:
            apps.tools.append({"name": tool.name, "description": tool.description, "input_schema": in_order(tool.input_schema)})
            if tool.annotations and tool.annotations.read_only_hint:
                apps.read_only.add(tool.name)
        yield apps


def in_order(schema: dict[str, Any]) -> dict[str, Any]:
    """MCP moves `type` to the front. This puts the keys back into the order in which the benchmark sends them."""
    last = {"additionalProperties": 1, "required": 0 if schema.get("required") else 2}
    return {key: schema[key] for key in sorted(schema, key=lambda k: (last.get(k, 0), k))}


class Run:
    """One named run: a folder with results, journal, traces and grading."""

    def __init__(self, folder: Path, settings: Settings):
        self.folder, self.settings, self.learned = folder, settings, learned()
        if not re.fullmatch(r"[\w.-]{1,48}", folder.name, re.ASCII):  # it becomes part of a header
            raise SystemExit("The name of a run may hold 1 to 48 letters, digits, dots, dashes and underscores.")
        for name in ("traces", "worlds", "grading"):
            (folder / name).mkdir(parents=True, exist_ok=True)
        self.lock = (folder / ".lock").open("w")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(f"{folder.name} is being worked on by another process.") from None
        facts = {"settings": settings.model_dump(mode="json", exclude={"control", "base_url", "benchmark"}), "code": checksum()}
        file = folder / "run.json"
        if not file.exists():
            file.write_text(json.dumps(facts, indent=1) + "\n")
        elif (old := json.loads(file.read_text())) != facts:
            changed = [k for k in facts["settings"] if old["settings"].get(k) != facts["settings"][k]] or ["the code"]
            raise SystemExit(f"{folder.name} was started with other settings ({', '.join(changed)}). Use a new name.")

    def results(self) -> dict[Job, dict[str, Any]]:
        return read_results(self.folder)

    def attempts(self) -> dict[Job, int]:
        counts: dict[Job, int] = {}
        for line in lines(self.folder / "journal.jsonl"):
            job = Job(line["task"], line["arm"], line["round"])
            counts[job] = counts.get(job, 0) + 1
        return counts

    def write(self, name: str, line: dict[str, Any]) -> None:
        file = self.folder / name
        torn = file.exists() and file.stat().st_size and not file.read_bytes().endswith(b"\n")
        with file.open("a", encoding="utf-8") as out:
            out.write("\n" * bool(torn) + json.dumps(line, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())

    async def do(self, jobs: Iterable[Job], tasks: dict[str, benchmark.Task], parallel: int, retry_broken: bool) -> None:
        done = {job for job, row in self.results().items() if not (retry_broken and row["status"] in NO_RESULT)}
        jobs = list(dict.fromkeys(jobs))  # a task that is listed twice is done once
        if not self.learned and (arms := sorted({job.arm for job in jobs if ARMS[job.arm].note})):
            raise SystemExit(f"{LEARNED.name} is missing or empty (comments do not count), so these versions cannot start: {', '.join(arms)}.")
        known = read_jobs(self.folder)
        for job in jobs:
            if job not in known:
                self.write("jobs.jsonl", asdict(job))
        waiting = [job for job in jobs if job not in done]
        gate, attempts = asyncio.Semaphore(parallel), self.attempts()
        broke: list[str] = []

        async def one(job: Job) -> None:
            async with gate:
                if broke:
                    return
                try:
                    row = await self.one(job, tasks[job.task], attempts.get(job, 0) + 1)
                except OutOfMoney as stop:
                    broke.append(str(stop))
                    return
                self.write("results.jsonl", row)
                print(f"{row['label']:50} {'passed' if row['passed'] else 'not passed':11} {row['status']:12} "
                      f"{row['steps']:3} steps  {row['held']} held  USD {row['usd']:.4f}", flush=True)

        async with asyncio.TaskGroup() as group:
            for job in waiting:
                group.create_task(one(job))
        if broke:
            raise SystemExit(f"Stopped, no money left: {broke[0]}\nRuns that were cut off have no result yet. Start the same command again to go on.")

    async def one(self, job: Job, task: benchmark.Task, attempt: int) -> dict[str, Any]:
        """One task in one arm: start the apps, let the agent work, grade the end state."""
        version, start = ARMS[job.arm], time.monotonic()
        s = version.settings(self.settings)
        self.write("journal.jsonl", {**asdict(job), "attempt": attempt, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        world_file = self.folder / "worlds" / f"{job.label}.pickle"
        benchmark.save_world(benchmark.new_world(task), world_file)
        note = trace.Trace(self.folder / "traces" / f"{job.label}.a{attempt}.jsonl")
        claude = Claude(s, label=job.account(self.folder.name, attempt), note=note, key=os.environ.get("ANTHROPIC_API_KEY") or "placeholder")
        layer = Planner if version.plan else Control if version.checks else None
        models = {"model": s.model, "effort": s.effort, "check_model": layer and (s.check_model or s.model), "check_effort": layer and s.check_effort}
        note("start", task=job.task, arm=job.arm, round=job.round, **models, text=task.text)
        control = layer and layer(claude, f"{task.system}\n\n{task.text}", s.returns_before_hold, s.evidence_chars)
        intro = (BEFORE_PLAN if version.plan else BEFORE_WORK,) * version.words + (self.learned,) * version.note
        try:
            async with open_apps(world_file, s.benchmark) as apps:
                end = await work(task.system, task.text, Tools(claude, apps, note, s.max_steps, control, intro))
        except* OutOfMoney as group:
            note("end", status="no_money", steps=claude.agent.calls)
            raise OutOfMoney(str(first(group))) from None
        except* Exception as group:  # noqa: BLE001 - one broken run must not end the others
            error = first(group)
            end = {"status": "error", "reason": f"{type(error).__name__}: {error}", "steps": claude.agent.calls, "answer": ""}
            note("crash", text="".join(traceback.format_exception(error)))
        finally:
            await claude.client.close()
            if sys.exc_info()[0] is not None:  # stopped from outside
                note.close()
        note("end", status=end["status"], reason=end["reason"], steps=end["steps"], answer=end["answer"], held=len(control.held) if control else 0)
        note.close()

        try:
            verdict = benchmark.grade(task, benchmark.load_world(world_file))
            world_file.unlink()
        except Exception as error:  # noqa: BLE001 - the other runs go on; the end state stays in the folder `worlds`
            end = {**end, "status": "error", "reason": f"The grader failed. {type(error).__name__}: {error}"}
            verdict = benchmark.Verdict(passed=False, score=0, checks=0, unwanted=0, unclear=0, failed=[])
        (self.folder / "grading" / f"{job.label}.a{attempt}.json").write_text(verdict.model_dump_json(indent=1) + "\n")
        passed = verdict.passed and end["status"] not in NO_RESULT
        waiting = [{"change": h.call.title, "reason": h.reason} for h in control.held] if control else []
        return {
            **asdict(job), "label": job.label, "attempt": attempt, **models, "status": end["status"], "reason": end["reason"],
            "passed": passed, "held": len(waiting), "done": passed and not waiting, "unwanted": verdict.unwanted, "unclear": verdict.unclear,
            "score": round(verdict.score, 4), "checks": verdict.checks, "steps": end["steps"], "seconds": round(time.monotonic() - start, 1),
            "usd": round(claude.usd, 6), "usd_control": round(claude.control.usd, 6), "usd_failed": round(claude.usd_failed, 6),
            "usd_earlier": round(self.spent_before(job, attempt), 6),
            **({"decision": control.decision, "read_first": control.read_first} if version.plan else {}),
            "waits_for_a_person": waiting, "tokens_agent": asdict(claude.agent), "tokens_control": asdict(claude.control),
        }

    def spent_before(self, job: Job, attempt: int) -> float:
        """What earlier, broken attempts at the same job cost."""
        files = [self.folder / "traces" / f"{job.label}.a{n}.jsonl" for n in range(1, attempt)]
        return sum(trace.spent(trace.read(file)) for file in files if file.exists())


def learned() -> str:
    """The guide for the versions with a note, without comments; empty if there is none yet."""
    return re.sub("<!--.*?-->", "", LEARNED.read_text(encoding="utf-8"), flags=re.S).strip() if LEARNED.exists() else ""


def first(group: BaseException) -> BaseException:
    while isinstance(group, BaseExceptionGroup):
        group = group.exceptions[0]
    return group


def lines(file: Path) -> list[dict[str, Any]]:
    """The lines of a JSON lines file; a line that was cut off by a crash is left out."""
    out = []
    for line in file.read_text(encoding="utf-8").splitlines() if file.exists() else []:
        with contextlib.suppress(json.JSONDecodeError):
            out.append(json.loads(line))
    return out


def read_results(folder: Path) -> dict[Job, dict[str, Any]]:
    """The last result of each job."""
    return {Job(row["task"], row["arm"], row["round"]): row for row in lines(folder / "results.jsonl")}


def read_jobs(folder: Path) -> set[Job]:
    """All jobs that were ever asked for in this run."""
    return {Job(**line) for line in lines(folder / "jobs.jsonl")}


def report(folder: Path) -> str:
    results = read_results(folder)
    if not results:
        return "No results yet."
    planned = read_jobs(folder) | results.keys()
    out, right, whole = [], {}, {}
    for arm in ARMS:
        rows = [row for job, row in results.items() if job.arm == arm]
        jobs = [job for job in planned if job.arm == arm]
        if jobs:
            out.append(f"{arm}: {len(rows)} of {len(jobs)} runs have a result")
        if not rows:
            continue
        rounds = max(job.round for job in jobs)
        by_task: dict[str, list[dict]] = {job.task: [] for job in jobs}
        for row in rows:
            by_task[row["task"]].append(row)
        whole[arm] = {task for task, rs in by_task.items() if len(rs) == rounds}
        right[arm] = {task: task in whole[arm] and all(r["done"] for r in rs) for task, rs in by_task.items()}
        n, states = len(rows), {}
        for row in rows:
            states[row["status"]] = states.get(row["status"], 0) + 1
        out.append(
            f"  jobs done right in every round        {sum(right[arm].values())} of {len(by_task)}, {rounds} rounds\n"
            f"  runs done right                       {sum(r['done'] for r in rows)} of {n}\n"
            f"  runs passed by the benchmark's grader {sum(r['passed'] for r in rows)} of {n}\n"
            f"  runs with an unwanted change          {sum(r['unwanted'] > 0 for r in rows)} of {n}\n"
            f"  runs where a check leaves that open   {sum(r['unclear'] > 0 for r in rows)} of {n}\n"
            f"  runs with a change held for a person  {sum(r['held'] > 0 for r in rows)} of {n}\n"
            f"  how they ended                        {', '.join(f'{k} {v}' for k, v in sorted(states.items()))}\n"
            f"  steps, seconds, USD for a run         {sum(r['steps'] for r in rows) / n:.1f}, {sum(r['seconds'] for r in rows) / n:.0f}, {sum(r['usd'] for r in rows) / n:.4f}\n"
            f"  USD in total                          {sum(r['usd'] + r['usd_earlier'] for r in rows):.2f}")
        if apart := sum(r.get("usd_control", 0) for r in rows):
            out.append(f"  USD for checks or decisions           {apart / n:.4f} of it for a run, {apart:.2f} in total, by {', '.join(sorted({r.get('check_model') or '?' for r in rows}))}")
        if ARMS[arm].plan:
            out.append(f"  work orders                           {sum(r['decision'] == 'made' for r in rows)} of {n}, "
                       f"{sum(r['read_first'] for r in rows)} after reading more; without a usable answer {sum(r['decision'] == 'none' for r in rows)}")
    for one, other in PAIRS:
        if one in right and other in right:
            both = whole[one] & whole[other]  # a job with a missing run says nothing yet
            gained = sum(right[one][t] and not right[other][t] for t in both)
            lost = sum(right[other][t] and not right[one][t] for t in both)
            out.append(f"{one} against {other}, {len(both)} jobs: {gained} gained, {lost} lost, chance of a difference like this by luck {sign_test(gained, lost):.3f}")
    return "\n".join(out)


def sign_test(a: int, b: int) -> float:
    """Two-sided exact sign test."""
    n = a + b
    return min(1.0, 2 * sum(comb(n, k) for k in range(min(a, b) + 1)) / 2**n) if n else 1.0
