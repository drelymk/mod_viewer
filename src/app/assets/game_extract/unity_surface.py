"""Optional Unity auxiliary images, staged only after native section agreement."""

import hashlib
from pathlib import Path

from app.assets import material_evidence
from . import unity_dds
from .runtime import check_cancelled

CAPS = ("_MatCapTex", "_MatCapTex2", "_MatCapTex3", "_MatCapTex4", "_MatCapTex5")
# Packed atlas inputs belong to the Unity surface extraction format.
ATLAS_PACKED_FIELDS = {"light_map_key": "_OtherDataTex", "material_map_key": "_OtherDataTex2"}
# These are auxiliary preview inputs only.  Primary paint and packed maps stay
# in their normal role bindings and are never discovered from this list.
SLOTS = (*CAPS, "_EyeColorMap", "_MTMap", "_PackedShadowRampTex", "_StockingsDetailTex")
LIMIT = 64 * 1024 * 1024


def fingerprint(image):
    return image["width"], image["height"], image["format"], image["sha256"]


def filename(digest):
    return f"UnitySurface-{digest}.dds"


class Staging:
    def __init__(self, output, cancel, *, compare_bc7=False):
        self.compare_bc7 = compare_bc7
        self.comparison_pixels = 64 * 1024 * 1024
        self.output = Path(output) / "AssetFiles"
        self.cancel = cancel
        self.images = {}
        self.captures = {}
        self.files = {}
        self.digests = {}
        self.remaining = LIMIT
        self.report = []
        self.texture_failures = []

    def remember(self, descriptor, data):
        # Reference the reader's cached mip without copying or hashing it again.
        if len(data) < LIMIT:
            self.images[fingerprint(descriptor)] = data

    def _stage(self, name, key, row):
        if key not in self.images:
            return "missing"
        srgb = name != "_MTMap"
        if (key, srgb) in self.digests:
            row.setdefault("surface_maps", {})[name] = self.digests[key, srgb]
            return "staged"
        try:
            data = unity_dds.encode(*key[:3], self.images[key], srgb=srgb)
        except ValueError:
            return "unsupported"
        digest = hashlib.sha256(data).hexdigest()
        if digest not in self.files:
            if len(data) > self.remaining:
                return "budget"
            self.remaining -= len(data)
            self.files[digest] = data
        self.digests[key, srgb] = digest
        row.setdefault("surface_maps", {})[name] = digest
        return "staged"

    def plan(self, component, row, facts):
        if self.compare_bc7:
            from . import gi_texture_match
            gi_texture_match.record(self, component, row, facts)
        for name in SLOTS:
            if name == "_MTMap":
                if facts["floats"].get("_MetalMaterial") != 1:
                    continue
            elif name == "_PackedShadowRampTex":
                if facts["floats"].get("_UseShadowRamp") != 1:
                    continue
            elif name == "_StockingsDetailTex":
                if facts["floats"].get("_UseCharacterStockings") != 1:
                    continue
            elif name not in facts["textures"]:
                continue
            if name in CAPS and facts["floats"].get("_MatCap") != 1:
                continue
            image = facts["textures"].get(name)
            status = "missing"
            if image:
                key = fingerprint(image)
                matches = []
                for path in component.get("surface_candidates", ()):
                    check_cancelled(self.cancel)
                    if path not in self.captures:
                        self.captures[path] = material_evidence._fingerprint(path, None)
                    if material_evidence.matches_capture(row, name, key, self.captures[path]):
                        matches.append(path)
                status = "captured" if len(matches) == 1 else self._stage(name, key, row)
                if len(matches) > 1:
                    status = "ambiguous-" + status
            self.report.append(dict(object=row["object"], first_index=row["first_index"], slot=name, status=status))

    def publish(self):
        for digest, data in self.files.items():
            check_cancelled(self.cancel)
            self.output.mkdir(exist_ok=True)
            (self.output / filename(digest)).write_bytes(data)
