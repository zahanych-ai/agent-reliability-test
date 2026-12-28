"""Calls to Claude: one request shape, retries, cost."""

import asyncio
import json
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import anthropic
import httpx2
from anthropic.types import Message

from .settings import Settings

# USD per million tokens: input, cache write (5 minutes), cache read, output.
# https://platform.claude.com/docs/en/about-claude/pricing, read 2026-12-25.
PRICES = {
    "claude-opus-5-6": (4.00, 5.00, 0.20, 20.00),
    "claude-sonnet-5-6": (2.00, 2.50, 0.10, 10.00),
    "claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50),
}
US_ONLY = 1.1  # every price is this many times higher if the account has its requests worked on in the US only
LONG_PROMPT = {"claude-haiku-5-5": (100_000, 5)}  # above this many input tokens every price is this many times higher
BETA = "interleaved-thinking-2025-05-14"  # as the benchmark's client sends it; the current models think between calls anyway
BUSY = {"rate_limit_error", "overloaded_error", "api_error", "timeout_error"}


def price(model: str, counts: tuple[int, int, int, int]) -> float:
    """USD for these numbers of tokens, in the order of PRICES."""
    threshold, factor = LONG_PROMPT.get(model, (float("inf"), 1))
    factor = factor if sum(counts[:3]) > threshold else 1
    return sum(n * each for n, each in zip(counts, PRICES[model])) * factor / 1e6


def highest_price(request: dict[str, Any]) -> float:
    """The most that a call can cost whose answer never came: a token for each byte, and the longest answer."""
    size = len(json.dumps(request, ensure_ascii=False).encode()) + 5_000  # the API adds instructions of its own
    return price(request["model"], (0, size, 0, request["max_tokens"])) * US_ONLY


class Stop(Exception):
    """Ends the work on one task. `status` says why."""

    def __init__(self, status: str, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


class OutOfMoney(Exception):
    """The gateway or the account refuses to pay (402). Ends the whole programme, the open runs stay open."""


@dataclass
class Usage:
    calls: int = 0
    input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0
    usd: float = 0.0

    def add(self, model: str, u: Any) -> float:
        counts = (u.input_tokens, u.cache_creation_input_tokens or 0, u.cache_read_input_tokens or 0, u.output_tokens)
        usd = price(model, counts)
        self.calls += 1
        self.input, self.cache_write, self.cache_read, self.output = (
            a + b for a, b in zip((self.input, self.cache_write, self.cache_read, self.output), counts))
        self.usd += usd
        return usd


@dataclass
class Claude:
    settings: Settings
    label: str  # account of this run in the gateway
    note: Callable[..., None]  # writes one event to the trace
    key: str = "placeholder"  # the gateway holds the real key
    agent: Usage = field(default_factory=Usage)
    control: Usage = field(default_factory=Usage)
    usd_failed: float = 0.0  # highest possible cost of calls that failed after they were sent: nobody says what they cost

    def __post_init__(self):
        for model in {self.settings.model, self.settings.check_model or self.settings.model}:
            if model not in PRICES:
                raise SystemExit(f"No price is known for the model {model!r}, so no cost limit can be kept. Known: {', '.join(PRICES)}")
        local = urlsplit(self.settings.base_url).hostname in ("127.0.0.1", "localhost")
        if self.key == "placeholder" and not local:
            raise SystemExit("ANTHROPIC_API_KEY is not set and the address is not a gateway on this machine.")
        self.client = anthropic.AsyncAnthropic(
            api_key=self.key, base_url=self.settings.base_url, max_retries=0, timeout=self.settings.timeout,
            default_headers={"x-run-label": self.label, "anthropic-beta": BETA})

    @property
    def usd(self) -> float:
        return self.agent.usd + self.control.usd + self.usd_failed

    async def ask(self, *, messages: list[dict], system: str, tools: list[dict] | None = None,
                  schema: dict | None = None, control: bool = False, again: bool = True) -> Message:
        """One answer. Raises Stop if there is none to be had. Without `again`, an answer that does not fit the schema is given back."""
        s = self.settings
        model = s.check_model or s.model if control else s.model
        request = build_request(
            model=model, effort=s.check_effort if control else s.effort, max_tokens=s.check_max_tokens if control else s.max_tokens,
            messages=messages, system=system, tools=tools, schema=schema)
        for attempt in range(1, s.tries + 1):
            if self.usd >= s.max_usd:
                if self.usd - self.usd_failed < s.max_usd:  # not the fault of the agent, so the run can be repeated
                    raise Stop("api_error", f"Calls that failed may have cost USD {self.usd_failed:.2f}. "
                                            f"With them the cost limit of USD {s.max_usd:.2f} for one task is reached.")
                raise Stop("cost_limit", f"The cost limit of USD {s.max_usd:.2f} for one task is reached.")
            try:
                async with self.client.messages.stream(**request) as stream:
                    answer = await stream.get_final_message()
            except (anthropic.APIError, httpx2.TransportError) as error:
                usd = highest_price(request) if may_cost(error) else 0.0
                self.usd_failed += usd
                await self._wait_or_stop(error, attempt, usd)
                continue
            usd = (self.control if control else self.agent).add(model, answer.usage)
            self.note("answer", by="control" if control else "agent", model=model, stop=answer.stop_reason, usd=round(usd, 6),
                      tokens={"input": answer.usage.input_tokens, "cache_write": answer.usage.cache_creation_input_tokens or 0,
                              "cache_read": answer.usage.cache_read_input_tokens or 0, "output": answer.usage.output_tokens})
            if answer.stop_reason != "schema_enforcement_failed" or not again:
                return answer  # otherwise the text does not fit the schema; the documentation says to ask again
        raise Stop("api_error", f"No usable answer after {s.tries} tries.")

    async def _wait_or_stop(self, error: Exception, attempt: int, usd: float) -> None:
        """Waits before the next try if the fault can pass; ends the run if it cannot."""
        status = getattr(error, "status_code", None)
        kind = error_type(error)
        text = f"{status or type(error).__name__} {kind}: {str(error)[:300]}"
        if usd:
            self.note("failed", reason=text, usd=round(usd, 6))
        if status == 402 and "run label" in str(error):  # the gateway's own limit for one run
            raise Stop("cost_limit", text)
        if status == 402 or kind == "billing_error":
            raise OutOfMoney(text)
        if kind == "invalid_request_error" and "prompt is too long" in str(error):
            raise Stop("context_full", text)
        passes = not isinstance(error, anthropic.APIStatusError) or status == 429 or status >= 500 or kind in BUSY
        if not passes:
            raise Stop("api_error", text)
        if attempt == self.settings.tries:
            raise Stop("api_error", f"Gave up after {attempt} tries. Last: {text}")
        pause = min(self.settings.longest_wait, retry_after(error) or 2.0 ** (attempt - 1)) * random.uniform(1, 1.25)
        self.note("retry", attempt=attempt, reason=text, seconds=round(pause, 1))
        await asyncio.sleep(pause)


def build_request(*, model: str, effort: str, max_tokens: int, messages: list[dict], system: str,
                  tools: list[dict] | None, schema: dict | None) -> dict[str, Any]:
    """The request as the benchmark's own client builds it: adaptive thinking, and cache marks on the last tool, the
    system text and the last message, so that every step pays the full price only for what is new."""
    mark = {"cache_control": {"type": "ephemeral"}}
    *earlier, last = messages
    content = [{"type": "text", "text": last["content"]}] if isinstance(last["content"], str) else last["content"]
    request = {
        "model": model,
        "max_tokens": max_tokens,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": effort},
        "system": [{"type": "text", "text": system, **mark}],
        "messages": [*earlier, {**last, "content": [*content[:-1], {**content[-1], **mark}]}],
    }
    if schema:
        request["output_config"]["format"] = {"type": "json_schema", "schema": schema}
    if tools:
        request["tools"] = [*tools[:-1], {**tools[-1], **mark}]
    return request


def replay(answer: Message) -> list[dict[str, Any]]:
    """The answer as it goes back into the conversation: unchanged, thinking blocks included."""
    fields = {"thinking": ("thinking", "signature"), "redacted_thinking": ("data",), "text": ("text",), "tool_use": ("id", "name", "input")}
    return [{"type": block.type, **{name: getattr(block, name) for name in fields[block.type]}} for block in answer.content]


def text_of(answer: Message) -> str:
    return "".join(block.text for block in answer.content if block.type == "text")


def may_cost(error: Exception) -> bool:
    """Whether a failed call can be on the bill: an error 5xx other than "overloaded", or an answer that broke off."""
    status = getattr(error, "status_code", None)
    if status is None:
        return not isinstance(error.__cause__ or error, (httpx2.ConnectError, httpx2.ConnectTimeout))  # those were never sent
    return status == 200 or (status >= 500 and status != 529)


def error_type(error: Exception) -> str:
    body = getattr(error, "body", None)
    inner = body.get("error") if isinstance(body, dict) else None
    return (inner if isinstance(inner, dict) else body if isinstance(body, dict) else {}).get("type") or ""


def retry_after(error: Exception) -> float | None:
    headers = getattr(getattr(error, "response", None), "headers", {})
    try:
        return float(headers.get("retry-after", ""))
    except ValueError:
        return None
