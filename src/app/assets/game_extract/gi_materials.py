"""GIMI material evidence for proven native sections."""

from . import gi_index, gi_opacity, gi_runtime, unity_index, unity_materials


def extract(client, index, chosen, captured, routed, output, cancel):
    return unity_materials.extract(
        client, index, chosen, captured, output, cancel,
        rows_for=lambda _reader, native: routed.get(unity_index.identity(native["row"]), ()),
        facts_for=gi_opacity.material_facts, compare=gi_opacity.COMPARE,
        runtime=gi_runtime, fingerprint=gi_index.fingerprint)
