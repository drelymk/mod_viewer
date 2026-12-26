# Neverness To Everness extraction

Shared rules are in [game-extract.md](game-extract.md). NTE builds Assets straight from
the game archives (no 3DMigoto runtime); its adapter is `game_extract/nte.py`, its layout
is `nte_layout.LAYOUT`, and its Asset builder is `game_extract/nte_assets.py`.

## Key, mappings and folder

- The AES key is user-supplied (`0x` plus 64 hex digits) and stored only in local config as
  `gameFolders.<asset type>.Settings.AesKey`, next to the game folder and the mappings file
  (`Settings.Mappings`, an absolute path picked through the native `*.usmap` picker). Never log
  it, echo it in errors, or pass it on a command line; the helper receives it in its first
  `key` request over stdin. Profile-driven archive games also use a user-supplied key.
- Game folder and mappings grants are native-picker tokens of the same kind. The Asset Folder
  form saves them only after Add/Edit succeeds; rebuilds re-validate the saved values.
- A mappings file must be a `.usmap` file with the Unreal magic bytes and a bounded size.

## Archive access

- Packages appear under the virtual `Client/Content/…` namespace; the helper mounts the
  main archives only. Textures are read from the base tier (`tier: "base"`), never HD/UHD.
- Characters are the folders under the player roots that hold top-level `SkeletalMesh` packages:
  `Client/Content/Characters/Player` and `Client/Content/Maps_4N/Characters/Player` (many outfits'
  meshes live in the second while their animations stay in a same-named folder of the first). The
  id is the folder name (compared case-insensitively); a name with meshes under both roots is
  ambiguous, so it is not listed and builds refuse it. A folder offers its `skin`-named meshes, or
  every one when it has none (some outfits name the body after the folder; a `skin` folder's other
  meshes are props). Rig builds search `Player/<id>/` under both roots and let geometry pick the
  mesh (`Layout.extra_search_roots`). `TagPatchPaks` holds only voice audio and is not mounted. The list is stored in the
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

- Translucent families are drawn, never skipped. Each component's `blend_mode` (`opaque`,
  `masked`, or `translucent` for all others) and, when the material instance sets an
  `Opacity` scalar, `opacity` in [0, 1] go to the Asset's `Materials.json` (game-extract.md), not
  `Metadata.json`. The viewer blends translucent parts by diffuse alpha times opacity.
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
- Skeleton-to-mesh bone links compare names case-insensitively, as Unreal does (Zero's Skeleton spells `Mouth` where its mesh
  says `mouth`, and orders five leg bones differently); a case-sensitive match rejected every clip as incompatible.
- Bone scales carry authoring noise (~0.3% between axes, more on long chains).
  `animation_conversion.REST_SCALE_NOISE` (1%; also `game-rig.js`) bounds it for all games: v1 rig spread,
  Skeleton reference translations, `named_joints`.
- Track-map indices from the Skeleton's real bone count up to that count plus its `VirtualBones`
  address virtual bones (derived at runtime, not rig bones); they are dropped before the authored
  bone check, and any index beyond them still fails it.
- Morph curves sample at the same resolved frame count (Unreal 5 omits `Properties.NumFrames`). Keys
  carry Unreal tangent weights; weighted cubic segments evaluate as Unreal's weighted Bezier. Sampling
  failures are non-fatal: the clip keeps its pose without morphs.
- Morph targets are written with zero normal deltas (`Layout.morph_normals` is off): the `jawOpen_<Expr>_OP`/`_CLO`
  pairs nearly cancel in position but not in normal, which shaded a dark pocket by the mouth at equal weights.
  Re-extract after this.
- A Skeleton may list more bones than the mesh (Jin's lists five left-finger `Nub` bones the mesh omits), and the helper writes every
  one into each clip. Such a clip converts when the mesh's bones are a named subset (`skeleton_order`, case-blind, same parent names) and
  every extra bone is a leaf (no bone has it as a parent). Their rows and authored tracks are dropped: nothing skins them. Any other
  difference in bone count still fails with `Animation skeleton size differs from the Asset.`
- The helper may export a clip on an older revision of its Skeleton than the mesh's, listing only the
  first N bones. Such a clip converts only when its rows are exactly the declared Skeleton's first N
  bones (so the track map indexes them), each unique name is a rig bone under the same parent name, and
  every untracked row still equals the file's own reference pose. Rig bones without a row (appended
  outfit cloth) keep their rest pose and are not `keyed_bones`; their authored motion is not recoverable.
- Clips and montages are discovered under the animation folder beside the skeleton
  (`<skeleton folder>/animation`), not under the character folder. Its layout turns `props`,
  `shared_layers` and `structural_fallback` off; spawned props are below.
- The helper's JSON export is tolerant for NTE only: a sub-object the pinned parser cannot read (an
  `AnimNotify_PlayParticleEffectEx` with an instanced-struct array) becomes a row with `Unreadable: true`
  and no properties instead of failing the package (its own asset must still read). Notify readers
  must treat such a row as unreadable.
- Track and mesh exports load only the package's top-level exports (never every sub-object), or
  particle/audio notifies would fail an otherwise readable clip's `.psa`.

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
  they carry no root motion but keep the original's facial morph *weights*. A skin is its own mesh with its own
  capture (row order and float noise differ from the original's), so its morph *targets* are extracted from
  its own game mesh against its own capture (`export_morphs`) into `Animation/morphs-<digest>.bin`, listed as
  the manifest's `morph_targets` (`file`, `sha256`, `components`). At load they replace the original clip's
  targets under its weight columns, binding by the skin's own fingerprints; nothing is matched by position.
  A skin without `morph_targets` (extracted before this, or its mesh has none) plays skeletal only: the
  original's targets are never applied to it. Re-extract such a skin.

## Physics layers (`nte_physics.py`)

- The game simulates outfit chains with KawaiiPhysics nodes in an anim layer under
  `Client/Content/Characters/AnimInterface/Physics` (helper search type `AnimBlueprintGeneratedClass`).
  The AnimBP's link to it is unreadable with the shipped mappings, so the layer is chosen by evidence:
  its `TargetSkeleton` is the mesh's Skeleton, it is not a platform variant (`Mobile`/`UI` name token;
  skin evidence cannot separate those), and its chain bones have the unique best Jaccard overlap with
  the candidates' chain bones this mesh deforms (else no layer).
- A chain is an enabled node's root or additional root and its subtree, stopping at excluded bones
  (an additional root's override excludes when set). Bones are kept when they deform the mesh, lead to
  a chain bone that does, or are the child a deforming chain bone aims at. Originals and skins both
  write them as manifest `physics_bones` (report `physics_layer`, `physics_bones`; a read failure is
  `physics_error` and writes none).
- `physics_settings` (aligned with `physics_bones`) holds each bone's node settings as a particle:
  damping, stiffness, world dampings and limit angle times the node's curve (external CurveFloat or
  inline keys, Unreal rich-curve evaluation) at the bone's share of the node's chain length (bind
  lengths, dummy tips included), the node's gravity and frame rate, and for chain leaves with a
  `DummyBoneLength` a `tip` (local offset along `BoneForwardAxis`). The first node covering a bone
  sets it. NTE rigs are the game's component space (cm, Z up), so lengths and gravity are unchanged.
  An unreadable curve writes the bones without settings (report `physics_settings: false`).
- Hyphenated biped joints (`Bip001-L-Thigh`) map to `humanoid_controls` like the unhyphenated form. Secondary motion takes its unit scale from them:
  without them a centimeter rig's teleport guard resets every chain on ordinary motion.
- Not modeled: AnimDynamics, per-chain collision limits, planar/bone constraints, wind, external forces.

## Spawned props (`nte_props.py`)

- Evidence is a `BP_SpawnClientActorNS_C` notify state on a clip, or on a montage that plays exactly one
  converted clip from its start at rate 1 (`pipeline.single_clip`). Notify times: trigger = `LinkValue + TriggerTimeOffset`, end = `EndLink.LinkValue`,
  both absolute seconds; montage times map 1:1 to the clip. A clip's notify and its montage's agreeing
  within 0.05 s are one spawn; the n-th spawn of a clip is the n-th prop instance.
- `SpanLife` is the actor's life span (0 = none): the prop shows from trigger to the earliest of the
  notify end (if `EndNotifyDestroy`), trigger + `SpanLife` and the clip end. Rows omit class defaults; the game
  stores these only non-zero / true, so omitted means 0 / false. No ending (selfie phone) refuses. Settings not
  modeled are reported as `unverified_settings`, never refused (updates add some); only `WEAPON_BLOCKING`
  weapon settings (another actor or socket) refuse.
- Socket: a `SkeletalMeshSocket` of the character Skeleton (bone + relative transform) wins over a bone of
  the same name (case-insensitive, unique); `OffsetTransform` composes on top; Unreal space is mirrored in Y
  to asset space like WuWa effect props. The prop is baked at that rest world and follows the bone. `AttachToOwner`
  (stored only `false`) leaves it where it spawned: attached while the socket holds still for the window, else
  socket-less for that clip at the socket's clip pose at spawn.
- Geometry: the spawn Blueprint (plus ancestors) must declare exactly one skeletal- or static-mesh component
  on the default scene root, without relative offset, visible by default; its `OverrideMaterials` replace mesh
  materials. A static mesh (the helper exports it as UEFormat without skeleton or skin; `read_mesh(static=True)`
  gives it one identity root bone) is always a still, single-bone prop. Ancestors follow the class row's `Super`
  (or `SuperStruct`). Textures are each material's
  `BaseColor` as diffuse from the base tier (other roles and masking are not modeled).
- Animation only when proven: a one-bone mesh without animation is still; else the notify's `MontageToPlay`
  (or the Blueprint's `WeaponSkillMontageMap` entry for `WeaponMeshTag`) on the mesh's Skeleton, one segment
  at rate 1 from time 0 (a named `StartSection` must start at 0); a montage for another Skeleton cannot play,
  so an `AnimationSingleNode` component's `AnimationData.AnimToPlay` (`AnimClass` ignored; a saved position or
  rate refuses), else the animation Blueprint: root <- slot <- one sequence player. A montage
  on the mesh's Skeleton the notify does not select makes it ambiguous (refused). The animation must cover
  the whole window and must not be authored in character space. The
  sequence converts like WuWa props (a rest scale unlike its Skeleton's refuses); one keying every bone at
  the mesh's own rest (absolute keys) is still.
- Equipped weapon (`nte_props.weapon_spawns`): only in clips whose weapon notifies (`BP_PlayWeaponAnimNS_C`, own or
  a single-clip montage's; segment paths match case-blind) name one of its tags; nothing else says it is drawn
  (Mint's melee clips have none: no weapon). The Blueprint is the one `<X>_C` class in `player_<folder>`'s name
  table (helper `names` op; its defaults do not parse) whose `/Game/Blueprints/Weapon/Player/<X>` path, or `<X>`
  minus an FName `_<n>` suffix, is also listed. Each mesh component is a piece on the socket `ParentSocketMap`
  gives its one tag; a notify for any tag draws every piece, but one hidden by default shows only in
  `BeginMeshHiddenMap` show windows of its tag. A piece's mesh is its own when in the character folder, else the
  folder's one `*weapon*` mesh on the skeleton its animation Blueprint targets. It hides in `bHideWeapon` windows
  and hide-map windows of its tag (to the clip end when never reverted; refused if the window ends earlier); a
  play window for its tag (`PlayAnimWeaponTag`/`PlaySectionName`, via the weapon montage section's
  `LinkedSequence`) animates it for the section's length, else at rest (idle graph not modeled; `UseOpacityHide`
  fades are cuts). Untimed notifies, multi-clip montages and non-1x rates skip the clip. Props sharing mesh,
  placement and track layout merge into one.
- Refusals are in `skipped_props` (`kind: spawn`) with reasons. Skin-reuse builds (outfits on another Skeleton) copy no clips, so they show no props.
