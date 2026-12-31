"""Bounded alternatives from the mod-only mount and linked Asset components."""

import mmap
import tempfile

from . import native
from .package_similarity import tokens
from .runtime import ExtractionCancelled, MAX_EXPORT_BYTES, MAX_WORK_BYTES, VIRTUAL_PREFIX, check_cancelled
from .unreal_textures import MAX_TEXTURE_BYTES, MAX_TEXTURE_READS, texture_dds

_COLOR = {"d", "dif", "diff", "diffuse", "albedo", "basecolor", "basecolour", "color", "colour", "bc"}
_NORMAL = {"n", "nm", "nrm", "normal", "normalmap"}
_DATA = {"m", "mask", "masks", "id", "orm", "rma", "mra", "arm", "ao", "roughness", "metallic",
         "metalness", "specular", "spec", "opacity", "alpha", "emissive", "emission", "height", "packed"}


def hint(package, info):
    words = [word for word in tokens(package) if word.isalpha()]
    suffix = words[-1] if words else ""
    if suffix in {"map", "texture", "k"} and len(words) > 1:
        suffix = words[-2]
    compression = info.get("compression")
    if compression == "TC_Normalmap":
        return "normal"
    if compression in ("TC_Masks", "TC_Alpha", "TC_Grayscale") or info["format"] == "PF_BC4":
        return "mask"
    if "normalmap" in info.get("group", "").casefold():
        return "normal"
    if suffix in _DATA:
        return "mask"
    if suffix in _NORMAL or info["format"] == "PF_BC5":
        return "normal"
    if suffix in _COLOR:
        return "color"
    return "srgb" if info["srgb"] else "linear"


def _backed_dds(data):
    # The mapping owns the file after close, including across cache hits and in-flight responses.
    with tempfile.TemporaryFile() as stream:
        stream.write(data)
        stream.flush()
        return mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)


def discover(state, job, geometry, entries, published, original, suggestions=None):
    from .package_matching import match

    # A mod replacement can hide the original DDS. Keep it selectable without changing precedence.
    assets = {texture.key: texture for parts in original.parts.values() for part in parts
              for role, texture in part.textures.items() if role in ("diffuse", "normal_map")
              and texture.key.casefold() not in published and str(texture.path).lower().endswith(".dds")}
    complete = True
    try:
        packages = state.client.search("", "Texture2D", VIRTUAL_PREFIX.rstrip("/"))
    except ExtractionCancelled:
        raise
    except (ValueError, OSError):
        job.warning("texture_error", "Could not list embedded textures.")
        packages, complete = [], False
    packages = [path for path in packages if path.casefold() not in published]
    result = []
    resident = total = skipped = 0
    # Discover the complete list first. The RAM limit controls storage, never which roles are visible.
    sources = [*packages, *assets]
    for index, package in enumerate(sources):
        check_cancelled(job.cancel)
        if index >= MAX_TEXTURE_READS or total >= MAX_WORK_BYTES:
            skipped += len(sources) - index
            break
        try:
            if package in assets:
                texture = assets[package]
                data = native.read_limited(texture.path, MAX_EXPORT_BYTES, "Asset texture")
                role, kind = texture.role, "resolved"
            else:
                info = state.texture(package)
                if max(info["width"], info["height"]) > 8192:
                    skipped += 1
                    continue
                kind = hint(package, info)
                normal = kind == "normal" and info["format"] == "PF_BC5" and not info["srgb"]
                role = "normal_map" if normal else "diffuse"
                data = texture_dds(info, info["srgb"])
            if total + len(data) > MAX_WORK_BYTES:
                skipped += 1
                continue
            if resident + len(data) > MAX_TEXTURE_BYTES:
                data = _backed_dds(data)
            else:
                resident += len(data)
            total += len(data)
            result.append((package, data, role, kind))
        except ExtractionCancelled:
            raise
        except (ValueError, OSError):
            skipped += 1
        finally:
            state.textures.pop((package, None), None)
            info = data = None
    if skipped:
        job.warning("texture_error", f"Skipped {skipped} unsupported or over-budget texture choices.")
    return tuple(result), match(geometry, entries, result, job.cancel, suggestions) if complete and not skipped else {}
