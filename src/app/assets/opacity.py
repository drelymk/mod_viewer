"""Authored component blend mode and opacity: the ``Opacity.json`` sidecar of an extracted Asset.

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
from typing import NamedTuple, Optional

from . import paths


FILENAME = "Opacity.json"
FORMAT = "mod-viewer-opacity"
BLEND_MODES = ("opaque", "masked", "translucent")
MAX_BYTES = 4 * 1024 * 1024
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


def entry(index_offset, index_count, blend, opacity=None, material=None,
          light_map_mask=False, mask_offset=None, mask_width=None, diffuse_alpha_mask=False, depth_write=False):
    """One component's record; the optional fields are omitted when unknown."""
    value = dict(index_offset=index_offset, index_count=index_count, blend_mode=blend)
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
    return dict(format=FORMAT, version=1, objects={key: rows for key, rows in sorted(objects.items()) if rows})


def write(directory, objects):
    """Write the sidecar into *directory* when any component was recorded; returns whether a file was written."""
    value = document(objects)
    if not value["objects"]:
        return False
    data = (json.dumps(value, indent=2) + "\n").encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ValueError("Generated opacity metadata exceeds the viewer's size limit.")
    with open(os.path.join(directory, FILENAME), "wb") as stream:
        stream.write(data)
    return True


def _integer(value):
    if type(value) is not int or value < 0:
        raise ValueError("Opacity.json has an invalid index range.")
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
        raise ValueError(f"Opacity.json {field} must be a number in "
                         f"{'[' if inclusive_low else '('}{low:g}, {high:g}].")
    return float(value)


def validate(raw):
    """``{(object key, index_offset, index_count): Component}`` of a sidecar document; unset fields are None.

    A masked entry may set *light_map_mask* or *diffuse_alpha_mask*, with its *mask_offset* in [-1, 1] and
    *mask_width* in (0, 4]; the viewer remaps the light map's red channel (or the diffuse alpha) by them.
    """
    objects = raw.get("objects") if isinstance(raw, dict) else None
    if not isinstance(raw, dict) or raw.get("format") != FORMAT or raw.get("version") != 1 or not isinstance(objects, dict):
        raise ValueError("Opacity.json is not a supported opacity document.")
    result = {}
    for key, rows in objects.items():
        if not isinstance(key, str) or not isinstance(rows, list):
            raise ValueError("Opacity.json objects must map folders to component lists.")
        for row in rows:
            if not isinstance(row, dict) or row.get("blend_mode") not in BLEND_MODES:
                raise ValueError("Opacity.json components need a supported blend mode.")
            opacity = _real(row.get("opacity"), 0.0, 1.0, "opacity", True)
            identity = key, _integer(row.get("index_offset")), _integer(row.get("index_count"))
            if identity in result:
                raise ValueError("Opacity.json lists a component twice.")
            if "translucent_mask" in row:
                raise ValueError("Opacity.json names a mask texture file; run the game extraction again.")
            mask_offset = _real(row.get("mask_offset"), -1.0, 1.0, "mask_offset", True)
            mask_width = _real(row.get("mask_width"), 0.0, 4.0, "mask_width", False)
            light_map_mask = row.get("light_map_mask", False)
            diffuse_alpha_mask = row.get("diffuse_alpha_mask", False)
            if type(light_map_mask) is not bool or type(diffuse_alpha_mask) is not bool or (
                    light_map_mask and diffuse_alpha_mask):
                raise ValueError("Opacity.json light_map_mask and diffuse_alpha_mask are exclusive booleans.")
            if (light_map_mask or diffuse_alpha_mask) and (row["blend_mode"] != "masked"
                                                          or mask_offset is None or mask_width is None):
                raise ValueError("Opacity.json light_map_mask and diffuse_alpha_mask need a masked component "
                                 "with mask_offset and mask_width.")
            depth_write = row.get("depth_write", False)
            if type(depth_write) is not bool or (depth_write and row["blend_mode"] != "translucent"):
                raise ValueError("Opacity.json depth_write is a boolean of a translucent component.")
            result[identity] = Component(
                row["blend_mode"], opacity, light_map_mask, mask_offset, mask_width, diffuse_alpha_mask, depth_write)
            if len(result) > MAX_ENTRIES:
                raise ValueError("Opacity.json lists too many components.")
    return result


def read(root, asset_path):
    """The validated sidecar of an Asset folder, or None when it has none. Raises ValueError when it is unusable."""
    directory = paths.safe_asset_dir(root, asset_path) if asset_path else root
    file = paths.safe_asset_path(directory, FILENAME) if directory else None
    if not file:
        return None
    try:
        if os.path.getsize(file) > MAX_BYTES:
            raise ValueError("Opacity.json exceeds the viewer's size limit.")
        with open(file, encoding="utf-8-sig") as stream:
            return validate(json.load(stream))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("Opacity.json could not be read.") from error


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
    if row.depth_write:
        value["depth_write"] = True
    if mask(row):
        value["translucent_mask"] = mask(row)
    return value


def mask(row):
    """A component's see-through mask ``{"source", "offset", "width"}``, or None when it has none.

    The source is the texture role whose channel holds it: ``light_map`` (red) or ``diffuse_alpha``."""
    source = "light_map" if row.light_map_mask else "diffuse_alpha" if row.diffuse_alpha_mask else None
    return dict(source=source, offset=row.mask_offset, width=row.mask_width) if source else None
