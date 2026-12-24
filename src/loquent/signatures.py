"""Read the parameters of functions that Loquent's users wrote."""

from __future__ import annotations

import inspect
import sys
from collections.abc import Callable
from typing import Any


def signature(fn: Callable[..., Any]) -> inspect.Signature:
    """``inspect.signature`` without evaluating annotations; raises the same errors.

    From Python 3.14 on, reading a signature evaluates its annotations, which may well use names
    imported only under ``TYPE_CHECKING``. This leaves those unresolved.
    """
    kw: dict[str, Any] = {}
    if sys.version_info >= (3, 14):
        import annotationlib

        kw["annotation_format"] = annotationlib.Format.FORWARDREF
    return inspect.signature(fn, **kw)
