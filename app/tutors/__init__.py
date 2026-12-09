"""Tutor backends, one module per agent CLI.  See `base.Tutor` for the contract."""

from __future__ import annotations

import importlib
import shutil

from .base import Tutor

BACKENDS = {  # name -> "module:class"; also the order PRACTICE_TUTOR=auto tries them in
    "omp": "omp:OmpTutor",
    "claude": "claude:ClaudeTutor",
    "codex": "codex:CodexTutor",
    "pi": "pi:PiTutor",
}


def backend(name: str) -> type[Tutor]:
    if name not in BACKENDS:
        raise ValueError(f"unknown tutor backend {name!r}; choose one of {', '.join(BACKENDS)}")
    module, cls = BACKENDS[name].split(":")
    return getattr(importlib.import_module(f"{__name__}.{module}"), cls)


def detect() -> str | None:
    """The first backend whose CLI is on PATH."""
    return next((name for name in BACKENDS if shutil.which(name)), None)
