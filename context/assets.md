# Asset loading, metadata and Asset Fill

How indexed Assets load, save texture choices and fill mods. Creating Assets
from frame dumps is in [asset-capture.md](asset-capture.md).

## Index and previews

### Registration and resolution

- Share Unreal DDS bindings within one Asset only for matching roles, virtual packages and
  export identities with unambiguous recorded content. Use already loaded texture records,
  never open a path from resource metadata, and preserve explicit assignments and clears.

- Older archive Assets can repair diffuse cutoffs in memory only through the profile's
  complete native parameter signature, a matching material digest and a unique object/range
  binding. Never override `coverage_resolved` exports, soft masks or translucent layers.

- An empty registered Asset Folder has a ready index with zero Assets. It can
  be edited or rebuilt before any Assets are added.
- Index Assets from metadata only. Heavy geometry/textures load only for explicit
  indexed-Asset loading, the missing-original-parts action, or the saved opt-in to
  restore missing parts after a successful mod load. Read geometry-object metadata
  once per index build (fresh each build); warn about discarded objects and keep
  valid siblings. Skip folders with a case-insensitive `DISABLED` prefix.
- Mod-to-Asset resolution has no ambiguous state. A draw several Assets fit binds the one
  Asset the mod's range-proven parts name within its INI scope when exactly one is
  proven, otherwise the first match in registry/index order. The index stores no
  component fingerprint, so equivalent copies need no collapsing.
- A replay-selected file can use its legacy role marker when the Asset labels
  that role for the exact component. Conflicting roles remain unresolved.

### Preview geometry and recovery

- Direct Assets never synthesize INIs/mods or write `.mod_viewer.json`. Previews
  group meshes by exact hash.json/Metadata.json source. Source-header Remove stages
  the whole owning folder (and descendant sections of legacy root manifests) until
  Export, which renames only preview-authorized folders with `DISABLED_` and
  updates the index atomically. Failed removals stay pending; switching sources
  discards them.
- Asset UVs are viewer-space Float32 with V flipped exactly once. GIMI/ZZMI ranges
  resolve by parsed IB header identity; WWMI `Component N.fmt/.vb/.ib` supplies
  local geometry while metadata offsets stay provenance.
- GIMI/ZZMI geometry dumps need authored hashes, never same-label fallbacks.
  Compact metadata gives exact metadata-relative VB, per-range IB and texture files
  so same-hash payloads stay distinct. Legacy collisions prefer the declaring
  directory/component family; distinct unresolved payloads stay unbound. Parse
  same-hash IB candidates independently; missing counts use the IB header count.
- GIMI/ZZMI missing texture records may use only a unique range-matched IB dump
  family; authored hashes win, ambiguity stays unbound. Immediate-component
  `hash.json` records keep their own provenance and the selected Asset root.
- WWMI metadata components recover independently. Native candidates use
  `Components-N...` ordinals within the exact metadata object; viewer exports also
  keep explicit references and proven roles. Numeric TextureUsage slots never set
  roles.
- Report recoverable part failures as warnings; fail only when no renderable part
  survives.
- Asset text dumps (fill, rig morph proof, captured weights) parse through
  `app.assets.dump_cache`: a bounded process-wide LRU keyed by absolute path, size,
  mtime and parse options. Parsed dumps are frozen and shared; errors are never cached.

## Saving texture choices

- Choices stay pending until Asset-only Export updates `texture_hashes` in the
  existing `hash.json`/`Metadata.json` at the loader-proven component and range.
  There is no separate assignment JSON. Store metadata-relative image references
  and explicit role clears; keep captured native hashes for the same file, never
  copy a role's old hash to a new file and never fabricate hashes.
- Asset texture rows in `hash.json` and `Metadata.json` are
  `[slot_label, ext, hash, file(, role)]`. The permanent
  slot label first (`TextureSlotNN`, `...VariantNNN` for other passes,
  `TextureExtraNN` for a chosen file never captured), the optional role last.
  Extraction sets a role only where it proves one; a save moves the role onto the
  row holding the chosen file (a unique primary-pass row, else an extra row that
  claims no slot) and never renames, reorders or drops a captured row. Authored
  roles with no marker row are explicit clears. Legacy role-first rows remain
  readable and are converted when their range is edited. Legacy hash Assets
  keep unresolved slot identities and can still resolve hash-only references.
- Only manual diffuse overrides and manually edited roles on independent
  texture-run owners are edits; inherited rendered changes, unavailable textures
  and rendered nulls never author metadata. Preserve unassigned images, geometry,
  image bytes and unrelated metadata.
- Commit all metadata and the rebuilt index under one config transaction,
  restoring exact previous bytes on failure. Only the current backend-issued
  preview session may save, with published/native-picked keys; reject stale
  revisions, role mismatches and images outside the Asset. Mods and archives
  cannot use this path. Block model transitions while a save runs.
- Reopen, Asset Fill and automatic mod defaults read those records lazily,
  including explicit paths without a native hash; a per-role range marker flags
  deliberate selections without weakening WWMI filename membership. Owned
  references may be deeper than the discovery inventory. A successful save updates
  live Automatic defaults and keeps newer pending choices. Ambiguity yields
  candidates, never bindings.

## Asset Fill

- A missing local index resource cannot claim coverage through an `ib`
  assignment. Explicit `handling = skip` still suppresses restoration.
- An authored component/range is handled when its component identity is in the
  mod, staged documents included. Geometry overrides and component `handling =
  skip` prevent restoration. Proven texture-only hooks (supported pixel-slot checks
  and the external SkinTexture adapter, also via local command lists and in
  implicit-check INIs) do not claim geometry; use canonical scan evidence, and
  local helper definitions and unknown external calls take precedence.
- Bare hash-only overrides cover every range of that hash; auxiliary buffer/compute
  hashes never establish component identity. Once one Asset is uniquely selected,
  explicit skips also cover its matching ranges alongside auxiliary VB bindings,
  but those hashes cannot select a different Asset.
- Restored parts take the mod's texture rules for their original component through the
  exact-draw path: unconditional role bindings of a geometry-free override and every
  INI's Asset-texture-hash (`this =`) overrides, authored outranking hash, conditions
  kept as variants. Capture documents, buffer overrides and the session token
  together. Only publish or reuse rules for the same session, revision and INI
  selection. Differing files for one role and a non-diffuse hash several
  restored parts carry keep the Asset texture.
- Filling needs one unique Asset, keeps component/range provenance and is
  session-only (removed on reload/switch). Asset fill in mods is preview-only;
  direct Asset previews never fill. Recompute coverage for each new fill. Clear
  and newer requests cancel earlier builders. Publish only the current result
  and check the fill ID while detaching its resources under the same lock.
- Derive authored coverage from the per-INI analysis scan. Reuse its immutable
  records only for the matching edit session, revision and ordered INI selection.
  Replan against the current Asset index on each fill. Staged edits invalidate
  the records, and a fill without a matching analysis rebuilds them. Leaving
  the preview releases coverage without discarding staged documents. Reject
  late results from an earlier preview epoch, including after same-path reopen.
- `autoRestoreMissingAssetParts` defaults off; when on, each successful load/reload
  runs the same fill transaction after the mod is displayed, outside the mod
  transition. Guard delayed reads by originating path and fill epoch; stale
  responses roll back without touching the new scene. Automatic restoration shows
  no dialogs or status messages; manual restoration explains errors.
- Restored parts keep `visible` (playback and texture requests key off it) but
  stay out of every render layer until their requested textures settle and their
  shaders are precompiled; automatic restoration also waits for the auto-played
  default clip's first pose (or for it to be known that none will play). Stale or
  rolled-back holds never reveal. Only the load that requested a deferred reveal
  can release its hold, including after a same-path reload.
- A fill texture key the mod already registers (same role and file) shares the mod's
  live texture: the fill neither replaces nor owns it, so filling cannot dispose a
  texture the mod's materials sample and removal leaves it registered.
  A delayed rollback may remove only registrations it created, even if another
  fill uses the same key and URL.

## Legacy GIMI face alignment

- Legacy head-local faces without coordinate-space metadata may use one rigid
  geometry-derived alignment from native full-body Eyes plus a Face/FaceEye anchor.
  Missing standalone Eyes leaves geometry unaligned with a warning (re-extract for
  captured-matrix placement). Transform positions/normals only, keep UVs/winding,
  leave native Eyes untouched, use no character offsets. Selective loads may read
  alignment dependencies without emitting them. Eye-surface refinement may use a
  bounded spatial index but must equal exhaustive search.

## Optional native material evidence

GIMI and ZZZ add native evidence to `Materials.json` during the blend traversal
(`game_extract/unity_materials.py`). Both use it for preview features. Require the proven avatar and
component, agreement across matching mesh sections and routed renderers, and the same
unique primary pass selection as opacity. Keep native property names, switches, texture
fingerprints and unresolved slots, source identities, capture hashes and geometry evidence.
Successful extraction with no usable records replaces old evidence with an empty table.
The file is optional, bounded, versioned and contains no file authority. Missing or invalid
evidence leaves the existing preview available. No capture-only inference from names.
Asset Fill may retain a proven primary texture under a replacement key only when its
registered DDS top mip matches the cached original format, dimensions and content.
An independently verified normal can retain its strength when another primary
changes. Rebinding uses a copy of the proof and preserves the source evidence.
For proven replacement faces and irises, auxiliary textures must already be registered under
the matched Asset metadata directory and match the native fingerprints. The mod's
active primary bindings must independently pass the usual proof.
- Atlas replacements use the source Asset's declared atlas name. Region caps
  require both fingerprinted packed channels and retain both binding keys.
