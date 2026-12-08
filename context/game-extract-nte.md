# Neverness To Everness extraction

Shared rules are in [game-extract.md](game-extract.md). NTE builds Assets straight from
the game archives (no 3DMigoto runtime); its adapter is `game_extract/nte.py`, its layout
is `pipeline.NTE_LAYOUT`, and its Asset builder is `game_extract/nte_assets.py`.

## Key, mappings and folder

- The AES key is user-supplied (`0x` plus 64 hex digits) and stored only in local config as
  `gameFolders.<asset type>.Settings.AesKey`, next to the game folder and the mappings file
  (`Settings.Mappings`, an absolute path picked through the native `*.usmap` picker). Never log
  it, echo it in errors, or pass it on a command line; the helper receives it in its first
  `key` request over stdin. This is the one exception to the pinned-key rule in game-extract.md.
- Game folder and mappings grants are native-picker tokens of the same kind. The Asset Folder
  form saves them only after Add/Edit succeeds; rebuilds re-validate the saved values.
- A mappings file must be a `.usmap` file with the Unreal magic bytes and a bounded size.

## Archive access

- Packages appear under the virtual `Client/Content/…` namespace; the helper mounts the
  main archives only. Textures are read from the base tier (`tier: "base"`), never HD/UHD.
- Characters are the folders under `Client/Content/Characters/Player` that hold skin
  `SkeletalMesh` packages (non-recursive search, `skin` query). The list is stored in the
  Asset Folder's index as `characters`, so rebuilds re-read it and extraction only offers
  listed ids. The index has no geometry, so `index_status` reports `unsupported`.

## Asset contents

- Each skeletal mesh of a character becomes one object folder (WWMI component layout,
  stride 68, eight influences, a local bone palette of at most 256). Components follow the
  mesh's own sections; `Metadata.json.source` records `game`, `character` and `mesh` so
  rig extraction can find the character again.
- Object folder names and `vb0_hash` are synthetic: the first 8 hex digits of SHA-256 of the
  game package path. They identify a package for this viewer and are never 3DMigoto hashes.
- Texture files are `Components-<ordinals> t=<sha256 of mip bytes>.dds`, one per texture per
  object, listing exactly the components that reference it. Only BaseColor is bound;
  normal and light maps are not modeled.
- `extraction_report.json` in the Asset root lists meshes, skipped sections and texture
  warnings with package paths only.

## Section exclusion (evidence, not names)

- A section is skipped when its material's blend mode is not `BLEND_Opaque` or
  `BLEND_Masked` (translucent families are drawn opaque by the viewer otherwise).
- A `BLEND_Masked` section is skipped when its BaseColor texture is `PF_DXT5` and no BC3 alpha
  texel decodes to at least `round(clip * 255)`, where the clip is the material's
  `OpacityMaskClipValue` (default 0.3333). The alpha decoder follows the BC3 alpha block rules.
- Blend mode and clip come from the material instance, following its parent chain (at most four
  levels) and stopping at a `Material` row. Every skipped section is recorded with its reason.

## Animation (UE5 cooked sequences)

- Frame count comes from `CompressedDataStructure.CompressedNumberOfFrames` and the track map
  from top-level `CompressedTrackToSkeletonMapTable` when the properties omit them.
- Morph curve sampling failures are non-fatal: the clip keeps its pose without morphs.
- Clips and montages are discovered under the animation folder beside the skeleton
  (`<skeleton folder>/animation`), not under the character folder. Props and shared ribbon
  layers are not extracted for NTE (`props`, `shared_layers` and `structural_fallback` are off
  in its layout), so only the mesh-proven rig, clips and montage sequences are written.
