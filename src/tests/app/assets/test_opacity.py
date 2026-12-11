import json

import pytest

from app.assets import opacity


@pytest.mark.parametrize("asset, metadata, expected", [
    ("Asset01", "Asset01/ObjectA/Metadata.json", "ObjectA"),
    ("Group/Asset01", "Group/Asset01/Parts/ObjectA/Metadata.json", "Parts/ObjectA"),
    ("Asset01", "Asset01\\ObjectA\\Metadata.json", "ObjectA"),
    ("Asset01", "Asset01/Metadata.json", "."),
    ("", "ObjectA/Metadata.json", "ObjectA"),
    (None, "Metadata.json", "."),
])
def test_object_key_is_the_object_folder_relative_to_the_asset(asset, metadata, expected):
    assert opacity.object_key(asset, metadata) == expected


def test_sidecar_round_trips_and_is_only_written_when_it_has_components(tmp_path):
    assert opacity.write(tmp_path, {}) is False and opacity.write(tmp_path, {"ObjectA": []}) is False
    assert not (tmp_path / opacity.FILENAME).exists()

    rows = [opacity.entry(0, 6, "translucent", 0.5, "MI_Glass"),
            opacity.entry(6, 3, "opaque"),
            opacity.entry(9, 3, "masked", 1, light_map_mask=True, mask_offset=0.0, mask_width=1.0),
            opacity.entry(12, 3, "masked", 0.5, diffuse_alpha_mask=True, mask_offset=0.0, mask_width=1.0)]
    assert opacity.write(tmp_path, {"ObjectA": rows, "ObjectB": []}) is True
    assert json.loads((tmp_path / opacity.FILENAME).read_text(encoding="utf-8"))["objects"] == {"ObjectA": [
        {"index_offset": 0, "index_count": 6, "blend_mode": "translucent", "opacity": 0.5,
         "material": "MI_Glass"},
        {"index_offset": 6, "index_count": 3, "blend_mode": "opaque"},
        {"index_offset": 9, "index_count": 3, "blend_mode": "masked", "opacity": 1,
         "light_map_mask": True, "mask_offset": 0.0, "mask_width": 1.0},
        {"index_offset": 12, "index_count": 3, "blend_mode": "masked", "opacity": 0.5,
         "diffuse_alpha_mask": True, "mask_offset": 0.0, "mask_width": 1.0}]}
    assert opacity.read(str(tmp_path), "") == {
        ("ObjectA", 0, 6): opacity.Component("translucent", 0.5),
        ("ObjectA", 6, 3): opacity.Component("opaque"),
        ("ObjectA", 9, 3): opacity.Component("masked", 1.0, True, 0.0, 1.0),
        ("ObjectA", 12, 3): opacity.Component("masked", 0.5, mask_offset=0.0, mask_width=1.0, diffuse_alpha_mask=True)}


def _masked(**fields):
    document = opacity.document({"ObjectA": [opacity.entry(0, 3, "masked")]})
    document["objects"]["ObjectA"][0].update(fields)
    return document


@pytest.mark.parametrize("document, match", [
    # A see-through mask belongs to a masked component with its remap only.
    (_masked(blend_mode="translucent", light_map_mask=True, mask_offset=0, mask_width=1), "light_map_mask"),
    (_masked(light_map_mask=True, mask_offset=0), "light_map_mask"),
    (_masked(light_map_mask=True, mask_width=1), "light_map_mask"),
    (_masked(light_map_mask=True, mask_offset=0, mask_width=0), "mask_width"),
    (_masked(light_map_mask=True, mask_offset=2, mask_width=1), "mask_offset"),
    (_masked(light_map_mask=1, mask_offset=0, mask_width=1), "light_map_mask"),
    (_masked(diffuse_alpha_mask=True, mask_offset=0), "diffuse_alpha_mask"),
    (_masked(blend_mode="opaque", diffuse_alpha_mask=True, mask_offset=0, mask_width=1), "diffuse_alpha_mask"),
    (_masked(diffuse_alpha_mask=1, mask_offset=0, mask_width=1), "diffuse_alpha_mask"),
    # The mask is one channel, never both, and an older extraction's mask file is no longer read.
    (_masked(diffuse_alpha_mask=True, light_map_mask=True, mask_offset=0, mask_width=1), "exclusive"),
    (_masked(translucent_mask="GameTextures/TypeMask.dds", mask_offset=0, mask_width=1), "game extraction again"),
])
def test_see_through_mask_is_only_valid_on_a_masked_component_with_one_source_and_a_remap(document, match):
    with pytest.raises(ValueError, match=match):
        opacity.validate(document)


def test_missing_and_malformed_sidecars_are_told_apart(tmp_path):
    assert opacity.read(str(tmp_path), "") is None
    (tmp_path / opacity.FILENAME).write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="could not be read"):
        opacity.read(str(tmp_path), "")
    document = opacity.document({"ObjectA": [opacity.entry(0, 3, "opaque"), opacity.entry(0, 3, "masked")]})
    (tmp_path / opacity.FILENAME).write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="twice"):
        opacity.read(str(tmp_path), "")
