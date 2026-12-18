"""The process-lifetime package build cache."""

from app.mods.package_view_cache import BUILD_VERSION, PackageViewCache, cache_key


def _build(cache, key):
    stage = cache.stage()
    (stage / "built.txt").write_text(key)
    return cache.commit(key, stage)


def test_cache_key_covers_every_input_and_ignores_dict_order():
    assert cache_key({"a": 1, "b": [2]}) == cache_key({"b": [2], "a": 1})
    assert cache_key({"a": 1}) != cache_key({"a": 2})
    assert BUILD_VERSION >= 1


def test_least_recently_used_entries_are_evicted_but_the_displayed_one_stays():
    cache = PackageViewCache(limit=2)
    first = _build(cache, "first")
    cache.pin("first")
    second = _build(cache, "second")
    assert cache.get("first") == first  # a hit refreshes recency
    third = _build(cache, "third")

    assert cache.get("second") is None and not second.exists()
    assert cache.get("first") == first and cache.get("third") == third

    # Once nothing is on display the oldest goes first.
    cache.unpin()
    _build(cache, "fourth")
    assert cache.get("first") is None and not first.exists()

    # A duplicate commit keeps the existing entry and removes the new stage.
    stage = cache.stage()
    assert cache.commit("fourth", stage) == cache.get("fourth") and not stage.exists()
