"""Component blend of a ZZZ Asset, read from its game renderers' materials.

The character shader draws an opaque or cutout part with the blend factors ``_SrcBlend`` One and ``_DstBlend``
Zero, and a see-through part (the ``_T`` materials, the face layers) with One and OneMinusSrcAlpha. The part's
alpha then is the texture alpha (the diffuse's), which the viewer already multiplies into translucent
components; the material has no opacity scalar. These materials set ``_ZWrite``: a blended part that writes
depth (1) sorts by depth like an opaque one, which the face layers (skin, eye whites, irises, a few millimetres
apart) need, so the component records ``depth_write``; 0 is a blend that never hides what is behind it. Other
blend factors, or a blended material with no ``_ZWrite`` of 0 or 1, are not modeled and are reported instead
of recorded. A character's prefabs (world, UI, effect variants) each carry their own copies of a material and
every renderer must agree, as must a material's copies on its blend factors and ``_ZWrite``; unrelated floats
may differ between copies. The renderer and extra-pass rules are shared (:mod:`unity_opacity`).
"""

import json

from . import unity_materials, zzz_index, zzz_runtime
from .unity_index import identity

# UnityEngine.Rendering.BlendMode values.
ZERO, ONE, ONE_MINUS_SRC_ALPHA = 0.0, 1.0, 10.0
SRC = zzz_runtime.MATERIALS["blend_source"]
DST = zzz_runtime.MATERIALS["blend_destination"]
DEPTH_WRITE = zzz_runtime.MATERIALS["depth_write"]


def material_facts(floats):
    """``(blend mode, None, depth write)`` of a material's float properties; raises ValueError for blend factors
    or a blended material's depth write not modeled."""
    blend = floats.get(SRC), floats.get(DST)
    if blend == (ONE, ZERO):
        return "opaque", None, False
    if blend == (ONE, ONE_MINUS_SRC_ALPHA):
        if floats.get(DEPTH_WRITE) not in (0.0, 1.0):
            raise ValueError("The material's depth write is not modeled.")
        return "translucent", None, floats[DEPTH_WRITE] == 1.0
    raise ValueError("The material's blend factors are not modeled.")


def blend_signature(material):
    """What copies of one material must agree on: its blend factors, and the depth write of a blended one."""
    floats = material.get("floats")
    floats = floats if isinstance(floats, dict) else {}
    blended = floats.get(DST) == ONE_MINUS_SRC_ALPHA
    return json.dumps([floats.get(SRC), floats.get(DST), floats.get(DEPTH_WRITE) if blended else None])


def extract(client, index, chosen, captured, output, cancel):
    return unity_materials.extract(
        client, index, chosen, captured, output, cancel,
        rows_for=lambda reader, native: reader.routed(chosen, native["mesh"], identity(native["row"])),
        facts_for=material_facts, compare=blend_signature, runtime=zzz_runtime, fingerprint=zzz_index.fingerprint,
        intersect=True)
