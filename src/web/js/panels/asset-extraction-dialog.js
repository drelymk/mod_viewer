// The Asset type's profile lists the dialog fields: a dump folder feeds the compact asset extractor, a character builds from a game source.
import { assetFields } from '../app/game-profiles.js';
import { bridgeReady } from '../app/bridge.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';
import { bindModalDismiss, setModalError } from '../ui/modal-shell.js';

export function initAssetExtractionDialog({ onSaved }) {
  const $ = (id) => document.getElementById(id);
  const backdrop = $('asset-extract-backdrop');
  const form = $('asset-extract-form');
  const name = $('asset-extract-name');
  const dump = $('asset-extract-dump');
  const dumpRow = $('asset-extract-dump-row');
  const browse = $('asset-extract-browse');
  const characterRow = $('asset-extract-character-row');
  const character = $('asset-extract-character');
  const cancel = $('asset-extract-cancel');
  const ok = $('asset-extract-ok');
  const error = $('asset-extract-error');
  let entry = null;
  let busy = false;
  let picking = false;
  let revision = 0;
  let gameMode = false;
  let dumpShown = true;
  let nameTouched = false;

  function message(text = '') {
    setModalError(error, text);
  }

  function labels() {
    $('asset-extract-title').textContent = t(entry?.asset ? 'asset.update' : 'asset.add');
    $('asset-extract-dump-hint').textContent = t('asset.dumpHint');
    ok.textContent = t(busy ? 'asset.extracting' : 'common.ok');
  }

  function setBusy(value) {
    busy = value;
    for (const input of [name, browse, character, cancel, ok]) input.disabled = value;
    labels();
  }

  function close() {
    if (busy) return;
    revision++;
    backdrop.classList.remove('show');
  }

  function prefillName() {
    if (!gameMode || nameTouched || !character.value) return;
    name.value = character.value;
  }

  async function loadCharacters(request) {
    character.disabled = true;
    try {
      const response = await (await bridgeReady()).list_game_characters(entry.path);
      if (request !== revision) return;
      if (response?.error) {
        message(response.error);
        return;
      }
      const characters = Array.isArray(response?.characters) ? response.characters : [];
      const preferred = response?.selected || null;
      character.replaceChildren(
        ...characters.map((item) => {
          const option = document.createElement('option');
          option.value = item.id;
          option.textContent = item.id;
          return option;
        }),
      );
      character.value = characters.some((item) => item.id === preferred) ? preferred : (characters[0]?.id ?? '');
      prefillName();
    } catch (caught) {
      if (request === revision) message(caught.message || String(caught));
    } finally {
      if (request === revision) character.disabled = busy;
    }
  }

  bindModalDismiss({ backdrop, close, buttons: [cancel] });
  window.addEventListener(LANGUAGE_CHANGED, labels);
  name.addEventListener('input', () => {
    nameTouched = true;
  });
  character.addEventListener('change', () => prefillName());
  browse.addEventListener('click', async () => {
    if (busy || picking) return;
    const request = revision;
    picking = true;
    browse.disabled = true;
    ok.disabled = true;
    try {
      const path = await (await bridgeReady()).select_asset_dump_folder();
      if (request === revision && path) dump.value = path;
    } catch (caught) {
      if (request === revision) message(caught.message || String(caught));
    } finally {
      picking = false;
      browse.disabled = busy;
      ok.disabled = busy;
    }
  });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy || picking) return;
    if (!name.value.trim() || (dumpShown && !dump.value)) {
      message(t('asset.required'));
      return;
    }
    if (gameMode && !character.value) {
      message(t('asset.requiredCharacter'));
      return;
    }
    const original = entry.asset ? entry.path : null;
    const parent = original ? original.replace(/[\\/][^\\/]+[\\/]*$/, '') : entry.path;
    message();
    setBusy(true);
    try {
      const api = await bridgeReady();
      const response = gameMode
        ? await api.extract_game_asset(parent, name.value.trim(), character.value, original)
        : await api.extract_asset(parent, name.value.trim(), dump.value, original);
      if (response?.error) {
        message(response.error);
        return;
      }
      onSaved(response, original);
      backdrop.classList.remove('show');
    } catch (caught) {
      message(caught.message || String(caught));
    } finally {
      setBusy(false);
    }
  });

  return {
    open(selected, assetType = null) {
      if (busy || picking) return;
      revision++;
      const request = revision;
      entry = selected;
      const fields = assetFields(assetType, 'addAsset');
      gameMode = fields.has('character');
      dumpShown = fields.has('dump_folder');
      nameTouched = Boolean(selected.asset);
      name.value = selected.asset ? selected.name : '';
      dump.value = '';
      character.replaceChildren();
      dumpRow.hidden = !dumpShown;
      characterRow.hidden = !gameMode;
      message();
      setBusy(false);
      backdrop.classList.add('show');
      if (gameMode) void loadCharacters(request);
      name.focus();
      name.select();
    },
  };
}
