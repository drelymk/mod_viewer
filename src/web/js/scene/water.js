// The coast and water round the outdoor presets' island, shaded inside the
// backdrop (no geometry, no mirror pass). The water follows golden-line's water
// material, scaled to a single floor shader:
// - Wind ripples come from one tileable slope texture baked from many waves. It
//   stores slope and squared slope, so where the mip chain averages ripples away
//   their roughness remains, widening the sun's glitter and softening the
//   reflection instead of turning into speckle.
// - Long wind streaks of ruffled water break the mirror into the bands real
//   water shows; the shallows stay glassy.
// - The reflection samples the preset's sky capture (its IBL), so the sky's own
//   colours and clouds appear in it. The sun is a glitter lobe from the ripples'
//   slopes rather than a mirrored disc.
// - The sand bed shows through the shallows and fades with depth, so beach and
//   water meet without a seam.
import * as THREE from 'three/webgpu';
import {
  abs,
  atan,
  color,
  dot,
  exp,
  float,
  fwidth,
  max,
  min,
  mix,
  mx_cell_noise_float,
  mx_noise_float,
  normalize,
  pmremTexture,
  reflect,
  smoothstep,
  sqrt,
  texture,
  vec2,
  vec3,
} from 'three/tsl';
import { ISLAND, WIND_DIRECTION, beachWidthNode, shoreRadiusNode } from './grass-field.js';

const freeze = Object.freeze;

const RIPPLE_SIZE = 128;
const RIPPLE_WAVES = 64;

// Rotated tiles of the baked field, `tile` model sizes across, with RMS slopes
// for glassy and wind-ruffled water.
const LAYERS = freeze([
  freeze({ angle: 0.46, tile: 0.6, calm: 0.005, windy: 0.07 }),
  freeze({ angle: 2.2, tile: 1.9, calm: 0.006, windy: 0.04 }),
]);

const WATER = freeze({
  // Fresnel floor, lifted above water's physical 2 % so the water still reads
  // as water when seen from above.
  f0: 0.04,
  // The bed drops this far per unit of distance out from the waterline.
  shelf: 0.45,
  // How fast the shallow tint turns deep, and the bed fades from view, with depth.
  murk: 10,
  clarity: 24,
});

function mulberry32(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/**
 * A tileable field of wind ripples: the sum of many waves, each a whole number
 * of cycles per tile, mostly running with the wind (+u). Texels hold the slope
 * (rg) and squared slope (ba) at unit RMS slope; layers set the steepness.
 */
export function createRippleTexture() {
  const random = mulberry32(0x5eed);
  const size = RIPPLE_SIZE;
  const su = new Float64Array(size * size);
  const sv = new Float64Array(size * size);
  for (let wave = 0; wave < RIPPLE_WAVES; wave++) {
    // Log-uniform wavelengths from half the tile down to about seven texels.
    const cycles = 2 * 9 ** random();
    const spread = random() < 0.25 ? (random() - 0.5) * Math.PI * 2 : (random() + random() - 1) * 1.15;
    const m = Math.round(Math.cos(spread) * cycles);
    const n = Math.round(Math.sin(spread) * cycles);
    if (m === 0 && n === 0) continue;
    const amplitude = Math.hypot(m, n) ** -1.5 * (0.55 + random() * 0.9);
    const phase = random() * Math.PI * 2;
    for (let y = 0; y < size; y++) {
      for (let x = 0; x < size; x++) {
        const c = Math.cos(phase + (2 * Math.PI * (m * x + n * y)) / size);
        su[y * size + x] += amplitude * m * c;
        sv[y * size + x] += amplitude * n * c;
      }
    }
  }
  let energy = 0;
  for (let i = 0; i < su.length; i++) energy += su[i] * su[i] + sv[i] * sv[i];
  const scale = 1 / Math.sqrt(energy / su.length);
  const half = THREE.DataUtils.toHalfFloat;
  const data = new Uint16Array(size * size * 4);
  for (let i = 0; i < su.length; i++) {
    const a = su[i] * scale;
    const b = sv[i] * scale;
    data.set([half(a), half(b), half(a * a), half(b * b)], i * 4);
  }
  const ripples = new THREE.DataTexture(data, size, size, THREE.RGBAFormat, THREE.HalfFloatType);
  ripples.wrapS = ripples.wrapT = THREE.RepeatWrapping;
  ripples.magFilter = THREE.LinearFilter;
  ripples.minFilter = THREE.LinearMipmapLinearFilter;
  ripples.generateMipmaps = true;
  ripples.anisotropy = 8;
  ripples.needsUpdate = true;
  return ripples;
}

/**
 * Sky reflections from the preset's sky capture. Until the capture is ready (or
 * if it fails) a small palette gradient stands in, so the water is never black.
 */
export function createSkyProbe(palette) {
  const width = 64;
  const height = 32;
  const data = new Float32Array(width * height * 4);
  const horizon = new THREE.Color(palette.horizonAway).lerp(new THREE.Color(palette.horizonToward), 0.5);
  const zenith = new THREE.Color(palette.zenith);
  const shade = new THREE.Color();
  for (let row = 0; row < height; row++) {
    // Symmetric about the horizon: only upward rays are ever sampled.
    const rise = Math.abs(Math.cos((Math.PI * (row + 0.5)) / height));
    shade.copy(horizon).lerp(zenith, THREE.MathUtils.smoothstep(rise, 0, 0.85));
    for (let column = 0; column < width; column++) data.set([shade.r, shade.g, shade.b, 1], (row * width + column) * 4);
  }
  const placeholder = new THREE.DataTexture(data, width, height, THREE.RGBAFormat, THREE.FloatType);
  placeholder.mapping = THREE.EquirectangularReflectionMapping;
  placeholder.needsUpdate = true;
  const nodes = [];
  return {
    sample(direction, roughness) {
      const node = pmremTexture(placeholder, direction, roughness);
      nodes.push(node);
      return node;
    },
    /** Reflect the capture's PMREM texture, or the stand-in for null. */
    setTexture(capture) {
      for (const node of nodes) node.value = capture ?? placeholder;
    },
    dispose() {
      for (const node of nodes) node.dispose();
      placeholder.dispose();
    },
  };
}

// Visibility of a feature with the given repeat, from the pixel footprint.
const resolved = (footprint, period) => smoothstep(period * 0.15, period * 0.6, footprint).oneMinus();

// Slope of the ripples (dh/dx, dh/dz) and the variance of what is too fine to
// resolve: each layer hands its slope over to roughness as the footprint passes
// its wavelength.
function rippleSlope(point, footprint, wind, ripples) {
  let slope = vec2(0);
  let lost = float(0);
  for (const { angle, tile, calm, windy } of LAYERS) {
    const [c, s] = [Math.cos(angle), Math.sin(angle)];
    const sample = texture(
      ripples,
      vec2(point.x.mul(c).add(point.y.mul(s)), point.y.mul(c).sub(point.x.mul(s))).div(tile),
    );
    const amp = mix(float(calm), float(windy), wind);
    const wavelength = tile / 5;
    const keep = mix(float(1), float(0.28), smoothstep(wavelength * 1.4, wavelength * 9, footprint));
    const local = sample.xy;
    const variance = max(sample.z.add(sample.w).sub(dot(local, local)), 0);
    slope = slope.add(vec2(c, s).mul(local.x).add(vec2(-s, c).mul(local.y)).mul(amp).mul(keep));
    lost = lost.add(
      variance
        .add(dot(local, local).mul(keep.mul(keep).oneMinus()))
        .mul(amp.mul(amp))
        .mul(0.5),
    );
  }
  // Capillary roughness too fine to ever resolve: little on glassy water, more in a gust.
  const micro = mix(float(0.0045), float(0.036), wind);
  return { slope, sigma2: lost.add(micro.mul(micro)) };
}

// Sun glitter: how many ripple facets lean just right to mirror the sun into the
// eye (a slope distribution about the needed slope), plus a wider lobe of steep
// cat's-paw facets that draws the long soft path toward the sun.
function sunGlitter({ view, normal, slope, sigma2, wind, sunDirection }) {
  const sun = vec3(...sunDirection);
  const halfway = normalize(view.add(sun));
  const hy = max(halfway.y, 0.05);
  const miss = vec2(halfway.x, halfway.z).negate().div(hy).sub(slope);
  const lobe = (variance) => exp(dot(miss, miss).div(variance.mul(-2))).div(variance.mul(2 * Math.PI));
  const facets = lobe(sigma2.add(0.0034 ** 2)).add(lobe(sigma2.add(wind.mul(0.0016)).add(0.0021)).mul(0.15));
  const fresnel = max(dot(view, halfway), 0).oneMinus().pow(5).mul(0.978).add(0.022);
  const lit = smoothstep(-0.008, 0.028, sunDirection[1]);
  return facets
    .mul(fresnel)
    .div(max(dot(normal, view), 0.09).mul(4).mul(hy.pow(4)))
    .mul(lit);
}

/**
 * The island's coast in the floor: the lawn (`land`, already lit) gives out over
 * patchy sandy soil onto a beach that darkens to wet sand at the waterline, then
 * water. `point` is the floor point in model sizes, `lit` the floor's light level.
 */
export function coastSurface({
  land,
  point,
  radius,
  footprint,
  direction,
  lit,
  water,
  palette,
  sunDirection,
  sky,
  ripples,
}) {
  const angle = atan(point.y, point.x.add(1e-6));
  const ragged = mx_noise_float(vec3(point.mul(7), 2)).toVar();
  // Distance inland from the waterline (negative over water), its edge ragged.
  const inland = shoreRadiusNode(angle).sub(radius).add(ragged.mul(0.012)).toVar();
  const edge = max(fwidth(inland), 1e-4);
  const beach = beachWidthNode(angle).add(ragged.mul(0.05));
  // The turf thins out into sandy soil, in clumps, where the blades thin out.
  const clumps = mx_noise_float(vec3(point.mul(16), 5));
  const cover = smoothstep(beach.sub(0.03), beach.add(ISLAND.turf), inland.add(clumps.mul(0.14)));
  const soil = smoothstep(beach.sub(0.05), beach.add(0.12), inland.add(clumps.mul(0.06)));
  const grain = mx_cell_noise_float(point.mul(700))
    .sub(0.5)
    .mul(resolved(footprint, 1 / 700));
  const tone = ragged.mul(0.06).add(grain.mul(0.12)).add(1);
  const damp = smoothstep(0.1, 0, inland);
  const dry = mix(color(water.sand), color(water.soil), soil).mul(tone).mul(lit);
  const wet = dry.mul(vec3(0.56, 0.57, 0.6));
  const ground = mix(mix(dry, wet, damp), land, cover);

  // The water, and the sky in wet sand: one reflection serves both.
  const over = smoothstep(edge, edge.negate(), inland);
  const depth = max(inland.negate(), 0).mul(WATER.shelf).toVar();
  const [wx, wz] = WIND_DIRECTION;
  const along = point.x.mul(wx).add(point.y.mul(wz));
  const across = point.y.mul(wx).sub(point.x.mul(wz));
  // Long streaks of ruffled water lying with the wind; the shallows stay glassy.
  const gust = mx_noise_float(vec3(along.mul(1.2), across.mul(4.5), 7))
    .mul(0.5)
    .add(0.5);
  const wind = smoothstep(0.52, 0.7, gust).mul(smoothstep(0.01, 0.08, depth));
  const ripple = rippleSlope(point, footprint, wind, ripples);
  const slope = ripple.slope.mul(over);
  const sigma = sqrt(ripple.sigma2);
  const normal = normalize(vec3(slope.x.negate(), 1, slope.y.negate()));
  const view = direction.negate();
  const facing = max(dot(normal, view), 0).toVar();
  const bounced = reflect(direction, normal);
  // Ruffled water shows mostly facets leaning toward the eye, which mirror higher sky.
  const ray = normalize(
    vec3(
      bounced.x,
      abs(bounced.y)
        .add(max(sigma.sub(0.008), 0).mul(1.2))
        .add(0.004),
      bounced.z,
    ),
  );
  const reflected = sky.sample(ray, mix(float(0.45), min(sigma.mul(3), 0.6), over));
  const fresnel = mix(
    float(WATER.f0),
    float(1),
    min(max(facing, sigma.mul(1.15)), 1)
      .oneMinus()
      .pow(5),
  );

  const tint = mix(color(water.shallow), color(water.deep), exp(depth.mul(-WATER.murk)).oneMinus());
  const refracted = sqrt(facing.mul(facing).oneMinus().div(1.769).oneMinus());
  const through = exp(depth.div(refracted).mul(-WATER.clarity));
  const below = mix(tint, wet.mul(mix(vec3(1), tint.div(max(tint.r, max(tint.g, tint.b))), 0.5)), through);
  const glitter = color(palette.sun).mul(
    min(sunGlitter({ view, normal, slope, sigma2: ripple.sigma2, wind, sunDirection }).mul(water.glitter), 3),
  );
  const sea = mix(below, reflected, fresnel).add(glitter);
  const sheen = mix(ground, reflected, fresnel.mul(damp).mul(0.5));
  return mix(sheen, sea, over);
}
