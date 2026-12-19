// Grass for the outdoor presets: clumps of blades covering an island round the
// model, drawn as one static mesh for a viewer that draws only on demand:
// - Blades are ribbons turned toward the camera and never thinner than about a
//   pixel, so distant grass reads as fine lines instead of flicker.
// - They are lit as translucent ribbons, each facing its own way as it leans and
//   sways: lit from either side, darkest edge-on to the light, with a faint glint
//   where one turns the sun toward the camera. Their roots dim gently, the shade
//   of the blades round them. A light the camera looks toward shines through
//   their tips (a low sun's backlit glow).
// - The model's shadow darkens them as the floor's shadow receiver darkens the
//   turf between them, so it lies on the lawn and not only under it.
// - They cast no shadows of their own, which would read as hard stripes at this
//   density. Under crowded blades the turf dims instead, close up each blade
//   shades its own foot, and near the camera the turf turns earthier, so gaps
//   between blades read as depth (`lawnTurf`).
// - Each blade grows out of the ground it stands on: its root takes on the floor's
//   own colour there (as the backdrop shows it), so it stands in its contact shade
//   instead of floating over the floor. Where the lawn thins onto bare soil and
//   sand that colour reaches well up the blade, so the lawn's edge fades into the
//   beach; in full turf only the root takes it, or the blades in front of the
//   model would merge into a slab of ground that its feet sink into.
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
  cos,
  cross,
  diffuseColor,
  exp,
  float,
  fract,
  length,
  log2,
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
  texture,
  transformNormalToView,
  uniform,
  varying,
  varyingProperty,
  vec3,
  vec4,
} from 'three/tsl';
import { createWindClock, loadingFade, mulberry32 } from './procedural.js';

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
});

/**
 * How light meets a blade. A lawn as a whole is lit from above, its light
 * `wrap`ped round, as a surface tilted up a little off true per blade (`jitter`).
 * `edge` of that light instead follows the blade's own face, which stands its own
 * way: lit from either side, darkest edge-on. Light through the face from behind
 * comes weaker and warmer (`back`), shading over across `turn` (the cosine product
 * of light and viewer off the face). Toward the tip it glints softly where it turns
 * the light toward the camera (`glint`, its tint and `sharpness`). Blades narrower
 * than a pixel get the lawn's light alone, so they never sparkle. The root keeps
 * `root` of the light, the share the blades round it leave, rising up the blade.
 * Every term is continuous in the blade's sway and the camera, so nothing flickers.
 */
const BLADE_LIGHT = freeze({
  wrap: 0.6,
  jitter: 0.4,
  edge: 0.35,
  back: freeze([0.88, 0.86, 0.68]),
  turn: 0.25,
  glint: freeze([0.12, 0.11, 0.06]),
  sharpness: 8,
  root: 0.5,
});

/** The breeze's heading on the ground (x, z); the water's wind streaks share it. */
export const WIND_DIRECTION = freeze([0.8, 0.6]);
// Broad cloud shadows travel with the breeze, sampled in the same ground
// coordinates on the blades and between them. No extra shadow map.
export function cloudShade(point, clock) {
  const x = point.x.sub(clock.mul(WIND_DIRECTION[0] * 0.075));
  const z = point.y.sub(clock.mul(WIND_DIRECTION[1] * 0.075));
  const bank = sin(x.mul(4).add(z.mul(3))).add(sin(z.mul(6).sub(x.mul(2))).mul(0.55));
  return smoothstep(0.15, 1.4, bank).mul(-0.22).add(1);
}

const WIND = freeze({ direction: WIND_DIRECTION, waves: 9, speed: 1.6, flutter: 4.3, sway: 0.18 });

/**
 * Where the blades stand, for the turf under them: over a square round the island,
 * each texel holds the blades' side-on area per unit of ground (model sizes).
 */
const STAND = freeze({
  size: 1024,
  reach: ISLAND_REACH * 1.05,
  // Points along a blade's ground projection (height fraction, share of its width).
  points: freeze([freeze([0, 0.5]), freeze([0.5, 0.33]), freeze([0.85, 0.17])]),
  // A ribbon turned any way shows 2/pi of its width side-on; tapering, a blade is
  // about 0.6 of its root width on average.
  block: (2 / Math.PI) * 0.6,
});
const STAND_TEXEL = (2 * STAND.reach) / STAND.size;

/**
 * How much the blades crowding round a turf point dim it, read over a clump's
 * width: `sky` scales how much sky their side-on area hides, `share` how much of
 * that dimming is kept (set by eye).
 */
const LAWN_COVER = freeze({ sky: 2.2, share: 0.6 });

/**
 * Near the camera the turf seen between blades is earth (the floor's `soil`), up
 * to `share`, giving way to the lawn's green from `near` to `far` (model sizes from
 * the camera), where the gaps close up. Only where blades stand, fully at `crowd`.
 */
const LAWN_SOIL = freeze({ near: 0.3, far: 1.5, share: 0.35, crowd: 0.15 });

/**
 * Right under a blade, where it stands thicker than its clump's average, the turf
 * darkens further: its contact shade, read at the pixel's own scale so it shows
 * close up and averages away with distance. `sky` and `share` as for LAWN_COVER.
 */
const LAWN_CONTACT = freeze({ sky: 1.5, share: 0.55 });
const LUMA = freeze([0.2126, 0.7152, 0.0722]);

/**
 * On bare ground a blade's lower `height` share fades into the floor's colour
 * under it, fully at the root, so it rises out of the ground rather than standing
 * on it; above that it keeps `tint` of the floor's colour. In full turf only the
 * lower `turf` share does, into the turf's contact shade, so the blades meet the
 * ground without those in front of the model merging into a slab of it.
 */
const ROOTED = freeze({ height: 0.6, tint: 0.2, turf: 0.15 });

// Add one blade (root at x, z, leaning along dx, dz) to the stand.
function standBlade(stand, x, z, dx, dz, lean, height, half) {
  const area = (2 * half * STAND.block * height) / STAND_TEXEL ** 2;
  for (const [t, share] of STAND.points) {
    const bend = lean * t * t;
    const u = (x + dx * bend + STAND.reach) / STAND_TEXEL - 0.5;
    const v = (z + dz * bend + STAND.reach) / STAND_TEXEL - 0.5;
    const i = Math.floor(u);
    const j = Math.floor(v);
    if (i < 0 || j < 0 || i + 1 >= STAND.size || j + 1 >= STAND.size) continue;
    const fu = u - i;
    const fv = v - j;
    stand[j * STAND.size + i] += area * share * (1 - fu) * (1 - fv);
    stand[j * STAND.size + i + 1] += area * share * fu * (1 - fv);
    stand[(j + 1) * STAND.size + i] += area * share * (1 - fu) * fv;
    stand[(j + 1) * STAND.size + i + 1] += area * share * fu * fv;
  }
}

function createStandTexture(stand) {
  const half = THREE.DataUtils.toHalfFloat;
  const data = new Uint16Array(stand.length);
  for (let i = 0; i < stand.length; i++) data[i] = stand[i] ? half(stand[i]) : 0;
  const map = new THREE.DataTexture(data, STAND.size, STAND.size, THREE.RedFormat, THREE.HalfFloatType);
  map.magFilter = THREE.LinearFilter;
  map.minFilter = THREE.LinearMipmapLinearFilter;
  map.generateMipmaps = true;
  map.needsUpdate = true;
  return map;
}

/**
 * The lit `turf` colour under the lawn at `point` (a node, model sizes round the
 * ground centre), `distance` (model sizes) from the camera: crowded blades dim it,
 * each blade shades its own foot (LAWN_CONTACT) and near the camera it turns
 * toward the floor's `soil` colour, at the turf's own brightness. `stand` is the
 * blades' stand texture; `footprint` the pixel's size on the ground, so distant
 * turf reads coarser levels.
 */
export function lawnTurf({ stand, point, footprint, distance, turf, soil }) {
  const at = point.div(2 * STAND.reach).add(0.5);
  const fine = log2(max(footprint.div(STAND_TEXEL), 1)).toVar();
  const crowd = texture(stand, at)
    .level(max(fine, Math.log2(GRASS.spread / STAND_TEXEL)))
    .x.toVar();
  const foot = max(texture(stand, at).level(fine).x.sub(crowd), 0);
  const contact = mix(float(1), exp(foot.mul(-LAWN_CONTACT.sky)), LAWN_CONTACT.share);
  const cover = mix(float(1), exp(crowd.mul(-LAWN_COVER.sky)), LAWN_COVER.share);
  const luma = vec3(...LUMA);
  const earth = soil.mul(turf.dot(luma).div(max(soil.dot(luma), 1e-4)));
  const near = smoothstep(LAWN_SOIL.far, LAWN_SOIL.near, distance)
    .mul(smoothstep(0, LAWN_SOIL.crowd, crowd))
    .mul(LAWN_SOIL.share);
  return mix(turf, earth, near).mul(cover).mul(contact);
}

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
 * (negative random marks a flower head), the centreline tangent in `aTangent`, and where they stand (`stand`, see
 * STAND). Seeded, so every lawn is the same.
 */
function buildGrassBlades() {
  const random = mulberry32(0x9e3779b9);
  const steps = Math.ceil(ISLAND_REACH / GRASS.cell);
  // At most one ten-point flower fan per clump, sharing its stem's tip.
  const cells = (2 * steps) ** 2;
  const capacity = cells * (GRASS.blades[1] * 5 + 10);
  const position = new Float32Array(capacity * 3);
  const blade = new Float32Array(capacity * 4);
  const tangent = new Float32Array(capacity * 3);
  const index = new Uint32Array(cells * (GRASS.blades[1] * 9 + 30));
  const stand = new Float32Array(STAND.size ** 2);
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
        const bladeHeight = tall * lerp(0.45, 1, random() ** 0.8);
        const flower = k === 0 && keep > 0.9 && radius > 0.32 && patch > 0.46 && thin < 0.15;
        const height = flower ? Math.min(tall * 1.25, GRASS.height[1]) : bladeHeight;
        // Blades splay out of their clump, each its own way.
        const heading = angle + lerp(-1, 1, random());
        const dx = Math.cos(heading);
        const dz = Math.sin(heading);
        const lean = lerp(GRASS.lean[0], GRASS.lean[1], random()) * height;
        const half = GRASS.halfWidth * lerp(0.7, 1.3, random()) * lerp(0.6, 1, mown);
        const seed = random();
        standBlade(stand, bx, bz, dx, dz, lean, height, half);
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
        if (flower) {
          const ring = vertices;
          for (let p = 0; p < 10; p++) {
            const theta = heading + (p * Math.PI) / 5;
            const reach = p % 2 ? 0.003 : 0.008;
            push(
              bx + dx * lean + Math.cos(theta) * reach,
              height + reach * 0.35,
              bz + dz * lean + Math.sin(theta) * reach,
              0,
              1,
              -seed,
              height,
              0,
              1,
              0,
            );
            index.set([first + 4, ring + p, ring + ((p + 1) % 10)], indices);
            indices += 3;
          }
        }
      }
    }
  }
  return {
    position: position.slice(0, vertices * 3),
    blade: blade.slice(0, vertices * 4),
    tangent: tangent.slice(0, vertices * 3),
    index: index.slice(0, indices),
    stand,
  };
}

/**
 * Translucent ribbons (see BLADE_LIGHT): the lawn's wrapped light, part of it
 * following each blade's `face` (view space) as far as its `detail` (0 below a
 * pixel's width) allows, a glint toward the tip, light through the blades when the
 * camera looks toward the light, and the scene's ambient sky without environment
 * lookups. `depth` dims light at the roots, where the blades around them shade it.
 * `shadow()`, if given, builds what the floor's shadow receiver leaves of the
 * light here; it multiplies all of it, as the receiver multiplies the floor.
 * `ground`, if given, is the floor's colour under the blade, which its light
 * gives way to by `rooted` (up to 1 at a root on bare ground), shadowed like the
 * rest.
 */
class GrassLightingModel extends THREE.LightingModel {
  constructor({ depth, face, detail, glint, transmit, fill, shadow, ground, rooted }) {
    super();
    this.ground = ground;
    this.rooted = rooted;
    this.depth = depth;
    this.face = face;
    this.detail = detail;
    this.glint = glint;
    this.transmit = transmit;
    this.fill = fill;
    this.shadow = shadow;
  }

  start(builder) {
    super.start(builder);
    this.shade = null;
    if (!this.shadow) return;
    const { reflectedLight } = builder.context;
    const shade = this.shadow().toVar();
    this.shade = shade;
    reflectedLight.directDiffuse.mulAssign(shade);
    reflectedLight.indirectDiffuse.mulAssign(shade);
  }

  finish(builder) {
    if (!this.ground) return;
    const { outgoingLight } = builder.context;
    const ground = this.shade ? this.ground.mul(this.shade) : this.ground;
    outgoingLight.assign(mix(outgoingLight, ground, this.rooted));
  }

  direct({ lightDirection, lightColor, reflectedLight }) {
    const light = lightColor.mul(this.depth);
    const lawn = normalView
      .dot(lightDirection)
      .add(BLADE_LIGHT.wrap)
      .div(1 + BLADE_LIGHT.wrap)
      .clamp();
    const face = normalize(this.face);
    const facing = face.dot(lightDirection).toVar();
    // Light and viewer on one side of the face (1) or on opposite sides (0).
    const front = smoothstep(-BLADE_LIGHT.turn, BLADE_LIGHT.turn, facing.mul(face.dot(positionViewDirection)));
    const own = this.detail.mul(BLADE_LIGHT.edge);
    const lit = mix(vec3(lawn), mix(vec3(...BLADE_LIGHT.back), vec3(1), front).mul(abs(facing)), own);
    reflectedLight.directDiffuse.addAssign(
      light
        .mul(lit)
        .mul(diffuseColor.rgb)
        .mul(1 / Math.PI),
    );
    // Added to the diffuse light, so the model's shadow takes it too.
    const half = normalize(lightDirection.add(positionViewDirection));
    const glint = abs(face.dot(half)).pow(BLADE_LIGHT.sharpness).mul(front).mul(this.detail);
    reflectedLight.directDiffuse.addAssign(light.mul(this.glint).mul(glint));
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

// The blade centreline point under a breeze: slow waves roll across the lawn and
// each blade flutters on its own (`data` is the `aBlade` attribute). `lean` is how
// far the breeze tips the centreline there (downwind, per unit of height).
function swayed(data, clock) {
  const point = positionGeometry.toVar();
  const [wx, wz] = WIND.direction;
  const wave = sin(point.x.mul(wx).add(point.z.mul(wz)).mul(WIND.waves).sub(clock.mul(WIND.speed)))
    .mul(0.5)
    .add(0.5);
  const flutter = sin(clock.mul(WIND.flutter).add(abs(data.z).mul(40))).mul(0.25);
  const gust = wave.mul(0.75).add(flutter).add(0.25).mul(WIND.sway);
  const bend = gust.mul(data.w).mul(data.y.mul(data.y));
  point.x.addAssign(bend.mul(wx));
  point.z.addAssign(bend.mul(wz));
  return { point, lean: vec3(wx, 0, wz).mul(gust.mul(data.y).mul(2)) };
}

// World size of a pixel at `distance` from the camera.
const pixelAt = (distance) => distance.mul(2).div(cameraProjectionMatrix.element(1).y.mul(screenSize.y));

function createGrassMaterial({ look, clock, loading, shadow, ground, stand }) {
  const data = attribute('aBlade', 'vec4');
  const rise = data.y;
  const seed = abs(data.z);
  const bladeNormal = varyingProperty('vec3', 'vGrassNormal');
  const bladeFace = varyingProperty('vec3', 'vGrassFace');
  const bladeDetail = varyingProperty('float', 'vGrassDetail');
  const bladeGround = varyingProperty('vec3', 'vGrassGround');
  const bladeBare = varyingProperty('float', 'vGrassBare');

  const positionNode = Fn(() => {
    const along = attribute('aTangent', 'vec3');
    const { point, lean } = swayed(data, clock);

    // Turn each ribbon to the camera, at least a pixel wide at its distance.
    const viewer = modelWorldMatrixInverse.mul(vec4(cameraPosition, 1)).xyz;
    const toViewer = viewer.sub(point).toVar();
    const distance = max(length(toViewer), 1e-5);
    const side = cross(along, toViewer.div(distance));
    const across = side.div(max(length(side), 0.05));
    const pixel = pixelAt(distance).mul(0.5);
    point.addAssign(across.mul(sign(data.x)).mul(max(abs(data.x), pixel)));
    bladeDetail.assign(smoothstep(0.5, 1.5, abs(data.x).div(pixel)));

    if (ground) {
      // The floor under the blade, as the backdrop shows it from here: its pixel's
      // size on the ground widens as the view grazes it, as the floor's does.
      const root = vec3(positionGeometry.x, 0, positionGeometry.z);
      const toRoot = root.sub(viewer).toVar();
      const away = max(length(toRoot), 1e-5);
      const direction = toRoot.div(away);
      const footprint = pixelAt(away).div(max(direction.y.negate(), 0.1));
      const floor = ground({ point: root.xz, footprint, distance: away, direction, stand: stand() });
      bladeGround.assign(loadingFade(floor.color, loading));
      bladeBare.assign(floor.bare);
    }

    // The lawn's normal: up, a little off per blade.
    const jitter = vec3(fract(seed.mul(7.31)).sub(0.5), 0, fract(seed.mul(13.7)).sub(0.5));
    bladeNormal.assign(normalize(vec3(0, 1, 0).add(jitter.mul(BLADE_LIGHT.jitter))));
    // The blade's own face (it stands its own way), square to its swayed centreline.
    const turn = fract(seed.mul(3.71)).mul(2 * Math.PI);
    const face = vec3(cos(turn), 0, sin(turn));
    const tangent = normalize(along.add(lean.mul(along.y)));
    bladeFace.assign(face.sub(tangent.mul(face.dot(tangent))));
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
      const blade = mix(green, straw, dry).mul(fract(seed.mul(5.77)).mul(0.35).add(0.82));
      const petals = mix(vec3(1.8, 0.91, 0.12), vec3(1.6, 1.5, 1.24), step(0.48, seed));
      const tint = mix(petals, blade, step(0, data.z));
      return loadingFade(tint.mul(cloudShade(positionGeometry.xz, clock)), loading);
    })(),
  );
  const material = new GrassMaterial({ side: THREE.DoubleSide });
  const depth = varying(
    rise
      .oneMinus()
      .pow(2)
      .mul(BLADE_LIGHT.root - 1)
      .add(1),
  );
  material.grass = {
    depth,
    face: transformNormalToView(bladeFace),
    detail: bladeDetail,
    glint: vec3(...BLADE_LIGHT.glint).mul(rise.mul(rise)),
    transmit: shade
      .mul(vec3(1.3, 1.15, 0.55))
      .mul(rise.mul(rise))
      .mul(look.transmit),
    fill: look.fill,
    shadow,
    ground: ground ? bladeGround : null,
    rooted: mix(smoothstep(ROOTED.turf, 0, rise), mix(ROOTED.tint, 1, smoothstep(ROOTED.height, 0, rise)), bladeBare),
  };
  material.positionNode = positionNode;
  material.colorNode = shade;
  material.normalNode = transformNormalToView(normalize(bladeNormal));
  material.aoNode = depth;
  return material;
}

/**
 * The lawn, added to `scene` at once (hidden) so presets never change the scene's
 * children. `precompile(mesh)` builds its shaders before it first shows; until it
 * resolves the lawn stays hidden. `loading` (a 0/1 uniform) fades it like the backdrop;
 * `clock` (`createWindClock`) moves its wind. `receiverShade()` builds the floor shadow
 * receiver's multiply (see the character shadow controller); without it the lawn
 * shows no shadow. `ground({ point, footprint, distance, direction, stand })`
 * builds `{ color, bare }` at a ground `point` (model sizes; the rest as for
 * `lawnTurf`, `direction` the unit view ray to it): the floor's colour there, and
 * how bare of turf it is (0..1). Blades on bare ground blend their roots into its
 * colour; without it they keep their own.
 */
export function createGrassField({
  scene,
  loading = uniform(0),
  clock = createWindClock(),
  receiverShade = null,
  ground = null,
  precompile = null,
  onVisualChange = null,
}) {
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
  const geometry = new THREE.BufferGeometry();
  let stand = null;
  const material = createGrassMaterial({
    look,
    clock,
    loading,
    shadow: receiverShade,
    ground,
    stand: standTexture,
  });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.name = 'viewer-grass';
  mesh.visible = false;
  // Its shadow comes from `receiverShade`, never from lighting as well.
  mesh.castShadow = false;
  mesh.receiveShadow = false;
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
    stand = createStandTexture(blades.stand);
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

  /** The blades' `stand` texture for `lawnTurf` (built with the blades). */
  function standTexture() {
    build();
    return stand;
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
    stand: standTexture,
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
      stand?.dispose();
    },
  };
}
