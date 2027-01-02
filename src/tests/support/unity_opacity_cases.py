"""In-memory renderer descriptions for shared Unity material-pass tests."""

from app.assets.game_extract import unity_opacity


def check_component_facts(renderers, entries, unread, game, *, copies):
    import pytest

    class Reader:
        def renderer(self, row):
            materials = renderers[row]
            if copies:
                return {"materials": [{"copies": materials}]}
            return {"materials": list(materials if isinstance(materials, tuple) else (materials,))}

        def material(self, row, material, compare):
            if copies:
                variants = material["copies"]
                if len({compare({"floats": value}) for value in variants}) != 1:
                    return None, None
                material = variants[0]
            name = f"Material{row + 1:02}" if copies else "Material01"
            return None, {"name": name, "floats": material}

    chosen = {"native": [[{"mesh": {"sections": [{"count": 3}]}, "row": None}]]}

    def facts():
        return unity_opacity._component_facts(
            Reader(), chosen, lambda _: range(len(renderers)), 0, 3,
            game.material_facts, game.blend_signature if copies else game.COMPARE)[0]

    if unread:
        with pytest.raises(ValueError, match=unread):
            facts()
    else:
        entry, = entries
        assert facts() == (entry["blend_mode"], entry.get("opacity"),
                           entry.get("depth_write", False), entry.get("material"))
