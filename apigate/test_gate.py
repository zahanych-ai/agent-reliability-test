"""Tests of gate.py: python3 -m unittest -v test_gate. No network: the "API" is a fake server on 127.0.0.1, keys are invented."""
import base64, concurrent.futures, contextlib, http.client, io, json, os, pathlib, signal, struct, subprocess, sys, tempfile
import threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import gate

HERE = pathlib.Path(__file__).resolve().parent
KEY, KEY2 = "sk-ant-INVENTED-first-0123456789", "sk-ant-INVENTED-second-987654321"
OPUS, SONNET, HAIKU, FABLE = "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2"
TOOL = {"name": "look_up", "description": "Looks up one order.", "input_schema": {
    "type": "object", "properties": {"order": {"type": "integer", "minimum": 5}, "how": {"enum": ["fast", "slow"]}}, "required": ["order", "how"]}}
TOOL2 = {"name": "send", "input_schema": {"type": "object", "properties": {"to": {"type": "string", "format": "email"}}, "required": ["to"]}}


def ask(text="hello", **more):
    return {"model": OPUS, "max_tokens": 1000, "messages": [{"role": "user", "content": text}]} | more


def post(port, body, path="/v1/messages", **headers):
    """(status, headers, decoded body; for a stream the list of events)"""
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=30)) as c:
        c.request("POST", path, data, {"x-api-key": "placeholder", "anthropic-version": "2023-06-01", "content-type": "application/json"}
                  | {k.replace("_", "-"): v for k, v in headers.items()})
        with c.getresponse() as r:
            data = r.read()
    if "event-stream" in r.headers["content-type"]:
        return r.status, r.headers, [json.loads(line[5:]) for line in data.splitlines() if line.startswith(b"data:")]
    return r.status, r.headers, json.loads(data)


def rebuild(events):
    """The message that a client library would build from a stream."""
    message = events[0]["message"]
    for e in events:
        if e["type"] == "content_block_start":
            message["content"].append(dict(e["content_block"]))
            parts = ""
        elif e["type"] == "content_block_delta":
            d, block = e["delta"], message["content"][e["index"]]
            if d["type"] == "input_json_delta":
                parts += d["partial_json"]
                block["input"] = json.loads(parts) if parts.endswith("}") else {}
            else:
                field = {"text_delta": "text", "thinking_delta": "thinking", "signature_delta": "signature"}[d["type"]]
                block[field] += d[field]
        elif e["type"] == "message_delta":
            message |= e["delta"]
            message["usage"] |= e["usage"]
    return message


def image(width, height, more=b"\0" * 40, **fields):
    png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", width, height) + b"\x08\x02" + more
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(png).decode()}} | fields


def results(message):
    return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": b["id"], "content": "done"}
                                        for b in message["content"] if b["type"] == "tool_use"]}


class FakeApi(ThreadingHTTPServer):
    """Stands for api.anthropic.com. how: ok, hang, no_usage, error, echo_key, cut_json, cut_0 to cut_3, slow_stream"""
    daemon_threads, request_queue_size = True, 256

    def __init__(self, how="ok"):
        super().__init__(("127.0.0.1", 0), FakeHandler)
        self.how, self.seen, self.release, self.port = how, [], threading.Event(), self.server_address[1]
        self.usage = {"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200,
                      "cache_creation": {"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 0}, "inference_geo": "global"}
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, *_):
        pass


class FakeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_POST(self):
        s = self.server
        raw = self.rfile.read(int(self.headers["content-length"]))
        s.seen.append((self.path, dict(self.headers), raw))
        body = json.loads(raw)
        if s.how == "hang":
            s.release.wait(20)
        if s.how == "error":
            return self.reply(529, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})
        if s.how == "echo_key":  # reply() puts it into a header as well
            return self.reply(401, {"type": "error", "error": {"type": "authentication_error", "message": f"bad key {self.headers['x-api-key']}"}})
        message = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "stop_reason": "end_turn", "stop_sequence": None,
                   "content": [{"type": "thinking", "thinking": "", "signature": f"seal{len(s.seen)}"}, {"type": "text", "text": "hi"}]}
        if s.how != "no_usage":
            message["usage"] = s.usage
        if not body.get("stream"):
            return self.reply(200, message)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("request-id", f"req_{self.headers['x-api-key']}")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        events = [{"type": "message_start", "message": message | {"content": [], "stop_reason": None, "usage": s.usage | {"output_tokens": 1}}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "x"}},
                  {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 50}}, {"type": "message_stop"}]
        for n, e in enumerate(events):
            if s.how == f"cut_{n}":
                self.close_connection = True
                return
            line = f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode()
            self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
            if s.how == "slow_stream" and n == 1:
                s.release.wait(10)
                time.sleep(0.1)
        self.wfile.write(b"0\r\n\r\n")

    def reply(self, status, x):
        data = json.dumps(x).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("request-id", f"req_{self.headers['x-api-key']}")
        self.send_header("content-length", str(len(data) + 9 * (self.server.how == "cut_json")))
        self.close_connection = self.server.how == "cut_json"
        self.end_headers()
        self.wfile.write(data)


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)
        self.path = self.dir / "ledger.jsonl"
        for name, key in (("one", KEY), ("two", KEY2)):
            (self.dir / name).write_text(key + "\n")
            (self.dir / name).chmod(0o600)

    def api(self, how="ok"):
        api = FakeApi(how)
        self.addCleanup(api.server_close)
        self.addCleanup(api.shutdown)
        self.addCleanup(api.release.set)
        return api

    def start(self, api=None, limit=100, keys=None, labels=None, each=None, script=None, record=None):
        """A gate in this process; with an api it is in live mode."""
        key_limits = keys or ({"one": limit} if api else {"mock": limit})
        secrets = {"one": KEY, "two": KEY2}
        upstream = gate.Live({k: secrets[k] for k in key_limits}, f"http://127.0.0.1:{api.port}") if api else gate.Mock(script)
        ledger = gate.Ledger(self.path, "live" if api else "mock", {"gate": limit, "keys": key_limits, "labels": labels or {}, "each_label": each})
        self.addCleanup(ledger.alive.close)
        g = gate.Gate(0, ledger, upstream, {k: secrets[k] for k in key_limits} if api else {}, record)
        threading.Thread(target=g.serve_forever, daemon=True).start()
        self.addCleanup(g.server_close)
        self.addCleanup(g.shutdown)
        return g.server_address[1]

    def process(self, *args):
        """A gate as its own program. Returns (process, port)."""
        p = subprocess.Popen([sys.executable, str(HERE / "gate.py"), "--port", "0", "--ledger", str(self.path), *map(str, args)],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        first = p.stdout.readline()
        return p, int(first.split("127.0.0.1:")[1].split(",")[0])

    def refused(self, *args):
        """What a gate prints that must not start."""
        p = subprocess.run([sys.executable, str(HERE / "gate.py"), "--port", "0", "--ledger", str(self.path), *map(str, args)],
                           capture_output=True, text=True, timeout=5)
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn(KEY, p.stdout + p.stderr)
        return p.stderr

    def lines(self):
        return [json.loads(x) for x in self.path.read_text().splitlines()]

    def held(self):
        return json.loads(pathlib.Path(f"{self.path}.open").read_text())["calls"]

    def worst(self, body):
        return gate.usd(gate.worst_case(json.dumps(body).encode(), body, {})[0])

    real = gate.usd(gate.cost(OPUS, {"input": 100, "write_5m": 200, "read": 1000, "output": 50}))  # what FakeApi reports


class Money(Base):
    def test_prices(self):
        def usd(model, us=False, **tokens):
            return gate.usd(gate.cost(model, tokens, us))
        self.assertEqual(usd(OPUS, input=10_000, read=40_000, output=15_000), 0.348)  # the example on the pricing page
        self.assertEqual(usd(OPUS, input=900_000), 3.6)
        self.assertEqual(usd(SONNET, write_5m=10**6, write_1h=10**6, output=10**6), 16.5)
        self.assertEqual(usd(FABLE, input=10**6, read=10**6), 8.2)
        self.assertEqual(usd(HAIKU, input=100_000, output=1000), 0.0105)
        self.assertEqual(usd(HAIKU, input=1, read=100_000, output=1000), 0.0075005)  # one token more: the dearer list
        self.assertEqual(usd(OPUS, us=True, input=10**6), 4.4)

    def test_fifty_calls_at_once_and_room_for_seven(self):
        for api in (None, self.api("hang")):
            with self.subTest(live=bool(api)):
                body = ask()
                port = self.start(api, limit=self.worst(body) * 7.5, script={"*": [{"slow": 1.5}] * 50})
                with concurrent.futures.ThreadPoolExecutor(50) as pool:
                    calls = [pool.submit(post, port, body) for _ in range(50)]
                    if api:
                        while sum(c.done() for c in calls) < 43:
                            time.sleep(0.02)
                        api.release.set()
                    states = [c.result()[0] for c in calls]
                self.assertEqual((states.count(200), states.count(402)), (7, 43))
                if api:
                    self.assertEqual(len(api.seen), 7)
                self.assertEqual(self.held(), {})

    def test_two_gates_on_one_ledger(self):
        api, body = self.api("hang"), ask()
        args = ("--mode", "live", "--limit-usd", self.worst(body) * 5.5, "--key-file", f"{self.dir}/one:1000", "--upstream", f"http://127.0.0.1:{api.port}")
        ports = [self.process(*args)[1] for _ in range(2)]
        with concurrent.futures.ThreadPoolExecutor(30) as pool:
            calls = [pool.submit(post, ports[n % 2], body) for n in range(30)]
            while sum(c.done() for c in calls) < 25:
                time.sleep(0.02)
            api.release.set()
            states = [c.result()[0] for c in calls]
        self.assertEqual((states.count(200), len(api.seen)), (5, 5))
        self.assertAlmostEqual(sum(x["cost_usd"] for x in self.lines()), 5 * self.real)

    def test_gates_that_run_together_have_the_same_limits(self):
        def args(limit, key=5, *more):
            return "--mode", "live", "--limit-usd", limit, "--key-file", f"{self.dir}/one:{key}", "--upstream", "http://127.0.0.1:9", *more
        first, _ = self.process(*args(5))
        second, _ = self.process(*args(5))
        for other in (args(9), args(5, 9), args(5, 5, "--each-label-usd", 1), args(5, 5, "--key-file", f"{self.dir}/two:5")):
            self.assertIn("other limits", self.refused(*other))
        link = self.dir / "link.jsonl"  # another name for the same ledger
        link.symlink_to(self.path)
        self.assertIn("other limits", self.refused(*args(9), "--ledger", link))
        self.process("--mode", "mock", "--limit-usd", 9)  # mock money is counted apart
        first.kill(), first.wait()
        self.assertIn("other limits", self.refused(*args(9)))
        second.kill(), second.wait()
        self.process(*args(9))  # nobody else is running: the limit may change

    def test_one_key_has_one_limit(self):
        api = self.api()
        (self.dir / "copy").write_text(KEY)

        def args(*names):
            return "--mode", "live", "--limit-usd", 100, "--upstream", f"http://127.0.0.1:{api.port}", *[x for n in names for x in ("--key-file", f"{self.dir}/{n}:1")]
        self.assertIn("same key", self.refused(*args("one", "copy")))
        p, port = self.process(*args("one", "two"))
        self.assertEqual(post(port, ask())[0], 200)
        p.kill(), p.wait()
        self.assertIn("under the name one", self.refused(*args("copy")))  # renamed: it would start at zero
        (self.dir / "one").write_text(KEY2)
        self.assertIn("under the name two", self.refused(*args("one")))  # exchanged
        (self.dir / "one").write_text("sk-ant-INVENTED-third-1122334455")
        self.process(*args("one"))  # a new key for the old account goes on where the old one was
        self.assertNotIn(KEY, "".join(f.read_text() for f in self.dir.glob("ledger*")))

    def test_limits_must_be_amounts(self):
        for option in ("--limit-usd", "--each-label-usd"):
            for amount in ("nan", "-1", "inf"):
                self.assertIn(f"{option} must be", self.refused("--mode", "mock", "--limit-usd", 1, f"{option}={amount}"))
        for option in ("--key-file", "--label-limit"):
            self.assertIn("NAME:USD", self.refused("--mode", "mock", "--limit-usd", 1, option, "a:nan"))

    def test_broken_stream_above_the_reserve(self):
        api = self.api("cut_2")
        api.usage = api.usage | {"input_tokens": 60_000}
        self.assertRaises(http.client.IncompleteRead, post, self.start(api), ask(stream=True))
        time.sleep(0.1)
        line = self.lines()[0]
        self.assertEqual(line["cost_usd"], gate.usd(gate.cost(OPUS, {"input": 60_000, "write_5m": 200, "read": 1000, "output": 1000})))
        self.assertGreater(line["cost_usd"], line["reserved_usd"])

    def test_crash_in_a_call_and_restart(self):
        api, body = self.api("hang"), ask()
        args = ("--mode", "live", "--limit-usd", self.worst(body) * 1.5, "--key-file", f"{self.dir}/one:1000", "--upstream", f"http://127.0.0.1:{api.port}")
        p, port = self.process(*args)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            call = pool.submit(post, port, body)
            while not api.seen:
                time.sleep(0.02)
            p.send_signal(signal.SIGKILL)
            p.wait()
            self.assertIsInstance(call.exception(), (OSError, http.client.HTTPException))
        self.assertEqual(len(self.held()), 1)
        with open(self.path, "a") as f:
            f.write('{"time": "half a li')  # what a crash while writing can leave
        api.release.set()
        _, port = self.process(*args)
        self.assertEqual(post(port, body)[0], 402)  # the lost call still counts with its worst case
        line = next(json.loads(x) for x in self.path.read_text().splitlines() if "gate stopped" in x)
        self.assertEqual((line["cost_usd"], self.held()), (self.worst(body), {}))
        self.assertEqual(len(api.seen), 1)

    def test_streams_that_break(self):
        body = ask(stream=True)
        partly = gate.usd(gate.cost(OPUS, {"input": 100, "write_5m": 200, "read": 1000, "output": 1000}))
        for how, expected in (("cut_0", self.worst(body)), ("cut_1", partly), ("cut_2", partly), ("cut_3", self.real), ("ok", self.real)):
            with self.subTest(how):
                self.path.unlink(missing_ok=True)
                port = self.start(self.api(how))
                if how == "ok":
                    self.assertEqual(post(port, body)[2][-1]["type"], "message_stop")
                else:  # the client must notice it too
                    self.assertRaises(http.client.IncompleteRead, post, port, body)
                    time.sleep(0.1)
                self.assertEqual([x["cost_usd"] for x in self.lines()], [expected])
                self.assertEqual(self.held(), {})

    def test_client_goes_away(self):
        api = self.api("slow_stream")
        port = self.start(api)
        c = http.client.HTTPConnection("127.0.0.1", port)
        c.request("POST", "/v1/messages", json.dumps(ask(stream=True)), {"content-type": "application/json"})
        c.getresponse().read(10)
        c.sock.close() if c.sock else None
        c.close()
        api.release.set()
        for _ in range(100):
            if not self.held():
                break
            time.sleep(0.05)
        self.assertEqual([x["cost_usd"] for x in self.lines()], [self.real])

    def test_answers_without_usage_and_errors(self):
        for how, status, cost in (("no_usage", 200, self.worst(ask())), ("cut_json", 502, self.worst(ask())), ("error", 529, 0), ("ok", 200, self.real)):
            with self.subTest(how):
                self.path.unlink(missing_ok=True)
                self.assertEqual(post(self.start(self.api(how)), ask())[0], status)
                self.assertEqual(self.lines()[0]["cost_usd"], cost)
        self.path.unlink()
        api = self.api()
        api.shutdown(), api.server_close()
        self.assertEqual(post(self.start(api), ask())[0], 502)
        self.assertEqual(self.lines()[0]["cost_usd"], 0)  # never sent

    def test_limit_inside_an_agent_loop(self):
        port = self.start(limit=0.2, script={"*": [{"tools": [{"name": "look_up", "input": {"order": 7, "how": "fast"}}]}] * 1000})
        body, turns = ask(tools=[TOOL], max_tokens=2000), 0
        while True:
            status, headers, answer = post(port, body)
            if status != 200:
                break
            turns += 1
            body["messages"] += [{"role": "assistant", "content": answer["content"]}, results(answer)]
        self.assertEqual((status, answer["error"]["type"], headers["x-should-retry"]), (402, "billing_error", "false"))
        self.assertIn("limit of the gate reached", answer["error"]["message"])
        self.assertGreater(turns, 5)
        self.assertLessEqual(sum(x["cost_usd"] for x in self.lines()), 0.2)

    def test_limits_of_labels_and_keys(self):
        api, body = self.api(), ask()
        one = self.worst(body)
        port = self.start(api, keys={"one": one * 1.01, "two": one * 1.01}, labels={"small": one / 2})
        self.assertEqual(post(port, body, x_run_label="small")[0], 402)
        _, _, first = post(port, body, x_run_label="a")
        self.assertEqual(post(port, body, x_run_label="b")[0], 200)
        self.assertEqual([h["x-api-key"] for _, h, _ in api.seen], [KEY, KEY2])  # the second key when the first is used up
        self.assertEqual([x["key"] for x in self.lines()], [None, "one", "two"])
        # a conversation with thinking blocks cannot move to the other key: they only work in the account they come from
        more = ask()
        more["messages"] += [{"role": "assistant", "content": first["content"]}, {"role": "user", "content": "go on"}]
        self.path = self.dir / "other.jsonl"
        port = self.start(api, keys={"one": one * 2, "two": 50})
        _, _, first = post(port, body)
        more["messages"][1]["content"] = first["content"]
        more["max_tokens"] = 5000
        status, _, answer = post(port, more)
        self.assertEqual(status, 402)
        self.assertIn("start a new one", answer["error"]["message"])
        self.assertEqual(post(port, ask(max_tokens=5000))[0], 200)

    def test_worst_case_of_images_pdfs_cache_and_thinking(self):
        def tokens(content, **more):
            body = ask(content, inference_geo="global", max_tokens=0, **more)
            return gate.worst_case(json.dumps(body).encode(), body, {})[0] / 4000
        picture = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 1_000_000}}
        self.assertLess(tokens([picture]), 11_000)
        self.assertGreater(tokens([picture]) - tokens("x"), 4_784)
        nested = {"type": "tool_result", "tool_use_id": "a", "content": [picture] * 3}
        self.assertGreater(tokens([nested]), 3 * 4_784)
        pdf = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBERi0="}}
        self.assertEqual(tokens([pdf]), 1_000_000)
        self.assertEqual(tokens("x" * 5_000_000), 1_000_000)
        marked = [{"type": "text", "text": "x", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]
        self.assertGreater(tokens(marked), 2 * 5_000)
        self.assertGreater(tokens([{"type": "thinking", "thinking": "", "signature": "unknown"}]), 128_000)
        body = ask()
        self.assertGreater(gate.worst_case(b"", body, {})[0], gate.worst_case(b"", body | {"inference_geo": "global"}, {})[0])

    def test_refused_because_the_price_is_unknown(self):
        port = self.start(self.api())
        user = lambda *blocks: [{"role": "user", "content": list(blocks)}]
        for name, body, status in (
                ("other model", ask(model="claude-opus-5-5"), 404), ("dated name", ask(model="claude-opus-5-6-20261221"), 404),
                ("fast mode", ask(speed="fast"), 400), ("web search", ask(tools=[{"type": "web_search_20260318", "name": "web_search"}]), 400),
                ("code execution", ask(tools=[{"type": "code_execution_20260521", "name": "code_execution"}]), 400),
                ("fallbacks", ask(fallbacks="default"), 400), ("thread", ask(thread={"type": "create"}), 400), ("mcp", ask(mcp_servers=[]), 400),
                ("compaction", ask(context_management={"edits": [{"type": "compact_20260112"}]}), 400), ("no limit", {"model": OPUS, "messages": []}, 400),
                ("image by address", ask(messages=user({"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}})), 400),
                ("uploaded file", ask(messages=user({"type": "document", "source": {"type": "file", "file_id": "f"}})), 400),
                ("unknown block", ask(messages=user({"type": "container_upload", "file_id": "f"})), 400),
                ("unknown field in a message", ask(messages=[{"role": "user", "content": "x", "container": "c"}]), 400),
                ("image data that is no text", ask(messages=user({"type": "image", "source": {"type": "base64", "data": [1] * 99_999}})), 400),
                ("two models", json.dumps(ask()).encode()[:-1] + b', "model": "claude-fable-5-2"}', 400)):
            with self.subTest(name):
                self.assertEqual(post(port, body)[0], status)
        self.assertEqual(post(port, {"requests": []}, "/v1/messages/batches")[0], 404)
        self.assertEqual(sum(x["cost_usd"] for x in self.lines()), 0)

    def test_mock_money_is_not_live_money(self):
        post(self.start(), ask())
        port = self.start(self.api(), limit=self.worst(ask()) * 1.01)
        self.assertEqual(post(port, ask())[0], 200)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            gate.Ledger(self.path, "").report()
        for account in ("live gate", "live key one", "live label none", "mock gate"):
            self.assertIn(account, out.getvalue())


class Keys(Base):
    def test_key_is_never_shown(self):
        for how in ("echo_key", "ok"):
            api = self.api(how)
            p, port = self.process("--mode", "live", "--limit-usd", 5, "--key-file", f"{self.dir}/one:5", "--record", self.dir / "record",
                                   "--upstream", f"http://127.0.0.1:{api.port}")
            body = ask("a private question")
            answers = [post(port, body), post(port, ask(stream=True)), post(port, b"{"), post(port, ask(model=KEY[:5]))]
            command = pathlib.Path(f"/proc/{p.pid}/cmdline").read_text() + pathlib.Path(f"/proc/{p.pid}/environ").read_text()
            p.kill()
            printed = p.stdout.read()
            self.assertEqual(api.seen[0][1]["x-api-key"], KEY)
            self.assertEqual({h["request-id"] for _, h, _ in answers[:2]}, {"req_[key removed by apigate]"})
            files = "".join(f.read_text() for f in self.dir.rglob("*") if f.is_file() and f.name not in ("one", "two"))
            for place, text in (("answers", str([(s, h.items(), b) for s, h, b in answers])), ("command", command), ("output", printed), ("files", files)):
                self.assertNotIn(KEY, text, place)
        self.assertNotIn("private question", self.path.read_text())
        self.assertIn("private question", "".join(f.read_text() for f in (self.dir / "record").iterdir()))
        self.assertNotIn("placeholder", files)

    def test_bad_key_file(self):
        (self.dir / "one").write_text(f"{KEY}\nX-Other: 1\n")
        p = subprocess.run([sys.executable, str(HERE / "gate.py"), "--mode", "live", "--port", "0", "--limit-usd", "1", "--ledger", str(self.path),
                            "--key-file", f"{self.dir}/one:1"], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn(KEY, p.stdout + p.stderr)

    def test_request_goes_out_unchanged(self):
        api = self.api()
        raw = json.dumps(ask("Grüße"), ensure_ascii=False, indent=3).encode()
        post(self.start(api), raw, "/v1/messages?beta=true", authorization="Bearer mine", x_run_label="run1", anthropic_beta="some-beta")
        path, headers, sent = api.seen[0]
        headers = {k.lower(): v for k, v in headers.items()}
        self.assertEqual((path, sent, headers["anthropic-beta"]), ("/v1/messages?beta=true", raw, "some-beta"))
        self.assertNotIn("authorization", headers)
        self.assertNotIn("x-run-label", headers)
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", self.start(api))) as c:  # some clients send two such headers
            c.putrequest("POST", "/v1/messages")
            for name, value in (("anthropic-beta", "one"), ("anthropic-beta", "two"), ("content-length", str(len(raw)))):
                c.putheader(name, value)
            c.endheaders(raw)
            c.getresponse().read()
        self.assertEqual({k.lower(): v for k, v in api.seen[1][1].items()}["anthropic-beta"], "one,two")

    def test_only_programs_on_this_machine(self):
        port = self.start()
        self.assertEqual(post(port, ask(), origin="https://example.com")[0], 403)
        self.assertEqual(post(port, ask(), host="example.com")[0], 403)
        self.assertEqual(post(port, ask(), host=f"localhost:{port}")[0], 200)


class MockApi(Base):
    def loop(self, port, body, **headers):
        turns = []
        while True:
            status, _, answer = post(port, body, **headers)
            self.assertEqual(status, 200, answer)
            answer = rebuild(answer) if body.get("stream") else answer
            turns.append(answer)
            if answer["stop_reason"] != "tool_use":
                return turns
            body["messages"] += [{"role": "assistant", "content": answer["content"]}, results(answer)]

    def test_agent_loop_by_the_default_rule(self):
        for stream in (False, True):
            port = self.start()
            third = TOOL2 | {"name": "third"}
            turns = self.loop(port, ask(tools=[TOOL, TOOL2, third], stream=stream))
            calls = [[b["name"] for b in t["content"] if b["type"] == "tool_use"] for t in turns]
            self.assertEqual(calls, [["look_up"], ["send", "third"], []])
            self.assertEqual(turns[0]["content"][-1]["input"], {"order": 5, "how": "fast"})
            self.assertEqual(turns[-1]["stop_reason"], "end_turn")
            self.assertGreater(turns[-1]["usage"]["input_tokens"], turns[0]["usage"]["input_tokens"])

    def test_order_of_stream_events(self):
        _, headers, events = post(self.start(), ask(stream=True, tools=[TOOL]))
        kinds = [e["type"] for e in events]
        self.assertTrue(headers["content-type"].startswith("text/event-stream"))
        self.assertEqual((kinds[0], kinds[-2:]), ("message_start", ["message_delta", "message_stop"]))
        self.assertIsNone(events[0]["message"]["stop_reason"])
        self.assertEqual(events[-2]["delta"]["stop_reason"], "tool_use")
        self.assertIn("signature_delta", [e.get("delta", {}).get("type") for e in events])

    def test_what_the_api_refuses(self):
        port = self.start()
        call = {"type": "tool_use", "id": "toolu_1", "name": "look_up", "input": {}}
        result = {"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}
        text = {"type": "text", "text": "and?"}

        def talk(*contents, **more):
            return ask(tools=[TOOL], **more) | {"messages": [{"role": r, "content": c} for r, c in zip(["user", "assistant"] * 9, contents)]}

        def shape(schema, **more):
            return ask(output_config={"format": {"type": "json_schema", "schema": schema}}, **more)
        fine = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}
        self.assertEqual(post(port, talk("hi", [call], [result, text]))[0], 200)
        self.assertEqual(post(port, shape(fine))[0], 200)
        self.assertEqual(post(port, ask(model=HAIKU, thinking={"type": "disabled"}, tools=[TOOL], tool_choice={"type": "any"}))[0], 200)

        def field(**schema):
            return shape(fine | {"properties": {"a": schema}})

        def example(*examples, **schema):
            return ask(tools=[TOOL | {"input_examples": list(examples)} | ({"input_schema": schema} if schema else {})])
        tree = {"type": "object", "properties": {"kid": {"$ref": "#/$defs/n"}}, "$defs": {"n": {"anyOf": [{"type": "null"}, {"type": "array", "items": {"$ref": "#"}}]}}}
        for name, body in (
                ("root as reference", shape(fine | {"properties": {"a": {"type": "string"}, "kid": {"$ref": "#"}}})),
                ("patterns", field(type="string", pattern=r"^(?:\\b|[a-z]{2,3})+$")), ("allOf", field(allOf=[{"type": "string"}, {"minLength": 1}], type="string")),
                ("examples", example({"order": 7, "how": "slow"}, {"order": 5, "how": "fast"})), ("examples in a tree", example({"kid": [{"kid": None}, {}]}, **tree)),
                ("one deferred tool", ask(tools=[TOOL, TOOL2 | {"defer_loading": True}])), ("bash", ask(tools=[{"type": "bash_20250124", "name": "bash"}])),
                ("only the cache", ask(max_tokens=0)), ("user", ask(metadata={"user_id": "x" * 512}, inference_geo="us", diagnostics={"previous_message_id": None})),
                ("images", ask([image(8000, 100, oversized_image="downsize"), image(1000, 1000, oversized_image="error")])),
                ("many images", ask([image(3000, 9)] * 600))):
            with self.subTest(name):
                status, _, answer = post(port, body)
                self.assertEqual(status, 200, answer)
        for name, body, words in (
                ("result missing", talk("hi", [call], "and?"), "without `tool_result`"),
                ("result for another call", talk("hi", [call], [result | {"tool_use_id": "toolu_2"}]), "unexpected `tool_use_id`"),
                ("text before result", talk("hi", [call], [text, result]), "without `tool_result`"),
                ("result twice", talk("hi", [call], [result, result]), "single result"),
                ("same id twice", talk("hi", [call], [result], [call], [result]), "unique"),
                ("answer begun", talk("hi", "The answer is"), "prefill"),
                ("empty text", ask(""), "non-empty"), ("no messages", ask(messages=[]), "at least one message"),
                ("role tool", ask(messages=[{"role": "tool", "content": "x"}]), "role"),
                ("extra field in message", ask(messages=[{"role": "user", "content": "x", "name": "n"}]), "Extra inputs"),
                ("temperature", ask(temperature=0), "temperature"), ("top_k", ask(top_k=5), "top_k"),
                ("budget", ask(thinking={"type": "enabled", "budget_tokens": 1024}), "thinking.type.enabled"),
                ("thinking off", ask(thinking={"type": "disabled"}), "thinking.type.disabled"),
                ("effort", ask(output_config={"effort": "highest"}), "effort"), ("too long", ask(max_tokens=200_000), "maximum"),
                ("forced tool", ask(tools=[TOOL], tool_choice={"type": "any"}), "not supported for this model"),
                ("tool choice without tools", ask(tool_choice={"type": "auto"}), "tool_choice"),
                ("tool name", ask(tools=[TOOL | {"name": "look up"}]), "pattern"), ("tools alike", ask(tools=[TOOL, TOOL]), "unique"),
                ("tool without schema", ask(tools=[{"name": "a"}]), "input_schema"), ("strict tool", ask(tools=[TOOL | {"strict": True}]), "additionalProperties"),
                ("open object", shape({"type": "object", "properties": {}}), "additionalProperties"),
                ("nullable", shape(fine | {"nullable": True}), "nullable"),
                ("recursion", shape({"$ref": "#/$defs/n", "$defs": {"n": fine | {"properties": {"a": {"$ref": "#/$defs/n"}}}}}), "recursive"),
                ("image that is none", ask([{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}]), "match"),
                ("five cache marks", ask([text | {"cache_control": {"type": "ephemeral"}}] * 5), "maximum of 4"),
                ("nothing, as a stream", ask(max_tokens=0, stream=True), "max_tokens: 0"), ("nothing, as JSON", shape(fine, max_tokens=0), "max_tokens: 0"),
                ("nothing from a tool", ask(model=HAIKU, max_tokens=0, tools=[TOOL], tool_choice={"type": "any"}), "max_tokens: 0"),
                ("long user", ask(metadata={"user_id": "x" * 513}), "512"), ("user as number", ask(metadata={"user_id": 7}), "user_id"),
                ("place", ask(inference_geo="mars"), "inference_geo"), ("diagnostics", ask(diagnostics="x"), "diagnostics"),
                ("parallel", ask(tools=[TOOL], tool_choice={"type": "auto", "disable_parallel_tool_use": "yes"}), "boolean"),
                ("strict as text", ask(tools=[TOOL | {"strict": "no"}]), "boolean"), ("own name for bash", ask(tools=[{"type": "bash_20250124", "name": "shell"}]), "'bash'"),
                ("all tools deferred", ask(tools=[TOOL | {"defer_loading": True}]), "defer_loading"),
                ("example with a wrong value", example({"order": 7, "how": "slowly"}), "input_examples.0"), ("example too small", example({"order": 4, "how": "slow"}), "input_examples.0"),
                ("example with a wrong type", example({"order": True, "how": "slow"}), "input_examples.0"), ("example without a field", example({"order": 7}), "input_examples.0"),
                ("example in a tree", example({"kid": [{"kid": 5}]}, **tree), "input_examples.0"),
                ("lookahead", field(type="string", pattern="^(?=a).*$"), "pattern"), ("lookbehind", field(type="string", pattern="(?<!a)b"), "pattern"),
                ("word boundary", field(type="string", pattern=r"\bfoo"), "pattern"), ("backreference", field(type="string", pattern=r"(a)\1"), "pattern"),
                ("allOf of two types", field(allOf=[{"type": "string"}, {"type": "integer"}]), "allOf"),
                ("allOf with a choice", field(allOf=[{"type": "string"}, {"anyOf": [{"type": "string"}]}]), "allOf"),
                ("wide image", ask([image(8001, 9)]), "8000"), ("many large images", ask([image(9, 3001)] * 21), "many-image"), ("601 images", ask([image(9, 9)] * 601), "600"),
                ("images in results", talk("hi", [call], [result | {"content": [image(9, 3001)] * 21}]), "many-image"),
                ("heavy image", ask([image(9, 9, more=b"\0" * 7_500_000)]), "10 MB"), ("no downsizing", ask([image(2577, 9, oversized_image="error")]), "oversized_image"),
                ("too much text", ask("word " * 600_000), "too long"),
                ("made-up thinking", talk("hi", [{"type": "thinking", "thinking": "", "signature": "x"}, call], [result]), "signature")):
            with self.subTest(name):
                status, _, answer = post(port, body)
                self.assertEqual((status, answer["error"]["type"]), (400, "invalid_request_error"), answer)
                self.assertIn(words, answer["error"]["message"])
        self.assertEqual(post(port, ask(temperature=1))[0], 200)
        self.assertEqual(post(port, ask(temperature=1), anthropic_version="2026-10-21")[0], 400)
        self.assertEqual(post(port, ask(), x_api_key="")[0], 401)
        self.assertEqual(post(port, ask(), x_api_key="", authorization="Bearer x")[0], 200)

    def test_malformed_requests_get_a_400_and_cost_nothing(self):
        port = self.start()
        for name, body in (
                ("broken JSON", b"{"), ("very deep JSON", b'{"a":' * 200_000 + b"1" + b"}" * 200_000), ("a list", b"[]"), ("nothing", b""),
                ("half a surrogate pair", ask("\ud800")), ("max_tokens as text", ask(max_tokens="10")), ("max_tokens too big", ask(max_tokens=10**40)),
                ("messages", ask(messages={"role": "user"})), ("content", ask(5)), ("no role", ask(messages=[{"content": "x"}])), ("block", ask([{"text": "a"}])),
                ("unknown block field", ask([{"type": "text", "text": "a", "id": 1}])), ("system", ask(system=["a"])), ("tools", ask(tools={"a": 1})),
                ("cache mark", ask(cache_control="yes")), ("ttl", ask(cache_control={"type": "ephemeral", "ttl": ["1h"]})), ("output_config", ask(output_config=["x"])),
                ("enum", ask(output_config={"format": {"type": "json_schema", "schema": {"type": "string", "enum": 5}}})), ("thinking", ask(thinking="on")),
                ("property", ask(tools=[{"name": "a", "input_schema": {"type": "object", "properties": {"a": 5}}}])), ("tool_choice", ask(tools=[TOOL], tool_choice="auto")),
                ("required", ask(tools=[{"name": "a", "input_schema": {"type": "object", "required": 5}}])), ("source", ask([{"type": "image", "source": "x"}]))):
            with self.subTest(name):
                self.assertEqual(post(port, body)[0], 400)
        self.assertEqual(post(port, ask(model=[OPUS]))[0], 404)
        self.assertEqual(sum(x["cost_usd"] for x in self.lines()), 0)

    def test_changed_history_is_noticed(self):
        port, body = self.start(), ask(system="Be brief.", tools=[TOOL])
        self.loop(port, body)
        body["messages"].append({"role": "user", "content": "more"})
        self.assertEqual(post(port, body | {"max_tokens": 900})[0], 200)
        changed = body | {"system": "Be brief. It is 12:01."}
        status, _, answer = post(port, changed)
        self.assertEqual(status, 400)
        self.assertIn("bound to a different conversation", answer["error"]["message"])
        self.assertEqual(post(port, body | {"messages": body["messages"][2:]})[0], 400)
        changed["thinking"] = {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}
        status, _, answer = post(port, changed, anthropic_beta="thinking-binding-controls-2026-08-01")
        self.assertEqual((status, answer["input_transformations"][0]["type"]), (200, "thinking_dropped"))
        edited = json.loads(json.dumps(body))
        edited["messages"][1]["content"][0]["thinking"] = "Other thoughts."
        self.assertIn("cannot be modified", post(port, edited)[2]["error"]["message"])
        self.assertEqual(post(port, body | {"tools": [TOOL, TOOL2]})[0], 400)
        self.assertEqual(post(port, body | {"tools": [TOOL, TOOL2 | {"defer_loading": True}]})[0], 200)  # the model does not see it
        marked = json.loads(json.dumps(body))
        for mark in ({"cache_control": {"type": "ephemeral"}}, {}):  # a mark inside a result comes and goes
            marked["messages"][2]["content"][0]["content"] = [{"type": "text", "text": "done"} | mark]
            marked["messages"] = marked["messages"][:3] if mark else marked["messages"] + [{"role": "assistant", "content": answer["content"]}, {"role": "user", "content": "more"}]
            status, _, answer = post(port, marked)
            self.assertEqual(status, 200, answer)
        for m in body["messages"]:  # without any thinking blocks the history may change
            if m["role"] == "assistant":
                m["content"] = [b for b in m["content"] if b["type"] != "thinking"]
        self.assertEqual(post(port, body | {"system": "Other."})[0], 200)

    def test_thinking_of_another_model(self):
        """Read by some models and then checked, dropped by the others without an error."""
        port, reads = self.start(), {OPUS: {OPUS, SONNET, HAIKU, FABLE}, SONNET: {SONNET, HAIKU}, HAIKU: {HAIKU}, FABLE: {FABLE, HAIKU}}
        for writer in reads:
            body = ask(model=writer, system="Be brief.")
            body["messages"] += [{"role": "assistant", "content": post(port, body)[2]["content"]}, {"role": "user", "content": "more"}]
            for reader in reads:
                with self.subTest(writer=writer, reader=reader):
                    self.assertEqual(post(port, body | {"model": reader})[0], 200)
                    self.assertEqual(post(port, body | {"model": reader, "system": "Other."})[0], 400 if writer in reads[reader] else 200)

    def test_answers_that_are_cut_off(self):
        tool = {"name": "save", "input_schema": {"type": "object", "properties": {"n": {"type": "integer"}, "text": {"type": "string"}}, "required": ["n", "text"]}}
        full = {"n": 1, "text": "x" * 400}
        port = self.start(script={"*": [{"tools": [{"name": "save", "input": full}] * 2}] * 99})
        for how, stream, more, limit in (("max_tokens", False, {"x_mock": "max_tokens"}, 1000), ("schema_enforcement_failed", True, {"x_mock": "schema_enforcement_failed"}, 1000),
                                         ("max_tokens", False, {}, 220), ("max_tokens", True, {}, 220)):
            with self.subTest(how=how, stream=stream, limit=limit):
                # with the x-mock header the default rule makes the call, otherwise the script; both are cut
                body = ask(tools=[tool | {"input_schema": tool["input_schema"] | {"properties": {"n": {"const": 1}, "text": {"const": full["text"]}}}}], stream=stream, max_tokens=limit)
                answer = post(port, body, **more)[2]
                if stream:
                    parts = "".join(e["delta"].get("partial_json", "") for e in answer if e["type"] == "content_block_delta")
                    self.assertRaises(ValueError, json.loads, parts)
                    self.assertTrue(json.dumps(full).startswith(parts.rstrip('"')) and len(parts) > 9)
                    answer = rebuild(answer)
                else:
                    half = answer["content"][-1]["input"]
                    self.assertEqual(half["n"], 1)
                    self.assertTrue(0 < len(half["text"]) < 400)
                self.assertEqual((answer["stop_reason"], [b["type"] for b in answer["content"]]), (how, ["thinking", "tool_use"]))
                self.assertLessEqual(answer["usage"]["output_tokens"], limit)
        schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}
        answer = post(port, ask(output_config={"format": {"type": "json_schema", "schema": schema}}), x_mock="schema_enforcement_failed")[2]
        self.assertEqual(answer["stop_reason"], "schema_enforcement_failed")
        self.assertRaises(ValueError, json.loads, answer["content"][-1]["text"])

    def test_errors_and_odd_answers_on_request(self):
        port = self.start()
        for status, kind in ((400, "invalid_request_error"), (401, "authentication_error"), (429, "rate_limit_error"), (500, "api_error"), (529, "overloaded_error")):
            got, headers, answer = post(port, ask(), x_mock=str(status))
            self.assertEqual((got, answer["error"]["type"], answer["type"]), (status, kind, "error"))
            self.assertEqual(headers["request-id"], answer["request_id"])
        self.assertEqual(post(port, ask(), x_mock="429")[1]["retry-after"], "1")
        answer = post(port, ask(), x_mock="refusal")[2]
        self.assertEqual((answer["stop_reason"], answer["content"], answer["stop_details"]["type"]), ("refusal", [], "refusal"))
        answer = post(port, ask(), x_mock="max_tokens")[2]
        self.assertEqual((answer["stop_reason"], answer["usage"]["output_tokens"]), ("max_tokens", 1000))
        answer = post(port, ask(max_tokens=20))[2]  # thinking uses up a small limit, as it can in the real API
        self.assertEqual((answer["stop_reason"], [b["type"] for b in answer["content"]]), ("max_tokens", ["thinking"]))
        begin = time.time()
        post(port, ask(), x_mock="slow=0.5")
        self.assertGreater(time.time() - begin, 0.5)
        self.assertEqual(post(port, ask(stream=True), x_mock="stream_error=529")[2][-1]["error"]["type"], "overloaded_error")
        self.assertRaises(http.client.IncompleteRead, post, port, ask(stream=True), x_mock="break")

    def test_script(self):
        port = self.start(script={"a": [{"error": 529}, {"tools": [{"name": "send", "input": {"to": "x@example.com"}}], "text": "Sending."},
                                       {"when": "weather", "text": "Sunny.", "output_tokens": 400}]})
        self.assertEqual(post(port, ask("weather"), x_run_label="a")[2]["usage"]["output_tokens"], 400)
        self.assertEqual(post(port, ask(), x_run_label="a")[0], 529)
        answer = post(port, ask(tools=[TOOL2]), x_run_label="a")[2]
        self.assertEqual([b["type"] for b in answer["content"]], ["thinking", "text", "tool_use"])
        self.assertEqual(post(port, ask(), x_run_label="a")[2]["stop_reason"], "end_turn")

    def test_structured_output(self):
        schema = {"type": "object", "additionalProperties": False, "required": ["day", "kind", "list", "maybe"], "properties": {
            "day": {"type": "string", "format": "date"}, "kind": {"enum": ["a", "b"]}, "maybe": {"anyOf": [{"type": "null"}, {"type": "number"}]},
            "list": {"type": "array", "items": {"$ref": "#/$defs/x"}}}, "$defs": {"x": {"type": "integer"}}}
        answer = post(self.start(), ask(output_config={"format": {"type": "json_schema", "schema": schema}}))[2]
        self.assertEqual(json.loads(answer["content"][-1]["text"]), {"day": "2026-01-31", "kind": "a", "list": [1], "maybe": 1})

    def test_counting_and_cache(self):
        port = self.start()
        body = {k: v for k, v in ask("word " * 1000).items() if k != "max_tokens"}
        status, _, answer = post(port, body, "/v1/messages/count_tokens")
        self.assertEqual((status, list(answer)), (200, ["input_tokens"]))
        self.assertTrue(1500 < answer["input_tokens"] < 2500)
        self.assertEqual(self.lines()[0]["cost_usd"], 0)
        body = ask("word " * 1000, cache_control={"type": "ephemeral"})
        first = post(port, body)[2]
        self.assertGreater(first["usage"]["cache_creation"]["ephemeral_5m_input_tokens"], 1500)
        body["messages"] += [{"role": "assistant", "content": first["content"]}, {"role": "user", "content": "more"}]
        second = post(port, body)[2]["usage"]
        self.assertEqual(second["cache_read_input_tokens"], first["usage"]["cache_creation_input_tokens"])
        line = self.lines()[-1]
        self.assertEqual((line["read"], line["cost_usd"] < self.lines()[-2]["cost_usd"]), (second["cache_read_input_tokens"], True))

    def test_image_size(self):
        self.assertEqual(gate.estimate(image(1000, 1000)), 1296)  # value from the vision page
        for data in (b"GIF89a" + struct.pack("<HH", 700, 500), b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"\0" * 14 + b"\xff\xc2" + struct.pack(">HBHH", 17, 8, 500, 700),
                     b"RIFF....WEBPVP8 ...." + b"...\x9d\x01\x2a" + struct.pack("<HH", 700, 500), b"RIFF....WEBPVP8L....\x2f" + struct.pack("<I", 699 | 499 << 14),
                     b"RIFF....WEBPVP8X........" + (699).to_bytes(3, "little") + (499).to_bytes(3, "little")):
            self.assertEqual(gate.image_size(data), (700, 500))
        for data in (b"", b"\xff\xd8\xff", b"RIFF....WEBPwhat", b"\xff\xd8\xff\xe0\0\0" * 9):
            self.assertEqual(gate.image_size(data), (0, 0))


if __name__ == "__main__":
    unittest.main()
