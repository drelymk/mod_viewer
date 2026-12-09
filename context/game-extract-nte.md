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

- Translucent families are drawn, never skipped: each component records `blend_mode`
  (`opaque`, `masked`, or `translucent` for every other blend family) and, when the material
  instance sets an `Opacity` scalar, `opacity` in [0, 1]. The viewer alpha blends translucent
  parts using the diffuse alpha times that opacity (see materials.md).
- A `BLEND_Masked` section is skipped when its BaseColor texture is `PF_DXT5` and no BC3 alpha
  texel decodes to at least `round(clip * 255)`, where the clip is the material's
  `OpacityMaskClipValue` (default 0.3333). The alpha decoder follows the BC3 alpha block rules.
- A section whose material slot is empty has nothing to prove and is skipped and recorded. Some
  character folders hold only a stub skin mesh with every slot empty (the playable variant lives
  in a sibling folder); that build fails with a message saying so.
- Blend mode and clip come from the material instance, following its parent chain (at most four
  levels) and stopping at a `Material` row. Every skipped section is recorded with its reason.

## Animation (UE5 cooked sequences)

- Frame count comes from `CompressedDataStructure.CompressedNumberOfFrames` and the track map
  from top-level `CompressedTrackToSkeletonMapTable` when the properties omit them.
- Track-map indices from the Skeleton's real bone count up to that count plus its `VirtualBones`
  address virtual bones (derived at runtime, not rig bones); they are dropped before the authored
  bone check, and any index beyond them still fails it.
- Morph curve sampling failures are non-fatal: the clip keeps its pose without morphs.
- The helper may export a clip on an older revision of its Skeleton than the mesh's, listing only the
  first N bones. Such a clip converts only when its rows are exactly the declared Skeleton's first N
  bones (so the track map indexes them), each unique name is a rig bone under the same parent name, and
  every untracked row still equals the file's own reference pose. Rig bones without a row (appended
  outfit cloth) keep their rest pose and are not `keyed_bones`; their authored motion is not recoverable.
- Clips and montages are discovered under the animation folder beside the skeleton
  (`<skeleton folder>/animation`), not under the character folder. Props and shared ribbon
  layers are not extracted for NTE (`props`, `shared_layers` and `structural_fallback` are off
  in its layout), so only the mesh-proven rig, clips and montage sequences are written.

## Skins on another character's Skeleton

- Outfit meshes in their own folder (`<id>_<outfit>`) may declare the original character's Skeleton.
  Such a skin never converts or copies clips: it needs the original already extracted (an Asset of
  the same Asset Folder whose own mesh sits in the Skeleton's folder and whose `RigExtraction.json`
  names that Skeleton), else the job fails before writing, naming the original to extract first.
  The skin installs its rig and an `Animation/manifest.json` with no clips and an `original`
  pointer (`asset` below the Asset Folder, `label`); the original's clips are read in place.
- Bone names, parents and rest scales must equal the original's. At load the original's clips are a
  shared-style library (`shared_animations.from_original`): every bone maps by index, a bone whose
  rest translation or rotation differs holds the skin's rest row in clips that do not key it, and
  keyed rows apply as authored. Clips without `keyed_bones` are not offered. The clips list as
  `<label> / <clip>` in the Shared group, with the original's montage sequences renamed to those
  ids and the bones its clips leave unkeyed left to physics (`runtime`, derived from the original's
  `keyed_bones` against the skin's own rig, so outfit cloth the original never skins still simulates);
  they carry no morphs or root motion.
