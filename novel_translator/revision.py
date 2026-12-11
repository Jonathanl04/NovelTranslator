"""A counter that goes up whenever server data changes.

The frontend polls it cheaply and reloads its views only when it moves, so
pages stay current without a manual browser refresh.
"""

import threading

_revision = 0
_lock = threading.Lock()


def bump() -> None:
    global _revision
    with _lock:
        _revision += 1


def current() -> int:
    with _lock:
        return _revision
