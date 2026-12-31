"""WuWa's Unreal package layout and stage hooks for the shared pipeline."""

from core.games.registry import extraction_profile
from . import pipeline, runtime


ROLE_ROOT = runtime.package_root(runtime.EXTRACTION, "role_root")
CHARACTER_ROOT = runtime.package_root(runtime.EXTRACTION, "character_root")
BODY_FOLDERS = extraction_profile(runtime.EXTRACTION).asset.extraction_paths["body_folders"]


def _common(root):
    return root + "/CommonAnim/"


def _companion(skin, item):
    return skin + "/RibbonAnim/Rib_" + item["Name"]


def structural_candidates(client, captured, cancel, index=None):
    """Find the meshes whose section vertex/index counts cover the most captured components.

    An Asset may also hold prop geometry that lives in another mesh, so full coverage is not required.
    """
    stride = [part["resources"]["fmt"].stride for part in captured]
    if not all(stride):
        return []
    wanted = {(len(part["resources"]["vb"]) // size, part["index_count"]) for part, size in zip(captured, stride)}
    if index is not None:
        scores = {package: len(wanted & index.shapes(package)) for package in index.search("", ROLE_ROOT)}
        scores = {package: score for package, score in scores.items() if score}
        best = max(scores.values(), default=0)
        return [package for package, score in scores.items() if score == best]
    packages = []
    for body in BODY_FOLDERS:
        runtime.check_cancelled(cancel)
        packages += client.search("", "SkeletalMesh", ROLE_ROOT + "/" + body)
    packages = list(dict.fromkeys(packages))
    directory = client.work / "mesh-shapes"
    files = client.batch("json", packages, directory)
    scores = {}
    for package in packages:
        runtime.check_cancelled(cancel)
        file = pipeline.exported_file(files.get(package), directory, ".json")
        try:
            shapes = pipeline.section_shapes(file) if file else None
        except (ValueError, TypeError, AttributeError):
            shapes = None
        if shapes and wanted & shapes:
            scores[package] = len(wanted & shapes)
    best = max(scores.values(), default=0)
    return [package for package, score in scores.items() if score == best]


def _character_root(mesh_package):
    parts = mesh_package.split("/")
    role = parts.index(ROLE_ROOT.rsplit("/", 1)[-1])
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
    # Texture bindings and their controls may be overridden at different levels.
    effective = facts.get("effective") or native
    switches, floats = effective["switches"], effective["floats"]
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
    # Accept both native BGRA and normalized RGBA sRGB top mips.
    if (len(data) != 148 + 512 * 25 * 4 or data[:4] != b"DDS " or data[84:88] != b"DX10"
            or struct.unpack_from("<II", data, 12) != (25, 512)):
        return None
    fmt, = struct.unpack_from("<I", data, 128)
    if fmt not in (29, 91):
        return None
    start = 148 + min(int(index * 5), 4) * 5 * 2048
    row = data[start:start + 2048]
    if row * 5 != data[start:start + 5 * 2048]:
        return None
    rgb = bytearray(512 * 3)
    for channel in range(3):
        source = 2 - channel if fmt == 91 else channel
        rgb[channel::3] = row[source::4]
    return dict(rgb=rgb.hex(), strength=strength)


def _effect_mask(facts):
    """The masked body effect takes coverage from TypeMask even without garment dithering."""
    parent = (facts.get("native") or {}).get("parent")
    switches = (facts.get("effective") or {}).get("switches", {})
    return (bool(parent) and parent.rsplit("/", 1)[-1] == _NAMES["effect_mask_parent"]
            and all(switches.get(_NAMES[key]) is True for key in
                    ("effect_mask_enabled", "effect_mask_material", "effect_mask_second")))


_PROFILE = extraction_profile(runtime.EXTRACTION).asset
_NAMES = _PROFILE.extraction_materials
_RAMP = {key: value for key, value in _NAMES.items() if key.startswith("ramp_")}
LAYOUT = pipeline.Layout(game=runtime.EXTRACTION, search_root=ROLE_ROOT, character_root=_character_root,
                         animation_root=None, extract_props=_extract_props, shared_layers=True, structural_fallback=structural_candidates,
                         common_prefix=_common, local_layer=_companion,
                         companions=lambda client, root: client.search(root.rsplit("/", 1)[-1], "SkeletalMesh",
                                                                      CHARACTER_ROOT),
                         ramp=_ramp, texture_slot_labels=_PROFILE.texture_slot_labels,
                         effect_mask=_effect_mask, compare_uhd=True,
                         **{key: value for key, value in _NAMES.items() if not key.startswith(("ramp_", "effect_mask_"))})
