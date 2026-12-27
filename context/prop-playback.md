# Game clip props

See [Game-clip animation playback](animation-playback.md).

- Props are listed in manifest `props` (`Animation/Props/`, content-addressed
  `prop-v1` blocks: f32 position/normal/UV, u16x4 joints, f32x4 weights, u32
  triangles); catalogs expose `animation_props`. The viewer loads props per clip: a
  load names the clips about to play and the props it already holds, and the backend
  publishes only props that show in those clips (geometry and textures only for props
  not yet held, otherwise just the clip's track/windows) after checksum/range checks.
  Loads are serialized, so releasing the previous call's URLs never cuts a fetch;
  textures go through one publication per animation session. Prop failures never
  block clips. Texture checksum results are memoized per file identity
  (`app.assets.verified_files`), so later sessions of the Asset skip rereading them.
- Playback skins props with each clip's bone deltas outside the editable rig and
  shows them only while a clip is applied (never at rest, in manual posing or after
  Stop), following the body mesh's model transform. Textured props use the body's
  game material profile and the shared registry under prop-scoped keys released on
  disposal. Held props stay loaded across clips and rig objects of the same
  animation session; a prop that fails to pose is dropped, never thrown into the
  playback frame. Windowed props (`visible` or track `start`/`end`) show only inside a
  window of the playing clip; props without windows (older libraries) show whenever
  a clip is applied. An abandoned or failed prop load disposes what it built.
- The Show props toggle (on by default; beside Stop in the playback dock, mirrored
  in the Weight/Rig animation section, shown only when the rig has props) shows or
  hides all props at once.
- Hide still characters (on by default; dock button and Weight/Rig checkbox, shown only for
  rigs with characters): a prefab's characters are the subtrees under the bone after the
  trunk all mesh bones share, valid only with two or more and no mesh skinned across them.
  A clip's `keyed_bones` (both clips during a crossfade) decide which characters move;
  the others' meshes are filtered from playback visibility, trunk-only meshes stay, and a
  clip without keyed bones or moving no character hides nothing. Never changes manual visibility.
