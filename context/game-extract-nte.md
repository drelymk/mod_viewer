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
- Skeleton-to-mesh bone links compare names case-insensitively, as Unreal does (Zero's Skeleton spells `Mouth` where its mesh
  says `mouth`, and orders five leg bones differently); a case-sensitive match rejected every clip as incompatible.
- Track-map indices from the Skeleton's real bone count up to that count plus its `VirtualBones`
  address virtual bones (derived at runtime, not rig bones); they are dropped before the authored
  bone check, and any index beyond them still fails it.
- Morph curves sample at the same resolved frame count (Unreal 5 omits `Properties.NumFrames`). Keys
  carry Unreal tangent weights; weighted cubic segments evaluate as Unreal's weighted Bezier. Sampling
  failures are non-fatal: the clip keeps its pose without morphs.
- Morph targets are written with zero normal deltas (`Layout.morph_normals` is off). The `jawOpen_<Expr>_OP`/`_CLO` pairs
  nearly cancel in position but not in normal (CLO swings a lip-corner normal by about 90 degrees), and at equal clip weights that
  shaded a dark pocket beside the mouth; with base normals the geometry is unchanged and the pocket is gone. Re-extract after this.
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
  (`<skeleton folder>/animation`), not under the character folder. WuWa-style props and shared
  ribbon layers are not extracted for NTE (`props`, `shared_layers` and `structural_fallback` are
  off in its layout); spawned props are below.
- The helper's JSON export is tolerant for NTE only: a sub-object the pinned parser cannot read (an
  `AnimNotify_PlayParticleEffectEx` with an instanced-struct array) becomes a row with `Unreadable: true`
  and no properties instead of failing the package (the package's own asset must still read). Without
  this every combat montage failed to export. Notify readers must treat such a row as unreadable.
- Track and mesh exports load only the package's top-level exports (never every sub-object): loading
  those notifies would fail an otherwise readable clip's `.psa`, as it did for clips with particle or
  audio notifies.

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
  the candidates' chain bones this mesh deforms. No unique best means no layer.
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
- NTE names its biped joints with hyphens (`Bip001-Pelvis`, `Bip001-L-Thigh`); rig extraction maps them to
  `humanoid_controls` like the unhyphenated form. Secondary motion takes its unit scale from them:
  without them a centimeter rig's teleport guard resets every chain on ordinary motion.
- Not modeled: AnimDynamics nodes, per-chain collision limits, planar constraints, bone constraints,
  wind and external forces.

## Spawned props (`nte_props.py`)

- Evidence is a `BP_SpawnClientActorNS_C` notify state on a clip, or on a montage that plays exactly one
  converted clip from its start at rate 1 (`pipeline.single_clip`; multi-segment montages such as the phone
  are not mapped). Notify times: trigger = `LinkValue + TriggerTimeOffset`, end = `EndLink.LinkValue`,
  both absolute seconds; montage times map 1:1 to the clip. A clip's notify and its montage's agreeing
  within 0.05 s are one spawn; the n-th spawn of a clip is the n-th prop instance.
- The prop shows for the notify window (clamped to the clip) only when `EndNotifyDestroy` is on; a missing
  one (the selfie phone) leaves the lifetime unreadable, and a `SpanLife` shorter than the window may cut it
  earlier, so both are skipped. Notify properties the reader does not know (`bShowForkWeapon`,
  `FashionAdaptClassName`) refuse the prop.
- Socket: a `SkeletalMeshSocket` of the character Skeleton (bone + relative transform) wins over a bone of
  the same name (case-insensitive, unique); `OffsetTransform` composes on top; Unreal space is mirrored in Y
  to asset space like WuWa effect props. The prop is baked at that rest world and follows the bone.
- Geometry: the spawn Blueprint (plus ancestors) must declare exactly one skeletal- or static-mesh component
  on the default scene root, without relative offset, visible by default; its `OverrideMaterials` replace mesh
  materials. A static mesh (the helper exports it as UEFormat without skeleton or skin; `read_mesh(static=True)`
  gives it one identity root bone) is always a still, single-bone prop. Parent-Blueprint components or `ParentSocketMap` are not modeled. Textures are each material's
  `BaseColor` as diffuse from the base tier (other roles and masking are not modeled).
- Animation only when proven: a one-bone mesh without animation is still; else the notify's `MontageToPlay`
  (or the Blueprint's `WeaponSkillMontageMap` entry for `WeaponMeshTag`) on the mesh's Skeleton, one segment
  at rate 1 from time 0 (a named `StartSection` must start at 0); a montage for another Skeleton cannot play,
  so the animation Blueprint decides: root <- default slot <- one sequence player, nothing else. A montage
  on the mesh's Skeleton the notify does not select makes it ambiguous (refused). The animation must cover
  the whole window (what follows its end is unreadable) and must not be authored in character space. The
  prop sequence converts like WuWa props, so a mesh whose rest scale differs from its Skeleton's is refused.
- Equipped weapon (`nte_props.weapon_spawns`): shown only in clips whose weapon notifies (`BP_PlayWeaponAnimNS_C`,
  own or a single-clip montage's) hide it or play it for the weapon's tag: nothing else in the data says the
  weapon is drawn (the game decides in ability logic that cannot be read: compiled graphs, and the ability
  defaults fail to parse), so no folder or combat-state rule is used. The weapon is the character's
  `Weapon_Player_<Name>` Blueprint (name from the `<number>_<name>` character folder), with an `UnEquipSocketMap`
  and one mesh component whose tag is in `ParentSocketMap` (that value is the socket). The mesh is the
  Blueprint's own when it is in the character folder, else the folder's one `*weapon*` mesh on the skeleton the
  Blueprint's animation Blueprint targets. In such a clip it is shown for the whole clip except the hide
  windows (`bHideWeapon`, or `BeginMeshHiddenMap` entries restored by `EndMeshHiddenMap`); a play window
  (`PlayAnimWeaponTag` + `PlaySectionName`, via the weapon montage's section `LinkedSequence`) animates it for
  the section's length, the rest is the weapon mesh at rest (its animation Blueprint's idle graph is not
  modeled). Unreadable/untimed/unknown weapon notifies, montages whose windows cannot be placed on one clip
  (several clips; each clip they play gets no weapon) and non-1x montages skip the clip.
  `CheckEquipWeapon` is not modeled.
- Everything refused is reported in `skipped_props` (`kind: spawn`) with its reason; nothing is guessed.
  Skin-reuse builds (outfits on another Skeleton) copy no clips, so they show no props.
