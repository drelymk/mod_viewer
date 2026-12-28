from types import SimpleNamespace

from app.assets.unreal_resources import TextureIndex, resources


def test_shared_resource_requires_matching_export_role_and_unambiguous_file():
    package = "Client/Content/Shared/Texture"

    def part(digest=None, *, cleared=False):
        binding = dict(package=package, export_index=1, export_name="Map", file="Map.dds", sha256=digest)
        component = dict(unreal_section=dict(resources=dict(normal_map=binding)))
        if cleared:
            component["texture_assignment_roles"] = {"0": ["normal_map"]}
        textures = {"normal_map": SimpleNamespace(path="mesh/Map.dds")} if digest else {}
        return SimpleNamespace(unreal=dict(resources=resources(component)), textures=textures)

    owner, missing, cleared = part("a" * 64), part(), part(cleared=True)
    index = TextureIndex([owner, part("a" * 64)])
    index.fill([missing, cleared])
    assert missing.textures == owner.textures and not cleared.textures
    assert index.find("normal_map", package.upper(), (1, "Map")) is owner.textures["normal_map"]
    assert not index.find("diffuse", package, (1, "Map"))
    assert not index.find("normal_map", package, (0, "Map"))
    assert not index.find("normal_map", package, None)
    assert not index.find("normal_map", package, (1, "Map"), "b" * 64)
    conflict = TextureIndex([owner, part("b" * 64)])
    assert not conflict.find("normal_map", package, (1, "Map"))
