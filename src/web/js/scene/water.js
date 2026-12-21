// The coast and water round the outdoor presets' island, shaded inside the
// backdrop (no geometry, no mirror pass), as a single floor shader:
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
// - It moves with the lawn's wind clock: each ripple layer drifts along its own
//   waves at its own speed, so their sum keeps changing (and the glitter
//   twinkles) instead of sliding as one sheet; the wind streaks travel downwind;
//   low crests roll in and lap up the beach as a foam-edged film.
import * as THREE from 'three/webgpu';
import {
  abs,
  atan,
  color,
  dot,
  exp,
  exp2,
  float,
  floor,
  fract,
  fwidth,
  log2,
  luminance,
  max,
  min,
  mix,
  mx_cell_noise_float,
  mx_fractal_noise_float,
  mx_noise_float,
  normalize,
  pmremTexture,
  reflect,
  sin,
  smoothstep,
  sqrt,
  texture,
  vec2,
  vec3,
} from 'three/tsl';
import { ISLAND, WIND_DIRECTION, beachWidthNode, shoreRadiusNode } from './grass-field.js';
import { mulberry32, resolved } from './procedural.js';

const freeze = Object.freeze;

const RIPPLE_SIZE = 128;
const RIPPLE_WAVES = 64;

// Rotated tiles of the baked field, `tile` model sizes across, with RMS slopes
// for glassy and wind-ruffled water. Each drifts along its waves (+u) at `speed`
// model sizes a second, longer waves faster, as on real water.
const LAYERS = freeze([
  freeze({ angle: -0.35, tile: 0.22, calm: 0.004, windy: 0.045, speed: 0.12 }),
  freeze({ angle: 0.46, tile: 0.6, calm: 0.005, windy: 0.06, speed: 0.2 }),
  freeze({ angle: 2.2, tile: 1.9, calm: 0.006, windy: 0.035, speed: 0.33 }),
]);

// Ruffled streaks travel downwind at `drift` model sizes a second and reshape
// over about 1 / `evolve` seconds.
const GUSTS = freeze({ drift: 0.3, evolve: 0.06 });

// Lapping at the beach: every `period` seconds a film runs up to `reach` model
// sizes past the waterline and drains back, a little out of step along the
// coast, with foam `foam` wide at its edge. Low crests `crest` apart roll in
// ahead of it, out to `band` from the shore, with RMS slope `slope`.
const SURF = freeze({ period: 5.5, reach: 0.03, foam: 0.018, crest: 0.22, band: 0.45, slope: 0.03 });
// The foam's lace (cells per model size), its brightness over the dry sand's and
// how much of the film's edge it covers at most.
const FOAM = freeze({ scale: 40, white: 1.25, cover: 0.8 });

// Sun glints: cell size in pixels, new brightnesses per second, how rare bright
// facets are, and the share of the narrow glitter lobe that flashes.
const GLINTS = freeze({ size: 1.5, rate: 2.2, sharpness: 7, share: 0.85 });

// Reflection taps [offset in spread, weight], the spread in height per unit of
// unresolved slope, and the blur (PMREM roughness) left per unit of it.
const REFLECTION = freeze({
  taps: freeze([freeze([-1.2, 0.25]), freeze([0, 0.5]), freeze([1.2, 0.25])]),
  spread: 1.6,
  blur: 2.2,
});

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
  let current = placeholder;
  return {
    // Shaders call this as they build, which can be after setTexture().
    sample(direction, roughness) {
      const node = pmremTexture(current, direction, roughness);
      nodes.push(node);
      return node;
    },
    /** Reflect the capture's PMREM texture, or the stand-in for null. */
    setTexture(capture) {
      current = capture ?? placeholder;
      for (const node of nodes) node.value = current;
    },
    dispose() {
      for (const node of nodes) node.dispose();
      placeholder.dispose();
    },
  };
}

// Slope of the ripples (dh/dx, dh/dz) and the variance of what is too fine to
// resolve: each layer hands its slope over to roughness as the footprint passes
// its wavelength. `clock` drifts the layers; each offset wraps every tile, so it
// stays small however long the viewer runs.
function rippleSlope(point, footprint, wind, ripples, clock) {
  let slope = vec2(0);
  let lost = float(0);
  for (const { angle, tile, calm, windy, speed } of LAYERS) {
    const [c, s] = [Math.cos(angle), Math.sin(angle)];
    const drift = fract(clock.mul(speed / tile));
    const sample = texture(
      ripples,
      vec2(point.x.mul(c).add(point.y.mul(s)), point.y.mul(c).sub(point.x.mul(s)))
        .div(tile)
        .sub(vec2(drift, 0)),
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

// Glints: a pixel's share of the sun comes from a few facets that each flash for
// a moment, so the path sparkles instead of glowing evenly. Each cell, about
// `size` pixels across (two octaves cross-faded as the footprint changes), holds
// a facet that takes a new brightness `rate` times a second on its own clock and
// fades in and out; brightness averages 1 over cells and time.
function glints(point, footprint, clock) {
  const level = log2(footprint.mul(GLINTS.size)).toVar();
  const low = floor(level);
  const octave = (exponent) => {
    const id = floor(point.div(exp2(exponent)));
    const time = clock.mul(GLINTS.rate).add(mx_cell_noise_float(vec3(id, exponent.add(0.5))));
    const flash = mx_cell_noise_float(vec3(id, floor(time).add(exponent.mul(4099)).add(7)))
      .pow(GLINTS.sharpness)
      .mul(GLINTS.sharpness + 1);
    return flash.mul(sin(fract(time).mul(Math.PI))).mul(Math.PI / 2);
  };
  return mix(octave(low), octave(low.add(1)), level.sub(low));
}

// Sun glitter: how many ripple facets lean just right to mirror the sun into the
// eye (`glint`, a slope distribution about the needed slope), and a wider lobe of
// steep cat's-paw facets that draws the long soft path toward the sun (`glow`).
function sunGlitter({ view, normal, slope, sigma2, wind, sunDirection }) {
  const sun = vec3(...sunDirection);
  const halfway = normalize(view.add(sun));
  const hy = max(halfway.y, 0.05);
  const miss = vec2(halfway.x, halfway.z).negate().div(hy).sub(slope);
  const lobe = (variance) => exp(dot(miss, miss).div(variance.mul(-2))).div(variance.mul(2 * Math.PI));
  const fresnel = max(dot(view, halfway), 0).oneMinus().pow(5).mul(0.978).add(0.022);
  const lit = smoothstep(-0.008, 0.028, sunDirection[1]);
  const scale = fresnel
    .div(max(dot(normal, view), 0.09).mul(4).mul(hy.pow(4)))
    .mul(lit)
    .toVar();
  return {
    glint: lobe(sigma2.add(0.0034 ** 2)).mul(scale),
    glow: lobe(sigma2.add(wind.mul(0.0016)).add(0.0021))
      .mul(scale)
      .mul(0.15),
  };
}

/**
 * The island's ground at `point` (model sizes, `radius` from the centre): the
 * lawn (`land`, already lit) gives out over patchy sandy `soil` onto a beach of
 * `sand` (colour nodes) that darkens to wet sand toward the waterline; `lit` is
 * the floor's light level. The floor's coast and the blades' roots share it, so a
 * blade takes the colour of what it stands on. `cover` is the turf's share of it,
 * `inland` the distance from the waterline (negative over water), `damp` how wet
 * the sand is.
 */
export function coastGround({ land, point, radius, footprint, lit, sand, soil }) {
  const angle = atan(point.y, point.x.add(1e-6));
  const ragged = mx_noise_float(vec3(point.mul(7), 2)).toVar();
  // Distance inland from the waterline (negative over water), its edge ragged.
  const inland = shoreRadiusNode(angle).sub(radius).add(ragged.mul(0.012)).toVar();
  const beach = beachWidthNode(angle).add(ragged.mul(0.05));
  // The turf thins out into sandy soil, in clumps, where the blades thin out.
  const clumps = mx_noise_float(vec3(point.mul(16), 5));
  const cover = smoothstep(beach.sub(0.03), beach.add(ISLAND.turf), inland.add(clumps.mul(0.14)));
  const earth = smoothstep(beach.sub(0.05), beach.add(0.12), inland.add(clumps.mul(0.06)));
  const grain = mx_cell_noise_float(point.mul(700))
    .sub(0.5)
    .mul(resolved(footprint, 1 / 700));
  const tone = ragged.mul(0.06).add(grain.mul(0.12)).add(1);
  const damp = smoothstep(0.1, 0, inland);
  const dry = mix(sand, soil, earth).mul(tone).mul(lit);
  const wet = dry.mul(vec3(0.56, 0.57, 0.6));
  return { ground: mix(mix(dry, wet, damp), land, cover), cover, dry, wet, inland, damp };
}

/**
 * The island's coast in the floor: its ground (`coastGround`), then water.
 * `point` is the floor point in model sizes, `lit` the floor's light level and
 * `clock` the wind clock (seconds) that moves the water.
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
  clock,
}) {
  const { ground, dry, wet, inland, damp } = coastGround({
    land,
    point,
    radius,
    footprint,
    lit,
    sand: color(water.sand),
    soil: color(water.soil),
  });

  // The lap: where this stretch of beach is in its cycle (0..1), and how far
  // past the waterline the film has run: quickly up, slowly back.
  const lag = mx_noise_float(vec3(point.mul(1.4), 9)).mul(0.3);
  const cycle = fract(clock.div(SURF.period).add(lag)).toVar();
  const run = sin(cycle.pow(0.55).mul(Math.PI)).mul(SURF.reach);
  // Distance inland from the moving water's edge.
  const shore = inland.sub(run).toVar();
  const edge = max(fwidth(shore), 1e-4);

  // The water, and the sky in wet sand: one reflection serves both.
  const over = smoothstep(edge, edge.negate(), shore);
  const depth = max(shore.negate(), 0).mul(WATER.shelf).toVar();
  const [wx, wz] = WIND_DIRECTION;
  const along = point.x.mul(wx).add(point.y.mul(wz));
  const across = point.y.mul(wx).sub(point.x.mul(wz));
  // Long streaks of ruffled water lying with the wind and running down it; the
  // shallows stay glassy.
  const gust = mx_noise_float(
    vec3(along.sub(clock.mul(GUSTS.drift)).mul(1.2), across.mul(4.5), clock.mul(GUSTS.evolve).add(7)),
  )
    .mul(0.5)
    .add(0.5);
  const wind = smoothstep(0.52, 0.7, gust).mul(smoothstep(0.01, 0.08, depth));
  const ripple = rippleSlope(point, footprint, wind, ripples, clock);
  // Crests rolling in, in step with the lap and fading out to sea; their slope
  // leans along the way out from the island.
  const roll = inland
    .div(SURF.crest)
    .sub(clock.div(SURF.period))
    .sub(lag)
    .mul(Math.PI * 2);
  const swell = sin(roll)
    .mul(SURF.slope * Math.SQRT2)
    .mul(smoothstep(-SURF.band, -0.04, inland))
    .mul(resolved(footprint, SURF.crest));
  const slope = ripple.slope.add(point.div(max(radius, 1e-4)).mul(swell)).mul(over);
  const sigma = sqrt(ripple.sigma2);
  const normal = normalize(vec3(slope.x.negate(), 1, slope.y.negate()));
  const view = direction.negate();
  const facing = max(dot(normal, view), 0).toVar();
  const bounced = reflect(direction, normal);
  // Ruffled water shows mostly facets leaning toward the eye, which mirror higher sky.
  const rise = abs(bounced.y)
    .add(max(sigma.sub(0.008), 0).mul(1.2))
    .add(0.004)
    .toVar();
  // Unresolved ripples smear the sky up and down the view, into the streaks
  // rippled water shows rather than an even blur: three taps spread in height.
  const spread = sigma.mul(REFLECTION.spread).mul(over);
  const blur = mix(float(0.45), min(sigma.mul(REFLECTION.blur), 0.6), over);
  const reflected = REFLECTION.taps.reduce(
    (sum, [offset, weight]) =>
      sum.add(
        sky.sample(normalize(vec3(bounced.x, max(rise.add(spread.mul(offset)), 0.002), bounced.z)), blur).mul(weight),
      ),
    vec3(0),
  );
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
  // The glints flash after the cap, so even a path brighter than white breaks
  // into sparkles over dimmer water.
  const sun = sunGlitter({ view, normal, slope, sigma2: ripple.sigma2, wind, sunDirection });
  const sparkle = mix(float(1), glints(point, footprint, clock), GLINTS.share);
  const glitter = color(palette.sun).mul(
    min(sun.glint.mul(water.glitter), 3)
      .mul(sparkle)
      .add(min(sun.glow.mul(water.glitter), 3)),
  );
  // Foam laces the film's edge while it runs up and tears into holes as it
  // drains, lit like the sand under the sky it mirrors a little of.
  const lace = mx_fractal_noise_float(vec3(point.mul(FOAM.scale), clock.mul(0.3)), 3, 2, 0.5)
    .mul(0.5)
    .add(0.5);
  const fresh = smoothstep(0.9, 0.2, cycle);
  const band = smoothstep(-SURF.foam, SURF.foam * -0.2, shore);
  const holes = smoothstep(0.62, 0.8, lace.add(band.mul(0.2)).add(fresh.mul(0.18)));
  const froth = band.mul(mix(fresh.mul(0.35), holes, resolved(footprint, 1 / FOAM.scale))).mul(FOAM.cover);
  const foam = vec3(luminance(dry).mul(FOAM.white)).add(reflected.mul(0.12));
  const sea = mix(mix(below, reflected, fresnel).add(glitter), foam, froth);
  const sheen = mix(ground, reflected, fresnel.mul(damp).mul(0.5));
  return mix(sheen, sea, over);
}
