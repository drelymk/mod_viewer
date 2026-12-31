# Genshin (GIMI) game extraction

See [Genshin skill objects](gimi-skill-objects.md).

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
  meshes, renderers and `Ani_SkillObj_<token>_` clip CABs, plus `Follow` rows (index `gi-10`): prefab roots
  with a `MoleMole.MonoEffectPluginFollow` component (by in-file MonoScript class), its point (first
  serialized field; null unless a length-prefixed printable name), enabled flag, and each Animator or legacy
  Animation below (Avatar/controller or clip pointers, local transforms from the root's child, the static
  meshes at or below it). Kept: rows with a kept skill object's Avatar or controller, and every
  `Eff_<family>_...` or `Eff_Avatar_<token>_...` prefab with the controllers, clips, static meshes and
  material files it points to. Pointers resolve only by case-insensitive CAB + PathID; a CAB in
  several blocks is ambiguous.

## Material textures

Prefer exact top-mip fingerprints. During extraction only, compare unmatched
BC7 maps against same-size BC7 captures on the proven component with the shared
WuWa full-image matcher. Prefer decoded equality over a near match. Skip ties
and competing native images. Record only the verified capture digest per draw
in `bc7_matches`, retaining the native fingerprint. Loading accepts only exact
native or recorded capture bytes. Never decode for this fallback at load time.

Mode-1 embedded eye masks may omit `_UseEyeMask`. Explicit off still disables
the effect. Bound the disc radius by the UV center-to-corner distance.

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
  timing; any other mix stays unresolved. Both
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
  draws shows in every clip; one any prefab hides is timed by the
  ZZZ clip windows, shown only while a clip moves its own bones, and skipped when none does.
  Unproven visibility is skipped. Weapons live outside the bundle and are not exported. Names never
  decide. Textures follow ZZZ's byte-exact slot learning against the Asset's resolved role textures (a
  payload two roles share proves neither); a routed renderer whose material lacks a learned slot decides
  nothing, the others must agree; off-bundle pointers resolve through the limited file table.
