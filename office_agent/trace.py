"""What happened in a run, for people: one JSON line for each event, and a web page made from it."""

import html
import json
import time
from pathlib import Path
from typing import Any

STYLE = """
body{font:15px/1.5 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;color:#1d2433;background:#fff}
h1{font-size:1.4rem;margin:0 0 .3rem}.facts{color:#566;margin:0 0 1.5rem}
section{border-left:4px solid #cbd3df;padding:.2rem 0 .2rem 1rem;margin:0 0 .9rem}
section b{font-weight:600}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;background:#f5f7fa;padding:.6rem;margin:.4rem 0;max-height:22rem;overflow:auto}
.change{border-color:#2f6fed}.sent_back{border-color:#d98a00}.held{border-color:#c62f2f}.control{border-color:#7a5bc7}.end{border-color:#1d2433}
summary{cursor:pointer;color:#445}ul{margin:.3rem 0;padding-left:1.2rem}
"""


class Trace:
    def __init__(self, file: Path):
        self.file, self.start = file, time.monotonic()
        file.parent.mkdir(parents=True, exist_ok=True)
        self.out = file.open("w", encoding="utf-8")

    def __call__(self, event: str, **facts: Any) -> None:
        line = {"event": event, "second": round(time.monotonic() - self.start, 2), **facts}
        self.out.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
        self.out.flush()

    def close(self) -> None:
        self.out.close()
        write_page(self.file)


def read(file: Path) -> list[dict[str, Any]]:
    """The events of a run. A last line that was cut off when the programme died is left out."""
    events = []
    for line in file.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            break
    return events


def spent(events: list[dict[str, Any]]) -> float:
    """What the answers cost, and the most that failed calls can have cost."""
    return sum(e.get("usd", 0) for e in events)


def write_page(file: Path) -> Path:
    events = read(file)
    page = file.with_suffix(".html")
    head = next((e for e in events if e["event"] == "start"), {})
    end = next((e for e in reversed(events) if e["event"] == "end"), {})
    usd = spent(events)
    facts = [head.get("arm", ""), head.get("model", ""), head.get("effort", ""), head.get("check_model") and f"with {head['check_model']}", f"{end.get('steps', '?')} steps", f"USD {usd:.4f}", f"ended: {end.get('status', 'cut off')}"]
    page.write_text(
        f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'><title>{esc(head.get('task', 'Run'))}</title>"
        f"<style>{STYLE}</style><h1>{esc(head.get('task', 'Run'))}</h1><p class=facts>{esc(' · '.join(filter(None, facts)))}</p>"
        + "\n".join(filter(None, map(section, events))) + "</html>\n", encoding="utf-8")
    return page


def esc(x: Any) -> str:
    return html.escape(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, indent=1, default=str))


def fold(title: str, x: Any) -> str:
    return f"<details><summary>{esc(title)}</summary><pre>{esc(x)}</pre></details>"


def section(e: dict[str, Any]) -> str:
    """One event as a piece of the page. Token counts and other small print stay in the JSON file."""
    kind = e["event"]
    if kind == "start":
        return f"<section><b>The task</b><pre>{esc(e['text'])}</pre></section>"
    if kind == "says":
        return f"<section><b>Step {e['step']}</b><pre>{esc(e['text'])}</pre></section>"
    if kind == "call":
        what = {"read": "looks up", "change": "changes something"}[e["kind"]]
        return (f"<section class={esc(e['kind'])}><b>Step {e['step']}: {what}</b> {esc(e['title'])}"
                f"{fold('what was sent', e['input'])}{fold('failed' if e['failed'] else 'answer', e['answer'])}</section>")
    if kind == "decision":
        what = {"read first": "something has to be read first", "made": "the work order", "none": "no usable answer"}[e["decision"]]
        return f"<section class=control><b>Step {e['step']}: the decision:</b> {what}<pre>{esc(e['text'])}</pre></section>"
    if kind == "compare":
        return f"<section class=control><b>Step {e['step']}:</b> the work order goes back once, to be compared with what was done</section>"
    if kind in ("sent_back", "held", "remark", "waits"):
        title = {"waits": "waits for the decision", "sent_back": "sent back", "held": "HELD for a person", "remark": "made, but the check remarked"}[kind]
        return f"<section class={kind}><b>Step {e['step']}: {title}</b> {esc(e['title'])}<pre>{esc(e['reason'])}</pre>{fold('what it wanted to send', e['input'])}</section>"
    if kind == "final_check":
        rows = "".join(f"<li>{'open' if f['written'] else 'no source, dropped'}: {esc(f['reason'])} <q>{esc(f['quote'])}</q></li>" for f in e["findings"]) or "<li>nothing is open</li>"
        return f"<section class=control><b>Check of the result</b><ul>{rows}</ul></section>"
    if kind == "failed":
        return f"<section><b>An answer never came</b>, counted as USD {e['usd']:.4f}, the most it can cost: {esc(e['reason'])}</section>"
    if kind == "retry":
        return f"<section><b>The API did not answer</b>, new try after {e['seconds']} s: {esc(e['reason'])}</section>"
    if kind == "end":
        return f"<section class=end><b>End: {esc(e['status'])}</b> {esc(e.get('reason', ''))}<pre>{esc(e.get('answer', ''))}</pre></section>"
    return ""
