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
    # Package id of each package as its container recorded it (None when unknown), aligned with ``packages``.
    identities: tuple = ()
    # (label in the container's directory index, proven path) of each package that was relabeled.
    relabels: tuple = ()


@dataclasses.dataclass(frozen=True)
class PackageSet:
    """The containers of a mod folder (each with the packages it replaces) and warnings."""

    containers: tuple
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
    auto_select: bool = False
    # Keep private files alive until the background reader has closed its provider.
    staging: object = dataclasses.field(default=None, repr=False, compare=False)

    def original_roots(self, character):
        """Try the linked Asset Folder before the other registered roots."""
        linked = [character.asset.root] if character.asset else []
        return [*linked, *(root for root in self.roots if root not in linked)]


@dataclasses.dataclass(frozen=True)
class BuiltView:
    """A displayable Asset in an app-owned folder."""

    asset_type: str
    root: str
    record: dict
    original_root: str | None
    warnings: tuple


@dataclasses.dataclass(frozen=True)
class DirectView:
    """The mounted provider proved these characters and produced an initial scene."""

    character: CharacterPlan
    characters: tuple
    job: object
