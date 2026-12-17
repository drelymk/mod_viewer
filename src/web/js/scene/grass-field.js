// Grass for the outdoor presets: clumps of blades covering an island round the
// model, drawn as one static mesh for a viewer that draws only on demand:
// - Blades are ribbons turned toward the camera and never thinner than about a
//   pixel, so distant grass reads as fine lines instead of flicker.
// - They darken toward the root and shade their own feet. A light the camera
//   looks toward shines through their tips (a low sun's backlit glow).
// - Toward the island's beach they shorten and thin out into the backdrop's turf,
//   which the floor surrounds with sand and water (`shoreRadius` is shared with it,
//   so no blade ever stands in the water).
// Positions are in model-size units around the ground centre. The ground frame
// scales and places the mesh, so tiny and huge models stand in the same lawn.
import * as THREE from 'three/webgpu';
import {
  Fn,
  abs,
  attribute,
  cameraPosition,
  cameraProjectionMatrix,
  cross,
  diffuseColor,
  float,
  fract,
  length,
  max,
  mix,
  modelWorldMatrixInverse,
  normalView,
  normalize,
  positionGeometry,
  positionViewDirection,
  screenSize,
  sign,
  sin,
  smoothstep,
  step,
  transformNormalToView,
  uniform,
  varying,
  varyingProperty,
  vec3,
  vec4,
} from 'three/tsl';
import { loadingFade, mulberry32 } from './procedural.js';

const freeze = Object.freeze;
const { lerp } = THREE.MathUtils;

/**
 * The island the model stands on: its shore lies `radius` model sizes out,
 * swelling and narrowing with a few waves round it ([count, share, phase]), so the
 * coast is irregular yet one closed formula for blades (JS) and floor (TSL). Its
 * beach is `beach` wide on average, wider in some bays than others.
 */
export const ISLAND = freeze({
  radius: 1.3,
  waves: freeze([freeze([3, 0.12, 0.7]), freeze([5, 0.07, 2.1]), freeze([9, 0.035, 4])]),
  beach: 0.2,
  beachWaves: freeze([freeze([4, 0.35, 1.3]), freeze([7, 0.2, 5.2])]),
  // Inland of the beach, the lawn fills in over this distance: blades thicken
  // and the turf under them takes over from sandy soil.
  turf: 0.3,
});
const ISLAND_REACH = ISLAND.radius * (1 + ISLAND.waves.reduce((sum, [, share]) => sum + share, 0));

const around = (base, waves, angle) =>
  base * waves.reduce((sum, [count, share, phase]) => sum + share * Math.sin(count * angle + phase), 1);
const aroundNode = (base, waves, angle) =>
  waves
    .reduce((sum, [count, share, phase]) => sum.add(sin(angle.mul(count).add(phase)).mul(share)), float(1))
    .mul(base);

/** Shore radius (model sizes) at `angle` = atan2(z, x) round the ground centre. */
const shoreRadius = (angle) => around(ISLAND.radius, ISLAND.waves, angle);
/** Beach width (model sizes) inland of the shore at `angle`. */
const beachWidth = (angle) => around(ISLAND.beach, ISLAND.beachWaves, angle);
/** `shoreRadius` and `beachWidth` as TSL nodes of an angle node. */
export const shoreRadiusNode = (angle) => aroundNode(ISLAND.radius, ISLAND.waves, angle);
export const beachWidthNode = (angle) => aroundNode(ISLAND.beach, ISLAND.beachWaves, angle);

const GRASS = freeze({
  // Clumps sit on a jittered grid this far apart, each holding a few blades.
  cell: 0.04,
  blades: freeze([7, 12]),
  spread: 0.03,
  height: freeze([0.024, 0.06]),
  halfWidth: 0.0017,
  lean: freeze([0.08, 0.45]),
  // Mown short around the feet, so shoes stay in view, growing to full height.
  mown: freeze({ inner: 0.12, outer: 0.42, share: 0.32 }),
  // Sparse dune blades reach this share of the way onto the beach.
  dune: 0.75,
  // Blades stand every which way, so a lawn is lit from the side as well.
  wrap: 0.6,
});

/** The breeze's heading on the ground (x, z); the water's wind streaks share it. */
export const WIND_DIRECTION = freeze([0.8, 0.6]);
const WIND = freeze({ direction: WIND_DIRECTION, waves: 9, speed: 1.6, flutter: 4.3, sway: 0.18 });
// A redraw after a pause moves the wind on by at most one frame's worth.
const WIND_STEP = 1 / 30;

// Thick and thin places a few clumps across (0..1), so the lawn is no even pile.
function patchiness(x, z) {
  return (
    0.5 +
    0.25 * Math.sin(x * 7.3 + 1.1) * Math.sin(z * 6.1 - 0.4) +
    0.25 * Math.sin((x + z) * 13.7 + 2.3) * Math.sin((x - z) * 11.9)
  );
}

/**
 * The blades as ribbons of two segments: centreline points in `position`,
 * `aBlade` = [signed half width, height fraction, blade random, blade height]
 * and the centreline tangent in `aTangent`. Seeded, so every lawn is the same.
 */
function buildGrassBlades() {
  const random = mulberry32(0x9e3779b9);
  const steps = Math.ceil(ISLAND_REACH / GRASS.cell);
  const capacity = (2 * steps) ** 2 * GRASS.blades[1] * 5;
  const position = new Float32Array(capacity * 3);
  const blade = new Float32Array(capacity * 4);
  const tangent = new Float32Array(capacity * 3);
  const index = new Uint32Array((capacity / 5) * 9);
  let vertices = 0;
  let indices = 0;
  const push = (x, y, z, half, t, seed, height, tx, ty, tz) => {
    position.set([x, y, z], vertices * 3);
    blade.set([half, t, seed, height], vertices * 4);
    tangent.set([tx, ty, tz], vertices * 3);
    vertices += 1;
  };
  for (let i = -steps; i < steps; i++) {
    for (let j = -steps; j < steps; j++) {
      const cx = (i + random()) * GRASS.cell;
      const cz = (j + random()) * GRASS.cell;
      const radius = Math.hypot(cx, cz);
      const angle = Math.atan2(cz, cx);
      const beach = beachWidth(angle);
      const keep = THREE.MathUtils.smoothstep(shoreRadius(angle) - radius, beach * GRASS.dune, beach + ISLAND.turf);
      const mown = lerp(GRASS.mown.share, 1, THREE.MathUtils.smoothstep(radius, GRASS.mown.inner, GRASS.mown.outer));
      const patch = patchiness(cx, cz);
      const tall = lerp(GRASS.height[0], GRASS.height[1], patch * 0.6 + random() * 0.4) * mown * lerp(0.35, 1, keep);
      const count = Math.round(lerp(GRASS.blades[0], GRASS.blades[1], random()) * lerp(0.6, 1, patch));
      for (let k = 0; k < count; k++) {
        const angle = random() * Math.PI * 2;
        const distance = Math.sqrt(random()) * GRASS.spread;
        const thin = random();
        if (thin >= keep) continue;
        const bx = cx + Math.cos(angle) * distance;
        const bz = cz + Math.sin(angle) * distance;
        const height = tall * lerp(0.45, 1, random() ** 0.8);
        // Blades splay out of their clump, each its own way.
        const heading = angle + lerp(-1, 1, random());
        const dx = Math.cos(heading);
        const dz = Math.sin(heading);
        const lean = lerp(GRASS.lean[0], GRASS.lean[1], random()) * height;
        const half = GRASS.halfWidth * lerp(0.7, 1.3, random()) * lerp(0.6, 1, mown);
        const seed = random();
        const first = vertices;
        for (const [t, width] of [
          [0, half],
          [0.5, half * 0.72],
          [1, 0],
        ]) {
          const bend = lean * t * t;
          const tx = dx * lean * 2 * t;
          const tz = dz * lean * 2 * t;
          const norm = Math.hypot(tx, height, tz);
          for (const side of width ? [-width, width] : [0]) {
            push(
              bx + dx * bend,
              height * t,
              bz + dz * bend,
              side,
              t,
              seed,
              height,
              tx / norm,
              height / norm,
              tz / norm,
            );
          }
        }
        index.set(
          [first, first + 1, first + 2, first + 1, first + 3, first + 2, first + 2, first + 3, first + 4],
          indices,
        );
        indices += 9;
      }
    }
  }
  return {
    position: position.slice(0, vertices * 3),
    blade: blade.slice(0, vertices * 4),
    tangent: tangent.slice(0, vertices * 3),
    index: index.slice(0, indices),
  };
}

/**
 * Lambert with a wrapped diffuse, light through the blades when the camera
 * looks toward the light, and the scene's ambient sky without environment
 * lookups. `depth` dims light at the roots, where the blades around them shade it.
 */
class GrassLightingModel extends THREE.LightingModel {
  constructor({ depth, transmit, fill }) {
    super();
    this.depth = depth;
    this.transmit = transmit;
    this.fill = fill;
  }

  direct({ lightDirection, lightColor, reflectedLight }) {
    const light = lightColor.mul(this.depth);
    const facing = normalView
      .dot(lightDirection)
      .add(GRASS.wrap)
      .div(1 + GRASS.wrap)
      .clamp();
    reflectedLight.directDiffuse.addAssign(
      light
        .mul(facing)
        .mul(diffuseColor.rgb)
        .mul(1 / Math.PI),
    );
    const through = positionViewDirection.dot(lightDirection.negate()).clamp().pow(3);
    reflectedLight.directDiffuse.addAssign(light.mul(this.transmit).mul(through));
  }

  indirect(builder) {
    const { ambientOcclusion, irradiance, reflectedLight } = builder.context;
    reflectedLight.indirectDiffuse.addAssign(
      irradiance
        .mul(this.fill)
        .mul(diffuseColor.rgb)
        .mul(1 / Math.PI)
        .mul(ambientOcclusion),
    );
  }
}

class GrassMaterial extends THREE.MeshLambertNodeMaterial {
  setupEnvironment() {
    return null;
  }

  setupLightingModel() {
    return new GrassLightingModel(this.grass);
  }
}

function createGrassMaterial(look, clock, loading) {
  const data = attribute('aBlade', 'vec4');
  const rise = data.y;
  const seed = data.z;
  const bladeNormal = varyingProperty('vec3', 'vGrassNormal');

  const positionNode = Fn(() => {
    const along = attribute('aTangent', 'vec3');
    const point = positionGeometry.toVar();
    // A breeze: slow waves roll across the lawn and each blade flutters on its own.
    const [wx, wz] = WIND.direction;
    const wave = sin(point.x.mul(wx).add(point.z.mul(wz)).mul(WIND.waves).sub(clock.mul(WIND.speed)))
      .mul(0.5)
      .add(0.5);
    const flutter = sin(clock.mul(WIND.flutter).add(seed.mul(40))).mul(0.25);
    const bend = wave.mul(0.75).add(flutter).add(0.25).mul(data.w).mul(WIND.sway).mul(rise.mul(rise));
    point.x.addAssign(bend.mul(wx));
    point.z.addAssign(bend.mul(wz));

    // Turn each ribbon to the camera, at least a pixel wide at its distance.
    const viewer = modelWorldMatrixInverse.mul(vec4(cameraPosition, 1)).xyz;
    const toViewer = viewer.sub(point).toVar();
    const distance = max(length(toViewer), 1e-5);
    const side = cross(along, toViewer.div(distance));
    const across = side.div(max(length(side), 0.05));
    const pixel = distance.mul(2).div(cameraProjectionMatrix.element(1).y.mul(screenSize.y));
    point.addAssign(across.mul(sign(data.x)).mul(max(abs(data.x), pixel.mul(0.5))));

    // Mostly up, turned a little toward the viewer, each blade a little off.
    const flat = vec3(toViewer.x, 0, toViewer.z);
    const jitter = vec3(fract(seed.mul(7.31)).sub(0.5), 0, fract(seed.mul(13.7)).sub(0.5));
    bladeNormal.assign(
      normalize(
        vec3(0, 0.9, 0)
          .add(flat.div(max(length(flat), 1e-5)).mul(0.35))
          .add(jitter.mul(0.6)),
      ),
    );
    // Seen from under the ground there is no lawn: every blade collapses.
    return point.mul(step(0, viewer.y));
  })();

  // Per blade, in the vertex stage: dark root to bright tip, its own tone, and a
  // share of dry straw blades; faded with the backdrop while another preset loads.
  const shade = varying(
    Fn(() => {
      const green = mix(look.root, look.tip, rise.pow(0.8));
      const straw = look.straw.mul(rise.mul(0.4).add(0.7));
      const dry = step(fract(seed.mul(31.3)), look.dry);
      return loadingFade(mix(green, straw, dry).mul(fract(seed.mul(5.77)).mul(0.35).add(0.82)), loading);
    })(),
  );
  const material = new GrassMaterial({ side: THREE.DoubleSide });
  material.grass = {
    depth: varying(mix(float(0.5), float(1), smoothstep(0, 0.85, rise))),
    transmit: shade
      .mul(vec3(1.3, 1.15, 0.55))
      .mul(rise.mul(rise))
      .mul(look.transmit),
    fill: look.fill,
  };
  material.positionNode = positionNode;
  material.colorNode = shade;
  material.normalNode = transformNormalToView(normalize(bladeNormal));
  material.aoNode = mix(float(0.35), float(1), smoothstep(0, 0.8, rise));
  return material;
}

/**
 * The lawn, added to `scene` at once (hidden) so presets never change the scene's
 * children. `precompile(mesh)` builds its shaders before it first shows; until it
 * resolves the lawn stays hidden. `loading` (a 0/1 uniform) fades it like the backdrop.
 */
export function createGrassField({ scene, loading = uniform(0), precompile = null, onVisualChange = null }) {
  const look = freeze({
    root: uniform(new THREE.Color()),
    tip: uniform(new THREE.Color()),
    straw: uniform(new THREE.Color()),
    dry: uniform(0),
    transmit: uniform(0),
    // Scales the scene's ambient sky back to the preset's baseline while IBL,
    // which the blades skip, has taken part of it over.
    fill: uniform(1),
  });
  const clock = uniform(0);
  let lastFrame = null;
  clock.onFrameUpdate(() => {
    const now = performance.now();
    if (lastFrame !== null) clock.value += Math.min((now - lastFrame) / 1000, WIND_STEP);
    lastFrame = now;
    return clock.value;
  });

  const geometry = new THREE.BufferGeometry();
  const material = createGrassMaterial(look, clock, loading);
  const mesh = new THREE.Mesh(geometry, material);
  mesh.name = 'viewer-grass';
  mesh.visible = false;
  mesh.castShadow = false;
  mesh.receiveShadow = true;
  mesh.userData.isViewerGround = true;
  mesh.raycast = () => {};
  scene.add(mesh);

  let shown = false;
  let built = false;
  let warm = false;
  let warming = null;
  let disposed = false;

  function build() {
    if (built) return;
    built = true;
    const blades = buildGrassBlades();
    geometry.setAttribute('position', new THREE.BufferAttribute(blades.position, 3));
    geometry.setAttribute('aBlade', new THREE.BufferAttribute(blades.blade, 4));
    geometry.setAttribute('aTangent', new THREE.BufferAttribute(blades.tangent, 3));
    geometry.setIndex(new THREE.BufferAttribute(blades.index, 1));
    // Camera-facing widening and wind move vertices a little past their rest place.
    geometry.boundingSphere = new THREE.Sphere(new THREE.Vector3(), ISLAND_REACH * 1.05);
    geometry.boundingBox = new THREE.Box3(
      new THREE.Vector3(-ISLAND_REACH, 0, -ISLAND_REACH).multiplyScalar(1.05),
      new THREE.Vector3(ISLAND_REACH, GRASS.height[1], ISLAND_REACH).multiplyScalar(1.05),
    );
  }

  function warmUp() {
    if (!precompile) warm = true;
    if (warm) return Promise.resolve();
    if (warming) return warming;
    // Shown only for the synchronous start of the precompile, which projects it.
    mesh.visible = true;
    let compiled;
    try {
      compiled = Promise.resolve(precompile(mesh));
    } finally {
      mesh.visible = false;
    }
    warming = compiled
      .catch(() => {})
      .then(() => {
        warm = true;
        warming = null;
        if (disposed || !shown) return;
        mesh.visible = true;
        onVisualChange?.();
      });
    return warming;
  }

  /** Build the blades and their shaders without showing them; resolves once they are warm. */
  function prepare() {
    if (disposed) return Promise.resolve();
    build();
    return warmUp();
  }

  /** Show the lawn with a preset's `grass` colours, or hide it for null. */
  function setLook(grass) {
    shown = !!grass && !disposed;
    if (!shown) {
      mesh.visible = false;
      return;
    }
    look.root.value.set(grass.root);
    look.tip.value.set(grass.tip);
    look.straw.value.set(grass.straw);
    look.dry.value = grass.dry;
    look.transmit.value = grass.transmit;
    void prepare();
    mesh.visible = warm;
  }

  /** Follow the locked ground frame (model-size `scale`). */
  function setGround(height, [x, z], scale) {
    mesh.position.set(x, height, z);
    mesh.scale.setScalar(scale);
    mesh.updateMatrixWorld();
  }

  return {
    setLook,
    setGround,
    prepare,
    isWarm: () => warm,
    setFill: (fill) => {
      look.fill.value = fill;
    },
    getDebugState: () => ({
      shown,
      visible: mesh.visible,
      blades: built ? geometry.index.count / 9 : 0,
    }),
    dispose() {
      if (disposed) return;
      disposed = true;
      shown = false;
      scene.remove(mesh);
      geometry.dispose();
      material.dispose();
    },
  };
}
