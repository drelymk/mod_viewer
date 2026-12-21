"""WuWa's Unreal package layout and stage hooks for the shared pipeline."""

from core.games.registry import extraction_profile
from . import pipeline, runtime


def _character_root(mesh_package):
    parts = mesh_package.split("/")
    role = parts.index(pipeline.ROLE_ROOT.rsplit("/", 1)[-1])
    return "/".join(parts[:role + 3])


def _extract_props(*, client, root, record, captured, palettes, mesh_package, mesh_document, rig, own_clips,
                   clip_effects, library, cancel, shown, placed, windows, **_):
    from . import wuwa_props
    return wuwa_props.extract(client, root, record, captured, palettes, mesh_package, mesh_document, rig, own_clips,
                              clip_effects, library, cancel, shown=shown, placed=placed, windows=windows)


LAYOUT = pipeline.Layout(game=runtime.EXTRACTION, search_root=pipeline.ROLE_ROOT, character_root=_character_root,
                         animation_root=None, extract_props=_extract_props, shared_layers=True, structural_fallback=True,
                         companions=lambda client, root: client.search(root.rsplit("/", 1)[-1], "SkeletalMesh",
                                                                      pipeline.CHARACTER_ROOT),
                         **extraction_profile(runtime.EXTRACTION).asset.extraction_materials)
