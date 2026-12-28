#!/usr/bin/env python3
"""apigate: one local door to the Claude API, with a hard spending limit and a mock.

    python3 gate.py --mode mock --port 18790 --limit-usd 5
    python3 gate.py --mode live --port 18790 --limit-usd 20 --key-file ~/keys/main:200
    python3 gate.py status

Clients set ANTHROPIC_BASE_URL=http://127.0.0.1:18790 and any placeholder as the key. See README.md.
Parts: 1 prices, 2 worst case and real cost, 3 ledger, 4 mock: request checks, 5 mock: answers, 6 live, 7 server, 8 start.
Money is counted in whole nano-dollars (USD 1 = 10**9), so that sums are exact.
"""
import argparse, base64, binascii, contextlib, fcntl, hashlib, http.client, json, math, os, pathlib, re, secrets, ssl
import sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------------------------------------------------------------------------------------------- 1 prices

PRICE_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing (read 2026-12-25)"
RATES = ("input", "write_5m", "write_1h", "read", "output")
PRICES = {  # USD per million tokens, in the order of RATES
    "claude-fable-5-2":  (8.00, 10.00, 16.00, 0.20, 40.00),
    "claude-opus-5-6":   (4.00, 5.00, 8.00, 0.20, 20.00),
    "claude-sonnet-5-6": (2.00, 2.50, 4.00, 0.10, 10.00),
    "claude-haiku-5-5":  (0.10, 0.125, 0.20, 0.01, 0.50),
}
# Only Haiku 5.5 is dearer for long prompts: over 100,000 input tokens, cache reads and writes included, the
# whole request pays these prices. The other three cost the same up to their full window.
LONG_PROMPT = {"claude-haiku-5-5": (100_000, (0.50, 0.625, 1.00, 0.05, 2.50))}
BATCH_FACTOR = 0.5  # for reference: the gate does not offer batches, their cost is not known when the call returns
US_ONLY = (11, 10)  # inference_geo "us": every token price times 1.1
CONTEXT = 1_000_000  # window of all four models; the API refuses a longer prompt
MAX_OUTPUT = 128_000  # of all four models, https://platform.claude.com/docs/en/models/overview
IMAGE_TOKENS = 4_784  # most that one image can cost, https://platform.claude.com/docs/en/build-with-claude/vision

NANO = 10**9


def cost(model, tokens, us_only=False):
    """Nano-dollars for a dict of token counts named as in RATES."""
    rates = PRICES[model]
    if model in LONG_PROMPT and sum(tokens.get(k, 0) for k in RATES[:4]) > LONG_PROMPT[model][0]:
        rates = LONG_PROMPT[model][1]
    nano = sum(round(rate * 1000) * tokens.get(kind, 0) for kind, rate in zip(RATES, rates))
    return -(-nano * US_ONLY[0] // US_ONLY[1]) if us_only else nano


def usd(nano):
    return round(nano / NANO, 9)


# ------------------------------------------------------------------------------- 2 worst case and real cost

class Refuse(Exception):
    """An error answer in the shape of the API."""
    def __init__(self, status, message, headers=None):
        super().__init__(message)
        self.status, self.message, self.headers = status, message, headers or {}


ERROR_TYPES = {400: "invalid_request_error", 401: "authentication_error", 402: "billing_error", 403: "permission_error",
               404: "not_found_error", 413: "request_too_large", 429: "rate_limit_error", 500: "api_error",
               502: "api_error", 504: "timeout_error", 529: "overloaded_error"}

# Only what is listed here passes, in both modes: everything else can cost money that the worst case does not see.
FIELDS = {"model", "max_tokens", "messages", "system", "tools", "tool_choice", "stream", "stop_sequences", "metadata",
          "thinking", "output_config", "cache_control", "temperature", "top_p", "top_k", "service_tier",
          "inference_geo", "speed", "diagnostics", "context_management"}
MESSAGE_FIELDS = {"role", "content", "output_config", "clear_at"}
BLOCKS = {"text", "image", "document", "search_result", "thinking", "redacted_thinking", "tool_use", "tool_result"}
CLIENT_TOOLS = {"custom", "bash_20250124", "text_editor_20250728", "memory_20250818"}
EDITS = {"clear_tool_uses_20250919", "clear_thinking_20251015"}


def content_blocks(content):
    return [{"type": "text", "text": content}] if isinstance(content, str) else content or []


def all_blocks(content):
    """Every content block, also those inside tool results, documents and search results."""
    if not isinstance(content, (str, list, type(None))):
        raise Refuse(400, "content: Input should be a valid string or a valid list")
    for block in content_blocks(content):
        if not isinstance(block, dict):
            raise Refuse(400, "content: Input should be a valid dictionary")
        yield block
        if block.get("type") in ("tool_result", "search_result"):
            yield from all_blocks(block.get("content"))
        source = block.get("source")
        if isinstance(source, dict) and source.get("type") == "content":
            yield from all_blocks(source.get("content"))


def cache_lifetimes(x):
    """The lifetime of every cache_control found anywhere in the request."""
    if isinstance(x, dict):
        if isinstance(x.get("cache_control"), dict):
            yield str(x["cache_control"].get("ttl") or "5m")
        x = list(x.values())
    if isinstance(x, list):
        for y in x:
            yield from cache_lifetimes(y)


def fingerprint(sealed):
    return hashlib.sha256(sealed.encode("utf-8", "replace")).hexdigest()


def worst_case(raw, body, thoughts, counting=False):
    """Refuses what has no known upper price; returns (nano-dollars, name of the key that the call is tied to or None).

    Input: one token for each byte of the request, plus fixed amounts for the prompts that the API adds. Exceptions,
    where bytes say nothing: an image counts IMAGE_TOKENS, a PDF the full window, a thinking block the output of the
    answer it came from (its signature is encrypted) or the longest possible output if this gate has not seen it.
    """
    def no(what, why):
        raise Refuse(400, f"apigate: {what} is not allowed through this gate: {why}")

    model = body.get("model")
    if not isinstance(model, str) or model not in PRICES:
        raise Refuse(404, f"model: {str(model)[:80]} (apigate: no price for it; known are {', '.join(PRICES)})")
    for name in body.keys() - FIELDS:
        no(name[:80], "its cost has no known upper bound")
    if body.get("speed") not in (None, "standard"):
        no("speed", "fast mode has its own prices")
    limit = body.get("max_tokens")
    if not counting:
        if limit is None:
            raise Refuse(400, "max_tokens: Field required")
        if type(limit) is not int or limit < 0:
            raise Refuse(400, "max_tokens: Input should be a valid integer, greater than or equal to 0")
        if limit > MAX_OUTPUT:
            raise Refuse(400, f"max_tokens: {str(limit)[:20]} > {MAX_OUTPUT}, which is the maximum allowed number of output tokens for {model}")
    if not isinstance(body.get("messages"), list) or not all(isinstance(m, dict) for m in body["messages"]):
        raise Refuse(400, "messages: Input should be a valid list of messages")
    for name in {name for m in body["messages"] for name in m} - MESSAGE_FIELDS:
        raise Refuse(400, f"messages: {name[:80]}: Extra inputs are not permitted")
    management = body.get("context_management") or {}
    if not isinstance(management, dict) or not isinstance(management.get("edits", []), list):
        raise Refuse(400, "context_management: Input should be a valid dictionary")
    for edit in management.get("edits", []):
        if not isinstance(edit, dict) or edit.get("type") not in EDITS:
            no("this context_management edit", "compaction makes extra model calls")
    tools = body.get("tools") or []
    if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
        raise Refuse(400, "tools: Input should be a valid list")
    size = len(raw) + 5_000

    def text(value):
        need(isinstance(value, str), "messages: image data and signatures must be strings")
        return value
    for tool in tools:
        kind = tool.get("type") or "custom"
        if kind not in CLIENT_TOOLS:
            no(f"tool type {str(kind)[:80]}", "tools that run on the server have their own price or call the model again")
        size += 2_000 * (kind != "custom")
    tied_to, whole_window = None, False
    for part in [body.get("system")] + [m.get("content") for m in body["messages"]]:
        for block in all_blocks(part):
            kind, source = block.get("type"), block.get("source")
            if kind not in BLOCKS:
                no(f"content block {str(kind)[:80]}", "its size cannot be read from the request")
            if kind in ("image", "document"):
                form = source.get("type") if isinstance(source, dict) else None
                if form not in ("base64", "text", "content"):
                    no(f"a source of type {str(form)[:80]}", "its size cannot be read from the request; send base64")
                if form == "base64" and kind == "document":
                    whole_window = True
                elif form == "base64":
                    size += IMAGE_TOKENS - len(text(source.get("data")))
            elif kind in ("thinking", "redacted_thinking"):
                sealed = text(block.get("signature" if kind == "thinking" else "data"))
                key, tokens = thoughts.get(fingerprint(sealed), (None, MAX_OUTPUT))
                size += tokens - len(sealed)
                tied_to = key or tied_to
    lifetimes = set(cache_lifetimes(body))
    rate = "write_1h" if lifetimes - {"5m"} else "write_5m" if lifetimes else "input"
    tokens = {rate: CONTEXT if whole_window else min(size, CONTEXT), "output": limit or 0}
    # The workspace may have "us" as its default, so only an explicit "global" gets the plain price.
    return 0 if counting else cost(model, tokens, body.get("inference_geo") != "global"), tied_to


class Meter:
    """Reads the usage numbers out of an answer, whole or streamed."""
    def __init__(self):
        self.usage, self.complete, self.seals = {}, False, []

    def read(self, data):
        """Returns the type of the event; what cannot be read adds nothing, so the call stays incomplete."""
        with contextlib.suppress(ValueError, AttributeError, TypeError, KeyError):
            event = json.loads(data)
            self._event(event)
            return event.get("type")

    def _event(self, e):
        kind = e.get("type")
        if kind in ("message", "message_start"):
            message = e if kind == "message" else e["message"]
            self._add(message.get("usage"))
            for block in message.get("content") or []:
                self._seal(block)
            self.complete = kind == "message" and self._counted(message.get("usage"))
        elif kind == "content_block_start":
            self._seal(e["content_block"])
        elif kind == "content_block_delta" and e["delta"].get("type") == "signature_delta":
            self.seals.append(e["delta"]["signature"])
        elif kind == "message_delta":
            self._add(e.get("usage"))
            self.complete = bool(e["delta"].get("stop_reason")) and self._counted(e.get("usage")) \
                and self._counted(self.usage)

    def _add(self, usage):
        self.usage.update({k: v for k, v in (usage or {}).items() if v is not None})

    def _seal(self, block):
        sealed = block.get("signature") or (block.get("data") if block.get("type") == "redacted_thinking" else None)
        if sealed:
            self.seals.append(sealed)

    @staticmethod
    def _counted(usage):
        return type((usage or {}).get("output_tokens")) is int

    def tokens(self, usage=None):
        u = self.usage if usage is None else usage
        written, split = u.get("cache_creation_input_tokens") or 0, u.get("cache_creation") or {}
        short = min(written, split.get("ephemeral_5m_input_tokens") or 0)  # without a split: all at the dearer price
        return {"input": u.get("input_tokens") or 0, "write_5m": short, "write_1h": written - short,
                "read": u.get("cache_read_input_tokens") or 0, "output": u.get("output_tokens") or 0}

    def bill(self, call, status):
        """(nano-dollars, token counts, note) for a finished or broken answer."""
        if call.counting or 400 <= status < 500 or status == 529:
            return 0, self.tokens(), "not billed"
        geo = self.usage.get("inference_geo") or call.body.get("inference_geo")
        us_only = geo not in (None, "global", "not_available")
        if self.complete and "input_tokens" in self.usage:
            rounds = self.usage.get("iterations") or []
            nano = max(cost(call.model, self.tokens(), us_only),
                       sum(cost(call.model, self.tokens(r), us_only) for r in rounds))
            return nano, self.tokens(), "above the reserved amount" if nano > call.reserved else ""
        if status == 200 and "input_tokens" in self.usage:
            tokens = self.tokens() | {"output": max(call.body["max_tokens"], self.tokens()["output"])}
            return cost(call.model, tokens, us_only), tokens, "broken off: output booked at max_tokens"
        return call.reserved, self.tokens(), "no usage numbers: reserved amount booked"


# --------------------------------------------------------------------------------------------------- 3 ledger

class Ledger:
    """<path>: one JSON line for each finished call. <path>.open: the limits and the reservations of calls under way.

    Every step reads both files, decides and writes while it holds a file lock, so that threads and other gates on the
    same ledger see each other. A line is written before its reservation is removed; after a crash in between, the
    line wins. A reservation whose gate is no longer running is booked in full. Gates that run at the same time must
    have the same limits, and a key keeps the name under which it was first used, or it would get a second limit.
    """
    def __init__(self, path, mode, limits=None, prints=None):
        """prints: {fingerprint of a key: its name}"""
        self.path, self.mode, self.limits = pathlib.Path(path).resolve(), mode, limits
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.mutex = threading.Lock()
        self.position, self.spent, self.ids, self.unreadable = 0, {}, set(), 0
        if limits:
            with self.locked() as state:
                self.alive = open(f"{self.path}.{mode}", "a", opener=private)  # each gate locks it for as long as it runs
                try:
                    fcntl.flock(self.alive, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if state["limits"].get(mode) != limits:
                        sys.exit("apigate: another gate with other limits is running on this ledger; stop it or use the same limits")
                fcntl.flock(self.alive, fcntl.LOCK_SH)
                names = state.setdefault("names", {})
                for mark, name in (prints or {}).items():
                    if names.setdefault(mark, name) != name:
                        sys.exit(f"apigate: this ledger counts the key in the file {name} under the name {names[mark]}; give the file that name")
                state["limits"][mode] = limits
                self._save(state)

    @contextlib.contextmanager
    def locked(self):
        with self.mutex, open(f"{self.path}.lock", "a", opener=private) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._catch_up()
            try:
                state = json.loads(pathlib.Path(f"{self.path}.open").read_text())
            except FileNotFoundError:
                state = {"limits": {}, "calls": {}}
            for name, c in list(state["calls"].items()):
                if name in self.ids:
                    del state["calls"][name]
                elif not running(c["pid"]):
                    self._append(c | {"id": name, "cost_usd": c["reserved_usd"], "status": 0,
                                      "note": "gate stopped during the call: reserved amount booked"})
                    del state["calls"][name]
                    self._save(state)
            yield state

    def _catch_up(self):
        """Adds the lines written since the last look, by this gate or another."""
        with open(self.path, "ab+", opener=private) as f:
            if f.tell() < self.position:
                raise RuntimeError("the ledger became shorter while the gate was running; restart the gate")
            f.seek(self.position)
            data = f.read()
        whole = data[:data.rfind(b"\n") + 1]
        self.position += len(whole)
        self.torn = len(data) > len(whole)
        for line in whole.splitlines():
            try:
                x = json.loads(line)
                nano = round(x["cost_usd"] * NANO)
                self.ids.add(x["id"])
                for account in ("gate", f"key {x['key']}", f"label {x['label']}"):
                    account = (x["mode"], account)
                    self.spent[account] = self.spent.get(account, 0) + nano
            except (ValueError, KeyError, TypeError):
                self.unreadable += bool(line.strip())  # half a line from a crash; its reservation still stands

    def _append(self, x):
        order = ("time", "id", "mode", "label", "model", "input", "write_5m", "write_1h", "read", "output", "cost_usd",
                 "reserved_usd", "seconds", "status", "key", "note")
        line = json.dumps({k: x[k] for k in order if k in x}).encode() + b"\n"
        with open(self.path, "ab", opener=private) as f:
            f.write(b"\n" * self.torn + line)
            f.flush()
            os.fsync(f.fileno())
        self._catch_up()

    def _save(self, state):
        new = f"{self.path}.open.new"
        with open(new, "w", opener=private) as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(new, f"{self.path}.open")

    def used(self, state, account, mode=None):
        """(spent, reserved) in nano-dollars; account is "gate", "key NAME" or "label NAME"."""
        mode = mode or self.mode
        return self.spent.get((mode, account), 0), sum(
            round(c["reserved_usd"] * NANO) for c in state["calls"].values()
            if c["mode"] == mode and account in ("gate", f"key {c['key']}", f"label {c['label']}"))

    def reserve(self, label, model, nano, tied_to=None):
        """Returns (id, key name) or refuses."""
        limits = self.limits
        with self.locked() as state:
            def room(account, limit):
                return limit is None or sum(self.used(state, account)) + nano <= round(limit * NANO)

            def refuse(what, account, limit, extra=""):
                spent, held = self.used(state, account)
                raise Refuse(402, f"apigate: limit of {what} reached: USD {limit:g} allowed, {usd(spent):.4f} spent, "
                                  f"{usd(held):.4f} reserved, this call can cost up to {usd(nano):.4f}.{extra}",
                             {"x-should-retry": "false"})
            if not room("gate", limits["gate"]):
                refuse("the gate", "gate", limits["gate"])
            label_limit = limits["labels"].get(label, limits["each_label"])
            if not room(f"label {label}", label_limit):
                refuse(f"run label {label}", f"label {label}", label_limit)
            keys = [k for k in limits["keys"] if tied_to in (None, k)] or list(limits["keys"])
            key = next((k for k in keys if room(f"key {k}", limits["keys"][k])), None)
            if key is None:
                last = keys[-1]
                refuse(f"key {last}", f"key {last}", limits["keys"][last],
                       " The conversation holds thinking blocks, which only work with this key: start a new one."
                       if tied_to and len(limits["keys"]) > 1 else "")
            name = f"{int(time.time())}-{secrets.token_hex(6)}"
            state["calls"][name] = {"time": now(), "mode": self.mode, "label": label, "model": model, "key": key,
                                    "reserved_usd": usd(nano), "pid": os.getpid()}
            self._save(state)
            return name, key

    def settle(self, name, nano, tokens, **facts):
        with self.locked() as state:
            call = state["calls"].pop(name, None)
            if call:  # else another gate took this one for dead and has booked the reserved amount
                self._append(call | tokens | facts | {"id": name, "cost_usd": usd(nano)})
                self._save(state)

    def refused(self, label, model, status, note):
        with self.locked():
            self._append({"time": now(), "id": secrets.token_hex(8), "mode": self.mode, "label": label, "key": None,
                          "model": model if isinstance(model, str) and model in PRICES else "unknown", "cost_usd": 0, "status": status, "note": note})

    def report(self):
        with self.locked() as state:
            print(f"ledger {self.path}")
            if self.unreadable:
                print(f"warning: {self.unreadable} unreadable lines")
            print(f"{'':32}{'spent':>12}{'reserved':>12}{'limit':>12}{'left':>12}   (USD)")
            for mode in sorted({m for m, _ in self.spent} | set(state["limits"])):
                limits = state["limits"].get(mode, {"gate": None, "keys": {}, "labels": {}, "each_label": None})
                accounts = {a for m, a in self.spent if m == mode} | {"gate"} | {f"key {k}" for k in limits["keys"]} \
                    | {f"label {k}" for k in limits["labels"]} \
                    | {f"label {c['label']}" for c in state["calls"].values() if c["mode"] == mode}
                for account in sorted(accounts - {"key None"}):
                    kind, _, who = account.partition(" ")
                    limit = {"gate": limits["gate"], "key": limits["keys"].get(who),
                             "label": limits["labels"].get(who, limits["each_label"])}[kind]
                    spent, held = map(usd, self.used(state, account, mode))
                    left = "-" if limit is None else f"{limit - spent - held:.4f}"
                    print(f"{mode + ' ' + account:32}{spent:12.4f}{held:12.4f}"
                          f"{'-' if limit is None else format(limit, '.2f'):>12}{left:>12}")


def private(path, flags):
    return os.open(path, flags, 0o600)


def running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ------------------------------------------------------------------------------------- 4 mock: request checks
# Rules and texts: https://platform.claude.com/docs/en/api/errors (common validation errors), .../api/messages/create,
# .../tool-use/handle-tool-calls, .../structured-outputs/schema-rules, .../thinking/reference/configuration.

def bad(message):
    return Refuse(400, message)


def need(condition, message):
    if not condition:
        raise bad(message)


def only(x, allowed, where):
    need(isinstance(x, dict), f"{where}: Input should be a valid dictionary")
    for name in x.keys() - set(allowed):
        raise bad(f"{where}.{name}: Extra inputs are not permitted".lstrip("."))


def check_request(body, version, betas, counting):
    """Raises the 400 that the API would give. Where the documentation leaves a doubt, the mock is the stricter one."""
    haiku = body["model"] == "claude-haiku-5-5"
    if counting:
        only(body, {"model", "messages", "system", "tools", "tool_choice", "thinking", "output_config", "cache_control",
                    "context_management", "speed"}, "")
    need(type(body.get("stream", False)) is bool, "stream: Input should be a valid boolean")
    stops = body.get("stop_sequences") or []
    need(isinstance(stops, list) and all(isinstance(s, str) and s.strip() for s in stops),
         "stop_sequences: each stop sequence must contain non-whitespace")
    need(body.get("service_tier", "auto") in ("auto", "standard_only"), "service_tier: Input should be 'auto' or 'standard_only'")
    only(body.get("metadata") or {}, {"user_id"}, "metadata")
    only(body.get("diagnostics") or {}, {"previous_message_id"}, "diagnostics")
    for name, value, most in (("metadata.user_id", (body.get("metadata") or {}).get("user_id"), 512),
                              ("diagnostics.previous_message_id", (body.get("diagnostics") or {}).get("previous_message_id"), 256)):
        need(value is None or isinstance(value, str), f"{name}: Input should be a valid string")
        need(len(value or "") <= most, f"{name}: String should have at most {most} characters")
    need(body.get("inference_geo") in (None, "global", "us"), "inference_geo: Input should be 'global' or 'us'")
    for name, default in (("temperature", 1), ("top_p", 0.99), ("top_k", None)):
        if body.get(name) is not None:
            need(version == "2023-06-01", f"{name}: Extra inputs are not permitted")
            need(body[name] == default, f"`{name}` is deprecated for this model.")
    need(body.get("temperature") is None or body.get("top_p") is None, "`temperature` and `top_p` cannot both be specified")
    if body.get("context_management"):
        need("context-management-2025-06-27" in betas, "context_management: Extra inputs are not permitted")

    output = body.get("output_config") or {}
    only(output, {"effort", "format", "task_budget"}, "output_config")
    effort = output.get("effort")
    need(effort in (None, "low", "medium", "high", "xhigh", "max"),
         "output_config.effort: Input should be 'low', 'medium', 'high', 'xhigh' or 'max'")
    need("task_budget" not in output or "task-budgets-2026-03-13" in betas, "output_config.task_budget: Extra inputs are not permitted")
    if output.get("format") is not None:
        only(output["format"], {"type", "schema"}, "output_config.format")
        need(output["format"].get("type") == "json_schema", "output_config.format.type: Input should be 'json_schema'")
        need(isinstance(output["format"].get("schema"), dict), "output_config.format.schema: Field required")
        check_schema(output["format"]["schema"], "output_config.format.schema")

    thinking = body.get("thinking") or {"type": "adaptive"}
    only(thinking, {"type", "display", "block_binding", "budget_tokens"}, "thinking")
    kind = thinking.get("type")
    need(kind in ("adaptive", "disabled", "enabled", "between_tools"), "thinking.type: Input tag is not one of the expected tags")
    need(kind != "enabled", '"thinking.type.enabled" is not supported for this model. Use "thinking.type.adaptive" and '
         '"output_config.effort" to control thinking behavior.')
    need(kind != "between_tools", '"thinking.type.between_tools" is not supported for this model.')
    need(kind != "disabled" or haiku, '"thinking.type.disabled" is not supported for this model. Use "thinking.type.adaptive" '
         'and to minimize thinking, set "output_config.effort" to "low".')
    need(kind != "disabled" or effort not in ("xhigh", "max"), f"output_config.effort '{effort}' is not supported when "
         "thinking is disabled on this model. Use effort 'high' or below, or enable thinking.")
    need(kind == "adaptive" or thinking.keys() == {"type"}, f"thinking.{kind}: Extra inputs are not permitted")
    need("budget_tokens" not in thinking, "thinking.adaptive.budget_tokens: Extra inputs are not permitted")
    beta = {"updates": "thinking-display-updates-2026-08-18", "titles": "thinking-display-titles-2026-12-01"}
    display = thinking.get("display")
    need(display in (None, "summarized", "omitted") or beta.get(display) in betas, "thinking.adaptive.display: Input should be "
         "'summarized' or 'omitted'")
    need("block_binding" not in thinking or "thinking-binding-controls-2026-08-01" in betas,
         "thinking.adaptive.block_binding: Extra inputs are not permitted")

    names = check_tools(body.get("tools") or [])
    choice = body.get("tool_choice")
    if choice is not None:
        only(choice, {"type", "name", "disable_parallel_tool_use"}, "tool_choice")
        need(choice.get("type") in ("auto", "any", "tool", "none"), "tool_choice.type: Input tag is not one of the expected tags")
        need(names, "tool_choice: tool_choice may only be specified while providing tools")
        need(haiku or choice["type"] in ("auto", "none"), 'tool_choice: type "tool" and "any" are not supported for this model.')
        need(choice["type"] != "tool" or choice.get("name") in names, f"Tool '{choice.get('name')}' not found in provided tools")
        need(type(choice.get("disable_parallel_tool_use", False)) is bool, "tool_choice.disable_parallel_tool_use: Input should be a valid boolean")
    if body.get("max_tokens") == 0:
        need(not body.get("stream") and not output.get("format") and (choice or {}).get("type") not in ("any", "tool"),
             "max_tokens: 0 is not supported with stream, output_config.format or a forced tool_choice")

    system = body.get("system")
    need(system is None or isinstance(system, (str, list)), "system: Input should be a valid string")
    for i, block in enumerate(system if isinstance(system, list) else []):
        need(block.get("type") == "text", f"system.{i}.type: Input should be 'text'")
        need(isinstance(block.get("text"), str) and block["text"], "system: text content blocks must be non-empty")
    check_messages(body["messages"], version, betas)
    check_images([b for m in body["messages"] for b in all_blocks(m["content"]) if b["type"] == "image"])
    if output.get("format"):
        for m in body["messages"]:
            need(not any((b.get("citations") or {}).get("enabled") for b in all_blocks(m.get("content"))
                         if b["type"] in ("document", "search_result")), "citations: not compatible with output_config.format")
    marked = (body.get("tools") or []) + list(all_blocks(system)) + [b for m in body["messages"] for b in all_blocks(m["content"])] + [body]
    marks = [x["cache_control"] for x in marked if x.get("cache_control") is not None]
    for mark in marks:
        only(mark, {"type", "ttl"}, "cache_control")
        need(mark.get("type") == "ephemeral", "cache_control.type: Input should be 'ephemeral'")
    order = [mark.get("ttl", "5m") for mark in marks]
    need(len(order) <= 4, f"A maximum of 4 blocks with cache_control may be provided. Found {len(order)}.")
    need(set(order) <= {"5m", "1h"}, "cache_control.ttl: Input should be '5m' or '1h'")
    need("5m" not in order or "1h" not in order[order.index("5m"):],
         "cache_control: a ttl='1h' cache_control block must not come after a ttl='5m' cache_control block.")


OWN_NAMES = {"bash_20250124": "bash", "text_editor_20250728": "str_replace_based_edit_tool", "memory_20250818": "memory"}


def check_tools(tools):
    names = []
    need(not tools or loaded(tools), "All tools have defer_loading set. At least one tool must be non-deferred.")
    for i, tool in enumerate(tools):
        kind = tool.get("type") or "custom"
        names.append(tool.get("name"))
        need(isinstance(tool.get("name"), str), f"tools.{i}.{kind}.name: Field required")
        for name in ("strict", "defer_loading", "eager_input_streaming"):
            need(tool.get(name) in (None, True, False), f"tools.{i}.{kind}.{name}: Input should be a valid boolean")
        if kind != "custom":
            need(tool["name"] == OWN_NAMES[kind], f"tools.{i}.{kind}.name: Input should be '{OWN_NAMES[kind]}'")
            continue
        only(tool, {"type", "name", "description", "input_schema", "cache_control", "strict", "defer_loading",
                    "allowed_callers", "input_examples", "eager_input_streaming"}, f"tools.{i}.custom")
        need(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", tool["name"]),
             f"tools.{i}.custom.name: String should match pattern '^[a-zA-Z0-9_-]{{1,128}}$'")
        schema = tool.get("input_schema")
        need(isinstance(schema, dict), f"tools.{i}.custom.input_schema: Field required")
        need(schema.get("type") == "object", f"tools.{i}.custom.input_schema.type: Input should be 'object'")
        need(isinstance(schema.get("properties", {}), dict), f"tools.{i}.custom.input_schema.properties: Input should be a valid dictionary")
        needed = schema.get("required", [])
        need(all(isinstance(v, (dict, bool)) for v in schema.get("properties", {}).values()) and isinstance(needed, list)
             and all(isinstance(r, str) for r in needed), f"tools.{i}.custom.input_schema: JSON schema is invalid. It must match JSON Schema draft 2020-12")
        if tool.get("strict"):
            check_schema(schema, f"tools.{i}.custom.input_schema")
        examples = tool.get("input_examples") or []
        need(isinstance(examples, list) and all(isinstance(x, dict) for x in examples), f"tools.{i}.custom.input_examples: Input should be a valid list of dictionaries")
        for n, x in enumerate(examples):
            need(fits(x, schema, schema), f"tools.{i}.custom.input_examples.{n}: the example does not match the input_schema")
    need(len(set(names)) == len(names), "tools: Tool names must be unique.")
    need(sum(bool(t.get("strict")) for t in tools) <= 256, "tools: at most 256 strict tools")
    return names


SCHEMA_WORDS = {"type", "properties", "required", "additionalProperties", "items", "enum", "const", "anyOf", "allOf", "$ref",
                "$defs", "definitions", "default", "format", "pattern", "minItems", "minLength", "maxLength", "title",
                "description", "examples", "$schema", "$id", "$comment"}
SCHEMA_FORMATS = {"date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid"}


def find_ref(ref, root):
    need(isinstance(ref, str) and ref.startswith("#"), f"schema: external $ref {ref!r} is not supported")
    x = root
    for step in ref[1:].strip("/").split("/") if ref not in ("#", "#/") else []:
        need(isinstance(x, dict) and step in x, f"schema: $ref {ref!r} not found")
        x = x[step]
    return x


JSON_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None), "integer": int, "number": (int, float)}


def fits(x, s, root, depth=0):
    """Whether a value matches a JSON schema, as far as the usual keywords go; what is not known here does not count against it."""
    if not isinstance(s, dict) or depth > 50:
        return s is not False
    kinds = s.get("type") or []
    kinds = kinds if isinstance(kinds, list) else [kinds]
    number = isinstance(x, (int, float)) and not isinstance(x, bool)
    ok = not kinds or any(isinstance(x, JSON_TYPES.get(k, object)) and (number or k not in ("integer", "number")) for k in kinds)
    ok = ok and ("const" not in s or x == s["const"]) and ("enum" not in s or x in s["enum"])
    ok = ok and ("$ref" not in s or fits(x, find_ref(s["$ref"], root), root, depth + 1))
    ok = ok and all(fits(x, p, root, depth + 1) for p in s.get("allOf", []))
    ok = ok and all(any(fits(x, p, root, depth + 1) for p in s[word]) for word in ("anyOf", "oneOf") if word in s)
    if isinstance(x, dict):
        known, others = s.get("properties", {}), s.get("additionalProperties", True)
        ok = ok and all(k in x for k in s.get("required", [])) \
            and all(fits(v, known.get(k, True if "patternProperties" in s else others), root, depth + 1) for k, v in x.items())
    if isinstance(x, list):
        ok = ok and s.get("minItems", 0) <= len(x) <= s.get("maxItems", len(x)) and all(fits(v, s.get("items", True), root, depth + 1) for v in x)
    if isinstance(x, str):
        ok = ok and s.get("minLength", 0) <= len(x) <= s.get("maxLength", len(x))
    if number:
        ok = ok and s.get("minimum", x) <= x <= s.get("maximum", x)
    return ok


def check_schema(s, where, root=None, refs=()):
    """The limits of structured outputs and strict tools."""
    root = s if root is None else root
    need(isinstance(s, dict), f"{where}: a schema must be an object")
    for word in s.keys() - SCHEMA_WORDS:
        raise bad(f"{where}: For '{s.get('type', 'schema')}' type, property '{word}' is not supported")
    if s.get("type") == "object" or "properties" in s:
        need(s.get("additionalProperties") is False, f"{where}: For 'object' type, 'additionalProperties' must be explicitly set to false")
    need(s.get("minItems", 0) in (0, 1), f"{where}: For 'array' type, 'minItems' values other than 0 or 1 are not supported")
    need(s.get("format") is None or s["format"] in SCHEMA_FORMATS, f"{where}: string format '{s.get('format')}' is not supported")
    need(all(not isinstance(v, (dict, list)) for v in s.get("enum", [])), f"{where}: complex types in enum are not supported")
    need("anyOf" not in s or not s.keys() & {"type", "properties", "items", "enum", "const"}, f"{where}: anyOf next to other keywords is not supported")
    if s.get("pattern") is not None:
        need(isinstance(s["pattern"], str), f"{where}: 'pattern' must be a string")
        need(not re.search(r"\(\?<?[=!]|\\[bB1-9]", s["pattern"].replace("\\\\", "")),
             f"{where}: lookaround, word boundaries and backreferences are not supported in 'pattern'")
    parts = s.get("allOf", [])
    need(len({json.dumps(p["type"]) for p in [s, *parts] if "type" in p}) <= 1 or not parts, f"{where}: allOf with conflicting types")
    need(len(parts) < 2 or not any(p.keys() & {"$ref", "anyOf", "allOf"} for p in parts),
         f"{where}: allOf with several schemas cannot hold $ref, anyOf or allOf")
    if s.get("$ref") == "#" and not refs:
        return  # the root itself is allowed outside $defs
    if "$ref" in s:
        need(s["$ref"] not in refs, f"{where}: recursive schemas are not supported")
        check_schema(find_ref(s["$ref"], root), where, root, refs + (s["$ref"],))
    children = [(f"properties.{k}", v) for k, v in (s.get("properties") or {}).items()]
    children += [("items", s["items"])] if "items" in s else []
    children += [(f"{word}.{n}", v) for word in ("anyOf", "allOf") for n, v in enumerate(s.get(word, []))]
    for name, child in children:
        check_schema(child, f"{where}.{name}", root, refs)


MAGIC = {"image/png": b"\x89PNG", "image/jpeg": b"\xff\xd8\xff", "image/gif": b"GIF8", "image/webp": b"RIFF", "application/pdf": b"%PDF"}
BLOCK_FIELDS = {"text": {"text", "citations"}, "image": {"source", "oversized_image"}, "document": {"source", "title", "context", "citations"},
                "search_result": {"source", "title", "content", "citations"}, "thinking": {"thinking", "signature"},
                "redacted_thinking": {"data"}, "tool_use": {"id", "name", "input", "caller"},
                "tool_result": {"tool_use_id", "content", "is_error", "status"}}
ROLE_BLOCKS = {"user": {"text", "image", "document", "search_result", "tool_result"}, "system": {"text"},
               "assistant": {"text", "thinking", "redacted_thinking", "tool_use"}}


def image_size(data):
    """(width, height) from the head of a PNG, GIF, JPEG or WebP file; (0, 0) if it cannot be read."""
    def number(at, size, order="little"):
        return int.from_bytes(data[at:at + size], order)
    if data[:4] == b"\x89PNG":
        return number(16, 4, "big"), number(20, 4, "big")
    if data[:4] == b"GIF8":
        return number(6, 2), number(8, 2)
    if data[:4] == b"RIFF":
        return {b"VP8X": (number(24, 3) + 1, number(27, 3) + 1), b"VP8 ": (number(26, 2) & 0x3fff, number(28, 2) & 0x3fff),
                b"VP8L": ((number(21, 4) & 0x3fff) + 1, (number(21, 4) >> 14 & 0x3fff) + 1)}.get(data[12:16], (0, 0))
    at = 2
    while data[:2] == b"\xff\xd8" and at + 9 <= len(data) and data[at] == 0xff:
        if data[at + 1] in range(0xc0, 0xd0) and data[at + 1] not in (0xc4, 0xc8, 0xcc):
            return number(at + 7, 2, "big"), number(at + 5, 2, "big")
        at += 1 if data[at + 1] == 0xff else 2 + number(at + 2, 2, "big")
    return 0, 0


def check_images(images):
    """Limits of the vision page."""
    need(len(images) <= 600, f"messages: too many images: {len(images)} > 600")
    most = 3000 if len(images) > 20 else 8000
    for b in images:
        data = b["source"]["data"]
        need(len(data) <= 10_000_000, f"messages: image exceeds 10 MB maximum: {len(data)} bytes")
        w, h = image_size(base64.b64decode(data))
        need(max(w, h) <= most, f"messages: image of {w}x{h} pixels: at least one of the image dimensions exceeds the maximum of {most} pixels"
             + " for many-image requests" * (most == 3000))
        need(b.get("oversized_image") in (None, "downsize", "error"), "messages: image.oversized_image: Input should be 'downsize' or 'error'")
        need(b.get("oversized_image") != "error" or max(w, h) <= 2576 and math.ceil(w / 28) * math.ceil(h / 28) <= IMAGE_TOKENS,
             f"messages: image of {w}x{h} pixels is larger than the model reads, and oversized_image is 'error'")


def check_block(b, role, where, version):
    kind = b["type"]
    need(kind in ROLE_BLOCKS[role], f"{where}: `{kind}` blocks are not allowed in `{role}` messages")
    only(b, BLOCK_FIELDS[kind] | {"type"} | ({"cache_control"} if "thinking" not in kind else set()), f"{where}.{kind}")
    need(isinstance(b.get("citations") or {}, dict if role == "user" and kind != "text" else (list, dict)), f"{where}.{kind}.citations: Input should be a valid dictionary")
    if kind == "text":
        need(isinstance(b.get("text"), str), f"{where}.text.text: Field required")
        need(b["text"], f"{where}: text content blocks must be non-empty")
        need(b["text"].strip(), f"{where}: text content blocks must contain non-whitespace text")
        need(role != "user" or not b.get("citations") or version == "2023-06-01", f"{where}: `citations` are not allowed on user text")
    elif kind == "tool_use":
        need(isinstance(b.get("input"), dict), f"{where}.tool_use.input: Input should be a valid dictionary")
        need(re.fullmatch(r"[a-zA-Z0-9_-]+", str(b.get("id", ""))), f"{where}.tool_use.id: String should match pattern '^[a-zA-Z0-9_-]+$'")
        need(isinstance(b.get("name"), str) and 1 <= len(b["name"]) <= 200, f"{where}.tool_use.name: Field required")
    elif kind == "thinking":
        need(isinstance(b.get("thinking"), str), f"{where}.thinking.thinking: Field required")
        need(isinstance(b.get("signature"), str), f"{where}.thinking.signature: Field required")
    elif kind in ("image", "document"):
        source = b["source"]
        if source["type"] == "base64":
            media = source.get("media_type")
            need(media in MAGIC and (media == "application/pdf") == (kind == "document"),
                 f"{where}.{kind}.source.base64.media_type: Input should be one of the supported types")
            try:
                data = base64.b64decode(source.get("data") or "", validate=True)
            except (binascii.Error, ValueError, TypeError):
                raise bad(f"{where}.{kind}.source.base64: invalid base64 data")
            need(data.startswith(MAGIC[media]), f"{where}.{kind}.source.base64.data: The data does not match the media type {media}")
        elif source["type"] == "text":
            need(source.get("media_type") == "text/plain", f"{where}.document.source.text.media_type: Input should be 'text/plain'")
            need(isinstance(source.get("data"), str) and source["data"], f"{where}.document.source.text.data: Field required")
    elif kind == "tool_result":
        need(isinstance(b.get("tool_use_id"), str), f"{where}.tool_result.tool_use_id: Field required")
        need(not ("status" in b and "is_error" in b), f"{where}.tool_result: `status` cannot be combined with `is_error`")
        for n, inner in enumerate(content_blocks(b.get("content"))):
            need(inner["type"] in ("text", "image", "document", "search_result"), f"{where}.tool_result.content.{n}: unexpected type")
            if inner["type"] != "text" or not isinstance(b["content"], str):
                check_block(inner, "user", f"{where}.tool_result.content.{n}", version)


def check_messages(messages, version, betas):
    need(messages, "messages: at least one message is required")
    runs = []  # neighbours with the same role count as one turn
    for i, m in enumerate(messages):
        role = m.get("role")
        need(role in ROLE_BLOCKS, f"messages.{i}.role: Input should be 'user', 'assistant' or 'system'")
        effort_only = role == "system" and m.get("content") == [] and "output_config" in m
        only(m, {"role", "content"} | ({"output_config"} if "mid-conversation-output-config-2026-07-01" in betas else set())
             | ({"clear_at"} if "mid-conversation-system-clear-at-2026-08-21" in betas else set()), f"messages.{i}")
        need("content" in m, f"messages.{i}.content: Field required")
        if effort_only:
            continue
        need(m["content"], f"messages.{i}: all messages must have non-empty content")
        blocks = [(i, j, b) for j, b in enumerate(content_blocks(m["content"]))]
        for i_, j, b in blocks:
            check_block(b, role, f"messages.{i_}.content.{j}", version)
        if runs and runs[-1][0] == role:
            runs[-1][1].extend(blocks)
        else:
            runs.append((role, blocks))
    need(runs and runs[0][0] == "user", 'messages: first message must use the "user" role')
    need(runs[-1][0] != "assistant", "This model does not support assistant message prefill. The conversation must end with a user message.")
    waiting, late, known = [], set(), set()
    for n, (role, blocks) in enumerate(runs):
        if role == "system":
            need(runs[n - 1][0] == "user" and (n == len(runs) - 1 or runs[n + 1][0] == "assistant"),
                 f"messages.{blocks[0][0]}: a system message must follow a user message and be last or be followed by an assistant message")
        elif role == "assistant":
            waiting = [b["id"] for _, _, b in blocks if b["type"] == "tool_use"]
            need(len(set(waiting)) == len(waiting) and not known & set(waiting), f"messages.{blocks[0][0]}: `tool_use` ids must be unique")
            known |= set(waiting)
        else:
            results = [(i, j, b) for i, j, b in blocks if b["type"] == "tool_result"]
            given = [b["tool_use_id"] for _, _, b in results]
            for i, j, b in results:
                need(b["tool_use_id"] in waiting or b["tool_use_id"] in late,
                     f"messages.{i}.content.{j}: unexpected `tool_use_id` found in `tool_result` blocks: {b['tool_use_id']}. Each "
                     "`tool_result` block must have a corresponding `tool_use` block in the previous message.")
                need(given.count(b["tool_use_id"]) == 1, f"messages.{i}.content.{j}: each tool_use must have a single result. "
                     f"Found multiple `tool_result` blocks with id: {b['tool_use_id']}")
            missing = [x for x in waiting if x not in given]
            in_front = [b["type"] for _, _, b in blocks[:len(results)]].count("tool_result") == len(results)
            need(not missing and (in_front or not waiting), f"messages.{blocks[0][0] - 1}: `tool_use` ids were found without `tool_result` "
                 f"blocks immediately after: {', '.join(missing or waiting)}. Each `tool_use` block must have a corresponding "
                 "`tool_result` block in the next message.")
            late |= {b["tool_use_id"] for _, _, b in results if b.get("status") == "running"}
            waiting = []


# -------------------------------------------------------------------------------------------- 5 mock: answers

def digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()[:20]


def bare(x):
    """Without cache marks, also those of the blocks inside a block: they are not content."""
    if isinstance(x, list):
        return [bare(b) for b in x]
    return {k: bare(v) if k in ("content", "source") and not isinstance(v, str) else v for k, v in x.items() if k != "cache_control"} \
        if isinstance(x, dict) else x


def loaded(tools):
    """The tools that the model sees. Nothing can call up a deferred one here: the gate refuses tool search and its blocks."""
    return [t for t in tools or [] if not t.get("defer_loading")]


# Whose thinking blocks each model reads: https://platform.claude.com/docs/en/build-with-claude/preserved-thinking
READS = {"claude-fable-5-2": {"claude-fable-5-2", "claude-haiku-5-5"}, "claude-opus-5-6": set(PRICES),
         "claude-sonnet-5-6": {"claude-sonnet-5-6", "claude-haiku-5-5"}, "claude-haiku-5-5": {"claude-haiku-5-5"}}


def check_seals(body, betas):
    """A thinking block is only valid after exactly the system prompt, tools and messages that it was written for.
    Returns (digest of the whole prompt, last seal, list of dropped blocks)."""
    tools = sorted((bare(t) for t in loaded(body.get("tools"))), key=lambda t: str(t.get("name")))
    so_far, last, dropped = digest([tools, [bare(b) for b in content_blocks(body.get("system"))]]), "", []
    drop = ((body.get("thinking") or {}).get("block_binding") or {}).get("prefix_mismatch_behavior") == "drop_block"
    for i, m in enumerate(body["messages"]):
        for j, b in enumerate(content_blocks(m.get("content"))):
            if b["type"] != "thinking":
                so_far = digest([so_far, m["role"], bare(b)])
                continue
            seal = b["signature"].split(".")
            fault = f"messages.{i}.content.{j}: Invalid `signature` in `thinking` block."
            need(len(seal) == 6 and seal[0] == "mock", fault)
            need(digest([*seal[1:5], b["thinking"]]) == seal[5], f"messages.{i}.content.{j}: `thinking` or `redacted_thinking` blocks "
                 "in the latest assistant message cannot be modified. These blocks must remain as they were in the original response.")
            _, model, prompt, before, _, name = seal
            if model not in READS[body["model"]]:
                dropped.append((i, j, "model_binding_mismatch"))
            elif prompt != so_far or (last and before != last):
                need(drop, fault + " The block is bound to a different conversation. Remove the block, or set "
                     '`thinking.block_binding.prefix_mismatch_behavior` to "drop_block".' + (
                         "" if "thinking-binding-controls-2026-08-01" in betas else " That setting requires the "
                         "`thinking-binding-controls-2026-08-01` value in the `anthropic-beta` header."))
                dropped.append((i, j, "prefix_binding_mismatch"))
            last = name
    return so_far, last, dropped


def estimate(block):
    """Tokens of one block, roughly: 2.5 characters for each token (models overview page)."""
    kind, source = block.get("type"), block.get("source") or {}
    if kind == "thinking":
        return int(block["signature"].split(".")[4])
    if kind == "image":
        w, h = image_size(base64.b64decode(source["data"]))
        return min(IMAGE_TOKENS, math.ceil(w / 28) * math.ceil(h / 28)) or IMAGE_TOKENS
    if kind == "document" and source.get("type") == "base64":
        return 4_000 * max(1, len(re.findall(rb"/Type\s*/Page\b", base64.b64decode(source["data"]))))
    if kind == "text":
        return 4 + math.ceil(len(block["text"]) / 2.5)
    if kind == "tool_result" and isinstance(block.get("content"), list):
        return 10 + sum(estimate(b) for b in block["content"])
    return math.ceil(len(json.dumps(bare(block), ensure_ascii=False)) / 2.5)


def example(s, root, depth=0):
    """A value that fits a JSON schema (required fields only; a "pattern" is not looked at)."""
    if not isinstance(s, dict) or depth > 30:
        return "example"
    for word in ("const", "default"):
        if word in s:
            return s[word]
    for word in ("enum", "examples"):
        if s.get(word):
            return s[word][0]
    if "$ref" in s:
        return example(find_ref(s["$ref"], root), root, depth + 1)
    options = s.get("anyOf") or s.get("oneOf")
    if options:
        return example(next((o for o in options if o.get("type") != "null"), options[0]), root, depth + 1)
    if s.get("allOf"):
        parts = [find_ref(p["$ref"], root) if "$ref" in p else p for p in s["allOf"]] + [{k: v for k, v in s.items() if k != "allOf"}]
        s = {k: v for p in parts for k, v in p.items()} | {"properties": {k: v for p in parts for k, v in p.get("properties", {}).items()},
                                                            "required": [k for p in parts for k in p.get("required", [])]}
    kind = s.get("type") or ("object" if s.get("properties") else "string")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "null")
    if kind == "object":
        return {k: example(s.get("properties", {}).get(k, {}), root, depth + 1) for k in s.get("required", [])}
    if kind == "array":
        return [example(s.get("items", {}), root, depth + 1) for _ in range(min(s.get("maxItems", 99), max(1, s.get("minItems", 1))))]
    if kind in ("integer", "number"):
        step = s.get("multipleOf") or 1
        low = s.get("minimum", s.get("exclusiveMinimum", min(1, s.get("maximum", 1), s.get("exclusiveMaximum", 2) - 1)))
        value = math.ceil(low / step) * step
        value += step * (value == s.get("exclusiveMinimum"))
        return int(value) if kind == "integer" else value
    if kind in ("boolean", "null"):
        return True if kind == "boolean" else None
    text = {"date": "2026-01-31", "date-time": "2026-01-31T12:00:00Z", "time": "12:00:00Z", "email": "a@example.com",
            "uri": "https://example.com/", "uuid": "123e4567-e89b-42d3-a456-426614174000", "duration": "P1D",
            "hostname": "example.com", "ipv4": "192.0.2.1", "ipv6": "2001:db8::1"}.get(s.get("format"), "example")
    return text.ljust(s.get("minLength", 0), "x")[:s.get("maxLength", 10_000)]


OWN_SCHEMA = {"bash_20250124": {"command": "echo mock"}, "text_editor_20250728": {"command": "view", "path": "/tmp/example.txt"},
              "memory_20250818": {"command": "view", "path": "/memories"}}


def cut_input(whole, size):
    """What is left of the input of a tool call when only this many characters of its JSON arrive: whole fields, then half a text."""
    part = {}
    for k, v in whole.items():
        if len(json.dumps(part | {k: v})) <= size:
            part[k] = v
            continue
        room = size - len(json.dumps(part | {k: ""})) + 2
        if isinstance(v, str) and room > 0:
            part[k] = v[:min(room, len(v) - 1)]
        break
    return part


class Mock:
    def __init__(self, script=None, thinking_tokens=100):
        self.script, self.thinking_tokens = script or {}, thinking_tokens
        self.lock, self.turn, self.cache = threading.Lock(), {}, {}

    def __call__(self, call):
        """(status, headers, iterator over the lines of the answer), like the live connection."""
        headers, body = call.headers, call.body
        betas = {b.strip() for b in ",".join(headers.get_all("anthropic-beta") or []).split(",")}
        if not (headers.get("x-api-key") or headers.get("authorization")):
            raise Refuse(401, "x-api-key header is required")
        version = headers.get("anthropic-version")
        need(version, "anthropic-version: header is required")
        need(version in ("2023-06-01", "2026-10-21"), f"anthropic-version: {version[:40]!r} is not a valid version")
        try:
            json.dumps(body, ensure_ascii=False).encode()
            check_request(body, version, betas, call.counting)
            prompt, last, dropped = check_seals(body, betas)
        except UnicodeEncodeError:
            raise bad("The request body is not valid JSON: half of a surrogate pair in a string")
        except (TypeError, AttributeError, KeyError, ValueError, IndexError) as e:
            raise bad(f"mock: a field of the request has the wrong type ({type(e).__name__}: {str(e)[:120]})")
        size = sum(t for _, t, _ in self.pieces(body))
        if call.counting:
            return 200, {"content-type": "application/json"}, [json.dumps({"input_tokens": size}).encode()]
        need(size <= CONTEXT, f"prompt is too long: {size} tokens > {CONTEXT} maximum")
        step = self.next_step(call.label, body, headers.get("x-mock"))
        if step.get("error"):
            status = int(step["error"])
            raise Refuse(status, step.get("message", f"mock: error {status} on request"), {"retry-after": "1"} if status == 429 else {})
        message, half_call = self.message(body, step, prompt, last)
        if "thinking-binding-controls-2026-08-01" in betas:
            message["input_transformations"] = [{"type": "thinking_dropped", "path": f"messages.{i}.content.{j}", "reason": why}
                                                for i, j, why in dropped]
        if body.get("stream"):
            return 200, {"content-type": "text/event-stream; charset=utf-8"}, self.events(message, step, half_call)
        time.sleep(step.get("slow", 0))
        if step.get("break"):
            raise ConnectionError("mock: connection broken on request")
        return 200, {"content-type": "application/json"}, [json.dumps(message).encode()]

    def next_step(self, label, body, header):
        """What to answer: the x-mock header, then the script, then the default rule (an empty step)."""
        if header:
            step = {}
            for word in header.split(","):
                name, _, value = word.strip().partition("=")
                need(not value or re.fullmatch(r"\d+(\.\d+)?", value), f"mock: {word.strip()[:40]!r} in the x-mock header needs a number")
                step |= {"error": int(name)} if name.isdigit() else {"slow": float(value or 1)} if name == "slow" else \
                    {"stop": name} if name in ("max_tokens", "refusal", "schema_enforcement_failed") else \
                    {"stream_error": int(value or 529)} if name == "stream_error" else {"break": True} if name == "break" else {"?": name}
            need("?" not in step, f"mock: unknown word {step.get('?')!r} in the x-mock header")
            return step
        steps = self.script.get(label, self.script.get("*", []))
        heard = json.dumps(body["messages"][-1], ensure_ascii=False)
        for step in steps:
            if step.get("when") and step["when"] in heard:
                return step
        in_order = [s for s in steps if not s.get("when")]
        with self.lock:
            n = self.turn[label] = self.turn.get(label, -1) + 1
        return in_order[n] if n < len(in_order) else {}

    def calls_by_default(self, body):
        """Each tool once for each user turn: the first alone, the others together. Then the turn ends."""
        choice, tools = body.get("tool_choice") or {"type": "auto"}, body.get("tools") or []
        used = []
        for m in reversed(body["messages"]):
            blocks = content_blocks(m.get("content"))
            if m["role"] == "user" and not any(b["type"] == "tool_result" for b in blocks):
                break
            used += [b["name"] for b in blocks if b["type"] == "tool_use"]
        left = [t for t in tools if t["name"] not in used and not t.get("defer_loading")]
        if choice["type"] == "none" or not tools:
            return []
        if choice["type"] in ("any", "tool"):
            left = [t for t in tools if t["name"] == choice.get("name", tools[0]["name"])]
        if not used or choice.get("disable_parallel_tool_use"):
            left = left[:1]
        return [{"name": t["name"], "input": OWN_SCHEMA.get(t.get("type")) or example(t["input_schema"], t["input_schema"])} for t in left]

    def message(self, body, step, prompt, last):
        """(the answer, whether its last block is a tool call that was cut off)"""
        limit, stop, stopped_by = body["max_tokens"], step.get("stop"), None
        broken, half_call = stop in ("max_tokens", "schema_enforcement_failed"), False  # on request: cut in the middle

        def fit(size, extra):
            """(characters, tokens) that are sent of a piece of this many characters; fewer if the answer is cut off in it."""
            size = size // 2 if broken else size
            tokens = extra + math.ceil(size / 2.5)
            return (size, tokens) if spent + tokens <= limit else (max(0, int((limit - spent - extra) * 2.5)), limit - spent)
        scripted = "text" in step or "tools" in step
        calls = step.get("tools", []) if scripted else self.calls_by_default(body)
        offered = [t["name"] for t in body.get("tools") or []]
        for c in calls:
            if c["name"] not in offered:
                raise Refuse(500, f"mock: the script calls the tool {c['name']!r}, the request offers {offered}", {"x-should-retry": "false"})
        schema = ((body.get("output_config") or {}).get("format") or {}).get("schema")
        text = step["text"] if "text" in step else "" if calls else json.dumps(example(schema, schema)) if schema else "This is the answer of the mock."
        content, spent, thought = [], 0, 0
        forced = (body.get("tool_choice") or {}).get("type") in ("any", "tool")
        if limit and stop != "refusal" and not forced and (body.get("thinking") or {}).get("type") != "disabled":
            thought = spent = min(limit, step.get("thinking_tokens", self.thinking_tokens))
            seal = [body["model"], prompt, last, str(thought)]
            shown = "The mock thinks about it." if (body.get("thinking") or {}).get("display") == "summarized" else ""
            content.append({"type": "thinking", "thinking": shown, "signature": ".".join(["mock", *seal, digest([*seal, shown])])})
        if stop == "refusal" or limit == 0:
            text, calls = "", []
        for sequence in body.get("stop_sequences") or []:
            if sequence in text:
                text, calls, stop, stopped_by, broken = text[:text.index(sequence)], [], "stop_sequence", sequence, False
        if text:
            size, tokens = fit(len(text), 1)
            if size < len(text):
                text, calls, stop = text[:size], [], stop if broken else "max_tokens"
            spent += tokens
            if text:
                content.append({"type": "text", "text": text, "citations": None})
        for c in calls:
            block = {"type": "tool_use", "id": "toolu_01" + secrets.token_hex(11), "name": c["name"], "input": c.get("input", {})}
            size, tokens = fit(len(json.dumps(block["input"])), 20)
            half_call = size < len(json.dumps(block["input"]))
            if half_call:
                block["input"], stop = cut_input(block["input"], size), stop if broken else "max_tokens"
            if tokens:
                content.append(block)
            spent += tokens
            if half_call:
                half_call = tokens > 0
                break
        if limit == 0 or stop == "max_tokens":
            stop, spent = "max_tokens", limit
        stop = stop or ("tool_use" if content and content[-1]["type"] == "tool_use" else "end_turn")
        spent = max(spent, step.get("output_tokens", 0) if step.get("output_tokens", 0) <= limit else limit)
        usage = self.usage(body) | {
            "output_tokens": spent, "output_tokens_details": {"thinking_tokens": thought}, "server_tool_use": None,
            "service_tier": "standard", "inference_geo": body.get("inference_geo") or "global", "speed": "standard"}
        details = {"type": "refusal", "category": "cyber", "explanation": "mock: refusal on request"} if stop == "refusal" else None
        return {"id": "msg_01" + secrets.token_hex(11), "type": "message", "role": "assistant", "model": body["model"], "content": content,
                "stop_reason": stop, "stop_sequence": stopped_by, "stop_details": details, "usage": usage}, half_call

    def pieces(self, body):
        """The prompt in the order in which it is cached: (digest up to here, tokens, cache lifetime or None)."""
        out, so_far = [], digest(body["model"])
        parts = [("tool", t) for t in loaded(body.get("tools"))] + [("system", b) for b in content_blocks(body.get("system"))]
        parts += [(m["role"], b) for m in body["messages"] for b in content_blocks(m.get("content"))]
        for n, (role, b) in enumerate(parts):
            so_far = digest([so_far, role, bare(b)])
            mark = b.get("cache_control") or (body.get("cache_control") if n == len(parts) - 1 else None)
            out.append((so_far, estimate(b) + (286 if role == "tool" and n == 0 else 0), mark.get("ttl", "5m") if mark else None))
        return out

    def usage(self, body):
        """Input tokens, split as prompt caching would split them: prefixes of 512 tokens or more, 20 blocks of look-back."""
        pieces, sums, total = self.pieces(body), [], 0
        for _, tokens, _ in pieces:
            total += tokens
            sums.append(total)
        marks, read, written, clock = [n for n, p in enumerate(pieces) if p[2]], 0, {"5m": 0, "1h": 0}, time.time()
        with self.lock:
            for n in marks:
                for back in range(n, max(-1, n - 21), -1):
                    if self.cache.get(pieces[back][0], 0) > clock:
                        read = max(read, sums[back])
                        break
            done = read
            for n in marks:
                if sums[n] >= 512:
                    written[pieces[n][2]] += max(0, sums[n] - done)
                    done = max(done, sums[n])
                    self.cache[pieces[n][0]] = clock + (3600 if pieces[n][2] == "1h" else 300)
        return {"input_tokens": total - done, "cache_creation_input_tokens": done - read, "cache_read_input_tokens": read,
                "cache_creation": {"ephemeral_5m_input_tokens": written["5m"], "ephemeral_1h_input_tokens": written["1h"]}}

    @staticmethod
    def events(message, step, half_call):
        def event(kind, **data):
            return [f"event: {kind}\n".encode(), f"data: {json.dumps({'type': kind, **data})}\n".encode(), b"\n"]
        head = message | {"content": [], "stop_reason": None, "stop_details": None, "stop_sequence": None}
        head["usage"] = {k: v for k, v in message["usage"].items() if k != "output_tokens_details"} | {"output_tokens": 1}
        yield from event("message_start", message=head)
        yield from event("ping")
        time.sleep(step.get("slow", 0))
        for n, block in enumerate(message["content"]):
            kind = block["type"]
            empty = {"text": {"text": ""}, "thinking": {"thinking": "", "signature": ""}, "tool_use": {"input": {}}}[kind]
            yield from event("content_block_start", index=n, content_block=block | empty)
            text = {"text": block.get("text"), "thinking": block.get("thinking"), "tool_use": json.dumps(block.get("input"))}[kind]
            if half_call and n == len(message["content"]) - 1:  # the JSON of the call never ends
                text = text[:-1] if block["input"] else ""
            name, field = {"text": ("text_delta", "text"), "thinking": ("thinking_delta", "thinking"),
                           "tool_use": ("input_json_delta", "partial_json")}[kind]
            for part in [""] * (kind != "text") + [text[i:i + 12] for i in range(0, len(text), 12)]:
                yield from event("content_block_delta", index=n, delta={"type": name, field: part})
                if step.get("break"):
                    raise ConnectionError("mock: stream broken on request")
            if kind == "thinking":
                yield from event("content_block_delta", index=n, delta={"type": "signature_delta", "signature": block["signature"]})
            yield from event("content_block_stop", index=n)
            if step.get("stream_error"):
                status = step["stream_error"]
                yield from event("error", error={"type": ERROR_TYPES[status], "message": "mock: error in the stream on request"})
                return
        yield from event("message_delta", delta={k: message[k] for k in ("stop_reason", "stop_sequence", "stop_details")}, usage=message["usage"])
        yield from event("message_stop")


# ----------------------------------------------------------------------------------------------------- 6 live

class NotSent(Exception):
    """The connection failed before the request went out, so nothing can be billed."""


def lines_of(answer, connection):
    """Line by line as they arrive. Raises IncompleteRead if the answer breaks off (iterating over it would just end)."""
    rest = b""
    with contextlib.closing(connection):
        while data := answer.read1(65536):
            *lines, rest = (rest + data).split(b"\n")
            yield from (line + b"\n" for line in lines)
        if answer.length:
            raise http.client.IncompleteRead(b"", answer.length)
        if rest:
            yield rest


class Live:
    def __init__(self, keys, upstream):
        self.keys, self.url = keys, urllib.parse.urlsplit(upstream)

    def __call__(self, call):
        port = self.url.port
        c = http.client.HTTPSConnection(self.url.hostname, port, timeout=900, context=ssl.create_default_context()) \
            if self.url.scheme == "https" else http.client.HTTPConnection(self.url.hostname, port, timeout=900)
        try:
            c.connect()
        except OSError as e:
            c.close()
            raise NotSent(type(e).__name__)
        headers = {k: call.headers[k] for k in ("anthropic-version", "anthropic-beta", "content-type", "user-agent") if call.headers.get(k)}
        if len(betas := call.headers.get_all("anthropic-beta") or []) > 1:
            headers["anthropic-beta"] = ",".join(betas)
        headers |= {"x-api-key": self.keys[call.key], "accept-encoding": "identity"}
        path = "/v1/messages" + "/count_tokens" * call.counting + "?beta=true" * call.beta
        c.request("POST", path, call.raw, headers)
        r = c.getresponse()
        kept = {k.lower(): v for k, v in r.getheaders() if k.lower() in ("content-type", "request-id", "retry-after", "x-should-retry")
                or k.lower().startswith("anthropic-ratelimit-")}
        return r.status, kept, lines_of(r, c)


# --------------------------------------------------------------------------------------------------- 7 server

class Call:
    """What is known of one request while it runs."""
    def __init__(self, raw, body, headers, label, counting, beta):
        self.raw, self.body, self.headers, self.label, self.counting, self.beta = raw, body, headers, label, counting, beta
        self.model, self.id, self.key, self.reserved, self.start = body.get("model"), None, None, 0, time.time()


def unique(pairs):
    """Two fields with one name could make the API read another model or limit than the gate."""
    x = dict(pairs)
    need(len(x) == len(pairs), "The request body is not valid JSON: duplicate field")
    return x


class Gate(ThreadingHTTPServer):
    daemon_threads, request_queue_size = True, 256

    def __init__(self, port, ledger, upstream, keys=None, record=None):
        super().__init__(("127.0.0.1", port), Handler)
        self.ledger, self.upstream, self.keys, self.record = ledger, upstream, keys or {}, record
        self.thoughts = {}  # fingerprint of a sealed thinking block -> (key name, most tokens it can hold)

    def handle_error(self, request, client_address):  # the standard version prints a traceback
        print(f"apigate: {type(sys.exc_info()[1]).__name__} on a connection", file=sys.stderr)

    def clean(self, data):
        for key in self.keys.values():
            data = data.replace(key.encode(), b"[key removed by apigate]")
        return data


class Handler(BaseHTTPRequestHandler):
    protocol_version, server_version, sys_version, timeout = "HTTP/1.1", "apigate", "", 900

    def log_message(self, *_):
        pass

    def send_json(self, status, data, headers=None):
        data = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        for k, v in ({"content-type": "application/json"} | (headers or {}) | {"content-length": str(len(data))}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_refusal(self, e):
        name = "req_" + secrets.token_hex(12)
        self.send_json(e.status, {"type": "error", "error": {"type": ERROR_TYPES.get(e.status, "api_error"), "message": e.message},
                                  "request_id": name}, {"request-id": name} | e.headers)

    def check_sender(self):
        """Programs on this machine only: a web page that reaches the port has another Host or sends an Origin."""
        port = self.server.server_address[1]
        if self.headers.get("host") not in (f"127.0.0.1:{port}", f"localhost:{port}") or self.headers.get("origin") \
                or self.headers.get("sec-fetch-site"):
            self.close_connection = True
            raise Refuse(403, "apigate: requests from a browser or for another host are not answered")

    def do_GET(self):
        try:
            self.check_sender()
            path = self.path.partition("?")[0]
            models = [{"type": "model", "id": m, "display_name": m.replace("-", " ").title(), "created_at": "2026-01-01T00:00:00Z",
                       "max_input_tokens": CONTEXT, "max_tokens": MAX_OUTPUT} for m in PRICES]
            one = [m for m in models if path == f"/v1/models/{m['id']}"]
            if path != "/v1/models" and not one:
                raise Refuse(404, "apigate: only /v1/models, /v1/messages and /v1/messages/count_tokens are offered")
            self.send_json(200, one[0] if one else {"data": models, "has_more": False, "first_id": models[0]["id"], "last_id": models[-1]["id"]})
        except Refuse as e:
            self.send_refusal(e)

    def do_POST(self):
        server, ledger, call, label = self.server, self.server.ledger, None, "none"
        try:
            self.check_sender()
            raw = self.read_body()
            path, _, query = self.path.partition("?")
            if path not in ("/v1/messages", "/v1/messages/count_tokens"):
                raise Refuse(404, "apigate: only /v1/messages and /v1/messages/count_tokens are offered; batches and files are not, "
                                  "because their cost is not known when the call returns")
            label = self.headers.get("x-run-label") or "none"
            if not re.fullmatch(r"[\w.-]{1,64}", label, re.ASCII):
                label = "none"
                raise Refuse(400, "apigate: x-run-label may hold 1 to 64 letters, digits, dots, dashes and underscores")
            try:
                body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
            except (ValueError, RecursionError):
                raise Refuse(400, "The request body is not valid JSON")
            need(isinstance(body, dict), "The request body is not a JSON object")
            call = Call(raw, body, self.headers, label, path.endswith("count_tokens"), query == "beta=true")
            call.reserved, tied_to = worst_case(raw, body, server.thoughts, call.counting)
            call.id, call.key = ledger.reserve(label, call.model, call.reserved, tied_to)
            self.record(call, "request.json", raw)
        except Refuse as e:
            if e.status != 403:
                ledger.refused(label, call and call.model, e.status, "refused by the gate")
            return self.send_refusal(e)
        except Exception as e:  # for example a full disk: then nothing is sent
            print(f"apigate: {type(e).__name__} before the call was sent", file=sys.stderr)
            if call and call.id:
                ledger.settle(call.id, 0, {}, status=500, seconds=0, note="not sent")
            return self.send_refusal(Refuse(500, "apigate: internal error, the call was not sent", {"x-should-retry": "false"}))
        self.relay(call)

    def read_body(self):
        length = self.headers.get("content-length") or ""
        if not length.isdigit() or self.headers.get("content-encoding") or int(length) > 128 * 2**20:
            self.close_connection = True
            raise Refuse(413 if length.isdigit() and int(length) > 128 * 2**20 else 400,
                         "apigate: send a plain body with a content-length, at most 128 MB")
        return self.rfile.read(int(length))

    def record(self, call, name, data):
        if self.server.record:
            with open(self.server.record / f"{call.id}-{name}", "ab", opener=private) as f:
                f.write(self.server.clean(data))

    def relay(self, call):
        """Sends the call on, passes the answer back, and books the cost before the client sees the end of the answer."""
        server, meter, status, settled, self.answering = self.server, Meter(), 0, False, False

        def settle(nano=None, note=None):
            nonlocal settled
            if settled:
                return
            settled = True
            real, tokens, remark = meter.bill(call, status)
            for sealed in meter.seals:
                server.thoughts[fingerprint(sealed)] = (call.key, tokens["output"] or MAX_OUTPUT)
            server.ledger.settle(call.id, real if nano is None else nano, tokens, status=status,
                                 seconds=round(time.time() - call.start, 2), note=note or remark)
        try:
            try:
                status, headers, lines = server.upstream(call)
                headers = {k: server.clean(v.encode("latin-1", "replace")).decode("latin-1") for k, v in headers.items()}
            except Refuse as e:  # from the mock, in the place of an answer of the API
                status = e.status
                settle(0 if status < 500 or status == 529 else None, "error answer")
                return self.send_refusal(e)
            except NotSent as e:
                status = 502
                settle(0, f"no connection: {e}")
                return self.send_refusal(Refuse(502, "apigate: no connection to the API"))
            if "event-stream" not in headers.get("content-type", ""):
                data = server.clean(b"".join(lines))
                meter.read(data)
                settle()
                self.record(call, "response.json", data)
                with contextlib.suppress(OSError):
                    self.send_json(status, data, headers)
                return
            self.stream(call, status, headers, lines, meter, settle)
        except (OSError, http.client.HTTPException) as e:  # the API side broke before or during the answer
            settle()
            self.close_connection = True
            if not self.answering:
                with contextlib.suppress(OSError):
                    self.send_refusal(Refuse(502, f"apigate: the connection to the API broke ({type(e).__name__})"))
        except Exception as e:  # a fault of the gate itself
            print(f"apigate: {type(e).__name__} during a call", file=sys.stderr)
            self.close_connection = True
            settle()
            if not self.answering:
                self.send_refusal(Refuse(500, f"apigate: internal error ({type(e).__name__})", {"x-should-retry": "false"}))
        finally:
            settle()

    def stream(self, call, status, headers, lines, meter, settle):
        """If the client leaves, the answer is still read to its end, because the real usage comes last."""
        client = True

        def send(data):
            nonlocal client
            try:
                if client:
                    self.wfile.write(data)
            except OSError:
                client, self.close_connection = False, True
        self.send_response(status)
        for k, v in (headers | {"transfer-encoding": "chunked", "cache-control": "no-cache"}).items():
            self.send_header(k, v)
        self.answering = True
        with contextlib.suppress(OSError):
            self.end_headers()
        for line in lines:  # raises if the API side breaks off; then the client's connection breaks off too
            line = self.server.clean(line)
            if line.startswith(b"data:") and meter.read(line[5:]) == "message_stop":
                settle()
            self.record(call, "response.sse", line)
            send(b"%x\r\n%s\r\n" % (len(line), line))
        settle()
        send(b"0\r\n\r\n")


# ---------------------------------------------------------------------------------------------------- 8 start

def name_and_usd(text):
    name, _, amount = text.rpartition(":")
    try:
        amount = float(amount)
    except ValueError:
        amount = -1
    if not name or not 0 <= amount < 1e6:
        raise argparse.ArgumentTypeError("expected NAME:USD")
    return name, amount


def read_keys(files):
    """{file name: key}. Errors never show what is in the file."""
    keys = {}
    for path, _ in files:
        path = pathlib.Path(path).expanduser()
        try:
            key = path.read_text().strip()
        except (OSError, UnicodeDecodeError) as e:
            sys.exit(f"apigate: cannot read the key file {path}: {type(e).__name__}")
        if not re.fullmatch(r"[\x21-\x7e]{8,}", key):
            sys.exit(f"apigate: {path} must hold the key and nothing else")
        if path.name in keys:
            sys.exit(f"apigate: two key files are named {path.name}; the ledger needs different names")
        if key in keys.values():
            sys.exit(f"apigate: {path} holds the same key as another key file; one key can only have one limit")
        if path.stat().st_mode & 0o077:
            print(f"apigate: warning: other users can read {path}; use chmod 600", file=sys.stderr)
        keys[path.name] = key
    return keys


def main():
    default = pathlib.Path("~/.local/state/apigate/ledger.jsonl").expanduser()
    if sys.argv[1:2] == ["status"]:
        p = argparse.ArgumentParser(prog="gate.py status")
        p.add_argument("--ledger", default=default)
        return Ledger(p.parse_args(sys.argv[2:]).ledger, "").report()
    p = argparse.ArgumentParser(description="Local gateway to the Claude API with a hard limit. Also: gate.py status")
    p.add_argument("--mode", choices=("mock", "live"), required=True)
    p.add_argument("--port", type=int, required=True, help="0 takes any free port and prints it")
    p.add_argument("--limit-usd", type=float, required=True, help="for the whole ledger in this mode")
    p.add_argument("--key-file", type=name_and_usd, action="append", default=[], metavar="PATH:USD", help="may be repeated; used in this order")
    p.add_argument("--label-limit", type=name_and_usd, action="append", default=[], metavar="LABEL:USD", help="may be repeated")
    p.add_argument("--each-label-usd", type=float, help="limit of every label that has no --label-limit")
    p.add_argument("--ledger", default=default, help=f"default {default}")
    p.add_argument("--record", type=pathlib.Path, metavar="DIR", help="store request and answer bodies here")
    p.add_argument("--script", type=pathlib.Path, help="mock: JSON file with the answers")
    p.add_argument("--mock-thinking-tokens", type=int, default=100, help="mock: thinking tokens of each answer")
    p.add_argument("--upstream", default="https://api.anthropic.com", help="for tests: http://127.0.0.1:PORT")
    a = p.parse_args()
    for option, amount in (("--limit-usd", a.limit_usd), ("--each-label-usd", a.each_label_usd or 0)):
        if not 0 <= amount < 1e6:  # not a number fails here too
            p.error(f"{option} must be 0 or more")
    if a.mode == "live":
        if not a.key_file:
            p.error("live mode needs --key-file")
        if a.upstream != "https://api.anthropic.com" and not re.fullmatch(r"http://127\.0\.0\.1:\d+", a.upstream):
            p.error("--upstream may only be the Claude API or http://127.0.0.1:PORT")
        keys = read_keys(a.key_file)
        key_limits, upstream = dict(zip(keys, (limit for _, limit in a.key_file))), Live(keys, a.upstream)
    else:
        keys, key_limits = {}, {"mock": a.limit_usd}
        upstream = Mock(json.loads(a.script.read_text()) if a.script else None, a.mock_thinking_tokens)
    if a.record:
        a.record.mkdir(parents=True, exist_ok=True, mode=0o700)
    limits = {"gate": a.limit_usd, "keys": key_limits, "labels": dict(a.label_limit), "each_label": a.each_label_usd}
    try:
        gate = Gate(a.port, None, upstream, keys, a.record)
    except OSError as e:
        sys.exit(f"apigate: cannot listen on 127.0.0.1:{a.port}: {e.strerror}. Take another port, or 0 for any free one.")
    gate.ledger = Ledger(a.ledger, a.mode, limits, {fingerprint(key)[:12]: name for name, key in keys.items()})
    print(f"apigate: {a.mode} on http://127.0.0.1:{gate.server_address[1]}, limit USD {a.limit_usd:g}, ledger {a.ledger}", flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        gate.serve_forever()


if __name__ == "__main__":
    main()
