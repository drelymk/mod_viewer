// Toolbar controls that only coordinate DOM state and viewer-wide controls.

import { lighting, lightingControls, setCharacterLighting } from '../mesh/character-lighting.js';
import { requestRender } from '../scene/render-scheduler.js';
import { activeMeshes } from '../mesh/visibility.js';
import { ENVIRONMENT_PRESETS } from '../scene/environment.js';
import {
  ENVIRONMENT_APPLIED_EVENT,
  CHARACTER_LOOK_EVENT,
  getCharacterLightingState,
  getEnvironmentPreset,
  getKeyLightIntensity,
  isEnvironmentLightEnabled,
  setCharacterLightingLook,
  setEnvironmentLight,
  setEnvironmentPreset,
  setKeyLightIntensity,
} from '../scene/scene.js';
import { KEY_LIGHT_MAX_INTENSITY } from '../scene/key-light-controller.js';
import { getGlossyLevel, getTextureDisplayMode, setGlossyLevel, setTextureDisplayMode } from '../scene/render-modes.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';

const $ = (id) => document.getElementById(id);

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
  const list = $('environment-tabs');
  const lookButton = $('character-look-btn');
  const lookMenu = $('character-look-menu');
  const looks = ['classic', 'inspection', 'anime-studio', 'environment-matched'];
  const lookOptions = looks.map((look) => {
    const option = document.createElement('button');
    option.type = 'button';
    option.dataset.characterLook = look;
    option.setAttribute('role', 'menuitemradio');
    option.innerHTML = `<svg class="ui-icon" aria-hidden="true"><use href="#icon-look-${look}"></use></svg>`;
    lookMenu.append(option);
    return option;
  });
  function updateLook() {
    const { selection, status } = getCharacterLightingState();
    lookButton.querySelector('use').setAttribute('href', `#icon-look-${selection}`);
    const description = t(`render.lookHelp.${selection}`);
    lookButton.dataset.tip =
      status === 'preparing' ? t('render.lookPreparing') : status === 'failed' ? t('render.lookFailed') : description;
    lookButton.setAttribute('aria-label', `${t('render.characterLook')}: ${description}`);
    lookButton.setAttribute('aria-busy', String(status === 'preparing'));
    for (const option of lookOptions) {
      const help = t(`render.lookHelp.${option.dataset.characterLook}`);
      option.dataset.tip = help;
      option.setAttribute('aria-label', help);
      option.setAttribute('aria-checked', String(option.dataset.characterLook === selection));
    }
  }
  function closeLookMenu(restoreFocus = false) {
    lookMenu.hidden = true;
    lookButton.setAttribute('aria-expanded', 'false');
    if (restoreFocus) lookButton.focus();
  }
  function positionLookMenu() {
    const rect = lookButton.getBoundingClientRect();
    const size = lookMenu.offsetWidth;
    lookMenu.style.left = `${Math.max(8, Math.min(window.innerWidth - size - 8, rect.left + rect.width / 2 - size / 2))}px`;
    lookMenu.style.top = `${Math.max(8, Math.min(window.innerHeight - size - 8, rect.bottom + 6))}px`;
  }
  lookButton.addEventListener('click', () => {
    if (!lookMenu.hidden) return closeLookMenu(true);
    lookMenu.hidden = false;
    lookButton.setAttribute('aria-expanded', 'true');
    positionLookMenu();
    lookOptions[looks.indexOf(getCharacterLightingState().selection)]?.focus();
  });
  lookOptions.forEach((option) =>
    option.addEventListener('click', () => {
      const look = option.dataset.characterLook;
      if (setCharacterLightingLook(look, true)) onChange('characterLook', look);
      closeLookMenu(true);
    }),
  );
  lookMenu.addEventListener('keydown', (event) => {
    const index = lookOptions.indexOf(document.activeElement);
    const target = {
      ArrowRight: (index + 1) % looks.length,
      ArrowDown: (index + 1) % looks.length,
      ArrowLeft: (index + looks.length - 1) % looks.length,
      ArrowUp: (index + looks.length - 1) % looks.length,
      Home: 0,
      End: looks.length - 1,
    }[event.key];
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeLookMenu(true);
    } else if (target !== undefined) {
      event.preventDefault();
      lookOptions[target].focus();
    } else if (event.key === 'Tab') closeLookMenu();
  });
  document.addEventListener('pointerdown', (event) => {
    if (!lookMenu.hidden && !lookMenu.contains(event.target) && !lookButton.contains(event.target)) closeLookMenu();
  });
  window.addEventListener('resize', () => {
    if (!lookMenu.hidden) positionLookMenu();
  });
  window.addEventListener(CHARACTER_LOOK_EVENT, updateLook);
  window.addEventListener(LANGUAGE_CHANGED, updateLook);
  updateLook();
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
  const lightingButton = $('lighting-btn');
  const glossyButton = $('glossy-btn');
  const texturePopover = $('texture-popover');
  const lightPopover = $('light-popover');
  const lightingPopover = $('lighting-popover');
  const glossyPopover = $('glossy-popover');
  const glossySlider = $('glossy-slider');
  const glossyValue = $('glossy-value');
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
    close(lightingPopover);
    close(glossyPopover);
    textureButton?.setAttribute('aria-expanded', 'false');
    lightButton?.setAttribute('aria-expanded', 'false');
    lightingButton?.setAttribute('aria-expanded', 'false');
    glossyButton?.setAttribute('aria-expanded', 'false');
    activeToolPopover = null;
  };

  const rows = [];
  for (const [name, { initial, max }] of Object.entries(lightingControls)) {
    const row = document.createElement('div');
    row.className = 'range-control-row';
    const slider = document.createElement('input');
    slider.type = 'range';
    slider.id = `lighting-${name}`;
    slider.className = 'range-control-slider';
    slider.min = '0';
    slider.max = String(max);
    const label = document.createElement('label');
    label.htmlFor = slider.id;
    const output = document.createElement('output');
    output.htmlFor.add(slider.id);
    output.className = 'range-control-value';
    row.append(label, output);
    $('lighting-controls').append(row, slider);
    rows.push({ name, initial, slider, label, output });
    slider.addEventListener('input', () => applyLighting(name, slider.valueAsNumber, false));
    slider.addEventListener('change', () => applyLighting(name, slider.valueAsNumber, true));
  }
  function updateLightingControls() {
    let changed = false;
    for (const { name, initial, slider, label, output } of rows) {
      const value = Math.round(lighting[name].value * 100);
      label.textContent = t(`render.${name}`);
      slider.value = String(value);
      output.value = `${value}%`;
      slider.setAttribute('aria-valuetext', output.value);
      changed ||= value !== initial;
    }
    const { selection: look } = getCharacterLightingState();
    changed ||= look !== 'classic';
    lightingButton.classList.toggle('active', changed);
    $('lighting-reset').disabled = !changed;
  }
  function applyLighting(name, value, persist) {
    setCharacterLighting(name, value);
    updateLightingControls();
    requestRender();
    onChange(name, value, { persist });
  }
  $('lighting-reset').addEventListener('click', () => {
    if (getCharacterLightingState().selection !== 'classic') {
      setCharacterLightingLook('classic');
      onChange('characterLook', 'classic');
      updateLightingControls();
      updateKeyLightControl();
    }
    for (const { name, initial, slider } of rows) {
      if (slider.valueAsNumber !== initial) applyLighting(name, initial, true);
    }
  });
  window.addEventListener(CHARACTER_LOOK_EVENT, () => {
    updateLightingControls();
    updateKeyLightControl();
  });

  const updateGlossyControl = () => {
    const level = getGlossyLevel();
    if (glossySlider) glossySlider.value = String(level);
    if (glossyValue) glossyValue.textContent = `${level}%`;
    glossyButton?.classList.toggle('active', level === 100);
    glossyButton?.classList.toggle('partial', level > 0 && level < 100);
    glossyButton?.classList.toggle('off', level === 0);
    const label = t('render.glossy', { level });
    glossyButton?.setAttribute('aria-label', label);
    if (glossyButton) glossyButton.dataset.tip = label;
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

  const updateKeyLightControl = () => {
    const enabled = isEnvironmentLightEnabled();
    const level = enabled ? 100 : intensityToKeyLightLevel(getKeyLightIntensity());
    if (lightSlider) {
      lightSlider.value = String(level);
      lightSlider.disabled = enabled;
    }
    if (environmentLight) {
      environmentLight.checked = isEnvironmentLightEnabled();
    }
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
    if (lightButton) lightButton.dataset.tip = label;
    return level;
  };

  const applyKeyLightLevel = (value) => {
    const level = normalizeKeyLightLevel(value);
    setKeyLightIntensity((level / 100) * KEY_LIGHT_MAX_INTENSITY);
    return updateKeyLightControl();
  };

  function toggleLightPopover() {
    if (!lightPopover) return;
    const wasOpen = !lightPopover.hidden;
    closeAll();
    if (wasOpen) return;
    updateKeyLightControl();
    lightPopover.hidden = false;
    lightButton?.setAttribute('aria-expanded', 'true');
    activeToolPopover = { popover: lightPopover, button: lightButton };
    positionPopover(lightPopover, lightButton);
    (lightSlider?.disabled ? environmentLight : lightSlider)?.focus();
  }

  function toggleLightingPopover() {
    if (!lightingPopover) return;
    const wasOpen = !lightingPopover.hidden;
    closeAll();
    if (wasOpen) return;
    updateLightingControls();
    lightingPopover.hidden = false;
    lightingButton?.setAttribute('aria-expanded', 'true');
    activeToolPopover = { popover: lightingPopover, button: lightingButton };
    positionPopover(lightingPopover, lightingButton);
    (rows[0]?.slider ?? $('lighting-reset')).focus();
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
  lightingButton?.setAttribute('aria-haspopup', 'dialog');
  glossyButton?.setAttribute('aria-haspopup', 'dialog');
  textureButton?.setAttribute('aria-expanded', 'false');
  lightButton?.setAttribute('aria-expanded', 'false');
  lightingButton?.setAttribute('aria-expanded', 'false');
  glossyButton?.setAttribute('aria-expanded', 'false');
  const syncToolControls = () => {
    updateGlossyControl();
    updateLightingControls();
    updateKeyLightControl();
  };
  syncToolControls();
  window.addEventListener(LANGUAGE_CHANGED, () => {
    syncToolControls();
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
    updateKeyLightControl();
    onChange('environmentLight', environmentLight.checked);
  });
  lightingButton?.addEventListener('click', toggleLightingPopover);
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
  lightSlider?.addEventListener('change', () => {
    applyKeyLightLevel(lightSlider.value);
    onChange('keyLightIntensity', getKeyLightIntensity());
  });
  document.addEventListener('click', (event) => {
    if (
      event.target.closest(
        '#texture-btn, #texture-popover, #light-btn, #light-popover, #lighting-btn, #lighting-popover, #glossy-btn, #glossy-popover',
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

  return syncToolControls;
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
