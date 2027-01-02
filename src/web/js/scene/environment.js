// Viewer-only environment moods. This module deliberately knows nothing
// about mods, meshes, INIs, or the Python bridge.

import * as THREE from 'three/webgpu';
import {
  Fn,
  If,
  atan,
  cameraPosition,
  clamp,
  color,
  cos,
  exp,
  float,
  floor as cellOf,
  fract,
  fwidth,
  interleavedGradientNoise,
  length,
  max,
  min,
  mix,
  mx_cell_noise_float,
  mx_fractal_noise_float,
  mx_noise_float,
  mx_worley_noise_float,
  neutralToneMapping,
  normalize,
  normalWorldGeometry,
  pmremTexture,
  reflector,
  screenCoordinate,
  screenUV,
  screenSize,
  sin,
  smoothstep,
  step,
  uniform,
  vec2,
  vec3,
  vec4,
  varyingProperty,
} from 'three/tsl';
import { SkyMesh } from 'three/addons/objects/SkyMesh.js';
import { DEFAULT_SHADOW_SHADE } from './character-shadow-controller.js';
import { WIND_DIRECTION, cloudShade, createGrassField, lawnTurf } from './grass-field.js';
import { createWindClock, loadingFade, resolved } from './procedural.js';
import { coastGround, coastSurface, createRippleTexture, createSkyProbe } from './water.js';

const freeze = Object.freeze;

function deepFreeze(value) {
  if (value && typeof value === 'object' && !Object.isFrozen(value)) {
    Object.values(value).forEach(deepFreeze);
    freeze(value);
  }
  return value;
}

function makeAtmosphere(sunElevation, sunAzimuth, sky, exposure, groundColor) {
  const direction = new THREE.Vector3().setFromSphericalCoords(
    1,
    THREE.MathUtils.degToRad(90 - sunElevation),
    THREE.MathUtils.degToRad(sunAzimuth),
  );
  const daylight = THREE.MathUtils.smoothstep(direction.y, 0, 0.7);
  const { cloudCoverage, cloudDensity, cloudElevation, cloudScale, ...scattering } = sky;
  return deepFreeze({
    sky: scattering,
    clouds: {
      coverage: cloudCoverage,
      density: cloudDensity,
      elevation: cloudElevation,
      scale: cloudScale,
    },
    sunDirection: direction.toArray(),
    sunColor: new THREE.Color(0xffa35c).lerp(new THREE.Color(0xfff2df), daylight).getHex(),
    sunIntensity: THREE.MathUtils.lerp(0.35, 0.7, daylight),
    exposure,
    groundColor,
  });
}

const OUTDOOR_ATMOSPHERE = makeAtmosphere(
  50,
  -45,
  {
    turbidity: 2.5,
    rayleigh: 0.8,
    mieCoefficient: 0.003,
    mieDirectionalG: 0.75,
    cloudCoverage: 0.45,
    cloudDensity: 0.9,
    cloudElevation: 0.5,
    cloudScale: 0.0011,
  },
  0.25,
  0x6b5a47,
);
const SUNSET_ATMOSPHERE = makeAtmosphere(
  5,
  -160,
  {
    turbidity: 6,
    rayleigh: 2.5,
    mieCoefficient: 0.006,
    mieDirectionalG: 0.82,
    cloudCoverage: 0.45,
    cloudDensity: 0.85,
    cloudElevation: 0.45,
    cloudScale: 0.0009,
  },
  0.5,
  0x574849,
);

const INDOOR_DAYLIGHT = 0xd8eaff;
const atmosphereAccent = (atmosphere) => ({
  color: atmosphere.sunColor,
  intensity: atmosphere.sunIntensity,
  position: atmosphere.sunDirection,
});

/**
 * One definition per preset.
 *
 * - palette: one colour script for the backdrop, the background floor and the
 *   derived ambient/hemisphere tints, so models pick up the tint shown behind
 *   them. Atmosphere zenith/horizon colours approximate the scattering sky.
 * - accent: preset light, positioned relative to the model target.
 * - rim: tint and strength scale for the materials' viewer rim, so silhouettes
 *   pick up the backdrop instead of a separate directional light, and
 *   optionally the direction of the light it wraps (default: lightDirection).
 * - key: the colour the movable key light leans toward (the preset's sun, moon
 *   or room light); its brightness and position stay the viewer's.
 * - shadow.sun: light reaching the floor from the key relative to the sky
 *   light. It sets how dark the model's floor shadow is and how much of the
 *   sky's colour it takes.
 * - lights: baseline intensities until the IBL capture is ready (or if it fails).
 * - ibl: environment intensity and the lighter fill used once IBL is active.
 * - floor: in model-size units, so tiny and huge mods share one composition.
 *   `surface` picks the procedural material (matte sweep, varnished wood
 *   boards or turf); `color` replaces the palette's floor colour for it alone,
 *   `glow` lights it looking into the sun and its haze starts `clear` of the
 *   model. With `water`, the floor is the grass field's island: grass gives out
 *   over sandy `soil` onto a beach of `sand`, then `shallow` water deepening to
 *   `deep` that mirrors the sky capture (never the model) with sun `glitter`.
 *   A preset with `mirror: true` and no floor uses Default's faded model
 *   mirror instead.
 * - grass: blade colours (root, tip, dry `straw` and the `dry` share) and how
 *   much light `transmit`s through the tips of the lawn around the model.
 * - backdrop: room key spill, daylight wash, optional horizon `glows` (neon
 *   that hums on the wind clock) and an
 *   optional `night` sky (star brightness, moon colour and direction, placed
 *   behind and above the model inside the home view).
 * - capture: the room baked into PMREM for indoor presets. Dark capture walls
 *   leave metals and shadow-facing surfaces almost black, so rooms carry broad
 *   bounce as well as softbox highlights.
 */
const PRESET_DEFINITIONS = deepFreeze({
  studio: {
    palette: {
      zenith: 0xa3a3a3,
      horizonToward: 0xaca59b,
      horizonAway: 0x959aa1,
      floor: 0x7e7e7e,
      sun: 0xffffff,
      bounce: 0.24,
    },
    accent: { color: 0xffffff, intensity: 0.08, position: [-4, 6, 5] },
    // The rim follows the capture's back softbox, not the front accent.
    rim: { color: 0xf4f8ff, strength: 2.2, direction: [0, 2.5, -5.5] },
    key: 0xffffff,
    shadow: { sun: 0.47 },
    lights: { ambient: 0.32, hemisphere: 0.36 },
    // Broad neutral IBL lifts faces and fabric without adding a competing
    // light source beside the movable inspection key.
    ibl: { intensity: 0.85, ambient: 0.1, hemisphere: 0.23 },
    backdrop: { spill: 0.22, daylight: 0 },
    floor: {
      surface: 'sweep',
      base: 0.48,
      pool: 1.12,
      poolRadius: 0.72,
      haze: 1.65,
    },
    capture: {
      room: { color: 0xa6a6a6, size: [18, 12, 18], y: 1 },
      floorY: -4.95,
      mainCard: { intensity: 1.7, distance: 6, size: [7.0, 5.5] },
      cards: [
        {
          color: 0xf5f7fa,
          intensity: 0.8,
          position: [5.0, 2.2, 3.5],
          size: [4.5, 5.5],
        },
        {
          color: 0xffffff,
          intensity: 0.7,
          position: [0, 4.8, 0],
          size: [7.0, 4.0],
        },
        {
          color: 0xf7f7f7,
          intensity: 1.25,
          position: [0, 2.5, -5.5],
          size: [6.0, 3.0],
          target: [0, 1, 0],
        },
      ],
      roomLight: { color: 0xffffff, distance: 2.0 },
    },
  },
  indoor: {
    palette: {
      zenith: 0x5e4b3b,
      horizonToward: 0x74767d,
      horizonAway: 0x735a46,
      floor: 0x866044,
      sun: INDOOR_DAYLIGHT,
      bounce: 0.48,
    },
    accent: { color: INDOOR_DAYLIGHT, intensity: 0.5, position: [-5, 2.5, -7] },
    rim: { color: 0xffd9b0, strength: 1.8 },
    key: 0xffd6ab,
    shadow: { sun: 0.6 },
    lights: { ambient: 0.24, hemisphere: 0.32 },
    ibl: { intensity: 0.65, ambient: 0.18, hemisphere: 0.26 },
    backdrop: { spill: 0, daylight: 0.04 },
    floor: {
      surface: 'wood',
      base: 0.5,
      pool: 0.55,
      poolRadius: 1.0,
      gloss: 0.23,
      haze: 3.2,
    },
    capture: {
      room: { color: 0xb99a7b, size: [18, 10, 18], y: 2 },
      floorY: -2.95,
      mainCard: { intensity: 3.0, distance: 8, size: [3.8, 3.2] },
      cards: [
        {
          color: 0xffe2bf,
          intensity: 0.75,
          position: [0, 6.5, 0],
          size: [7.0, 5.0],
        },
        {
          color: 0xffc58f,
          intensity: 1.3,
          position: [5.0, 1.0, 1.5],
          size: [6.0, 4.5],
        },
      ],
      roomLight: { color: 0xffd6ab, distance: 1.5 },
    },
  },
  outdoor: {
    atmosphere: OUTDOOR_ATMOSPHERE,
    reflectionCards: [{ color: 0xe8f1ff, intensity: 0.85, position: [0, 3, 8], size: [8, 6] }],
    palette: {
      zenith: 0x5a8ccc,
      horizonToward: 0xe6dfcf,
      horizonAway: 0xb9cde0,
      floor: OUTDOOR_ATMOSPHERE.groundColor,
      sun: OUTDOOR_ATMOSPHERE.sunColor,
      bounce: 0.29,
    },
    accent: atmosphereAccent(OUTDOOR_ATMOSPHERE),
    rim: { color: 0xd6e6ff, strength: 1.8 },
    key: OUTDOOR_ATMOSPHERE.sunColor,
    shadow: { sun: 1.0 },
    lights: { ambient: 0.36, hemisphere: 0.55 },
    // Keep the blue sky in reflections, with less saturated indirect fill
    // carrying shadow-facing skin and white fabric instead of extra sunlight.
    ibl: { intensity: 1.0, ambient: 0.22, hemisphere: 0.38 },
    floor: {
      surface: 'turf',
      color: 0x5e7338,
      base: 0.9,
      pool: 0.12,
      poolRadius: 1.2,
      gloss: 0,
      haze: 5,
      clear: 1.2,
      glow: 0.25,
      water: { sand: 0xc9b48a, soil: 0x9a8a5e, shallow: 0x3f8a80, deep: 0x14405a, glitter: 0.6 },
    },
    grass: { root: 0x587a2c, tip: 0x93b257, straw: 0xb9a76c, dry: 0.12, transmit: 0.5 },
  },
  sunset: {
    atmosphere: SUNSET_ATMOSPHERE,
    reflectionCards: [{ color: 0xffe1c5, intensity: 0.8, position: [0, 3, 8], size: [8, 6] }],
    palette: {
      zenith: 0x34405f,
      horizonToward: 0xf09a5e,
      horizonAway: 0x6b6683,
      floor: SUNSET_ATMOSPHERE.groundColor,
      sun: SUNSET_ATMOSPHERE.sunColor,
      bounce: 0.26,
    },
    accent: atmosphereAccent(SUNSET_ATMOSPHERE),
    rim: { color: 0xffa456, strength: 2.95 },
    key: SUNSET_ATMOSPHERE.sunColor,
    shadow: { sun: 0.8 },
    lights: { ambient: 0.24, hemisphere: 0.44 },
    ibl: { intensity: 0.8, ambient: 0.14, hemisphere: 0.26 },
    floor: {
      surface: 'turf',
      color: 0x715e33,
      base: 0.85,
      pool: 0.18,
      poolRadius: 1.2,
      gloss: 0,
      haze: 5,
      clear: 1.2,
      glow: 0.6,
      water: { sand: 0xa88b6a, soil: 0x8a7350, shallow: 0x55585a, deep: 0x1f2438, glitter: 1 },
    },
    // Drier, golden grass that the low sun behind the model shines through.
    grass: { root: 0x594125, tip: 0xc49048, straw: 0xe0ac66, dry: 0.35, transmit: 2.65 },
  },
  // Moonlit night: a dark violet backdrop, a cool backlight and neon panels in
  // the reflection capture, so glossy and emissive parts have something to
  // catch while the inspection key still lights the front.
  night: {
    palette: {
      zenith: 0x0a0e1c,
      horizonToward: 0x36244f,
      horizonAway: 0x10263a,
      floor: 0x2c303b,
      sun: 0xa9c1ff,
      bounce: 0.3,
    },
    accent: { color: 0xa9c1ff, intensity: 0.35, position: [-4, 5, -6] },
    rim: { color: 0xff6ad5, strength: 3 },
    key: 0xa9c1ff,
    shadow: { sun: 0.5 },
    // Model fill matches Default's ambient/hemisphere levels; the backdrop is
    // lit by the palette alone, so it stays dark.
    lights: { ambient: 0.55, hemisphere: 0.35 },
    ibl: { intensity: 0.8, ambient: 0.55, hemisphere: 0.35 },
    // Glows face the capture's neon cards so backdrop and reflections agree; they
    // hum gently on the night sky's clock.
    backdrop: {
      spill: 0.3,
      daylight: 0,
      glows: [
        {
          toward: [-5.5, -2.5],
          color: 0xff3fb4,
          strength: 0.42,
          sharpness: 40,
        },
        { toward: [5.5, -3.5], color: 0x2fd6ff, strength: 0.42, sharpness: 40 },
      ],
      // About 22 degrees up and 11 degrees left of straight behind the model:
      // clear of the floating side docks, with its top edge under the header.
      night: {
        stars: 1,
        moon: 0xe6ecff,
        moonDirection: [-0.18, 0.369, -0.911],
      },
    },
    // No procedural floor: the model is grounded by Default's faded mirror.
    mirror: true,
    capture: {
      room: { color: 0x1c2030, size: [18, 10, 18], y: 2 },
      floorY: -2.95,
      mainCard: { intensity: 1.4, distance: 8, size: [3.5, 3.5] },
      cards: [
        {
          color: 0xdce7ff,
          intensity: 0.75,
          position: [0, 3, 8],
          size: [8, 6],
        },
        {
          color: 0xff3fb4,
          intensity: 2.4,
          position: [-5.5, 1.5, -2.5],
          size: [1.6, 5.0],
        },
        {
          color: 0x2fd6ff,
          intensity: 2.2,
          position: [5.5, 1.5, -3.5],
          size: [1.6, 5.0],
        },
        {
          color: 0x6f5bff,
          intensity: 0.6,
          position: [0, 6.5, 0],
          size: [7.0, 5.0],
        },
      ],
      roomLight: { color: 0x8a96ff, distance: 1.5 },
    },
  },
});

const PMREM = freeze({ size: 256, sigma: 0, near: 0.1, far: 100 });
const CAPTURE_ROOM_LIGHT_INTENSITY = 50;
const DEFAULT_FLOOR_SCALE = 2;
const SKY_TINT = 0.35;
const GROUND_TINT = 0.65;
const AMBIENT_TINT = 0.2;

function tintTowards(base, strength) {
  const peak = Math.max(base.r, base.g, base.b, 1e-6);
  return new THREE.Color(1, 1, 1).lerp(base.clone().multiplyScalar(1 / peak), strength);
}

// The key keeps its brightness: a preset only turns its hue part of the way
// toward the preset's own light.
const KEY_TINT = 0.45;
// How much of the sky's and key's hue the floor shadow compares.
const SHADOW_TINT = 0.6;

const linear = (hex) => new THREE.Color(hex);

// Ambient sky light weights the zenith over both horizons.
function skyLightOf(palette) {
  return linear(palette.zenith)
    .multiplyScalar(0.6)
    .add(linear(palette.horizonAway).multiplyScalar(0.5))
    .add(linear(palette.horizonToward).multiplyScalar(0.25));
}

/** The key light's colour (linear RGB, luminance 1) for a preset's `key`. */
function deriveKeyColor(hex) {
  const tint = new THREE.Color(1, 1, 1).lerp(linear(hex), KEY_TINT);
  const luminance = 0.2126 * tint.r + 0.7152 * tint.g + 0.0722 * tint.b;
  return tint.multiplyScalar(1 / Math.max(luminance, 1e-6)).toArray();
}

/**
 * What is left of the floor's light inside the model's shadow (linear RGB,
 * multiplied into the floor): there only the sky lights it, so per channel
 * sky / (sky + sun * key), cool under a warm key and a blue sky.
 */
function deriveShadowShade(palette, keyHex, sun) {
  const sky = tintTowards(skyLightOf(palette), SHADOW_TINT);
  const key = tintTowards(linear(keyHex), SHADOW_TINT);
  return [sky.r / (sky.r + sun * key.r), sky.g / (sky.g + sun * key.g), sky.b / (sky.b + sun * key.b)];
}

// Ground bounce is the floor albedo lit by an even mix of sun and sky. Only
// hue and saturation are derived, so per-preset light intensities keep their
// tuned values.
function deriveLightColors(palette) {
  const skyLight = skyLightOf(palette);
  const incoming = tintTowards(linear(palette.sun), 1).lerp(tintTowards(skyLight, 1), 0.5);
  const bounce = linear(palette.floor).multiply(incoming);
  const ambient = tintTowards(skyLight, 1).lerp(tintTowards(bounce, 1), 0.35);
  return {
    ambient: tintTowards(ambient, AMBIENT_TINT).getHex(),
    sky: tintTowards(skyLight, SKY_TINT).getHex(),
    ground: tintTowards(bounce, GROUND_TINT).multiplyScalar(palette.bounce).getHex(),
  };
}

const unitArray = (array) => new THREE.Vector3().fromArray(array).normalize().toArray();

// Default's rim comes from behind, above and opposite the front-left key.
const DEFAULT_RIM = deepFreeze({ color: 0xbcd2ff, strength: 2, direction: unitArray([3, 4, -5]) });
const INDOOR_WINDOW_CENTER = [-0.51, 0.18];
const DEFAULT_BACKDROP = freeze({ center: 0x364458, edge: 0x090c10 });
// Default has no procedural floor, so a faded planar mirror of the model
// grounds it. Fade distances are in model diagonals from the model's base:
// reflections of a tall model's upper body land well in front of it.
const MIRROR = freeze({
  strength: 0.35,
  fadeStart: 1.2,
  fadeEnd: 4,
  resolutionScale: 0.75,
});
// Depth beyond this is the reflection pass's clear value: nothing reflected.
const MIRROR_EMPTY_DEPTH = 0.99999;

/**
 * Break 8-bit banding in smooth backdrop gradients: about half an output code
 * of screen-stable noise, applied in display-encoded space so dark and bright
 * gradients get the same step. Only displayed backgrounds use it; IBL captures
 * and models never do.
 */
function ditherBackground(rgb) {
  const noise = interleavedGradientNoise(screenCoordinate.xy).sub(0.5).div(255);
  const encoded = max(rgb, vec3(0))
    .pow(vec3(1 / 2.2))
    .add(noise);
  return max(encoded, vec3(0)).pow(vec3(2.2));
}

/**
 * Finish a displayed backdrop: faded while another preset loads, then dithered.
 * Captures never use this, so a capture taken meanwhile never fades.
 */
function finishBackdrop(rgb, loading) {
  return vec4(ditherBackground(loadingFade(rgb, loading)), 1);
}

/**
 * Mirror floor for the Default backdrop: a planar reflection of the scene,
 * composited into the background like the preset floors, so it is never
 * clipped and never covers outlines or model parts below the floor. One
 * no-bounce pass per frame, skipped while nothing is grounded.
 */
function createMirrorFloor(floor) {
  const strength = uniform(0);
  // 0 while a hold keeps the pass from drawing (and so from building shaders synchronously):
  // the floor then shows no reflection rather than a stale one.
  const released = uniform(1);
  let holds = 0;
  const target = new THREE.Object3D();
  target.rotation.x = -Math.PI / 2;
  target.updateMatrixWorld(true);
  const reflection = reflector({
    target,
    resolutionScale: MIRROR.resolutionScale,
    bounces: false,
    depth: true,
  });
  const reflectedDepth = reflection.getDepthNode();
  // The reflector only hides a mesh material while it renders; the background
  // would otherwise sample the reflection's own attachments in that pass (a
  // WebGPU usage conflict). Reflect over the plain clear colour instead.
  const base = reflection.reflector;
  const renderReflection = base.updateBefore.bind(base);
  // three keys render contexts (and so every shader) by render nesting depth; the
  // pass renders one level inside whichever render drew the backdrop.
  let reflectionDepth = null;
  base.updateBefore = (frame) => {
    // A precompile that includes the backdrop must not draw a whole reflection: it
    // would synchronously build every mesh's shaders for a context no frame uses.
    if (frame.renderer._isPreCompiling) return false;
    // Known from the first frame that draws this backdrop, drawn or held, so a model's
    // mirror pass can be warmed before it first draws.
    reflectionDepth = frame.renderer._callDepth + 1;
    if (strength.value === 0 || released.value === 0) return false;
    const backgroundNode = frame.scene.backgroundNode;
    frame.scene.backgroundNode = null;
    try {
      return renderReflection(frame);
    } finally {
      frame.scene.backgroundNode = backgroundNode;
    }
  };

  /**
   * `sky`, when given, is a direction-only backdrop (room presets) reflected
   * about the ground plane under the model's reflection with the same fade.
   */
  function compose(backdrop, direction, sky = null) {
    const { down, visible, point } = floorRay(direction, floor);
    const fade = smoothstep(MIRROR.fadeStart, MIRROR.fadeEnd, length(point)).oneMinus();
    // Stronger toward grazing angles, like a polished floor.
    const grazing = down.oneMinus().pow(2).mul(0.6).add(0.4);
    // A held pass reflects nothing: its last output may still show a previous model.
    const covered = step(reflectedDepth.x, MIRROR_EMPTY_DEPTH).mul(released);
    const weight = strength.mul(visible).mul(fade).mul(grazing);
    if (!sky) {
      // A short pool anchors the feet. Let the reflection recede into it
      // sooner than Night's sky, particularly for grazing camera angles.
      const pool = exp(point.dot(point).mul(-2.8));
      const lit = backdrop.add(
        color(0x263446)
          .mul(pool)
          .mul(visible)
          .mul(strength.mul(1 / MIRROR.strength)),
      );
      return mix(lit, reflection.rgb, weight.mul(covered).mul(pool.mul(0.8).add(0.2)));
    }
    // Fold the ray at the horizon so the sky and its reflection share one
    // shader evaluation. Keep derivatives continuous across the model's
    // silhouette by applying the reflected depth mask only afterwards.
    const ground = vec3(backdrop).toVar();
    const above = step(0, direction.y);
    If(above.add(weight).greaterThan(0), () => {
      const shown = sky(vec3(direction.x, direction.y.abs(), direction.z)).toVar();
      const moonlight = shown.mul(vec3(0.12, 0.22, 0.35)).mul(smoothstep(0.16, 0.8, shown.b));
      const reflected = mix(ground, shown.add(moonlight), weight.mul(covered.oneMinus()));
      ground.assign(mix(reflected, shown, above));
    });
    return mix(ground, reflection.rgb, weight.mul(covered));
  }

  /** Follow the locked ground frame; with none there is nothing to reflect. */
  function setGround(frame) {
    strength.value = frame ? MIRROR.strength : 0;
    if (!frame) return;
    target.position.set(frame.center[0], frame.y, frame.center[1]);
    target.updateMatrixWorld(true);
  }

  /**
   * Build `object`'s reflection-pass shaders without drawing it. The pass renders in
   * its own context (target, camera and clipping), so main-pass precompiles never
   * cover it; the state set here mirrors `updateBefore` (including its nesting
   * depth, which compileAsync cannot take) for compileAsync's synchronous start.
   * Null until a frame has drawn this backdrop. It compiles even while nothing is
   * grounded (a loading model is often precompiled before its ground is locked),
   * and never culls: the virtual camera still holds the last reflected frame.
   */
  function compileReflection(renderer, scene, camera, object) {
    if (reflectionDepth === null) return null;
    const virtualCamera = base.getVirtualCamera(camera);
    const renderTarget = base.getRenderTarget(virtualCamera);
    const previousTarget = renderer.getRenderTarget();
    const previousMRT = renderer.getMRT();
    const backgroundNode = scene.backgroundNode;
    const frustumCulled = object.frustumCulled;
    const contexts = renderer._renderContexts;
    const getContext = contexts.get;
    const depth = reflectionDepth;
    contexts.get = (target, mrt) => getContext.call(contexts, target, mrt, depth);
    renderer.setMRT(null);
    renderer.setRenderTarget(renderTarget);
    scene.backgroundNode = null;
    object.frustumCulled = false;
    try {
      return renderer.compileAsync(object, virtualCamera, scene);
    } finally {
      object.frustumCulled = frustumCulled;
      contexts.get = getContext;
      scene.backgroundNode = backgroundNode;
      renderer.setMRT(previousMRT);
      renderer.setRenderTarget(previousTarget);
    }
  }

  /** Hide and skip the pass until the returned release runs (each release once). */
  function holdReflection() {
    holds += 1;
    released.value = 0;
    let held = true;
    return () => {
      if (!held) return;
      held = false;
      holds -= 1;
      if (holds === 0) released.value = 1;
    };
  }

  return {
    compose,
    setGround,
    compileReflection,
    holdReflection,
    getDebugState: () => ({
      active: strength.value > 0,
      held: holds > 0,
      hasOutput: base.hasOutput,
    }),
    dispose: () => reflection.dispose(),
  };
}

/** The Default backdrop: a soft screen-space vignette with the mirror floor. */
function createDefaultBackdrop(mirror, loading) {
  return Fn(() => {
    const aspect = screenSize.x.div(max(screenSize.y, 1));
    const offset = screenUV.sub(vec2(0.5, 0.41)).mul(vec2(aspect, 1.22));
    const falloff = exp(offset.dot(offset).mul(-5.5)).oneMinus();
    const vignette = mix(color(DEFAULT_BACKDROP.center), color(DEFAULT_BACKDROP.edge), falloff);
    return finishBackdrop(mirror.compose(vignette, normalWorldGeometry.normalize()), loading);
  })();
}

// Keep the visual vocabulary in one declarative table.
export const ENVIRONMENT_PRESETS = deepFreeze({
  default: {
    id: 'default',
    ibl: { intensity: 0.65 },
    rim: DEFAULT_RIM,
    keyColor: [1, 1, 1],
    keyDirection: null,
    shadowShade: Array(3).fill(DEFAULT_SHADOW_SHADE),
    ambientMotion: false,
  },
  ...Object.fromEntries(
    Object.entries(PRESET_DEFINITIONS).map(([id, definition]) => {
      // Atmosphere sun directions are already unit vectors and stay exact.
      const lightDirection = definition.atmosphere?.sunDirection ?? unitArray(definition.accent.position);
      return [
        id,
        {
          id,
          ...definition,
          rim: { ...definition.rim, direction: unitArray(definition.rim.direction ?? lightDirection) },
          lightColors: deriveLightColors(definition.palette),
          lightDirection,
          keyDirection:
            id === 'indoor'
              ? unitArray([...INDOOR_WINDOW_CENTER, -1])
              : (definition.atmosphere?.sunDirection ??
                (definition.backdrop?.night ? unitArray(definition.backdrop.night.moonDirection) : null)),
          keyColor: deriveKeyColor(definition.key),
          shadowShade: deriveShadowShade(definition.palette, definition.key, definition.shadow.sun),
          // Scenery that moves on the shared wind clock (lawn, water, the night sky). A
          // preset that adds moving objects adds their term, so the Ambient motion setting
          // keeps them drawing.
          ambientMotion: Boolean(definition.grass || definition.floor?.water || definition.backdrop?.night),
        },
      ];
    }),
  ),
});

// Horizontal alignment with the dominant light, sharpened like Saltline's
// sun-facing haze: warm toward the light, cool away from it.
function horizonColor(direction, palette, lightDirection) {
  const flatLight = new THREE.Vector2(lightDirection[0], lightDirection[2]);
  if (flatLight.lengthSq() < 1e-10) flatLight.set(1, 0);
  flatLight.normalize();
  const flat = vec2(direction.x, direction.z).add(vec2(1e-5, 0)).normalize();
  const toward = max(0, flat.dot(vec2(flatLight.x, flatLight.y))).pow(3);
  return mix(color(palette.horizonAway), color(palette.horizonToward), toward);
}

function skyGradient(direction, palette, lightDirection) {
  return mix(horizonColor(direction, palette, lightDirection), color(palette.zenith), smoothstep(0, 0.85, direction.y));
}

/*
 * Neon hum, as a gain about 1: a sign's glow wavers by `waver` and, in a
 * `period`-second slot at `chance`, stutters for `stutter` seconds, dropping by
 * up to `dip` in random 1/`flicker`-second steps. Gentle, as the model's
 * reflections come from a still capture of the signs.
 */
const NEON_HUM = freeze({ waver: 0.05, period: 9, chance: 0.4, stutter: 0.4, flicker: 15, dip: 0.45 });

function neonHum(time, seed) {
  const waver = sin(time.mul(4.3).add(seed * 2.1))
    .mul(0.6)
    .add(sin(time.mul(11.7).add(seed * 5.3)).mul(0.4))
    .mul(NEON_HUM.waver);
  const clock = time.div(NEON_HUM.period).add(seed * 0.37);
  const slot = cellOf(clock);
  const start = mx_cell_noise_float(vec3(slot, seed, 1)).mul(NEON_HUM.period - NEON_HUM.stutter);
  const into = fract(clock).mul(NEON_HUM.period).sub(start);
  const stuttering = step(mx_cell_noise_float(vec3(slot, seed, 0)), NEON_HUM.chance)
    .mul(step(0, into))
    .mul(step(into, NEON_HUM.stutter));
  const off = step(0.5, mx_cell_noise_float(vec3(cellOf(into.mul(NEON_HUM.flicker)), slot, seed + 2)));
  return waver.add(1).sub(stuttering.mul(off).mul(NEON_HUM.dip));
}

// A soft light source low on the horizon (neon signage, a lit doorway):
// sharp in azimuth, fading out above and below the horizon band. It hums on
// `time` (seconds), out of step with the others by its `seed`.
function horizonGlow(direction, { toward, color: tint, strength, sharpness }, time, seed) {
  const flat = new THREE.Vector2(...toward).normalize();
  const aligned = max(0, vec2(direction.x, direction.z).add(vec2(1e-5, 0)).normalize().dot(vec2(flat.x, flat.y)));
  const band = smoothstep(-0.15, 0.02, direction.y).mul(smoothstep(0.04, 0.5, direction.y).oneMinus());
  return color(tint).mul(aligned.pow(sharpness).mul(band).mul(strength).mul(neonHum(time, seed)));
}

// Twinkle: each star beats at its own rate and phase (rad/s), its depth swelling
// and settling on a slower beat of its own, so stars flicker out of step. A
// flaring star also grows by up to `grow` of its width (at twice its brightness).
const TWINKLE = freeze({ rate: 1.5, spread: 3, depth: [0.4, 0.85], swell: 0.35, low: 0.4, grow: 0.35 });

// One layer of point stars: at most one star per cell of a lattice wrapped
// around the view sphere, about a pixel wide at any resolution. `time` (seconds)
// twinkles them out of step, so the sky as a whole stays as bright.
function starLayer(direction, cells, chance, brightness, time) {
  const p = direction.mul(cells);
  const cell = cellOf(p);
  const pick = mx_cell_noise_float(cell).toVar();
  // Reuse the cell sample in both sky and mirror. Even the sparsest
  // layer accepts only a narrow range of pick, so wrap each axis often.
  const jitter = fract(vec3(1741, 3911, 6827).mul(pick));
  const center = normalize(cell.add(jitter.mul(0.6).add(0.2))).mul(cells);
  const tint = mix(color(0xffd6a8), color(0xc4d4ff), fract(pick.mul(37)));
  const shine = fract(pick.mul(113)).pow(3).mul(0.85).add(0.15);
  const rate = fract(pick.mul(71)).mul(TWINKLE.spread).add(TWINKLE.rate);
  const phase = fract(pick.mul(173)).mul(Math.PI * 2);
  const beat = sin(time.mul(rate).add(phase))
    .mul(0.6)
    .add(sin(time.mul(rate).mul(2.37).add(phase.mul(3))).mul(0.4));
  const swell = sin(time.mul(TWINKLE.swell).add(phase.mul(5)))
    .mul(0.5)
    .add(0.5);
  // Lower stars shine through more air and twinkle more.
  const depth = mix(float(TWINKLE.depth[0]), float(TWINKLE.depth[1]), fract(pick.mul(53)))
    .mul(swell.mul(0.65).add(0.35))
    .mul(smoothstep(0, 0.45, direction.y).oneMinus().mul(TWINKLE.low).add(1));
  const twinkle = max(0, beat.mul(depth).add(1)).toVar();
  const width = max(length(fwidth(p)).mul(twinkle.sub(1).mul(TWINKLE.grow).add(1).mul(0.8)), 1e-4);
  const core = exp(length(p.sub(center)).div(width).pow(2).negate());
  return tint.mul(core.mul(shine).mul(twinkle).mul(step(pick, chance)).mul(brightness));
}

/*
 * Shooting stars. Each channel splits time into `period`-second slots; a slot
 * holds one meteor at `chance`, at a hashed time, place and heading. Meteors
 * fall across the sky behind the home view (azimuth about -z, low enough to
 * cross its frame) along a great circle: a straight segment in the gnomonic
 * projection about their midpoint. Angles are radians, times seconds; the trail
 * is a pixel wide at any resolution, brightest at its head.
 */
const METEORS = freeze({
  channels: 2,
  period: 3.5,
  chance: 0.55,
  duration: [0.5, 1.1],
  azimuth: 1,
  elevation: [0.1, 0.36],
  fall: [0.3, 1.1],
  travel: [0.22, 0.42],
  tail: 0.1,
  brightness: 1.4,
  color: 0xfff1dc,
});

function meteor(direction, time, channel) {
  const clock = time.div(METEORS.period).add(channel / METEORS.channels);
  const slot = cellOf(clock);
  const hash = (k) => mx_cell_noise_float(vec3(slot, channel, k));
  const range = ([low, high], k) =>
    hash(k)
      .mul(high - low)
      .add(low);
  const duration = range(METEORS.duration, 1);
  const start = hash(2).mul(float(METEORS.period).sub(duration));
  const progress = fract(clock).mul(METEORS.period).sub(start).div(duration).toVar();
  const azimuth = hash(3).mul(2).sub(1).mul(METEORS.azimuth);
  const elevation = range(METEORS.elevation, 4);
  // The midpoint, and the tangent frame there: east and up along the sky.
  const center = vec3(sin(azimuth).mul(cos(elevation)), sin(elevation), cos(azimuth).mul(cos(elevation)).negate());
  const east = vec3(cos(azimuth), 0, sin(azimuth));
  const up = vec3(sin(azimuth).mul(sin(elevation)).negate(), cos(elevation), cos(azimuth).mul(sin(elevation)));
  const fall = range(METEORS.fall, 5);
  const side = step(0.5, hash(6)).mul(2).sub(1);
  const heading = east.mul(cos(fall).mul(side)).sub(up.mul(sin(fall)));
  const travel = range(METEORS.travel, 7);
  const head = heading.mul(progress.sub(0.5).mul(travel));
  const tail = max(min(progress.mul(travel), METEORS.tail), 1e-4);
  const facing = direction.dot(center);
  const point = direction.div(max(facing, 1e-3)).sub(center).toVar();
  const along = clamp(point.sub(head).dot(heading).div(tail).add(1), 0, 1);
  const offset = length(point.sub(head.sub(heading.mul(tail.mul(along.oneMinus())))));
  const width = max(length(fwidth(point)).mul(0.8), 1e-5);
  const trail = exp(offset.div(width).pow(2).negate()).mul(along.pow(2));
  const glow = exp(length(point.sub(head)).div(width.mul(1.8)).pow(2).negate()).mul(0.6);
  const life = smoothstep(0, 0.15, progress).mul(smoothstep(0.55, 1, progress).oneMinus());
  const shown = step(hash(0), METEORS.chance).mul(step(0, progress)).mul(step(progress, 1)).mul(step(0.5, facing));
  return color(METEORS.color).mul(trail.add(glow).mul(life).mul(shown).mul(METEORS.brightness));
}

/** The night sky's shooting stars at `time` (seconds), for `direction`. */
export function shootingStars(direction, time) {
  const meteors = Array.from({ length: METEORS.channels }, (_, channel) => meteor(direction, time, channel));
  return meteors.reduce((total, streak) => total.add(streak));
}

// A faint 22 degree ice halo round the moon (`chord` is the ring's chord, 2 sin 11
// degrees): reddish on its inner edge, waxing and waning with patchy high haze.
const ICE_HALO = freeze({ chord: 0.3816, width: 0.012, strength: 0.022, haze: 0.02 });

function iceHalo(direction, chord, moon, time) {
  const from = chord.sub(ICE_HALO.chord);
  const ring = exp(from.div(ICE_HALO.width).pow(2).negate());
  const tint = mix(color(0xffc8a8), color(moon), smoothstep(-ICE_HALO.width, ICE_HALO.width, from));
  const haze = mx_noise_float(direction.mul(3).add(vec3(0, 0, time.mul(ICE_HALO.haze))))
    .mul(0.6)
    .add(0.6);
  return tint.mul(ring.mul(max(haze, 0)).mul(ICE_HALO.strength));
}

/*
 * Night clouds: a flat layer of thin, wind-stretched cloud drifting with `time`
 * (`drift` in layer units a second), so they now and then pass over the moon.
 * They show only round the moon, which lights them (out to `reach`, chords from
 * its centre where they start to thin and where they are gone), brightest
 * through their thin edges (a silver lining). Detail fades by pixel footprint.
 */
const NIGHT_CLOUDS = freeze({
  scale: 3.2,
  drift: [0.05, 0.012],
  evolve: 0.01,
  threshold: 0.55,
  softness: 0.28,
  opacity: 0.75,
  reach: [0.1, 0.32],
  color: 0x0c1020,
});

// The night sky `under` the clouds along `direction`, `chord` from the moon.
function nightClouds(under, direction, chord, moon, time) {
  const height = max(direction.y.add(0.12), 0.02);
  const uv = direction.xz.div(height).mul(NIGHT_CLOUDS.scale).toVar();
  const footprint = max(length(fwidth(uv)), 1e-5).toVar();
  // Rays past the moon's reach, where the cover is already zero, skip the clouds.
  const shown = vec3(under).toVar();
  If(chord.lessThan(NIGHT_CLOUDS.reach[1]), () => {
    const p = uv.add(vec2(...NIGHT_CLOUDS.drift).mul(time)).mul(vec2(0.55, 1.4));
    const evolve = time.mul(NIGHT_CLOUDS.evolve);
    const warp = vec2(mx_noise_float(vec3(p.mul(0.5), 3.1)), mx_noise_float(vec3(p.mul(0.5), 8.3))).mul(0.6);
    const base = mx_fractal_noise_float(vec3(p.add(warp), evolve), 3, 2, 0.5)
      .mul(0.5)
      .add(0.5);
    const detail = mx_fractal_noise_float(vec3(p.mul(4), evolve.mul(3).add(5)), 2, 2, 0.5)
      .mul(resolved(footprint, 0.25))
      .mul(0.12);
    const shape = base.add(detail).sub(NIGHT_CLOUDS.threshold);
    const cover = smoothstep(0, NIGHT_CLOUDS.softness, shape)
      .mul(NIGHT_CLOUDS.opacity)
      .mul(smoothstep(...NIGHT_CLOUDS.reach, chord).oneMinus())
      .mul(smoothstep(0.05, 0.3, direction.y))
      .toVar();
    const moonlit = exp(chord.mul(-4))
      .mul(0.06)
      .add(exp(chord.mul(-16)).mul(0.3));
    const lining = cover
      .oneMinus()
      .mul(cover)
      .mul(4)
      .mul(exp(chord.mul(-10)))
      .mul(0.6);
    const shade = color(NIGHT_CLOUDS.color).add(color(moon).mul(moonlit.add(lining)));
    shown.assign(mix(shown, shade, cover));
  });
  return shown;
}

// Periodic in azimuth so the ranges meet behind the camera. All three
// presets share the same coast, with a gap beneath the setting sun.
function ridges(angle) {
  const peaks = sin(angle.mul(7).add(1.1))
    .mul(0.033)
    .add(sin(angle.mul(17)).mul(0.015))
    .add(sin(angle.mul(39).add(1)).mul(0.008))
    .add(sin(angle.mul(87)).mul(0.003));
  const valley = smoothstep(0.975, 1, cos(angle.add(0.35)));
  const crags = sin(angle.mul(53).add(sin(angle.mul(29))))
    .abs()
    .mul(0.009)
    .add(sin(angle.mul(173)).abs().mul(0.004));
  const far = peaks.add(0.093).sub(crags).mul(valley.mul(-0.72).add(1));
  const near = sin(angle.mul(11).sub(0.6))
    .mul(0.023)
    .add(sin(angle.mul(31)).mul(0.009))
    .add(sin(angle.mul(67)).mul(0.004))
    .add(0.037)
    .sub(crags.mul(0.52));
  return { far, near };
}

// Only the horizon band needs terrain. Its lower fringe dissolves into
// sea haze, including in the sky capture sampled by the waves.
function coastline(direction, sky, sunset) {
  const y = direction.y;
  const result = vec3(sky).toVar();
  If(y.abs().lessThan(0.16), () => {
    const angle = atan(direction.x, direction.z.negate());
    const { far, near } = ridges(angle);
    const distant = color(sunset ? 0x80465c : 0x5479a5);
    const shore = color(sunset ? 0x3d2e46 : 0x274e66);
    const haze = smoothstep(-0.018, 0.058, y)
      .mul(0.6)
      .add(0.4)
      .mul(smoothstep(-0.04, 0, y));
    const hills = mix(sky, distant, smoothstep(-0.004, 0.004, far.sub(y)).mul(0.64));
    const land = mix(hills, shore, smoothstep(-0.002, 0.002, near.sub(y)).mul(0.82));
    result.assign(mix(sky, land, haze));
  });
  return result;
}

function bayMist(y) {
  return color(0x354271)
    .mul(exp(y.abs().mul(-37)))
    .mul(smoothstep(-0.15, -0.05, y));
}

// A broken line of lights across the bay. Integer column counts close the
// panorama. The same rays in the mirror see the same lights and drifting sparks.
function nightBay(direction, sky, time) {
  const y = direction.y;
  const pixel = max(length(fwidth(direction)), 0.0005);
  const result = vec3(sky).toVar();
  If(y.abs().lessThan(0.16), () => {
    const angle = atan(direction.x, direction.z.negate());
    const { far, near } = ridges(angle);
    const mountains = smoothstep(-0.004, 0.004, far.sub(y)).mul(smoothstep(-0.02, 0.035, y));
    const land = mix(sky, color(0x11152b), mountains.mul(0.65));
    const u = angle.div(2 * Math.PI).add(0.5);
    const column = u.mul(384);
    const seed = mx_cell_noise_float(vec2(cellOf(column), 7)).toVar();
    const roof = near.mul(0.44).add(seed.mul(seed).mul(0.03));
    const town = smoothstep(pixel.negate(), pixel, roof.sub(y)).mul(smoothstep(-0.006, 0.006, y));
    const skyline = mix(land, color(0x080e20), town.mul(0.78));
    const grid = vec2(column.mul(3), y.mul(190));
    const bulb = mx_cell_noise_float(cellOf(grid)).toVar();
    const windows = smoothstep(0, 0.34, length(fract(grid).sub(0.5)))
      .oneMinus()
      .mul(step(0.82, bulb))
      .mul(town)
      .mul(resolved(pixel, 0.007));
    const lamps = mix(color(0xffbf71), color(0x8cdfff), step(0.62, seed));
    const bay = skyline.add(lamps.mul(windows)).add(bayMist(y));

    const lane = u.mul(80);
    const phase = mx_cell_noise_float(vec2(cellOf(lane), 3)).mul(31);
    const beat = time.mul(1.4).add(phase);
    const drift = vec2(sin(beat.mul(0.51)).mul(0.022), sin(beat.mul(0.74)).mul(0.012));
    const offset = vec2(
      fract(lane)
        .sub(0.5)
        .mul((2 * Math.PI) / 80),
      y.sub(fract(phase).mul(0.1)),
    ).sub(drift);
    const distance = length(offset);
    const glow = exp(distance.mul(-190))
      .mul(0.26)
      .add(smoothstep(0, max(pixel, 0.0025), distance).oneMinus());
    // Keep the pulses above the neon and fade unresolved sparks rather
    // than letting a subpixel light flare over the whole skyline.
    const pulse = smoothstep(0.4, 1, sin(beat))
      .mul(smoothstep(0.035, 0.06, y))
      .mul(resolved(pixel, 0.012));
    result.assign(
      bay.add(
        color(0xffed83)
          .mul(glow)
          .mul(pulse)
          .mul(smoothstep(0.016, 0.009, distance)),
      ),
    );
  });
  return result;
}

// Night sky: twinkling stars thickening along a faint galactic band, a moon with
// an ice halo and drifting clouds round it, and shooting stars, moving with
// `time`, over `behind` (the room backdrop). The home view looks level toward -z
// with a 45 degree vertical field, so the moon sits behind and above the model,
// left of centre, and the band rises behind it to the right; both stay inside
// that default frame, as do the shooting stars, which pass in front of the moon
// but behind the clouds.
export function nightSky(direction, night, time, behind = vec3(0)) {
  // Nothing of the night shows under the horizon, so those rays skip it all. The
  // moon sits well above it and the rest is faint there, so a derivative in the
  // branch that reads a neighbour below it marks nothing.
  const shown = vec3(behind).toVar();
  If(direction.y.greaterThanEqual(0), () => {
    shown.assign(nightAbove(direction, night, time, shown));
  });
  return shown;
}

// The night sky over `behind` along a `direction` at or above the horizon.
function nightAbove(direction, { stars, moon, moonDirection }, time, behind) {
  const band = exp(
    direction
      .dot(normalize(vec3(-0.5, 0.8, 0.3)))
      .div(0.22)
      .pow(2)
      .negate(),
  );
  const dust = mx_fractal_noise_float(direction.mul(4), 4, 2, 0.5).mul(0.5).add(0.5);
  const galaxy = color(0x6a6fb0).mul(band.mul(dust.pow(2)).mul(0.3));
  const starfield = starLayer(direction, 70, band.mul(0.04).add(0.025), 1.1, time).add(
    starLayer(direction, 180, band.mul(0.05).add(0.018), 0.55, time),
  );
  const toward = normalize(vec3(...moonDirection));
  const offset = direction.sub(toward);
  const chord = length(offset).toVar();
  const radius = 0.03;
  const edge = max(fwidth(chord), 1e-4);
  const disc = smoothstep(edge.negate().add(radius), edge.add(radius), chord).oneMinus().toVar();
  const maria = smoothstep(0.35, 0.7, mx_fractal_noise_float(offset.mul(70).add(4.2), 3, 2, 0.5).mul(0.5).add(0.5));
  const surface = color(moon).mul(maria.mul(-0.3).add(0.92));
  const halo = color(moon).mul(
    exp(chord.mul(-55))
      .mul(0.22)
      .add(exp(chord.mul(-9)).mul(0.08)),
  );
  const visible = smoothstep(-0.02, 0.18, direction.y);
  const behindMoon = galaxy.add(starfield.mul(stars)).mul(disc.oneMinus());
  const meteors = shootingStars(direction, time).mul(stars).mul(visible);
  const sky = behindMoon
    .add(halo)
    .add(iceHalo(direction, chord, moon, time))
    .mul(visible)
    .add(surface.mul(disc))
    .add(meteors);
  return nightClouds(behind.add(sky), direction, chord, moon, time);
}

// Three bays with a horizontal transom, in coordinates shared by the
// blurred opening, its varnish reflection and the pool of light on the oak.
function windowPanes(uv, blur) {
  const p = uv.abs();
  const border = max(p.x, p.y).sub(1);
  const bars = min(p.x.sub(1 / 3).abs(), uv.y.abs()).sub(0.035);
  return smoothstep(blur.negate(), blur, max(border, bars.negate())).oneMinus();
}

function indoorWall(direction, wall) {
  // Project onto a distant wall. Fade out before the ray runs parallel.
  const front = direction.z.negate();
  const uv = direction.xy
    .div(max(front, 0.2))
    .sub(vec2(...INDOOR_WINDOW_CENTER))
    .div(vec2(0.34, 0.28));
  const visible = smoothstep(0.25, 0.55, front);
  const spill = exp(uv.dot(uv).mul(-0.48)).mul(visible);
  const sky = mix(color(0xffebca), color(0xbadfff), smoothstep(-0.5, 0.9, uv.y));
  const wash = wall.mul(0.76).add(color(0xffdbac).mul(spill.mul(0.32)));
  const windowLight = mix(wash, sky, windowPanes(uv, float(0.075)).mul(visible).mul(0.84));
  // Sparse out-of-focus dust suspended in the window light.
  const cells = uv.mul(12);
  const seed = mx_cell_noise_float(cellOf(cells)).toVar();
  const center = fract(vec2(seed.mul(23), seed.mul(47)))
    .mul(0.7)
    .add(0.15);
  const mote = smoothstep(0, 0.12, length(fract(cells).sub(center))).oneMinus();
  const dust = mote.mul(step(0.93, seed)).mul(resolved(length(fwidth(cells)), 0.36));
  return windowLight.add(spill.mul(dust).mul(0.18));
}

// The curved paper picks up a broad softbox off centre and a cooler edge.
function studioWall(direction, wall) {
  const key = max(0, direction.dot(vec3(-0.27, 0.18, -0.946))).pow(12);
  const edge = max(0, direction.dot(vec3(0.76, 0.24, -0.604))).pow(10);
  return wall
    .mul(0.48)
    .add(color(0xfff6ec).mul(key.mul(0.39)))
    .add(color(0xc5dcff).mul(edge.mul(0.18)));
}

// Room backdrops are pure functions of direction so the floor can reuse them
// for mirrored reflections. A night sky moves with the shared wind clock.
export function createRoomBackdrop(
  { id, palette, lightDirection, backdrop: { spill, daylight, glows = [], night = null } },
  clock,
  floorOnly = false,
) {
  const light = vec3(...lightDirection);
  return Fn(([direction]) => {
    const lower = mix(
      color(palette.floor).mul(0.32),
      horizonColor(direction, palette, lightDirection),
      smoothstep(-0.5, 0, direction.y),
    );
    const facing = direction.dot(light);
    const keySpill = max(0, facing)
      .pow(4)
      .mul(spill)
      .add(1 - spill);
    const daylightWash = color(palette.sun).mul(smoothstep(-0.4, 1, facing).mul(daylight));
    const backdrop = mix(lower, skyGradient(direction, palette, lightDirection), step(0, direction.y))
      .mul(keySpill)
      .add(daylightWash);
    if (id === 'indoor') return indoorWall(direction, backdrop);
    if (id === 'studio') return studioWall(direction, backdrop);
    const lit = glows.reduce((total, glow, seed) => total.add(horizonGlow(direction, glow, clock, seed)), backdrop);
    if (floorOnly) return lit.add(bayMist(direction.y));
    return night ? nightBay(direction, nightSky(direction, night, clock, lit), clock) : lit;
  });
}

/*
 * Procedural floor surfaces, in the same model-size units as the rest of the
 * floor (one unit is roughly the model's rest-pose diagonal, so a character
 * stands on boards about a hand wide). Each returns an albedo multiplier that
 * averages near one, so the palette floor colour, and the ambient tints derived
 * from it, still describe the floor as a whole. `gloss` scales the preset
 * gloss and `slope` is the surface gradient along world x/z, used to light
 * relief and to bend reflections. Every feature fades to its average once the
 * pixel footprint approaches its size, so distant floor never shimmers.
 */

// Box-filtered coverage of a seam (half-width `half`) at distance `d`; once
// the footprint spans the repeat it settles to the seam's area fraction.
function seamCoverage(d, half, period, footprint) {
  const sharp = clamp(footprint.mul(0.5).add(half).sub(d).div(footprint), 0, 1);
  return mix(sharp, (2 * half) / period, smoothstep(period * 0.1, period * 0.4, footprint));
}

const PLANK = freeze({ width: 0.065, length: 0.6, gap: 0.0009, rings: 5 });

// Varnished oak boards running away from the default front camera, with
// staggered end joints, per-board tone, growth rings and fibre streaks.
function woodSurface({ point, footprint }) {
  const across = point.x.div(PLANK.width);
  const row = cellOf(across);
  const along = point.y.div(PLANK.length).add(mx_cell_noise_float(vec2(row, 17.5)));
  const board = cellOf(along);
  const id = mx_cell_noise_float(vec2(row, board)).toVar();
  const id2 = mx_cell_noise_float(vec2(board.add(31), row)).toVar();
  const u = fract(along);
  const v = fract(across).toVar();
  const side = min(v, v.oneMinus()).mul(PLANK.width);
  const end = min(u, u.oneMinus()).mul(PLANK.length);
  const gaps = max(
    seamCoverage(side, PLANK.gap, PLANK.width, footprint),
    seamCoverage(end, PLANK.gap, PLANK.length, footprint),
  ).toVar();
  const seed = id.mul(97);
  // Gentle, uneven drift keeps grain near-straight along the board.
  const wobble = mx_fractal_noise_float(vec3(point.y.mul(3), v.mul(2), seed), 2, 2.3, 0.4);
  const rings = fract(v.mul(PLANK.rings).add(wobble.mul(0.45)).add(id2.mul(5)));
  const lateWood = smoothstep(0.55, 0.7, rings)
    .mul(smoothstep(0.82, 1, rings).oneMinus())
    .mul(resolved(footprint, PLANK.width / PLANK.rings));
  const fibres = mx_noise_float(vec3(point.y.mul(18), point.x.mul(420), seed)).mul(resolved(footprint, 0.0025));
  const streaks = mx_noise_float(vec3(point.y.mul(4), point.x.mul(90), seed.add(5))).mul(resolved(footprint, 0.011));
  const wear = mx_noise_float(vec3(point.mul(2), 3))
    .mul(0.06)
    .add(1);
  const warmth = mix(vec3(1.05, 0.98, 0.9), vec3(0.95, 1.0, 1.07), id2);
  const tone = mix(0.8, 1.18, id)
    .mul(lateWood.mul(-0.14).add(1))
    .mul(fibres.mul(0.06).add(1))
    .mul(streaks.mul(0.08).add(1))
    .mul(wear)
    .mul(gaps.mul(-0.7).add(1));
  return {
    albedo: warmth.mul(tone),
    gloss: mix(0.7, 1.2, id2).mul(gaps.oneMinus()),
    // Boards cup slightly across their width, so varnish reflections break
    // board by board instead of mirroring one flat sheet.
    slope: vec2(v.sub(0.5).mul(0.05).mul(resolved(footprint, PLANK.width)), id.sub(0.5).mul(0.02)),
  };
}

const TURF = freeze({ tufts: 45, pile: 220, patches: 2.6 });

// Lawn seen from standing height: tufts with darker gaps between them, broad
// thin places where soil shows through, dry patches and a fine pile that
// averages away with distance. It carries the grass blades' lawn on to the
// horizon, so it shares their hue (the preset's floor `color`).
function turfSurface({ point, footprint }) {
  const tufts = mx_fractal_noise_float(vec3(point.mul(TURF.tufts), 3), 2, 2, 0.5).mul(
    resolved(footprint, 1 / TURF.tufts),
  );
  const pile = mx_noise_float(vec3(point.mul(TURF.pile), 6)).mul(resolved(footprint, 1 / TURF.pile));
  const thin = smoothstep(
    0.58,
    0.8,
    mx_fractal_noise_float(vec3(point.mul(TURF.patches), 11), 3, 2, 0.5)
      .mul(0.5)
      .add(0.5),
  );
  const dry = smoothstep(
    0.45,
    0.85,
    mx_noise_float(vec3(point.mul(1.1), 5))
      .mul(0.5)
      .add(0.5),
  );
  const tone = tufts.mul(0.3).add(pile.mul(0.18)).add(1);
  const lawn = mix(vec3(1), vec3(1.3, 1.08, 0.62), dry.mul(0.45)).mul(tone);
  return { albedo: mix(lawn, vec3(0.92, 0.66, 0.5), thin.mul(0.5)), gloss: float(0), slope: vec2(0) };
}

const FLOOR_SURFACES = freeze({
  wood: woodSurface,
  turf: turfSurface,
});

/**
 * Where a background view ray meets the floor plane at the model's base:
 * `point` in model-size units from the ground centre, `distance` from the camera
 * in the same units, `down` the ray's downward component and `visible` whether it
 * hits at all.
 */
function floorRay(direction, floor) {
  const above = cameraPosition.y.sub(floor.height);
  const down = direction.y.negate();
  const visible = step(1e-5, above).mul(step(1e-5, down));
  const travel = min(above.div(max(down, 1e-5)), floor.scale.mul(400));
  const point = cameraPosition.xz.add(direction.xz.mul(travel)).sub(floor.center).div(floor.scale);
  return { down, visible, point, distance: travel.div(floor.scale) };
}

/** The floor's light level `radius` model sizes out: its base and a pool round the model. */
const floorLight = (radius, { base, pool, poolRadius }) =>
  exp(radius.div(poolRadius).pow(2).negate()).mul(pool).add(base);

/**
 * Looking into the sun along `direction`, standing blades glow along their edges:
 * the floor's multiplier, `sun` its colour at full glow.
 */
const sunGlow = (direction, lightDirection, sun) => sun.mul(max(direction.dot(lightDirection), 0).pow(5)).add(1);

/**
 * What a lawn floor shows at `point` (model sizes round the ground centre) before
 * its haze, seen along `direction` from `distance` model sizes away, as
 * `compositeFloor` draws it (turf, light pool, glow, the blades' dimming and earth,
 * coast), but with the preset's floor numbers in `ground` (uniforms, see
 * `createLawnGround`), and how `bare` of turf it is there (0 in full turf). The
 * blades blend their roots into it where it is bare.
 */
function lawnGround({ point, footprint, distance, direction, stand, ground, clock }) {
  const radius = length(point);
  const lit = floorLight(radius, ground).mul(cloudShade(point, clock)).toVar();
  const turf = ground.color
    .mul(turfSurface({ point, footprint }).albedo)
    .mul(lit)
    .mul(sunGlow(direction, ground.lightDirection, ground.sun));
  const land = lawnTurf({ stand, point, footprint, distance, turf, soil: ground.soil });
  const coast = coastGround({ land, point, radius, footprint, lit, sand: ground.sand, soil: ground.soil });
  return { color: coast.ground, bare: coast.cover.oneMinus() };
}

/** The uniforms `lawnGround` reads, and `set(preset)` to load an outdoor preset's floor into them. */
function createLawnGround() {
  const ground = {
    color: uniform(new THREE.Color()),
    base: uniform(1),
    pool: uniform(0),
    poolRadius: uniform(1),
    sun: uniform(new THREE.Color()),
    lightDirection: uniform(new THREE.Vector3(0, 1, 0)),
    sand: uniform(new THREE.Color()),
    soil: uniform(new THREE.Color()),
  };
  function set({ floor, palette, lightDirection }) {
    ground.color.value.set(floor.color ?? palette.floor);
    ground.base.value = floor.base;
    ground.pool.value = floor.pool;
    ground.poolRadius.value = floor.poolRadius;
    ground.sun.value.set(palette.sun).multiplyScalar(floor.glow ?? 0);
    ground.lightDirection.value.fromArray(lightDirection);
    ground.sand.value.set(floor.water.sand);
    ground.soil.value.set(floor.water.soil);
  }
  return { ground, set };
}

/**
 * Composite an infinite floor into a background colour without scene geometry.
 *
 * The view ray is intersected with the floor plane at the model's base. The
 * floor is shaded with its procedural surface, a light pool, relief lit from
 * the preset light and Fresnel-weighted mirrored reflections on glossy
 * patches, and dissolves into the backdrop with distance from the model and
 * toward the horizon, so it never draws over or clips an animated model.
 * Under a lawn (`stand`, the blades' stand texture) crowded blades dim the turf,
 * and near the camera it shows earth between them (`lawnTurf`).
 */
function compositeFloor({
  direction,
  backdrop,
  reflection,
  look,
  palette,
  floor,
  lightDirection,
  coast = null,
  stand = null,
}) {
  const { down, visible, point: hit, distance: away } = floorRay(direction, floor);
  const point = hit.toVar();
  const radius = length(point).toVar();
  const span = fwidth(point);
  const footprint = max(max(span.x, span.y), 1e-6).toVar();
  // A lawn's haze starts where its blades end (`clear`), which carry none.
  const distance = look.clear ? max(radius.sub(look.clear), 0) : radius;
  const sweep = look.surface === 'sweep';
  const fade = sweep ? smoothstep(0.55, look.haze, radius) : exp(distance.div(look.haze).negate()).oneMinus();
  const haze = max(fade, smoothstep(-0.03, 0, direction.y));
  // The floor's share of the pixel: zero from the horizon up, where it is not shaded
  // at all. Its weight is still about zero along that edge, where a derivative in
  // the branch may read a neighbour that skipped.
  const share = visible.mul(haze.oneMinus()).toVar();
  const composite = vec3(backdrop).toVar();
  If(share.greaterThan(0), () => {
    composite.assign(mix(composite, floorSurface(), share));
  });
  return composite;

  function floorSurface() {
    if (sweep) {
      const offset = point.add(vec2(0.16, 0.04)).mul(vec2(0.86, 1.25));
      return color(palette.floor).mul(floorLight(length(offset), look));
    }
    const material = FLOOR_SURFACES[look.surface]({ point, footprint });
    const slope = material.slope.toVar();

    // Lambert response of the tilted surface relative to the flat floor.
    const [lx, ly, lz] = lightDirection;
    const lift = Math.max(ly, 0.3);
    const relief = clamp(
      slope.x
        .mul(lx / lift)
        .add(slope.y.mul(lz / lift))
        .oneMinus(),
      0.7,
      1.3,
    );
    const pool = floorLight(radius, look);
    const lit = coast ? pool.mul(cloudShade(point, coast.clock)) : pool;
    let diffuse = color(look.color ?? palette.floor)
      .mul(material.albedo)
      .mul(lit)
      .mul(relief);
    if (look.surface === 'wood') {
      // Project the window obliquely along the daylight axis. Widen the
      // penumbra with the pixel and lose the bars before they alias.
      const axis = vec2(lx, lz).normalize();
      const uv = vec2(point.dot(vec2(axis.y, axis.x.negate())), point.dot(axis).add(0.12)).div(vec2(0.78, 1.12));
      const panes = windowPanes(uv, footprint.mul(2).add(0.035)).mul(resolved(footprint, 0.08));
      diffuse = diffuse.mul(vec3(0.76).add(color(0xffe3ba).mul(panes.mul(1.25))));
    }
    if (look.glow) {
      diffuse = diffuse.mul(sunGlow(direction, vec3(...lightDirection), color(palette.sun).mul(look.glow)));
    }
    if (stand) {
      diffuse = lawnTurf({ stand, point, footprint, distance: away, turf: diffuse, soil: color(look.water.soil) });
    }

    // A matte floor has nothing to reflect.
    let surface = diffuse;
    if (look.gloss) {
      const gloss = clamp(material.gloss.mul(look.gloss), 0, 1);
      const fresnel = down.oneMinus().pow(5).mul(0.96).add(0.04);
      // Mirror about the tilted normal, to first order in the slope.
      const bend = down.mul(2);
      const mirrored = normalize(vec3(direction.x.sub(bend.mul(slope.x)), down, direction.z.sub(bend.mul(slope.y))));
      surface = mix(diffuse, reflection(mirrored), fresnel.mul(gloss));
    }

    if (coast) {
      surface = coastSurface({
        land: surface,
        point,
        radius,
        footprint,
        direction,
        lit,
        water: look.water,
        palette,
        sunDirection: lightDirection,
        ...coast,
      });
    }
    return surface;
  }
}

/** Build a preset's displayed background and, for atmospheres, its floorless sky for IBL. */
function createPresetBackground(preset, floor, mirror, { ripples, wind, stand }, loading) {
  const { palette, lightDirection, floor: look } = preset;
  const sky = preset.atmosphere ? createAtmosphereNode(preset.atmosphere, wind) : null;
  const room = sky ? null : createRoomBackdrop(preset, wind);
  const mirrorBase = preset.mirror ? createRoomBackdrop(preset, wind, true) : null;
  // Water reflects the preset's sky capture once it exists.
  const probe = look?.water ? createSkyProbe(palette) : null;
  // The scattering sky depends on vertex-stage varyings and cannot be sampled
  // along another ray, so atmospheres reflect the palette's sky gradient.
  const reflection = (mirrored) => (room ? room(mirrored) : skyGradient(mirrored, palette, lightDirection));
  const display = Fn(() => {
    const direction = normalWorldGeometry.normalize();
    const backdrop = sky ? sky.display.rgb : (mirrorBase ?? room)(direction);
    const composite = preset.mirror
      ? mirror.compose(backdrop, direction, room)
      : compositeFloor({
          direction,
          backdrop,
          reflection,
          look,
          palette,
          floor,
          lightDirection,
          coast: probe && { sky: probe, ripples, clock: wind },
          stand,
        });
    return finishBackdrop(composite, loading);
  })();
  return { display, sky: sky?.capture ?? null, probe };
}

// The sun as a lens sees it: a white core the size of the sun's disc melting
// into a halo, not a hard-edged disc. Added after the sky's tone mapping (the
// sky round a low sun is already near white there, and the backdrop has no
// bloom to spread a brighter core), so gains are display values. Widths are
// radians from the sun's centre.
const SOFT_SUN = freeze({ core: 0.0055, coreGain: 4, halo: 0.015, haloGain: 0.12, glow: 0.08, glowGain: 0.04 });

function softSun(direction, atmosphere) {
  const angle = direction
    .sub(vec3(...atmosphere.sunDirection))
    .length()
    .toVar();
  // Flat-topped, so the disc stays a disc with a soft rim rather than a blur.
  const core = exp(angle.div(SOFT_SUN.core).pow(4).negate()).mul(SOFT_SUN.coreGain);
  const halo = exp(angle.div(SOFT_SUN.halo).negate())
    .mul(SOFT_SUN.haloGain)
    .add(exp(angle.div(SOFT_SUN.glow).negate()).mul(SOFT_SUN.glowGain));
  // Whiter toward the core, the sun's own colour out in the halo.
  const tint = mix(color(atmosphere.sunColor), vec3(1, 0.93, 0.82), exp(angle.mul(-70)).mul(0.55));
  const aboveHorizon = smoothstep(-0.004, 0.006, direction.y);
  const glare = atmosphere === SUNSET_ATMOSPHERE ? exp(angle.mul(-9)).mul(0.045) : float(0);
  return tint.mul(core.add(halo).add(glare)).mul(aboveHorizon);
}

// Clouds fade out toward the horizon and are gone below this view-ray height.
const CLOUD_FLOOR = -0.02;

/*
 * Atmosphere clouds, in cloud-layer units: a broad `field` gathers them into
 * groups with clear sky between, cellular `puffs` round their lobes and fine
 * `detail` frays only their edges. On the shared wind clock all three travel
 * downwind with the lawn (along `WIND_DIRECTION`), each at its own share of
 * `drift` a second and each evolving at its own rate, so clouds build, churn and
 * dissolve as they go rather than sliding as one sheet. The IBL capture and the
 * water's reflection of it keep the clouds where they were when it was taken.
 */
const CLOUDS = freeze({
  drift: 0.015,
  field: { scale: 0.32, speed: 0.75, evolve: 0.003, weight: 1 },
  puffs: { scale: 1.7, speed: 1, evolve: 0.01, weight: 0.32 },
  detail: { scale: 6, speed: 1.25, evolve: 0.03, weight: 0.14, texture: 0.6 },
  softness: 0.05,
  thinning: 0.03,
});

function createAtmosphereNode(atmosphere, clock) {
  const sunset = atmosphere === SUNSET_ATMOSPHERE;
  const direction = normalWorldGeometry.normalize();
  const sky = new SkyMesh();
  for (const [name, value] of Object.entries(atmosphere.sky)) sky[name].value = value;
  sky.cloudSpeed.value = 0;
  sky.cloudCoverage.value = 0;
  sky.sunPosition.value.fromArray(atmosphere.sunDirection);
  // The displayed sky draws its own soft sun (softSun); the IBL capture has no
  // disc, as the preset's accent light already carries the sun.
  sky.showSunDisc.value = false;
  // SkyMesh initializes scattering varyings in its vertex node. Reuse that
  // initialization and its r185 world-position varying for the background
  // sphere, while Three.js keeps its own far-plane projection. The zero-valued
  // dependency includes those vertex assignments without changing sky color.
  const initializeSky = Fn(() => {
    const projection = sky.material.vertexNode.toVar();
    varyingProperty('vec3', 'v_positionWorld').assign(cameraPosition.add(normalWorldGeometry));
    return projection;
  })().toVertexStage();
  const scattering = sky.material.colorNode.add(initializeSky.mul(0));
  const { coverage, density, elevation, scale } = atmosphere.clouds;
  const threshold = 1 - coverage;
  const wind = vec2(...WIND_DIRECTION);
  // A layer's point, upwind of `uv` by its travel so its pattern moves downwind,
  // with its evolution as the third coordinate.
  const layer = (uv, { scale: size, speed, evolve }, seed) =>
    vec3(uv.sub(wind.mul(clock.mul(CLOUDS.drift * speed))).mul(size), clock.mul(evolve).add(seed));
  // Cloud density about 0 at the edge: groups from the field, rounded by puffs
  // (one minus the nearest-cell distance, so lobes bulge).
  const cloudBase = Fn(([uv]) => {
    const field = mx_fractal_noise_float(layer(uv, CLOUDS.field, 0), 3, 2, 0.5)
      .mul(0.5)
      .add(0.5);
    // Warp a 2D cellular field over time. This bounds the neighbour search
    // to nine cells for both the visible cloud and its self-shadow.
    const p = layer(uv, CLOUDS.puffs, 11);
    const curl = sin(p.yx.mul(0.85).add(p.z)).mul(0.32);
    const puffs = float(0.37).sub(mx_worley_noise_float(p.xy.add(curl)));
    return field.mul(CLOUDS.field.weight).add(puffs.mul(CLOUDS.puffs.weight)).sub(threshold);
  });
  // Clouds over `skyColor` at cloud-layer point `uv`, `footprint` its pixel size there.
  const cloudLayer = (uv, footprint, skyColor) => {
    const base = cloudBase(uv).sub(CLOUDS.thinning).toVar();
    // Fine detail frays the thin edges into cauliflower lobes and textures the
    // cores' shading; it settles to its mean once the pixel footprint reaches its
    // scale, so it never aliases.
    const detail = mx_fractal_noise_float(layer(uv, CLOUDS.detail, 23), 3, 2, 0.5)
      .mul(resolved(footprint, 1 / CLOUDS.detail.scale))
      .mul(CLOUDS.detail.weight)
      .toVar();
    const shape = base.add(detail.mul(smoothstep(0, 0.25, base).oneMinus())).toVar();
    const edge = max(fwidth(shape), 0.005);
    const cover = smoothstep(edge.negate(), edge.add(CLOUDS.softness), shape);
    // Optical depth grows into the cores: thin edges stay translucent.
    const thickness = max(shape.add(detail.mul(CLOUDS.detail.texture)), 0).mul(9);
    const horizonFade = smoothstep(CLOUD_FLOOR, 0.12, direction.y);
    const alpha = cover.mul(exp(thickness.negate()).oneMinus().mul(0.7).add(0.3)).mul(density).mul(horizonFade);
    // Self-shadowing: one step toward the sun through the cloud masses.
    const sun = sky.sunPosition;
    const sunStep = vec2(sun.x, sun.z).normalize().mul(0.09);
    const lightDepth = max(cloudBase(uv.add(sunStep.mul(1.75))), 0).mul(2);
    const sunHeight = max(sun.y, 0);
    const transmission = exp(lightDepth.mul(-7)).mul(0.75).add(0.25);
    // Beer-powder: cores darken from within while sunlit rims glow.
    const powder = exp(thickness.mul(-2)).oneMinus().mul(0.6).add(0.4);
    const sunLight = color(atmosphere.sunColor).mul(transmission.mul(powder).mul(sunHeight.mul(0.3).add(0.75)));
    // Silver lining: strong forward scattering through thin edges near the sun.
    const forward = max(0, direction.dot(sun))
      .pow(12)
      .mul(exp(thickness.mul(-1.5)))
      .mul(1.2);
    const silver = sunset ? color(0xff9849).mul(forward.mul(2.2)) : color(atmosphere.sunColor).mul(forward);
    // Ambient sky light, bluish grey and darkest in thick undersides.
    const ambient = mix(skyColor, color(0x8e9ab0), 0.45).mul(exp(thickness.mul(-0.6)).mul(0.5).add(0.3));
    // Distant clouds take on the sky colour like the atmosphere around them.
    const aerial = smoothstep(0, 0.35, direction.y).mul(0.6).add(0.4);
    const cloudColor = mix(skyColor, ambient.add(sunLight).add(silver), aerial);
    return mix(skyColor, cloudColor, alpha);
  };
  const shade = (withSun) =>
    Fn(() => {
      // Compress sky highlights in linear space for both background and IBL.
      // Models retain the viewport's existing sRGB/NoToneMapping contract.
      const mapped = neutralToneMapping(scattering.rgb, atmosphere.exposure);
      const skyColor = (withSun ? mapped.add(softSun(direction, atmosphere)) : mapped).toVar();
      // A flat cloud layer whose horizon distance stays bounded, so low clouds
      // foreshorten into banks rather than stretching into streaks.
      const height = direction.y.add(0.12);
      const uv = direction.xz
        .div(height)
        .mul((scale * 1000) / (1 - elevation * 0.9))
        .toVar();
      const footprint = max(length(fwidth(uv)), 1e-5).toVar();
      // The clouds fade out at CLOUD_FLOOR, so rays below it (most of the floor) skip
      // them. Their weight is still about zero at that edge, where a derivative in
      // the branch may read a neighbour that skipped.
      const cloudedSky = vec3(skyColor).toVar();
      If(direction.y.greaterThan(CLOUD_FLOOR), () => {
        cloudedSky.assign(cloudLayer(uv, footprint, skyColor));
      });
      const horizon = coastline(direction, cloudedSky, sunset);
      return vec4(mix(color(atmosphere.groundColor), horizon, smoothstep(-0.35, 0.02, direction.y)), 1);
    })();
  // SkyMesh supplies its existing scattering nodes; its unused mesh resources
  // never enter the viewer scene. The renderer owns the background geometry.
  sky.geometry.dispose();
  sky.material.dispose();
  return { display: shade(true), capture: shade(false) };
}

function createLightCard({ color, intensity, position, size, target = [0, 0, 0] }) {
  const card = new THREE.Mesh(
    new THREE.PlaneGeometry(1, 1),
    new THREE.MeshLambertMaterial({
      color: 0x000000,
      emissive: color,
      emissiveIntensity: intensity,
      side: THREE.DoubleSide,
    }),
  );
  card.position.fromArray(position);
  card.scale.set(size[0], size[1], 1);
  card.lookAt(new THREE.Vector3().fromArray(target));
  return card;
}

function createRoomCaptureScene(id, { capture, palette, lightDirection }) {
  const captureScene = new THREE.Scene();
  captureScene.userData.iblPresetId = id;
  const [width, , depth] = capture.room.size;
  const room = new THREE.Mesh(
    new THREE.BoxGeometry(...capture.room.size),
    new THREE.MeshStandardMaterial({
      color: capture.room.color,
      side: THREE.BackSide,
    }),
  );
  room.position.y = capture.room.y;
  const floor = new THREE.Mesh(
    new THREE.PlaneGeometry(width, depth),
    new THREE.MeshStandardMaterial({ color: palette.floor }),
  );
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = capture.floorY;
  const direction = new THREE.Vector3().fromArray(lightDirection);
  const mainCard = createLightCard({
    color: palette.sun,
    ...capture.mainCard,
    position: direction.clone().multiplyScalar(capture.mainCard.distance).toArray(),
  });
  const roomLight = new THREE.PointLight(capture.roomLight.color, CAPTURE_ROOM_LIGHT_INTENSITY, 0, 2);
  roomLight.position.copy(direction).multiplyScalar(capture.roomLight.distance);
  captureScene.add(room, floor, mainCard, ...capture.cards.map(createLightCard), roomLight);
  return captureScene;
}

function disposeCaptureScene(captureScene) {
  if (!captureScene) return;
  const resources = new Set();
  captureScene.traverse((object) => {
    if (object.geometry) resources.add(object.geometry);
    const materials = Array.isArray(object.material) ? object.material : object.material ? [object.material] : [];
    for (const material of materials) resources.add(material);
  });
  for (const resource of resources) resource.dispose?.();
  captureScene.clear();
}

function captureLightState(light) {
  return {
    color: light.color.clone(),
    groundColor: light.groundColor?.clone(),
    intensity: light.intensity,
  };
}

function restoreLightState(light, state) {
  light.color.copy(state.color);
  if (state.groundColor) light.groundColor.copy(state.groundColor);
  light.intensity = state.intensity;
}

// The black stand-in the environment node samples, at zero intensity, while no capture
// is shown: a render-target texture in the PMREM layout of a 16-texel cube (3 * 112
// by 4 * 16), sampled as captures are, so model shaders never change with it. WebGPU
// creates it zeroed when it is first sampled.
const NEUTRAL_ENVIRONMENT = freeze({ width: 336, height: 64 });

function createNeutralEnvironment() {
  const target = new THREE.RenderTarget(NEUTRAL_ENVIRONMENT.width, NEUTRAL_ENVIRONMENT.height, {
    type: THREE.HalfFloatType,
    format: THREE.RGBAFormat,
    colorSpace: THREE.LinearSRGBColorSpace,
    depthBuffer: false,
    generateMipmaps: false,
    magFilter: THREE.LinearFilter,
    minFilter: THREE.LinearFilter,
  });
  target.texture.mapping = THREE.CubeUVReflectionMapping;
  target.texture.name = 'Environment.neutral';
  return target;
}

const usesMirror = (id) => id === 'default' || !!ENVIRONMENT_PRESETS[id].mirror;
const nextTask = () => new Promise((resolve) => setTimeout(resolve, 0));

/**
 * Create the synchronously constructible environment controller.
 *
 * Environment presets define baseline scene lighting and the direction of the
 * shared key when Environment light is enabled.
 *
 * A selected preset is prepared off the frame path (its sky capture, then its
 * backdrop's and lawn's shaders) while the shown one stays; then it swaps in at
 * once. Prepared presets swap at once. Model shaders never depend on the preset:
 * the accent light is always in the light set and the scene has one environment
 * node, whose texture and intensity are the preset's.
 *
 * Optional hooks, each returning a promise (or null when there is nothing to do):
 * - precompile(object): build an object's shaders for the shown scene (the lawn).
 * - precompileBackdrop(node): build a backdrop's pipeline before it is shown.
 * - precompileCapture(captureScene, near, far): build a sky capture's pipelines.
 * - precompileMirror(): build the model's mirror-pass shaders; entering a mirror
 *   backdrop holds the reflection until they are built.
 * - receiverShade(): the floor shadow receiver's multiply, so the model's shadow
 *   lies on the lawn too (see `createGrassField`).
 * `onPresetApplied()` runs whenever the shown preset or its capture changes, just
 * before `onVisualChange()`.
 * `keepRendering()` (the render scheduler's lease) keeps frames drawing while
 * Ambient motion is on and the shown preset moves.
 */
export function createEnvironmentController({
  renderer,
  scene,
  ambientLight,
  hemisphereLight,
  lightTarget,
  onVisualChange = null,
  onPresetApplied = null,
  keepRendering = null,
  precompile = null,
  precompileBackdrop = null,
  precompileCapture = null,
  precompileMirror = null,
  receiverShade = null,
}) {
  if (!renderer || !scene || !ambientLight || !hemisphereLight || !lightTarget) {
    throw new Error('EnvironmentController needs a renderer, scene, viewer lights and target.');
  }

  const originalBackground = scene.background;
  const originalBackgroundNode = scene.backgroundNode;
  const originalEnvironmentNode = scene.environmentNode;
  const originalEnvironmentIntensity = scene.environmentIntensity;
  const originalAmbient = captureLightState(ambientLight);
  const originalHemisphere = captureLightState(hemisphereLight);
  // Always in the light set (dark in Default): hiding it would change every model
  // shader's light key and rebuild them on the next switch.
  const accentLight = new THREE.DirectionalLight(0xffffff, 0);
  accentLight.target = lightTarget;
  // Preset positions are offsets from the model target. The existing
  // movable key light updates this target whenever the model is reframed.
  lightTarget.add(accentLight);
  // One environment node for every preset, so its cache key, and the model shaders
  // that sample it, stay the same; presets swap its texture and intensity.
  const neutralEnvironment = createNeutralEnvironment();
  const environmentNode = pmremTexture(neutralEnvironment.texture);
  scene.environmentNode = environmentNode;

  // The user's selection, and the preset shown until that selection is prepared
  // (with whether it showed its capture).
  let requestedPresetId = 'default';
  let currentPresetId = 'default';
  let shownState = 'default:false';
  let disposed = false;
  let preparationEnabled = false;
  let pmremGenerator = null;
  let characterLook = 'classic';
  let synchronizedKey = false;
  const neutralCaptureRequests = new Set();
  const neutralLook = () => characterLook === 'inspection' || characterLook === 'anime-studio';
  // Shared by every preset's background floor; updated from the locked ground
  // frame without rebuilding nodes or regenerating IBL.
  const floorUniforms = freeze({
    height: uniform(0),
    center: uniform(new THREE.Vector2()),
    scale: uniform(DEFAULT_FLOOR_SCALE),
  });
  const mirror = createMirrorFloor(floorUniforms);
  // 1 while the requested preset is not the shown one: the shown backdrop and lawn fade.
  const loading = uniform(0);
  const defaultBackdrop = createDefaultBackdrop(mirror, loading);
  // One breeze moves the lawn and the water.
  const wind = createWindClock();
  // The shown outdoor preset's floor, for the blades' roots.
  const lawn = createLawnGround();
  const grass = createGrassField({
    scene,
    loading,
    clock: wind,
    receiverShade,
    ground: (at) => lawnGround({ ...at, ground: lawn.ground, clock: wind }),
    precompile,
    onVisualChange,
  });
  let ripples = null;
  // The Ambient motion setting, and the render lease held while it moves the shown preset.
  let ambientMotion = false;
  let releaseMotion = null;

  function syncMotion() {
    const moving = ambientMotion && !disposed && getPreset().ambientMotion;
    if (moving && !releaseMotion) releaseMotion = keepRendering?.() ?? null;
    else if (!moving && releaseMotion) {
      releaseMotion();
      releaseMotion = null;
    }
  }

  /** Keep a moving preset's scenery in motion without other frames (playback moves it regardless). */
  function setAmbientMotion(enabled) {
    ambientMotion = enabled === true;
    syncMotion();
  }

  const resources = new Map(
    Object.keys(ENVIRONMENT_PRESETS).map((id) => [
      id,
      {
        promise: null,
        capturePromise: null,
        compiling: null,
        compiled: false,
        backgroundNode: id === 'default' ? defaultBackdrop : null,
        skyNode: null,
        probe: null,
        target: null,
        texture: null,
        attempted: false,
        available: false,
        error: null,
        generationCount: 0,
      },
    ]),
  );

  function setEnvironment(texture, intensity = 0) {
    environmentNode.value = texture ?? neutralEnvironment.texture;
    scene.environmentIntensity = texture ? intensity : 0;
  }

  // Subject IBL uses the cached neutral room in the two backdrop-independent looks.
  // Water keeps its own preset probe and the displayed scenery remains untouched.
  function refreshCharacterLook() {
    if (disposed) return;
    const preset = getPreset();
    const resource = resources.get(currentPresetId);
    const capture = resource.available ? resource.texture : null;
    if (neutralLook()) {
      ambientLight.color.set(0xffffff);
      ambientLight.intensity = characterLook === 'inspection' ? 0.18 : 0.2;
      hemisphereLight.color.set(0xffffff);
      hemisphereLight.groundColor.set(characterLook === 'inspection' ? 0x777777 : 0x8492aa);
      hemisphereLight.intensity = 0.18;
      applyAccent(null);
      const room = resources.get('default');
      setEnvironment(room.available ? room.texture : null, ENVIRONMENT_PRESETS.default.ibl.intensity);
    } else {
      if (currentPresetId === 'default') {
        restoreLightState(ambientLight, originalAmbient);
        restoreLightState(hemisphereLight, originalHemisphere);
        applyAccent(null);
      } else {
        applyLights(preset, capture ? preset.ibl : preset.lights);
        if (characterLook === 'environment-matched') {
          accentLight.intensity *= synchronizedKey && preset.keyDirection ? 0 : 0.35;
        }
      }
      setEnvironment(capture, preset.ibl.intensity);
    }
  }

  function setCharacterLook(look, synchronized = false) {
    characterLook = look;
    synchronizedKey = synchronized;
    refreshCharacterLook();
    onVisualChange?.();
  }

  function isNeutralCaptureReady() {
    return !disposed && resources.get('default').available;
  }

  // The caller keeps the current look displayed until this capture is ready.
  // A completed superseded capture may be cached, but never selects a look.
  async function prepareNeutralCapture(retry = false, isCurrent = () => true) {
    if (disposed || !preparationEnabled || !isCurrent()) return false;
    neutralCaptureRequests.add(isCurrent);
    try {
      await ensureCapture('default', retry);
      const room = resources.get('default');
      // A default-preset request may have been superseded during precompile.
      if (!disposed && isCurrent() && !room.available && !room.attempted) await ensureCapture('default', retry);
      return isNeutralCaptureReady();
    } finally {
      neutralCaptureRequests.delete(isCurrent);
    }
  }

  function applyAccent(config) {
    accentLight.intensity = config?.intensity ?? 0;
    if (!config) return;
    accentLight.color.set(config.color);
    // This is local to lightTarget, so the accent follows offset models.
    accentLight.position.fromArray(config.position);
  }

  function applyLights(preset, intensities) {
    ambientLight.color.set(preset.lightColors.ambient);
    ambientLight.intensity = intensities.ambient;
    hemisphereLight.color.set(preset.lightColors.sky);
    hemisphereLight.groundColor.set(preset.lightColors.ground);
    hemisphereLight.intensity = intensities.hemisphere;
    applyAccent(preset.accent);
    grass.setFill((preset.lights.ambient + preset.lights.hemisphere) / (intensities.ambient + intensities.hemisphere));
  }

  function applyDefault() {
    scene.background = originalBackground;
    scene.backgroundNode = defaultBackdrop;
    const resource = resources.get('default');
    setEnvironment(resource?.texture, ENVIRONMENT_PRESETS.default.ibl.intensity);
    restoreLightState(ambientLight, originalAmbient);
    restoreLightState(hemisphereLight, originalHemisphere);
    applyAccent(null);
    grass.setLook(null);
  }

  scene.backgroundNode = defaultBackdrop;
  applyDefault();

  function ensureNodes(id) {
    const resource = resources.get(id);
    if (resource.backgroundNode) return resource;
    const preset = ENVIRONMENT_PRESETS[id];
    if (preset.floor?.water) ripples ||= createRippleTexture();
    const stand = preset.grass ? grass.stand() : null;
    const { display, sky, probe } = createPresetBackground(
      preset,
      floorUniforms,
      mirror,
      { ripples, wind, stand },
      loading,
    );
    resource.backgroundNode = display;
    resource.skyNode = sky;
    resource.probe = probe;
    return resource;
  }

  const stateOf = (id) => `${id}:${resources.get(id).available}`;
  const wanted = (id) => !disposed && requestedPresetId === id;

  function isReady(id) {
    const resource = resources.get(id);
    return (
      resource.compiled &&
      (id === 'default' || resource.attempted) &&
      (!ENVIRONMENT_PRESETS[id].grass || grass.isWarm())
    );
  }

  /** Show a preset at once, with its capture if it has one (its probe already reflects it). */
  function show(id) {
    const enteringMirror = usesMirror(id) && !usesMirror(currentPresetId);
    currentPresetId = id;
    shownState = stateOf(id);
    if (id === 'default') applyDefault();
    else {
      const preset = ENVIRONMENT_PRESETS[id];
      const resource = ensureNodes(id);
      const capture = resource.available ? resource.texture : null;
      scene.background = originalBackground;
      scene.backgroundNode = resource.backgroundNode;
      if (preset.grass) lawn.set(preset);
      grass.setLook(preset.grass ?? null);
      applyLights(preset, capture ? preset.ibl : preset.lights);
      setEnvironment(capture, preset.ibl.intensity);
    }
    if (enteringMirror) warmMirror();
    refreshCharacterLook();
    updateLoadingFade();
    syncMotion();
    onPresetApplied?.();
    onVisualChange?.();
  }

  // Fade the shown backdrop while another preset is requested; true when the fade changed.
  function updateLoadingFade() {
    const fade = requestedPresetId === currentPresetId ? 0 : 1;
    const changed = loading.value !== fade;
    loading.value = fade;
    return changed;
  }

  // Show the requested preset once it is prepared, unless it is shown as it is now.
  function showIfReady(id) {
    if (wanted(id) && isReady(id) && shownState !== stateOf(id)) show(id);
  }

  // The mirror pass draws the model in a context of its own. A model shown under
  // another backdrop has not built it yet: reflect nothing until it is built,
  // rather than building it on the frame path.
  function warmMirror() {
    const warm = precompileMirror?.();
    if (!warm) return;
    const release = mirror.holdReflection();
    Promise.resolve(warm)
      .catch((error) => console.debug('Could not prepare mirror reflection shaders.', error))
      .finally(() => {
        release();
        if (!disposed) onVisualChange?.();
      });
  }

  function setPreset(id) {
    if (disposed) return false;
    const preset = ENVIRONMENT_PRESETS[id];
    if (!preset) return false;
    requestedPresetId = preset.id;
    // Until the renderer can prepare it, the selection waits behind the shown preset.
    // An explicit selection retries a failed capture.
    if (preparationEnabled) void prepareResource(preset.id, true);
    // A preset not shown at once fades the shown one meanwhile.
    if (updateLoadingFade()) onVisualChange?.();
    return true;
  }

  // Build a backdrop's pipeline once; the first frame builds whatever could not be.
  function compileBackdrop(id) {
    const resource = resources.get(id);
    if (resource.compiled || disposed) return Promise.resolve();
    resource.compiling ||= (async () => {
      try {
        await precompileBackdrop?.(resource.backgroundNode);
      } catch (error) {
        console.debug(`${id} backdrop shaders could not be prepared.`, error);
      } finally {
        resource.compiled = true;
        resource.compiling = null;
      }
    })();
    return resource.compiling;
  }

  function createCaptureScene(id, preset, resource) {
    // Default keeps its original backdrop and lights, with a neutral studio
    // reflection capture for metallic surfaces.
    if (id === 'default') return createRoomCaptureScene(id, ENVIRONMENT_PRESETS.studio);
    if (!preset.atmosphere) return createRoomCaptureScene(id, preset);
    const captureScene = new THREE.Scene();
    captureScene.userData.iblPresetId = id;
    // Capture the sky alone: the floor follows the model, while the cached
    // reflection map must not.
    captureScene.backgroundNode = resource.skyNode;
    // Broad preview softboxes preserve readable reflections against bright
    // skies. They exist only in the cached IBL capture.
    captureScene.add(...(preset.reflectionCards ?? []).map(createLightCard));
    return captureScene;
  }

  function generateIblResource(id, captureScene) {
    const resource = resources.get(id);
    resource.attempted = true;
    resource.error = null;
    let generatedTarget = null;
    let rendererState = null;
    try {
      rendererState = THREE.RendererUtils.saveRendererState(renderer);
      renderer.setMRT(null);
      pmremGenerator ||= new THREE.PMREMGenerator(renderer);
      generatedTarget = pmremGenerator.fromScene(captureScene, PMREM.sigma, PMREM.near, PMREM.far, {
        size: PMREM.size,
      });
      if (!generatedTarget?.texture) {
        throw new Error(`${id} PMREM generation returned no texture.`);
      }
      resource.target = generatedTarget;
      resource.texture = generatedTarget.texture;
      resource.available = true;
      resource.generationCount += 1;
      generatedTarget = null;
    } finally {
      if (rendererState) THREE.RendererUtils.restoreRendererState(renderer, rendererState);
      generatedTarget?.dispose?.();
    }
  }

  // Precompile, then draw, the preset's capture. A failure leaves baseline lighting.
  async function captureSky(id) {
    const preset = ENVIRONMENT_PRESETS[id];
    const resource = resources.get(id);
    let captureScene = null;
    try {
      captureScene = createCaptureScene(id, preset, resource);
      try {
        await precompileCapture?.(captureScene, PMREM.near, PMREM.far);
      } catch (error) {
        // The capture then builds what it needs as it draws.
        console.debug(`${id} capture shaders could not be prepared.`, error);
      }
      const neutralWanted = id === 'default' && [...neutralCaptureRequests].some((isCurrent) => isCurrent());
      if (disposed || (!wanted(id) && !neutralWanted)) return;
      generateIblResource(id, captureScene);
    } catch (error) {
      resource.attempted = true;
      resource.error = error?.message || String(error);
      console.debug(`${id} environment preparation failed; using baseline lighting.`, error);
    } finally {
      disposeCaptureScene(captureScene);
    }
  }

  function ensureCapture(id, retry = false) {
    const resource = resources.get(id);
    if (disposed || resource.available || (resource.attempted && !retry)) return Promise.resolve();
    if (!resource.capturePromise) {
      resource.capturePromise = captureSky(id).finally(() => {
        resource.capturePromise = null;
        if (!disposed && id === 'default' && neutralLook()) {
          refreshCharacterLook();
          onVisualChange?.();
        }
      });
    }
    return resource.capturePromise;
  }

  function prepareResource(id, retry = false) {
    const resource = resources.get(id);
    if (disposed || !resource) return Promise.resolve(false);
    // A prepared preset shows at once, even while a retried capture is pending.
    showIfReady(id);
    if (resource.promise) return resource.promise;
    // Only another explicit selection retries a failure; passive preparation
    // and repeated selections during one pending capture never schedule more work.
    const needsCapture = () => !resource.available && (!resource.attempted || retry);
    if (isReady(id) && !needsCapture()) return Promise.resolve(true);
    resource.promise = (async () => {
      try {
        // Let startup and rapid preset changes settle before expensive GPU work.
        await nextTask();
        if (!wanted(id)) return false;
        if (id !== 'default') ensureNodes(id);
        if (needsCapture()) await ensureCapture(id, retry);
        if (!wanted(id)) return false;
        // Water reflects the capture. Set before its backdrop compiles, so the
        // stand-in's PMREM conversion never runs.
        resource.probe?.setTexture(resource.available ? resource.texture : null);
        await compileBackdrop(id);
        if (!wanted(id)) return false;
        if (ENVIRONMENT_PRESETS[id].grass) await grass.prepare();
        if (!wanted(id)) return false;
        showIfReady(id);
        return true;
      } catch (error) {
        resource.error ||= error?.message || String(error);
        console.debug(`${id} environment preparation failed.`, error);
        return false;
      } finally {
        resource.promise = null;
      }
    })();
    return resource.promise;
  }

  /** Start preparing presets (once the renderer is ready); resolves when the selection shows. */
  function prepare() {
    if (disposed) return Promise.resolve(false);
    if (!preparationEnabled) {
      preparationEnabled = true;
      // Default shows first; its staged pipeline outlives a switch to another preset.
      void compileBackdrop('default');
    }
    return prepareResource(requestedPresetId);
  }

  function presetBackdropShown() {
    return currentPresetId !== 'default' && scene.backgroundNode === resources.get(currentPresetId)?.backgroundNode;
  }

  /** Precompile `object` for the mirror pass while the shown backdrop draws it; else null. */
  function compileReflection(object, camera) {
    const shown = scene.backgroundNode === defaultBackdrop || (presetBackdropShown() && !!getPreset().mirror);
    return shown ? mirror.compileReflection(renderer, scene, camera, object) : null;
  }

  function getDebugState() {
    const resourceList = [...resources.values()];
    const presetShown = presetBackdropShown();
    // setEnvironment() shows a capture or the neutral stand-in, nothing else.
    const capture = environmentNode.value === neutralEnvironment.texture ? null : environmentNode.value;
    return {
      preset: currentPresetId,
      requested: requestedPresetId,
      loadingFade: loading.value === 1,
      environmentActive: !!capture,
      environmentTexture: capture?.uuid ?? null,
      environmentIntensity: scene.environmentIntensity,
      preparationInFlight: resourceList.some(
        (resource) => resource.promise !== null || resource.compiling !== null || resource.capturePromise !== null,
      ),
      resources: Object.fromEntries(
        [...resources].map(([id, { attempted, available, compiled, generationCount, error }]) => [
          id,
          { attempted, available, compiled, generationCount, error },
        ]),
      ),
      totalPmremGenerationCount: resourceList.reduce((total, resource) => total + resource.generationCount, 0),
      atmosphere: getPreset().atmosphere || null,
      floorActive: presetShown && !getPreset().mirror,
      grass: grass.getDebugState(),
      ambientMotion: { enabled: ambientMotion, running: releaseMotion !== null },
      mirror: {
        ...mirror.getDebugState(),
        shown: scene.backgroundNode === defaultBackdrop,
        presetShown: presetShown && !!getPreset().mirror,
      },
      ground: {
        height: floorUniforms.height.value,
        center: floorUniforms.center.value.toArray(),
        scale: floorUniforms.scale.value,
      },
    };
  }

  /**
   * Place the background floor under the model. `frame` is the shadow
   * controller's locked `{ y, center: [x, z], size }`, or null for the origin.
   */
  function setGround(frame) {
    floorUniforms.height.value = frame?.y ?? 0;
    floorUniforms.center.value.fromArray(frame?.center ?? [0, 0]);
    floorUniforms.scale.value = frame?.size ?? DEFAULT_FLOOR_SCALE;
    grass.setGround(floorUniforms.height.value, frame?.center ?? [0, 0], floorUniforms.scale.value);
    mirror.setGround(frame);
  }

  function getDominantLightDirection() {
    const direction = getPreset().lightDirection;
    return direction ? [...direction] : null;
  }

  /** The shown preset (a selection still being prepared is not shown yet). */
  function getPreset() {
    return ENVIRONMENT_PRESETS[currentPresetId];
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    currentPresetId = 'default';
    requestedPresetId = 'default';
    applyDefault();
    syncMotion();
    scene.backgroundNode = originalBackgroundNode;
    scene.environmentNode = originalEnvironmentNode;
    scene.environmentIntensity = originalEnvironmentIntensity;
    defaultBackdrop.dispose();
    mirror.dispose();
    grass.dispose();
    ripples?.dispose();
    ripples = null;
    for (const [id, resource] of resources) {
      resource.target?.dispose?.();
      if (id !== 'default') resource.backgroundNode?.dispose();
      resource.skyNode?.dispose();
      resource.probe?.dispose();
      resource.target = null;
      resource.probe = null;
      resource.backgroundNode = null;
      resource.skyNode = null;
      resource.texture = null;
      resource.available = false;
    }
    environmentNode.dispose();
    neutralEnvironment.dispose();
    pmremGenerator?.dispose();
    pmremGenerator = null;
    lightTarget.remove(accentLight);
  }

  return {
    prepare,
    setPreset,
    setAmbientMotion,
    setCharacterLook,
    isNeutralCaptureReady,
    prepareNeutralCapture,
    getPreset,
    getNeutralRim: () => ENVIRONMENT_PRESETS.studio.rim,
    getDominantLightDirection,
    getDebugState,
    compileReflection,
    // Keep the mirror pass from drawing until the returned release runs.
    holdReflection: mirror.holdReflection,
    setGround,
    dispose,
  };
}
