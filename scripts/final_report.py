"""The numbers of the first final test, as the plan fixed them before the run: a table and the same as JSON.

    python scripts/final_report.py HAIKU_RUN SONNET_RUN [--jobs 30] [--rounds 5] [--json FILE]

The first run holds the versions bare, words and control, the second one bare. Counted here from results.jsonl, apart from
`python -m office_agent report`; a test compares the two. A run that broke or ended at a limit counts as not done. The count
for the known fault of the grader stands beside the result and changes nothing, see issue_65.py.
"""

import argparse
import json
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import issue_65  # noqa: E402
from office_agent import frozen  # noqa: E402

PLAN = {"haiku": ("bare", "words", "control"), "sonnet": ("bare",)}
PAIRS = (("main", "haiku control", "haiku bare"), ("second", "haiku words", "haiku bare"), ("second", "haiku control", "haiku words"),
         ("second", "haiku control", "sonnet bare"))
BROKEN, LIMITS = ("error", "api_error"), ("step_limit", "cost_limit")


def find(name: str) -> Path:
    folder = Path(name) if (Path(name) / "results.jsonl").exists() else ROOT / "runs" / name
    if not (folder / "results.jsonl").exists():
        raise SystemExit(f"No results in {name}.")
    return folder


def lines_of(file: Path) -> list[dict[str, Any]]:
    out = []
    for line in file.read_text(encoding="utf-8").split("\n") if file.exists() else []:
        try:
            out.append(json.loads(line))
        except ValueError:  # empty, or cut off when the program was stopped
            continue
    return out


def results_of(folder: Path) -> list[dict[str, Any]]:
    """The last result of each run: a repeated one replaces the broken one."""
    last = {(row["task"], row["arm"], row["round"]): row for row in lines_of(folder / "results.jsonl")}
    return list(last.values())


def luck(gained: int, lost: int) -> float:
    """Two-sided exact sign test: how often a fair coin splits at least as unevenly."""
    n, ways = gained + lost, 1
    row = [ways := ways * (n - k + 1) // k if k else 1 for k in range(n + 1)]  # how many ways to get k heads in n throws
    return float(Fraction(sum(w for k, w in enumerate(row) if abs(2 * k - n) >= abs(gained - lost)), 2**n))


def numbers(folder: Path, version: str) -> tuple[dict[str, Any], dict[str, bool | None], list]:
    """The numbers of one version, for each job whether it is right in every round (None: a round is missing), and the cases of issue 65."""
    rows = [row for row in results_of(folder) if row["arm"] == version]
    planned = {(job["task"], job["round"]) for job in lines_of(folder / "jobs.jsonl") if job["arm"] == version} | {(r["task"], r["round"]) for r in rows}
    rounds = max((n for _, n in planned), default=0)
    done = {(row["task"], row["round"]): row["done"] for row in rows}
    jobs: dict[str, bool | None] = {}
    for task in sorted({task for task, _ in planned}):
        ends = [done.get((task, n)) for n in range(1, rounds + 1)]
        jobs[task] = None if None in ends else all(ends)
    found, without = issue_65.look(folder, rows)
    marked, ended = issue_65.touched(found), {}
    for row in rows:
        ended[row["status"]] = ended.get(row["status"], 0) + 1

    def mean(key: str) -> float | None:
        return sum(row[key] for row in rows) / len(rows) if rows else None

    return {
        "jobs": len(jobs), "rounds": rounds, "runs_planned": len(planned), "runs_with_result": len(rows),
        "jobs_right_in_every_round": sum(right is True for right in jobs.values()),
        "runs_right": sum(row["done"] for row in rows),
        "mean_share_of_checks": mean("score"),
        "runs_with_unwanted_change": sum(row["unwanted"] > 0 for row in rows),
        "runs_held": sum(row["held"] > 0 for row in rows),
        "usd_per_run": mean("usd"), "seconds_per_run": mean("seconds"),
        "usd_total": sum(row["usd"] + row["usd_earlier"] for row in rows),
        "runs_broken": sum(ended.get(s, 0) for s in BROKEN), "runs_at_a_limit": sum(ended.get(s, 0) for s in LIMITS),
        "runs_repeated": sum(row["attempt"] > 1 for row in rows), "ended": dict(sorted(ended.items())),
        "issue_65_passed_runs": len(marked),
        "issue_65_jobs_right_in_every_round": sum(right is True and any(task == t for t, _ in marked) for task, right in jobs.items()),
        "issue_65_open_passed_runs": len({(r["task"], r["round"]) for r, c in found if r["passed"] and not c.counts} - marked),
        "runs_without_log": len(without),
    }, jobs, found


def compare(one: dict[str, bool | None], other: dict[str, bool | None]) -> dict[str, Any]:
    both = [task for task in one if one[task] is not None and other.get(task) is not None]
    gained, lost = ([t for t in both if a[t] and not b[t]] for a, b in ((one, other), (other, one)))
    return {"jobs": len(both), "gained": len(gained), "lost": len(lost), "luck": luck(len(gained), len(lost)), "jobs_gained": gained, "jobs_lost": lost}


def report(haiku: Path, sonnet: Path, jobs: int, rounds: int) -> tuple[dict[str, Any], str]:
    folders = {"haiku": haiku, "sonnet": sonnet}
    versions, right, lists, differs = {}, {}, [], []
    names = {name: set() for name in folders}
    for name, folder in folders.items():
        facts = json.loads((folder / "run.json").read_text())
        if name not in facts["settings"]["model"]:
            differs.append(f"{folder.name} was made with {facts['settings']['model']}, not with {name.capitalize()}")
        if facts["code"] != frozen.checksum():
            differs.append(f"{folder.name} was made with another version of the program")
        there = {row["arm"] for row in results_of(folder)} | {job["arm"] for job in lines_of(folder / "jobs.jsonl")}
        if there != set(PLAN[name]):
            differs.append(f"{folder.name} holds {', '.join(sorted(there))}; the plan has {', '.join(PLAN[name])}")
        for version in (v for v in ("bare", "words", "control") if v in there):
            key = f"{name} {version}"
            n, right[key], found = numbers(folder, version)
            versions[key] = {"model": facts["settings"]["model"], "run": folder.name, "version": version, **n}
            names[name] |= right[key].keys()
            if (n["jobs"], n["rounds"], n["runs_planned"]) != (jobs, rounds, jobs * rounds):
                differs.append(f"{key}: {n['jobs']} jobs and {n['rounds']} rounds, {n['runs_planned']} runs")
            if n["runs_with_result"] != n["runs_planned"]:
                differs.append(f"{key}: {n['runs_planned'] - n['runs_with_result']} runs have no result yet; such jobs are left out of the comparisons")
            if n["runs_broken"]:
                differs.append(f"{key}: {n['runs_broken']} runs broke; repeat them with --retry-broken, at most twice, after that they count as not done")
            if n["runs_without_log"]:
                differs.append(f"{key}: {n['runs_without_log']} runs have no log, so issue 65 was not looked up there")
            if found:
                lists.append(f"{key}\n{issue_65.listed(found)}")
    if names["haiku"] != names["sonnet"]:
        differs.append("the two runs do not hold the same jobs")
    if differ := frozen.changed():
        differs.append("changed since FROZEN.txt: " + ", ".join(differ))
    pairs = [{"kind": kind, "version": a, "against": b, **compare(right[a], right[b])} for kind, a, b in PAIRS if a in right and b in right]
    for p in pairs:
        if versions[p["version"]]["rounds"] != versions[p["against"]]["rounds"]:
            differs.append(f"{p['version']} against {p['against']}: not the same number of rounds, so the comparison is not fair")
    data = {"differs_from_plan": differs, "versions": versions, "comparisons": pairs}
    return data, as_text(data, lists)


def as_text(data: dict[str, Any], lists: list[str]) -> str:
    versions, runs = data["versions"], lambda key: lambda v: f"{v[key]} of {v['runs_planned']}"
    shown = lambda key, form: lambda v: "-" if v[key] is None else format(v[key], form)  # noqa: E731
    rows = (
        ("jobs done right in every round", lambda v: f"{v['jobs_right_in_every_round']} of {v['jobs']}"),
        ("runs done right", runs("runs_right")),
        ("mean share of checks passed", shown("mean_share_of_checks", ".3f")),
        ("runs with an unwanted change", runs("runs_with_unwanted_change")),
        ("runs with a change held for a person", runs("runs_held")),
        ("USD for a run", shown("usd_per_run", ".4f")),
        ("seconds for a run", shown("seconds_per_run", ".0f")),
        ("USD in total, with repeated runs", shown("usd_total", ".2f")),
        ("runs that broke, that ended at a limit", lambda v: f"{v['runs_broken']}, {v['runs_at_a_limit']}"),
        ("runs that needed a second start", lambda v: str(v["runs_repeated"])),
        ("grader issue 65: passed runs it may have touched", lambda v: f"{v['issue_65_passed_runs']} of {v['runs_planned']}"),
        ("... jobs right in every round with such a run", lambda v: str(v["issue_65_jobs_right_in_every_round"])),
        ("... passed runs that a person has to look at", lambda v: str(v["issue_65_open_passed_runs"])),
    )
    out = ["As planned." if not data["differs_from_plan"] else "DIFFERS FROM THE PLAN:\n" + "\n".join(f"- {line}" for line in data["differs_from_plan"]), "",
           f"| | {' | '.join(versions)} |", "|---|" + "---|" * len(versions)]
    out += [f"| {title} | {' | '.join(cell(v) for v in versions.values())} |" for title, cell in rows]
    out += ["", "| Comparison, jobs right in every round | jobs | gained | lost | chance of luck |", "|---|---|---|---|---|"]
    out += [f"| {p['kind']}: {p['version']} against {p['against']} | {p['jobs']} | {p['gained']} | {p['lost']} | {p['luck']:.4f} |" for p in data["comparisons"]]
    return "\n".join([*out, "", "Cases for grader issue 65, for a person to look at:", *(lists or ["none"])])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("haiku", help="name of the run with the three versions, or its folder")
    parser.add_argument("sonnet", help="name of the run with the version bare, or its folder")
    parser.add_argument("--jobs", type=int, default=30)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--json", type=Path, help="write the JSON to this file; without it, it is printed below the table")
    o = parser.parse_args()
    data, text = report(find(o.haiku), find(o.sonnet), o.jobs, o.rounds)
    print(text)
    if o.json:
        o.json.write_text(json.dumps(data, indent=1) + "\n")
    else:
        print("\n" + json.dumps(data, indent=1))


if __name__ == "__main__":
    main()
