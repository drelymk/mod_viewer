// Toolbar controls that only coordinate DOM state and viewer-wide controls.

import { activeMeshes } from '../mesh/visibility.js';
import { ENVIRONMENT_PRESETS } from '../scene/environment.js';
import {
  ENVIRONMENT_APPLIED_EVENT,
  getAmbientOcclusionStrength,
  getEnvironmentPreset,
  getKeyLightIntensity,
  isEnvironmentLightEnabled,
  setAmbientOcclusionStrength,
  setEnvironmentLight,
  setEnvironmentPreset,
  setKeyLightIntensity,
} from '../scene/scene.js';
import { KEY_LIGHT_MAX_INTENSITY } from '../scene/key-light-controller.js';
import { getGlossyLevel, getTextureDisplayMode, setGlossyLevel, setTextureDisplayMode } from '../scene/render-modes.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';

const $ = (id) => document.getElementById(id);
const AO_MAX_STRENGTH = 1;

/** Centre a fixed popover above its button, clamped to the viewport. */
function positionPopover(popover, button) {
  if (!popover || !button) return;
  const buttonRect = button.getBoundingClientRect();
  const popoverRect = popover.getBoundingClientRect();
  const gutter = 8;
  const maxLeft = Math.max(gutter, window.innerWidth - popoverRect.width - gutter);
  const desiredLeft = buttonRect.left + (buttonRect.width - popoverRect.width) / 2;
  const left = Math.min(maxLeft, Math.max(gutter, desiredLeft));
  const top = Math.max(gutter, buttonRect.top - popoverRect.height - gutter);
  popover.style.left = `${left}px`;
  popover.style.top = `${top}px`;
}

function normalizeAmbientOcclusionLevel(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return 0;
  return Math.min(100, Math.max(0, Math.round(number)));
}

function strengthToAmbientOcclusionLevel(value) {
  return normalizeAmbientOcclusionLevel((Number(value) / AO_MAX_STRENGTH) * 100);
}

function normalizeKeyLightLevel(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return 0;
  return Math.min(100, Math.max(0, Math.round(number)));
}

function intensityToKeyLightLevel(value) {
  return normalizeKeyLightLevel((Number(value) / KEY_LIGHT_MAX_INTENSITY) * 100);
}

/**
 * The environment presets as text tabs in the top auto-hide panel; selecting a tab applies it.
 * The selected tab is busy until its preset, prepared in the background, shows.
 */
export function initEnvironmentControl(onChange = () => {}) {
  const list = $('environment-panel');
  let currentId = getEnvironmentPreset().id;
  const tabs = Object.values(ENVIRONMENT_PRESETS).map((preset) => {
    const tab = document.createElement('button');
    tab.type = 'button';
    tab.id = `environment-tab-${preset.id}`;
    tab.className = 'dock-tab';
    tab.dataset.environment = preset.id;
    tab.setAttribute('role', 'tab');
    list.append(tab);
    return tab;
  });

  function updateTabs() {
    const pending = getEnvironmentPreset().id !== currentId;
    for (const tab of tabs) {
      const selected = tab.dataset.environment === currentId;
      tab.textContent = t(`environment.preset.${tab.dataset.environment}`);
      tab.classList.toggle('active', selected);
      tab.setAttribute('aria-selected', String(selected));
      tab.setAttribute('aria-busy', String(selected && pending));
      tab.tabIndex = selected ? 0 : -1;
    }
  }

  function applyEnvironmentPreset(id) {
    if (!setEnvironmentPreset(id)) return false;
    currentId = ENVIRONMENT_PRESETS[id].id;
    updateTabs();
    return true;
  }

  for (const tab of tabs) {
    tab.addEventListener('click', () => {
      const previousId = currentId;
      if (applyEnvironmentPreset(tab.dataset.environment) && currentId !== previousId) {
        onChange('environment', currentId);
      }
    });
    // Arrows move focus only; Enter/Space selects, so browsing does not rebuild the environment.
    tab.addEventListener('keydown', (event) => {
      const here = tabs.indexOf(tab);
      const target = {
        ArrowRight: tabs[(here + 1) % tabs.length],
        ArrowLeft: tabs[(here + tabs.length - 1) % tabs.length],
        Home: tabs[0],
        End: tabs[tabs.length - 1],
      }[event.key];
      if (!target) return;
      event.preventDefault();
      for (const other of tabs) other.tabIndex = other === target ? 0 : -1;
      target.focus();
    });
  }
  updateTabs();
  window.addEventListener(LANGUAGE_CHANGED, updateTabs);
  window.addEventListener(ENVIRONMENT_APPLIED_EVENT, updateTabs);
  return applyEnvironmentPreset;
}

export function initToolPopovers(onChange = () => {}) {
  const textureButton = $('texture-btn');
  const lightButton = $('light-btn');
  const aoButton = $('ao-btn');
  const glossyButton = $('glossy-btn');
  const texturePopover = $('texture-popover');
  const lightPopover = $('light-popover');
  const aoPopover = $('ao-popover');
  const glossyPopover = $('glossy-popover');
  const glossySlider = $('glossy-slider');
  const glossyValue = $('glossy-value');
  const aoSlider = $('ao-slider');
  const aoValue = $('ao-value');
  const lightSlider = $('light-slider');
  const environmentLight = $('environment-light');
  const lightValue = $('light-value');
  const close = (popover) => {
    if (!popover) return;
    popover.hidden = true;
  };
  let activeToolPopover = null;
  const closeAll = () => {
    close(texturePopover);
    close(lightPopover);
    close(aoPopover);
    close(glossyPopover);
    textureButton?.setAttribute('aria-expanded', 'false');
    lightButton?.setAttribute('aria-expanded', 'false');
    aoButton?.setAttribute('aria-expanded', 'false');
    glossyButton?.setAttribute('aria-expanded', 'false');
    activeToolPopover = null;
  };

  const updateAmbientOcclusionControl = (value) => {
    const level = normalizeAmbientOcclusionLevel(value);
    if (aoSlider) aoSlider.value = String(level);
    if (aoValue) {
      aoValue.value = `${level}%`;
      aoValue.textContent = `${level}%`;
    }
    aoButton?.classList.toggle('active', level === 100);
    aoButton?.classList.toggle('partial', level > 0 && level < 100);
    const label = t('render.ambientOcclusion', { level });
    aoButton?.setAttribute('aria-label', label);
    if (aoButton) aoButton.title = label;
    return level;
  };

  const applyAmbientOcclusionLevel = (value) => {
    const level = normalizeAmbientOcclusionLevel(value);
    setAmbientOcclusionStrength((level / 100) * AO_MAX_STRENGTH);
    return updateAmbientOcclusionControl(strengthToAmbientOcclusionLevel(getAmbientOcclusionStrength()));
  };

  const updateGlossyControl = () => {
    const level = getGlossyLevel();
    if (glossySlider) glossySlider.value = String(level);
    if (glossyValue) glossyValue.textContent = `${level}%`;
    glossyButton?.classList.toggle('active', level === 100);
    glossyButton?.classList.toggle('partial', level > 0 && level < 100);
    glossyButton?.classList.toggle('off', level === 0);
    const label = t('render.glossy', { level });
    glossyButton?.setAttribute('aria-label', label);
    if (glossyButton) glossyButton.title = label;
  };

  function renderTextureOptions() {
    if (!texturePopover) return;
    texturePopover.replaceChildren();
    [
      ['all', 'render.allMaps'],
      ['diffuse-normal', 'render.diffuseNormal'],
      ['diffuse', 'render.diffuseOnly'],
      ['none', 'render.noTextures'],
    ].forEach(([mode, key]) => {
      const option = document.createElement('button');
      option.type = 'button';
      option.className = 'ui-popover-option';
      option.setAttribute('role', 'menuitem');
      option.textContent = t(key);
      option.addEventListener('click', () => {
        const previousMode = getTextureDisplayMode();
        setTextureDisplayMode(mode, activeMeshes);
        if (mode !== previousMode) onChange('textureMode', mode);
        closeAll();
      });
      texturePopover.appendChild(option);
    });
  }

  function toggleTexturePopover() {
    if (!texturePopover) return;
    const wasOpen = !texturePopover.hidden;
    closeAll();
    if (wasOpen) return;
    renderTextureOptions();
    texturePopover.hidden = false;
    textureButton?.setAttribute('aria-expanded', 'true');
    activeToolPopover = { popover: texturePopover, button: textureButton };
    positionPopover(texturePopover, textureButton);
  }

  const updateKeyLightControl = (value) => {
    const enabled = isEnvironmentLightEnabled();
    const level = enabled ? 100 : normalizeKeyLightLevel(value);
    if (lightSlider) {
      lightSlider.value = String(level);
      lightSlider.disabled = enabled;
    }
    if (environmentLight) environmentLight.checked = enabled;
    if (lightValue) {
      lightValue.value = level + '%';
      lightValue.textContent = level + '%';
    }
    lightButton?.classList.toggle('active', level === 100);
    lightButton?.classList.toggle('partial', level > 0 && level < 100);
    lightButton?.classList.toggle('off', level === 0);
    const label = enabled
      ? `${t('render.environmentLight')}: ${level}%`
      : level === 0
        ? t('render.keyLightOff')
        : `${t('render.keyLight')}: ${level}%`;
    lightButton?.setAttribute('aria-label', label);
    if (lightButton) lightButton.title = label;
    return level;
  };

  const applyKeyLightLevel = (value) => {
    const level = normalizeKeyLightLevel(value);
    setKeyLightIntensity((level / 100) * KEY_LIGHT_MAX_INTENSITY);
    return updateKeyLightControl(intensityToKeyLightLevel(getKeyLightIntensity()));
  };

  function toggleLightPopover() {
    if (!lightPopover) return;
    const wasOpen = !lightPopover.hidden;
    closeAll();
    if (wasOpen) return;
    updateKeyLightControl(intensityToKeyLightLevel(getKeyLightIntensity()));
    lightPopover.hidden = false;
    lightButton?.setAttribute('aria-expanded', 'true');
    activeToolPopover = { popover: lightPopover, button: lightButton };
    positionPopover(lightPopover, lightButton);
    (lightSlider?.disabled ? environmentLight : lightSlider)?.focus();
  }

  function toggleAmbientOcclusionPopover() {
    if (!aoPopover) return;
    const wasOpen = !aoPopover.hidden;
    closeAll();
    if (wasOpen) return;
    updateAmbientOcclusionControl(strengthToAmbientOcclusionLevel(getAmbientOcclusionStrength()));
    aoPopover.hidden = false;
    aoButton?.setAttribute('aria-expanded', 'true');
    activeToolPopover = { popover: aoPopover, button: aoButton };
    positionPopover(aoPopover, aoButton);
    aoSlider?.focus();
  }

  function toggleGlossyPopover() {
    if (!glossyPopover) return;
    const wasOpen = !glossyPopover.hidden;
    closeAll();
    if (wasOpen) return;
    updateGlossyControl();
    glossyPopover.hidden = false;
    glossyButton?.setAttribute('aria-expanded', 'true');
    activeToolPopover = { popover: glossyPopover, button: glossyButton };
    positionPopover(glossyPopover, glossyButton);
    glossySlider?.focus();
  }

  textureButton?.setAttribute('aria-haspopup', 'menu');
  lightButton?.setAttribute('aria-haspopup', 'dialog');
  aoButton?.setAttribute('aria-haspopup', 'dialog');
  glossyButton?.setAttribute('aria-haspopup', 'dialog');
  textureButton?.setAttribute('aria-expanded', 'false');
  lightButton?.setAttribute('aria-expanded', 'false');
  aoButton?.setAttribute('aria-expanded', 'false');
  glossyButton?.setAttribute('aria-expanded', 'false');
  updateGlossyControl();
  updateAmbientOcclusionControl(strengthToAmbientOcclusionLevel(getAmbientOcclusionStrength()));
  updateKeyLightControl(intensityToKeyLightLevel(getKeyLightIntensity()));
  window.addEventListener(LANGUAGE_CHANGED, () => {
    updateGlossyControl();
    updateAmbientOcclusionControl(strengthToAmbientOcclusionLevel(getAmbientOcclusionStrength()));
    updateKeyLightControl(intensityToKeyLightLevel(getKeyLightIntensity()));
    if (texturePopover && !texturePopover.hidden) {
      closeAll();
      renderTextureOptions();
      texturePopover.hidden = false;
      textureButton?.setAttribute('aria-expanded', 'true');
      activeToolPopover = { popover: texturePopover, button: textureButton };
      positionPopover(texturePopover, textureButton);
    }
  });
  textureButton?.addEventListener('click', toggleTexturePopover);
  lightButton?.addEventListener('click', toggleLightPopover);
  environmentLight?.addEventListener('change', () => {
    setEnvironmentLight(environmentLight.checked);
    updateKeyLightControl(intensityToKeyLightLevel(getKeyLightIntensity()));
    onChange('environmentLight', environmentLight.checked);
  });
  aoButton?.addEventListener('click', toggleAmbientOcclusionPopover);
  glossyButton?.addEventListener('click', toggleGlossyPopover);
  glossySlider?.addEventListener('input', () => {
    setGlossyLevel(glossySlider.value, activeMeshes);
    updateGlossyControl();
    onChange('glossy', getGlossyLevel(), { persist: false });
  });
  glossySlider?.addEventListener('change', () => {
    setGlossyLevel(glossySlider.value, activeMeshes);
    updateGlossyControl();
    onChange('glossy', getGlossyLevel());
  });
  lightSlider?.addEventListener('input', () => {
    applyKeyLightLevel(lightSlider.value);
    onChange('keyLightIntensity', getKeyLightIntensity(), { persist: false });
  });
  aoSlider?.addEventListener('input', () => {
    applyAmbientOcclusionLevel(aoSlider.value);
    onChange('ambientOcclusion', getAmbientOcclusionStrength(), { persist: false });
  });
  lightSlider?.addEventListener('change', () => {
    applyKeyLightLevel(lightSlider.value);
    onChange('keyLightIntensity', getKeyLightIntensity());
  });
  aoSlider?.addEventListener('change', () => {
    applyAmbientOcclusionLevel(aoSlider.value);
    onChange('ambientOcclusion', getAmbientOcclusionStrength());
  });
  document.addEventListener('click', (event) => {
    if (
      event.target.closest(
        '#texture-btn, #texture-popover, #light-btn, #light-popover, #ao-btn, #ao-popover, #glossy-btn, #glossy-popover',
      )
    ) {
      return;
    }
    closeAll();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') closeAll();
  });
  window.addEventListener('resize', () => {
    if (activeToolPopover) {
      positionPopover(activeToolPopover.popover, activeToolPopover.button);
    }
  });

  return () => {
    updateGlossyControl();
    updateAmbientOcclusionControl(strengthToAmbientOcclusionLevel(getAmbientOcclusionStrength()));
    updateKeyLightControl(intensityToKeyLightLevel(getKeyLightIntensity()));
  };
}

export function initToolbarOverflow() {
  const button = $('toolbar-more');
  const menu = $('toolbar-overflow');
  if (!button || !menu) return;
  const close = () => {
    menu.hidden = true;
    button.setAttribute('aria-expanded', 'false');
  };
  button.addEventListener('click', (event) => {
    event.stopPropagation();
    menu.hidden = !menu.hidden;
    button.setAttribute('aria-expanded', String(!menu.hidden));
  });
  menu.addEventListener('click', (event) => {
    const item = event.target.closest('[data-toolbar-target]');
    if (!item) return;
    const target = $(item.dataset.toolbarTarget);
    if (target && !target.disabled) target.click();
    close();
  });
  document.addEventListener('click', (event) => {
    if (!event.target.closest('#toolbar-more, #toolbar-overflow')) close();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') close();
  });
}
