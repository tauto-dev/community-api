"""Load the SaaS-only ``cloud`` package of an app, which a community export may omit."""

import importlib
import importlib.util
from types import ModuleType

from shared.env import is_community


def load_cloud(package: str) -> ModuleType | None:
    if importlib.util.find_spec(package) is None:
        if is_community():
            return None
        raise RuntimeError(f"{package} is required in the cloud edition but is not installed")
    return importlib.import_module(package)
