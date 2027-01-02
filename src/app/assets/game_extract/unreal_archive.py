"""Profile-driven adapter for Unreal games whose Assets are built straight from their archives.

A game profile with an ``asset.unreal_archive`` block (``core.games.archive_extraction.ArchiveSpec``) gets
this adapter for its own extraction id: the archive layout, where characters and their meshes and
clips live, which mesh carries the rig and which material parameters to read all come from that
block. Nothing here names a game. Like NTE, the game folder and AES key (and a mappings file when
the profile asks for one) are a per-game source saved with the Asset Folder. Character discovery is
cached per installation for the picker.
"""

from app.settings import game_folders
from core.games.registry import extraction_profile
from . import archive_assets, archive_index, archive_runtime, native, pipeline, runtime, skin_reuse


REPORT_FORMAT = "mod-viewer-archive-asset"


class Adapter(archive_index.CharacterCatalog):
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
    def asset_type(self):
        return self._profile.asset_type

    @property
    def label(self):
        return self._profile.label

    @property
    def package_view(self):
        return archive_runtime.PackageView(self.EXTRACTION, self, self.spec.character_roots)

    def preview_state(self, client, character, cancel):
        spec = self.spec
        return archive_assets.AssetState(client, character, cancel, self.EXTRACTION,
                                         spec.base_color_parameter, spec.opacity_scalar, spec=spec)

    def validate_folder(self, folder):
        return archive_runtime.find_root(folder, self.spec, self.label)

    def installation(self, folder):
        return archive_runtime.installation(folder, self.spec, self.label)

    @staticmethod
    def ensure_index(client, folder, progress, cancel):
        return None

    def open_client(self, folder, work, cancel):
        """A session for the game folder *folder* with the key (and mappings) saved for this game."""
        source = dict(game_folders.load_game_source(self.asset_type), path=folder)
        client = self.open_source_client(source, work, cancel)
        if self.spec.selective_mount_base_folders:
            client.rig_source = source
        return client

    def open_source_client(self, source, work, cancel):
        """A session for an explicit, already validated ``{"path", "key", "mappings"}`` source."""
        manifest = source.get("key_manifest")
        if "key_manifest" in self._profile.asset.folder_fields and not manifest:
            raise ValueError("Choose the game's AES key file through the native picker first.")
        return archive_runtime.Client(runtime.ensure_runtime(cancel), source["path"], self.spec, self.label,
                                      source.get("key"), source.get("mappings"), work, cancel, key_manifest=manifest)

    # ---- characters ----

    def _folder_meshes(self, client, root, character):
        spec = self.spec
        folder = f"{root}/{spec.folder(spec.character_meshes, character)}"
        meshes = set(client.search("", "SkeletalMesh", folder, recursive=False))
        if spec.exclude_meshes:
            meshes = {mesh for mesh in meshes if not spec.exclude_meshes.search(mesh.rsplit("/", 1)[-1])}
        if len(meshes) > archive_assets.MAX_CHARACTER_MESHES:
            raise ValueError("The character has too many skeletal meshes to identify its rig safely.")
        return sorted(meshes)

    def character_meshes(self, client, character):
        return archive_assets.character_meshes(client, character, self.spec.character_roots, self._folder_meshes)

    def list_characters(self, client, cancel):
        return archive_assets.list_characters(client, cancel, self.spec.character_roots, self._folder_meshes)

    def build_asset(self, client, character, payload_dir, cancel):
        """Write one object folder per mesh of *character* into *payload_dir* (the Asset root)."""
        archive_assets.check_character(character)
        return self.build_indexed_meshes(client, character, self.character_meshes(client, character), payload_dir, cancel)

    def build_indexed_meshes(self, client, character, meshes, payload_dir, cancel, **options):
        spec = self.spec
        return archive_assets.build_asset(client, character, meshes, payload_dir, cancel,
                                          game=self.EXTRACTION, report_format=REPORT_FORMAT, spec=spec,
                                          base_color=spec.base_color_parameter, opacity_scalar=spec.opacity_scalar, **options)

    def extract_source_asset(self, source, character, work, payload_dir, cancel):
        if not self.spec.selective_mount_base_folders:
            client = self.open_source_client(source, work, cancel)
            try:
                return self.build_asset(client, character, payload_dir, cancel)
            finally:
                client.close()
        archive_assets.check_character(character)
        index = archive_index.ensure(self, source, work, cancel)
        row = next((row for row in index["characters"] if row["id"] == character), None)
        if row is None:
            raise ValueError("The character is no longer in the game index. Re-index the game in Settings.")
        plan = index["plans"][character]
        client = self.open_source_client(source, work, cancel)
        try:
            if plan is None:
                client.configure_archives(trace=True)
            else:
                client.configure_archives(plan["archives"])
            report = self.build_indexed_meshes(client, character, row["meshes"], payload_dir, cancel)
            if plan is None:
                archives = client.call("archiveUsage", reset=True).get("archives")
        finally:
            client.close()
        digest = archive_index.payload_digest(payload_dir, cancel)
        if plan is None:
            archive_index.store_plan(self, source, index, character, dict(archives=archives, digest=digest), cancel)
        elif digest != plan["digest"]:
            raise ValueError("The selected archives did not reproduce the indexed Asset. Existing Asset files were preserved.")
        return report

    # ---- rig and clips ----

    def recorded_character(self, root, record):
        """The character id build_asset recorded in this Asset's metadata, or None."""
        return archive_assets.recorded_character(root, record, self.EXTRACTION)

    def layout(self, character, meshes, rig_package, packages=None):
        """The pipeline layout of *character*: its clips are under the profile's animation root."""
        spec = self.spec
        animation_root = spec.folder(spec.animation_root, character)
        props = None
        if spec.prop_folders:
            from functools import partial
            from . import archive_props
            props = partial(archive_props.extract, spec=spec, game=self.EXTRACTION)
        return pipeline.Layout(
            game=self.EXTRACTION, search_root=spec.character_roots[0], extra_search_roots=spec.character_roots[1:],
            character_root=lambda mesh: mesh.rsplit("/", 1)[0], animation_root=lambda skeleton: animation_root,
            shared_layers=False, structural_fallback=None, allow_extra_chains=spec.allow_extra_chains, extract_props=props,
            rig_package=rig_package, animation_packages=packages, facial_folders=spec.facial_folders,
            # Leftover parts are proven against the other meshes of the rig mesh's own folder.
            companions=lambda client, folder: meshes, companion_rest=spec.companion_rest)

    def build(self, client, root, record, output, query, progress, cancel, index=None):
        character = self.recorded_character(root, record)
        if not character:
            raise ValueError(f"Build this Asset from the {self.label} game folder first; its character is not recorded.")
        archive_assets.check_character(character)
        packages = fingerprint = None
        if getattr(client, "rig_source", None) is not None:
            packages, fingerprint = archive_index.rig_packages(self, client, character, cancel)
        # The profile's rig mesh among the character's meshes discovers the one candidate; geometry still proves it.
        meshes = self.character_meshes(client, character)
        rigs = [mesh for mesh in meshes if self.spec.rig_mesh.search(mesh.rsplit("/", 1)[-1])]
        if len(rigs) != 1:
            raise ValueError("The character's rig mesh could not be identified uniquely.")
        result = pipeline.build(client, root, record, output, None, progress, cancel, index,
                                layout=self.layout(character, meshes, rigs[0], packages),
                                originals=lambda: skin_reuse.indexed_assets(root, self.EXTRACTION))
        if fingerprint is not None:
            archive_index.verify_source(self, client, fingerprint)
        return result
