# Genshin (GIMI) game extraction

Shared rules: [game-extract.md](game-extract.md); GIMI follows the ZZZ proof in
[game-extract-zzz.md](game-extract-zzz.md) except where noted. GIMI mod palette
proof is in [weight-rig.md](weight-rig.md).

## Reader and index

- The same pinned reader in `--gi` mode with the database ACL decoder rebuilt from
  the same unmodified source. Accept only the global `GenshinImpact_Data` layout:
  blocks are `StreamingAssets` plus `Persistent` one directory below
  `AssetBundles/blocks`, a `Persistent` copy replacing the same relative path.
- Index Mesh, Avatar, AnimationClip, AnimatorController, SkinnedMeshRenderer and Follow rows
  (`game-gimi-<hash>.json`, ZZZ reuse/staleness rules); renderer rows keep only path and explicit mesh/Avatar
  pointers. The scan covers every block (unknown row types fail the build) but `gi_index.limit` keeps every
  Avatar, meshes in `Avatar_...` family bundles, their renderers, family controllers with their clip CABs, and
  a file table of the material and texture CABs those renderers reach. Kept rows keep every CAB copy.
- Skill objects (`SkillObj_<token>_...` Avatars, token = the family name's last part) keep their bundle's
  meshes, renderers and `Ani_SkillObj_<token>_` clip CABs, plus `Follow` rows (index `gi-9`): prefab roots
  with a `MoleMole.MonoEffectPluginFollow` component (by in-file MonoScript class), its point (first
  serialized field; null unless a length-prefixed printable name), enabled flag, and each Animator or legacy
  Animation below (Avatar/controller or clip pointers, local transforms from the root's child, the static
  meshes at or below it). Kept: rows with a kept skill object's Avatar or controller, and `Eff_<family>_...`
  or `Eff_Avatar_<token>_...` prefabs over static meshes or with legacy Animations, with meshes,
  controllers, clips and material files. Pointers resolve only by case-insensitive CAB + PathID; a CAB in
  several blocks is ambiguous.

## Mesh proof

- A character's meshes share its Avatar's bundle (generic names are not evidence)
  and need the complete ZZZ proof; unproven name matches fall back to geometry and
  never swallow cancellation. Meshes bind in the Avatar's default pose (the rig
  reference); the Humanoid-normalized pose never proves inverse binds. GI placement
  tolerates 1e-3 inverse-bind noise. GI submeshes overlap vertex ranges, so index
  shapes narrow by index count only.
- Weightless captures (face parts) are attachments of a fully weighted native mesh
  and may show an expression: every captured position must equal native rest plus
  one least-squares combination of single-frame blend shapes (weights 0..1 with
  0.05 slack) within 1e-4, after one shared translation no longer than the GI
  tolerance. Vertices match by UV and explained position (seam duplicates resolved
  through shared triangles); captured triangles must be a sub-multiset of one native
  section; the match must share the skinned palette's placement. Rig.json's
  `attachment` holds per-vertex native weights and slots in captured order plus the
  solved expression; it adds no skin binding. Asset Weight/Rig publishes them
  (namespace `gimi_attachment`) only for parts whose fingerprints admit the palette.
- Facial curves route through renderer rows under the proven Avatar to skinned or
  attachment targets. Clamp per clip policy, then subtract the captured expression
  from animated channels only; unanimated channels keep the captured weight.
  Failures leave body motion unaffected (`facial_error`).
- A character whose clips carry no facial curve (many have none) gets the manifest's
  `idle_face` instead: the one renderer's `Eye_WinkB` pair plus its captured-shown
  channels, with `rest_weights`; omitted when any clip has facial curves or no unique
  pair has sparse rows. The report records `idle_face`.

## Body motion

- Playable body motion exists only as Humanoid muscle curves, converted with the
  Mecanim solver (ZYRoll axes and limits, segment-midpoint centre of mass, up-exact
  body orientation) in place relative to Motion; reject a clip whose hands are more
  than 0.1 human scale from its own IK goals.
- Each Base Layer state is one clip: its body clip plus the unique synced override
  layer's clip at the body's normalized time, writing only non-human bones in that
  layer's mask. Pair only through controller states; a plain state's name wins over
  a blend-tree leaf sharing its clips. Skip mirrored states, mismatched blend trees
  and empty body clips with reasons; report additive synced layers as unapplied;
  count unbound, Humanoid-owned, masked, translation-DoF and non-transform channels.
- A costume outfit's Avatar family (`<base>Costume<Name>`) has no controller of its own;
  it plays the base character's, used only when the outfit's own name matches nothing
  and still required to be unique.

## Controller sequences (Genshin and ZZZ)

- Controller reads export the base state machine graph (transitions, Any State,
  entry/exit selectors, named conditions). Sequences chain converted plain states
  only, from Any State targets, entry selectors, unreached states, then other edge
  targets. Selectors route by the first transition whose whole input holds; an
  unnamed input is never guessed past.
- A chain follows automatic exit-time edges or edges whose non-window conditions are
  a subset of the entry input, leaving at exit time (the later of exit time and
  window when the edge repeats the input) or the earliest window. Input edges need
  an exit time or window. Unity's default interruption applies: edges wait for the
  incoming transition, and a cycle closes only on its head if the closing transition
  completes before the head leaves. Speed other than 1 never joins. Windows are
  `NormalizedTime` (Genshin) or `FrameCount` (ZZZ). Runs inside a longer chain are
  dropped. Locomotion is game-code driven and never sequenced.
- With no ordinary continuation, a state's exit-time edges that each hold one named
  condition on the same parameter continue the chain when together they cover every
  value (e.g. `!= 1` and `!= 0`) and every branch plays the same clip with the same
  timing (a camera variant sharing one clip); any other mix stays unresolved. Both
  games use it.
- Genshin alone passes `release=True`: a chain's last state flagged `loop` continues
  through its one named, window-free conditioned edge to a direct plain state in the same
  sub-machine (path parent), as if the end input arrived after one loop pass (or at the
  edge's exit time) and then holding it for later routing. Selector destinations,
  other sub-machines, several candidates or an unflagged state end the chain.
  ZZZ keeps it off: its states share one coarse sub-machine, so nothing separates holds
  (`Action_Interact_01_Loop`) from the `Idle` AFK edge and `Walk`/`Run` loops, which
  would append `Idle_AFK_01` to nearly every chain.

## Props

- `gi_props.py` reuses ZZZ's attachment proof and `prop-v1` layout over meshes in
  the verified Avatar's bundle (GI tolerance). Timing comes from prefabs: renderers
  route only through explicit mesh pointer, a verified Avatar and a path under it,
  and every routed prefab must prove the prop's default visibility. A prop every prefab
  draws shows in every clip; one any prefab hides (spirits, burst forms) is timed by the
  ZZZ clip windows, shown only while a clip moves its own bones, and skipped when none does.
  Unproven visibility is skipped. Weapons live outside the bundle and are not exported. Names never
  decide. Textures follow ZZZ's byte-exact slot learning against the Asset's resolved role textures (a
  payload two roles share proves neither); a routed renderer whose material lacks a learned slot decides
  nothing, the others must agree; off-bundle pointers resolve through the limited file table.

## Skill objects (`gi_skill_objects.py`, preview-only name exception)

- Separate models with their own skeleton and clips, spawned and timed by encrypted
  gameplay configuration that is never read. Objects moving by root motion are
  skipped. Geometry keeps its own skin (at most 256 bones, LODs skipped); tracks are
  `prop-track-v2` (per frame and bone, f32 3x4 asset-space affine delta for the clip)
  with `socket` null and `track_layout`. Textures use the character's learned slots through the
  object's renderers (a generic-rig object's null-Avatar renderers count only inside a prefab whose
  Animator plays its controller). Report `skipped_props` (`kind`
  `skill_object`) and `skill_object_error`.
- Clip pairing: `Ani_SkillObj_<token>_<object>_<suffix>` pairs with the only body
  clip named `…_<token>_<suffix>` of the same length (within 1 ms); never choose
  between shared names. Otherwise names compare ignoring case, underscores and a
  `Bone` marker with its number, still needing one body clip, equal length and no
  other clip of the object claiming it.
- Controller runs: the object's own controllers (`Ani_SkillObj_<token>_<object>[_…]`,
  kept by the index) chain states the game plays without input. From any plain
  speed-1 state, each state's only unconditioned
  exit-time transition leads on until none remains. A run is named by its first
  state, controller-name-after-object plus that state, its first clip's name after
  the object's, the label of each effect prefab whose Animator plays the controller, and
  (from the entry state) the controller name after the object's alone. It pairs only with the one character clip whose length it fills and whose
  words a name has exactly (ignoring case, separators, `Bone` marker) or, failing
  that, whose first word a name starts with and whose other words it keeps in order;
  its clips then pair only through it. Length alone never pairs. A run no single
  clip fits may play through the leading steps of one derived character sequence
  when each step ends (within one 60 Hz frame) where a run state hands over or ends,
  the run fills the last step, and a name relates to the first step's clip;
  self-pairing clips keep their own track and multi-fit runs stay unpaired. Runs
  play states from exit time and offset, crossfade for the transition duration and
  hold a non-looping last state's end (up to one frame early, or any time early for a run
  named exactly for the character clip); a looping last state
  must start within the clip.
- Placement from Follow prefabs holding the object's Animator (by Avatar, or by
  playing one of its controllers): the Follow point (empty = character) plus the
  prefab's transforms below its root, the Animator transform replacing the Avatar
  root rest unless animated. Prefabs whose Animator plays the pair's own controller
  decide first and must agree; else agreeing prefabs; else the most specific
  `Eff_<family>_<label>[_<object>][_SkillObj]` named for the clip (label letter/number
  runs begin the clip suffix's), else generic `Eff_<family>_<object>`. Disagreement or
  an unproven flag or Animator skips the clip with a reason. A point no bone or clip defines stays at the character origin (assumption). A point is the
  only character Avatar bone with that last name, or outside the Avatar the paired
  body/streamer clip's own `Root/<point>` track (streamer only inside its mask);
  the mount follows position and rotation only (collapsed scale skips). The undefined
  `ShowR`/`ShowL` points use `CatalystR`/`CatalystL` and `WeaponR2` uses `WeaponR` (assumptions;
  the newspaper held there stays within 0.1 of the hands, 1.1 away at the origin). Tracks are
  baked per converted clip. Objects no Follow prefab holds sit at the character
  origin facing the same way, placed and timed by their own curves (scale included).
- Effect props (static models, `_effect_objects`): the prefab is the evidence. Its nodes are the
  skeleton (prefab rest; a node authored at scale 0 binds at 1, its clip grows it), each mesh
  must read unskinned and be proven drawn by default through its `MeshRenderer`, and is rigid
  to its node. Runs come from the Animator's controller; a run pairs only with the one
  character clip a state is named exactly after, may end before it (the last pose holds) and
  never spans sequences. Curves of nodes without meshes are ignored. Follow points no file
  defines (`HandItemL`/`R`, `ShowR`/`L`) alias the hand's weapon bone or catalyst point
  (an assumption). Skips are `kind` `effect_prefab`; unpaired effects are not reported.
- Plain effect clips of shared objects (`legacy_clip.py`): a clip with no muscle clip is a legacy clip,
  exported by path string with Hermite keys (`legacy: true`; infinite tangents hold, rotations normalize,
  a node below the skeleton or one that stays still is ignored, any other unlisted moving node rejects
  unless lenient). `SkillObj_<name>_ModelAvatar` is shared by characters; a character's only through a
  clip `Eff_Ani_<family>_...` moving nodes only that skeleton holds (which also owns its
  `Eff_Ani_SkillObj_<name>_...` clips). A clip pairs with the one character clip whose name ends with its
  words (numbers aside) and whose length it has, or any length if it loops. With no prefab,
  the object must stay within 0.5 of the `WeaponL`/`WeaponR` midpoint for most of the clip (character
  space), else it is skipped.
- A controller named for no object (`Ani_SkillObj_<token>_Camera_Show_02`) drives the one object whose
  skeleton holds every transform its clips animate; the rest of its name is its label. A run whose words are
  exactly a character clip's may end before it (the last pose holds). Family-named effect clips no shared
  skeleton alone holds are plain effects.
- Activation prefabs (`_activations`): a prefab `Eff_<family>_...` or `Eff_Avatar_<token>_...` whose Avatar-less Animator plays a controller (any state, any machine)
  with a clip switching a node of one object's skeleton on (a GameObject `m_IsActive` curve on a path hash it
  holds; others' ignored) mounts that object on its follow point: it exists only while the
  curve is on (once), from the start of the character clip it pairs with. The track keeps just those frames
  (`start`/`end` say when).
- Legacy effect props: a prefab whose root has a legacy `Animation` is an effect prop like an Animator one. Each clip is a run named by its part after
  `Eff_Ani_<family>_`, pairing by words with a character clip (may end early). Node curves pose the meshes;
  `m_IsActive` collapses a node's scale while off (an inactive mesh counts as shown). A follow point
  that is neither a bone nor animated by the character clip skips the prop.
- Prefab-played objects (`_played`): a prefab whose legacy Animation on a node named like one skeleton's root
  plays exactly one clip animating only that skeleton places the object on its follow point; that clip is a
  run named by the prefab's label (`Show02`), and a legacy clip of an Animation above the node that animates
  its path (scale, activation) is an envelope posed over the object's root. Avatar-less renderers in the
  prefab's block whose path begins at the node draw it.
- Twin props (`gi_pipeline.drive_twins`, `twin_parts.py`): a prop shaped like a captured component's
  native mesh that registers onto it as one rigid body (RMS 0.2%, worst 1.5% of the diagonal) is the model the
  mod already shows, never drawn twice. Where a prefab placed its clip (`placed`) or the registration leaves
  the part within 0.05 and 5 degrees, the part's bones follow the prop's paired bones in the track's frames;
  that needs skin only on bones no other component uses, 70% of each bone's weight on one prop bone, and a
  seamless swap (at window edges inside the clip the driven part lands within 0.1 of its own pose, which also
  proves the timing). Otherwise the part stays as captured. The prop is dropped either way (report:
  `driven_parts`, `skipped_props`).
- A costume outfit (`<base>Costume<Name>`) shows its own objects, effects and `Eff_Ani_` clips when the
  game names any, else its base's.
