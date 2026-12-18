"""Values passed between the package-mod slots."""

import dataclasses


@dataclasses.dataclass(frozen=True)
class PackageContainer:
    """One container and the game packages (virtual paths) it replaces."""

    name: str
    toc: object  # pathlib.Path of the .utoc
    cas: object
    enabled: bool
    packages: tuple


@dataclasses.dataclass(frozen=True)
class PackageSet:
    """The containers of a mod folder, the packages they replace and warnings."""

    containers: tuple
    packages: dict  # casefolded virtual package path -> container name
    warnings: tuple  # {"code", "name"} rows


@dataclasses.dataclass(frozen=True)
class LinkedAsset:
    """An extracted Asset: its registered Asset Folder root and index record path."""

    asset_type: str
    root: str
    path: str


@dataclasses.dataclass(frozen=True)
class CharacterPlan:
    id: str
    replaced_mesh: bool
    asset: LinkedAsset | None
    warnings: tuple = ()


@dataclasses.dataclass(frozen=True)
class LinkPlan:
    game: str
    asset_type: str
    package_set: PackageSet
    characters: tuple  # CharacterPlan, mesh replacements first
    roots: tuple = ()  # enabled registered Asset Folder roots of the game: where extracted originals may live


@dataclasses.dataclass(frozen=True)
class BuiltView:
    """A displayable Asset in an app-owned folder."""

    asset_type: str
    root: str
    record: dict
    original_root: str | None
    warnings: tuple
