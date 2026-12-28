# apigate

One local door to the Claude API. Programs talk to the gate, the gate holds the key, and no run can spend more than its limit. The mock mode answers like the API and costs nothing. Python 3 standard library, one file.

## Start

    python3 gate.py --mode mock --port 18790 --limit-usd 5
    python3 gate.py --mode live --port 18790 --limit-usd 20 --key-file ~/keys/main:200 --key-file ~/keys/second:35
    python3 gate.py status

In the client: `ANTHROPIC_BASE_URL=http://127.0.0.1:18790`, any placeholder as the key, and the header `x-run-label: my-run` to give a run its own account. If the port is taken the gate stops; `--port 0` takes a free one and prints it.

| Option | Meaning |
|---|---|
| `--limit-usd X` | limit for everything in the ledger in this mode; mock and live are counted apart |
| `--key-file PATH:USD` | file with one key and its limit; the next key is used when the first is used up |
| `--label-limit LABEL:USD`, `--each-label-usd X` | limit of one run label, or of every label without its own |
| `--ledger FILE` | default `~/.local/state/apigate/ledger.jsonl`. A new ledger starts at zero, so keep one for live work |
| `--record DIR` | stores request and answer bodies, without headers |
| `--script FILE`, `--mock-thinking-tokens N` | mock answers from a file; size of the mock's thinking (default 100) |

## How the limit works

Before a call the gate reserves the most that it can cost: one input token for each byte (an image 4,784, a PDF the full window of 1,000,000), at the cache-write price if caching is used, plus `max_tokens` of output, plus 10 % unless `inference_geo` is `"global"`. If spent + reserved + this call is over a limit, the answer is 402 `billing_error` and nothing is sent. Afterwards the real usage is booked. So a high `max_tokens` can be refused although the call would have been cheap.

- Broken stream: input as reported, output booked at `max_tokens`, even if that is above the reserve. No usage numbers, a 500 or 504, or a gate that was killed: the full reserve is booked. 4xx and 529: nothing. The documentation does not say whether 5xx is billed.
- Client gone: the answer is still read to its end and booked.
- Several gates may share one ledger if they run on the same machine with the same limits. A gate with other limits does not start while one is running.
- One key has one limit. The same key in two files, or in a file with a new name, is refused. For this the ledger keeps the first 12 characters of the SHA-256 of each key, never the key.
- The files next to the ledger (`.open`, `.lock`, `.live`, `.mock`) belong to it. `.open` holds the reservations and the names of the keys: do not delete it.
- Refused, because the price is not known beforehand: other models, server tools (web search, code execution), MCP, batches, files, images and documents by address, fast mode, fallbacks, compaction.
- Thinking blocks work only with the key that made them, so such a conversation does not move to the next key. After a restart the gate no longer knows their size and reserves 128,000 tokens for each.

Prices are a table at the top of `gate.py`, with source and date. Check them before live work.

## Mock

Default rule: the first answer calls the first tool, the next one all others, then the turn ends. Arguments fit the schema. With `output_config.format` the text is JSON that fits. Requests are checked like the real API does, thinking blocks against changed history included. Token counts are estimates.

Header `x-mock`: `429` (any error), `slow=3`, `max_tokens`, `refusal`, `schema_enforcement_failed`, `break`, `stream_error=529`; combine with commas. `max_tokens` and `schema_enforcement_failed` break the answer off in the middle, also inside a tool call: run tools only when `stop_reason` is `tool_use`.

Script file: answers in order for each label (`*` for all others); steps with `when` answer whenever the last message holds that text. After the last step the default rule applies.

    {"my-run": [{"tools": [{"name": "search", "input": {"q": "x"}}]}, {"error": 529}, {"text": "Done."},
                {"when": "weather", "text": "Sunny.", "output_tokens": 400}]}

## Tests

In this folder, about 30 seconds: `python3 -m unittest test_gate`

If the gate does not start because its port is taken, do not point a client at that port: another program answers there. Take another port, or `--port 0`.

## Licence

MIT, see `../LICENSE`.
