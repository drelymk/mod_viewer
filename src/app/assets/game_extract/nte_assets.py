"""Neverness To Everness character Assets built from the game archives.

NTE's own rules pick a character's meshes (its player roots and ``skin`` meshes); the shared
builder (``archive_assets``) writes them. The profile identifies base color, tangent normals and opacity.
"""

from . import archive_assets, nte_runtime
from .nte_layout import LAYOUT


PLAYER_ROOT = LAYOUT.search_root
# Character folders live under either root (many outfits ship in the second); a folder name is the character id.
PLAYER_ROOTS = (PLAYER_ROOT, *LAYOUT.extra_search_roots)
DIFFUSE_PARAMETER = nte_runtime.MATERIALS["diffuse_parameter"]
OPACITY_SCALAR = nte_runtime.MATERIALS["opacity_scalar"]
NORMAL_PARAMETER = nte_runtime.MATERIALS["normal_parameter"]


def _skin_meshes(client, root, character):
    """The folder's top-level ``skin`` meshes; a folder without one (some outfits name the body mesh after the
    folder alone) offers every top-level skeletal mesh instead, so beside-skin props never join a skinned body."""
    under = f"{root}/{character}"
    meshes = client.search("skin", "SkeletalMesh", under, recursive=False) or client.search("", "SkeletalMesh", under, recursive=False)
    return sorted(set(meshes))[:archive_assets.MAX_CHARACTER_MESHES]


def character_meshes(client, character):
    return archive_assets.character_meshes(client, character, PLAYER_ROOTS, _skin_meshes)


def list_characters(client, cancel):
    return archive_assets.list_characters(client, cancel, PLAYER_ROOTS, _skin_meshes)


def preview_state(client, character, cancel):
    return archive_assets.AssetState(client, character, cancel, nte_runtime.EXTRACTION, DIFFUSE_PARAMETER, OPACITY_SCALAR,
                                     normal_parameter=NORMAL_PARAMETER)


def build_asset(client, character, payload_dir, cancel):
    """Write one object folder per skeletal mesh of *character* into *payload_dir* (the Asset root).

    Returns the report dict, which is also written as ``extraction_report.json`` in that folder."""
    archive_assets.check_character(character)
    return archive_assets.build_asset(client, character, character_meshes(client, character), payload_dir, cancel,
                                      game=nte_runtime.EXTRACTION, report_format="mod-viewer-nte-asset",
                                      base_color=DIFFUSE_PARAMETER, opacity_scalar=OPACITY_SCALAR, normal_parameter=NORMAL_PARAMETER)
