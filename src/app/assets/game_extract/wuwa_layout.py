"""WuWa's Unreal package layout and stage hooks for the shared pipeline."""

from . import pipeline, runtime


def _character_root(mesh_package):
    parts = mesh_package.split("/")
    role = parts.index("Role")
    return "/".join(parts[:role + 3])


def _extract_props(inputs):
    from . import wuwa_props
    return wuwa_props.extract(
        inputs.client, inputs.root, inputs.record, inputs.captured, inputs.palettes, inputs.mesh_package,
        inputs.mesh_document, inputs.rig, inputs.own_clips, inputs.clip_effects, inputs.library, inputs.cancel,
        shown=inputs.shown, placed=inputs.placed, windows=inputs.windows)


LAYOUT = pipeline.Layout(game=runtime.EXTRACTION, search_root=pipeline.ROLE_ROOT, character_root=_character_root,
                         animation_root=None, extract_props=_extract_props, shared_layers=True, structural_fallback=True,
                         opacity_scalar="OpacityIntensity", diffuse_parameter="MainTex",
                         translucent_switch="UseTranslucent", translucent_mask_parameter="TypeMask")
