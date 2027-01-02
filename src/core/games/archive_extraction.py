"""Strict schema for profile-driven Unreal archive extraction."""

import dataclasses
import re

from .formats import _check_notes, _fail, _object


_ARCHIVE_KEYS = frozenset({
    "engine", "content_root", "archive_folders", "recursive_archives", "character_roots", "character_meshes",
    "exclude_meshes", "rig_mesh", "animation_root", "base_color_parameter", "opacity_scalar", "companion_rest", "allow_extra_chains",
    "read_container_soft_references", "selective_mount_base_folders", "non_recursive_archive_folders", "facial_folders",
    "inherit_material_parameters", "diffuse_aliases", "effect_alpha", "translucent_gradient", "normal_parameter",
    "scalar_mask", "prop_animation_folder", "prop_animation_sockets", "notes"})
_ARCHIVE_ENGINE_RE = re.compile(r"GAME_[A-Za-z0-9_]+")
_ARCHIVE_SEGMENT_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ARCHIVE_CHARACTER = "{character}"
VIRTUAL_CONTENT = "Client/Content"
_ARCHIVE_COMPANION_REST = frozenset({"all", "skinned"})


@dataclasses.dataclass(frozen=True)
class TranslucentGradient:
    texture: str
    top_color: str
    bottom_color: str
    top_opacity: str
    bottom_opacity: str
    opacity_scale: str


def unique_parameters(items):
    """An ambiguous Unreal name shadows a default just like an explicit null."""
    result = {}
    for name, value in items:
        key = name.casefold()
        result[key] = value if key not in result else None
    return result


@dataclasses.dataclass(frozen=True)
class ScalarMask:
    parameter: str
    parents: tuple[str, ...]
    default: float
    solid_threshold: float
    legacy_textures: tuple[str, ...]
    legacy_scalars: tuple[str, ...]

    def matches_instance(self, native):
        """Older exports and standalone overlays may only carry the instance parameter layout."""
        if not self.legacy_textures or not self.legacy_scalars:
            return False
        textures, floats = native.get("textures"), native.get("floats")
        if not isinstance(textures, dict) or not isinstance(floats, dict):
            return False
        textures = unique_parameters(textures.items())
        floats = unique_parameters(floats.items())
        return (all(isinstance(textures.get(k), dict) and isinstance(textures[k].get("package"), str)
                    and textures[k]["package"].startswith(VIRTUAL_CONTENT + "/") for k in self.legacy_textures)
                and all(type(floats.get(k)) in (int, float) for k in self.legacy_scalars))

    def solid(self, values):
        value = unique_parameters(values.items()).get(self.parameter.casefold(), self.default)
        return type(value) in (int, float) and value >= self.solid_threshold


@dataclasses.dataclass(frozen=True)
class ArchiveSpec:
    """How the profile-driven archive adapter reads one Unreal game (``asset.unreal_archive``).

    Folders are '/'-separated paths of safe segments. ``archive_folders`` lie below the game folder (the
    first must exist); package folders are virtual (``Client/Content/...``). Templates may hold
    ``{character}`` as a whole segment: the character id (a folder name under a character root)."""

    engine: str  # CUE4Parse game version name, e.g. GAME_UE5_4
    content_root: str  # the game's own content mount point, exposed as Client/Content
    archive_folders: tuple
    recursive_archives: bool
    character_roots: tuple  # virtual folders whose child folders are characters
    character_meshes: str  # mesh folder below a character folder (template)
    animation_root: str  # virtual folder searched for the character's clips (template)
    base_color_parameter: str  # material texture parameter bound as the Diffuse
    rig_mesh: re.Pattern  # searched in a mesh package name: picks the one rig mesh among the character's meshes
    exclude_meshes: re.Pattern | None = None  # searched in a mesh package name: meshes never offered
    opacity_scalar: str | None = None  # material scalar holding a section's opacity
    normal_parameter: str | None = None
    companion_rest: str = "all"  # companion rest poses must equal the rig on all bones, or only on skinned ones
    allow_extra_chains: bool = False
    facial_folders: tuple = ()
    read_container_soft_references: bool = True  # optional trailing IoStore metadata
    selective_mount_base_folders: tuple = ()  # archive roots always included by the mount probe
    non_recursive_archive_folders: tuple = ()
    translucent_gradient: TranslucentGradient | None = None
    inherit_material_parameters: bool = False
    diffuse_aliases: tuple = ()
    effect_alpha: bool = False
    scalar_mask: ScalarMask | None = None
    prop_animation_folder: str | None = None
    prop_animation_sockets: tuple = ()  # (relative animation folder, character socket) pairs

    @property
    def prop_folders(self):
        return ((self.prop_animation_folder,) if self.prop_animation_folder else ()) + tuple(
            folder for folder, _ in self.prop_animation_sockets)

    def recursive_for(self, folder):
        return self.recursive_archives and folder not in self.non_recursive_archive_folders

    def folder(self, template, character):
        return template.replace(_ARCHIVE_CHARACTER, character)


def _archive_folder(value, source, path, *, virtual=False, template=False):
    """A '/'-separated folder of safe segments (``{character}`` allowed as a whole segment in templates)."""
    if not isinstance(value, str) or not 0 < len(value) <= 512:
        _fail(source, path, "must be a folder path")
    segments = value.split("/")
    if not all(_ARCHIVE_SEGMENT_RE.fullmatch(part) or (template and part == _ARCHIVE_CHARACTER) for part in segments):
        _fail(source, path, "must be '/'-separated segments of letters, digits, '_' or '-'"
              + (" or {character}" if template else ""))
    if virtual and not (value + "/").startswith(VIRTUAL_CONTENT + "/"):
        _fail(source, path, f"must be a package folder under {VIRTUAL_CONTENT}")
    return value


@dataclasses.dataclass(frozen=True)
class SurfaceMap:
    parameter: str
    encoding: str
    parents: tuple[str, ...]
    emissive_parent: str | None
    defaults: tuple[tuple[str, float], ...]
    require_compiled: bool = False


def _parent_packages(data, source, path):
    parents = data.get("parents")
    if not isinstance(parents, list) or not 1 <= len(parents) <= 16:
        _fail(source, path, "expected a list of parent packages")
    return tuple(_archive_folder(parent, source, path, virtual=True) for parent in parents)


def parse_surface(asset, source):
    path = "asset.surface_map"
    if "surface_map" not in asset:
        return None
    parameters = asset.get("unreal_archive", asset.get("extraction_materials", {}))
    if not parameters.get("normal_parameter"):
        _fail(source, path, "requires a normal_parameter")
    data = _object(asset["surface_map"], source, path, {"parameter", "encoding", "parents", "emissive_parent", "defaults", "require_compiled"})
    parents = _parent_packages(data, source, path)
    emissive = data.get("emissive_parent")
    if data.get("encoding") not in ("masks", "bc7") or (emissive is not None and
                                                        (emissive not in parents or data["encoding"] != "masks")):
        _fail(source, path, "invalid surface encoding or emissive parent")
    defaults = data.get("defaults", {})
    if not isinstance(defaults, dict) or any(type(v) not in (int, float) or v not in (0, 1) for v in defaults.values()):
        _fail(source, path, "expected scalar defaults of zero or one")
    for name in [data.get("parameter"), *defaults]:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_ ]{0,127}", name):
            _fail(source, path, "expected material parameter names")
    if type(data.get("require_compiled", False)) is not bool:
        _fail(source, path, "expected a boolean compiled binding requirement")
    return SurfaceMap(data["parameter"], data["encoding"], parents, emissive, tuple(defaults.items()),
                      data.get("require_compiled", False))


def _archive_pattern(value):
    try:
        return re.compile(value) if isinstance(value, str) and value else None
    except re.error:
        return None


def parse_engine(engine, source, path):
    if not isinstance(engine, str) or not _ARCHIVE_ENGINE_RE.fullmatch(engine):
        _fail(source, f"{path}.engine", "must be a parser game version name such as GAME_UE5_4")
    return engine


def parse_archive(value, source):
    """Validate ``asset.unreal_archive`` and return an ``ArchiveSpec``."""
    path = "asset.unreal_archive"
    archive = _object(value, source, path, _ARCHIVE_KEYS)
    _check_notes(archive.get("notes"), source, f"{path}.notes")
    engine = parse_engine(archive.get("engine"), source, path)
    for key in ("content_root", "archive_folders", "recursive_archives", "character_roots", "character_meshes",
                "rig_mesh", "animation_root", "base_color_parameter"):
        if key not in archive:
            _fail(source, f"{path}.{key}", "is required")
    facial = archive.get("facial_folders", [])
    if not isinstance(facial, list) or len(facial) > 16:
        _fail(source, f"{path}.facial_folders", "must list up to 16 relative animation folders")
    lists = {"facial_folders": tuple(_archive_folder(item, source, f"{path}.facial_folders") for item in facial)}
    prop_folder = archive.get("prop_animation_folder")
    if prop_folder is not None and (not isinstance(prop_folder, str) or not _ARCHIVE_SEGMENT_RE.fullmatch(prop_folder)):
        _fail(source, f"{path}.prop_animation_folder", "must be a single folder name")
    sockets = archive.get("prop_animation_sockets", {})
    if not isinstance(sockets, dict) or len(sockets) > 16:
        _fail(source, f"{path}.prop_animation_sockets", "must map up to 16 animation folders to sockets")
    for folder, socket in sockets.items():
        _archive_folder(folder, source, f"{path}.prop_animation_sockets")
        if not isinstance(socket, str) or not _ARCHIVE_SEGMENT_RE.fullmatch(socket):
            _fail(source, f"{path}.prop_animation_sockets", "must contain single socket names")
    if len({folder.casefold() for folder in sockets}) != len(sockets):
        _fail(source, f"{path}.prop_animation_sockets", "must contain distinct folders")
    for key, virtual in (("archive_folders", False), ("character_roots", True)):
        items = archive[key]
        if not isinstance(items, list) or not 0 < len(items) <= 8:
            _fail(source, f"{path}.{key}", "must be a list of one to eight distinct folders")
        folders = tuple(_archive_folder(item, source, f"{path}.{key}", virtual=virtual) for item in items)
        if len(set(map(str.casefold, folders))) != len(folders):
            _fail(source, f"{path}.{key}", "must be a list of distinct folders")
        lists[key] = folders
    flags = {key: archive.get(key, default) for key, default in (
        ("recursive_archives", False), ("read_container_soft_references", True), ("allow_extra_chains", False),
        ("inherit_material_parameters", False), ("effect_alpha", False))}
    for key, flag in flags.items():
        if not isinstance(flag, bool):
            _fail(source, f"{path}.{key}", "must be a boolean")
    templates = {key: _archive_folder(archive[key], source, f"{path}.{key}", virtual=key == "animation_root", template=True)
                 for key in ("character_meshes", "animation_root")}
    for key, template in templates.items():
        if _ARCHIVE_CHARACTER not in template.split("/"):
            _fail(source, f"{path}.{key}", "must contain {character}")
    patterns = {}
    for key in ("rig_mesh", "exclude_meshes"):
        if key in archive:
            patterns[key] = _archive_pattern(archive[key])
            if patterns[key] is None:
                _fail(source, f"{path}.{key}", "must be a non-empty regular expression")
    names = {}
    for key in ("base_color_parameter", "opacity_scalar", "normal_parameter"):
        if key in archive and (not isinstance(archive[key], str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", archive[key])):
            _fail(source, f"{path}.{key}", "must be a material parameter name")
        names[key] = archive.get(key)
    if names["normal_parameter"] and names["normal_parameter"].casefold() == names["base_color_parameter"].casefold():
        _fail(source, f"{path}.normal_parameter", "must differ from the base color parameter")
    aliases = archive.get("diffuse_aliases", [])
    if (not isinstance(aliases, list) or len(aliases) > 16
            or any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name) for name in aliases)
            or len(set(map(str.casefold, aliases))) != len(aliases)):
        _fail(source, f"{path}.diffuse_aliases", "must list up to 16 distinct material parameter names")
    lists["diffuse_aliases"] = tuple(aliases)
    if "scalar_mask" in archive:
        location = f"{path}.scalar_mask"
        fields = {field.name for field in dataclasses.fields(ScalarMask)}
        rule = _object(archive["scalar_mask"], source, location, fields)
        parameter = rule.get("parameter")
        if not archive.get("inherit_material_parameters") or not isinstance(parameter, str) or not re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_ ]{0,127}", parameter):
            _fail(source, location, "requires inherited material parameters and a scalar name")
        parents = _parent_packages(rule, source, location)
        for key in ("default", "solid_threshold"):
            if type(rule.get(key)) not in (int, float) or not 0 <= rule[key] <= 1:
                _fail(source, f"{location}.{key}", "expected a number between zero and one")
        signature = {}
        for key in ("legacy_textures", "legacy_scalars"):
            items = rule.get(key, [])
            if (not isinstance(items, list) or len(items) > 16
                    or any(not isinstance(item, str) or not 1 <= len(item) <= 128 for item in items)
                    or len(set(map(str.casefold, items))) != len(items)):
                _fail(source, location, "expected distinct material parameter names")
            signature[key] = tuple(map(str.casefold, items))
        if bool(signature["legacy_textures"]) != bool(signature["legacy_scalars"]):
            _fail(source, location, "legacy matching requires both texture and scalar parameters")
        names["scalar_mask"] = ScalarMask(parameter, parents, rule["default"], rule["solid_threshold"], **signature)
    if "translucent_gradient" in archive:
        location = f"{path}.translucent_gradient"
        fields = frozenset(field.name for field in dataclasses.fields(TranslucentGradient))
        gradient = _object(archive["translucent_gradient"], source, location, fields)
        for key in sorted(fields):
            name = gradient.get(key)
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name):
                _fail(source, f"{location}.{key}", "must be a material parameter name")
        names["translucent_gradient"] = TranslucentGradient(**gradient)
    rest = archive.get("companion_rest", "all")
    if not isinstance(rest, str) or rest not in _ARCHIVE_COMPANION_REST:
        _fail(source, f"{path}.companion_rest", f"must be one of {sorted(_ARCHIVE_COMPANION_REST)}")
    for key in ("selective_mount_base_folders", "non_recursive_archive_folders"):
        items = archive.get(key, [])
        if (not isinstance(items, list) or len(items) > len(lists["archive_folders"])
                or any(not isinstance(folder, str) or folder not in lists["archive_folders"] for folder in items)
                or len(set(items)) != len(items)):
            _fail(source, f"{path}.{key}", "must list distinct entries from archive_folders")
        lists[key] = tuple(items)
    return ArchiveSpec(
        engine=engine,
        content_root=_archive_folder(archive["content_root"], source, f"{path}.content_root"),
        companion_rest=rest, prop_animation_folder=prop_folder, prop_animation_sockets=tuple(sockets.items()),
        **flags, **templates, **lists, **patterns, **names)
