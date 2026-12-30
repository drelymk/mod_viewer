"""Authored component blend mode and opacity: the ``Materials.json`` sidecar of an extracted Asset.

Game extraction reads each drawn section's material and records its blend family (``opaque``,
``masked`` or ``translucent``) and, when the material sets one, its opacity scalar in [0, 1]. The file
lives in the Asset folder next to ``Metadata.json``'s object folders and keys every component by its
object folder (relative to the Asset folder) plus the component's index range, so no name or basename
ever identifies one. A masked entry sets ``light_map_mask`` when its see-through mask is the red channel of
its light map (the game's TypeMask, recorded as the component's ``light_map`` role in ``Metadata.json``, so a
mod's light map replaces it like any other role), or ``diffuse_alpha_mask`` when it is its diffuse alpha;
either is remapped by ``mask_offset`` and ``mask_width``. A translucent entry sets ``depth_write`` when the game
blends the part while still writing depth (it then sorts by depth like an opaque part). Textures are
``Metadata.json`` roles, never entry fields.
"""

import json
import math
import os
import posixpath
import re
from typing import NamedTuple, Optional

from . import paths


FILENAME = "Materials.json"
FORMAT = "mod-viewer-materials"
VERSION = 2
LEGACY_FILENAME = "Opacity.json"
LEGACY_FORMAT = "mod-viewer-opacity"
BLEND_MODES = ("opaque", "masked", "translucent")
LEGACY_MAX_BYTES = 4 * 1024 * 1024
MAX_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 65536


def object_key(asset_path, metadata_relative):
    """The object folder of a ``Metadata.json`` path (relative to the Asset root), relative to the Asset folder."""
    folder = posixpath.dirname(str(metadata_relative).replace("\\", "/")) or "."
    return posixpath.relpath(folder, str(asset_path or ".").replace("\\", "/") or ".")


class Component(NamedTuple):
    """A component's validated fields; every field is None when the sidecar does not set it."""

    blend_mode: Optional[str] = None
    opacity: Optional[float] = None
    light_map_mask: bool = False
    mask_offset: Optional[float] = None
    mask_width: Optional[float] = None
    diffuse_alpha_mask: bool = False
    depth_write: bool = False
    alpha_cutoff: Optional[float] = None
    shading_ramp: Optional[dict] = None

    def part_fields(self):
        return dict(blend_mode=self.blend_mode, opacity=self.opacity, depth_write=self.depth_write,
                    alpha_cutoff=self.alpha_cutoff, shading_ramp=self.shading_ramp, translucent_mask=mask(self))


def entry(index_offset, index_count, blend, opacity=None, material=None,
          light_map_mask=False, mask_offset=None, mask_width=None, diffuse_alpha_mask=False, depth_write=False,
          alpha_cutoff=None):
    """One component's record; the optional fields are omitted when unknown."""
    value = dict(index_offset=index_offset, index_count=index_count, blend_mode=blend)
    if alpha_cutoff is not None:
        value["alpha_cutoff"] = alpha_cutoff
    if opacity is not None:
        value["opacity"] = opacity
    if light_map_mask:
        value["light_map_mask"] = True
    if diffuse_alpha_mask:
        value["diffuse_alpha_mask"] = True
    if depth_write:
        value["depth_write"] = True
    if mask_offset is not None:
        value["mask_offset"] = mask_offset
    if mask_width is not None:
        value["mask_width"] = mask_width
    if material:
        value["material"] = material
    return value


def document(objects):
    """The sidecar document of ``{object key: [entry, ...]}`` (objects without entries are left out)."""
    return dict(format=FORMAT, version=VERSION, objects={key: rows for key, rows in sorted(objects.items()) if rows})


def write(directory, objects, *, game=None, evidence=None):
    """Stage one material document. An explicit empty evidence table retires stale proofs."""
    value = document(objects)
    if not value["objects"] and evidence is None:
        return False
    if game:
        value["game"] = game
    if evidence is not None:
        value.update(evidence)
    data = json.dumps(value, separators=(",", ":"), allow_nan=False).encode()
    if len(data) > MAX_BYTES:
        raise OverflowError("Generated material metadata exceeds the viewer's size limit.")
    with open(os.path.join(directory, FILENAME), "wb") as stream:
        stream.write(data)
    return True


def _integer(value):
    if type(value) is not int or value < 0:
        raise ValueError("Material data has an invalid index range.")
    return value


def _real(value, low, high, field, inclusive_low):
    """*value* as a float when it is a finite non-bool number inside the range, else a ValueError naming *field*."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        valid = False
    else:
        valid = (low <= value if inclusive_low else low < value) and value <= high
    if not valid:
        raise ValueError(f"Material data {field} must be a number in "
                         f"{'[' if inclusive_low else '('}{low:g}, {high:g}].")
    return float(value)


def _ramp(value):
    if not isinstance(value, dict) or not isinstance(value.get("rgb"), str):
        return None
    strength = value.get("strength")
    if type(strength) in (int, float) and 0 < strength <= 1 and re.fullmatch("[0-9a-f]{3072}", value["rgb"]):
        return dict(rgb=value["rgb"], strength=strength)
    return None


def validate(raw):
    """``{(object key, index_offset, index_count): Component}`` of a sidecar document; unset fields are None.

    A masked entry may set *light_map_mask* or *diffuse_alpha_mask*, with its *mask_offset* in [-1, 1] and
    *mask_width* in (0, 4]; the viewer remaps the light map's red channel (or the diffuse alpha) by them.
    """
    objects = raw.get("objects") if isinstance(raw, dict) else None
    if not isinstance(raw, dict) or type(raw.get("version")) is not int or not isinstance(objects, dict) or (
            (raw.get("format"), raw["version"]) not in ((FORMAT, VERSION), (LEGACY_FORMAT, 1))):
        raise ValueError("Material data is not a supported opacity document.")
    result = {}
    for key, rows in objects.items():
        if not isinstance(key, str) or not isinstance(rows, list):
            raise ValueError("Material objects must map folders to component lists.")
        for row in rows:
            if not isinstance(row, dict) or row.get("blend_mode") not in BLEND_MODES:
                raise ValueError("Material components need a supported blend mode.")
            opacity = _real(row.get("opacity"), 0.0, 1.0, "opacity", True)
            identity = key, _integer(row.get("index_offset")), _integer(row.get("index_count"))
            if identity in result:
                raise ValueError("Material data lists a component twice.")
            if "translucent_mask" in row:
                raise ValueError("Material data names a mask texture file; run the game extraction again.")
            mask_offset = _real(row.get("mask_offset"), -1.0, 1.0, "mask_offset", True)
            mask_width = _real(row.get("mask_width"), 0.0, 4.0, "mask_width", False)
            light_map_mask = row.get("light_map_mask", False)
            diffuse_alpha_mask = row.get("diffuse_alpha_mask", False)
            if type(light_map_mask) is not bool or type(diffuse_alpha_mask) is not bool or (
                    light_map_mask and diffuse_alpha_mask):
                raise ValueError("Material data light_map_mask and diffuse_alpha_mask are exclusive booleans.")
            if (light_map_mask or diffuse_alpha_mask) and (row["blend_mode"] != "masked"
                                                          or mask_offset is None or mask_width is None):
                raise ValueError("Material data light_map_mask and diffuse_alpha_mask need a masked component "
                                 "with mask_offset and mask_width.")
            cutoff = _real(row.get("alpha_cutoff"), 0.0, 1.0, "alpha_cutoff", True)
            if cutoff is not None and (row["blend_mode"] != "masked" or light_map_mask or diffuse_alpha_mask):
                raise ValueError("Alpha cutoffs require a masked component without a see-through mask.")
            depth_write = row.get("depth_write", False)
            if type(depth_write) is not bool or (depth_write and row["blend_mode"] != "translucent"):
                raise ValueError("Material data depth_write is a boolean of a translucent component.")
            result[identity] = Component(
                row["blend_mode"], opacity, light_map_mask, mask_offset, mask_width, diffuse_alpha_mask,
                depth_write, cutoff, _ramp(row.get("shading_ramp")))
            if len(result) > MAX_ENTRIES:
                raise ValueError("Material data lists too many components.")
    return result


def read_document(root, asset_path, *, legacy=False):
    """Read bounded material data through the Asset sandbox. Never fall back on a broken file."""
    directory = paths.safe_asset_dir(root, asset_path) if asset_path else root
    if not directory:
        return None
    filename, fmt, versions, limit = FILENAME, FORMAT, (1, VERSION), MAX_BYTES
    if legacy:
        filename, fmt, versions, limit = LEGACY_FILENAME, LEGACY_FORMAT, (1,), LEGACY_MAX_BYTES
    file = paths.safe_asset_path(directory, filename)
    if not file:
        if os.path.lexists(os.path.join(directory, filename)):
            raise ValueError(f"{filename} could not be read.")
        return None
    try:
        with open(file, "rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError(f"{filename} exceeds the viewer's size limit.")
        value = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError(f"{filename} could not be read.") from error
    if (not isinstance(value, dict) or value.get("format") != fmt
            or type(value.get("version")) is not int or value["version"] not in versions):
        raise ValueError(f"{filename} is not a supported material document.")
    return value


def _resolve_archive_masks(value, result):
    """Repair old diffuse cutoffs in memory using the exact component's native material."""
    from core.games.registry import extraction_profile
    from .material_evidence import material_id

    materials, components = value.get("materials"), value.get("components")
    if (not isinstance(materials, dict) or not isinstance(components, list)
            or len(components) > MAX_ENTRIES or not isinstance(value.get("game"), str)):
        return
    try:
        asset = extraction_profile(value["game"]).asset
    except LookupError:
        return
    rule = asset.unreal_archive.scalar_mask if asset.unreal_archive else None
    if asset.solid_mask_master:
        # NTE exports already marked coverage_resolved can still carry the old diffuse cutoff.
        from .game_extract.materials import MaterialReader
        matches = MaterialReader.snapshot_mask(value.get("unreal"), asset.solid_mask_master)
    elif rule and rule.legacy_textures and "coverage_resolved" not in value:
        def matches(native):
            return rule.matches_instance(native) and rule.solid(native["floats"])
    else:
        return
    bindings = {}
    for row in components:
        if not isinstance(row, dict) or not isinstance(row.get("object"), str):
            continue
        if type(row.get("first_index")) is not int or type(row.get("index_count")) is not int:
            continue
        key = row["object"], row["first_index"], row["index_count"]
        bindings[key] = row.get("material") if key not in bindings else None
    solid = set()
    candidates = {digest for key, digest in bindings.items() if isinstance(digest, str)
                  and key in result and result[key].alpha_cutoff is not None}
    for digest in candidates:
        native = materials.get(digest)
        if not isinstance(native, dict) or native.get("blend") != "BLEND_Masked":
            continue
        try:
            if material_id(native) == digest and matches(native):
                solid.add(digest)
        except (ValueError, RecursionError):
            continue
    for key, digest in bindings.items():
        part = result.get(key)
        if part and part.alpha_cutoff is not None and isinstance(digest, str) and digest in solid:
            result[key] = part._replace(blend_mode="opaque", alpha_cutoff=None)


def read(root, asset_path):
    """Version 1 Materials files held only native evidence and used a separate opacity file."""
    return read_blends(root, asset_path, read_document(root, asset_path))


def read_blends(root, asset_path, value):
    if value is None or value["version"] == 1:
        value = read_document(root, asset_path, legacy=True)
    if value is None:
        return None
    try:
        result = validate(value)
        if value["format"] == FORMAT:
            _resolve_archive_masks(value, result)
        return result
    except ValueError as error:
        filename = LEGACY_FILENAME if value["format"] == LEGACY_FORMAT else FILENAME
        raise ValueError(f"{filename} ignored: {error}") from error


def for_draw(binding, cache):
    """The authored blend a mod draw takes from the Asset component it exactly matches, else None.

    Only a binding proven on component and index range counts; the sidecar is keyed by that range, never
    a name. *cache* maps ``(root, asset)`` to the sidecar read once per load; an unusable sidecar is ignored.
    The result is a plain mapping of ``blend_mode``, ``opacity``, ``depth_write`` when set and, for a masked
    part, ``translucent_mask`` (:func:`mask`).
    """
    if (binding.status, binding.component_status, binding.range_status) != ("exact",) * 3:
        return None
    if not (binding.root and binding.asset):
        return None
    place = binding.root, binding.asset
    if place not in cache:
        try:
            cache[place] = read(*place)
        except ValueError:
            cache[place] = None
    row = (cache[place] or {}).get(
        (object_key(binding.asset, binding.metadata), binding.first_index, binding.index_count))
    if row is None:
        return None
    value = dict(blend_mode=row.blend_mode, opacity=row.opacity)
    if row.shading_ramp:
        value["shading_ramp"] = row.shading_ramp
    if row.alpha_cutoff is not None:
        value["alpha_cutoff"] = row.alpha_cutoff
    if row.depth_write:
        value["depth_write"] = True
    if coverage := mask(row):
        value["translucent_mask"] = coverage
    return value


def mask(row):
    """A component's see-through mask ``{"source", "offset", "width"}``, or None when it has none.

    The source is the texture role whose channel holds it: ``light_map`` (red) or ``diffuse_alpha``."""
    source = "light_map" if row.light_map_mask else "diffuse_alpha" if row.diffuse_alpha_mask else None
    return dict(source=source, offset=row.mask_offset, width=row.mask_width) if source else None
