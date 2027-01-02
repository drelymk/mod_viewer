// Game-specific material interpretation for the pinned Three.js WebGPU
// renderer. Packed textures remain intact: their authored channels are read
// through stable TSL nodes and their bindings are changed in place.

import {
  Color,
  DataTexture,
  BackSide,
  DoubleSide,
  FrontSide,
  LinearFilter,
  MeshPhysicalNodeMaterial,
  MeshStandardNodeMaterial,
  NormalRGPacking,
  NoColorSpace,
  PhysicalLightingModel as ThreePhysicalLightingModel,
  RGBAFormat,
  SRGBColorSpace,
  TSL,
  UnsignedByteType,
  Vector2,
  Vector3,
} from 'three/webgpu';
import {
  DEFAULT_COLOR_ADJUSTMENT,
  normalizeColorAdjustment,
  tintHexFromRgb,
  tintRgbFromHex,
} from './color-adjustment.js';
import { lighting, lookLighting, modernLook, studioRoughness } from './character-lighting.js';
import { bindPortrait, portraitBaseColor, portraitOutput, portraitShade, updatePortrait } from './portrait.js';
import { packedReflection } from './packed-reflection.js';
import {
  highlightResponse,
  regionDiffuse,
  strandDiffuse,
  bindSurface,
  hairResponse,
  surfaceSpecular,
} from './surface-effects.js';
import { bindIris, irisEnabled, irisLighting } from './iris.js';
import { headLightDirection, prepareFaceCoordinates } from './face-frame.js';
import { graphInputs } from './material-construction.js';
import { SOLID_ALPHA, blendPlan, normalizeBlend } from './blend-state.js';
import { supportsCharacterPacked } from './material-eligibility.js';
import {
  abs,
  cameraViewMatrix,
  clamp,
  color,
  diffuseColor,
  floor,
  float,
  Fn,
  fwidth,
  ior,
  materialIOR,
  materialSpecularColor,
  materialSpecularIntensity,
  metalness,
  min,
  mix,
  negateOnBackSide,
  normalMap,
  normalView,
  normalViewGeometry,
  pow2,
  positionViewDirection,
  smoothstep,
  step,
  specularColor,
  specularF90,
  texture,
  uniform,
  uv,
  userData,
  vec2,
  vec3,
  vec4,
} from 'three/tsl';

const specularColorBlended = TSL.specularColorBlended;
const BRDF_Lambert = TSL.BRDF_Lambert;
const diffuseContribution = TSL.diffuseContribution;

const SOURCE_INFO = Object.freeze({
  normal_data: true,
  light_map: true,
  material_map: true,
});
const CHANNELS = new Set(['r', 'g', 'b', 'a']);

// `normalView` delegates to the material's normal node outside its NORMAL
// sub-build, so assigning it back to `material.normalNode` would recurse.
// Keep the NORMAL-path behavior locally, including flat-shading orientation.
const orientedGeometryNormal = /*@__PURE__*/ Fn((builder) => {
  let node = normalViewGeometry;
  if (builder.isFlatShading() !== true) node = negateOnBackSide(node);
  return node;
}, 'vec3').once()();

function createPlaceholder(name, bytes, colorSpace) {
  const result = new DataTexture(new Uint8Array(bytes), 1, 1, RGBAFormat, UnsignedByteType);
  result.name = `mod-viewer-${name}-placeholder`;
  // WebGPU can retain the placeholder sampler when the hair maps arrive.
  if (['band_mask', 'hair_uv', 'hair_ramp', 'hair_noise'].includes(name)) {
    result.minFilter = result.magFilter = LinearFilter;
  }
  result.colorSpace = colorSpace;
  result.needsUpdate = true;
  return result;
}

// These textures are deliberately shared. A disabled binding still needs a
// valid texture object so changing a role does not introduce a new graph or
// force a material/pipeline rebuild.
const DIFFUSE_PLACEHOLDER = createPlaceholder('diffuse', [255, 255, 255, 255], SRGBColorSpace);
const NORMAL_PLACEHOLDER = createPlaceholder('normal', [128, 128, 255, 255], NoColorSpace);
const PACKED_PLACEHOLDER = createPlaceholder('packed', [0, 0, 0, 255], NoColorSpace);

const PLACEHOLDERS = Object.freeze({
  glint: createPlaceholder('glint', [0, 0, 0, 255], NoColorSpace),
  ...Object.fromEntries(
    [
      'hair_uv',
      'hair_ramp',
      'hair_noise',
      'band_mask',
      'region',
      'atlas',
      'cap_two',
      'cap_three',
      'cap_four',
      'anisotropy',
      'glitter',
      'glitter_map',
      'crystal',
      'sparkle',
      'single',
      'strand',
      'specular_mask',
      'specular',
      'transition',
      'expression',
      'occlusion',
      'coat',
    ].map((slot) => [slot, createPlaceholder(slot, [0, 0, 0, 0], NoColorSpace)]),
  ),
  reflection: createPlaceholder('reflection', [0, 0, 0, 0], SRGBColorSpace),
  flow_map: PACKED_PLACEHOLDER,
  height_map: PACKED_PLACEHOLDER,
  coverage: PACKED_PLACEHOLDER,
  eye_mask: createPlaceholder('eye-mask', [0, 0, 0, 0], NoColorSpace),
  glow: createPlaceholder('glow', [0, 0, 0, 0], SRGBColorSpace),
  packed_metal: createPlaceholder('packed_metal', [0, 0, 0, 0], NoColorSpace),
  packed_shadow: createPlaceholder('packed_shadow', [255, 255, 255, 255], SRGBColorSpace),
  packed_stockings: createPlaceholder('packed_stockings', [128, 128, 128, 255], SRGBColorSpace),
  ...Object.fromEntries(
    Array.from({ length: 5 }, (_, i) => [
      'packed_cap' + i,
      createPlaceholder('packed_cap' + i, [0, 0, 0, 0], SRGBColorSpace),
    ]),
  ),
  matcap: createPlaceholder('matcap', [0, 0, 0, 255], SRGBColorSpace),
  eye_matcap: createPlaceholder('eye-matcap', [0, 0, 0, 0], SRGBColorSpace),
  ...Object.fromEntries(
    ['iris_layer_1', 'iris_layer_2', 'iris_layer_3'].map((slot) => [
      slot,
      createPlaceholder(slot, [0, 0, 0, 0], SRGBColorSpace),
    ]),
  ),
  diffuse: DIFFUSE_PLACEHOLDER,
  normal_map: NORMAL_PLACEHOLDER,
  normal_data: PACKED_PLACEHOLDER,
  light_map: PACKED_PLACEHOLDER,
  // ZZZ IDs and coverage arrive independently after shader compilation.
  material_map: createPlaceholder('material-map', [0, 0, 0, 255], NoColorSpace),
  emission_map: PACKED_PLACEHOLDER,
  opacity_map: PACKED_PLACEHOLDER,
  // Keep the mirrored sampler distinct from other packed inputs even
  // when the first shader build precedes the lazy texture request.
  face_sdf: createPlaceholder('face-sdf', [0, 0, 0, 0], NoColorSpace),
});

function validRef(ref) {
  return !!ref && SOURCE_INFO[ref.source] === true && CHANNELS.has(ref.channel);
}

function hasNumericValue(value) {
  return value != null && Number.isFinite(Number(value));
}

function profileRenderSources(profile) {
  return [
    profile?.shadow_mask,
    profile?.metalness,
    profile?.roughness,
    profile?.specular,
    profile?.specular_area,
    profile?.toon_specular_mask,
    profile?.metal_route,
  ]
    .filter(validRef)
    .map((ref) => ref.source)
    .filter((source, index, all) => all.indexOf(source) === index);
}

function profileNormalXY(profile) {
  const xy = profile?.normal_xy;
  return Array.isArray(xy) && xy.length === 2 && xy.every((channel) => CHANNELS.has(channel)) ? xy : null;
}

function profileNormalSources(profile) {
  // The source is part of the material profile, independent of packed
  // response classification.
  return profileNormalXY(profile) && profile?.normal_source === 'normal_data' ? ['normal_data'] : [];
}

function profileDebugSource(profile, mode) {
  let ref = null;
  if (mode === 'material-id') ref = profile?.material_id;
  else if (mode === 'shadow-mask') ref = profile?.shadow_mask;
  else if (mode === 'normal-data-b') ref = profile?.normal_data_b;
  else if (mode === 'normal-data-a') ref = profile?.normal_data_a;
  return validRef(ref) ? ref.source : null;
}

const DEBUG_MODE_VALUES = Object.freeze({
  off: 0,
  'material-id': 1,
  'specular-area': 2,
  'shadow-mask': 3,
  'normal-data-b': 4,
  'normal-data-a': 5,
});

function normalizeDebugMode(mode) {
  return Object.hasOwn(DEBUG_MODE_VALUES, mode) ? mode : 'off';
}

/** Decode a scalar material-id channel (`five_region_scalar`) into its authored region number. */
export function decodeMaterialIdValue(raw, decoder) {
  if (decoder !== 'five_region_scalar') return 0;
  if (raw > 0.8) return 2;
  if (raw >= 0.6) return 5;
  if (raw > 0.4) return 3;
  if (raw >= 0.2) return 4;
  return 1;
}

function hasPackedResponse(profile) {
  return profileRenderSources(profile).length > 0;
}

function createBinding(role, uvNode) {
  const textureNode = texture(PLACEHOLDERS[role], uvNode);
  // Explicit UV nodes disable TextureNode's matrix path by default. Keep it
  // enabled for stable bindings so transport-owned DDS orientation matrices
  // are consumed after async texture replacement without rebuilding a graph.
  textureNode.setUpdateMatrix(true);
  return {
    role,
    placeholder: PLACEHOLDERS[role],
    textureNode,
    enabledNode: uniform(false),
  };
}

function createBindings(hasUv) {
  // Keep the UV nodes stable for the lifetime of the material. They are only
  // attached to the graph when the geometry actually has a UV attribute.
  const primaryUv = hasUv ? uv() : null;
  return {
    diffuse: createBinding('diffuse', primaryUv),
    normal_map: createBinding('normal_map', primaryUv),
    normal_data: createBinding('normal_data', primaryUv),
    light_map: createBinding('light_map', primaryUv),
    material_map: createBinding('material_map', primaryUv),
    emission_map: createBinding('emission_map', primaryUv),
    opacity_map: createBinding('opacity_map', primaryUv),
  };
}

function channelNode(ref, bindings) {
  const binding = bindings[ref.source];
  let result = binding.textureNode[ref.channel];
  if (ref.invert) result = float(1).sub(result);
  return result;
}

function enabledChannelNode(ref, bindings, disabledValue) {
  const binding = bindings[ref.source];
  return binding.enabledNode.select(channelNode(ref, bindings), float(disabledValue));
}

function numericOr(value, fallback) {
  return hasNumericValue(value) ? Number(value) : fallback;
}

function createSpecularResponseNode(profile, bindings) {
  if (!validRef(profile?.specular)) return float(1);
  const sampled = enabledChannelNode(profile.specular, bindings, 1);
  const response = sampled.mul(float(numericOr(profile.specular_scale, 1))).clamp(0, 1);
  return hasNumericValue(profile.specular_influence)
    ? mix(float(1), response, clamp(float(Number(profile.specular_influence)), 0, 1))
    : response;
}

function createMaterialIdNode(profile, bindings, packed) {
  const ref = profile?.material_id;
  if (!validRef(ref) || profile?.material_id_decoder !== 'five_region_scalar') {
    return float(0);
  }
  const standard = channelNode(ref, bindings);
  const raw = packed ? packed.normalId.select(bindings.normal_map.textureNode.b, standard) : standard;
  // The inclusive/exclusive comparisons mirror HoyoToon's sequential
  // assignments: later overlapping regions own the exact .40/.80 edges.
  return raw
    .greaterThan(0.8)
    .select(
      2,
      raw.greaterThanEqual(0.6).select(5, raw.greaterThan(0.4).select(3, raw.greaterThanEqual(0.2).select(4, 1))),
    );
}

function createSpecularAreaNode(profile, bindings) {
  return validRef(profile?.specular_area) ? enabledChannelNode(profile.specular_area, bindings, 1) : float(1);
}

function createProfileNormalNode(profile, bindings, normalScaleNode, fallbackNormal, packed) {
  const xy = profileNormalXY(profile);
  let hasNormal;
  let mappedNormal;
  if (xy) {
    const binding = bindings[profile?.normal_source === 'normal_data' ? 'normal_data' : 'normal_map'];
    const sampled = vec3(binding.textureNode[xy[0]], binding.textureNode[xy[1]], 1);
    mappedNormal = normalMap(sampled, normalScaleNode);
    mappedNormal.unpackNormalMode = NormalRGPacking;
    // Zero-filled RG cannot encode a unit normal; preserve the mesh normal there.
    hasNormal = binding.enabledNode.and(sampled.x.max(sampled.y).greaterThan(0));
  } else {
    const binding = bindings.normal_map;
    hasNormal = binding.enabledNode;
    mappedNormal = normalMap(binding.textureNode, normalScaleNode);
  }
  return Fn(() => {
    // Both branches use the face direction. Initialize it before the normal
    // map branch so a disabled map cannot leave the fallback normal at zero.
    const geometryNormal = fallbackNormal.toVar();
    const normal = hasNormal.select(mappedNormal, geometryNormal);
    if (!packed) return normal;
    // Keep steep strand slopes from turning subpixel edges into bright rim streaks.
    const grazing = smoothstep(0.4, 1, normal.dot(geometryNormal).oneMinus());
    const soften = packed.hair.mul(grazing.mul(0.28).add(0.6));
    return mix(normal, geometryNormal, soften);
  })();
}

function createRawChannelNode(ref, bindings) {
  return validRef(ref) ? enabledChannelNode(ref, bindings, 0) : float(0);
}

function colorMap(rgb, transform) {
  return vec3(transform(rgb.r), transform(rgb.g), transform(rgb.b));
}

function linearToEditorSrgbChannel(value) {
  const clamped = value.clamp(0, 1);
  return clamped.lessThanEqual(0.0031308).select(
    clamped.mul(12.92),
    clamped
      .pow(1 / 2.4)
      .mul(1.055)
      .sub(0.055),
  );
}

function editorSrgbToLinearChannel(value) {
  const clamped = value.clamp(0, 1);
  return clamped.lessThanEqual(0.04045).select(clamped.div(12.92), clamped.add(0.055).div(1.055).pow(2.4));
}

function rgbToHsv(rgb) {
  const maximum = rgb.r.max(rgb.g).max(rgb.b);
  const minimum = rgb.r.min(rgb.g).min(rgb.b);
  const delta = maximum.sub(minimum);
  const safeDelta = delta.max(0.000001);
  const redHue = rgb.g.sub(rgb.b).div(safeDelta);
  const greenHue = rgb.b.sub(rgb.r).div(safeDelta).add(2);
  const blueHue = rgb.r.sub(rgb.g).div(safeDelta).add(4);
  const hue = maximum
    .equal(rgb.r)
    .select(redHue.lessThan(0).select(redHue.add(6), redHue), maximum.equal(rgb.g).select(greenHue, blueHue))
    .div(6);
  const saturation = maximum.equal(0).select(0, delta.div(maximum));
  return vec3(hue, saturation, maximum);
}

function hsvToRgb(hsv) {
  const hue = hsv.x;
  const saturation = hsv.y;
  const value = hsv.z;
  const sectorValue = hue.mul(6);
  const sector = floor(sectorValue);
  const fraction = sectorValue.sub(sector);
  const p = value.mul(float(1).sub(saturation));
  const q = value.mul(float(1).sub(saturation.mul(fraction)));
  const t = value.mul(float(1).sub(saturation.mul(float(1).sub(fraction))));
  return sector
    .equal(0)
    .select(
      vec3(value, t, p),
      sector
        .equal(1)
        .select(
          vec3(q, value, p),
          sector
            .equal(2)
            .select(
              vec3(p, value, t),
              sector.equal(3).select(vec3(p, q, value), sector.equal(4).select(vec3(t, p, value), vec3(value, p, q))),
            ),
        ),
    );
}

function adjustColorChannel(channel, intensity, amount) {
  const reduced = channel.mul(amount);
  const filled = mix(channel, intensity, amount.sub(1));
  return amount.lessThanEqual(1).select(reduced, filled);
}

function createColorAdjustmentNode(state, baseColor) {
  const editorColor = colorMap(baseColor, linearToEditorSrgbChannel);
  const sourceIntensity = editorColor.r.max(editorColor.g).max(editorColor.b);
  const tinted = state.colorTintNode.mul(sourceIntensity);
  const adjustmentColor = state.colorTintEnabledNode.select(tinted, editorColor);
  const hsv = rgbToHsv(adjustmentColor);
  let hue = hsv.x.add(state.colorHueNode.div(360));
  hue = hue.lessThan(0).select(hue.add(1), hue);
  hue = hue.greaterThanEqual(1).select(hue.sub(1), hue);
  const adjustedHsv = vec3(
    hue,
    hsv.y.mul(state.colorSaturationNode).clamp(0, 1),
    hsv.z.mul(state.colorBrightnessNode).clamp(0, 1),
  );
  let result = hsvToRgb(adjustedHsv);
  result = result.sub(0.5).mul(state.colorContrastNode).add(0.5);
  const intensity = result.r.max(result.g).max(result.b);
  result = vec3(
    adjustColorChannel(result.r, intensity, state.colorRedNode),
    adjustColorChannel(result.g, intensity, state.colorGreenNode),
    adjustColorChannel(result.b, intensity, state.colorBlueNode),
  ).clamp(0, 1);
  result = result.clamp(0, 1);
  result = colorMap(result, editorSrgbToLinearChannel);
  return state.colorAdjustmentEnabledNode.select(result, baseColor);
}

function createDebugOutputNode(state, baseColor) {
  // Build the mode table once while the material graph is created.  An
  // unsupported mode has no active branch, so the final output remains the
  // normal shaded result for that material in a mixed-profile scene.
  const outputs = [
    ['material-id', state.hasMaterialId ? materialIdDebugColor(state.materialIdNode) : null],
    ['specular-area', state.hasSpecularArea ? vec3(state.specularAreaNode) : null],
    ['shadow-mask', state.hasShadowMask ? vec3(state.shadowMaskNode) : null],
    ['normal-data-b', state.hasNormalDataB ? vec3(state.normalDataBNode) : null],
    ['normal-data-a', state.hasNormalDataA ? vec3(state.normalDataANode) : null],
  ].filter(([, node]) => node !== null);

  let output = baseColor;
  let active = float(0);
  for (const [mode, node] of outputs.reverse()) {
    const selected = state.debugModeNode.equal(DEBUG_MODE_VALUES[mode]);
    output = selected.select(node, output);
    active = selected.select(1, active);
  }
  state.debugOutputNode = output;
  state.debugActiveNode = active;
  return output;
}

function materialIdDebugColor(materialIdNode) {
  const id5 = color(0x9b59b6);
  const id4 = materialIdNode.lessThan(5).select(color(0xf1c40f), id5);
  const id3 = materialIdNode.lessThan(4).select(color(0x2ecc71), id4);
  const id2 = materialIdNode.lessThan(3).select(color(0xe74c3c), id3);
  return materialIdNode.lessThan(2).select(color(0x2e86de), id2);
}

/**
 * The game keeps a see-through pixel when its smoothstep value plus a dither in [0, 5/6) reaches 5/6,
 * so the kept share is 6/5 of that value. The coverage is min(1, 1.2 * smoothstep(0, 1, value)), where the
 * value is the mask's red channel or, for a ``diffuse_alpha`` mask, the diffuse alpha.
 */
const MASK_COVERAGE_GAIN = 1.2;

/**
 * The one alpha per pixel of a blended part, from whichever sources its blend state carries: the diffuse alpha
 * (unless the mod's constant factor is the whole alpha), the Asset's see-through coverage, each scaled by the
 * material opacity, and the share an effects mask keeps (`1 - red`: 0 is solid, 1 is discarded). Until a
 * texture loads, or when no mask is active under the current controls, that source leaves the part showing.
 */
function blendAlphaNode(blend, bindings, hasUv) {
  let alpha = float(1);
  if (blend.translucent) {
    const diffuseAlpha =
      blend.constant || !hasUv
        ? float(1)
        : bindings.diffuse.enabledNode.select(bindings.diffuse.textureNode.a, float(1));
    alpha = diffuseAlpha.mul(float(blend.opacity));
  } else if (blend.seeThrough) {
    // The game dithers these see-through garments in its depth-writing pass; the coverage is its dither's
    // expected value.
    const diffuseAlpha = blend.seeThrough.source === 'diffuse_alpha';
    const mask = diffuseAlpha ? bindings.diffuse : bindings.light_map;
    const remapped = (diffuseAlpha ? mask.textureNode.a : mask.textureNode.r)
      .sub(float(blend.seeThrough.offset))
      .div(float(blend.seeThrough.width))
      .clamp(0, 1);
    const maskValue = mask.enabledNode.select(remapped, float(1));
    const coverage = min(float(MASK_COVERAGE_GAIN).mul(smoothstep(float(0), float(1), maskValue)), float(1));
    alpha = coverage.mul(float(blend.opacity));
  }
  if (blend.cutoff != null) {
    const diffuse = bindings.diffuse;
    const sample = diffuse.enabledNode.select(diffuse.textureNode.a, float(1));
    // Keep equality, including a completely opaque texel at a cutoff of one.
    alpha = step(float(blend.cutoff), sample);
  }
  if (blend.effectsMask) {
    const mask = bindings.opacity_map;
    alpha = alpha.mul(mask.enabledNode.select(float(1).sub(mask.textureNode.r.clamp(0, 1)), float(1)));
  }
  return alpha;
}

/**
 * What a part's alpha means to each of its objects. A split part (see blendPlan) draws as one object per layer,
 * told apart by `userData.blendLayer`: 0 draws only the solid pixels, 1 only the translucent ones. Anything else
 * draws its alpha as it is.
 */
function blendOpacityNode(blend, bindings, hasUv) {
  const alpha = blendAlphaNode(blend, bindings, hasUv);
  if (!blendPlan(blend).split) return alpha;
  const layer = userData('blendLayer', 'float');
  return layer.greaterThan(0.5).select(alpha.mul(step(alpha, float(SOLID_ALPHA))), step(float(SOLID_ALPHA), alpha));
}

function setStableMaterialNodes(material, state, fallbackColor) {
  const { bindings, hasUv, profile } = state;
  const fallbackNormal = orientedGeometryNormal;
  let baseColor;
  if (hasUv) {
    // Apply adjustments only to an active diffuse sample. A loading, failed,
    // disabled or no-texture state must retain the viewer's flat fallback.
    const adjustedDiffuse = portraitBaseColor(
      state,
      createColorAdjustmentNode(state, bindings.diffuse.textureNode.rgb),
    );
    baseColor = bindings.diffuse.enabledNode.select(adjustedDiffuse, color(fallbackColor));
    material.normalNode = createProfileNormalNode(
      profile,
      bindings,
      state.normalScaleNode,
      fallbackNormal,
      state.packed,
    );
    if (bindings.occlusion) {
      const active = bindings.face_sdf.enabledNode
        .and(bindings.diffuse.enabledNode)
        .and(bindings.occlusion.enabledNode);
      material.aoNode = active.select(bindings.occlusion.textureNode.r.mul(0.22).mul(faceFalloff).oneMinus(), float(1));
    }
  } else {
    baseColor = color(fallbackColor);
    material.normalNode = fallbackNormal;
  }
  material.colorNode = createDebugOutputNode(state, baseColor);
  material.emissiveNode = state.emissionNode;
  if (blendPlan(state.blend).blended || state.blend.cutoff != null) {
    material.opacityNode = blendOpacityNode(state.blend, bindings, hasUv);
  }

  if (!state.packedResponse) return;

  // The pinned renderer exposes specularIntensityNode but MeshPhysicalNodeMaterial's
  // built-in setup does not consume that override. GamePhysicalNodeMaterial
  // applies this stable response before the metallic mix instead.
  state.specularResponseNode = createSpecularResponseNode(profile, bindings);

  if (validRef(profile.metalness)) {
    const sampled = enabledChannelNode(profile.metalness, bindings, 0);
    material.metalnessNode = sampled.mul(float(numericOr(profile.metalness_scale, 1))).clamp(0, 1);
  }
}

function applyDebugOverride(state, result) {
  if (!state?.debugOutputNode || !state?.debugActiveNode) return result;
  return state.debugActiveNode.lessThan(0.5).select(result, vec4(state.debugOutputNode, result.a));
}

// Environment-owned rim look shared by every material: a tint the silhouette
// leans toward, a strength scale and the world direction toward the light the
// rim wraps. Uniforms keep preset changes rebuild-free.
const RIM_TINT_MIX = 0.45;
// The rim is that light catching the edges: RIM_BACK where an edge turns toward
// it with the eye looking into it (a backlight), RIM_FRONT where it is lit from
// the eye's side, and RIM_FLOOR on edges turned away, so the whole outline still
// reads for inspection. Downward-facing edges keep RIM_UNDER: the rim is sky
// light, not floor light.
const RIM_BACK = 2.4;
const RIM_FRONT = 0.6;
const RIM_FLOOR = 0.3;
const RIM_UNDER = 0.45;
const viewerRimTintNode = uniform(new Color(1, 1, 1));
const viewerRimScaleNode = uniform(1);
const viewerRimDirectionNode = uniform(new Vector3(0, 0, -1));

/** Apply an environment preset's rim `{ color, strength, direction }` (direction toward the light, world space). */
export function setViewerRimLook({ color: tint, strength, direction }) {
  viewerRimTintNode.value.set(tint);
  viewerRimScaleNode.value = strength;
  viewerRimDirectionNode.value.fromArray(direction);
}

/** The active rim look, for diagnostics and tests. */
export function getViewerRimLook() {
  return {
    color: viewerRimTintNode.value.getHex(),
    strength: viewerRimScaleNode.value,
    direction: viewerRimDirectionNode.value.toArray(),
  };
}

function applyViewerRim(state, result) {
  if (!state?.rimEnabledNode || !state?.rimStrengthNode || !state?.rimPowerNode) {
    return result;
  }
  const facing = abs(normalView.dot(positionViewDirection)).clamp(0, 1);
  const edge = float(1).sub(facing);
  const light = cameraViewMatrix.mul(vec4(viewerRimDirectionNode, 0)).xyz.normalize();
  const up = cameraViewMatrix.mul(vec4(0, 1, 0, 0)).xyz;
  // A light behind the model grazes its silhouette (normals across the light), so
  // edges count as turned toward it well before they face it.
  const turned = smoothstep(-0.45, 0.25, normalView.dot(light));
  const into = smoothstep(-0.05, 0.85, positionViewDirection.dot(light).negate());
  const lit = turned.mul(mix(float(RIM_FRONT), float(RIM_BACK), into));
  const upward = smoothstep(-0.45, 0.35, normalView.dot(up));
  // Geometry that turns through a large angle inside one pixel (hair strands,
  // beads, chain links) would sparkle as it moves; the rim stays off it.
  const calm = smoothstep(0.3, 0.95, fwidth(normalViewGeometry).length()).oneMinus().mul(0.92).add(0.08);
  const amount = edge
    .pow(state.rimPowerNode)
    .mul(state.rimStrengthNode)
    .mul(viewerRimScaleNode)
    .mul(lighting.rimStrength)
    .mul(state.rimEnabledNode)
    .mul(mix(float(RIM_FLOOR), float(1), lit))
    .mul(mix(float(RIM_UNDER), float(1), upward))
    .mul(calm);
  const tint = mix(diffuseColor.rgb, viewerRimTintNode, float(RIM_TINT_MIX));
  return vec4(result.rgb.add(tint.mul(amount)), result.a);
}

const faceKey = new Vector3(0, 0, 1);
let faceKeyLight;

export function setFaceKeyLight(light) {
  faceKeyLight = light;
}

const faceFalloff = Fn((builder) => {
  if (builder.geometry.hasAttribute('faceDistance')) {
    return smoothstep(0, 1, TSL.attribute('faceDistance', 'float'));
  }
  if (!builder.geometry.hasAttribute('faceCoord')) return float(1);
  const coord = TSL.attribute('faceCoord', 'vec2');
  // Shorten the lower radius so the lift ends above the neck seam.
  const height = coord.y.max(coord.y.mul(-1.25));
  return smoothstep(0.35, 1, vec2(coord.x, height).length()).oneMinus();
}, 'float').once()();

function faceIrradiance(state, lightData, factor, falloff) {
  const { lightNode, lightColor } = lightData;
  const binding = state.bindings.face_sdf;
  const light = state.faceLight;
  // Combine the two threshold bands. The front/back limits agree across
  // both mirrors, including at the vertical pole where azimuth is undefined.
  const second = state.portrait?.channels === 'rg' ? binding.textureNode.g : binding.textureNode.a;
  const field = state.portrait?.channels === 'r' ? binding.textureNode.r : binding.textureNode.r.add(second).mul(0.5);
  const angle = TSL.atan(abs(light.x).max(0.0001), light.z).div(Math.PI);
  const threshold = smoothstep(0.23, 0.77, angle);
  const shadow = lightBand(field.mul(0.8).add(0.1), threshold, float(0.1));
  const front = lightBand(light.z, float(0), float(0.3));
  const band = mix(front, shadow, smoothstep(0.05, 0.6, abs(light.x)));
  // Shape the key alone. Ambient light, environment color and accents
  // stay in the same lighting space as the adjacent skin.
  const key = lightNode.baseColorNode
    ? mix(lightNode.baseColorNode, lightColor, shadowStrength().mul(0.35 / 0.62))
    : lightColor;
  const authored = key.mul(mix(diffuseShade(0.25, vec3(0.28, 0.23, 0.25)), vec3(1.0), band));
  const active = binding.enabledNode.and(state.bindings.diffuse.enabledNode);
  const ordinary = characterLight(lightData).mul(factor);
  const shaded =
    state.portrait?.layer === 'face'
      ? portraitShade(state, authored, band, key, lightData.reflectedLight.directSpecular, active, falloff)
      : authored;
  return active.select(mix(ordinary, shaded, falloff.mul(0.84)), ordinary);
}

function applyViewerOutput(state, result) {
  // Rim and debug paths reuse RGB and alpha. Cache the lit result so those
  // reads cannot redeclare the physical lighting model's shader constants.
  return applyDebugOverride(state, applyViewerRim(state, irisLighting(state, portraitOutput(state, result.toVar()))));
}

function createEmissionNode(profile, bindings, hasUv) {
  if (!hasUv) return vec3(0);
  if (profile?.emission_source === 'diffuse_times_alpha') {
    const { diffuse, emission_map: mask } = bindings;
    return mask.enabledNode.and(diffuse.enabledNode).select(diffuse.textureNode.rgb.mul(mask.textureNode.a), vec3(0));
  }
  if (profile?.emission_source !== 'emission_map_rgb') return vec3(0);
  const strength = clamp(float(numericOr(profile.emission_strength, 1)), 0, 1);
  return bindings.emission_map.enabledNode.select(bindings.emission_map.textureNode.rgb.mul(strength), vec3(0));
}

function physicalLightingFlags(material) {
  return [
    material.useClearcoat,
    material.useSheen,
    material.useIridescence,
    material.useAnisotropy,
    material.useTransmission,
    material.useDispersion,
  ].map((value) => value === true);
}

// Thin painted shadow lines can be narrower than a pixel. Average G over
// the pixel footprint, keeping all other channels (especially IDs) intact.
function strandVisibility(binding, hair) {
  return Fn(() => {
    const map = binding.textureNode;
    const value = map.g.toVar();
    // This condition is uniform for the draw, including while textures load.
    TSL.If(hair.greaterThan(0), () => {
      const coord = uv();
      const dx = TSL.dFdx(coord).mul(0.33);
      const dy = TSL.dFdy(coord).mul(0.33);
      const at = (offset) => map.sample(coord.add(offset)).setUpdateMatrix(true).g;
      const a = dx.add(dy),
        b = dx.sub(dy);
      value.assign(at(a).add(at(a.negate())).add(at(b)).add(at(b.negate())).mul(0.25));
    });
    return value;
  })();
}

function tintedShade(neutral, tint) {
  return mix(vec3(neutral), tint, lighting.shadowTint);
}

function diffuseShade(neutral, tint) {
  return tintedShade(neutral, tint).mul(lighting.shadowBrightness);
}

function coverageOffset() {
  return lighting.lightCoverage.sub(1).mul(0.25);
}

function lightBand(value, threshold, halfWidth) {
  const width = halfWidth.mul(lighting.shadowSoftness).max(0.001);
  return smoothstep(threshold.sub(width), threshold.add(width), value.add(coverageOffset()));
}

function shadowStrength() {
  return lighting.selfShadow.mul(float(2).sub(lighting.shadowBrightness)).clamp(0, 1);
}

function wrappedDiffuse(direction) {
  const wrap = lighting.diffuseWrap;
  // Shift before clamping so extra coverage does not lift the entire unlit side.
  const facing = normalView.dot(direction).add(wrap).div(wrap.add(1));
  const response = mix(
    facing.add(coverageOffset()).clamp(0, 1),
    lightBand(facing, float(0.48), float(0.3)),
    lighting.studioShading,
  );
  const shade = diffuseShade(0.08, vec3(0.06, 0.08, 0.13));
  return mix(shade, vec3(1), response);
}

function paintedGain(config, mask) {
  if (!config.palette) return mask[config.highlight_channel].mul(config.highlight_gain);
  // Green near 1/4 is the background. It modulates red toward yellow without lighting bare green.
  const [red, yellow, blue] = config.palette;
  const warm = mix(red, yellow, smoothstep(0.3, 0.65, mask.g)).mul(mask.r);
  return warm.max(mask.b.mul(blue));
}

function maskedBand(state, direction, wrapped) {
  const config = state.surface.masked_band;
  const mask = state.bindings.band_mask;
  const enabled = mask.enabledNode.and(state.bindings.diffuse.enabledNode);
  const channel = mask.textureNode[config.offset_channel];
  const offset = smoothstep(config.start, 1, channel).pow(config.power).mul(config.offset);
  const facing = normalView.dot(direction).mul(0.5).add(0.5).add(config.bias).add(offset);
  const width = fwidth(facing).mul(0.5).max(config.width);
  const lit = lightBand(facing, float(config.threshold), width).mul(step(float(config.cutoff), channel));
  const shade = diffuseShade(0.08, vec3(0.06, 0.08, 0.13));
  const response = mix(shade, vec3(1), lit);
  return enabled.select(mix(wrapped, response, config.blend), wrapped);
}

function characterLight({ lightNode, lightColor }) {
  // Leave the floor's shadow map and specular visibility alone.
  return lightNode.baseColorNode ? mix(lightNode.baseColorNode, lightColor, shadowStrength()) : lightColor;
}

// Verified hair retains the painted strand band even in ordinary lighting.
function hairDiffuse(state, direction, wrapped) {
  const { bindings, packed, profile } = state;
  const mask = bindings.light_map.enabledNode.select(packed.visibility, float(0.5));
  const boundary = normalView.dot(direction).mul(0.5).add(0.5).add(mask.sub(0.5).mul(0.5));
  const width = fwidth(boundary).mul(packed.hair).clamp(0.065, 0.2);
  const band = lightBand(boundary, float(profile.hair_shadow_threshold), width);
  const shade = diffuseShade(0.204, vec3(0.17, 0.204, 0.29));
  return mix(wrapped, mix(shade, vec3(1.42), band), packed.hair.mul(0.272));
}

// A single native row. The GPU converts the sRGB samples to linear light before interpolation.
function shadingRamp({ rgb, strength }) {
  const pixels = new Uint8Array(512 * 4);
  for (let i = 0; i < 512; i++) {
    const value = Number.parseInt(rgb.slice(6 * i, 6 * i + 6), 16);
    pixels.set([value >> 16, value >> 8, value, 255], 4 * i);
  }
  const map = new DataTexture(pixels, 512, 1, RGBAFormat, UnsignedByteType);
  map.colorSpace = SRGBColorSpace;
  map.minFilter = map.magFilter = LinearFilter;
  map.needsUpdate = true;
  return { map, strength, enabled: uniform(false) };
}

class CharacterLightingModel extends ThreePhysicalLightingModel {
  constructor(material, state) {
    super(...physicalLightingFlags(material));
    this.gameMaterialState = state;
  }

  indirect(builder) {
    const { irradiance, reflectedLight } = builder.context;
    // A broad softbox above the camera. Lift dim ambient channels before
    // Lambert and AO, keeping absent channels dark in single-color lighting.
    const facing = normalView.dot(vec3(-0.32, 0.48, 0.82));
    const base = tintedShade(0.94, vec3(0.85, 0.94, 1.18));
    const front = tintedShade(1.32, vec3(1.32, 1.32, 1.34));
    const camera = front
      .sub(base)
      .max(0)
      .mul(smoothstep(-0.6, 1, facing))
      .mul(lighting.cameraFill);
    let fill = base.mul(lighting.ambientFill).add(camera).mul(lookLighting.fill);
    const key = builder.context.characterKey;
    if (key) {
      // Keep the frontal softbox, but let forms turn away from it. Use the
      // smooth surface normal so texture detail doesn't break up the bands.
      const shade = smoothstep(-0.45, 0.65, orientedGeometryNormal.dot(key.direction)).oneMinus();
      // Retain some bounced light under the jaw without lifting front-lit highlights.
      const falloff = shade.mul(0.62).add(0.18);
      fill = fill.mul(lighting.studioShading.mul(key.power).mul(falloff).oneMinus());
    }
    const studioFill = fill.mul(smoothstep(0, 0.12, irradiance)).toVar();
    irradiance.addAssign(studioFill);
    // Reuse the key's filtered shadow at overlaps. Reduce the softbox and
    // ambient together, fading the effect out with the key or self-shadows.
    if (key) {
      const contact = key.blocked.mul(shadowStrength()).mul(lighting.studioShading).mul(0.12);
      irradiance.mulAssign(contact.oneMinus());
      studioFill.mulAssign(contact.oneMinus());
    }
    if (this.gameMaterialState.packedResponse && validRef(this.gameMaterialState.profile.metalness)) {
      // Reflect a broad upper-left card and a weaker room bounce. Feed the
      // physical BRDF so roughness, specular tint and occlusion still apply.
      const ray = TSL.positionViewDirection.negate().reflect(normalView);
      const alignment = ray.dot(vec3(-0.55, 0.45, 0.7));
      const card = smoothstep(0.15, 0.96, alignment).mul(0.8).add(0.21);
      const reflection = studioFill.mul(card).mul(metalness).mul(lighting.studioShading).mul(0.92);
      builder.context.radiance.addAssign(reflection);
    }
    // Scale the physical diffuse and specular environment terms separately.
    // Keep AO and the material's physical response inside the standard model.
    builder.context.iblIrradiance.mulAssign(lookLighting.diffuseIBL);
    builder.context.radiance.mulAssign(lookLighting.specularIBL);
    if (this.clearcoatRadiance) this.clearcoatRadiance.mulAssign(lookLighting.specularIBL);
    super.indirect(builder);

    // Balance linear RGB around neutral luminance. Leave highlights and emission intact.
    const warmth = mix(vec3(1), vec3(1.24, 0.97, 0.6), lighting.warmth);
    const { directDiffuse, indirectDiffuse } = reflectedLight;
    const diffuse = directDiffuse.add(indirectDiffuse).clamp(0, 1).toVar();
    // Lift midtones into the remaining headroom. Give weaker channels less
    // lift so muted colors gain chroma while equal channels stay equal.
    const brightest = diffuse.r.max(diffuse.g).max(diffuse.b);
    const lift = brightest.oneMinus().max(0).mul(0.42);
    const gain = lift.sub(brightest.sub(diffuse).mul(0.22)).mul(lighting.studioShading).mul(lookLighting.lift).add(1);
    const balance = warmth.mul(gain).toVar();
    directDiffuse.mulAssign(balance);
    indirectDiffuse.mulAssign(balance);

    // Roll off the combined highlight after all authored gates and sheen.
    const specular = reflectedLight.directSpecular;
    // Keep half the painted streak in shade and fade in the rest over a broad light transition.
    const { surface, bindings } = this.gameMaterialState;
    if (surface?.masked_band) {
      const config = surface.masked_band;
      const mask = bindings.band_mask;
      const enabled = mask.enabledNode.and(bindings.diffuse.enabledNode);
      const lit = key ? smoothstep(-0.35, 0.65, orientedGeometryNormal.dot(key.direction)).mul(key.visible) : float(0);
      const highlight = paintedGain(config, mask.textureNode).mul(mix(0.5, 1, lit));
      specular.addAssign(vec3(enabled.select(highlight, float(0))));
    }
    const peak = specular.r.max(specular.g).max(specular.b);
    specular.divAssign(peak.mul(1.6).mul(lighting.highlightCompression).add(1));
  }

  direct(lightData, builder) {
    const { lightDirection, lightColor, reflectedLight } = lightData;
    const state = this.gameMaterialState;
    const diffuseBefore = reflectedLight.directDiffuse.toVar('gameDirectDiffuseBefore');
    const specularBefore = state.surface?.matcap ? reflectedLight.directSpecular.toVar() : null;
    super.direct(lightData, builder);
    surfaceSpecular(state, reflectedLight, specularBefore);

    const { bindings, packed, specularAreaNode } = state;
    const isKey = lightData.lightNode.light === faceKeyLight;
    const wrapped = isKey
      ? wrappedDiffuse(lightDirection)
      : mix(
          wrappedDiffuse(lightDirection),
          smoothstep(-0.6, 0.9, orientedGeometryNormal.dot(lightDirection)),
          modernLook,
        );
    const hairFactor =
      packed && state.profile.hair_shadow_threshold != null ? hairDiffuse(state, lightDirection, wrapped) : wrapped;
    let factor = isKey ? hairFactor : mix(hairFactor, wrapped, modernLook);
    if (isKey && state.surface?.masked_band?.offset_channel) {
      factor = maskedBand(state, lightDirection, factor);
    }
    const falloff = isKey && state.portrait?.layer !== 'iris' ? faceFalloff : float(1);
    let direct =
      bindings.face_sdf && isKey
        ? faceIrradiance(state, lightData, factor, falloff)
        : characterLight(lightData).mul(factor);
    if (isKey) {
      if (state.ramp) {
        const { map, enabled, strength } = state.ramp;
        const facing = normalView.dot(lightDirection).mul(0.5).add(0.5).clamp(0, 1);
        const tint = texture(map, vec2(facing, 0.5)).rgb;
        direct = direct.mul(mix(vec3(1), tint, enabled.select(float(strength), float(0))));
      }
      // For verified kinds without native maps, soften facial terminators and
      // reflect the key in the eye using geometry alone.
      const studio = state.studioPortrait.mul(lighting.studioShading);
      const facing = orientedGeometryNormal.dot(lightDirection);
      const soft = smoothstep(-0.55, 0.85, facing).mul(0.75).add(0.25);
      const faceFallback = bindings.face_sdf
        ? bindings.face_sdf.enabledNode.and(bindings.diffuse.enabledNode).select(float(0), float(1))
        : float(1);
      const eyeFallback = state.iris ? irisEnabled(state).select(float(0), float(1)) : float(1);
      direct = mix(direct, characterLight(lightData).mul(soft), studio.x.mul(faceFallback).mul(0.45).mul(falloff));
      const alignment = normalView.dot(lightDirection.add(positionViewDirection).normalize()).clamp(0, 1);
      reflectedLight.directSpecular.addAssign(
        lightColor.mul(alignment.pow(96)).mul(studio.y).mul(eyeFallback).mul(0.35),
      );
      const source = lightData.lightNode.baseColorNode || lightColor;
      const power = source.dot(vec3(1 / 3)).clamp(0, 1);
      const blocked = source
        .sub(lightColor)
        .dot(vec3(1 / 3))
        .clamp(0, 1);
      builder.context.characterKey = {
        power,
        blocked,
        visible: lightColor.dot(vec3(1 / 3)).clamp(0, 1),
        direction: lightDirection,
      };
      direct = direct.mul(lighting.studioShading.mul(0.2).mul(lookLighting.lift).add(1));
    }
    let diffuse = direct.mul(BRDF_Lambert({ diffuseColor: diffuseContribution }));
    if (isKey && state.surface?.highlights) {
      if (state.surface.highlights.kind === 'regions') diffuse = regionDiffuse(state, diffuse, lightDirection);
      if (state.surface.highlights.kind === 'strand') diffuse = strandDiffuse(state, diffuse, lightDirection);
      reflectedLight.directSpecular.addAssign(highlightResponse(state, lightDirection, lightColor));
    }
    if (isKey && state.surface?.packed) diffuse = packedReflection(state, diffuse, direct, lightDirection);
    if (isKey && state.surface?.hair) diffuse = hairResponse(state, diffuse, lightDirection);
    reflectedLight.directDiffuse.assign(diffuseBefore.add(diffuse));

    if (packed) {
      // A broad sheen follows the strand normals. B controls the width of
      // the brighter lobe, while G suppresses it in authored shadow.
      const half = lightDirection.add(positionViewDirection).normalize();
      const alignment = normalView.dot(half).clamp(0, 1);
      const spread = alignment.pow(mix(float(14), float(6), specularAreaNode));
      const visibility = smoothstep(0.08, 0.5, packed.visibility);
      const sheen = spread.mul(visibility).mul(packed.hair).mul(lighting.studioShading.mul(0.12).add(0.17));
      reflectedLight.directSpecular.addAssign(
        lightColor
          .mul(diffuseColor.rgb)
          .mul(sheen)
          .mul(isKey ? 1 : modernLook.oneMinus()),
      );
    }
  }
}

/** Map HoyoToon's packed body-metal route (A) to the physical-specular fallback weight. */
/** Evaluate the authored route curve for CPU-side checks. */
export function packedMetalRouteValue(value) {
  const raw = Math.min(Math.max(Number(value), 0), 1);
  const shaped = raw > 0.00000003 ? Math.pow(raw, 0.1) : 0;
  return Math.min(Math.max(((1 - shaped) * 19.899 + 0.1) * -999 + 1000, 0), 1);
}

export function packedMetalRouteNode(a) {
  const raw = a.clamp(0, 1);
  const shaped = raw.greaterThan(0.00000003).select(raw.pow(float(0.1)), float(0));
  return float(1).sub(shaped).mul(19.899).add(0.1).mul(-999).add(1000).clamp(0, 1);
}

class PackedBodyLightingModel extends CharacterLightingModel {
  direct(lightData, builder) {
    const { reflectedLight } = lightData;
    const specularBefore = reflectedLight.directSpecular.toVar('classifiedBodyDirectSpecularBefore');
    super.direct(lightData, builder);

    const {
      bindings,
      bodySpecularPowerNode,
      bodyToonSpecularCutoffNode,
      bodySpecularMaskCutoffNode,
      toonSpecularMaskNode,
      metalRouteNode,
    } = this.gameMaterialState;
    const physicalSpecular = reflectedLight.directSpecular.sub(specularBefore);
    const halfDirection = lightData.lightDirection.add(positionViewDirection).normalize();
    const ndoth = normalView.dot(halfDirection).clamp(0, 1);
    const specTerm = ndoth.max(0.001).pow(bodySpecularPowerNode);
    const shapeGate = step(bodyToonSpecularCutoffNode, specTerm);
    const packedB = toonSpecularMaskNode;
    const packedA = metalRouteNode;
    const maskGate = step(bodySpecularMaskCutoffNode, packedB);
    const exponent = mix(float(0.5), float(2.0), packedB);
    const responseColor = diffuseColor.rgb.clamp(0.001, 1).pow(exponent);
    const toonSpecular = physicalSpecular.mul(responseColor).mul(shapeGate).mul(float(1).sub(packedA).clamp(0, 1));
    // A low B value means that this packed texture has no authored toon
    // highlight at the pixel. It must not erase the ordinary physical key
    // light: some RabbitFX body textures keep B at zero across nearly the
    // whole mesh. In that case the packed path should match diffuse-only mode
    // for direct specular. When B is authored, it still selects the toon
    // response above.
    const authoredSpecular = mix(physicalSpecular, toonSpecular, maskGate);
    const replacement = mix(authoredSpecular, physicalSpecular, packedMetalRouteNode(packedA));
    // The packed source is optional.  A missing/failed Normalmap must retain
    // the exact PR18 physical direct-specular contribution.
    const normalDataBinding = bindings.normal_data;
    const bodySpecular = normalDataBinding.enabledNode.select(replacement, physicalSpecular);
    reflectedLight.directSpecular.assign(specularBefore.add(bodySpecular));
  }
}

function createGameLightingModel(material, state, { allowPackedSpecializations = true } = {}) {
  if (allowPackedSpecializations && state.profile.direct_specular_model === 'packed_body_specular') {
    return new PackedBodyLightingModel(material, state);
  }
  return new CharacterLightingModel(material, state);
}

class GamePhysicalNodeMaterial extends MeshPhysicalNodeMaterial {
  setupSpecular() {
    const response = this.userData.gameMaterial?.specularResponseNode ?? float(1);
    const specularIntensity = materialSpecularIntensity.mul(response);
    const iorNode = this.iorNode ? float(this.iorNode) : materialIOR;

    ior.assign(iorNode);
    specularColor.assign(
      min(pow2(ior.sub(1).div(ior.add(1))).mul(materialSpecularColor), vec3(1)).mul(specularIntensity),
    );
    specularColorBlended.assign(mix(specularColor, diffuseColor.rgb, metalness));
    specularF90.assign(mix(specularIntensity, 1, metalness));
  }

  setupLightingModel() {
    return createGameLightingModel(this, this.userData.gameMaterial);
  }

  setupOutput(builder, outputNode) {
    const result = super.setupOutput(builder, outputNode);
    return applyViewerOutput(this.userData.gameMaterial, result);
  }
}

class GameStandardNodeMaterial extends MeshStandardNodeMaterial {
  setupLightingModel() {
    return createGameLightingModel(this, this.userData.gameMaterial, {
      allowPackedSpecializations: false,
    });
  }

  setupOutput(builder, outputNode) {
    const result = super.setupOutput(builder, outputNode);
    return applyViewerOutput(this.userData.gameMaterial, result);
  }
}

/** The faces a material draws: the one side proved to show the game's surface, else both. */
function visibleSide(value) {
  if (value === 'front') return FrontSide;
  if (value === 'back') return BackSide;
  return DoubleSide;
}

/** Create the stock or physical material appropriate for one profile. */
export function createGameMaterial(profile, fallbackColor, options = {}) {
  const inputs = graphInputs(options);
  const { hasUv, blend } = inputs;
  const packedResponse = hasPackedResponse(profile) && hasUv;
  const plan = blendPlan(blend);
  const materialOptions = {
    side: visibleSide(blend.side),
    roughness: 1.0,
    metalness: 0.0,
    color: fallbackColor,
    // See blendPlan: a blended part sorts with the transparent pass, and a split one discards what its layers draw.
    ...(plan.blended ? { transparent: true, depthWrite: plan.depthWrite } : {}),
    ...(plan.alphaTest > 0 ? { alphaTest: plan.alphaTest } : {}),
  };
  const material = packedResponse
    ? new GamePhysicalNodeMaterial({
        ...materialOptions,
        specularIntensity: 1.0,
      })
    : new GameStandardNodeMaterial(materialOptions);
  configureGameMaterial(material, profile, { ...inputs, packedResponse, fallbackColor });
  material.userData.gameMaterialSource = { profile: profile || null, fallbackColor, ...inputs };
  return material;
}

/** A new material with the same construction, viewer state and texture bindings. */
export function cloneGameMaterial(material) {
  const source = material?.userData?.gameMaterialSource;
  const state = material?.userData?.gameMaterial;
  if (!source || !state) return null;
  const clone = createGameMaterial(source.profile, source.fallbackColor, {
    hasUv: source.hasUv,
    blend: source.blend,
    faceSdf: source.faceSdf,
    portrait: source.portrait,
    surface: source.surface,
    iris: source.iris,
    ramp: source.ramp,
  });
  restoreGameMaterialViewerState(clone, captureGameMaterialViewerState(material));
  copyGameMaterialTextures(material, clone);
  copyGameMaterialRenderModes(material, clone);
  return clone;
}

/** Give `target` the viewer-wide render modes `source` shows (wireframe, shading, rim, debug view). */
export function copyGameMaterialRenderModes(source, target) {
  const from = source?.userData?.gameMaterial;
  const to = target?.userData?.gameMaterial;
  if (!from || !to) return;
  if (target.flatShading !== source.flatShading) target.needsUpdate = true;
  for (const field of ['wireframe', 'flatShading', 'roughness']) target[field] = source[field];
  to.rimEnabledNode.value = from.rimEnabledNode.value;
  to.debugModeNode.value = from.debugModeNode.value;
}

/** Bind `target` to the textures `source` shows (same roles; placeholders stay each material's own). */
export function copyGameMaterialTextures(source, target) {
  const from = source?.userData?.gameMaterial;
  const to = target?.userData?.gameMaterial;
  if (!from || !to) return;
  for (const [role, binding] of Object.entries(from.bindings)) {
    const next = to.bindings[role];
    if (!next) continue;
    next.textureNode.value =
      binding.textureNode.value === binding.placeholder ? next.placeholder : binding.textureNode.value;
    next.enabledNode.value = binding.enabledNode.value;
  }
  if (to.portrait && from.portrait) updatePortrait(target, to, { portraitEnabled: from.portraitEnabled.value });
  if (to.ramp && from.ramp) to.ramp.enabled.value = from.ramp.enabled.value;
  to.normalScaleNode.value.copy(from.normalScaleNode.value);
  to.studioPortrait.value.copy(from.studioPortrait.value);
  to.studioRoughness.value = from.studioRoughness.value;
  if (to.packed && from.packed) to.packed.flags.value.copy(from.packed.flags.value);
}

/** Attach stable profile-specific TSL nodes to a material. */
export function configureGameMaterial(material, profile, options = {}) {
  const hasUv = options.hasUv !== false;
  const packedResponse = Boolean((options.packedResponse ?? hasPackedResponse(profile)) && hasUv);
  const resolvedProfile = profile || { id: 'none' };
  const normalSource =
    profileNormalXY(resolvedProfile) && resolvedProfile.normal_source === 'normal_data' ? 'normal_data' : 'normal_map';
  const hasMaterialId =
    hasUv && validRef(resolvedProfile.material_id) && resolvedProfile.material_id_decoder === 'five_region_scalar';
  const hasSpecularArea = hasUv && validRef(resolvedProfile.specular_area);
  const hasShadowMask = hasUv && validRef(resolvedProfile.shadow_mask);
  const hasNormalDataB = hasUv && validRef(resolvedProfile.normal_data_b);
  const hasNormalDataA = hasUv && validRef(resolvedProfile.normal_data_a);
  const supportedDebugModes = [
    hasMaterialId ? 'material-id' : null,
    hasSpecularArea ? 'specular-area' : null,
    hasShadowMask ? 'shadow-mask' : null,
    hasNormalDataB ? 'normal-data-b' : null,
    hasNormalDataA ? 'normal-data-a' : null,
  ].filter(Boolean);
  const state = {
    profile: resolvedProfile,
    normalSource,
    normalPacking: profileNormalXY(resolvedProfile) ? 'rg' : 'rgb',
    packedResponse,
    hasUv,
    blend: normalizeBlend(options.blend, hasUv),
    bindings: createBindings(hasUv),
    normalScaleNode: uniform(new Vector2(1, -1)),
    studioPortrait: uniform(new Vector3()),
    studioRoughness: uniform(studioRoughness({})),
    bodySpecularPowerNode: uniform(numericOr(profile?.body_specular_power, 1.0)),
    bodyToonSpecularCutoffNode: uniform(numericOr(profile?.body_toon_specular_cutoff, 0.1)),
    bodySpecularMaskCutoffNode: uniform(numericOr(profile?.body_specular_mask_cutoff, 0.5)),
    materialIdNode: float(0),
    specularAreaNode: float(1),
    shadowMaskNode: float(0),
    normalDataBNode: float(0),
    normalDataANode: float(0),
    debugModeNode: uniform(0),
    rimEnabledNode: uniform(true),
    rimStrengthNode: uniform(0.075),
    rimPowerNode: uniform(4.0),
    colorAdjustmentEnabledNode: uniform(false),
    colorHueNode: uniform(0),
    colorSaturationNode: uniform(1),
    colorBrightnessNode: uniform(1),
    colorContrastNode: uniform(1),
    colorRedNode: uniform(1),
    colorGreenNode: uniform(1),
    colorBlueNode: uniform(1),
    // Picker values are raw editor-sRGB components. Do not use THREE.Color,
    // whose hex/CSS setters convert into the linear working color space.
    colorTintNode: uniform(new Vector3(1, 1, 1)),
    colorTintEnabledNode: uniform(false),
    hasMaterialId,
    hasSpecularArea,
    hasShadowMask,
    hasNormalDataB,
    hasNormalDataA,
    supportedDebugModes,
  };
  // Channel nodes need the final binding table, but the node objects remain
  // stable for the lifetime of the material. Conservative no-UV materials
  // deliberately keep these as scalar fallbacks, so no packed texture node
  // can become reachable in that path.
  if (hasUv && supportsCharacterPacked(resolvedProfile)) {
    const flags = uniform(new Vector2());
    const light = state.bindings.light_map.enabledNode;
    const hair = light.select(flags.x, float(0));
    state.packed = {
      flags,
      hair,
      visibility: strandVisibility(state.bindings.light_map, hair),
      normalId: state.bindings.normal_map.enabledNode.and(flags.y.greaterThan(0)),
    };
  }
  state.materialIdNode = hasMaterialId ? createMaterialIdNode(resolvedProfile, state.bindings, state.packed) : float(0);
  state.specularAreaNode = hasSpecularArea ? createSpecularAreaNode(resolvedProfile, state.bindings) : float(1);
  state.shadowMaskNode = hasShadowMask ? createRawChannelNode(resolvedProfile.shadow_mask, state.bindings) : float(0);
  state.normalDataBNode = hasNormalDataB
    ? createRawChannelNode(resolvedProfile.normal_data_b, state.bindings)
    : float(0);
  state.normalDataANode = hasNormalDataA
    ? createRawChannelNode(resolvedProfile.normal_data_a, state.bindings)
    : float(0);
  state.toonSpecularMaskNode = validRef(resolvedProfile.toon_specular_mask)
    ? createRawChannelNode(resolvedProfile.toon_specular_mask, state.bindings)
    : float(0);
  state.metalRouteNode = validRef(resolvedProfile.metal_route)
    ? createRawChannelNode(resolvedProfile.metal_route, state.bindings)
    : float(0);
  state.emissionNode = createEmissionNode(resolvedProfile, state.bindings, hasUv);
  state.sources = state.bindings;
  state.nodes = {
    diffuse: state.bindings.diffuse,
    normal: state.bindings[normalSource],
    normalData: state.bindings.normal_data,
    lightMap: state.bindings.light_map,
    materialMap: state.bindings.material_map,
    emissionMap: state.bindings.emission_map,
    opacityMap: state.bindings.opacity_map,
  };
  if (options.ramp) state.ramp = shadingRamp(options.ramp);
  if (options.iris) bindIris(state, options.iris, createBinding);
  if (options.portrait) {
    // WebGPU tracks blend state directly. Keep shader premultiplication fixed
    // for both normal and multiply blending so map switches reuse the graph.
    material.premultipliedAlpha = options.portrait.layer === 'lash';
    bindPortrait(state, options.portrait, createBinding);
  }
  if (options.surface) bindSurface(state, options.surface, createBinding);
  if (options.faceSdf || options.portrait) {
    const direction = uniform(new Vector3()).onObjectUpdate(({ object }) => {
      if (faceKeyLight) faceKey.subVectors(faceKeyLight.position, faceKeyLight.target.position).normalize();
      const local = headLightDirection(object, faceKey);
      const axis = options.portrait?.forward;
      if (axis?.endsWith('y')) local.set(-local.x, local.z, local.y);
      if (axis?.startsWith('-')) local.set(-local.x, local.y, -local.z);
      return local;
    });
    const side = options.portrait?.mirror === 'left' ? direction.x.negate() : direction.x;
    const faceUv = uv(options.portrait?.faceColorUv ?? 0);
    const lookup = vec2(mix(faceUv.x, faceUv.x.oneMinus(), step(0, side)), faceUv.y);
    if (options.faceSdf) state.bindings.face_sdf = createBinding('face_sdf', lookup);
    state.faceLight = direction;
  }
  material.userData.gameMaterial = state;
  setStableMaterialNodes(material, state, options.fallbackColor ?? material.color);
  // Keep the user's Glossy setting when it is already smoother.
  // The third studio component includes faces with a dedicated shadow map.
  const baseRoughness = mix(
    state.studioRoughness,
    float(studioRoughness({})),
    state.studioPortrait.z.mul(faceFalloff.oneMinus()),
  );
  const surface = material.metalnessNode ? mix(baseRoughness, float(0.26), material.metalnessNode) : baseRoughness;
  const roughness = TSL.materialRoughness;
  const fallback = mix(roughness, min(roughness, surface), lighting.studioShading);
  const mask = resolvedProfile.roughness;
  material.roughnessNode =
    packedResponse && validRef(mask)
      ? state.bindings[mask.source].enabledNode.select(
          min(roughness, channelNode(mask, state.bindings).max(0.007)),
          fallback,
        )
      : fallback;
  return material;
}

function updateBinding(binding, value, enabled = !!value) {
  const next = value || binding.placeholder;
  const isEnabled = enabled && !!value;
  const changed = binding.textureNode.value !== next || binding.enabledNode.value !== isEnabled;
  binding.textureNode.value = next;
  binding.enabledNode.value = isEnabled;
  return changed;
}

/** Update texture bindings without invalidating or rebuilding the material. */
export function updateGameMaterialTextures(mesh, maps = {}, options = {}) {
  const state = mesh.material?.userData?.gameMaterial;
  if (!state) return false;
  prepareFaceCoordinates(mesh);
  const roughness = studioRoughness(mesh.userData);
  let changed = state.studioRoughness.value !== roughness;
  if (state.portrait) changed = updatePortrait(mesh.material, state, maps) || changed;
  state.studioRoughness.value = roughness;
  const data = mesh.userData;
  const kind = data.materialKindOverride || (data.materialKindReliable && data.materialKind);
  const weights = state.studioPortrait.value;
  const face = kind === 'face' ? 1 : 0;
  const eye = kind === 'eye' && !state.portrait ? 1 : 0;
  const faceSurface = kind === 'face' ? 1 : 0;
  changed ||= weights.x !== face || weights.y !== eye || weights.z !== faceSurface;
  weights.set(face, eye, faceSurface);
  for (const [role, binding] of Object.entries(state.bindings)) {
    if (!Object.hasOwn(maps, role)) continue;
    const value = maps[role];
    const pending = options.pending?.[role] === true;
    changed = updateBinding(binding, value, !pending) || changed;
  }
  if (state.ramp && Object.hasOwn(maps, 'rampEnabled')) {
    const enabled = maps.rampEnabled && state.bindings.diffuse.enabledNode.value;
    changed ||= enabled !== state.ramp.enabled.value;
    state.ramp.enabled.value = enabled;
  }
  if (state.packed && Object.hasOwn(maps, 'packed')) {
    const flags = state.packed.flags.value;
    const hair = maps.packed?.hair ? 1 : 0;
    const id = maps.packed?.normalKey ? 1 : 0;
    if (flags.x !== hair || flags.y !== id) {
      flags.set(hair, id);
      changed = true;
    }
  }
  if (Object.hasOwn(maps, 'normal_map_y_sign')) {
    const scale = maps.normal_map_strength ?? 1;
    const y = scale * (Number.isFinite(maps.normal_map_y_sign) ? maps.normal_map_y_sign : -1);
    const current = state.normalScaleNode.value;
    changed ||= current.x !== scale || current.y !== y;
    current.set(scale, y);
  }
  return changed;
}

export function usesPackedNormal(material) {
  return material?.userData?.gameMaterial?.normalSource === 'normal_data';
}

export function isGameMaterialTextureBound(material, role) {
  return material?.userData?.gameMaterial?.bindings?.[role]?.enabledNode?.value === true;
}

export function getGameMaterialTexture(material, role) {
  const binding = material?.userData?.gameMaterial?.bindings?.[role];
  return binding?.enabledNode?.value ? binding.textureNode.value : null;
}

/** Whether a masked part samples its see-through mask from its own light map. */
export function usesLightMapMask(material) {
  const mask = material?.userData?.gameMaterial?.blend?.seeThrough;
  return Boolean(mask) && mask.source !== 'diffuse_alpha';
}

/** Whether the part takes per-pixel opacity from an effects mask (``opacity_map``) the mod binds. */
export function usesOpacityMask(material) {
  return material?.userData?.gameMaterial?.blend?.effectsMask === true;
}

/** Return the packed roles sampled by this material's current node graph. */
export function getGameMaterialSources(material) {
  const state = material?.userData?.gameMaterial;
  if (!state || !state.hasUv) return new Set();
  const sources = new Set(profileRenderSources(state.profile));
  if (state.surface?.packed) sources.add('light_map');
  if (state.surface?.packed?.kind === 'region_caps') sources.add('material_map');
  for (const source of profileNormalSources(state.profile)) {
    sources.add(source);
  }
  if (state.profile?.emission_source) {
    sources.add('emission_map');
  }
  const debugSource = profileDebugSource(state.profile, getMaterialDebugMode(material));
  if (debugSource) sources.add(debugSource);
  return sources;
}

/** Release adapter-side references before the owning material is disposed. */
export function disposeGameMaterial(material) {
  const state = material?.userData?.gameMaterial;
  if (!state) return;
  for (const binding of Object.values(state.bindings)) {
    binding.textureNode.value = binding.placeholder;
    binding.enabledNode.value = false;
  }
  state.ramp?.map.dispose();
  delete material.userData.gameMaterial;
  delete material.userData.gameMaterialSource;
}

/** Change developer visualization through stable uniforms only. */
export function setMaterialDebugMode(materials, mode) {
  const normalized = normalizeDebugMode(mode);
  const value = DEBUG_MODE_VALUES[normalized];
  for (const item of materials || []) {
    const material = item?.isMaterial ? item : item?.material;
    const state = material?.userData?.gameMaterial;
    if (state?.debugModeNode) state.debugModeNode.value = value;
  }
  return normalized;
}

export function getMaterialDebugMode(material) {
  const value = material?.userData?.gameMaterial?.debugModeNode?.value;
  return Object.entries(DEBUG_MODE_VALUES).find(([, id]) => id === value)?.[0] || 'off';
}

function getGameMaterialColorAdjustment(material) {
  const state = material?.userData?.gameMaterial;
  if (!state) return { ...DEFAULT_COLOR_ADJUSTMENT };
  const tintEnabled = state.colorTintEnabledNode?.value === true;
  return normalizeColorAdjustment({
    hue: state.colorHueNode?.value,
    saturation: state.colorSaturationNode?.value,
    brightness: state.colorBrightnessNode?.value,
    contrast: state.colorContrastNode?.value,
    red: state.colorRedNode?.value,
    green: state.colorGreenNode?.value,
    blue: state.colorBlueNode?.value,
    tint: tintEnabled ? tintHexFromRgb(state.colorTintNode?.value) : null,
  });
}

export function setGameMaterialColorAdjustment(material, adjustment = {}, { enabled = false } = {}) {
  const state = material?.userData?.gameMaterial;
  if (!state?.colorAdjustmentEnabledNode) return false;
  const value = normalizeColorAdjustment(adjustment);
  let changed = false;
  const scalarNodes = [
    ['colorHueNode', value.hue],
    ['colorSaturationNode', value.saturation],
    ['colorBrightnessNode', value.brightness],
    ['colorContrastNode', value.contrast],
    ['colorRedNode', value.red],
    ['colorGreenNode', value.green],
    ['colorBlueNode', value.blue],
  ];
  scalarNodes.forEach(([name, next]) => {
    const node = state[name];
    changed = !Object.is(node.value, next) || changed;
    node.value = next;
  });
  const tintNode = state.colorTintNode;
  const currentTint = state.colorTintEnabledNode.value ? tintHexFromRgb(tintNode.value) : null;
  const tintRgb = tintRgbFromHex(value.tint);
  changed = currentTint !== value.tint || changed;
  if (tintNode.value?.set) tintNode.value.set(...tintRgb);
  else tintNode.value = new Vector3(...tintRgb);
  const tintEnabled = value.tint !== null;
  changed = !Object.is(state.colorTintEnabledNode.value, tintEnabled) || changed;
  state.colorTintEnabledNode.value = tintEnabled;
  const nextEnabled = enabled === true;
  changed = !Object.is(state.colorAdjustmentEnabledNode.value, nextEnabled) || changed;
  state.colorAdjustmentEnabledNode.value = nextEnabled;
  return changed;
}

/** Capture viewer state that is owned by an individual material instance. */
export function captureGameMaterialViewerState(material) {
  const state = material?.userData?.gameMaterial;
  return {
    debugMode: getMaterialDebugMode(material),
    colorAdjustment: getGameMaterialColorAdjustment(material),
    colorAdjustmentEnabled: state?.colorAdjustmentEnabledNode?.value === true,
  };
}

/** Restore per-material viewer state onto a newly-created material graph. */
export function restoreGameMaterialViewerState(material, viewerState = {}) {
  setMaterialDebugMode([material], viewerState.debugMode || 'off');
  setGameMaterialColorAdjustment(material, viewerState.colorAdjustment || DEFAULT_COLOR_ADJUSTMENT, {
    enabled: viewerState.colorAdjustmentEnabled === true,
  });
}

/** Toggle viewer rim lighting without rebuilding the material node graph. */
export function setGameMaterialRimEnabled(material, enabled) {
  const node = material?.userData?.gameMaterial?.rimEnabledNode;
  if (!node) return false;
  node.value = enabled === true;
  return true;
}
