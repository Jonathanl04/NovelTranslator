"""Which novel, chapter and request a log entry belongs to.

Translation code sets the context once; every activity and failure entry
written underneath it, however deep in the call stack, carries those fields.
The context is per thread, so concurrent bulk chapters do not mix them up.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

_context: ContextVar[dict[str, Any]] = ContextVar("log_context", default={})


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    token = _context.set(
        {**_context.get(), **{key: value for key, value in fields.items() if value is not None}}
    )
    try:
        yield
    finally:
        _context.reset(token)


def update_log_context(**fields: Any) -> None:
    """Change fields, such as the attempt number, until the enclosing log_context ends.

    A value of None removes the field.
    """
    updated = {**_context.get(), **fields}
    _context.set({key: value for key, value in updated.items() if value is not None})


def current_log_context() -> dict[str, Any]:
    return dict(_context.get())
