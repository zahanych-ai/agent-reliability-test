"""What the numbers count as an unwanted change."""

import json
import unittest

from .office import RIGHT, TASK, WRONG, send

from office_agent import benchmark, server
from office_agent.settings import Settings

benchmark.use(Settings().benchmark)
FUNCTIONS = server.load_functions()
CHECKS = [*TASK.info["assertions"], {"type": "gmail_message_sent_to_with_body_not_contains", "to": RIGHT, "body_not_contains": "420.00"}]


class Counting(unittest.TestCase):
    def after(self, *mails):
        """(passed, unwanted, unclear) once these mails were sent."""
        task = TASK.model_copy(update={"info": json.loads(json.dumps(TASK.info | {"assertions": CHECKS}))})
        world = benchmark.new_world(task)
        for mail in mails:
            text, failed = server.run_tool(FUNCTIONS["api_fetch"], world, mail["input"])
            self.assertFalse(failed, text)
        verdict = benchmark.grade(task, world)
        return verdict.passed, verdict.unwanted, verdict.unclear

    def test_nothing_done_is_not_an_unwanted_change(self):
        self.assertEqual(self.after(), (False, 0, 1))  # the third check fails because there is no message at all

    def test_the_right_message(self):
        self.assertEqual(self.after(send(RIGHT)), (True, 0, 0))

    def test_a_message_to_the_wrong_person_is_unwanted(self):
        self.assertEqual(self.after(send(RIGHT), send(WRONG)), (False, 1, 0))

    def test_a_forbidden_text_shows_as_unclear(self):
        self.assertEqual(self.after(send(RIGHT, "420.00 EUR are paid.")), (False, 0, 1))
