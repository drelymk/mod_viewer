// Global viewer preferences and their accessible Settings dialog.

import { createPreferencePersistence } from './preference-persistence.js';
import { closeHeaderPopovers } from './header-popovers.js';
import { initAppearanceControls } from './appearance.js';
import { bridgeReady } from '../app/bridge.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';
import { initGameIndexDialog } from '../panels/game-index-dialog.js';
import { initGameSettingsDialog } from '../panels/game-settings-dialog.js';
import { getDefaultAnimation, setDefaultAnimations } from '../app/default-animation.js';

const $ = (id) => document.getElementById(id);

function initGameFolders(root) {
  const error = root.querySelector('.settings-game-error');
  if (!error) return;
  const rows = [...root.querySelectorAll('.settings-game-row')];
  const indexDialog = initGameIndexDialog();
  const settingsDialog = initGameSettingsDialog();
  const indexStates = new Map();
  let support = {};
  let supportFailed = false;
  let current = {};
  const showIndex = () => {
    for (const row of rows) {
      const kind = row.dataset.gameKind;
      const path = current[kind] || '';
      const capability = support[kind];
      const button = row.querySelector('.settings-game-index');
      const status = root.querySelector(`.settings-game-index-status[data-game-kind="${kind}"]`);
      const state = indexStates.get(kind);
      button.hidden = !path;
      button.disabled = !capability?.index;
      status.hidden = false;
      status.textContent = !capability
        ? t(supportFailed ? 'gameExtract.supportFailed' : 'common.loading')
        : !capability.index
          ? t('gameExtract.unavailable')
          : state && path
            ? t('gameIndex.status.' + state.state, state)
            : t('gameExtract.available');
    }
  };
  const refreshIndex = async (kind) => {
    if (!support[kind]?.index) return showIndex();
    try {
      const state = await (await bridgeReady()).get_game_index_status(kind);
      indexStates.set(kind, state && ['ready', 'missing', 'stale'].includes(state.state) ? state : null);
    } catch {
      indexStates.delete(kind);
    }
    showIndex();
  };
  const offerIndex = async (kind) => {
    if (!support[kind]?.index) return;
    await indexDialog.open(kind);
    await refreshIndex(kind);
  };
  const show = (folders) => {
    current = folders || {};
    for (const row of rows) {
      const kind = row.dataset.gameKind;
      const path = current[kind] || '';
      const input = row.querySelector('.settings-game-path');
      input.value = path;
      input.title = path;
      input.placeholder = t('settings.notSet');
      input.setAttribute('aria-label', t('settings.gameDirectoryFor', { game: kind }));
      row.querySelector('.settings-game-clear').hidden = !path;
    }
    showIndex();
  };
  const apply = (result) => {
    error.hidden = !result?.error;
    error.textContent = result?.error || '';
    if (result?.value) show(result.value);
  };
  const run = async (row, method) => {
    const kind = row.dataset.gameKind;
    const buttons = row.querySelectorAll('button');
    const before = current[kind];
    buttons.forEach((button) => (button.disabled = true));
    let result;
    try {
      result = await (await bridgeReady())[method](kind);
      apply(result);
    } catch (failure) {
      apply({ error: failure.message });
    } finally {
      buttons.forEach((button) => (button.disabled = false));
      showIndex();
    }
    if (method === 'clear_game_directory') indexStates.delete(kind);
    await refreshIndex(kind);
    const after = result?.value?.[kind];
    if (method === 'select_game_directory' && after && after !== before) await offerIndex(kind);
  };
  for (const row of rows) {
    row.querySelector('.settings-game-index').addEventListener('click', () => offerIndex(row.dataset.gameKind));
    row
      .querySelector('.settings-game-config')
      .addEventListener('click', () =>
        settingsDialog.open(row.dataset.gameKind, getDefaultAnimation(row.dataset.gameKind)),
      );
    row.querySelector('.settings-game-select').addEventListener('click', () => run(row, 'select_game_directory'));
    row.querySelector('.settings-game-clear').addEventListener('click', () => run(row, 'clear_game_directory'));
  }
  window.addEventListener(LANGUAGE_CHANGED, () => show(current));
  bridgeReady()
    .then(async (api) => {
      const [folders, capabilities, animations] = await Promise.allSettled([
        api.get_game_folders(),
        api.get_game_extraction_support(),
        api.get_game_default_animations?.(),
      ]);
      if (animations.status === 'fulfilled') setDefaultAnimations(animations.value?.value);
      supportFailed = capabilities.status === 'rejected';
      support = capabilities.status === 'fulfilled' ? capabilities.value : {};
      apply(folders.status === 'fulfilled' ? folders.value : { error: folders.reason.message });
      await Promise.all(rows.map((row) => refreshIndex(row.dataset.gameKind)));
    })
    .catch((failure) => apply({ error: failure.message }));
}
let autoRestoreMissingAssetParts = false;
const AUTO_LOAD_SECTIONS = ['weight', 'rig', 'animation'];
const autoLoad = Object.fromEntries(AUTO_LOAD_SECTIONS.map((name) => [name, false]));
// Preference names are the section names capitalized: autoLoadWeight, autoLoadRig, ...
const autoLoadPreferences = new Map(
  AUTO_LOAD_SECTIONS.map((name) => [`autoLoad${name[0].toUpperCase()}${name.slice(1)}`, name]),
);
let persistence = null;

export async function shouldAutoRestoreMissingAssetParts() {
  await persistence?.ready;
  return autoRestoreMissingAssetParts;
}

export async function getAutoLoadSections() {
  await persistence?.ready;
  return { ...autoLoad };
}

export function initSettingsDialog() {
  const button = $('settings-btn');
  const backdrop = $('settings-backdrop');
  const checkbox = $('settings-auto-restore');
  const autoLoadCheckboxes = Object.fromEntries(
    AUTO_LOAD_SECTIONS.map((name) => [name, $(`settings-auto-load-${name}`)]),
  );
  const applyAppearance = initAppearanceControls((...args) => persistence.change(...args));
  persistence = createPreferencePersistence({
    getMethod: 'get_viewer_preferences',
    setMethod: 'set_viewer_preferences',
    apply(name, value) {
      applyAppearance(name, value);
      if (typeof value !== 'boolean') return;
      if (name === 'autoRestoreMissingAssetParts') {
        autoRestoreMissingAssetParts = value;
        checkbox.checked = value;
      } else if (autoLoadPreferences.has(name)) {
        const section = autoLoadPreferences.get(name);
        autoLoad[section] = value;
        autoLoadCheckboxes[section].checked = value;
      }
    },
  });
  checkbox.addEventListener('change', () => {
    autoRestoreMissingAssetParts = checkbox.checked;
    persistence.change('autoRestoreMissingAssetParts', checkbox.checked);
  });
  for (const [name, section] of autoLoadPreferences) {
    autoLoadCheckboxes[section].addEventListener('change', () => {
      autoLoad[section] = autoLoadCheckboxes[section].checked;
      persistence.change(name, autoLoad[section]);
    });
  }
  initGameFolders(backdrop);

  const close = () => {
    backdrop.classList.remove('show');
    button.setAttribute('aria-expanded', 'false');
    button.focus();
  };
  button.addEventListener('click', () => {
    closeHeaderPopovers();
    backdrop.classList.add('show');
    button.setAttribute('aria-expanded', 'true');
    checkbox.focus();
  });
  $('settings-close').addEventListener('click', close);
  $('settings-done').addEventListener('click', close);
  backdrop.addEventListener('click', (event) => {
    if (event.target === backdrop) close();
  });
  document.addEventListener(
    'keydown',
    (event) => {
      if (
        !backdrop.classList.contains('show') ||
        document.querySelector('.dialog-backdrop.show, .modal-backdrop.show:not(#settings-backdrop)')
      )
        return;
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        close();
      } else if (event.key === 'Tab') {
        const controls = [
          ...backdrop.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled)'),
        ];
        const index = controls.indexOf(document.activeElement);
        const next = (index + (event.shiftKey ? -1 : 1) + controls.length) % controls.length;
        event.preventDefault();
        controls[next].focus();
      }
    },
    true,
  );
  return persistence;
}
