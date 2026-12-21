"""NTE's Unreal package layout and stage hooks for the shared pipeline."""

from . import nte_runtime, pipeline, runtime


def _character_root(mesh_package):
    return mesh_package.rsplit("/", 1)[0]


def _animation_root(skeleton):
    return skeleton.rsplit("/", 1)[0] + "/animation"


def _physics_bones(client, skeleton, rig, cancel):
    from . import nte_physics
    return nte_physics.physics_bones(client, skeleton, rig, cancel)


def _extract_props(*, client, rig, skeleton, clip_spawns, library, cancel, weapon, **_):
    from . import nte_props
    return nte_props.extract(client, rig, skeleton, clip_spawns, library, cancel, weapon=weapon)


PLAYER_ROOTS = tuple(runtime.VIRTUAL_PREFIX + path for path in nte_runtime.PATHS["player_roots"])
LAYOUT = pipeline.Layout(game=nte_runtime.EXTRACTION, search_root=PLAYER_ROOTS[0],
                         extra_search_roots=PLAYER_ROOTS[1:],
                         character_root=_character_root, animation_root=_animation_root,
                         shared_layers=False, structural_fallback=False, physics_bones=_physics_bones,
                         extract_props=_extract_props, spawn_props=True, morph_normals=False)
