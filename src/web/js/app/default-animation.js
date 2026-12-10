// Per-game default animation names saved in Settings, and the lookup that picks one by name.
import { viewerState } from './state.js';
import { gameProfile } from './game-profiles.js';

let defaults = {};

export function setDefaultAnimations(value) {
  defaults = { ...value };
}
export function getDefaultAnimation(kind) {
  return defaults[kind] || '';
}
// Game kind (the Asset type, e.g. GIMI) of the loaded model: the Asset's type, else the
// game profile's Asset type for the payload's game id.
export function gameKindFromPayload(metadata) {
  return metadata?.asset?.type || gameProfile(metadata?.game?.id)?.assetType || null;
}
// The default is a ;-separated name list, highest priority first. Returns the clip or sequence
// for the first name that matches (own clips, then sequences, then shared), else null.
export function findDefaultAnimationId(state, kind = viewerState.gameKind) {
  for (const entry of (defaults[kind] || '').toLowerCase().split(';')) {
    const wanted = entry.trim();
    if (!wanted) continue;
    // A shared clip is listed under its library folder (``<library> / <clip>``): its own label matches too.
    const named = (item) =>
      item.name.trim().toLowerCase() === wanted || (item.shared && item.clip?.trim().toLowerCase() === wanted);
    const found =
      state.clips.find((clip) => !clip.shared && named(clip)) ??
      state.sequences.find(named) ??
      state.clips.find((clip) => clip.shared && named(clip));
    if (found) return found.id;
  }
  return null;
}
