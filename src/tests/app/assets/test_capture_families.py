import pytest

from app.assets.extractor.profiles import capture_family
from app.assets.game_extract import backends
from core.games.registry import ASSET_CAPTURE_FAMILIES, ASSET_EXTRACTION_BACKENDS


def test_registered_families_and_adapters_match_core_declarations():
    assert capture_family(None) is None
    for family_id in ASSET_CAPTURE_FAMILIES:
        assert capture_family(family_id).id == family_id
    with pytest.raises(ValueError):
        capture_family("unregistered-family")
    assert set(backends._ADAPTERS) == ASSET_EXTRACTION_BACKENDS
