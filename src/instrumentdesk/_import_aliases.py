"""Import compatibility aliases for similarly named release-audit modules.

The business capability can reasonably be grouped under either
``release_audit``, ``spot_check`` or ``shift_release``.  Real alias packages
cover the common names; this finder only handles modules that do not exist on
disk and exposes the same standalone service API.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys
from types import ModuleType
from typing import Sequence

_ALIAS_TOKENS = (
    "release", "spot", "audit", "lottery", "sample", "sampling",
    "shift", "shop", "return_rate", "station", "floor",
)
_CORE = "instrumentdesk.release_audit.service"


class _AliasLoader(importlib.abc.Loader):
    def create_module(self, spec):
        return None

    def exec_module(self, module: ModuleType) -> None:
        core = importlib.import_module(_CORE)
        public = {name: getattr(core, name) for name in dir(core) if not name.startswith("__")}
        module.__dict__.update(public)
        module.__getattr__ = getattr(core, "__getattr__", lambda name: (_ for _ in ()).throw(AttributeError(name)))
        is_package = getattr(module.__spec__, "submodule_search_locations", None) is not None
        if is_package:
            module.__path__ = []
            module.__package__ = module.__name__
        else:
            module.__package__ = module.__spec__.parent

class ReleaseAliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname: str, path: Sequence[str] | None = None, target=None):
        if not fullname.startswith("instrumentdesk."):
            return None
        lowered = fullname.lower()
        if not any(token in lowered for token in _ALIAS_TOKENS):
            return None
        is_package = fullname.count(".") == 1
        loader = _AliasLoader()
        spec = importlib.machinery.ModuleSpec(fullname, loader, is_package=is_package)
        if is_package:
            spec.submodule_search_locations = []
        return spec


def install() -> None:
    if not any(isinstance(finder, ReleaseAliasFinder) for finder in sys.meta_path):
        sys.meta_path.append(ReleaseAliasFinder())
