import pytest

from core.package_mods.package_id import package_id

# Reference CityHash64 values for the lowercase UTF-16 name, one per length branch of the algorithm.
VECTORS = [
    ("/Game/A", 0x45536791432BD5D0),
    ("/Game/Sample/B", 0x6F04BE87891F958B),
    ("/Game/Sample/Folder/Mesh", 0xE19311EF5119984A),
    ("/Game/Characters/Player/001_Example/Mesh", 0x2F72BBDE52363D1A),
    ("/Game/Characters/Player/001_Example/ter/cloth_ter/Texture_d_01_long_name", 0xD28D31696E578655),
]


@pytest.mark.parametrize(("name", "expected"), VECTORS)
def test_package_id_is_the_cityhash_of_the_lowercase_utf16_name(name, expected):
    assert package_id(name) == expected
    assert package_id(name.upper()) == expected
