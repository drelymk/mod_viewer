"""NTE's Unreal package layout and stage hooks for the shared pipeline."""

from . import nte_runtime, pipeline


def _character_root(mesh_package):
    return mesh_package.rsplit("/", 1)[0]


def _animation_root(skeleton):
    return skeleton.rsplit("/", 1)[0] + "/animation"


def _physics_bones(client, skeleton, rig, cancel):
    from . import nte_physics
    return nte_physics.physics_bones(client, skeleton, rig, cancel)


def _extract_props(inputs):
    from . import nte_props
    return nte_props.extract(inputs.client, inputs.rig, inputs.skeleton, inputs.clip_spawns, inputs.library,
                             inputs.cancel, weapon=inputs.weapon)


LAYOUT = pipeline.Layout(game=nte_runtime.EXTRACTION, search_root="Client/Content/Characters/Player",
                         extra_search_roots=("Client/Content/Maps_4N/Characters/Player",),
                         character_root=_character_root, animation_root=_animation_root,
                         shared_layers=False, structural_fallback=False, physics_bones=_physics_bones,
                         extract_props=_extract_props, spawn_props=True, morph_normals=False)
