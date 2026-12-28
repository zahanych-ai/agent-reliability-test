"""Small stand-ins for two packages that the benchmark imports but this program does not need.

AutomationBench 1.5 is written for `verifiers` 0.2; later versions no longer have these classes. `datasets` only wraps
a list. The stand-ins let the benchmark's own files be imported unchanged. If the real packages fit, they are used.
"""

import importlib
import sys
import types


class Rows(list):
    column_names: list[str] = []

    @classmethod
    def from_list(cls, rows):
        return cls(rows)


class Anything(types.ModuleType):
    """A module in which every name exists: an empty class that can be used as a base or in type hints."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        value = type(name, (), {"__class_getitem__": classmethod(lambda cls, _: cls)})
        setattr(self, name, value)
        return value


NAMES = ("verifiers", "verifiers.types", "verifiers.errors", "verifiers.clients", "verifiers.clients.client",
         "verifiers.clients.openai_chat_completions_client", "verifiers.utils", "verifiers.utils.client_utils")


def install() -> None:
    try:
        importlib.import_module("datasets")
    except ImportError:
        sys.modules["datasets"] = Anything("datasets")
        sys.modules["datasets"].Dataset = Rows
    if isinstance(sys.modules.get("verifiers"), Anything):
        return
    try:
        fits = hasattr(importlib.import_module("verifiers"), "StatefulToolEnv")
    except ImportError:
        fits = False
    if fits:
        return
    for name in [n for n in sys.modules if n.partition(".")[0] == "verifiers"]:
        del sys.modules[name]
    for name in NAMES:
        sys.modules[name] = module = Anything(name)
        module.__path__ = []
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(sys.modules[parent], child, module)
