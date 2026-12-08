"""Course-independent problem generation and exact checking.

Course modules register their own topics explicitly; importing this package registers none.
"""

from . import core, parse, drill, quiz, quickpick

__all__ = ["core", "parse", "drill", "quiz", "quickpick"]
