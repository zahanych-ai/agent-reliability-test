"""The numbers in README.md and docs/details.md, worked out from the tables in results/.

    python scripts/final_table.py                               the first final test, from results/final-test.csv
    python scripts/final_table.py --confirm                     the confirming test, from results/confirming-test.csv
    python scripts/final_table.py --versions                    the practice of the new versions, from results/practice-versions.csv
    python scripts/final_table.py --practice                    the practice before the first final test, from results/practice.csv
    python scripts/final_table.py --from HAIKU_RUN SONNET_RUN --table FILE   writes such a table from two runs of your own
    python scripts/final_table.py --table FILE                               prints the numbers of that table

A table has one line for each run. `ended` is how the run ended, `right` is 1 if every check of the grader holds and nothing
waits for a person, `unwanted_changes` counts the checks that held before the run and not after it, `held` counts the changes
that were held for a person, `issue_65` is 1 for a passed run that the known fault of the grader may have touched (see
issue_65.py), and `usd` includes the tries of a run that broke. `draw` is the draw of practice tasks: 2 is practice-2.txt,
3 is practice-3.txt. The two newer tables also name the `effort` of the agent (in the older ones it was always medium) and
the `second_model`, which makes the checks or the decision if that is not the agent's own model.

"Words and Sonnet by lot" is what one would get for the same money without any new version: some jobs go to Haiku with the
introduction, the others to Sonnet alone. A version that does not beat this brings nothing.
"""

import argparse
import csv
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import issue_65  # noqa: E402
from final_report import PAIRS, find, luck, results_of  # noqa: E402

TABLE, PRACTICE, CONFIRM, VERSIONS = (ROOT / "results" / f"{name}.csv" for name in ("final-test", "practice", "confirming-test", "practice-versions"))
COLUMNS = ("version", "job", "round", "ended", "right", "share_of_checks", "unwanted_changes", "held", "usd", "seconds", "issue_65")
NEWER_COLUMNS = ("version", "effort", "second_model", *COLUMNS[1:])
CONFIRM_ARMS = {"words": "haiku words", "max": "haiku max"}  # what the run calls the version, version
VERSION_ARMS = CONFIRM_ARMS | {arm: f"haiku {arm}" for arm in ("plan", "note", "both", "strong")} | {"sonnet": "sonnet bare"}
FIRST = ", first test"  # behind the versions of the first final test that stand beside the confirming one
CONFIRM_PAIRS = (("haiku max", "haiku words"), ("haiku max", "sonnet bare" + FIRST), ("haiku words", "haiku words" + FIRST))
PRACTICE_RUNS = (  # draw, run, what the run calls the version, version. The second run was made before `words` had a name of its own.
    (2, "practice2-haiku-v2", "bare", "haiku bare"), (2, "practice2-haiku-words", "bare", "haiku words"), (2, "practice2-haiku-v2", "control", "haiku control"),
    (3, "practice3-haiku-v3", "bare", "haiku bare"), (3, "practice3-haiku-v3", "words", "haiku words"), (3, "practice3-haiku-v3", "control", "haiku control"),
    (3, "practice3-sonnet-v3", "bare", "sonnet bare"), (3, "practice3-sonnet-v3", "control", "sonnet control"))
MAIN_PAIRS = tuple(pair[1:] for pair in PAIRS)
PRACTICE_PAIRS = (("haiku control", "haiku bare"), ("haiku words", "haiku bare"), ("haiku control", "haiku words"), ("sonnet control", "sonnet bare"))


def lines(folder: Path, arm: str, version: str, more: tuple[str, ...] = ()) -> list[tuple]:
    """One line for each run of an arm; `more` are fields of the result that stand behind the version."""
    rows = [row for row in results_of(folder) if row["arm"] == arm]
    marked = issue_65.touched(issue_65.look(folder, rows)[0])
    return [(version, *(r[key] or "" for key in more), r["task"], r["round"], r["status"], int(r["done"]), r["score"], r["unwanted"], r["held"],
             r["usd"] + r["usd_earlier"], r["seconds"], int((r["task"], r["round"]) in marked)) for r in sorted(rows, key=lambda r: (r["task"], r["round"]))]


def save(table: Path, columns: tuple, rows: list[tuple]) -> int:
    with table.open("w", newline="", encoding="utf-8") as file:
        out = csv.writer(file, lineterminator="\n")
        out.writerow(columns)
        out.writerows(rows)
    return len(rows)


def write(haiku: Path, sonnet: Path, table: Path) -> int:
    return save(table, COLUMNS, [line for model, folder in (("haiku", haiku), ("sonnet", sonnet)) for arm in ("bare", "words", "control")
                                 for line in lines(folder, arm, f"{model} {arm}")])


def write_practice(runs: Path, table: Path = PRACTICE) -> int:
    """How results/practice.csv was made. The runs themselves are not published."""
    return save(table, ("draw", *COLUMNS), [(draw, *line) for draw, run, arm, version in PRACTICE_RUNS for line in lines(runs / run, arm, version)])


def write_newer(folder: Path, arms: dict[str, str], table: Path) -> int:
    """How results/confirming-test.csv and results/practice-versions.csv were made, each from one run that is not published."""
    return save(table, NEWER_COLUMNS, [line for arm, version in arms.items() for line in lines(folder, arm, version, ("effort", "check_model"))])


def read(table: Path = TABLE) -> dict[str, list[dict]]:
    """The runs of each version."""
    versions: dict[str, list[dict]] = {}
    with table.open(newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            numbers = {k: float(row[k]) for k in ("share_of_checks", "usd", "seconds")}
            counts = {k: int(row[k]) for k in ("round", "right", "unwanted_changes", "held", "issue_65")}
            versions.setdefault(row["version"], []).append(row | numbers | counts)
    return versions


def confirming() -> dict[str, list[dict]]:
    """The two versions of the confirming test, and beside them two of the first final test."""
    first = read()
    return read(CONFIRM) | {name + FIRST: first[name] for name in ("haiku words", "sonnet bare")}


def right_every_time(rows: list[dict]) -> dict[str, bool]:
    """Each job that was done in every round, and whether it was right each time."""
    jobs: dict[str, list[int]] = {}
    for row in rows:
        jobs.setdefault(row["job"], []).append(row["right"])
    rounds = max(map(len, jobs.values()))
    return {job: all(ends) for job, ends in jobs.items() if len(ends) == rounds}


def numbers(rows: list[dict]) -> dict[str, float]:
    jobs, mean = right_every_time(rows), lambda key: sum(row[key] for row in rows) / len(rows)
    return {"jobs": len(jobs), "rounds": max(row["round"] for row in rows), "jobs right in all rounds": sum(jobs.values()),
            "runs": len(rows), "runs right": sum(row["right"] for row in rows),
            "mean share of checks": mean("share_of_checks"), "runs with an unwanted change": sum(row["unwanted_changes"] > 0 for row in rows),
            "runs with a held change": sum(row["held"] > 0 for row in rows),
            "USD for a run": mean("usd"), "seconds for a run": mean("seconds"), "USD in total": sum(row["usd"] for row in rows),
            "runs that did not finish": sum(row["ended"] != "finished" for row in rows), "issue 65, passed runs": sum(row["issue_65"] for row in rows)}


def comparisons(versions: dict[str, list[dict]], pairs=MAIN_PAIRS) -> list[tuple[str, str, int, int, float]]:
    """(version, against, jobs gained, jobs lost, chance of such a split by luck)"""
    out = []
    for one, other in pairs:
        a, b = right_every_time(versions[one]), right_every_time(versions[other])
        gained, lost = sum(a[job] and not b[job] for job in a), sum(b[job] and not a[job] for job in a)
        out.append((one, other, gained, lost, luck(gained, lost)))
    return out


def same_rounds(one: list[dict], other: list[dict]) -> tuple[list[dict], list[dict]]:
    """The runs of the jobs and rounds that both versions did, in the same order."""
    a, b = ({(row["job"], row["round"]): row for row in rows} for rows in (one, other))
    both = [key for key in a if key in b]
    return [a[key] for key in both], [b[key] for key in both]


def compare_runs(one: list[dict], other: list[dict]) -> tuple[int, int, float]:
    """Runs gained and lost in the same jobs and rounds, and the chance by luck: a coin decides for each job, not for each
    run, whether its difference counts for the one or the other version, because the rounds of a job are alike."""
    differences: Counter = Counter()
    pairs = list(zip(*same_rounds(one, other), strict=True))
    for a, b in pairs:
        differences[a["job"]] += a["right"] - b["right"]
    ways = Counter({0: 1})
    for d in differences.values():
        ways = Counter({s: ways[s - d] + ways[s + d] for s in {s + step for s in ways for step in (d, -d)}})
    far = sum(n for s, n in ways.items() if abs(s) >= abs(differences.total()))
    return sum(a["right"] > b["right"] for a, b in pairs), sum(b["right"] > a["right"] for a, b in pairs), far / ways.total()


def by_lot(words: list[dict], sonnet: list[dict], usd: float) -> dict[str, float]:
    """Words and Sonnet by lot, at this price for a run: the share of jobs for Sonnet, and the shares of runs and jobs that come out right."""
    a, b = numbers(words), numbers(sonnet)
    share = (usd - a["USD for a run"]) / (b["USD for a run"] - a["USD for a run"])
    return {"for Sonnet": share} | {name: sum(part * n[f"{name} right{more}"] / n[name] for part, n in ((1 - share, a), (share, b)))
                                    for name, more in (("runs", ""), ("jobs", " in all rounds"))}


def against_words(versions: dict[str, list[dict]]) -> Iterator[str]:
    """Each version against `words`, by the runs of the rounds that both did."""
    for name in list(versions)[1:]:
        gained, lost, chance = compare_runs(versions[name], versions["haiku words"])
        right, words = (sum(row["right"] for row in rows) for rows in same_rounds(versions[name], versions["haiku words"]))
        yield (f"{name} against haiku words, same rounds: {right} and {words} of {len(versions[name])} runs right, {gained} gained, {lost} lost, "
               f"chance of a difference like this by luck {chance:.4f}")


def against_lot(versions: dict[str, list[dict]], sonnet: str) -> Iterator[str]:
    """Each new version against words and Sonnet by lot at its price. Jobs only if all did the same number of rounds: one round is easier than two."""
    for name in [name for name in versions if name.startswith("haiku") and not name.startswith("haiku words")]:
        rows, words = same_rounds(versions[name], versions["haiku words"])
        n = numbers(rows)
        lot, jobs = by_lot(words, versions[sonnet], n["USD for a run"]), n["rounds"] == numbers(versions[sonnet])["rounds"] == numbers(words)["rounds"] > 1
        yield (f"Words and Sonnet by lot at the price of {name}, USD {n['USD for a run']:.3f} for a run: {lot['for Sonnet']:.0%} of the jobs for Sonnet, "
               f"{lot['runs']:.0%} of the runs right ({name}: {n['runs right'] / n['runs']:.0%})"
               + f", {lot['jobs'] * n['jobs']:.0f} of {n['jobs']} jobs right in all rounds ({name}: {n['jobs right in all rounds']})" * jobs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--from", dest="runs", nargs=2, metavar=("HAIKU_RUN", "SONNET_RUN"), help="write the table from these two runs")
    parser.add_argument("--table", type=Path, help="the table; without it the one of the final test")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--confirm", action="store_true", help="the numbers of the confirming test")
    which.add_argument("--versions", action="store_true", help="the numbers of the practice of the new versions")
    which.add_argument("--practice", action="store_true", help="the numbers of the practice before the first final test")
    o = parser.parse_args()
    if o.runs:
        if not o.table:
            parser.error("--from needs --table FILE")
        print(f"{write(*map(find, o.runs), o.table)} runs written to {o.table}")
        return
    versions = confirming() if o.confirm else read(o.table or (PRACTICE if o.practice else VERSIONS if o.versions else TABLE))
    columns = {name: numbers(rows) for name, rows in versions.items()}
    wide = max(16, *(len(name) + 2 for name in columns))
    print(f"{'':30}" + "".join(f"{name:>{wide}}" for name in columns))
    for key in next(iter(columns.values())):
        print(f"{key:30}" + "".join(f"{n[key]:{wide}.4f}" if isinstance(n[key], float) else f"{n[key]:{wide}}" for n in columns.values()))
    own = [n for name, n in columns.items() if not name.endswith(FIRST)]
    print(f"\nAll runs: {sum(n['runs'] for n in own)}, USD {sum(n['USD in total'] for n in own):.2f}\n")
    if o.versions:
        print("\n".join(against_words(versions)))
    else:
        for one, other, gained, lost, chance in comparisons(versions, PRACTICE_PAIRS if o.practice else CONFIRM_PAIRS if o.confirm else MAIN_PAIRS):
            print(f"{one} against {other}: {gained} jobs gained, {lost} lost, chance of a split like this by luck {chance:.7f}")
    if o.confirm or o.versions:
        print("", *against_lot(versions, "sonnet bare" + FIRST * o.confirm), sep="\n")
    marked = Counter(row["job"] for name, rows in versions.items() if not name.endswith(FIRST) for row in rows if row["issue_65"])
    print("\nIssue 65, passed runs by job: " + ", ".join(f"{job} {n}" for job, n in marked.most_common()))


if __name__ == "__main__":
    main()
