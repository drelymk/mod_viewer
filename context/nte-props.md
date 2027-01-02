# NTE spawned props (`nte_props.py`)

See [Neverness To Everness extraction](game-extract-nte.md).

## Spawn timing and sockets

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

## Geometry and animation proof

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
  whole window. Compare aligned prop samples with the character socket world and notify offset
  for each spawn window. When every window of a clip proves the prop already carries the socket motion,
  bake geometry at the origin and play without a socket. Mixed evidence across windows refuses that
  clip. Unaligned or unreadable samples retain socket-relative playback. The sequence converts like
  WuWa props (a rest scale unlike its Skeleton's refuses); one keying every bone at
  the mesh's own rest (absolute keys) is still.

## Equipped weapons and refusals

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

## Persistent weather equipment evidence

- Jin's umbrella idle and walk sequences have no weapon-play notify. The character
  animation Blueprint enables weather mode and explicitly maps its walk overrides
  to the umbrella sequences. The transitions carry equip checks and weapon-play
  notifies, selecting Open1, Open2 and Close on the same weapon montage.
- The weapon Blueprint attaches both tagged mesh pieces to the same hand bone.
  Transition notifies select the first piece and set visibility for both. Clip-local
  notify extraction cannot establish visibility for the intervening idle or walk.
- The weapon animation Blueprint declares an IdleStateAnim. Its pose near the
  Open2 end matches that endpoint much more closely than the closed-idle sequence
  does in local bone comparisons. This supports an open-state preview candidate.
  The native weather/equipment state selection and exact persistent pose mapping
  remain unverified. Never infer persistence from a clip name alone.
