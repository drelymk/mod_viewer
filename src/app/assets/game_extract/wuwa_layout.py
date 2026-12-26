"""WuWa's Unreal package layout and stage hooks for the shared pipeline."""

from core.games.registry import extraction_profile
from . import pipeline, runtime


def _character_root(mesh_package):
    parts = mesh_package.split("/")
    role = parts.index(pipeline.ROLE_ROOT.rsplit("/", 1)[-1])
    return "/".join(parts[:role + 3])


def _extract_props(*, client, root, record, captured, palettes, mesh_package, mesh_document, rig, own_clips,
                   clip_effects, library, cancel, shown, placed, windows, **_):
    from . import wuwa_props
    return wuwa_props.extract(client, root, record, captured, palettes, mesh_package, mesh_document, rig, own_clips,
                              clip_effects, library, cancel, shown=shown, placed=placed, windows=windows)


def _ramp(facts, read):
    """Select only the fixed, normalized curve route. Region masks require a separate decoder."""
    import struct

    native = facts.get("native")
    if not native:
        return None
    switches, floats = native["switches"], native["floats"]
    if (not switches.get(_RAMP["ramp_enabled"]) or switches.get(_RAMP["ramp_mask"])
            or switches.get(_RAMP["ramp_id_mask"]) or floats.get(_RAMP["ramp_curve"]) != 1):
        return None
    index = floats.get(_RAMP["ramp_index"])
    strength = floats.get(_RAMP["ramp_intensity"])
    package = facts["params"].get(_RAMP["ramp_texture"])
    if not package or index is None or not 0 <= index <= 1 or strength is None or not 0 < strength <= 1:
        return None
    stored = read(package)
    if not stored:
        return None
    data = stored[1]
    # One sRGB BGRA top mip. Require all five scanlines in the selected band to agree.
    if (len(data) != 148 + 512 * 25 * 4 or data[:4] != b"DDS " or data[84:88] != b"DX10"
            or struct.unpack_from("<II", data, 12) != (25, 512) or struct.unpack_from("<I", data, 128)[0] != 91):
        return None
    start = 148 + min(int(index * 5), 4) * 5 * 2048
    row = data[start:start + 2048]
    if row * 5 != data[start:start + 5 * 2048]:
        return None
    rgb = bytearray(512 * 3)
    for channel in range(3):
        rgb[channel::3] = row[2 - channel::4]
    return dict(rgb=rgb.hex(), strength=strength)


_NAMES = extraction_profile(runtime.EXTRACTION).asset.extraction_materials
_RAMP = {key: value for key, value in _NAMES.items() if key.startswith("ramp_")}
LAYOUT = pipeline.Layout(game=runtime.EXTRACTION, search_root=pipeline.ROLE_ROOT, character_root=_character_root,
                         animation_root=None, extract_props=_extract_props, shared_layers=True, structural_fallback=True,
                         companions=lambda client, root: client.search(root.rsplit("/", 1)[-1], "SkeletalMesh",
                                                                      pipeline.CHARACTER_ROOT),
                         ramp=_ramp, **{key: value for key, value in _NAMES.items() if key not in _RAMP})
