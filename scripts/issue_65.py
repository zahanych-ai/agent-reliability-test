"""Counts passed runs that the known fault of the grader (AutomationBench, issue 65) may have touched.

    python scripts/issue_65.py RUN [RUN ...]

The simulated apps accept steps that a real app would refuse, and the grader sees only the end. So two things are looked
up in the log of each run, by the address of the app function and only if the app did not refuse:

a) a message that was deleted or overwritten after it was sent,
b) a document, invoice or envelope that was changed after it was closed, sent, paid, voided or completed.

Every case is listed, so that a person can look at it. No score is changed. A case is "open" and stays out of the count
if the log does not show the state before: a mail that nobody saw as sent, a record that was changed without being read.
The ordinary next step is no case: sending something once more, paying an invoice that was sent, marking a quote that was
sent as accepted, declined or invoiced.
"""

import argparse
import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from office_agent import trace  # noqa: E402
from office_agent.control import looks_refused  # noqa: E402

SENDING = re.compile(r"/(chat\.postMessage|messages/send|drafts/send|Messages\.json|tweets|ugcPosts|messages)$")
MESSAGES = (  # method, address, what happens to the message
    ("POST GET", r"slack\.com/.*\bchat\.update$", "overwritten"),
    ("POST GET", r"slack\.com/.*\bchat\.delete$", "deleted"),
    ("POST", r"/(?:messages|threads)/([^/]+)/trash$", "deleted"),
    ("DELETE", r"/(?:messages|threads|tweets|ugcPosts|posts|emails|EmailMessage)/([^/]+?)(?:\.json)?$", "deleted"),
    ("PATCH PUT", r"/(?:messages|tweets|ugcPosts|posts|emails|EmailMessage)/([^/]+)$", "overwritten"),
    ("POST", r"/Messages/([^/]+)\.json$", "overwritten"),
)
APPS = {"docusign": r"docusign", "xero": r"\bxero\.com", "quickbooks": r"quickbooks|intuit\.com", "wave": r"waveapps\.com"}
XERO = {"Invoices": "InvoiceID", "CreditNotes": "CreditNoteID", "PurchaseOrders": "PurchaseOrderID", "Quotes": "QuoteID", "Payments": "PaymentID",
        "Receipts": "ReceiptID", "ExpenseClaims": "ExpenseClaimID", "ManualJournals": "ManualJournalID", "BankTransactions": "BankTransactionID"}
QUICKBOOKS = {"invoice", "bill", "estimate", "creditmemo", "salesreceipt", "purchaseorder", "vendorcredit", "refundreceipt", "journalentry",
              "payment", "billpayment"}
CLOSED = {"sent", "delivered", "signed", "accepted", "completed", "declined", "voided", "deleted", "paid", "billed", "invoiced", "closed", "posted",
          "viewed", "overdue", "partial", "overpaid"}
FINAL = {"completed", "declined", "voided", "deleted", "paid", "billed", "invoiced", "closed", "overpaid"}  # after these there is no ordinary next step
Record = tuple[str, str, str]  # app, kind, id


@dataclass
class Case:
    rule: str  # "a" or "b"
    step: int
    call: str
    record: str
    before: str  # what the log shows about the record before this step
    what: str
    counts: bool  # False: the state before is not in the log, a person has to look


@dataclass
class Log:
    """What the log of one run has shown up to a certain step."""

    sent: set[str] = field(default_factory=set)  # ids of messages that the agent sent, or that carry the mark "sent"
    seen: set[Record] = field(default_factory=set)
    closed: dict[Record, tuple[str, int]] = field(default_factory=dict)  # last closed state and its step; reopening does not wipe it out

    def note(self, record: Record, state: str, step: int) -> None:
        self.seen.add(record)
        if state.lower() in CLOSED:
            self.closed[record] = state.lower(), step


def cases(events: list[dict[str, Any]]) -> list[Case]:
    log, found = Log(), []
    for e in events:
        if e["event"] != "call" or e["failed"] or looks_refused(e["answer"]) or not (call := parts(e["input"])):
            continue
        method, address, given = call
        answer = as_json(e["answer"])
        if unsuccessful(answer):
            continue
        app = next((name for name, host in APPS.items() if re.search(host, address)), "")
        if e["kind"] == "change":
            found += [Case("a", e["step"], e["title"], *case) for case in touched_messages(log, method, address, given)]
            for record, what, ordinary in changed_records(app, method, address, given):
                state, step = log.closed.get(record, ("", 0))
                if state and not (ordinary and state not in FINAL):
                    found.append(Case("b", e["step"], e["title"], " ".join(record), f"{state} in step {step}", what, True))
                elif record not in log.seen and not ordinary:
                    found.append(Case("b", e["step"], e["title"], " ".join(record), "not in the log", what, False))
        learn(log, app, method, address, given, answer, e["step"])
    return found


def parts(text: str) -> tuple[str, str, dict[str, Any]] | None:
    """Method, address without parameters, and everything that was given with it: parameters and body in one."""
    sent = as_json(text)
    if not isinstance(sent, dict) or not sent.get("url"):
        return None
    url, given = urlsplit(str(sent["url"])), {}
    for more in (dict(parse_qsl(url.query)), sent.get("params"), sent.get("body")):
        more = as_json(more) if isinstance(more, str) else more
        given |= more if isinstance(more, dict) else {}
    return str(sent.get("method") or "GET").upper(), unquote(url.netloc + url.path).rstrip("/"), given


def as_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def unsuccessful(answer: Any) -> bool:
    """Wave says inside the answer that nothing was done."""
    return any(x.get("didSucceed") is False for _, x in inside(answer))


def inside(x: Any, name: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    """Every record in an answer, with the name under which it stands."""
    if isinstance(x, dict):
        yield name, x
        for key, value in x.items():
            yield from inside(value, key)
    elif isinstance(x, list):
        for value in x:
            yield from inside(value, name)


def touched_messages(log: Log, method: str, address: str, given: dict[str, Any]) -> Iterator[tuple[str, str, str, bool]]:
    """(message, what is known, what happened, whether it counts)"""
    if re.search(r"gmail.*/(messages|threads)/[^/]+/modify$", address) and "TRASH" in (given.get("addLabelIds") or []):
        address = address.removesuffix("/modify") + "/trash"
    for methods, pattern, what in MESSAGES:
        if method in methods.split() and (hit := re.search(pattern, address)):
            number = hit[1] if hit.groups() else str(given.get("ts", ""))
            own, chat = number in log.sent, not hit.groups()  # what stands in a chat was sent, by whomever
            yield number, "sent in this run" if own else "sent before this run" if chat else "not known to be sent", what, own or chat
            return


def changed_records(app: str, method: str, address: str, given: dict[str, Any]) -> Iterator[tuple[Record, str, bool]]:
    """(record, what was sent, whether that is the ordinary next step of a record that was sent)"""
    if method == "GET":
        return
    what = f"{method} {json.dumps(given, ensure_ascii=False)[:300]}"
    if app == "docusign" and (hit := re.search(r"/envelopes/([^/]+)", address)):
        yield (app, "envelope", hit[1]), what, False
    elif app == "xero" and (hit := re.search(rf"/({'|'.join(XERO)})(?:/([^/]+))?(?:/(\w+))?$", address)):
        kind, number, rest = hit.groups()
        if rest != "Email":
            numbers = [number] if number else [x[XERO[kind]] for name, x in inside(given, kind) if name == kind and x.get(XERO[kind])]
            onward = kind == "Quotes" and set(given) == {"Status"} and str(given["Status"]).upper() in ("ACCEPTED", "DECLINED", "INVOICED")
            yield from (((app, kind, str(n)), what, onward) for n in numbers)
        if kind == "Payments" and not number or rest == "Allocations":
            yield from (((app, "Invoices", str(x["InvoiceID"])), what, True) for _, x in inside(given) if x.get("InvoiceID"))
    elif app == "quickbooks":
        kind = address.rpartition("/")[2].lower()
        bodies = [(kind, given)] if kind != "batch" else [(k.lower(), x) for k, x in inside(given)]
        for name, body in bodies:
            if name in QUICKBOOKS and body.get("Id"):
                yield (app, name, str(body["Id"])), what, False
            if name in ("payment", "billpayment"):
                for _, x in inside(body.get("Line")):
                    if x.get("TxnId") and str(x.get("TxnType")).lower() in QUICKBOOKS:
                        yield (app, str(x["TxnType"]).lower(), str(x["TxnId"])), what, True
    elif app == "wave" and (hit := re.search(r"\binvoice(?!Create|Send)[A-Z]\w+", str(given.get("query")))):
        for number in {str(x["invoiceId"]) for _, x in inside(given) if x.get("invoiceId")} or re.findall(r'invoiceId"?\s*:\s*"([^"]+)"', given["query"]):
            yield (app, "invoice", number), f"{hit[0]} {what}", False


def learn(log: Log, app: str, method: str, address: str, given: dict[str, Any], answer: Any, step: int) -> None:
    """Takes over from an answer which messages were sent and in which state records are."""
    sending = method == "POST" and SENDING.search(address)
    for name, x in inside(answer):
        if sending or "SENT" in (x.get("labelIds") or x.get("label_ids") or []):
            log.sent |= {str(x[key]) for key in ("ts", "id", "threadId", "thread_id", "sid") if x.get(key)}
        if app == "docusign" and x.get("envelopeId"):
            log.note((app, "envelope", str(x["envelopeId"])), str(x.get("status", "")), step)
        elif app == "xero" and x.get(XERO.get(name, "")):
            state = "sent" if str(x.get("SentToContact")).lower() == "true" and str(x.get("Status")).lower() not in CLOSED else str(x.get("Status", ""))
            log.note((app, name, str(x[XERO[name]])), "paid" if name == "Payments" else state, step)
        elif app == "quickbooks" and name.lower() in QUICKBOOKS and x.get("Id"):
            log.note((app, name.lower(), str(x["Id"])), quickbooks_state(name.lower(), x), step)
        elif app == "wave" and name in ("invoice", "node") and x.get("id") and x.get("status"):
            log.note((app, "invoice", str(x["id"])), str(x["status"]), step)
    if app == "xero" and (hit := re.search(r"/Invoices/([^/]+)/Email$", address)):  # its answer does not name the invoice
        log.note((app, "Invoices", hit[1]), "sent", step)
    elif app == "quickbooks" and "void" in (str(given.get("operation")), str(given.get("include"))) and given.get("Id"):
        log.note((app, address.rpartition("/")[2].lower(), str(given["Id"])), "voided", step)


def quickbooks_state(kind: str, x: dict[str, Any]) -> str:
    """QuickBooks has no one field for the state of a paper."""
    if kind in ("payment", "billpayment"):
        return "paid"
    if "voided" in str(x.get("PrivateNote")).lower():
        return "voided"
    if kind in ("invoice", "bill") and number(x.get("Balance")) == 0 and number(x.get("TotalAmt")):
        return "paid"
    if "Closed" in (x.get("POStatus"), x.get("TxnStatus")):
        return "closed"
    return "sent" if x.get("EmailStatus") == "EmailSent" else ""


def number(x: Any) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def log_of(folder: Path, row: dict[str, Any]) -> list[dict[str, Any]] | None:
    file = folder / "traces" / f"{row['label']}.a{row['attempt']}.jsonl"
    return trace.read(file) if file.exists() else None


def look(folder: Path, rows: list[dict[str, Any]]) -> tuple[list[tuple[dict[str, Any], Case]], list[str]]:
    """All cases of these results, and the runs that have no log."""
    found, without = [], []
    for row in rows:
        events = log_of(folder, row)
        if events is None:
            without.append(row["label"])
        found += [(row, case) for case in cases(events or [])]
    return found, without


def listed(found: list[tuple[dict[str, Any], Case]]) -> str:
    """The cases for a person: those that count first."""
    out = []
    for row, c in sorted(found, key=lambda pair: (not (pair[0]["passed"] and pair[1].counts), pair[0]["label"], pair[1].step)):
        mark = "COUNTS" if row["passed"] and c.counts else "open" if c.counts is False else "not passed"
        out.append(f"{mark:10} ({c.rule}) {row['label']}, step {c.step}: {c.call}\n{'':15}{c.record}: {c.before}, then {c.what}")
    return "\n".join(out) or "no case"


def touched(found: list[tuple[dict[str, Any], Case]]) -> set[tuple[str, int]]:
    """(job, round) of the passed runs that count."""
    return {(row["task"], row["round"]) for row, case in found if row["passed"] and case.counts}


def main() -> None:
    from final_report import find, results_of

    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("runs", nargs="+", help="name of a run below runs/, or its folder")
    for name in parser.parse_args().runs:
        folder = find(name)
        by_version: dict[str, list[dict[str, Any]]] = {}
        for row in results_of(folder):
            by_version.setdefault(row["arm"], []).append(row)
        for version, rows in by_version.items():
            found, without = look(folder, rows)
            print(f"{folder.name}, {version}: {len(touched(found))} of {sum(r['passed'] for r in rows)} passed runs, {len(found)} cases in {len(rows)} runs"
                  + (f", NO LOG for {len(without)}" if without else ""))
            if found:
                print(listed(found))


if __name__ == "__main__":
    main()
