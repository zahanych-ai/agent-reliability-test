"""Shows that the bare agent sends the same requests as the benchmark's own set-up.

    python scripts/compare_with_benchmark.py TASKS.jsonl [LIST.txt]

Both work on the same tasks and get the same scripted answers from the mock; the bytes of every request are compared, and the header that switches on beta functions.
Only random ids, drawn anew by the mock and by the simulated apps, are made equal first.

On the benchmark's side these parts are its own code, imported unchanged: the environment (AutomationBenchEnv), the
Anthropic client (StreamingAnthropicClient), the thinking and effort settings, the tools. The loop around them belongs
to the package `verifiers` 0.2.1, which the installed version no longer contains. It is rebuilt below from reading its
source: how a function becomes a tool, how messages become a request, when the loop ends. So the names, descriptions and
schemas of the tools come from the same function, `server.describe`, on both sides: this comparison does not test them.
"""

import asyncio
import inspect
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from mock import mock_api  # noqa: E402
from office_agent import benchmark, model, server, standin, trace  # noqa: E402
from office_agent.graph import Tools, work  # noqa: E402
from office_agent.runner import open_apps  # noqa: E402
from office_agent.settings import Settings  # noqa: E402

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
ANSWERS = [
    {"tools": [{"name": "api_search", "input": {"query": "list messages", "top_k": 3}}, {"name": "get_current_time", "input": {}}]},
    {"text": "I read the inbox.", "tools": [{"name": "api_fetch", "input": {"method": "GET", "url": GMAIL, "params": {"maxResults": 5}, "body": None}}]},
    {"tools": [{"name": "base64_encode", "input": {"text": "Grüße, 5 €"}}, {"name": "api_fetch", "input": {"method": "GET", "url": GMAIL, "wrong": 1}},
               {"name": "api_fetch", "input": {"method": "POST", "url": f"{GMAIL}/send", "params": {}, "body": {"raw": "VG86IGFAZXhhbXBsZS5jb20KCkhp"}}}]},
    {"text": "Finished."},
]


class ToolDef(BaseModel):
    name: str
    description: str
    parameters: dict
    strict: bool | None = True


class StatefulToolEnv:
    """The parts of verifiers 0.2.1 that AutomationBenchEnv builds on."""

    def __init__(self, dataset, rubric, tools, max_turns):
        self.max_turns, self.tool_defs, self.skipped_args, self.tool_map = max_turns, [], {}, {}

    def add_tool(self, tool, args_to_skip=()):
        description, schema = server.describe(tool)
        self.tool_defs.append(ToolDef(name=tool.__name__, description=description, parameters=schema))
        self.skipped_args[tool.__name__], self.tool_map[tool.__name__] = list(args_to_skip), tool

    async def setup_state(self, state, **_):
        return state

    async def env_response(self, messages, state, **_):
        answers = []
        for call in messages[-1].tool_calls:
            arguments = self.update_tool_args(call.name, json.loads(call.arguments), messages, state)
            try:
                text = str(self.tool_map[call.name](**arguments))
            except Exception as e:  # noqa: BLE001 - as in the original
                text = f"{e}"
            answers.append({"type": "tool_result", "tool_use_id": call.id, "content": text})
        return answers


class AnthropicMessagesClient:
    def __init__(self, client):
        self.client = client


class Recorder(httpx2.AsyncHTTPTransport):
    """Passes requests on and keeps their beta header and body."""

    def __init__(self):
        super().__init__()
        self.bodies: list[bytes] = []

    async def handle_async_request(self, request):
        self.bodies.append(request.headers.get("anthropic-beta", "none").encode() + b"\n" + await request.aread())
        return await super().handle_async_request(request)

    def client(self, address: str, label: str) -> anthropic.AsyncAnthropic:
        return anthropic.AsyncAnthropic(api_key="placeholder", base_url=address, http_client=httpx2.AsyncClient(transport=self),
                                        default_headers={"x-run-label": label})


async def by_benchmark(task: benchmark.Task, address: str, label: str, s: Settings) -> list[bytes]:
    from automationbench.clients import StreamingAnthropicClient
    from automationbench.runner import AutomationBenchEnv
    from automationbench.scripts.eval import _anthropic_sampling_args

    recorder, eval_defaults = Recorder(), {"toolset": "api", "max_turns": 50}
    env = AutomationBenchEnv(dataset=None, rubric=None, **eval_defaults)
    client = StreamingAnthropicClient(recorder.client(address, label))
    prompt = [{"role": "system", "content": task.system}, {"role": "user", "content": task.text}]
    state = await env.setup_state({"prompt": prompt, "example_id": 0, "info": json.loads(json.dumps(task.info))})
    tools = [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in state["tool_defs"]]
    messages, steps = [{"role": "user", "content": task.text}], 0
    while steps < env.max_turns:
        answer = await client.get_native_response(messages, s.model, {"n": 1, "extra_body": {}, **_anthropic_sampling_args(s.model, s.effort)},
                                                  tools, system=task.system, state=state)
        steps += 1
        blocks = [{"type": "thinking", "thinking": b.thinking, "signature": b.signature} for b in answer.content if b.type == "thinking"]
        words = "".join(b.text for b in answer.content if b.type == "text")
        blocks += [{"type": "text", "text": words}] if words else []
        calls = [SimpleNamespace(id=b.id, name=b.name, arguments=json.dumps(b.input)) for b in answer.content if b.type == "tool_use"]
        blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": json.loads(c.arguments)} for c in calls]
        messages = [*messages, {"role": "assistant", "content": blocks}]
        if not calls:
            break
        messages.append({"role": "user", "content": await env.env_response([SimpleNamespace(tool_calls=calls)], state)})
    return recorder.bodies


async def by_agent(task: benchmark.Task, address: str, label: str, s: Settings) -> list[bytes]:
    recorder = Recorder()
    with tempfile.TemporaryDirectory(prefix="office-agent-") as folder:
        world = Path(folder) / "world.pickle"
        benchmark.save_world(benchmark.new_world(task), world)
        note = trace.Trace(Path(folder) / "trace.jsonl")
        claude = model.Claude(s, label=label, note=note)
        claude.client = claude.client.with_options(http_client=httpx2.AsyncClient(transport=recorder))
        async with open_apps(world, s.benchmark) as apps:
            await work(task.system, task.text, Tools(claude, apps, note, s.max_steps, None))
        note.close()
    return recorder.bodies


def same_ids(bodies: list[bytes]) -> list[bytes]:
    """The mock and the simulated apps draw new ids each time; here they are numbered in the order in which they appear."""
    names: dict[bytes, bytes] = {}
    pattern = rb'toolu_01[0-9a-f]{22}|mock\.[\w.-]+|\b[0-9a-f]{16}\b'
    return [re.sub(pattern, lambda m: names.setdefault(m[0], b"id%d" % len(names)), body) for body in bodies]


async def compare(tasks: list[benchmark.Task], s: Settings) -> int:
    """Number of requests compared; raises if two differ."""
    labels = [f"{side}.{n}" for n in range(len(tasks)) for side in ("benchmark", "agent")]
    compared = 0
    with mock_api({label: ANSWERS for label in labels}) as (address, _):
        here = s.model_copy(update={"base_url": address})
        for n, task in enumerate(tasks):
            clock = task.info["initial_state"].setdefault("meta", {})
            clock["current_time"] = clock.get("current_time") or "2026-02-03T09:00:00Z"  # else both sides read the real clock
            theirs, ours = same_ids(await by_benchmark(task, address, f"benchmark.{n}", here)), same_ids(await by_agent(task, address, f"agent.{n}", here))
            if len(theirs) != len(ours):
                raise SystemExit(f"{task.name}: {len(theirs)} requests of the benchmark, {len(ours)} of the agent")
            for step, (a, b) in enumerate(zip(theirs, ours), 1):
                if a != b:
                    at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
                    raise SystemExit(f"{task.name}, request {step} differs at byte {at}:\n  benchmark {a[max(0, at - 80):at + 80]}\n  agent     {b[max(0, at - 80):at + 80]}")
                compared += 1
    return compared


def prepare(s: Settings) -> None:
    """Makes the benchmark importable with the rebuilt parts in place."""
    benchmark.use(s.benchmark)
    os.environ.setdefault("AUTO_BENCH_ADAPTIVE_MODELS", ",".join(model.PRICES))  # the benchmark's own switch for models newer than its list
    sys.modules["verifiers"].StatefulToolEnv = StatefulToolEnv
    sys.modules["verifiers.clients"].AnthropicMessagesClient = AnthropicMessagesClient
    sys.modules["automationbench.domains"] = standin.Anything("automationbench.domains")  # its settings are needed, its tasks are not
    server.load_functions()  # so that nothing is written into the benchmark's folder
    assert inspect.getsourcefile(sys.modules["automationbench"]).startswith(str(s.benchmark))


if __name__ == "__main__":
    settings = Settings()
    prepare(settings)
    everything = benchmark.load_tasks(Path(sys.argv[1]))
    names = Path(sys.argv[2]).read_text().split() if len(sys.argv) > 2 else list(everything)
    count = asyncio.run(compare([everything[name] for name in names], settings))
    print(f"{count} requests for {len(names)} tasks compared: all bytes equal. The tool descriptions are not tested, both sides take them from the agent's server.")
