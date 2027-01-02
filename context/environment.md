# Viewer environment

See [Frontend ownership](frontend.md).

## Environment and render passes

- Environment, outlines and render modes are viewer state, never staged INI or
  material reinterpretation. Preset floors composite in the background node (not
  geometry); cached IBL captures the floorless sky; ambient/hemisphere tints share
  the backdrop palette. Procedural floors only modulate that palette around its mean
  and fade detail by pixel footprint, as do sky clouds and stars (Night's moon and Milky Way
  band sit behind and above the model, inside the default home view). Displayed backdrops (Default's vignette
  included) are dithered; IBL captures never are. Presets tint/scale/aim the shared
  material viewer rim through uniforms, never extra directional lights: it wraps the
  preset's light direction (backlit edges strongest, a floor on the rest of the
  outline) and stays off geometry whose normal turns inside a pixel. Displayed
  atmosphere skies draw a soft sun after tone mapping; their IBL captures have no
  sun. The backdrop draws after the opaque depth writers, depth-tested at the far
  plane (`background-order.js`), and before any opaque item that writes no depth
  (outline hulls, overlays), which it would otherwise paint over. The one
  shared mirror is the only reflector: one no-bounce pass per frame, composited into
  the backdrop (masked by reflected depth), never geometry. Default and Night use it
  (Night has no procedural floor; it also reflects its direction-only sky about the
  ground plane, with the same fade, in the backdrop shader rather than a pass; the
  model's reflection occludes that sky reflection, so stars and moon never show through it).
  Precompiles warm the mirror pass too, at the nesting depth of the last frame that drew
  its backdrop, held or not (three keys render contexts by depth), and the mirror never
  draws while three precompiles.

## Preset transitions

- Default prepares a neutral studio reflection capture while retaining its
  backdrop and lights. Outdoor and Sunset add broad preview softboxes to their
  sky captures, and Night adds a front softbox to its room capture. These
  cards exist only in IBL captures.

- Selecting a preset (or restoring the saved one at startup) only requests it: the shown
  preset stays whole until the request's sky capture, staged backdrop pipeline
  (`backdrop-precompile.js`) and lawn are ready, then backdrop, lights and IBL swap in one
  frame; a prepared preset swaps at once and a superseded request stops at its next step.
  Meanwhile the shown backdrop and lawn fade to a dim grey through one uniform already
  in their shaders (never in captures or the model), so the fade changes no shader.
  Presets never re-key model shaders: the accent light is always visible (dark in Default)
  and the IBL is one `scene.environmentNode` whose value swaps (a neutral black target and
  intensity 0 for none). three caches a layout function's code from the first shader that
  uses it, in another declaration order, so a backdrop gets a throwaway node build before
  its staged compile, or the shown one misses the pipeline cache. Staging covers the direct
  main pass only. Bloom builds its backdrop on first draw.

## Outdoor lawn

- The outdoor presets' lawn is the one environment geometry: a static blade mesh
  (`grass-field.js`) in model-size units on the locked ground frame, added hidden at
  startup so presets never change scene children, shown only once its shaders
  precompile, never raycast (`isViewerGround`), never casting shadows, and collapsed
  when seen from under the floor. It takes the model's shadow only from the shadow
  controller's `receiverShade` (the receiver's maps, shade and opacity, its floor
  projection at a low key), never through lighting too, so blades darken exactly as the
  turf between them. The controller owns the key's one `ShadowNode`
  (`light.shadow.shadowNode`); the floor-projection map redraws only while the floor
  uses it. The blades cast no shadows of their own (flattened blade shadows read as hard
  stripes): they are lit as translucent ribbons, every term continuous in sway and camera
  (no per-blade sign flips or sharp highlights) and none below a pixel's width, so they
  never flicker; under them the turf dims by a baked
  map of where they stand (`stand`), each blade's foot darker still at close range,
  and shows earth near the camera (`lawnTurf`). A blade's root takes the floor's own
  colour there (`lawnGround`: the backdrop's turf, pool, glow, `lawnTurf` and coast
  before haze, from the shown preset's floor uniforms, shadowed like the blade), so it
  stands in its contact shade rather than floating; on soil and sand, scaled by how
  bare of turf it is (`coastGround`'s formula, shared with the floor), the floor's
  colour reaches well up the blade. In full turf only the root takes it: longer
  floor-coloured parts in front of the model merge into a raised slab of ground its
  feet seem to sink into. Flowers share the lawn mesh and stem sway. Turf and
  blades share cloud shade. All scenery shares `createWindClock`, advancing only
  on drawn frames (one step at most after a pause). Ambient motion's `keepRendering`
  lease adds 30/s only where no other frame drew. Captures stay still, including
  clouds and ridges reflected in water.
  The turf floor matches the blades' colour and starts its haze where they end. The lawn
  is an island: blades and floor (`water.js`) share one shore and beach-width formula
  (JS and TSL forms in `grass-field.js`), so blades thin exactly where the turf gives way
  to sand and none stands in the water. The water samples the preset's own sky capture
  (also in nodes built after it is set; a palette stand-in until it exists), never a
  mirror pass, so it never shows the model; its ripples are one baked, mipmapped slope
  texture whose lost slope becomes roughness. Ripples, streaks, glints and beach foam
  move on the wind clock.

## Model fit and lighting

- A displayed model's visible parts precompile their main pass concurrently while viewport
  frames are held (`holdRendering`, bounded) and the loading overlay stays up; the load
  itself continues. Its mirror pass is held (`holdReflection`: no draw, no reflected model,
  never a stale one) until it is warmed after that first frame.
  Warm-ups that run while frames draw (Asset Fill, props) stay serial, so builds never pack
  between two frames.
- Model fit puts the manual key above the home frame, equally forward and left at 45Â°
  elevation. Presets tint it at constant luminance. Environment light hides the handle
  and fixes the key at 100%, using the manual position in Default and Studio, the
  window in Indoor, the sun in Outdoor and Sunset, and the moon in Night. It follows
  the shown preset. Disabling it restores manual position and intensity. Save its
  checkbox as `viewerPreferences.environmentLight`.

## Character lighting looks

- `characterLook` is an explicit viewer preference. Missing values use Classic.
  Looks multiply the existing slider values without writing them. Reset restores
  Classic and the lighting sliders. Environment light controls the key direction
  in every look.
- The Environment panel exposes the four looks in an icon-only circular menu.
  Tooltips describe each look. Selecting a failed look again explicitly retries it.
- Neutral looks use the cached Default room capture for the subject. Water keeps
  its own preset probe. Capture preparation is shared with Default, off the frame
  path. Keep the displayed look and its reflections intact until the room is
  ready. Only the latest selection may commit. Failure keeps the displayed look
  and offers an explicit retry. Passive scene changes never retry a failed room.
  Disposal prevents pending work from generating or applying a capture.
- Environment Matched uses the shown preset and a bounded key. When the key
  follows a preset direction, suppress its competing accent. The actual key
  remains the source of face shading and floor shadows. Non-key light uses a
  broad diffuse response in the new looks.
- Scale diffuse IBL separately from specular radiance before physical lighting.
  Keep native response gates, AO, emission and debug outputs intact. The new
  budgets retain the global no-tone-mapping contract and add no render pass.

## Floor and shadows

- Floor, grid and shadow receiver share one ground frame locked from the visible
  rest-pose base (never padded animation bounds) at fit/load, re-anchored only by
  quarter turns or Reset View. The camera near plane never clips the visible
  floor; the home view leaves room under the model for floor and mirror. The shadow
  receiver multiplies the floor toward the preset's shade (sky / (sky + key) per
  channel), never paints over it, and keeps other render targets darkening by its
  darkest channel, as a black shadow did. It is double-sided and stays shown from below the floor until the camera is
  more than 45 degrees under the ground centre; the mirror stays floor-only. Selecting a game-rig clip seats its height once on
  the Avatar ground (y = 0 through the `mesh-space` root); stopping restores the
  rest base. Shadow frustums grow in model-scaled steps and snap to texels.
- Child inverted hulls share geometry and use slope- and pixel-density-aware
  depth bias. Wireframe/debug keep outline preferences. The key tints Studio
  outlines. Selection stays yellow with a width floor.
