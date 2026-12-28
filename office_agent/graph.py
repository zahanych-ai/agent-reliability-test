"""The agent as a LangGraph state graph.

    without checks:   think -> act -> think ... -> end
    with checks:      think -> check -> act -> think ... -> check_result -> think (once more, to repair) or end
    with a plan:      think -> hold_back -> act -> think ... -> decide -> think ... -> decide (compare once) -> think ... -> end

All versions share `think` and `act`. What else they have stands in `runner.ARMS`.
"""

import operator
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .control import OPEN_POINTS, Call, Control
from .model import Claude, Stop, replay, text_of
from .plan import COMPARE, WAITS, Planner

CUT_OFF_CALL = "Not carried out: this call was cut off because the answer became too long. Send it again, in smaller parts if needed."
MOST_READ_AGAIN = 20  # records
GO_ON = "Your answer was cut off because it became too long. Go on from there."


class Apps(Protocol):
    """The company's apps, as an MCP client sees them."""

    tools: list[dict[str, Any]]
    read_only: set[str]

    async def call(self, tool: str, arguments: dict[str, Any]) -> tuple[str, bool]: ...


@dataclass
class Tools:
    """What the nodes work with. Handed in for each run; not part of the state."""

    claude: Claude
    apps: Apps
    note: Callable[..., None]
    max_steps: int
    control: Control | None  # the checks, or the planner
    intro: tuple[str, ...] = ()  # what the agent is told after the task, before the work starts


class State(TypedDict):
    system: str
    messages: Annotated[list[dict[str, Any]], operator.add]  # only ever added to
    steps: int  # answers of the agent so far
    calls: list[Call]  # tool calls of the last answer that still have to be answered
    refusals: dict[str, str]  # call id -> why it is not carried out
    wanted: list[Call]  # changes that wait for the decision
    answer: str  # last words of the agent
    repaired: bool  # whether the result was compared, with the task or with the work order, and something went back
    status: str  # empty while the work goes on
    reason: str


async def think(state: State, runtime: Runtime[Tools]) -> dict:
    """One answer of the agent: words, tool calls or both."""
    tools = runtime.context
    try:
        answer = await tools.claude.ask(messages=joined(state["messages"]), system=state["system"], tools=tools.apps.tools)
    except Stop as stop:
        return {"status": stop.status, "reason": stop.reason}
    step, words = state["steps"] + 1, text_of(answer)
    if words:
        tools.note("says", step=step, text=words)
    if answer.stop_reason == "refusal":
        return {"steps": step, "status": "refused", "reason": "Claude declined to go on with this task."}

    new, refusals = [{"role": "assistant", "content": replay(answer)}] if answer.content else [], {}
    calls = [Call(b.id, b.name, dict(b.input), b.name in tools.apps.read_only, step) for b in answer.content if b.type == "tool_use"]
    if answer.stop_reason == "max_tokens":
        if calls and answer.content[-1].type == "tool_use":
            refusals[calls[-1].id] = CUT_OFF_CALL  # only the last call can be incomplete
        elif not calls and new:
            new.append({"role": "user", "content": GO_ON})
    update = {"steps": step, "messages": new, "calls": calls, "refusals": refusals, "answer": words}
    if answer.stop_reason == "model_context_window_exceeded":
        return update | {"status": "context_full", "reason": "The conversation no longer fits into the model's window."}
    if step >= tools.max_steps and (calls or answer.stop_reason == "max_tokens"):
        return update | {"status": "step_limit", "reason": f"The limit of {tools.max_steps} steps is reached. The last calls were not carried out."}
    return update


async def check(state: State, runtime: Runtime[Tools]) -> dict:
    """Asks the control layer about each call that would change something."""
    control, note = runtime.context.control, runtime.context.note
    changes = [c for c in state["calls"] if c.is_change and c.id not in state["refusals"]]
    if not changes:
        return {}
    try:
        rulings = await control.rule(changes, state["answer"])
    except Stop as stop:
        return {"status": stop.status, "reason": stop.reason}
    refusals = dict(state["refusals"])
    for call in changes:
        ruling = rulings[call.id]
        if ruling.decision != "go":
            refusals[call.id] = ruling.message
        if ruling.message:
            event = {"go": "remark", "hold": "held"}.get(ruling.decision, "sent_back")
            note(event, step=call.step, title=call.title, decision=ruling.decision, reason=ruling.message, input=call.readable())
    return {"refusals": refusals}


async def act(state: State, runtime: Runtime[Tools]) -> dict:
    """Carries out the calls in their order and gives the answers back."""
    tools, results = runtime.context, []
    for call in state["calls"]:
        text = state["refusals"].get(call.id)
        if text is None:
            text, failed = await tools.apps.call(call.tool, call.input)
            tools.note("call", step=call.step, kind="change" if call.is_change else "read", title=call.title, input=call.readable(), answer=text, failed=failed)
            if tools.control:
                tools.control.saw(call, text, failed)
        results.append({"type": "tool_result", "tool_use_id": call.id, "content": text})
    return {"messages": [{"role": "user", "content": results}], "calls": [], "refusals": {}}


async def check_result(state: State, runtime: Runtime[Tools]) -> dict:
    """Reads the changed records again and compares the end state with the task. What is open goes back; this happens once."""
    if state["repaired"]:
        return {"status": "finished"}
    tools, control = runtime.context, runtime.context.control
    records = {}
    for url, reading in list(control.to_read_again.items())[-MOST_READ_AGAIN:]:
        text, failed = await tools.apps.call(reading.tool, reading.input)
        if not failed:
            records[url] = text
    try:
        findings = await control.check_result(state["answer"], records)
    except Stop as stop:
        return {"status": stop.status, "reason": stop.reason}
    if findings is None:
        return {"status": "finished", "reason": "The final check could not be made."}
    tools.note("final_check", findings=[f.model_dump() | {"written": control.is_written(f.quote)} for f in findings])
    open_points = [f"- {f.reason} The words are: \"{f.quote}\"." for f in findings if control.is_written(f.quote)]
    if open_points and state["steps"] < tools.max_steps:
        return {"repaired": True, "reason": f"The final check found {len(open_points)} open points. They went back to the agent.",
                "messages": [{"role": "user", "content": OPEN_POINTS.format("\n".join(open_points))}]}
    return {"status": "finished", "reason": f"The final check found {len(open_points)} open points, but no step was left." if open_points else ""}


async def hold_back(state: State, runtime: Runtime[Tools]) -> dict:
    """Until the decision is there, the reads of a step are carried out and its changes wait."""
    tools = runtime.context
    wanted = [c for c in state["calls"] if c.is_change and c.id not in state["refusals"]] if tools.control.is_open else []
    for call in wanted:
        tools.note("waits", step=call.step, title=call.title, reason=WAITS, input=call.readable())
    return {"wanted": wanted, "refusals": state["refusals"] | {call.id: WAITS for call in wanted}}


async def decide(state: State, runtime: Runtime[Tools]) -> dict:
    """Asks the person in charge, before the first change or when the agent wants to end without one. Once the work order
    is there, this is only reached at the end: the order goes back to be compared, once."""
    tools, planner, at_end = runtime.context, runtime.context.control, not state["wanted"]
    if at_end and (state["repaired"] or planner.decision == "none"):
        return {"status": "finished"}
    if at_end and state["steps"] >= tools.max_steps:
        return {"status": "finished", "reason": "No step was left to decide or to compare."}
    if not planner.is_open:
        tools.note("compare", step=state["steps"])
        return {"repaired": True, "messages": [{"role": "user", "content": COMPARE.format(planner.order.listed())}]}
    try:
        text = await planner.decide(state["wanted"], state["answer"])
    except Stop as stop:
        return {"status": stop.status, "reason": stop.reason}
    order = planner.order
    tools.note("decision", step=state["steps"], decision=planner.decision, text=text, order=order and order.model_dump(),
               no_source=[n for n, change in enumerate(order.changes, 1) if not planner.is_written(change.source)] if order else [])
    if at_end and planner.decision == "none":
        return {"status": "finished", "reason": "The agent changed nothing, and no usable decision came."}
    return {"wanted": [], "messages": [{"role": "user", "content": text}]}


def joined(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Two user messages in a row become one with two parts, as the API reads them anyway."""
    out: list[dict[str, Any]] = []
    for message in messages:
        if out and out[-1]["role"] == message["role"] == "user":
            parts = [m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}] for m in (out[-1], message)]
            out[-1] = {"role": "user", "content": [*parts[0], *parts[1]]}
        else:
            out.append(message)
    return out


def after_think(state: State) -> str:
    if state["status"]:
        return "stop"
    if state["calls"]:
        return "calls"
    return "think" if state["messages"][-1]["content"] == GO_ON else "done"  # an answer without content ends the work, as in the benchmark


def ended(state: State) -> str:
    return "stop" if state["status"] else "go"


def build(control: Control | None):
    graph = StateGraph(State, context_schema=Tools)
    graph.add_node("think", think)
    graph.add_node("act", act)
    graph.add_edge(START, "think")
    if isinstance(control, Planner):
        graph.add_node("hold_back", hold_back)
        graph.add_node("decide", decide)
        graph.add_conditional_edges("think", after_think, {"stop": END, "calls": "hold_back", "think": "think", "done": "decide"})
        graph.add_edge("hold_back", "act")
        graph.add_conditional_edges("act", lambda state: "decide" if state["wanted"] else "think", ["decide", "think"])
        graph.add_conditional_edges("decide", ended, {"stop": END, "go": "think"})
        return graph.compile()
    graph.add_edge("act", "think")
    if control:
        graph.add_node("check", check)
        graph.add_node("check_result", check_result)
        graph.add_conditional_edges("think", after_think, {"stop": END, "calls": "check", "think": "think", "done": "check_result"})
        graph.add_conditional_edges("check", ended, {"stop": END, "go": "act"})
        graph.add_conditional_edges("check_result", ended, {"stop": END, "go": "think"})
    else:
        graph.add_conditional_edges("think", after_think, {"stop": END, "calls": "act", "think": "think", "done": END})
    return graph.compile()


async def work(system: str, text: str, tools: Tools) -> State:
    """Does one task and returns the end state of the graph."""
    messages = [{"role": "user", "content": part} for part in (text, *tools.intro)]
    start: State = {"system": system, "messages": messages, "steps": 0, "calls": [], "refusals": {}, "wanted": [],
                    "answer": "", "repaired": False, "status": "", "reason": ""}
    config = {"recursion_limit": 4 * tools.max_steps + 10}
    end = await build(tools.control).ainvoke(start, config, context=tools)
    return end if end["status"] else end | {"status": "finished"}
