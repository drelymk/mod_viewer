import os

from core import realpath_cache
from core.realpath_cache import realpath, realpath_scope, with_realpath_scope


def test_realpath_is_memoised_only_inside_the_outermost_scope(monkeypatch):
    calls = []

    def fake_realpath(path):
        calls.append(path)
        return f"resolved-{len(calls)}"

    monkeypatch.setattr(os.path, "realpath", fake_realpath)

    assert realpath("a") == "resolved-1"
    assert realpath("a") == "resolved-2"
    with realpath_scope():
        first = realpath("a")
        with realpath_scope():
            assert realpath("a") == first
        assert realpath("a") == first
    assert realpath("a") == "resolved-4"
    assert realpath_cache._cache.get() is None

    @with_realpath_scope
    def operation():
        return realpath("b"), realpath("b")

    left, right = operation()
    assert left == right
    assert realpath("b") != left
