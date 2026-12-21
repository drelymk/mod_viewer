// Per-game settings dialog opened from each Game directory row in Settings; the game profile lists its fields.

import { bindGameSource } from './game-source.js';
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
  const loadSource = bindGameSource(
    {
      key,
      mappings: $('mappings'),
      mappingsBrowse: $('mappings-browse'),
      keyManifest: $('key-manifest'),
      keyManifestBrowse: $('key-manifest-browse'),
    },
    (message) => setModalError($('error'), message),
  );
  const rows = {
    default_animation: $('default-animation-row'),
    aes_key: $('key-row'),
    mappings: $('mappings-row'),
    key_manifest: $('key-manifest-row'),
  };
  let kind = null;
  let fields = new Set();
  let grants;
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
      if (fields.has('mappings') && grants.mappings) values.mappingsToken = grants.mappings.token;
      if (fields.has('key_manifest') && grants.keyManifest) values.keyManifestToken = grants.keyManifest.token;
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
  return {
    open(gameKind, currentName) {
      kind = gameKind;
      fields = assetFields(kind, 'settings');
      for (const [field, row] of Object.entries(rows)) row.hidden = !fields.has(field);
      $('title').textContent = t('gameSettings.title', { game: kind });
      setModalError($('error'));
      input.value = currentName;
      backdrop.classList.add('show');
      grants = loadSource(kind, fields);
      if (fields.has('default_animation')) {
        input.focus();
        input.select();
      }
    },
  };
}
