"""Verify re-encoded GIMI BC7 captures while native mip bytes are available."""

import hashlib

from app.assets import material_evidence, texture_match
from core.textures.pipeline import load_texture_image_full
from . import unity_dds
from .runtime import ExtractionCancelled, check_cancelled
from .unity_surface import LIMIT, fingerprint


def _decode(key, data):
    raw = unity_dds.encode(*key[:3], data, srgb=True)
    return load_texture_image_full(raw, source_name="texture.dds")


def _unique(staging, key, candidates):
    wanted = _decode(key, staging.images[key])
    matches = []
    for path, captured in candidates:
        check_cancelled(staging.cancel)
        with open(path, "rb") as stream:
            data = unity_dds.top_mip(stream.read(LIMIT + 1))
        if not data or hashlib.sha256(data).hexdigest() != captured[3]:
            raise ValueError("Captured texture changed during comparison.")
        image = _decode(captured, data)
        if wanted is None or image is None:
            raise ValueError("Incomplete BC7 comparison.")
        quality = texture_match.match_reencoded(wanted, image)
        if quality:
            matches.append((quality, captured[3]))
    exact = [item for item in matches if item[0] == "exact"]
    best = exact or matches
    return best[0][1] if len(best) == 1 else None


def record(staging, component, row, facts):
    native = {name: fingerprint(image) for name, image in facts["textures"].items()
              if image and image["format"] == 25}
    if not native:
        return
    paths = dict.fromkeys((*component.get("primary_candidates", ()), *component.get("surface_candidates", ())))
    for path in paths:
        check_cancelled(staging.cancel)
        if path not in staging.captures:
            staging.captures[path] = material_evidence._fingerprint(path, None)
    captured = {path: staging.captures[path] for path in paths if staging.captures[path]}
    # Reserve exact matches before comparing the remaining images. Budget
    # whole dimension groups so an incomplete comparison never breaks a tie.
    groups = {}
    for name, key in native.items():
        if key not in captured.values() and key in staging.images:
            groups.setdefault(key[:3], {}).setdefault(key, []).append(name)
    for shape, pending in groups.items():
        candidates = [(path, value) for path, value in captured.items()
                      if value[:3] == shape and value not in native.values()]
        pixels = shape[0] * shape[1]
        cost = pixels * len(candidates) * len(pending)
        if not candidates or pixels > 4096 ** 2 or cost > staging.comparison_pixels:
            continue
        staging.comparison_pixels -= cost
        winners = {}
        try:
            for key in pending:
                if digest := _unique(staging, key, candidates):
                    winners.setdefault(digest, []).append(key)
        except ExtractionCancelled:
            raise
        except (OSError, ValueError):
            continue
        for digest, keys in winners.items():
            if len(keys) == 1:
                row.setdefault("bc7_matches", {}).update(dict.fromkeys(pending[keys[0]], digest))
