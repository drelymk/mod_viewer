"""Neverness To Everness character Assets built from the game archives.

NTE's own rules pick a character's meshes (its player roots and ``skin`` meshes); the shared
builder (``archive_assets``) writes them. Its materials bind ``BaseColor`` and an ``Opacity`` scalar.
"""

from app.assets.index.index import MAX_CHARACTER_MESHES, MAX_CHARACTERS
from . import archive_assets, nte_runtime
# Re-exported: the section rules are shared with every archive game.
from .archive_assets import alpha_block, bc3_reaches, skip_reason  # noqa: F401
from .materials import blend_mode  # noqa: F401
from .nte_layout import LAYOUT
from .runtime import check_cancelled


PLAYER_ROOT = LAYOUT.search_root
# Character folders live under either root (many outfits ship in the second); a folder name is the character id.
PLAYER_ROOTS = (PLAYER_ROOT, *LAYOUT.extra_search_roots)
DIFFUSE_PARAMETER = nte_runtime.MATERIALS["diffuse_parameter"]
OPACITY_SCALAR = nte_runtime.MATERIALS["opacity_scalar"]


def _skin_meshes(client, under):
    """The folder's top-level ``skin`` meshes; a folder without one (some outfits name the body mesh after the
    folder alone) offers every top-level skeletal mesh instead, so beside-skin props never join a skinned body."""
    meshes = client.search("skin", "SkeletalMesh", under, recursive=False) or client.search("", "SkeletalMesh", under, recursive=False)
    return sorted(set(meshes))[:MAX_CHARACTER_MESHES]


class AmbiguousCharacter(ValueError):
    pass


def _character_meshes(client, character, roots=PLAYER_ROOTS):
    """The meshes of the character folder *character*, from the one player root that holds meshes for it.

    A folder name with meshes under more than one root names two characters; it is refused, not guessed."""
    found = [meshes for root in roots if (meshes := _skin_meshes(client, f"{root}/{character}"))]
    if len(found) > 1:
        raise AmbiguousCharacter("This character folder exists in more than one game folder.")
    return found[0] if found else []


def list_characters(client, cancel):
    """The character folders under the player roots that hold skin meshes: ``[{"id", "meshes"}]``.

    Game paths compare case-insensitively, so folder names do too; an ambiguous name is left out."""
    roots = {}
    for root in PLAYER_ROOTS:
        for name in client.folders(root):
            roots.setdefault(name.casefold(), (name, []))[1].append(root)
    characters = []
    for name, held in roots.values():
        check_cancelled(cancel)
        try:
            meshes = _character_meshes(client, name, held)
        except AmbiguousCharacter:
            continue
        if meshes:
            characters.append({"id": name, "meshes": meshes})
    return sorted(characters, key=lambda item: item["id"])[:MAX_CHARACTERS]

class _State(archive_assets._State):
    """Shared builder state configured for NTE's package previews and props."""

    def __init__(self, client, character, cancel):
        super().__init__(client, character, cancel, nte_runtime.EXTRACTION, DIFFUSE_PARAMETER, OPACITY_SCALAR)


def build_asset(client, character, payload_dir, cancel):
    """Write one object folder per skeletal mesh of *character* into *payload_dir* (the Asset root).

    Returns the report dict, which is also written as ``extraction_report.json`` in that folder."""
    if not isinstance(character, str) or not character or "/" in character or "\\" in character or character in (".", ".."):
        raise ValueError("Choose a character from the game list.")
    return archive_assets.build_asset(client, character, _character_meshes(client, character), payload_dir, cancel,
                                      game=nte_runtime.EXTRACTION, report_format="mod-viewer-nte-asset",
                                      base_color=DIFFUSE_PARAMETER, opacity_scalar=OPACITY_SCALAR)
