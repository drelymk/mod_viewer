# Genshin skill objects (`gi_skill_objects.py`, preview-only name exception)

See [Genshin (GIMI) game extraction](game-extract-gimi.md).

## Object pairing and clips

- Separate models with their own skeleton and clips, spawned and timed by encrypted
  gameplay configuration that is never read. Objects moving by root motion are
  skipped. Geometry keeps its own skin (at most 256 bones, LODs skipped); tracks are
  `prop-track-v2` (per frame and bone, f32 3x4 asset-space affine delta for the clip)
  with `socket` null and `track_layout`. Textures use the character's learned slots through the
  object's renderers (a generic-rig object's null-Avatar renderers count only inside a prefab whose
  Animator plays its controller). Report `skipped_props` (`kind`
  `skill_object`) and `skill_object_error`.
- Name pairing (`_partner`, shared by every pair kind): words (ignoring case, separators, `Bone` marker) vs the
  suffix (after `_<token>_`) of a character clip no other shares. The first rule any name meets decides and
  must find one clip: same words; the clip's words then a part (`Show02_Doll`; most words wins); action word
  first, name's words in order; ending with them, numbers aside (shared-object effect clips). Length alone
  never pairs.
- Object clips `Ani_SkillObj_<token>_<object>_<suffix>` pair by the first two rules and equal length (1 ms).
  Claims on a clip compete by rule; the closest wins, ties (bar an exact own name) pair nothing. A clip or
  controller named for no object belongs to the one object whose skeleton holds all it animates.

## Controller runs

- Controller runs: the object's own controllers (`Ani_SkillObj_<token>_<object>[_â€¦]`) chain states played
  without input: from any plain speed-1 state, each state's only unconditioned exit-time edge leads on. A run
  is named by its first state, controller-name-after-object plus it, its first clip's name after the object's,
  labels of prefabs playing the controller, and (entry state) the controller name alone. It pairs by
  the first three rules with a clip it fills, or the first two with one it ends before (last pose holds); a
  run starting where another hands over on its own (`Idle01_02`) skips the part rule. Its clips then pair only
  through it. A run no clip fits may play through one derived character sequence's leading steps when each
  step ends (within a 60 Hz frame) where a run state hands over or ends, the run fills the last step and a
  name relates to the first step's clip; self-pairing clips keep their track, multi-fit runs stay unpaired.
  States play from exit time and offset, crossfade for the transition and hold a non-looping last state's
  end; a looping last state must start within the clip.

## Follow placement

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
  `ShowR`/`ShowL` points use `CatalystR`/`CatalystL` and `WeaponR2` uses `WeaponR` (assumptions). Tracks are
  baked per converted clip. Objects no Follow prefab holds sit at the character
  origin facing the same way, placed and timed by their own curves (scale included).

## Effect props and clips

- Effect props (static models, `_effect_objects`): the prefab is the evidence. Its nodes are the
  skeleton (prefab rest; a node authored at scale 0 binds at 1, its clip grows it), each mesh
  must read unskinned and be proven drawn by default through its `MeshRenderer`, and is rigid
  to its node. Runs come from the Animator's controller or legacy Animation; a run pairs by the first two
  rules through its state or clip name, or the prefab's label when the prefab plays one run
  (`Show01_WeaponL`), may end before the clip (the last pose holds) and never spans sequences. A run
  none pairs whose names lack numbers (`Show_Book`) plays with every numbered variant of its action
  (`Show_01`, `Show_02`), cut where each ends (assumption). Curves of nodes without meshes are ignored. Follow points no file
  defines (`HandItemL`/`R`, `ShowR`/`L`) alias the hand's weapon bone or catalyst point
  (an assumption). Skips are `kind` `effect_prefab`; unpaired effects are not reported.
- Plain effect clips of shared objects (`legacy_clip.py`): a clip with no muscle clip is a legacy clip,
  exported by path string with Hermite keys (`legacy: true`; infinite tangents hold, rotations normalize,
  a node below the skeleton or one that stays still is ignored, any other unlisted moving node rejects
  unless lenient). `SkillObj_<name>_ModelAvatar` is shared by characters; a character's only through a
  clip `Eff_Ani_<family>_...` moving nodes only that skeleton holds (which also owns its
  `Eff_Ani_SkillObj_<name>_...` clips). A clip pairs by all four name rules with a clip whose length it has,
  or any length if it loops. With no prefab,
  the object must stay within 0.5 of the `WeaponL`/`WeaponR` midpoint for most of the clip (character
  space), else it is skipped.

## Activation and prefab playback

- A controller named for no object (`Ani_SkillObj_<token>_Camera_Show_02`) drives the one object whose
  skeleton holds every transform its clips animate; the rest of its name is its label. A run whose words are
  exactly a character clip's may end before it (the last pose holds). Family-named effect clips no shared
  skeleton alone holds are plain effects.
- Activation prefabs (`_activations`): a prefab `Eff_<family>_...` or `Eff_Avatar_<token>_...` whose Avatar-less Animator plays a controller (any state, any machine)
  with a clip switching a node of one object's skeleton on (a GameObject `m_IsActive` curve on a path hash it
  holds; others' ignored) mounts that object on its follow point: it exists only while the
  curve is on (once), from the start of the character clip it pairs with. The track keeps just those frames
  (`start`/`end` say when).
- Legacy effect props: a root legacy `Animation` acts like an Animator; each clip is a run named after
  `Eff_Ani_<family>_`. `m_IsActive` collapses a node's scale while off (an inactive mesh counts as shown). A
  follow point neither a bone nor animated by the character clip skips the prop.
- Prefab-played objects (`_played`): a prefab whose legacy Animation on a node named like one skeleton's root
  plays exactly one clip animating only that skeleton places the object on its follow point; that clip is a
  run named by the prefab's label (`Show02`), and a legacy clip of an Animation above the node that animates
  its path (scale, activation) is an envelope posed over the object's root. Avatar-less renderers in the
  prefab's block whose path begins at the node draw it.

## Twin props and costumes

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
