# harness/runtime/late_parts.py
# Purpose: Leaves two parts of LangGraph's libraries unread until something asks for them: LangSmith's list of the types
#   its own service answers with (langsmith.types, 224 modules, of which LangChain needs one name) and the client for a
#   LangGraph server (langgraph_sdk, with its web client, of which LangGraph needs one type). Haskap uses neither, and
#   they were a third of the time a run host needs to start and a seventh of its memory.
# Used by: harness.host.graph, harness.host.checkpoint, harness.haskap_agents.langmem_work, each before it loads LangGraph.
#
# Nothing of the libraries is changed or left out: each package stands there as itself, its modules load as they are
# imported, and the first name asked of the package itself reads it as Python does.

from __future__ import annotations

import contextlib
import importlib.util
import sys
import threading
from types import ModuleType

PACKAGES = ("langsmith.types", "langgraph_sdk")
_LOCK = threading.RLock()
# Those being read now.
_READING: set[str] = set()


# A package whose own file (__init__.py) is not read yet.
class _Later(ModuleType):

    # (Called for a name it does not have, which is every name but what a package has by itself.)
    def __getattr__(self, name: str):
        with _LOCK:                       # (Another thread waits until it is read.)
            own = self.__name__
            if own in _READING:
                raise AttributeError(f"module {own!r} has no attribute {name!r}")
            if type(self) is _Later:
                _READING.add(own)
                try:
                    self.__spec__.loader.exec_module(self)
                    self.__class__ = ModuleType
                finally:
                    _READING.discard(own)
        return getattr(self, name)

    def __dir__(self):
        with contextlib.suppress(AttributeError):
            self.__getattr__("__all__")
        return list(self.__dict__)


# Has each of PACKAGES read only once it is asked for something, where it is installed and not read already.
def set_up() -> None:
    for name in PACKAGES:
        if name in sys.modules:
            continue
        try:
            spec = importlib.util.find_spec(name)
        except ImportError:
            continue
        if spec is None or spec.loader is None or not spec.submodule_search_locations:
            continue
        module = importlib.util.module_from_spec(spec)
        module.__class__ = _Later
        sys.modules[name] = module
        parent, _, own = name.rpartition(".")
        if parent:
            setattr(sys.modules[parent], own, module)


set_up()
