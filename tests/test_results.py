"""The numbers in the texts follow from the published tables."""

import re
import tempfile
import unittest
from pathlib import Path

from .office import ROOT

import final_table

DETAILS, README = (ROOT / "docs/details.md").read_text(), (ROOT / "README.md").read_text()
VERSIONS = ("haiku bare", "haiku words", "haiku control", "sonnet bare")


def in_100(chance):
    return int(chance * 100 + 0.5)


def counted(runs):
    return {name: final_table.numbers(rows) for name, rows in runs.items()}


class BothFinalTests(unittest.TestCase):
    def setUp(self):
        self.first, self.confirming = final_table.read(), final_table.confirming()
        self.numbers, self.again = counted(self.first), counted(self.confirming)
        self.words, self.max = self.again["haiku words"], self.again["haiku max"]

    def test_the_tables_are_complete(self):
        self.assertEqual(tuple(self.first), VERSIONS)
        own = final_table.read(final_table.CONFIRM)
        self.assertEqual({(name, row["effort"], row["second_model"]) for name, rows in own.items() for row in rows}, {("haiku words", "medium", ""), ("haiku max", "max", "")})
        runs = [{(row["job"], row["round"]) for row in rows} for rows in [*self.first.values(), *own.values()]]
        self.assertEqual((len(runs[0]), len({job for job, _ in runs[0]})), (150, 30))
        for rows, name in zip(runs, [*self.first, *own], strict=True):
            self.assertEqual(rows, runs[0], name)
        for n in [*self.numbers.values(), self.words, self.max]:
            self.assertEqual((n["runs"], n["runs that did not finish"]), (150, 0))

    def test_the_table(self):
        columns = [*(self.numbers[name] for name in VERSIONS), self.words, self.max]
        for title, key, form in (("Jobs right in all five rounds, of 30", "jobs right in all rounds", "d"), ("Runs right, of 150", "runs right", "d"),
                                 ("Mean share of checks passed", "mean share of checks", ".3f"),
                                 ("Runs with an unwanted change, of 150", "runs with an unwanted change", "d"),
                                 ("USD for a run", "USD for a run", ".3f"), ("Seconds for a run", "seconds for a run", ".0f")):
            row = re.search(rf"^\| \**{re.escape(title)}\**[^|]*\|(.*)\|$", DETAILS, re.M)[1]
            self.assertEqual([cell.strip(" *") for cell in row.split("|")], [format(n[key], form) for n in columns], title)
        for runs, usd in ((600, sum(n["USD in total"] for n in self.numbers.values())), (300, self.words["USD in total"] + self.max["USD in total"])):
            self.assertIn(f"({runs} runs, USD {usd:.2f})", DETAILS)
        self.assertEqual(sum(n["runs with a held change"] for n in columns), 0)

    def test_the_confirming_test(self):
        words, sonnet, _ = final_table.comparisons(self.confirming, final_table.CONFIRM_PAIRS)
        self.assertIn(f"Against `words`, `max` gained {words[2]} jobs and lost {words[3]}. By luck alone a split at least this uneven happens in about {words[4] * 10_000:.0f} of 10,000", DETAILS)
        self.assertIn(f"Against Sonnet alone, `max` gained {sonnet[2]} job and lost {sonnet[3]} (by luck: about {sonnet[4] * 1000:.0f} in 1,000)", DETAILS)
        self.assertIn(f"{self.max['USD for a run'] / self.numbers['sonnet bare']['USD for a run']:.0%} of a run with Sonnet", DETAILS)
        self.assertEqual(round(self.max["USD for a run"] / self.words["USD for a run"], 1), 4.7)  # "nearly five times"
        self.assertEqual([round(self.max["seconds for a run"] / n["seconds for a run"]) for n in (self.words, self.numbers["sonnet bare"])], [4, 4])
        unwanted = {row["job"] for row in self.confirming["haiku max"] if row["unwanted_changes"]}
        self.assertIn(f"{self.max['runs with an unwanted change']} of 150 runs with `max` made an unwanted change, in {len(unwanted)} different jobs", DETAILS)
        right = [sum(row["right"] for row in self.confirming["haiku max"] if row["job"] == job) for job in {row["job"] for row in self.confirming["haiku max"]}]
        self.assertIn(f"{right.count(5)} jobs were right every time, {right.count(4)} four times of five, {right.count(0)} never", DETAILS)
        self.assertEqual(right.count(5) + right.count(4) + right.count(0), 30)
        self.assertIn(f"It did {self.max['jobs right in all rounds']} and {self.max['runs right']}.", DETAILS)
        self.assertIn(f"{self.words['issue 65, passed runs'] + self.max['issue 65, passed runs']} passed runs, {self.words['issue 65, passed runs']} of `words` "
                      f"and {self.max['issue 65, passed runs']} of `max`", DETAILS)

    def test_the_same_money_by_lot(self):
        lot = final_table.by_lot(self.confirming["haiku words"], self.first["sonnet bare"], self.max["USD for a run"])
        self.assertIn(f"Give {lot['for Sonnet']:.0%} of the jobs to Sonnet and the rest to `words`, by lot: that costs as much as `max` and would do about {lot['jobs'] * 30:.0f} jobs", DETAILS)
        self.assertEqual(final_table.by_lot(self.first["haiku words"], self.first["sonnet bare"], self.numbers["sonnet bare"]["USD for a run"])["runs"], 149 / 150)

    def test_the_first_final_test(self):
        main, words, checks, model = final_table.comparisons(self.first)
        self.assertIn(f"Haiku gained {main[2]} jobs and lost {main[3]} against Haiku alone. By luck alone a split at least this uneven happens in {in_100(main[4])} of 100", DETAILS)
        self.assertIn(f"`words` against `bare`: {words[2]} gained, {words[3]} lost ({in_100(words[4])} in 100). "
                      f"`control` against `words`: {checks[2]} gained, {checks[3]} lost (no sign", DETAILS)
        self.assertEqual((model[2], checks[4]), (0, 1.0))
        self.assertIn(f"did {model[3]} jobs that Haiku `control` did not, and lost none (less than 1 in 10,000)", DETAILS)
        self.assertLess(model[4], 1 / 10_000)
        self.assertIn(f"still made an unwanted change in {self.numbers['haiku control']['runs with an unwanted change']} of 150 runs", DETAILS)
        counts = [self.numbers[name]["issue 65, passed runs"] for name in VERSIONS]
        one_job = sum(row["issue_65"] for rows in self.first.values() for row in rows if row["job"] == "sales.docusign_void_and_resend")
        self.assertIn("{} passed runs are touched ({}, {}, {} and {}). {} of them are one job".format(sum(counts), *counts, one_job), DETAILS)

    def test_the_short_readme(self):
        """The main numbers are there, and every "N of 30", "N of 150" and so on is a number of one of the tables."""
        for text in (f"{self.max['jobs right in all rounds']} of 30", f"{self.numbers['sonnet bare']['jobs right in all rounds']} of 30",
                     f"{self.max['runs with an unwanted change']} of 150", "final_table.py --confirm"):
            self.assertIn(text, README)
        tables = [self.numbers, self.again, *(counted(final_table.read(table)) for table in (final_table.PRACTICE, final_table.VERSIONS))]
        known = {(n[key], n[whole]) for table in tables for n in table.values()
                 for key, whole in (("jobs right in all rounds", "jobs"), ("runs right", "runs"), ("runs with an unwanted change", "runs"))}
        for part, whole in re.findall(r"\b(\d+) of (?:the |its )?(30|42|60|83|84|120|150)\b", README):
            self.assertIn((int(part), int(whole)), known)

    def test_a_table_from_own_runs(self):
        with tempfile.TemporaryDirectory(prefix="office-agent-") as folder:
            place, line = Path(folder), '{"task": "%s", "arm": "bare", "round": %d, "label": "x", "attempt": 1, "status": "finished", "passed": true, "done": true, ' \
                '"unwanted": 0, "held": 0, "score": 1.0, "seconds": 2.5, "usd": 0.01, "usd_earlier": 0.02}\n'
            (place / "results.jsonl").write_text("".join(line % (job, n) for job in "ab" for n in (1, 2)))
            self.assertEqual(final_table.write(place, place, place / "table.csv"), 8)
            made = final_table.read(place / "table.csv")
        self.assertEqual({name: len(rows) for name, rows in made.items()}, {"haiku bare": 4, "sonnet bare": 4})
        self.assertAlmostEqual(final_table.numbers(made["haiku bare"])["USD in total"], 0.12)


class NewVersions(unittest.TestCase):
    def setUp(self):
        self.runs = final_table.read(final_table.VERSIONS)
        self.numbers = counted(self.runs)

    def test_the_table_is_complete(self):
        jobs, sonnet = (ROOT / "screening.txt").read_text().split(), "claude-sonnet-5-6"
        rounds = {"haiku words": 2, "haiku max": 2, "haiku plan": 2, "haiku note": 2, "haiku both": 1, "haiku strong": 1, "sonnet bare": 1}
        self.assertEqual({name: n["rounds"] for name, n in self.numbers.items()}, rounds)
        for name, rows in self.runs.items():
            missing = {(job, n) for job in jobs for n in range(1, rounds[name] + 1)} - {(row["job"], row["round"]) for row in rows}
            self.assertEqual((len(missing), len(rows)), (name == "haiku plan", 42 * rounds[name] - len(missing)), name)
            self.assertEqual({(row["effort"], row["second_model"]) for row in rows},
                             {("max" if name == "haiku max" else "medium", sonnet if name in ("haiku plan", "haiku both", "haiku strong") else "")}, name)
        self.assertIn(f"{sum(map(len, self.runs.values()))} runs, USD {sum(n['USD in total'] for n in self.numbers.values()):.2f}, each a line", DETAILS)

    def test_the_table_in_the_details(self):
        for name, n in self.numbers.items():
            rows, words = final_table.same_rounds(self.runs[name], self.runs["haiku words"])
            line = (f"{n['runs right']} of {n['runs']} ({n['runs right'] / n['runs']:.0%}) | {sum(row['right'] for row in words)} | "
                    f"{n['runs with an unwanted change']} | {n['USD for a run']:.3f} | {n['seconds for a run']:.0f} |")
            if name == "haiku words":
                self.assertIn(f"`words` itself: {n['runs right']} of 84, an unwanted change in {n['runs with an unwanted change']}, "
                              f"USD {n['USD for a run']:.3f} and {n['seconds for a run']:.0f} seconds", DETAILS)
            elif name == "sonnet bare":
                self.assertIn(f"| Sonnet `bare` | {line} |", DETAILS)
            else:
                lot = final_table.by_lot(words, self.runs["sonnet bare"], final_table.numbers(rows)["USD for a run"])
                self.assertIn(f"| `{name.removeprefix('haiku ')}` | {line} {lot['runs']:.0%} |", DETAILS)

    def test_the_words_about_them(self):
        chance = {name: in_100(final_table.compare_runs(self.runs[name], self.runs["haiku words"])[2]) for name in ("haiku max", "haiku plan")}
        self.assertIn(f"A difference like that of `max` happens in {chance['haiku max']} of 100 tests, of `plan` in {chance['haiku plan']}", DETAILS)
        first, second = ({name: sum(row["right"] for row in rows if row["round"] == n) for name, rows in self.runs.items()} for n in (1, 2))
        self.assertIn(f"`words` did {first['haiku words']} runs right in the first round and {second['haiku words']} in the second", DETAILS)
        self.assertEqual([first[name] - first["haiku words"] for name in ("haiku max", "haiku plan")], [3, 3])
        within = {row["job"] for row in self.runs["sonnet bare"] if row["right"]}
        counts = [sum(row["right"] for row in self.runs[name] if (row["job"] in within) is there) for there in (True, False) for name in ("haiku max", "haiku words")]
        self.assertIn("from the {} jobs that Sonnet did too ({} of 44 instead of {}). On the 20 others nothing changed ({} of 40 with both)".format(len(within), *counts[:3]), DETAILS)
        self.assertEqual(counts[2], counts[3])

    def test_chance_with_the_job_as_the_unit(self):
        def runs(*rights):
            return [{"job": job, "round": n, "right": right} for job, rounds in enumerate(rights) for n, right in enumerate(rounds)]
        self.assertEqual(final_table.compare_runs(runs([1, 1], [1, 1]), runs([0, 0], [0, 0])), (4, 0, 0.5))  # two jobs, not four runs
        self.assertEqual(final_table.compare_runs(runs([1], [0]), runs([0], [1])), (1, 1, 1.0))
        self.assertEqual(final_table.compare_runs(runs([1, 1], [1, 1], [1]), runs([0], [0])), (2, 0, 0.5))  # only what both did


class Practice(unittest.TestCase):
    def setUp(self):
        self.runs = final_table.read(final_table.PRACTICE)
        self.numbers = counted(self.runs)

    def test_the_table_is_complete(self):
        draws = {n: set((ROOT / f"practice-{n}.txt").read_text().split()) for n in (2, 3)}
        for name, rows in self.runs.items():
            wanted, rounds = ((2, 3), (1, 2)) if name.startswith("haiku") else ((3,), (1,))
            runs = sorted((int(row["draw"]), row["job"], row["round"]) for row in rows)
            self.assertEqual(runs, sorted((draw, job, n) for draw in wanted for job in draws[draw] for n in rounds), name)
            self.assertEqual(self.numbers[name]["runs that did not finish"], 0, name)
        self.assertEqual(set(self.runs), {"haiku bare", "haiku words", "haiku control", "sonnet bare", "sonnet control"})

    def test_the_table_in_the_details(self):
        for version in ("bare", "words", "control"):
            n = self.numbers[f"haiku {version}"]
            self.assertIn(f"| `{version}` | {n['jobs right in all rounds']} of 60 | {n['runs right']} of 120 | {n['USD for a run']:.3f} |", DETAILS)
        self.assertIn(f"in {self.numbers['haiku control']['runs with a held change']} of the 120 runs with `control`", DETAILS)

    def test_the_comparisons_in_the_details(self):
        both, words, checks, sonnet = final_table.comparisons(self.runs, final_table.PRACTICE_PAIRS)
        self.assertIn(f"`control` against `bare`: {both[2]} jobs gained, {both[3]} lost. By luck alone, a split like this happens once in 1,000 times", DETAILS)
        self.assertEqual(round(1 / both[4], -2), 1000)
        self.assertIn(f"`words` against `bare`: {words[2]} gained, {words[3]} lost ({in_100(words[4])} in 100)", DETAILS)
        self.assertIn(f"`control` against `words`: {checks[2]} gained, {checks[3]} lost ({in_100(checks[4])} in 100)", DETAILS)
        bare, control = self.numbers["sonnet bare"], self.numbers["sonnet control"]
        self.assertIn(f"{bare['runs right']} right without the introduction and the checks, {control['runs right']} with them ({sonnet[2]} gained, {sonnet[3]} lost), "
                      f"and they cost {in_100(control['USD for a run'] / bare['USD for a run'] - 1)}% more "
                      f"(USD {control['USD for a run']:.3f} for a run instead of {bare['USD for a run']:.3f})", DETAILS)


if __name__ == "__main__":
    unittest.main()
