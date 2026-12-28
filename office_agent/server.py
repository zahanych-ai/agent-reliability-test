"""MCP server for the apps of one task: search the API catalogue, call an API, encode text, read the clock.

    python -m office_agent.server --benchmark FOLDER --world FILE

It speaks MCP over stdin and stdout. The state of the apps is read from FILE at the start and written back after every
call that can have touched it, so nothing is lost if this process or the agent dies.
"""

import argparse
import asyncio
import inspect
import re
from pathlib import Path
from typing import Any, Callable

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp_types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations
from pydantic import Field, create_model

from . import benchmark

READ_ONLY = {"api_search", "base64_encode", "get_current_time"}  # api_fetch can read or change: see control.is_change


def describe(function: Callable) -> tuple[str, dict[str, Any]]:
    """Description and input schema of a benchmark tool, in the form in which the benchmark shows them to a model.

    The benchmark builds them with the `openai-agents` package: the text of the docstring, a strict schema in which
    every argument is required, and no default if it is null.
    """
    text, _, rest = inspect.cleandoc(function.__doc__).partition("\nArgs:\n")
    text = text.partition("\nReturns:\n")[0].strip()
    about = {}
    for name, first, more in re.findall(r"^    (\w+): (.*)((?:\n {5,}.*)*)", rest.partition("\nReturns:\n")[0], re.M):
        about[name] = "\n".join([first, *(line.strip() for line in more.strip("\n").splitlines())])
    fields = {}
    for name, p in inspect.signature(function, eval_str=True).parameters.items():
        if name != "world":
            fields[name] = (p.annotation, Field(... if p.default is p.empty else p.default, description=about.get(name)))
    schema = create_model(f"{function.__name__}_args", **fields).model_json_schema()
    schema.setdefault("properties", {})
    for spec in schema["properties"].values():
        if "default" in spec and spec["default"] is None:
            del spec["default"]
    return text, {**schema, "additionalProperties": False, "required": list(schema["properties"])}


def load_functions() -> dict[str, Callable]:
    from automationbench.tools.api import API_TOOLS, search

    # The benchmark keeps its search index in a file next to its code. That folder stays untouched here: this file
    # cannot be written, and then the benchmark works with the index in memory.
    search.INDEX_FILE = benchmark.CACHE / "no-such-folder" / "index.txt"
    return {f.__name__: f for f in API_TOOLS}


def list_tools(functions: dict[str, Callable]) -> list[Tool]:
    from automationbench.tools.api.fetch import fetch_tool_parameters

    tools = []
    for name, function in functions.items():
        description, schema = describe(function)
        if name == "api_fetch":
            schema = fetch_tool_parameters(schema)
        tools.append(Tool(name=name, description=description, input_schema=schema,
                          annotations=ToolAnnotations(read_only_hint=name in READ_ONLY)))
    return tools


def run_tool(function: Callable, world: Any, arguments: dict[str, Any]) -> tuple[str, bool]:
    """(answer, whether it failed), like the benchmark's own environment answers a call."""
    from automationbench.schema.clock import scenario_clock

    arguments = {k: v for k, v in arguments.items() if v != {}}  # {} means "no value", see update_tool_args there
    if "world" in inspect.signature(function).parameters:
        arguments["world"] = world
    try:
        with scenario_clock(world.meta.current_time):
            return str(function(**arguments)), False
    except Exception as e:  # noqa: BLE001 - the text of any error is the answer, the model can correct itself
        return str(e), True


async def serve(world_file: Path) -> None:
    functions, world = load_functions(), benchmark.load_world(world_file)
    tools = list_tools(functions)

    async def on_list_tools(_ctx, _params):
        return ListToolsResult(tools=tools)

    async def on_call_tool(_ctx, params):
        if params.name in functions:
            text, failed = run_tool(functions[params.name], world, params.arguments or {})
            if params.name != "api_search":
                benchmark.save_world(world, world_file)
        else:
            text, failed = repr(params.name), True
        return CallToolResult(content=[TextContent(text=text)], is_error=failed)

    server = Server("office-apps", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--benchmark", type=Path, required=True)
    parser.add_argument("--world", type=Path, required=True)
    options = parser.parse_args()
    benchmark.use(options.benchmark)
    asyncio.run(serve(options.world))
