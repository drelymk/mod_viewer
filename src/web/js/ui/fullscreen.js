// Fullscreen mode: the native window fills the screen and, through the `app-fullscreen` class on
// the root element, the header and footer auto-hide like the docks (ui/dock-autohide.js) and the
// dock handles disappear. Transient UI state: never persisted, never part of mod state.

import { bridgeReady } from '../app/bridge.js';
import { applyTranslations } from '../i18n/index.js';

export const FULLSCREEN_CHANGED = 'mod-viewer-fullscreen-change';

const ROOT_CLASS = 'app-fullscreen';

export const isFullscreen = () => document.documentElement.classList.contains(ROOT_CLASS);

export function initFullscreen() {
  const button = document.getElementById('fullscreen-btn');
  if (!button) return;
  let busy = false;

  const apply = (enabled) => {
    if (enabled === isFullscreen()) return;
    document.documentElement.classList.toggle(ROOT_CLASS, enabled);
    button.setAttribute('aria-pressed', String(enabled));
    const key = enabled ? 'toolbar.exitFullscreen' : 'toolbar.fullscreen';
    button.dataset.i18nTitle = key;
    button.dataset.i18nAriaLabel = key;
    applyTranslations(button);
    button.querySelector('use')?.setAttribute('href', enabled ? '#icon-fullscreen-exit' : '#icon-expand');
    window.dispatchEvent(new Event(FULLSCREEN_CHANGED));
  };

  const toggle = async () => {
    if (busy) return;
    busy = true;
    try {
      const api = await bridgeReady();
      const result = await api.set_fullscreen(!isFullscreen());
      // The native window reports what it ended up as; a refused toggle leaves the UI unchanged.
      if (typeof result?.value === 'boolean') apply(result.value);
    } catch (error) {
      console.error('Fullscreen toggle failed', error);
    } finally {
      busy = false;
    }
  };

  button.addEventListener('click', () => void toggle());
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'F11' || event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return;
    event.preventDefault();
    if (!event.repeat) void toggle();
  });
}
