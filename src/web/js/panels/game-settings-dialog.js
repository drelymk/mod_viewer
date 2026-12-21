// Per-game settings dialog opened from each Game directory row in Settings; the game profile lists its fields.

import { bridgeReady } from '../app/bridge.js';
import { assetFields } from '../app/game-profiles.js';
import { setDefaultAnimations } from '../app/default-animation.js';
import { t } from '../i18n/index.js';
import { bindModalDismiss, setModalError } from '../ui/modal-shell.js';

const $ = (name) => document.getElementById('game-settings-' + name);

export function initGameSettingsDialog() {
  const backdrop = $('backdrop');
  const input = $('default-animation');
  const key = $('key');
  const mappings = $('mappings');
  const keyManifest = $('key-manifest');
  const rows = {
    default_animation: $('default-animation-row'),
    aes_key: $('key-row'),
    mappings: $('mappings-row'),
    key_manifest: $('key-manifest-row'),
  };
  let kind = null;
  let fields = new Set();
  let mappingsGrant = null;
  let keyManifestGrant = null;
  let loadRevision = 0;
  let busy = false;
  const hide = () => backdrop.classList.remove('show');
  const close = () => {
    if (!busy) hide();
  };
  bindModalDismiss({ backdrop, close, buttons: [$('cancel')] });

  const save = async () => {
    if (busy) return;
    busy = true;
    $('save').disabled = true;
    setModalError($('error'));
    try {
      const values = {};
      if (fields.has('default_animation')) values.defaultAnimation = input.value;
      if (fields.has('aes_key')) values.aesKey = key.value;
      if (fields.has('mappings') && mappingsGrant) values.mappingsToken = mappingsGrant.token;
      if (fields.has('key_manifest') && keyManifestGrant) values.keyManifestToken = keyManifestGrant.token;
      const result = await (await bridgeReady()).set_game_settings(kind, values);
      if (result.error) {
        setModalError($('error'), result.error);
      } else {
        setDefaultAnimations(result.value);
        hide();
      }
    } catch (error) {
      setModalError($('error'), error.message);
    } finally {
      busy = false;
      $('save').disabled = false;
    }
  };
  $('save').addEventListener('click', save);
  for (const field of [input, key]) {
    field.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        save();
      }
    });
  }
  $('mappings-browse').addEventListener('click', async () => {
    const request = loadRevision;
    try {
      const response = await (await bridgeReady()).select_game_mappings(kind);
      if (request !== loadRevision || !response) return;
      if (response.error) {
        setModalError($('error'), response.error);
        return;
      }
      mappingsGrant = response;
      mappings.value = response.path;
    } catch (error) {
      if (request === loadRevision) setModalError($('error'), error.message);
    }
  });
  $('key-manifest-browse').addEventListener('click', async () => {
    const request = loadRevision;
    try {
      const response = await (await bridgeReady()).select_game_key_manifest(kind);
      if (request !== loadRevision || !response) return;
      if (response.error) {
        setModalError($('error'), response.error);
        return;
      }
      keyManifestGrant = response;
      keyManifest.value = response.path;
    } catch (error) {
      if (request === loadRevision) setModalError($('error'), error.message);
    }
  });

  // Prefills the saved AES key and mappings file of a game source.
  async function loadSource(request) {
    try {
      const saved = await (await bridgeReady()).get_game_source(kind);
      if (request !== loadRevision) return;
      if (saved?.error) {
        setModalError($('error'), saved.error);
        return;
      }
      key.value = saved?.key || '';
      mappingsGrant = saved?.mappings || null;
      mappings.value = mappingsGrant?.path || '';
      keyManifestGrant ||= saved?.keyManifest || null;
      keyManifest.value = keyManifestGrant?.path || '';
    } catch (error) {
      if (request === loadRevision) setModalError($('error'), error.message);
    }
  }

  return {
    open(gameKind, currentName) {
      kind = gameKind;
      const request = ++loadRevision;
      fields = assetFields(kind, 'settings');
      for (const [field, row] of Object.entries(rows)) row.hidden = !fields.has(field);
      $('title').textContent = t('gameSettings.title', { game: kind });
      setModalError($('error'));
      input.value = currentName;
      key.value = '';
      mappings.value = '';
      mappingsGrant = null;
      keyManifest.value = '';
      keyManifestGrant = null;
      backdrop.classList.add('show');
      if (fields.has('aes_key') || fields.has('mappings') || fields.has('key_manifest')) void loadSource(request);
      if (fields.has('default_animation')) {
        input.focus();
        input.select();
      }
    },
  };
}
