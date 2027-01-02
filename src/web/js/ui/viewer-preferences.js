// Persist viewer controls without serializing model or camera orientation.

import { lightingControls, setCharacterLighting } from '../mesh/character-lighting.js';
import { requestRender } from '../scene/render-scheduler.js';
import { activeMeshes, toggleSmoothShading, toggleWireframe } from '../mesh/visibility.js';
import {
  getBloomEnabled,
  setAmbientMotion,
  setBloomEnabled,
  setCharacterLightingLook,
  setEnvironmentLight,
  setKeyLightIntensity,
  toggleGrid,
  toggleTrackballGizmo,
} from '../scene/scene.js';
import { setGlossyLevel, setTextureDisplayMode } from '../scene/render-modes.js';
import { setOutlinesEnabled } from '../scene/outline-renderer.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';
import { createPreferencePersistence } from './preference-persistence.js';
import { setPanelAutoHide } from './dock-autohide.js';
import { setDockWidth } from './dock-layout.js';

const $ = (id) => document.getElementById(id);

export function initViewerPreferences({ applyEnvironmentPreset, syncToolControls, syncBloomControl }) {
  const applyOutlines = (value) => {
    const enabled = setOutlinesEnabled(value);
    const button = $('outline-btn');
    button.classList.toggle('active', enabled);
    button.setAttribute('aria-pressed', String(enabled));
    const label = t('render.outlines', { state: enabled ? t('common.on') : t('common.off') });
    button.dataset.tip = label;
    button.setAttribute('aria-label', label);
    return enabled;
  };
  const booleanTools = {
    wireframe: ['wire-btn', toggleWireframe],
    outlines: ['outline-btn', () => applyOutlines()],
    bloom: [
      'bloom-btn',
      () => {
        setBloomEnabled(!getBloomEnabled());
        syncBloomControl();
      },
    ],
    grid: ['grid-btn', toggleGrid],
    smoothShading: ['shading-btn', toggleSmoothShading],
    navigationGizmo: ['trackball-btn', toggleTrackballGizmo],
  };
  const readBoolean = (name) =>
    name === 'bloom' ? getBloomEnabled() : $(booleanTools[name][0]).getAttribute('aria-pressed') === 'true';
  const ambientMotion = $('settings-ambient-motion');
  const persistence = createPreferencePersistence({
    getMethod: 'get_viewer_preferences',
    setMethod: 'set_viewer_preferences',
    apply(name, value) {
      if (Object.hasOwn(booleanTools, name)) {
        if (typeof value === 'boolean' && readBoolean(name) !== value) booleanTools[name][1]();
      } else if (name === 'environment') {
        applyEnvironmentPreset(value);
      } else if (name === 'textureMode') {
        setTextureDisplayMode(value, activeMeshes);
      } else if (name === 'characterLook') {
        setCharacterLightingLook(value);
        syncToolControls();
      } else if (Object.hasOwn(lightingControls, name)) {
        setCharacterLighting(name, value);
        requestRender();
        syncToolControls();
      } else if (name === 'keyLightIntensity') {
        setKeyLightIntensity(value);
        syncToolControls();
      } else if (name === 'environmentLight') {
        if (typeof value !== 'boolean') return;
        setEnvironmentLight(value);
        syncToolControls();
      } else if (name === 'glossy') {
        setGlossyLevel(value, activeMeshes);
        syncToolControls();
      } else if (name === 'panelAutoHide') {
        setPanelAutoHide(value);
      } else if (name === 'ambientMotion') {
        if (typeof value !== 'boolean') return;
        ambientMotion.checked = value;
        setAmbientMotion(value);
      } else if (name === 'leftDockWidth') {
        setDockWidth('left', value);
      } else if (name === 'rightDockWidth') {
        setDockWidth('right', value);
      }
    },
  });
  for (const [name, [id, toggle]] of Object.entries(booleanTools)) {
    $(id).addEventListener('click', () => {
      toggle();
      persistence.change(name, readBoolean(name));
    });
  }
  ambientMotion.addEventListener('change', () => {
    setAmbientMotion(ambientMotion.checked);
    persistence.change('ambientMotion', ambientMotion.checked);
  });
  window.addEventListener(LANGUAGE_CHANGED, () => {
    const button = $('grid-btn');
    const label = t('render.grid', {
      state: readBoolean('grid') ? t('common.on') : t('common.off'),
    });
    button.dataset.tip = label;
    button.setAttribute('aria-label', label);
  });
  return { ...persistence, applyOutlines };
}
