import pytest

from app.assets.extractor.profiles import capture_family


def test_capture_family_lookup_keeps_none_and_rejects_unknown_ids():
    assert capture_family(None) is None
    assert capture_family("gimi").id == "gimi"
    with pytest.raises(ValueError):
        capture_family("unregistered-family")
