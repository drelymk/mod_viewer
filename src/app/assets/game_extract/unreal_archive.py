"""Profile-driven adapter for Unreal games whose Assets are built straight from their archives.

A game profile with an ``asset.unreal_archive`` block (``core.games.registry.ArchiveSpec``) gets
this adapter for its own extraction id: the archive layout, where characters and their meshes and
clips live, which mesh carries the rig and which material parameters to read all come from that
block. Nothing here names a game. Like NTE, the game folder and AES key (and a mappings file when
the profile asks for one) are a per-game source saved with the Asset Folder, and there is no game
index: listing characters is the only discovery step, stored in the Asset Folder's index.
"""

from app.assets.index.index import MAX_CHARACTER_MESHES, MAX_CHARACTERS
from app.settings import game_folders
from core.games.registry import extraction_profile
from . import archive_assets, archive_runtime, native, pipeline, runtime, skin_reuse
from .runtime import check_cancelled


REPORT_FORMAT = "mod-viewer-archive-asset"


class AmbiguousCharacter(ValueError):
    pass


class Adapter:
    """The extraction adapter of the profile whose ``asset.extraction`` is *extraction*."""

    game_source = True
    capture = staticmethod(native.capture)

    def __init__(self, extraction):
        self.EXTRACTION = extraction

    # Profiles are looked up on every use: they are the single source of these values.
    @property
    def _profile(self):
        return extraction_profile(self.EXTRACTION)

    @property
    def spec(self):
        return self._profile.asset.unreal_archive

    @property
    def label(self):
        return self._profile.label

    def validate_folder(self, folder):
        return archive_runtime.find_root(folder, self.spec, self.label)

    @staticmethod
    def index_status(folder):
        return {"state": "unsupported", "meshes": 0}

    @staticmethod
    def remove_index(folder):
        return None

    @staticmethod
    def ensure_index(client, folder, progress, cancel):
        return None

    def open_client(self, folder, work, cancel):
        """A session for the game folder *folder* with the key (and mappings) saved for this game."""
        source = game_folders.load_game_source(self._profile.asset_type)
        return self.open_source_client(dict(source, path=folder), work, cancel)

    def open_source_client(self, source, work, cancel):
        """A session for an explicit, already validated ``{"path", "key", "mappings"}`` source."""
        return archive_runtime.Client(runtime.ensure_runtime(cancel), source["path"], self.spec, self.label,
                                      source["key"], source.get("mappings"), work, cancel)

    # ---- characters ----

    def _folder_meshes(self, client, folder):
        """The meshes directly in *folder* that the profile does not exclude."""
        exclude = self.spec.exclude_meshes
        meshes = client.search("", "SkeletalMesh", folder, recursive=False)
        return sorted({mesh for mesh in meshes if not (exclude and exclude.search(mesh.rsplit("/", 1)[-1]))})[:MAX_CHARACTER_MESHES]

    def character_meshes(self, client, character, roots=None):
        """The meshes of *character* from the one character root that holds meshes for it.

        A folder name with meshes under more than one root names two characters; it is refused, not guessed."""
        spec = self.spec
        found = [meshes for root in (roots or spec.character_roots)
                 if (meshes := self._folder_meshes(client, f"{root}/{spec.folder(spec.character_meshes, character)}"))]
        if len(found) > 1:
            raise AmbiguousCharacter("This character folder exists in more than one game folder.")
        return found[0] if found else []

    def list_characters(self, client, cancel):
        """The character folders under the profile's roots that hold meshes: ``[{"id", "meshes"}]``.

        Game paths compare case-insensitively, so folder names do too; an ambiguous name is left out."""
        roots = {}
        for root in self.spec.character_roots:
            for name in client.folders(root):
                roots.setdefault(name.casefold(), (name, []))[1].append(root)
        characters = []
        for name, held in roots.values():
            check_cancelled(cancel)
            try:
                meshes = self.character_meshes(client, name, held)
            except AmbiguousCharacter:
                continue
            if meshes:
                characters.append({"id": name, "meshes": meshes})
        return sorted(characters, key=lambda item: item["id"])[:MAX_CHARACTERS]

    def build_asset(self, client, character, payload_dir, cancel):
        """Write one object folder per mesh of *character* into *payload_dir* (the Asset root)."""
        _check_character(character)
        spec = self.spec
        return archive_assets.build_asset(client, character, self.character_meshes(client, character), payload_dir, cancel,
                                          game=self.EXTRACTION, report_format=REPORT_FORMAT,
                                          base_color=spec.base_color_parameter, opacity_scalar=spec.opacity_scalar)

    # ---- rig and clips ----

    def recorded_character(self, root, record):
        """The character id build_asset recorded in this Asset's metadata, or None."""
        return archive_assets.recorded_character(root, record, self.EXTRACTION)

    def layout(self, character):
        """The pipeline layout of *character*: its clips are under the profile's animation root."""
        spec = self.spec
        animation_root = spec.folder(spec.animation_root, character)
        return pipeline.Layout(
            game=self.EXTRACTION, search_root=spec.character_roots[0], extra_search_roots=spec.character_roots[1:],
            character_root=lambda mesh: mesh.rsplit("/", 1)[0], animation_root=lambda skeleton: animation_root,
            props=False, shared_layers=False, structural_fallback=False,
            # Leftover parts are proven against the other meshes of the rig mesh's own folder.
            companions=lambda folder: ("", folder), companion_rest=spec.companion_rest)

    def build(self, client, root, record, output, query, progress, cancel, index=None):
        character = self.recorded_character(root, record)
        if not character:
            raise ValueError(f"Build this Asset from the {self.label} game folder first; its character is not recorded.")
        _check_character(character)
        # The profile's rig mesh among the character's meshes discovers the one candidate; geometry still proves it.
        rigs = [mesh for mesh in self.character_meshes(client, character) if self.spec.rig_mesh.search(mesh.rsplit("/", 1)[-1])]
        if len(rigs) != 1:
            raise ValueError("The character's rig mesh could not be identified uniquely.")
        return pipeline.build(client, root, record, output, rigs[0], progress, cancel, index, layout=self.layout(character),
                              originals=lambda: skin_reuse.indexed_assets(root, self.EXTRACTION))


def _check_character(character):
    if not isinstance(character, str) or not character or "/" in character or "\\" in character or character in (".", ".."):
        raise ValueError("Choose a character from the game list.")
