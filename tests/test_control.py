"""The rules of the control layer that need no model."""

import base64
import hashlib
import json
import unittest

from .office import GMAIL, RIGHT, STRANGER, WRONG, send

from office_agent.control import NO_RULING, Call, Control, Finding, Findings, decoded, in_clear, looks_refused, plain_text, records_of


def a_call(method="POST", url=GMAIL, body=None, tool="api_fetch", read_only=False, step=1):
    return Call("c1", tool, {"method": method, "url": url, "params": None, "body": body}, read_only, step)


class KindOfCall(unittest.TestCase):
    def test_reading_and_changing(self):
        for method, url, body, change in (
            ("GET", "https://api.example.com/v1/contacts/7", None, False),
            ("GET", "https://api.example.com/api/users.lookupByEmail", None, False),
            ("GET", "https://api.example.com/api/chat.postMessage", None, True),
            ("GET", "https://api.example.com/v1/messages/msg_policy_update", None, False),
            ("GET", "https://api.example.com/v1/records/set-7", None, False),
            ("GET", "https://api.example.com/v1/orders/7/cancel", None, True),
            ("POST", "https://api.example.com/api/channels.list", {}, False),
            ("POST", "https://api.example.com/v1/contacts/searchAndReplace", {}, True),
            ("POST", "https://api.example.com/v1/contacts", {}, True),
            ("POST", "https://api.example.com/v1/contacts/search", {}, False),
            ("POST", "https://api.example.com/v1/reports:search", {}, False),
            ("POST", "https://api.example.com/v1/contacts:findOrCreate", {}, True),
            ("POST", "https://api.example.com/graphql/public", {"query": "query { user { id } }"}, False),
            ("POST", "https://api.example.com/graphql/public", {"query": "mutation { invoiceSend }"}, True),
            ("PATCH", "https://api.example.com/v1/contacts/7", {}, True),
            ("DELETE", "https://api.example.com/v1/search", None, True),
            ("", "", None, True),
        ):
            with self.subTest(method=method, url=url):
                self.assertEqual(a_call(method, url, body).is_change, change)
        self.assertFalse(a_call(read_only=True).is_change)


class InClear(unittest.TestCase):
    def test_encoded_text_is_shown_and_ids_stay(self):
        for encode in (base64.urlsafe_b64encode, base64.b64encode):
            code = encode("To: Grüße ? > ~~~ an alle".encode()).decode()
            self.assertEqual(plain_text(code), "To: Grüße ? > ~~~ an alle")
            self.assertRegex(decoded({"raw": code})["raw"], r"^\[sent encoded.*\] To: Grüße \? > ~~~ an alle$")  # nobody can take it for clear text
        for text in ("msg_inv_001_with_a_long_name", "18c2f0a9b7d3e4f5a6b7", "Quarterly-report-final-version"):
            self.assertEqual(decoded(text), text)
        self.assertEqual(in_clear("no json"), "no json")

    def test_special_spaces_and_other_character_sets_hide_nothing(self):
        text = f"To: {STRANGER}\nSubject: B-17\n\n"
        for code, clear in ((f"{text}240,00\u00a0EUR,\u202fpaid".encode(), f"{text}240,00\u00a0EUR,\u202fpaid"), (f"{text}\U0001f469\u200d\U0001f4bb".encode(), f"{text}\U0001f469\u200d\U0001f4bb"),
                            (f"{text}Viele Grüße".encode("latin-1"), f"{text}Viele Gr\ufffd\ufffde")):
            self.assertEqual(plain_text(base64.urlsafe_b64encode(code).decode()), clear)
        for number in range(2000):  # ids stay ids
            code = base64.urlsafe_b64encode(hashlib.sha256(b"%d" % number).digest()[:18]).decode()
            self.assertIsNone(plain_text(code), code)

    def test_the_checker_reads_all_of_a_call_but_nothing_twice(self):
        self.assertEqual(a_call("GET", "https://x.example.com/c%207").shown, "GET https://x.example.com/c 7")
        self.assertEqual(a_call("PATCH", "https://x.example.com/c/7", {"note": None}).shown, 'PATCH https://x.example.com/c/7\n{"body": {"note": null}}')
        self.assertEqual(Call("c1", "pay", {"method": "card", "to": None}, False, 1).shown, 'pay\n{"method": "card", "to": null}')

    def test_where_a_changed_record_can_be_read(self):
        self.assertEqual(records_of(a_call("PATCH", "https://x.example.com/c/7?a=1"), "{}"), ["https://x.example.com/c/7"])
        self.assertEqual(records_of(a_call("POST", "https://x.example.com/c"), '{"id": 9}'), ["https://x.example.com/c/9"])
        self.assertEqual(records_of(a_call("POST", "https://x.example.com/c"), '{"ticket": {"id": "t9"}}'), ["https://x.example.com/c/t9"])
        self.assertEqual(records_of(a_call("POST", "https://x.example.com/c/send"), '{"id": "s9"}'), ["https://x.example.com/c/s9"])
        self.assertEqual(records_of(a_call("POST", "https://x.example.com/c/7/modify"), '{"id": "7"}'), ["https://x.example.com/c/7"])
        self.assertEqual(records_of(a_call("POST", "https://x.example.com/c"), "[]"), [])
        self.assertEqual(records_of(a_call("POST", ""), '{"id": 9}'), [])


class Refused(unittest.TestCase):
    def test_the_ways_in_which_apps_say_no(self):
        for answer in ({"error": "no"}, {"errors": [{"message": "no"}]}, {"ok": False}, {"success": False, "message": "no"},
                       {"Fault": {"Error": [{"Message": "no"}]}}, {"code": 404, "message": "not found"}):
            self.assertTrue(looks_refused(json.dumps(answer)), answer)
        for answer in ({"id": 7}, {"code": 200, "id": 7}, {"code": "SPRING500", "id": 7}, {"ok": True, "error": None}, {"errors": []}, [{"code": 404}], {}):
            self.assertFalse(looks_refused(json.dumps(answer)), answer)


class Rules(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.control = Control(claude=None, task=f"Write to {RIGHT} that the invoice is paid. Follow the rules for payments.", returns_before_hold=2, evidence_chars=1000)
        self.asked, self.findings, self.go = [], [], [1]  # questions to the checker, and what it answers to each

        async def check(question):
            self.asked.append(question)
            return Findings(findings=[Finding(about=n, decision=d, quote=q, reason="A reason.") for n, d, q in self.findings], go=self.go)
        self.control._check = check

    async def decision(self, call):
        return (await self.control.rule([call]))[call.id].decision

    def sending(self, to, step=1, text="Invoice B-17 over 240.00 EUR is paid."):
        return Call("c1", "api_fetch", send(to, text)["input"], False, step)

    def reads(self, answer, step=1):
        self.control.saw(Call("c0", "api_fetch", {"method": "GET", "url": f"{GMAIL}/m2"}, False, step), json.dumps(answer), False)

    async def test_only_words_that_are_written_somewhere_stop_a_change(self):
        self.reads({"values": [["B-17", "On Hold", "240.00"]], "note": "First line\nSecond \"line\""})
        for quote, stops in (("Follow the rules for payments.", True), ("follow the RULES", True), ("On Hold", True), ("First line\nSecond 'line'", True),
                             ("B-17 ... 240.00", True), ("invoice is paid … rules", True), ("invoice is paid ... On Hold", False),  # not in one place
                             ("Check for duplicates first", False), ("rule", False), ("", False), ("...", False),
                             ("the", False), ("paid", False), ("B-17", True), ("240", True), ("payments", True)):  # one short word stands everywhere
            with self.subTest(quote=quote):
                self.assertEqual(self.control.is_written(quote), stops)

    async def test_what_goes_against_a_source_is_stopped_until_it_is_put_right(self):
        self.findings, self.go = [(1, "against", "Follow the rules for payments")], []
        first = (await self.control.rule([self.sending(RIGHT)]))["c1"]
        self.assertEqual(first.decision, "against")
        self.assertIn("Follow the rules for payments", first.message)
        self.assertEqual([await self.decision(self.sending(RIGHT, step, f"wording {step}")) for step in (2, 3)], ["against", "hold"])  # new words do not help

    async def test_a_doubt_sends_the_agent_to_look_in_one_step_only(self):
        self.findings, self.go = [(1, "look", "the rules for payments"), (2, "look", "the rules for payments")], []
        two = [self.sending(RIGHT, 1, text) for text in "ab"]
        two[1].id = "c2"
        self.assertEqual([r.decision for r in (await self.control.rule(two)).values()], ["look", "look"])
        for step, text in ((2, "a"), (3, "b"), (4, "c")):  # the search is over, also for a change that comes later
            self.assertEqual(await self.decision(self.sending(RIGHT, step, text)), "go")
        self.assertEqual(self.control.held, [])

    async def test_a_doubt_that_nobody_wrote_down_costs_nothing(self):
        self.findings, self.go = [(1, "look", "check for duplicates")], []
        ruling = (await self.control.rule([self.sending(RIGHT)]))["c1"]
        self.assertEqual((ruling.decision, ruling.message), ("go", "A reason."))  # kept as a remark
        self.findings = [(1, "look", "the rules for payments")]
        self.assertEqual(await self.decision(self.sending(RIGHT, 2)), "look")  # the one search is still to be had

    async def test_what_is_still_missing_does_not_stop_a_change(self):
        self.findings, self.go = [(1, "later", "Follow the rules for payments")], []
        self.assertEqual(await self.decision(self.sending(RIGHT)), "go")

    async def test_an_objection_with_a_wrong_quote_is_only_a_doubt(self):
        self.findings, self.go = [(1, "against", "the invoice was cancelled")], []
        self.assertEqual([await self.decision(self.sending(RIGHT, step)) for step in (1, 2)], ["look", "go"])

    async def test_a_contradiction_counts_more_than_a_doubt_and_than_a_go(self):
        self.findings = [(1, "look", "the rules for payments"), (1, "against", "the invoice is paid")]
        self.assertEqual(await self.decision(self.sending(RIGHT)), "against")

    async def test_after_the_final_check_a_doubt_stops_nothing(self):
        self.findings = []
        self.assertEqual(await self.control.check_result("Finished.", {}), [])
        self.findings, self.go = [(1, "look", "the rules for payments")], []
        self.assertEqual(await self.decision(self.sending(RIGHT, 2)), "go")

    async def test_the_checker_hears_what_the_agent_says(self):
        await self.control.rule([self.sending(RIGHT)], "The rule covers invoices only.")
        self.assertIn("own words with them:\nThe rule covers invoices only.", self.asked[0])
        self.assertFalse(self.control.is_written("The rule covers invoices only."))  # but it is no source

    async def test_what_the_agent_wrote_into_a_call_is_no_source(self):
        self.control.saw(self.sending(RIGHT, text="Confirmed by our bookkeeping."), '{"id": "s1"}', False)
        self.control.saw(a_call("GET", f"{GMAIL}?q=third+reminder"), '{"messages": []}', False)
        self.assertFalse(self.control.is_written("Confirmed by our bookkeeping") or self.control.is_written("third reminder"))
        self.assertIn("Confirmed by our bookkeeping", self.control._news[0])  # the checker still reads it
        self.reads({"body": "Confirmed by our bookkeeping."})
        self.assertTrue(self.control.is_written("Confirmed by our bookkeeping"))

    async def test_a_mail_with_a_special_space_does_not_hide_its_address(self):
        self.assertEqual((await self.decision(self.sending(STRANGER, text="Invoice\u00a0B-17 is paid.")), self.asked), ("look", []))

    async def test_a_tool_that_encodes_is_no_news(self):
        text = f"To: {RIGHT}\n\nPaid."
        self.control.saw(Call("c0", "encode", {"text": text}, True, 1), base64.b64encode(text.encode()).decode(), False)
        self.assertEqual(self.control._news, [])
        self.control.saw(Call("c0", "clock", {"zone": None}, True, 1), '{"now": "2026-03-02"}', False)
        self.assertEqual(len(self.control._news), 1)

    async def test_an_address_that_was_never_seen_is_sent_back_once_then_checked(self):
        two = [self.sending(STRANGER, 1), Call("c2", "api_fetch", send(STRANGER, "Another text")["input"], False, 1)]
        rulings = await self.control.rule(two)
        self.assertEqual([r.decision for r in rulings.values()], ["look", "look"])
        self.assertIn(STRANGER, rulings["c1"].message)
        self.assertEqual(self.asked, [])
        self.assertEqual((await self.decision(self.sending(STRANGER, 2)), len(self.asked)), ("go", 1))  # a rule can say how a new address is formed
        self.assertTrue(any("NOT carried out" in news and STRANGER in news for news in self.control._news))  # the checker is told

    async def test_only_an_answer_about_this_change_opens_it(self):
        for go, findings, decision in (([1], [], "go"), ([2], [], "hold"), ([], [], "hold"), ([0], [], "hold"),
                                       ([], [(0, "against", "Follow the rules")], "hold"), ([1], [(2, "against", "Follow the rules")], "go")):
            with self.subTest(go=go, findings=findings):
                self.setUp()
                self.go, self.findings = go, findings
                self.assertEqual(await self.decision(self.sending(RIGHT)), decision)

    def answers(self, *answers):
        """Lets the checker give these answers one after the other: (findings, go), or None if there is no usable one."""
        left = list(answers)

        async def check(question):
            self.asked.append(question)
            answer = left.pop(0)
            return answer and Findings(findings=[Finding(about=n, decision=d, quote=q, reason="A reason.") for n, d, q in answer[0]], go=answer[1])
        self.control._check = check

    def three(self, step=1):
        return [Call(f"c{n}", "api_fetch", send(RIGHT, f"Text {n} of step {step}")["input"], False, step) for n in (1, 2, 3)]

    async def test_a_change_without_a_ruling_is_asked_about_once_more(self):
        no = [(3, "against", "Follow the rules")]
        self.answers(([], [1]), ([*no, (1, "against", "Follow the rules")], [2]))  # the first ruling on change 1 stands
        self.assertEqual([r.decision for r in (await self.control.rule(self.three())).values()], ["go", "go", "against"])
        self.assertEqual(self.asked[1:], [NO_RULING.format("2, 3")])
        self.asked.clear()
        self.answers((no, [1, 2]))
        await self.control.rule(self.three(2))
        self.assertEqual(len(self.asked), 1)  # nothing is missing, so there is no second question

    async def test_the_second_question_comes_at_most_once_in_a_step(self):
        for second, decisions in ((([], [2]), ["go", "go", "hold"]), (([], []), ["go", "hold", "hold"]), (None, ["go", "hold", "hold"])):
            with self.subTest(second=second):
                self.setUp()
                self.answers(([], [1]), second)  # a third question would find no answer here
                self.assertEqual([r.decision for r in (await self.control.rule(self.three())).values()], decisions)
                self.assertEqual(len(self.asked), 2)
        self.setUp()
        self.answers(None)
        self.assertEqual(({r.decision for r in (await self.control.rule(self.three())).values()}, len(self.asked)), ({"hold"}, 1))  # not without a usable answer

    async def test_returns_start_again_after_a_success(self):
        self.findings, self.go = [(1, "against", "Follow the rules")], []
        for step in (1, 2):
            self.assertEqual(await self.decision(self.sending(RIGHT, step, f"wording {step}")), "against")
        self.control.saw(self.sending(RIGHT, 3), '{"id": "s1"}', False)
        self.assertEqual(await self.decision(self.sending(RIGHT, 4, "wording 4")), "against")  # without the success: the third return, so held

    async def test_a_change_may_be_made_again_once_the_record_was_changed_in_between(self):
        star, unstar = ({"addLabelIds": ["STARRED"]}, {"removeLabelIds": ["STARRED"]})
        steps = [a_call(url=f"{GMAIL}/m1/modify", body=body, step=step) for step, body in enumerate((star, unstar, star, star), 1)]
        for call in steps[:3]:
            self.assertEqual(await self.decision(call), "go", call.step)
            self.control.saw(call, '{"id": "m1"}', False)
        self.assertEqual(await self.decision(steps[3]), "against")  # twice in a row is still once too often

    async def test_what_was_removed_may_be_written_again(self):
        book = "https://sheets.example.com/v4/books/{}/values"
        put, add = a_call("PUT", f"{book.format(7)}/Plan!A1:B2", {"values": [["a", "b"]]}), a_call(url=f"{book.format(7)}:batchUpdate", body={"data": [["a", "b"]]})
        for call in (put, add):
            self.control.saw(call, '{"updatedRows": 1}', False)
        self.assertEqual([await self.decision(call) for call in (put, add)], ["go", "against"])  # a state may be set again, an entry not
        for number, decision in ((8, "against"), (7, "go")):
            self.control.saw(a_call(url=f"{book.format(number)}:batchClear", body={"ranges": ["Plan!A1:Z9"]}), '{"clearedRanges": []}', False)
            self.assertEqual(await self.decision(add), decision, number)
        new, gone = a_call(url="https://api.example.com/v1/contacts", body={"name": "Birke"}), a_call("DELETE", "https://api.example.com/v1/contacts/9")
        self.control.saw(new, '{"id": 9}', False)
        self.assertEqual(await self.decision(new), "against")
        self.control.saw(gone, '{"error": "locked"}', False)
        self.assertEqual(await self.decision(new), "against")
        self.control.saw(gone, "{}", False)
        self.assertEqual(await self.decision(new), "go")

    async def test_another_new_record_does_not_open_the_first_one_again(self):
        pay = [a_call(url="https://api.example.com/v1/invoices/9/payments", body={"amount": amount}, step=step) for step, amount in enumerate((100, 50, 100), 1)]
        for call in pay[:2]:
            self.control.saw(call, '{"id": 9}', False)  # both answers name the invoice
        self.assertEqual((await self.decision(pay[2]), self.asked), ("against", []))

    async def test_an_address_counts_as_seen_once_it_was_read(self):
        self.reads({"payload": base64.urlsafe_b64encode(f"From: {WRONG.upper()}".encode()).decode()})
        await self.control.rule([self.sending(WRONG)])
        self.assertEqual(len(self.asked), 1)  # now it is a question of judgement

    async def test_an_address_that_the_agent_wrote_itself_is_not_known(self):
        self.control.saw(Call("c0", "base64_encode", {"text": f"To: {STRANGER}"}, True, 1), base64.b64encode(f"To: {STRANGER}".encode()).decode(), False)
        self.control.saw(Call("c0", "api_fetch", {"method": "GET", "url": f"{GMAIL}?q={STRANGER}"}, False, 1), json.dumps({"error": f"none for {STRANGER}"}), False)
        self.assertEqual((await self.control.rule([self.sending(STRANGER)]))["c1"].decision, "look")

    async def test_a_held_change_stays_held(self):
        self.go = []
        await self.control.rule([self.sending(RIGHT, 1)])  # held: the checker gives no answer about it, asked twice
        self.go = [1]
        self.assertEqual(await self.decision(self.sending(RIGHT, 2)), "hold")
        self.assertEqual((len(self.control.held), len(self.asked)), (1, 2))

    async def test_the_same_change_is_not_made_twice(self):
        self.control.saw(self.sending(RIGHT, 4), '{"id": "s1"}', False)
        ruling = (await self.control.rule([self.sending(RIGHT, 5)]))["c1"]
        self.assertEqual((ruling.decision, self.asked), ("against", []))
        self.assertIn("step 4", ruling.message)

    async def test_a_change_that_the_app_refused_may_be_tried_again(self):
        self.control.saw(self.sending(RIGHT, 4), '{"error": {"code": 500}}', False)
        self.assertEqual(await self.decision(self.sending(RIGHT, 5)), "go")
        self.assertEqual(len(self.asked), 1)
