# WuWa props

See [WuWa (WWMI) game extraction](game-extract-wuwa.md).

## Evidence and textures

- Export a prop only with evidence of both attachment and timing (blueprint and
  effect props below). The regular weapon is not exported: nothing read says when
  it is drawn, so do not add it from model descriptions, ConfigDB tables or picks.
- Textures try HD then UHD. A material parameter takes a role only when its top mip
  is byte-identical to a captured texture of that role on a proven body section,
  or, for a role no parameter matches exactly, a same-sized texture decodes within
  8 levels per channel (game updates re-encode slightly). A parameter proving two
  roles stays unproven; several may prove one role. A role whose proven parameters
  name different textures is left out. Write the top mip unchanged as a single-mip
  DX10 DDS; V flips like every mesh. Report `prop_error`, `skipped_props`,
  `texture_error`. A prop id covers geometry and animation fields.

## Blueprint components

- Blueprint props: a construction-script component (`SCS_Node` under
  `CharacterMesh0` with an `AttachToName` socket, mesh from the most derived
  template, weapon cases excluded, no relative offset beyond 1e-3) that the
  character's notifies show while the prop's own animation plays. Geometry keeps its
  own skin (at most 256 bones) at the socket's rest world. Name exception (the game
  pairs these in animation blueprints): the prop sequence in the prop mesh's folder
  on its skeleton named after the clip exactly or with `_<suffix>` (longest clip name
  wins), same frame interval (it may outlast the clip: the clip ends before its extra frames); it pairs with every same-named
  clip it fits, and a clip paired twice is not guessed, except through the component's
  own animation blueprint: the template's `AnimClass` ABP lists its sequences in keyed
  `{"Key", "Value": AnimSequence}` maps, and exactly one candidate among them is the
  pair (a left/right pair of one name on a shared mesh) only for clips whose submesh
  control notify (`MeshName`, visible-at-start on) shows that component. A sequence
  only a sibling component's ABP lists is never this component's (the other hand's
  motion), and a clip with no name pairing pairs through the exact key it is listed
  under (`SpDodge_2` -> `SpDodge2`) unless a sibling lists that key and the notifies do
  not name this component. Unreadable or map-less ABPs, several ABPs per component and
  sequences outside the prop folder change nothing (name pairing alone). Bake `prop-track-v1` tracks
  (per frame and bone, asset-space translation + quaternion relative to the rigid
  socket rest). A sequence authored in character space (every frame's root `pose * rest^-1`
  within 5 cm and 5 degrees of the socket's own clip world, which itself leaves the
  origin) already carries the socket's motion: it bakes as `pose * rest^-1 * anchor^-1`
  into a second prop with a null socket, never played on top of the socket (that
  applied the hand's motion twice; Phoebe's staff in `Stand2`).
  A one-bone component with no paired animation in a clip still shows where that
  clip's `TsAnimNotifyStateChangeSlot` (`ComponentName` onto its own socket) and
  `TsAnimNotifyStateHideMesh` (`Hide` explicitly false) windows overlap (absolute notify
  times, clamped to the clip): a still two-frame track held at rest, one prop per window
  index. Its pose there is an assumption (the prop's ABP graph is unreadable).

## Visibility windows

- Show windows: `OtherCaseN` components are `bVisible: false` by default; the game shows
  them in `TsAnimNotifyStateSubMeshControl_C` windows (`MeshName`, visible-at-start,
  absolute times) on the clip itself and on its `AM_*` montages (`pipeline.submesh_windows`,
  `montage_windows`, `merge_windows`). A montage counts only when it plays exactly one
  converted clip from its start (notify times are montage seconds, scaled by the play
  rate); montages of one clip that disagree (count or a bound > 0.05 s) give no window and
  a montage without windows for a component says nothing; clip and montage windows add up.
  A blueprint prop with windows for a clip shows only inside them: its track is cut to
  the window's frames (snapped, a track ending inside its window holds its last frame)
  and a clip's later windows are further props with the same geometry; a clip with only
  other components' windows hides it; with none it plays whole unless its socket
  stays at rest or its template is `bHiddenInGame` (then only in windows). Any component,
  whatever its bones, with windows in a clip but no prop sequence named for the clip
  (exactly or `<clip>_<suffix>`, timing ignored) and no ABP key for the clip name is held
  at rest inside each window (still two-frame identity tracks; Hiyuki's scabbard). The notify's end dissolve is
  not reproduced (prop hides at the window end).

## Scale and track serving

- Prop sequences keep their PSA scale keys (the game hides props by
  scaling a bone to 0 and resizes them); a key is relative to the bone's rest scale (a
  key of 1 draws the built size, as frame dumps show for a rest scale other than 1).
  A prop whose sequences scale any bone off its rest scale bakes every track as
  `prop-track-v2` affine rows instead, for blueprint and effect props alike. Manifest
  props carry `socket`, `bone_count`, `tracks` (clip id -> file, sha256, frame_count,
  duration, window `start`/`end`) and, when affine, `track_layout`.
- Serving checks every track and publishes one fresh single-use blob of the
  session's clips per load; a prop lacking a track for any session clip is left
  out. Playback applies the socket's clip transform over the track sampled at clip
  time minus window start, holding the last frame (crossfades hand over halfway).

## Effect meshes

- Effect props are meshes a clip's own effect notify spawns, reproduced as the
  game's effect scripts run them (`AnimNotifyStateEffect`, `EffectModelGroupSpec`,
  `EffectModelSkeletalMeshSpec`, `EffectSpec`, `EffectLifeTime`). `pipeline.sequence`
  keeps each `AnimNotifyStateEffect_C` as facts (asset, `SocketName`, `Attached`,
  `FasterStop`, times, settings). Groups (`EffectModelGroup_C`) list models with
  `Value` delays; a notify may name one `EffectModelSkeletalMesh_C` directly (only
  its own lifetime applies), which names `SkeletalMeshRef` and the once-played
  `AnimationRef`. Mesh, animation (possibly another
  folder on an identical-bone skeleton), placement and timing all come from game
  data; nothing pairs by name. An animation an effect plays belongs to that effect,
  so blueprint pairing never claims it; if unreproducible the prop is absent.

## Effect placement and timing

- Effect placement: attached effects follow their socket (a unique rig bone);
  `Attached` defaults on. Unattached ones are placed once at the socket's clip-pose
  world at spawn (`socket` null). Socketless ones sit at the mesh origin, accepted
  only while the clip's root bones rest at spawn. Notify `Location`/`Rotation`/`Scale`
  and group/model transforms (`Constant`, or axis curves only with `bUseCurve`; Rotation
  axes are Roll, Pitch, Yaw; curve time counts from that level's start) compose socket
  x notify x group x model; offsets after the mesh animation's last frame hold its value.
  An attached effect whose animation is authored in character space on the socket
  (`in_component_space` against the socket's clip world from the spawn, no offsets, in
  every clip that plays it) already carries the socket's motion: it bakes without the
  socket as a null-socket prop, like a blueprint prop (the Team_Stand2 bow on `WeaponProp01`).
- Effect timing: spawn at the notify's absolute start; the mesh plays after its
  group delay; each level has a `StartTime`/`LoopTime`/`EndTime` lifetime that ends
  after their sum without a loop, or with one lives until the notify ends and then
  plays out unless `FasterStop` (default on) stops it. A mesh model's `LoopTime` of exactly -1 is an unbounded loop (lives until the notify ends, then only `EndTime`); inferred from the game's 65 such models, never a group's, not from its script. Other negative stages are rejected. Hide when either level ends
  and never after the clip (`ContinuousLoop` only concerns particle groups).
  Settings are classified by `wuwa_effect_settings`: handled, ignored, or blocking
  unless at a neutral value. Unknown settings never drop a mesh; the prop's report
  entry lists them as `unverified_settings` (report only). Blocking ones (`NotRealAttach`,
  `AttachLocationOnly`, `AttachLocationTime`, tag gates `PlayNeedTags`, `HideFrames`,
  looping mesh animations) go to `skipped_props` (`kind` `effect`), never approximated.
  The animation must convert
  onto the mesh's own bones. One mesh at one placement is one prop; the n-th spawn
  is the n-th instance. Tracks carry the clip window and hold their last frame.
