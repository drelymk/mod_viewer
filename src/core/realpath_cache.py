"""Per-operation memo of ``os.path.realpath`` for one load.

A mod or Asset load resolves the same few roots and files thousands of times
for sandbox and identity checks. Inside ``realpath_scope()`` each distinct
path is resolved once; outside a scope (and on threads that did not enter
one) ``realpath`` is the plain system call. The containment rules that use
the result are unchanged; only repeated lookups within one operation share
an answer.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import os


_cache = ContextVar("realpath_cache", default=None)


@contextmanager
def realpath_scope():
    """Share resolved paths until the outermost scope exits."""
    if _cache.get() is not None:
        yield
        return
    token = _cache.set({})
    try:
        yield
    finally:
        _cache.reset(token)


def realpath(path):
    """``os.path.realpath``, memoised inside an active scope."""
    cache = _cache.get()
    if cache is None:
        return os.path.realpath(path)
    try:
        return cache[path]
    except KeyError:
        resolved = cache[path] = os.path.realpath(path)
        return resolved
    except TypeError:
        return os.path.realpath(path)


def with_realpath_scope(func):
    """Run ``func`` as one operation sharing resolved paths."""
    @wraps(func)
    def scoped(*args, **kwargs):
        with realpath_scope():
            return func(*args, **kwargs)
    return scoped
