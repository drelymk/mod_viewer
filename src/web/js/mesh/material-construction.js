// The graph inputs used by both initial construction and semantic replacement.
import { techniqueDescriptors } from './material-eligibility.js';
import { signature } from './material-profiles.js';
import { normalizeBlend } from './blend-state.js';

export function materialConstruction(profile, proof, options) {
  return { ...options, portrait: proof?.portrait, surface: proof?.surface, ...techniqueDescriptors(proof, profile) };
}

export function graphInputs(options) {
  const hasUv = options.hasUv !== false;
  return {
    hasUv,
    blend: normalizeBlend(options.blend, hasUv),
    ramp: hasUv ? options.ramp || null : null,
    portrait: hasUv && options.portrait?.layer !== 'skin' ? options.portrait || null : null,
    surface: hasUv ? options.surface || null : null,
    iris: hasUv ? options.iris || null : null,
    faceSdf: hasUv && options.faceSdf === true,
  };
}

export function matchesMaterialConstruction(material, profile, options) {
  const source = material?.userData?.gameMaterialSource;
  if (!source || source.profile !== (profile || null)) return false;
  const inputs = graphInputs(options);
  const retained = Object.fromEntries(Object.keys(inputs).map((key) => [key, source[key]]));
  return signature(retained) === signature(inputs);
}
