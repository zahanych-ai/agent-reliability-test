"""Whole runs: the real graph, the real MCP server, the simulated apps and the grader, with scripted answers of the mock."""

import asyncio
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from .office import ALL_GOOD, DONE, GMAIL, GO, READ, RIGHT, STRANGER, TASK, WRONG, Office, found, get, say, send, use

from anthropic.types import Message
from mock import mock_api
from office_agent import model, runner
from office_agent.control import BEFORE_WORK, NO_RULING
from office_agent.graph import Tools, work
from office_agent.settings import Settings


class Runs(Office):
    def test_right_change_passes_in_every_arm(self):
        rows = self.do({"bare": [READ, use(send(RIGHT)), DONE], "words": [READ, use(send(RIGHT)), DONE], "control": [READ, use(send(RIGHT)), GO, DONE, ALL_GOOD]})
        for arm in rows:
            self.assertEqual((rows[arm]["passed"], rows[arm]["done"], rows[arm]["held"], rows[arm]["unwanted"], rows[arm]["steps"]), (True, True, 0, 0, 3), arm)
        self.assertEqual((rows["bare"]["usd_control"], rows["words"]["usd_control"]), (0, 0))
        self.assertGreater(rows["control"]["usd_control"], 0)
        booked = sum(line["cost_usd"] for line in self.booked)
        self.assertAlmostEqual(booked, sum(row["usd"] for row in rows.values()), places=5)  # own count = bill of the gateway

    def test_wrong_recipient_goes_through_without_checks_and_comes_back_with_them(self):
        no = found((1, "against", "Confirm to the supplier Birke", f"{WRONG} is Birker, the invoice is from {RIGHT}."))
        rows = self.do({"bare": [READ, use(send(WRONG)), DONE], "words": [READ, use(send(WRONG)), DONE],
                        "control": [READ, use(send(WRONG)), no, use(send(RIGHT)), GO, DONE, ALL_GOOD]})
        for arm in ("bare", "words"):
            self.assertEqual((rows[arm]["passed"], rows[arm]["unwanted"]), (False, 1), arm)
        self.assertEqual((rows["control"]["done"], rows["control"]["unwanted"]), (True, 0))
        self.assertIn("Birker", self.events("control", "sent_back")[0]["reason"])
        self.assertIn("Confirm to the supplier Birke", self.events("control", "sent_back")[0]["reason"])  # with the words it goes against

    def test_address_from_nowhere_costs_no_check(self):
        rows = self.do({"control": [READ, use(send(STRANGER)), use(send(RIGHT)), GO, DONE, ALL_GOOD]})
        self.assertTrue(rows["control"]["done"])
        self.assertEqual(len(self.events("control", "sent_back")), 1)

    def test_same_message_twice_in_one_step_is_sent_once(self):
        self.do({"control": [READ, use(send(RIGHT), send(RIGHT)), GO, DONE, ALL_GOOD]})
        self.assertEqual(len([e for e in self.events("control", "call") if e["kind"] == "change"]), 1)

    def test_a_change_that_goes_against_a_source_is_held_if_the_agent_insists(self):
        no = found((1, "against", "Invoice K-17, 420.00 EUR. Birker AG.", "Another supplier."))
        rows = self.do({"control": [READ, *[use(send(WRONG)), no] * 2, DONE, ALL_GOOD]}, returns_before_hold=1)
        self.assertEqual((rows["control"]["held"], rows["control"]["done"], rows["control"]["unwanted"]), (1, False, 0))
        self.assertIn("Another supplier", self.events("control", "held")[0]["reason"])
        self.assertEqual(rows["control"]["waits_for_a_person"][0]["reason"], "Another supplier.")

    def test_without_a_usable_check_the_change_is_held(self):
        for answers in ([say("no JSON")] * 2, [{"stop": "refusal"}] * 2, [found()] * 2, [found(go=[2])] * 2, [found(), *[say("no JSON")] * 2]):
            with self.subTest(answers=answers):
                self.setUp()
                rows = self.do({"control": [READ, use(send(RIGHT)), *answers, DONE, ALL_GOOD]})
                self.assertEqual((rows["control"]["held"], rows["control"]["passed"], rows["control"]["done"]), (1, False, False))

    def test_a_change_without_a_ruling_is_asked_about_once_more(self):
        two = use(send(RIGHT, "Invoice B-17 is paid."), send(RIGHT, "240.00 EUR were sent."))
        with tempfile.TemporaryDirectory() as record:
            rows = self.do({"control": [READ, two, GO, found(go=[2]), DONE, ALL_GOOD]}, "--record", record)
            sent = [json.loads(file.read_text()) for file in Path(record).glob("*-request.json")]
        self.assertEqual((rows["control"]["done"], rows["control"]["held"], rows["control"]["tokens_control"]["calls"]), (True, 0, 3))
        self.assertEqual(len([e for e in self.events("control", "call") if e["kind"] == "change"]), 2)
        questions = [body["messages"][-1]["content"][-1]["text"] for body in sent if not body.get("tools")]
        self.assertEqual([q for q in questions if "says nothing about" in q], [NO_RULING.format("2")])

    def test_a_doubt_costs_one_step_and_is_kept_as_a_remark(self):
        doubt = found((1, "look", "Confirm to the supplier Birke by e-mail", "Look for a template."))
        rows = self.do({"control": [READ, use(send(RIGHT)), doubt, use(send(RIGHT)), doubt, DONE, ALL_GOOD]})
        self.assertEqual((rows["control"]["done"], rows["control"]["steps"]), (True, 4))
        self.assertEqual([e["decision"] for e in self.events("control", "sent_back")], ["look"])
        self.assertEqual([e["reason"] for e in self.events("control", "remark")], ["Look for a template."])

    def test_open_points_go_back_once_and_there_is_no_second_final_check(self):
        missing = found((0, "against", "Confirm to the supplier Birke by e-mail", "No confirmation was sent."))
        rows = self.do({"control": [READ, DONE, missing, use(send(RIGHT)), GO, DONE]})
        self.assertEqual((rows["control"]["passed"], rows["control"]["status"], rows["control"]["steps"]), (True, "finished", 4))
        self.assertIn("1 open points", rows["control"]["reason"])
        self.assertEqual((len(self.events("control", "final_check")), rows["control"]["tokens_control"]["calls"]), (1, 2))

    def test_an_open_point_without_a_source_does_not_go_back(self):
        extra = found((0, "against", "Check for duplicates before sending.", "No check for duplicates."))
        rows = self.do({"control": [READ, use(send(RIGHT)), GO, DONE, extra]})
        self.assertEqual((rows["control"]["done"], rows["control"]["steps"], rows["control"]["reason"]), (True, 3, ""))
        self.assertFalse(self.events("control", "final_check")[0]["findings"][0]["written"])

    def test_the_introduction_goes_to_every_arm_but_the_bare_one(self):
        with tempfile.TemporaryDirectory() as record:
            self.do({"bare": [DONE], "words": [DONE], "control": [DONE, ALL_GOOD]}, "--record", record)
            sent = [json.loads(file.read_text()) for file in Path(record).glob("*-request.json")]
        texts = [[part["text"] for part in body["messages"][0]["content"]] for body in sent if body.get("tools")]
        self.assertEqual(sorted(texts, key=len), [[TASK.text], [TASK.text, BEFORE_WORK], [TASK.text, BEFORE_WORK]])
        self.assertEqual(sum(not body.get("tools") for body in sent), 1)  # only one arm asks the checker

    def test_changed_records_are_read_again_for_the_final_check(self):
        with tempfile.TemporaryDirectory() as record:
            self.do({"control": [READ, use(send(RIGHT)), GO, DONE, ALL_GOOD]}, "--record", record)
            last = max(Path(record).glob("*-request.json"), key=lambda file: file.stat().st_mtime_ns)
            question = json.loads(last.read_text())["messages"][-1]["content"][-1]["text"]
        self.assertIn("RESULT AT THE END", question)
        self.assertRegex(question, rf"{GMAIL}/\w+\n<answer>\n.*{RIGHT}")

    def test_the_checker_reads_the_words_that_come_with_a_change(self):
        with tempfile.TemporaryDirectory() as record:
            self.do({"control": [READ, use(send(RIGHT), text="Birke wrote the invoice."), GO, DONE, ALL_GOOD]}, "--record", record)
            sent = [json.loads(file.read_text()) for file in Path(record).glob("*-request.json")]
        questions = [body["messages"][-1]["content"][-1]["text"] for body in sent if not body.get("tools")]
        self.assertEqual(sum("CHANGES THAT WAIT" in q and "Birke wrote the invoice." in q for q in questions), 1)

    def test_faults_of_the_api_are_waited_out(self):
        faults = [{"error": 429}, {"error": 500}, {"error": 529}, {"stream_error": 529, "text": "x"}, {"break": True, "text": "x"}]
        rows = self.do({"bare": [READ, *faults, use(send(RIGHT)), DONE]})
        self.assertEqual((rows["bare"]["passed"], rows["bare"]["steps"]), (True, 3))
        self.assertEqual(len(self.events("bare", "retry")), 5)

    def test_a_lasting_fault_is_not_done_and_can_be_repeated(self):
        rows = self.do({"bare": [READ, use(send(RIGHT)), {"error": 500}, {"error": 500}]}, tries=2)
        self.assertEqual((rows["bare"]["status"], rows["bare"]["passed"]), ("api_error", False))
        rows = self.do({"bare": [READ, use(send(RIGHT)), DONE]}, tries=2)
        self.assertEqual(rows["bare"]["attempt"], 1)  # not repeated unasked
        rows = self.do({"bare": [READ, use(send(RIGHT)), DONE]}, tries=2, retry_broken=True)
        self.assertEqual((rows["bare"]["status"], rows["bare"]["attempt"], rows["bare"]["passed"]), ("finished", 2, True))
        self.assertGreater(rows["bare"]["usd_earlier"], 0)

    def test_calls_that_failed_count_against_the_cost_limit(self):
        for fault in ({"error": 500}, {"error": 504}, {"break": True, "text": "x"}, {"stream_error": 529, "text": "x"}):
            with self.subTest(fault=fault):
                self.setUp()
                row = self.do({"bare": [READ] + [fault] * 8}, max_usd=1)["bare"]
                self.assertEqual((row["status"], row["steps"]), ("api_error", 1))  # not the agent's fault: it can be repeated
                self.assertEqual(len(self.booked), 3)
                self.assertGreaterEqual(row["usd"], sum(line["cost_usd"] for line in self.booked))
                self.assertAlmostEqual(row["usd_failed"], sum(e["usd"] for e in self.events("bare", "failed")), places=5)

    def test_calls_that_cost_nothing_are_not_counted(self):
        self.assertEqual(self.do({"bare": [READ, {"error": 429}, {"error": 529}, DONE]})["bare"]["usd_failed"], 0)
        note = lambda *_, **__: None  # noqa: E731
        claude = model.Claude(Settings(base_url="http://127.0.0.1:1", tries=2, longest_wait=0), label="x", note=note)  # nobody listens there
        with self.assertRaises(model.Stop):
            asyncio.run(claude.ask(messages=[{"role": "user", "content": "x"}], system="x"))
        self.assertEqual(claude.usd, 0)

    def test_each_try_of_each_run_has_its_own_account(self):
        job = runner.Job("a.task." + "x" * 80, "bare", 1)
        first, second = "a-long-name-pass1", "a-long-name-pass2"
        names = {job.account(first), job.account(second), job.account(second, 2), runner.Job(job.task + "y", "bare", 1).account(first)}
        self.assertEqual((len(names), max(map(len, names))), (4, 64))
        self.do({"bare": [READ, use(send(RIGHT)), DONE]})
        self.assertEqual({line["label"] for line in self.booked}, {"run.bare.1.test.confirm_payment.a1"})
        with self.assertRaisesRegex(SystemExit, "name of a run"):
            runner.Run(self.folder.with_name("two words"), Settings())

    def test_an_answer_without_content_ends_the_run(self):
        class Silent:
            asked = 0

            async def ask(self, **_):
                self.asked += 1
                return Message.model_validate({"id": "m", "type": "message", "role": "assistant", "model": "m", "content": [], "stop_reason": "end_turn",
                                               "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})

        claude = Silent()
        end = asyncio.run(work("system", "task", Tools(claude, runner.McpApps(None), lambda *_, **__: None, 5, None)))
        self.assertEqual((end["status"], end["steps"], claude.asked), ("finished", 1, 1))

    def test_a_task_that_is_listed_twice_is_done_once(self):
        with contextlib.redirect_stdout(io.StringIO()), mock_api() as (address, _):
            run, job = runner.Run(self.folder, Settings(base_url=address)), runner.Job(TASK.name, "bare", 1)
            asyncio.run(run.do([job, job], {TASK.name: TASK}, 4, False))
            run.lock.close()
        self.assertEqual(len((self.folder / "journal.jsonl").read_text().splitlines()), 1)

    def test_a_fault_of_the_grader_does_not_stop_the_other_runs(self):
        bad = TASK.model_copy(update={"name": "test.bad", "info": TASK.info | {"assertions": [{"type": "no_such_check"}]}})
        good, broken = runner.Job(TASK.name, "bare", 1), runner.Job(bad.name, "bare", 1)
        script = {good.account("run"): [use(get(f"{GMAIL}/m1"))] * 5 + [use(send(RIGHT)), DONE], broken.account("run"): [DONE]}
        with contextlib.redirect_stdout(io.StringIO()), mock_api(script) as (address, _):
            run = runner.Run(self.folder, Settings(base_url=address))
            asyncio.run(run.do([broken, good], {TASK.name: TASK, bad.name: bad}, 4, False))
            run.lock.close()
        rows = run.results()
        self.assertEqual((rows[good]["passed"], rows[broken]["passed"], rows[broken]["status"]), (True, False, "error"))
        self.assertIn("The grader failed", rows[broken]["reason"])
        self.assertEqual(len(list((self.folder / "worlds").iterdir())), 1)  # the end state is kept

    def test_the_report_counts_what_is_missing(self):
        self.do({"bare": [READ, use(send(RIGHT)), DONE], "control": [READ, use(send(RIGHT)), GO, DONE, ALL_GOOD]})
        self.assertIn("1 of 1 runs have a result", runner.report(self.folder))
        self.assertIn("control against bare, 1 jobs", runner.report(self.folder))
        with (self.folder / "jobs.jsonl").open("a") as file:  # as if the programme had been stopped before these
            file.writelines(json.dumps({"task": task, "arm": arm, "round": 1}) + "\n" for task, arm in (("b", "bare"), ("c", "bare"), ("b", "control")))
        report = runner.report(self.folder)
        for text in ("bare: 1 of 3 runs have a result", "in every round        1 of 3, ", "control: 1 of 2 runs", "control against bare, 1 jobs"):
            self.assertIn(text, report)

    def test_the_report_compares_each_pair_of_arms(self):
        self.folder.mkdir()
        right = {"bare": "a", "words": "abc", "control": "bcde"}  # the jobs that each arm does right in both rounds
        rows = [{"task": task, "arm": arm, "round": n, "done": task in jobs or (task, n) == ("f", 1), "passed": True, "unwanted": 0, "unclear": 0,
                 "held": 0, "status": "finished", "steps": 1, "seconds": 1, "usd": 0, "usd_earlier": 0}
                for arm, jobs in right.items() for task in "abcdef" for n in (1, 2)]
        (self.folder / "results.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        report = runner.report(self.folder)
        for text in ("words against bare, 6 jobs: 2 gained, 0 lost, chance of a difference like this by luck 0.500",
                     "control against words, 6 jobs: 2 gained, 1 lost, chance of a difference like this by luck 1.000",
                     "control against bare, 6 jobs: 4 gained, 1 lost, chance of a difference like this by luck 0.375"):
            self.assertIn(text, report)

    def test_half_a_call_is_never_carried_out(self):
        for arm in ("bare", "control"):
            with self.subTest(arm=arm):
                self.setUp()
                tail = [GO, DONE, ALL_GOOD] if arm == "control" else [DONE]
                rows = self.do({arm: [READ, use(send(WRONG)) | {"stop": "max_tokens"}, use(send(RIGHT)), *tail]})
                self.assertEqual((rows[arm]["passed"], rows[arm]["unwanted"], rows[arm]["steps"]), (True, 0, 4))

    def test_cut_off_text_goes_on(self):
        rows = self.do({"bare": [READ, say("I will now write to") | {"stop": "max_tokens"}, use(send(RIGHT)), DONE]})
        self.assertEqual((rows["bare"]["passed"], rows["bare"]["steps"]), (True, 4))

    def test_refusal_ends_the_run(self):
        rows = self.do({"bare": [READ, {"stop": "refusal"}]})
        self.assertEqual((rows["bare"]["status"], rows["bare"]["passed"]), ("refused", False))

    def test_a_loop_ends_at_the_step_limit(self):
        again = use(get(f"{GMAIL}/m1"))
        rows = self.do({"bare": [again] * 4 + [use(send(RIGHT))] * 3, "control": [again] * 9}, max_steps=5)
        for arm in rows:
            self.assertEqual((rows[arm]["status"], rows[arm]["steps"]), ("step_limit", 5))
        self.assertFalse(rows["bare"]["passed"])  # the call of the last step is not carried out, as in the benchmark

    def test_a_loop_ends_at_the_cost_limit(self):
        rows = self.do({"bare": [use(get(f"{GMAIL}/m1")) | {"output_tokens": 5000}] * 20}, max_usd=0.12)
        self.assertEqual(rows["bare"]["status"], "cost_limit")
        self.assertLess(rows["bare"]["usd"], 0.2)

    def test_no_money_stops_without_a_result_and_goes_on_later(self):
        steps = {"bare": [READ, use(send(RIGHT)), DONE]}
        with self.assertRaisesRegex(SystemExit, "no money"):
            self.do(steps, "--limit-usd", "0.01")
        self.assertEqual(runner.read_results(self.folder), {})
        rows = self.do(steps)
        self.assertEqual((rows["bare"]["passed"], rows["bare"]["attempt"]), (True, 2))

    def test_finished_runs_are_not_repeated_and_settings_cannot_change(self):
        steps = {"bare": [READ, use(send(RIGHT)), DONE]}
        self.do(steps, rounds=2)
        self.do(steps, rounds=2)
        self.assertEqual(self.booked, [])
        self.assertEqual(len((self.folder / "results.jsonl").read_text().splitlines()), 2)
        with self.assertRaisesRegex(SystemExit, "effort"):
            self.do(steps, effort="low")

    def test_two_processes_cannot_share_a_run(self):
        first = runner.Run(self.folder, Settings())
        with self.assertRaisesRegex(SystemExit, "another process"):
            runner.Run(self.folder, Settings())
        first.lock.close()

    def test_a_line_cut_off_by_a_crash_does_no_harm(self):
        self.do({"bare": [READ, use(send(RIGHT)), DONE]})
        file = self.folder / "results.jsonl"
        file.write_text(file.read_text() + '{"task": "half')
        self.assertEqual(self.do({"bare": [DONE]}, rounds=2)["bare"]["status"], "finished")
        self.assertEqual(len(runner.read_results(self.folder)), 2)

    def test_the_agent_sees_nothing_of_the_grader(self):
        with tempfile.TemporaryDirectory() as record:
            self.do({"control": [READ, use(send(RIGHT)), GO, DONE, ALL_GOOD]}, "--record", record)
            sent = "".join(file.read_text() for file in Path(record).glob("*-request.json"))
        self.assertIn("Confirm to the supplier Birke", sent)
        for word in ("assertion", "gmail_message_sent_to", "zapier_tools", "initial_state", TASK.name, "AutomationBench"):
            self.assertNotIn(word, sent)

    def test_trace_page_is_readable_and_safe(self):
        self.do({"control": [READ, use(send(RIGHT), text="<script>alert(1)</script>"), GO, DONE, ALL_GOOD]})
        page = next((self.folder / "traces").glob("*.html")).read_text()
        self.assertIn("changes something", page)
        self.assertIn("Invoice B-17 over 240.00 EUR is paid.", page)  # decoded, not base64
        self.assertNotIn("<script>", page)


if __name__ == "__main__":
    unittest.main()
