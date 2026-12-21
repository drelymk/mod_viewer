# NTE package mods (view-only)

Shared NTE rules are in [game-extract-nte.md](game-extract-nte.md). A package mod is a folder of IoStore containers
(`<name>.pak` stub + `.utoc` + `.ucas`) that replace packages of the game's own archives; `<name>.pak.disabled` means the
game's mod manager switched it off. The viewer only reads them: nothing is written to the mod folder, the game folder or any
Asset Folder. Profile data is `asset.package_mods.content_root` plus `modules.load_package_mod`; the pipeline
(`package_index` -> `asset_link` -> `model_build`, defaults `none`) is in `app.mods.package_modules`, orchestrated by
`bridge/package_mod_preview.py`, and the container reader is GUI-free `core.package_mods`.

## Detection and index

- Only a directory source with no `.ini` anywhere in its first four levels (symlinks skipped) can be a package mod. A profile
  accepts it only when a container parses (unencrypted, version 8-10, `Indexed`, mount `../../../`, no unsafe or case-duplicate
  path) and holds a package under its content root; two accepting profiles are an error. Archives are not supported.
- `read_toc` walks the fixed layout (header, chunk tables, directory index); it never searches bytes and is bounded (16 MiB,
  1,000,000 entries, 1,024-byte names). Disabled containers load only with the disabled-INI action (`include_disabled`).
- Two enabled containers replacing one package are an error naming both. Legacy `.pak` content beyond a stub is ignored
  (`pak_content_ignored`), as are files outside the content root.

## Link and build

- A character is a first path segment below a player root (`package_view.player_roots`); the Asset Folder index's `characters`
  list drops folders it does not list (shared folders sit there too). An Asset links only by recorded `Metadata.json.source`
  (a replaced mesh package or the character); none or several is a visible warning, never a guess. Mesh-replacing characters
  come first and the viewer shows one at a time.
- The helper's `overlay` op (after `key`, before mount) mounts each Python-validated absolute `.utoc` at read order
  1,000,000+: a mod ties with `PatchPaks/*_0_P` by name, so only an explicit top order wins path and import-id lookups.
- With `model_build: extraction_overlay`, `build_asset` runs on base + mod, then
  `pipeline.build(always_reuse=True, originals_root=...)` takes the extracted original's
  clips and physics even though the mesh sits on its own Skeleton. The pointer carries `by_name`: the mod's rig maps by
  bone name, parent and scale (`named_joints`), whatever the order, with extra sockets and moved rest poses allowed (a clip that
  does not key a moved bone leaves it at the mod's rest); the original's whole core body must still map. Other rigs map only by
  proof (`bone_mapping`), never by bone order. The linked Asset Folder is tried first, then every enabled one of the type (an
  outfit finds its Skeleton
  owner). No original, or a mapping that fails, leaves a static model with a `rig_error` warning.
- Converted builds live in a process-lifetime temp folder (`package_view_cache`, four entries, the displayed one pinned). The key covers
  container identity and `.utoc` digest, the original's `Rig.json` and clip manifest, each Asset Folder index stamp, the base
  archive signature and the helper manifest. A new load, Asset load or model clear cancels a running build.
- The payload is the read-only Asset payload with `source_kind: game_package`; `animations.catalog(original_root=...)` reads
  the original in its registered Asset Folder. Mod variant/toggle systems (post-process AnimBP, variant packages) are ignored.

## Direct preview

- NTE selects `model_build: direct_overlay` by default. The conversion module remains available
  with the same authorization, index and link slots.
  One cancellable worker mounts the provider, verifies player meshes under both roots and calls
  `previewMesh` for a bounded descriptor and binary buffer. Never run UEFormat export, Asset
  conversion, indexing of a generated Asset, or captured-geometry matching for this path.
- Resolve section visibility (including masked mip evidence) before publication. Apply winding
  before first-use remapping. Preserve each rendered vertex's exact native index for weights
  and sparse morph deltas. Section identity includes package, object, source level of detail and ordinal.
- Publish the geometry blob once. The UI opts in to cumulative session/revision snapshots for
  lazy in-memory DDS bindings, skinning and then physics and clips. Synchronous clients wait
  for the same job. Reject stale updates even for a reload of the same folder and character.
- Manual posing needs no original. Share a rig only across identical ordered reference skeletons
  with the same declared Skeleton. Borrow clips through the validated original mapping above and
  bind only the mod mesh's own morph targets. Keep poses when the catalog arrives.
- Cache completed scenes separately in memory, bounded by entry count and bytes. A missing
  optional animation library still allows caching. Recheck missing libraries on each hit
  because adding a rig need not rewrite the Asset index. Revalidate original dependencies
  and mint new session tokens and URLs on every hit. No live helper,
  private staging path or browser publication belongs in a cache entry.
