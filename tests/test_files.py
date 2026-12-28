"""What is sent to the API, and the files that are published."""

import hashlib
import json
import os
import re
import subprocess
import sys
import unittest

from .office import ROOT

import final_table
from compare_with_benchmark import same_ids
from office_agent.settings import Settings

# Runs the test task in the first three versions and prints what goes to the API, without the headers.
SEND = """
import httpx2, office_agent.runner as runner
sent, real = [], httpx2.AsyncHTTPTransport.handle_async_request
async def keep(self, request):
    body = await request.aread()
    sent.append(f"{request.method} {request.url.path} {body.decode()}")
    return await real(self, request)
httpx2.AsyncHTTPTransport.handle_async_request = keep
import asyncio, contextlib, io, json, sys, tempfile
from pathlib import Path
from mock import mock_api
from office_agent.settings import Settings
from tests.office import ALL_GOOD, DONE, GO, READ, RIGHT, TASK, WRONG, found, say, send, use
no = found((1, "against", "Confirm to the supplier Birke", "Another supplier."))
missing = found((0, "against", "Confirm to the supplier Birke by e-mail", "Say more."))
steps = {"bare": [READ, use(send(WRONG)), say("I will") | {"stop": "max_tokens"}, DONE], "words": [READ, use(send(RIGHT), text="Now."), DONE],
         "control": [READ, use(send(WRONG)), no, use(send(RIGHT), send(RIGHT, "Paid.")), GO, found(go=[2]), DONE, missing, DONE]}
jobs = [runner.Job(TASK.name, arm, 1) for arm in steps]
with tempfile.TemporaryDirectory() as folder, mock_api({job.account("run"): steps[job.arm] for job in jobs}) as (address, _), contextlib.redirect_stdout(io.StringIO()):
    asyncio.run(runner.Run(Path(folder) / "run", Settings(base_url=address)).do(jobs, {TASK.name: TASK}, 1, False))
print(json.dumps(sent))
"""


# The checksum of these requests, random ids left out, as the program of the first final test sent them.
FIRST_FINAL_TEST = {"claude-haiku-5-5": "967795145158131d59f7cef80aa1210d507392d101abed1034e823f0227b2ebf", "claude-sonnet-5-6": "a072083277e142ddf2146802b40a46f7cb0974d7e15c75415b19ab9bc9d947cf"}


class Files(unittest.TestCase):
    def test_bare_agent_sends_the_same_bytes_as_the_benchmark(self):
        code = ("import asyncio, compare_with_benchmark as c; from tests.office import TASK; from office_agent.settings import Settings;"
                "c.prepare(Settings()); models = 'claude-sonnet-5-6', 'claude-haiku-5-5';"
                "print(*[asyncio.run(c.compare([TASK], Settings(model=m))) for m in models])")
        path = os.pathsep.join([str(ROOT), str(ROOT / "scripts")])
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, env=os.environ | {"PYTHONPATH": path})
        self.assertEqual(done.stdout.strip(), "4 4", done.stderr[-2000:])

    def test_the_first_three_versions_send_the_same_requests_as_in_the_first_final_test(self):
        for model, checksum in FIRST_FINAL_TEST.items():
            env = os.environ | {"PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "scripts")]), "OFFICE_AGENT_MODEL": model}
            done = subprocess.run([sys.executable, "-c", SEND], capture_output=True, text=True, cwd=ROOT, env=env)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            sent = same_ids([request.encode() for request in json.loads(done.stdout)])
            self.assertEqual((len(sent), hashlib.sha256(b"\n".join(sent)).hexdigest()), (4 + 3 + 9, checksum), model)

    def test_readme_names_every_setting_with_its_default(self):
        readme = (ROOT / "docs/details.md").read_text()
        for name, value in Settings.model_fields.items():
            row = re.search(rf"^\| `{name.upper()}` \| (.*?) \|", readme, re.M)
            self.assertTrue(row, name)
            if name != "benchmark":
                self.assertEqual(row[1].strip("`").replace(",", ""), str(value.default) or "empty", name)

    def test_nothing_private_in_the_files(self):
        for file in [*ROOT.glob("*.txt"), *ROOT.glob("*.md"), *ROOT.glob("*/*.md"), *ROOT.glob("*/*.csv"), *ROOT.glob("*/*.html"), *ROOT.glob("*/*.py")]:
            text = file.read_text()
            self.assertNotRegex(text, r"/home/\w|/Users/\w|sk-ant-(?!INVENTED-)\w", file.name)  # the tests of the gateway hold invented keys
            for address in re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", text):
                self.assertRegex(address, r"example\.(com|net|org)\b", file.name)

    def test_no_rule_knows_a_task_or_a_grader(self):
        text = "".join((ROOT / "office_agent" / name).read_text().lower() for name in ("control.py", "graph.py", "plan.py", "learned.md"))
        jobs = {job for file in [*ROOT.glob("practice*.txt"), ROOT / "screening.txt"] for job in file.read_text().split()}
        jobs |= {row["job"] for rows in final_table.read().values() for row in rows}
        self.assertEqual(len(jobs), 90 + 42 + 30)
        for word in {job.partition(".")[2] for job in jobs} | {"sales", "marketing", "finance", "support.", "assertion", "salesforce", "xero", "zendesk", "hubspot",
                                                               "slack", "gmail"}:
            self.assertNotIn(word, text)
