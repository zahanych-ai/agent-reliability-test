"""The benchmark's side: tasks, simulated apps, grading.

Only this file sees the grader's checks. The agent gets the text of the task and the apps, nothing else: it runs against
a server process that holds the simulated apps and is never given the checks.

AutomationBench is (c) 2026 Zapier, Inc., MIT licence. It is used from its own folder and not copied here.
"""

import copy
import importlib
import json
import pickle
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from . import standin

CACHE = Path(__file__).resolve().parent.parent / ".cache"  # compiled Python files go here, not into the benchmark's folder
DOMAINS = ("sales", "marketing", "operations", "support", "finance", "hr")


class Task(BaseModel):
    name: str
    domain: str
    system: str
    text: str
    info: dict[str, Any]  # start state of the apps and the grader's checks: for new_world() and grade() only


class Verdict(BaseModel):
    passed: bool  # the benchmark's own yes or no: every check holds
    score: float  # share of the checks that hold
    checks: int
    unwanted: int  # checks that held before the agent started and no longer hold: it broke something
    unclear: int  # checks of the kind "this message must not say ..." that also fail if the message was never sent
    failed: list[dict[str, Any]]


def use(folder: Path) -> None:
    """Makes the benchmark in this folder importable, without writing anything into it."""
    sys.pycache_prefix = str(CACHE)
    if not (folder / "automationbench").is_dir():
        raise SystemExit(f"No AutomationBench code in {folder}. Set OFFICE_AGENT_BENCHMARK to its folder.")
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    standin.install()


def read_tasks(folder: Path) -> list[Task]:
    """All tasks that the benchmark in this folder defines. Needs a fresh process for each folder."""
    use(folder)
    tasks = []
    for domain in DOMAINS:
        module = importlib.import_module(f"automationbench.domains.{domain}")
        for row in getattr(module, f"get_{domain}_dataset")():
            info = json.loads(row["info"]) if isinstance(row["info"], str) else row["info"]
            system, user = row["prompt"]
            if (system["role"], user["role"]) != ("system", "user"):
                raise ValueError(f"{info['task_name']}: expected one system and one user message")
            tasks.append(Task(name=info["task_name"], domain=domain, system=system["content"], text=user["content"], info=info))
    return tasks


def load_tasks(file: Path) -> dict[str, Task]:
    tasks = [Task.model_validate_json(line) for line in file.read_text().splitlines()]
    return {task.name: task for task in tasks}


def new_world(task: Task) -> Any:
    """The simulated apps at the start of a task, set up like AutomationBenchEnv.setup_state does it."""
    from automationbench.runner import compute_allowed_services, strip_none_values
    from automationbench.schema.world import WorldState
    from automationbench.tools.api.impl.google_sheets import initialize_protected_rows

    start = strip_none_values(copy.deepcopy(task.info["initial_state"]))
    checks = checks_of(task)
    world = WorldState(**start)
    initialize_protected_rows(world, checks)
    world.meta.allowed_services = compute_allowed_services(start, checks, task.info.get("zapier_tools", []))
    return world


def checks_of(task: Task) -> list[dict[str, Any]]:
    from automationbench.runner import strip_none_values

    return [strip_none_values(check) for check in task.info["assertions"]]


def grade(task: Task, world: Any) -> Verdict:
    """The benchmark's own grader on the state in which the agent left the apps."""
    from automationbench.rubric import partial_credit, task_completed_correctly
    from automationbench.rubric.registry import AssertionRegistry
    from automationbench.runner import strip_none_values

    checks = checks_of(task)
    start = strip_none_values(copy.deepcopy(task.info["initial_state"]))
    state = {"info": {"assertions": checks}, "world": world, "initial_state": start}
    score = partial_credit(state)
    before, unwanted, unclear = new_world(task), 0, 0
    for check in checks:
        if check.get("scored") is False or check.get("excluded") is True or AssertionRegistry.check(world, check):
            continue
        if AssertionRegistry.check(before, check):
            unwanted += 1
        elif AssertionRegistry.is_negative(check["type"]):
            unclear += 1
    return Verdict(
        passed=task_completed_correctly(state) == 1.0,
        score=score,
        checks=len(checks),
        unwanted=unwanted,
        unclear=unclear,
        failed=[r for r in state.get("_assertion_results", []) if not r["passed"] and not r["excluded"]],
    )


def save_world(world: Any, file: Path) -> None:
    """Pickle, because the apps keep a log of what was read that their JSON form leaves out and the grader needs."""
    part = file.with_suffix(".part")
    part.write_bytes(pickle.dumps(world))
    part.replace(file)


def load_world(file: Path) -> Any:
    return pickle.loads(file.read_bytes())  # written by save_world on this machine, never received from elsewhere
