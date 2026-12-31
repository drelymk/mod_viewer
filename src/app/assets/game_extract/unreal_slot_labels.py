"""Match captured texture slots to the section's game texture parameters."""

import hashlib
import io
import json
from pathlib import Path

import numpy as np
from PIL import Image, JpegImagePlugin

from app.assets import paths, texture_match
from app.assets.texture_rows import canonical_rows
from core.textures.pipeline import load_texture_image_full
from . import runtime, unreal_textures

MAX_TEXTURES = 64
MAX_BYTES = 256 * 1024 * 1024


def _image_signature(image):
    pixels = image.convert("RGBA").tobytes()
    flat = np.frombuffer(pixels, dtype=np.uint8).reshape(-1, 4)
    sample = flat[::max(1, len(flat) // 256)].copy()
    return image.size, hashlib.sha256(pixels).digest(), sample


def _game_image(info):
    size, fmt = (info["width"], info["height"]), info["format"]
    if fmt == "PF_G8":
        return Image.frombytes("L", size, info["data"]).convert("RGBA")
    if fmt in ("PF_B8G8R8A8", "PF_R8G8B8A8"):
        return Image.frombytes("RGBA", size, info["data"], "raw",
                               "BGRA" if fmt == "PF_B8G8R8A8" else "RGBA")
    with Image.open(io.BytesIO(unreal_textures.texture_dds(info, False))) as image:
        return image.convert("RGBA")


def _capture_match(image, file, digest):
    """Compare only channels encoded by the capture, reproducing JPEG quantization."""
    with Image.open(file) as capture:
        if capture.format == "PNG":
            if "A" in capture.getbands() or "transparency" in capture.info:
                return None  # Full RGBA equality was already checked.
            projected = image.convert("RGB")
        elif capture.format == "JPEG" and capture.mode in ("L", "RGB"):
            encoded = io.BytesIO()
            image.convert(capture.mode).save(encoded, "JPEG", qtables=capture.quantization,
                                             subsampling=JpegImagePlugin.get_sampling(capture))
            encoded.seek(0)
            with Image.open(encoded) as decoded:
                projected = decoded.convert("RGB")
        else:
            return None
    return "encoded" if hashlib.sha256(projected.convert("RGBA").tobytes()).digest() == digest else None


def _compare(info, uses, slots, signatures, matches):
    matched = set()
    image = _game_image(info)
    size, digest, sample = _image_signature(image)
    quality = {}
    bc7 = info["format"] == "PF_BC7"
    limit = texture_match.NEAR_MAX_LEVELS if bc7 else texture_match.NEAR_LEVELS
    compare = texture_match.match_reencoded if bc7 else texture_match.match
    for index, name in uses:
        for row, file in slots.get(index, []):
            dim, captured_digest, captured_sample = signatures[file]
            if dim != size:
                continue
            match = None
            if captured_digest == digest:
                match = "encoded" if file.lower().endswith((".jpg", ".jpeg", ".png")) else "exact"
            elif file.lower().endswith((".jpg", ".jpeg", ".png")):
                if file not in quality:
                    quality[file] = _capture_match(image, file, captured_digest)
                match = quality[file]
            elif np.max(np.abs(captured_sample.astype(np.int16) - sample.astype(np.int16))) <= limit:
                # Samples only reject candidates. Confirm every channel of every pixel.
                if file not in quality:
                    quality[file] = compare(image, load_texture_image_full(file))
                match = quality[file]
            if match:
                matched.add(index)
                matches.setdefault((index, row[0], row[3], row[2]), []).append(dict(name=name, match=match))
    return matched


def collect(client, asset, captured, fingerprints, parameters, cancel, *, reader=None, compare_uhd=False):
    """Return slot annotations by captured index and a list of incomplete reads.

    Compare only the proven component's own material parameters. Exact pixels win
    over the bounded re-encoding tolerance. Ambiguous names are retained for staging.
    """
    asset = Path(asset)
    digests = {Path(file).resolve(): digest for file, digest in fingerprints.items()}
    documents, signatures, slots, requests, labels, warnings = {}, {}, {}, {}, {}, []
    for index, params in parameters.items():
        runtime.check_cancelled(cancel)
        component = captured[index]
        folder = component["object"]
        if folder not in documents:
            file = paths.safe_asset_path(str(asset), str(Path(folder) / "Metadata.json"))
            if not file:
                continue
            data = Path(file).read_bytes()
            if digests.get(Path(file).resolve()) != hashlib.sha256(data).hexdigest():
                raise ValueError("The Asset changed during extraction. Reload it and retry.")
            documents[folder] = json.loads(data.decode("utf-8-sig"))
        try:
            entry = documents[folder]["components"][component["component_ordinal"]]
            groups = entry.get("texture_hashes") or []
            rows = canonical_rows(groups[0] if groups else [])
        except (KeyError, IndexError, TypeError, AttributeError):
            continue
        labels[index] = []
        for row in rows:
            if not row[0].startswith("TextureSlot") or not isinstance(row[3], str):
                continue
            file = paths.safe_asset_path(str(asset), str(Path(folder) / row[3]))
            if not file:
                continue
            if file not in signatures:
                image = load_texture_image_full(file)
                signatures[file] = _image_signature(image) if image else None
            if signatures[file] is not None:
                slots.setdefault(index, []).append((row, file))
        if index not in slots:
            continue
        for name, package in params.items():
            if isinstance(name, str) and isinstance(package, str):
                requests.setdefault(package, []).append((index, name))

    reader = reader or unreal_textures.TextureReader(client, cancel)
    cached = {package for _, package in reader.cache}
    total, count, unread = 0, 0, 0
    matches, compared, retries = {}, set(), {}
    for package in sorted(requests, key=lambda key: key not in cached):
        uses = requests[package]
        runtime.check_cancelled(cancel)
        if (count >= MAX_TEXTURES or total >= MAX_BYTES
                or package not in cached and reader.reads + len(unreal_textures.TIERS) > unreal_textures.MAX_TEXTURE_READS):
            warnings.append("Texture slot matching reached its read budget.")
            break
        count += 1
        try:
            info = next((value for tier in unreal_textures.TIERS if (value := reader.read(tier, package))), None)
            if not info:
                unread += 1
                continue
            total += len(info["data"])
            if total > MAX_BYTES:
                warnings.append("Texture slot matching reached its byte budget.")
                break
            matched = _compare(info, uses, slots, signatures, matches)
            pending = [(index, name) for index, name in uses if index not in matched]
            if compare_uhd and pending and reader.cache.get(("HD", package)) is info:
                retries[package] = pending
            compared.add(package)
        except runtime.ExtractionCancelled:
            raise
        except (ValueError, OSError, NotImplementedError, OverflowError, Image.DecompressionBombError):
            unread += 1
            continue
        finally:
            for tier in unreal_textures.TIERS:
                if tier == "UHD" and package in retries:
                    continue
                reader.cache.pop((tier, package), None)
    # Spend only the remaining budget on alternate encodings of unmatched captures.
    incomplete = {index for package, uses in requests.items() if package not in compared for index, _ in uses}
    skipped = False
    for package, uses in retries.items():
        runtime.check_cancelled(cancel)
        try:
            if (count >= MAX_TEXTURES or total >= MAX_BYTES
                    or ("UHD", package) not in reader.cache and reader.reads >= unreal_textures.MAX_TEXTURE_READS):
                skipped = True
                incomplete.update(index for index, _ in uses)
                continue
            count += 1
            alternate = reader.read("UHD", package)
            if alternate:
                total += len(alternate["data"])
                if total > MAX_BYTES:
                    skipped = True
                    incomplete.update(index for index, _ in uses)
                    continue
                _compare(alternate, uses, slots, signatures, matches)
        except runtime.ExtractionCancelled:
            raise
        except (ValueError, OSError, NotImplementedError, OverflowError, Image.DecompressionBombError):
            incomplete.update(index for index, _ in uses)
            unread += 1
        finally:
            reader.cache.pop(("UHD", package), None)
    if skipped:
        warnings.append("Texture slot matching reached its alternate tier budget.")
    # An unread candidate could match the same slot. Never publish a partial
    # comparison as a unique binding, including when the read budget is hit.
    for (index, slot, file, digest), found in matches.items():
        if index in incomplete:
            continue
        exact = [item for item in found if item["match"] == "exact"]
        labels[index].append(dict(slot=slot, file=file, hash=digest, parameters=sorted(
            exact or found, key=lambda item: item["name"])))
    if unread:
        warnings.append(f"{unread} game textures could not be compared with captured slots.")
    return labels, warnings
