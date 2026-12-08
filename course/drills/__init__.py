"""Your drill and quiz topics.  Importing this package registers every topic in `mech.core.TOPICS`."""

import importlib
import pkgutil

for _module in pkgutil.iter_modules(__path__):
    if not _module.name.startswith("_"):
        importlib.import_module(f"{__name__}.{_module.name}")
