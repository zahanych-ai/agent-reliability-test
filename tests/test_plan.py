"""The newer versions: other models and effort, the guide, and above all the plan, in which a larger model decides once."""

import json
from pathlib import Path
from unittest.mock import patch

from .office import DONE, GMAIL, GO, ALL_GOOD, READ, RIGHT, TASK, WRONG, Office, call, found, get, say, send, use

from office_agent import frozen, runner
from office_agent.control import BEFORE_WORK, CHECK_RULES
from office_agent.plan import BEFORE_PLAN, NO_ORDER, PLAN_RULES, WAITS

HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-6"
LOOK, INBOX = use(get(f"{GMAIL}/m1")), get(GMAIL)


def order(*changes, read=(), leave=(), report="B-17 is confirmed."):
    """An answer of the person in charge: changes as (where, what, values, source)."""
    return say(json.dumps({"read_first": [dict(zip(("where", "what_for"), x)) for x in read], "changes": [dict(zip(("where", "what", "values", "source"), x)) for x in changes],
                           "leave_out": [dict(zip(("what", "why"), x)) for x in leave], "report": report}))


ORDER = order((f"e-mail to {RIGHT}", "Confirm the payment.", "Text: Invoice B-17 over 240.00 EUR is paid.", "Confirm to the supplier Birke by e-mail"),
              leave=[(f"No mail to {WRONG}.", "Birker is another company.")])
MORE = order(read=[("the message m1", "the address of Birke")], report="")
NOTHING = order(report="")


def words_in(message):
    """All text of a message, the answers of the apps included."""
    parts = message["content"] if isinstance(message["content"], list) else [{"text": message["content"]}]
    return "\n".join(part.get("text") or part.get("content") or "" for part in parts)


class Plan(Office):
    def setUp(self):
        super().setUp()
        guide = Path(self.folder.parent) / "learned.md"
        guide.write_text("<!-- for people -->\nRead twice.\n")
        change = patch.object(runner, "LEARNED", guide)
        change.start()
        self.addCleanup(change.stop)

    def do(self, scripts, *options, **settings):
        return super().do(scripts, *options, **{"model": HAIKU, **settings})

    def asked(self):
        """The requests to the person in charge or the checker."""
        return [body for body in self.sent if not body.get("tools")]

    def told(self, text):
        """How many requests of the agent end with a message that holds this text."""
        return sum(text in words_in(body["messages"][-1]) for body in self.sent if body.get("tools"))

    def order_of_events(self, arm="plan", attempt=1):
        kinds = {"call": lambda e: e["kind"], "decision": lambda e: e["decision"]}
        return [kinds.get(e["event"], lambda e: e["event"])(e) for e in self.all_events(arm, attempt) if e["event"] in ("call", "waits", "decision", "compare")]

    def all_events(self, arm, attempt):
        file = self.folder / "traces" / f"{runner.Job(TASK.name, arm, 1).label}.a{attempt}.jsonl"
        return [json.loads(line) for line in file.read_text().splitlines()]

    def test_nothing_is_changed_before_the_decision(self):
        search = call("api_search", query="send a message", top_k=3)
        rows = self.do({"plan": [use(search, get(f"{GMAIL}/m1")), use(send(WRONG), get(f"{GMAIL}/m2"), text="Birker wrote it."), ORDER, use(send(RIGHT)), DONE, DONE]})
        row = rows["plan"]
        self.assertEqual((row["done"], row["unwanted"], row["status"], row["steps"], row["decision"], row["read_first"]), (True, 0, "finished", 5, "made", False))
        self.assertEqual(self.order_of_events(), ["read", "read", "waits", "read", "made", "change", "compare"])
        [question] = self.asked()
        self.assertEqual((question["model"], question["output_config"]["effort"], question["max_tokens"], question["system"][0]["text"]), (SONNET, "medium", 16_000, PLAN_RULES))
        text = words_in(question["messages"][0])
        for words in (TASK.system, TASK.text, "Invoice B-17, 240.00 EUR", "Invoice K-17, 420.00 EUR", f"To: {WRONG}", "here in clear", "Birker wrote it."):
            self.assertIn(words, text)  # also what was read in the same step as the change
        self.assertIn("searched the catalogue of app functions for: send a message", text)
        found_functions = next(e["answer"] for e in self.events("plan", "call") if e["title"] == "api_search")
        self.assertNotIn(found_functions[:80], text)
        self.assertEqual([self.told(words) for words in (WAITS, "None of your changes has been made so far. This is the work order", "Compare what you have done")], [1, 1, 1])
        self.assertEqual(self.told("Text: Invoice B-17 over 240.00 EUR is paid."), 2)  # the order, and once more to compare
        self.assertEqual(self.told("Birker is another company."), 2)
        self.assertEqual(self.events("plan", "decision")[0]["no_source"], [])

    def test_the_introduction_keeps_its_two_points(self):
        points = BEFORE_WORK.rpartition("\n\n")[0]
        self.assertTrue(BEFORE_PLAN.startswith(points + "\n\n") and "\n2. " in points)
        self.assertNotIn("compared with the task", BEFORE_PLAN)
        self.do({"plan": [DONE, ORDER, DONE, DONE], "both": [DONE, ORDER, DONE, DONE], "note": [DONE]})
        firsts = {tuple(part["text"] for part in body["messages"][0]["content"]) for body in self.sent if body.get("tools") and len(body["messages"]) == 1}
        self.assertEqual(firsts, {(TASK.text, BEFORE_PLAN), (TASK.text, BEFORE_PLAN, "Read twice."), (TASK.text, BEFORE_WORK, "Read twice.")})
        self.assertNotIn("Read twice.", json.dumps(self.asked()))  # the guide is for the small model only

    def test_what_is_missing_is_read_once_then_the_decision_comes(self):
        again = json.loads(ORDER["text"]) | {"read_first": [{"where": "m2", "what_for": "more"}]}  # asks for more a second time: too late
        for steps in ([LOOK, use(send(WRONG)), MORE, LOOK, use(send(WRONG)), say(json.dumps(again)), use(send(RIGHT)), DONE, DONE],
                      [LOOK, use(send(WRONG)), MORE, LOOK, DONE, ORDER, use(send(RIGHT)), DONE, DONE]):  # says it is finished instead of sending a change
            with self.subTest(steps=len(steps)):
                self.setUp()
                row = self.do({"plan": steps})["plan"]
                self.assertEqual((row["done"], row["unwanted"], row["decision"], row["read_first"], row["tokens_control"]["calls"]), (True, 0, "made", True, 2))
                decisions = [e for e in self.order_of_events() if e not in ("read", "waits")]
                self.assertEqual(decisions, ["read first", "made", "change", "compare"])
                self.assertEqual(self.told("- the message m1: the address of Birke"), 1)
                one, two = self.asked()
                self.assertEqual(without_marks(two["messages"])[:1], without_marks(one["messages"]))  # one conversation
                self.assertEqual([m["role"] for m in two["messages"]], ["user", "assistant", "user"])
                self.assertIn("second and last time", words_in(two["messages"][-1]))
                self.assertGreater([e for e in self.all_events("plan", 1) if e["event"] == "answer" and e["by"] == "control"][1]["tokens"]["cache_read"], 0)

    def test_who_only_wants_to_read_the_second_time_does_not_decide(self):
        row = self.do({"plan": [LOOK, use(send(WRONG)), MORE, use(send(RIGHT)), MORE, MORE, use(send(RIGHT)), DONE]})["plan"]
        self.assertEqual((row["done"], row["decision"], row["read_first"], row["tokens_control"]["calls"]), (True, "none", True, 3))

    def test_an_agent_that_changes_nothing_gets_a_decision_too(self):
        row = self.do({"plan": [READ, DONE, ORDER, use(send(RIGHT)), DONE, DONE]})["plan"]
        self.assertEqual((row["done"], row["decision"], row["steps"]), (True, "made", 5))
        self.assertIn("It has changed nothing.", words_in(self.asked()[0]["messages"][0]))
        self.setUp()
        row = self.do({"plan": [READ, DONE, order(report="Nothing is to be paid."), DONE, DONE]})["plan"]
        self.assertEqual((row["status"], row["decision"], self.told("Nothing is to be changed.")), ("finished", "made", 2))

    def test_an_unusable_answer_does_not_end_the_run(self):
        for bad in ([say("no JSON")] * 2, [{"stop": "refusal"}] * 2, [{"stop": "schema_enforcement_failed", "text": "{}"}] * 2, [NOTHING] * 2,
                    [ORDER | {"stop": "max_tokens"}, {"stop": "refusal"}]):
            with self.subTest(bad=bad):
                self.setUp()
                rows = self.do({"plan": [READ, use(send(RIGHT)), *bad, use(send(RIGHT)), DONE]})
                self.assertEqual((rows["plan"]["done"], rows["plan"]["status"], rows["plan"]["decision"], rows["plan"]["steps"]), (True, "finished", "none", 4))
                self.assertEqual(self.order_of_events(), ["read", "read", "waits", "none", "change"])
                self.assertEqual((self.told(NO_ORDER), len(self.asked())), (1, 2))
        self.setUp()
        rows = self.do({"plan": [READ, DONE, say("no JSON"), say("no JSON")]})
        self.assertEqual((rows["plan"]["status"], rows["plan"]["decision"], rows["plan"]["steps"]), ("finished", "none", 2))
        self.setUp()
        self.assertEqual(self.do({"plan": [READ, use(send(RIGHT)), say("no JSON"), ORDER, use(send(RIGHT)), DONE, DONE]})["plan"]["decision"], "made")

    def test_half_a_change_is_not_shown_to_the_person_in_charge(self):
        row = self.do({"plan": [READ, use(send(WRONG)) | {"stop": "max_tokens"}, use(send(RIGHT)), ORDER, use(send(RIGHT)), DONE, DONE]})["plan"]
        self.assertEqual((row["done"], row["tokens_control"]["calls"]), (True, 1))
        self.assertNotIn(f"To: {WRONG}", words_in(self.asked()[0]["messages"][0]))

    def test_a_stopped_run_goes_on_from_the_start_of_the_job(self):
        steps = {"plan": [READ, use(send(WRONG)), MORE | {"output_tokens": 10_000}, LOOK, use(send(WRONG)), ORDER, use(send(RIGHT)), DONE, DONE]}
        with self.assertRaisesRegex(SystemExit, "no money"):
            self.do(steps, "--limit-usd", "0.25")  # enough for the first question, not for what the second can cost
        self.assertEqual((runner.read_results(self.folder), len(self.asked())), ({}, 1))
        self.assertEqual(self.order_of_events(), ["read", "read", "waits", "read first", "read", "waits"])
        self.do(steps, rounds=2)
        rows = runner.read_results(self.folder)
        self.assertEqual([(row["done"], row["decision"], row["read_first"], row["tokens_control"]["calls"]) for row in rows.values()], [(True, "made", True, 2)] * 2)
        self.assertEqual({job.round: row["attempt"] for job, row in rows.items()}, {1: 2, 2: 1})
        self.do(steps, rounds=2)
        self.assertEqual(self.sent, [])

    def test_the_cost_limit_holds(self):
        dear = ORDER | {"output_tokens": 16_000}  # USD 0.16
        row = self.do({"plan": [READ, use(send(RIGHT)), dear, use(send(RIGHT)), DONE, DONE]}, max_usd=0.15)["plan"]
        self.assertEqual((row["status"], row["passed"], row["steps"], self.order_of_events()[-1]), ("cost_limit", False, 2, "made"))
        self.assertLess(row["usd"], 0.2)
        self.setUp()
        row = self.do({"plan": [use(get(f"{GMAIL}/m1")) | {"output_tokens": 60_000}, use(send(RIGHT)) | {"output_tokens": 60_000}, ORDER]}, max_usd=0.05)["plan"]
        self.assertEqual((row["status"], row["decision"], self.asked()), ("cost_limit", "not asked", []))

    def test_the_step_limit_holds(self):
        row = self.do({"plan": [READ, LOOK, DONE]}, max_steps=3)["plan"]
        self.assertEqual((row["status"], row["steps"], row["decision"], self.asked()), ("finished", 3, "not asked", []))
        self.setUp()
        row = self.do({"plan": [READ, use(send(RIGHT)), ORDER, use(send(RIGHT))]}, max_steps=3)["plan"]
        self.assertEqual((row["status"], row["steps"], row["passed"]), ("step_limit", 3, False))

    def test_without_a_guide_nothing_starts(self):
        for text in (None, "", " \n", "<!-- to be\nwritten -->\n"):
            for arm in ("note", "both"):
                with self.subTest(text=text, arm=arm):
                    runner.LEARNED.unlink(missing_ok=True)
                    if text is not None:
                        runner.LEARNED.write_text(text)
                    with self.assertRaisesRegex(SystemExit, f"learned.md is missing or empty.*{arm}"):
                        self.do({"bare": [DONE], arm: [DONE]})
                    self.assertEqual((self.sent, (self.folder / "journal.jsonl").exists()), ([], False))
        self.assertEqual(self.do({"words": [DONE]})["words"]["status"], "finished")  # the others do not need it

    def test_the_guide_counts_as_code(self):
        with patch.object(frozen, "ROOT", self.folder.parent):
            (self.folder.parent / "office_agent").mkdir()
            for name in ("practice.txt", "practice-2.txt", "requirements.txt", "office_agent/a.py", "office_agent/learned.md"):
                (self.folder.parent / name).write_text(name)
            before = frozen.checksum()
            (self.folder.parent / "office_agent" / "learned.md").write_text("Another guide.")
            self.assertNotEqual(before, frozen.checksum())

    def test_one_run_holds_all_versions_each_with_its_own_models(self):
        plain, checked, planned = [READ, use(send(RIGHT)), DONE], [READ, use(send(RIGHT)), GO, DONE, ALL_GOOD], [READ, use(send(RIGHT)), ORDER, use(send(RIGHT)), DONE, DONE]
        scripts = {arm: planned if v.plan else checked if v.checks else plain for arm, v in runner.ARMS.items()}
        rows = self.do(scripts)
        self.assertEqual({arm: row["done"] for arm, row in rows.items()}, dict.fromkeys(runner.ARMS, True))
        models = {"bare": (HAIKU, "medium", None), "words": (HAIKU, "medium", None), "control": (HAIKU, "medium", HAIKU), "max": (HAIKU, "max", None), "note": (HAIKU, "medium", None),
                  "strong": (HAIKU, "medium", SONNET), "plan": (HAIKU, "medium", SONNET), "both": (HAIKU, "medium", SONNET), "sonnet": (SONNET, "medium", None)}
        for arm, expected in models.items():
            [start], answers = self.events(arm, "start"), self.events(arm, "answer")
            for facts in (rows[arm], start):
                self.assertEqual((facts["model"], facts["effort"], facts["check_model"]), expected, arm)
            self.assertEqual({a["model"] for a in answers}, {expected[0], expected[2] or expected[0]}, arm)
            self.assertEqual(rows[arm]["usd_control"] > 0, expected[2] is not None, arm)
        used = {(body["model"], body["output_config"]["effort"], bool(body.get("tools")), body["system"][0]["text"]) for body in self.sent}
        self.assertEqual(used, {(HAIKU, "medium", True, TASK.system), (HAIKU, "max", True, TASK.system), (SONNET, "medium", True, TASK.system),
                                (HAIKU, "medium", False, CHECK_RULES), (SONNET, "medium", False, CHECK_RULES), (SONNET, "medium", False, PLAN_RULES)})
        self.assertAlmostEqual(sum(line["cost_usd"] for line in self.booked), sum(row["usd"] for row in rows.values()), places=5)
        report = runner.report(self.folder)
        for arm in ("max", "note", "strong", "plan", "both", "sonnet"):
            self.assertIn(f"{arm} against words, 1 jobs: 0 gained, 0 lost", report)
        self.assertEqual((report.count("USD for checks or decisions"), report.count(f"in total, by {SONNET}"), report.count("1 of 1, 0 after reading more; without a usable answer 0")), (4, 3, 2))

    def test_strong_is_control_with_another_checker(self):
        no = found((1, "against", "Confirm to the supplier Birke", "Another supplier."))
        self.do({"control": [READ, use(send(WRONG)), no, use(send(RIGHT)), GO, DONE, ALL_GOOD], "strong": [READ, use(send(WRONG)), no, use(send(RIGHT)), GO, DONE, ALL_GOOD]})
        shapes = {model: [(body["system"][0]["text"], body["output_config"], body["max_tokens"], len(body["messages"])) for body in self.asked() if body["model"] == model] for model in (HAIKU, SONNET)}
        self.assertEqual(len(shapes[HAIKU]), 3)
        self.assertEqual(shapes[HAIKU], shapes[SONNET])

    def test_the_page_shows_the_decision(self):
        self.do({"plan": [READ, use(send(WRONG)), MORE, use(send(WRONG)), ORDER, use(send(RIGHT)), DONE, DONE]})
        page = next((self.folder / "traces").glob("*.html")).read_text()
        for words in ("waits for the decision", "something has to be read first", "the work order", "Birker is another company.", "to be compared", f"with {SONNET}"):
            self.assertIn(words, page)


def without_marks(messages):
    return [{**m, "content": [{k: v for k, v in part.items() if k != "cache_control"} for part in m["content"]]} for m in messages]
