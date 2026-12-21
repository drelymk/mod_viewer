// The mod's skin decode is the longest request before an auto-loaded clip can play,
// and it depends only on the mod the bridge just loaded. Start it while the model's
// shaders build (the bridge is otherwise idle then) and let the weight session take
// that response instead of asking again.

import { getAutoLoadSections } from '../ui/settings.js';

let pending = null;

/** Request `path`'s skinning preview now when Weight/Rig sections load automatically. */
export function prefetchModelSkinning(path) {
  clearModelSkinningPrefetch();
  const entry = { path, cancelled: false, response: null };
  pending = entry;
  entry.response = getAutoLoadSections().then((auto) => {
    if (entry.cancelled || !Object.values(auto || {}).some(Boolean)) return null;
    return window.pywebview.api.get_model_skinning_preview(path);
  });
  // Unclaimed prefetches are dropped; their failure is the consumer's to report.
  entry.response.catch(() => {});
}

/** Forget any prefetched response; a new load or reload owns the bridge model. */
export function clearModelSkinningPrefetch() {
  if (pending) pending.cancelled = true;
  pending = null;
}

/**
 * The prefetched response for `path` (once), else a new request. A prefetch that was
 * skipped or failed is asked for again.
 */
export function takeModelSkinningPreview(api, path) {
  const entry = pending?.path === path ? pending : null;
  if (entry) pending = null;
  const request = () => api.get_model_skinning_preview(path);
  if (!entry) return request();
  return entry.response.then((preview) => preview ?? request(), request);
}
