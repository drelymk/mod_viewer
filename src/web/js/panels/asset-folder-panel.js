// Asset Folder registry UI. Category rows browse; indexed Asset rows load.

import { confirmDialog } from '../ui/dialogs.js';
import { bridgeReady } from '../app/bridge.js';
import { assetFields, assetTypes } from '../app/game-profiles.js';
import { createFolderRegistryPanel } from './folder-registry-panel.js';
import { createIcon } from '../ui/ui-icons.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';
import { initAssetExtractionDialog } from './asset-extraction-dialog.js';
import { initRigExtractionDialog } from './rig-extraction-dialog.js';

const $ = (id) => document.getElementById(id);

function baseName(path) {
  return (
    String(path || '')
      .replace(/[\\/]+$/, '')
      .split(/[\\/]/)
      .pop() || ''
  );
}

function canonicalPath(path) {
  return String(path || '')
    .replace(/\\/g, '/')
    .replace(/\/+$/, '')
    .toLowerCase();
}

function setTextError(element, message) {
  element.textContent = message || '';
  element.classList.toggle('show', !!message);
}

function isAssetMatchingEnabled(entry) {
  return entry?.enabled !== false;
}

function indexSummary(entry) {
  const index = entry?.index || {};
  if (index.status === 'ready') {
    const skipped = index.skippedCount ? t('folder.skipped', { count: index.skippedCount }) : '';
    const summary = t('folder.assetsHashesSkipped', {
      assets: index.assetCount || 0,
      hashes: index.geometryHashCount || 0,
      skipped,
    });
    return Number.isFinite(index.characterCount)
      ? `${summary} · ${t('folder.characters', { count: index.characterCount })}`
      : summary;
  }
  if (index.status === 'invalid') return t('folder.indexInvalid');
  return t('folder.indexRequired');
}

export function initAssetFolderPanel({ switchAsset = null, getCurrentSource = () => null } = {}) {
  const list = $('asset-folder-list');
  const error = $('asset-folder-error');
  const notice = $('asset-folder-notice');
  const add = $('asset-folder-add');
  const empty = $('asset-folder-empty');
  const backdrop = $('asset-folder-modal-backdrop');
  const title = $('afm-title');
  const form = $('afm-form');
  const typeInput = $('afm-type');
  const pathInput = $('afm-path');
  const browse = $('afm-browse');
  const cancel = $('afm-cancel');
  const save = $('afm-save');
  const modalError = $('afm-error');

  let editorMode = 'add';
  let originalPath = null;
  let gameLoadRevision = 0;
  let gameGrants = { folder: null, mappings: null, keyManifest: null };
  let rootTypes = [];
  const gameInputs = {
    section: $('afm-game-source'),
    rows: {
      game_folder: $('afm-game-folder-row'),
      aes_key: $('afm-game-key-row'),
      key_manifest: $('afm-game-key-manifest-row'),
      mappings: $('afm-game-mappings-row'),
    },
    path: $('afm-game-path'),
    browse: $('afm-game-browse'),
    key: $('afm-game-key'),
    keyManifest: $('afm-game-key-manifest'),
    keyManifestBrowse: $('afm-game-key-manifest-browse'),
    mappings: $('afm-game-mappings'),
    mappingsBrowse: $('afm-game-mappings-browse'),
  };
  let selectedPath = null;
  let editorBusy = false;
  let partialExtraction = null;
  let rigExtractionResult = null;

  function renderExtractionWarning() {
    notice.hidden = !partialExtraction && !rigExtractionResult;
    notice.textContent = partialExtraction
      ? t('asset.extractedPartial', partialExtraction)
      : rigExtractionResult
        ? t('rigExtract.saved', rigExtractionResult)
        : '';
  }

  const rigExtraction = initRigExtractionDialog({
    onSaved: (response, original) => {
      partialExtraction = null;
      rigExtractionResult = response.result;
      renderExtractionWarning();
      const current = getCurrentSource();
      if (current?.kind === 'asset' && canonicalPath(current.path) === canonicalPath(original))
        void switchAsset?.(original, { asset: true });
    },
  });

  const extraction = initAssetExtractionDialog({
    onSaved: (response, original) => {
      for (const entry of response.folders || []) {
        tree.updateRoot(entry, { refreshChildren: true });
      }
      setTextError(error, '');
      partialExtraction = response.extraction?.partial ? response.extraction : null;
      rigExtractionResult = null;
      renderExtractionWarning();
      const current = getCurrentSource();
      if (original && current?.kind === 'asset' && canonicalPath(current.path) === canonicalPath(original)) {
        void Promise.resolve(switchAsset?.(response.path, { asset: true })).then((loaded) => {
          if (loaded) tree.setActivePath(response.path);
        });
      }
    },
  });

  typeInput.replaceChildren(
    ...assetTypes().map((value) => {
      const option = document.createElement('option');
      option.value = value;
      option.textContent = value;
      return option;
    }),
  );

  const tree = createFolderRegistryPanel({
    listElement: list,
    emptyElement: empty,
    errorElement: error,
    listChildren: async (path) => (await bridgeReady()).list_asset_subfolders(path),
    onRootSelected: (path) => tree.setActivePath(path),
    onChildSelected: (path, entry) => {
      if (!entry?.asset) {
        tree.setActivePath(path);
        return;
      }
      if (typeof switchAsset !== 'function') return;
      void Promise.resolve(switchAsset(path, entry)).then((loaded) => {
        if (loaded) tree.setActivePath(path);
      });
    },
    onEdit: (entry) => openEditor('edit', entry),
    onOpenFolder: async (entry) => (await bridgeReady()).open_asset_folder(entry.path),
    onDelete: (entry) => removeFolder(entry),
    contextActions: (entry, isRoot) => {
      const actions =
        isRoot || entry.asset
          ? [
              {
                label: t(entry.asset ? 'asset.update' : 'asset.add'),
                action: () => extraction.open(entry, entry.type ?? rootTypeFor(entry.path)),
              },
            ]
          : [];
      if (entry.asset)
        actions.push({
          label: t('rigExtract.title'),
          action: () => rigExtraction.open(entry),
        });
      return actions;
    },
    rootBusySelectors: ['switch', 'rebuild', 'more', 'edit', 'remove'],
    renderRootExtras: (entry) => {
      const tools = document.createElement('span');
      tools.className = 'asset-folder-tools';
      const toggle = document.createElement('button');
      toggle.type = 'button';
      toggle.className = 'asset-folder-switch';
      toggle.setAttribute('role', 'switch');
      const enabled = isAssetMatchingEnabled(entry);
      toggle.textContent = enabled ? t('common.on') : t('common.off');
      toggle.setAttribute('aria-checked', String(enabled));
      toggle.setAttribute(
        'aria-label',
        t('folder.useForAssetMatching', {
          name: baseName(entry.path),
        }),
      );
      toggle.dataset.tip = enabled ? t('folder.includeAssetMatching') : t('folder.excludeAssetMatching');
      toggle.addEventListener('click', async (event) => {
        event.stopPropagation();
        if (toggle.disabled) return;
        tree.setRootBusy(entry.path, true);
        try {
          const response = await (
            await bridgeReady()
          ).set_asset_folder_enabled(entry.path, !isAssetMatchingEnabled(entry));
          if (response?.error) {
            setTextError(error, response.error);
            return;
          }
          setTextError(error, '');
          const updated = (response?.folders || []).find(
            (candidate) => canonicalPath(candidate.path) === canonicalPath(entry.path),
          );
          if (!updated || !tree.updateRoot(updated)) applyRegistryResponse(response);
        } catch (caught) {
          setTextError(error, caught.message || String(caught));
        } finally {
          tree.setRootBusy(entry.path, false);
        }
      });
      tools.appendChild(toggle);

      const rebuild = document.createElement('button');
      rebuild.type = 'button';
      rebuild.className = 'asset-folder-rebuild';
      rebuild.appendChild(createIcon('rebuild'));
      rebuild.dataset.tip = t('folder.rebuildAssetIndex');
      rebuild.setAttribute(
        'aria-label',
        t('folder.rebuildAssetIndexFor', {
          name: baseName(entry.path),
        }),
      );
      rebuild.addEventListener('click', async (event) => {
        event.stopPropagation();
        if (rebuild.disabled) return;
        tree.setRootBusy(entry.path, true);
        try {
          const response = await (await bridgeReady()).rebuild_asset_index(entry.path);
          if (response?.error) {
            const suffix = response.indexPreserved ? t('folder.previousIndexAvailable') : '';
            setTextError(error, `${response.error}${suffix}`);
            return;
          }
          setTextError(error, '');
          const updated = (response?.folders || []).find(
            (candidate) => canonicalPath(candidate.path) === canonicalPath(entry.path),
          );
          if (!updated || !tree.updateRoot(updated, { refreshChildren: true })) applyRegistryResponse(response);
        } catch (caught) {
          setTextError(error, caught.message || String(caught));
        } finally {
          tree.setRootBusy(entry.path, false);
        }
      });
      tools.appendChild(rebuild);
      return tools;
    },
    renderRootMeta: (entry) => {
      const meta = document.createElement('div');
      meta.className = 'asset-folder-index-status';
      meta.textContent = indexSummary(entry);
      return meta;
    },
    renderLabel: (entry, isRoot) => {
      if (!isRoot) return entry.name;
      const wrapper = document.createElement('span');
      wrapper.className = 'asset-folder-label';
      const badge = document.createElement('span');
      badge.className = 'asset-folder-badge';
      badge.textContent = entry.type;
      const name = document.createElement('span');
      name.className = 'asset-folder-name';
      name.textContent = baseName(entry.path);
      wrapper.append(badge, name);
      return wrapper;
    },
    classPrefix: 'asset-folder',
  });

  function applyRegistryResponse(response) {
    rememberRoots(response);
    return tree.applyResponse(response);
  }

  window.addEventListener('mod-viewer-asset-sections-exported', async () => {
    try {
      const response = await (await bridgeReady()).get_asset_folders();
      for (const entry of response.folders || []) tree.updateRoot(entry, { refreshChildren: true });
    } catch (caught) {
      setTextError(error, caught.message || String(caught));
    }
  });

  function closeEditor(force = false) {
    if (editorBusy && !force) return;
    backdrop.classList.remove('show');
    setTextError(modalError, '');
  }

  function rememberRoots(response) {
    if (!Array.isArray(response?.folders)) return;
    rootTypes = response.folders.map((item) => ({
      path: canonicalPath(item.path),
      type: item.type,
    }));
  }

  function rootTypeFor(path) {
    const canonical = canonicalPath(path);
    let best = null;
    for (const root of rootTypes) {
      const inside = canonical === root.path || canonical.startsWith(`${root.path}/`);
      if (inside && (!best || root.path.length > best.path.length)) best = root;
    }
    return best?.type ?? null;
  }

  function clearGameSource() {
    gameGrants = { folder: null, mappings: null, keyManifest: null };
    gameInputs.path.value = '';
    gameInputs.key.value = '';
    gameInputs.keyManifest.value = '';
    gameInputs.mappings.value = '';
  }

  // Shows the game-source fields the type's profile lists and prefills its saved folder, key and mappings.
  async function loadGameSource(type) {
    const revision = ++gameLoadRevision;
    clearGameSource();
    const fields = assetFields(type, 'folder');
    for (const [field, row] of Object.entries(gameInputs.rows)) row.hidden = !fields.has(field);
    gameInputs.section.hidden = fields.size === 0;
    if (!fields.size) return;
    try {
      const saved = await (await bridgeReady()).get_game_source(type);
      if (revision !== gameLoadRevision) return;
      if (saved?.error) {
        setTextError(modalError, saved.error);
        return;
      }
      gameGrants = {
        folder: saved?.folder || null,
        mappings: saved?.mappings || null,
        keyManifest: gameGrants.keyManifest || saved?.keyManifest || null,
      };
      gameInputs.path.value = saved?.folder?.path || '';
      gameInputs.mappings.value = saved?.mappings?.path || '';
      gameInputs.key.value = saved?.key || '';
      gameInputs.keyManifest.value = gameGrants.keyManifest?.path || '';
    } catch (caught) {
      if (revision === gameLoadRevision) setTextError(modalError, caught.message || String(caught));
    }
  }

  function setGameInputsDisabled(value) {
    for (const input of [gameInputs.browse, gameInputs.key, gameInputs.mappingsBrowse, gameInputs.keyManifestBrowse])
      input.disabled = value;
  }

  function openEditor(mode, entry = null) {
    editorBusy = false;
    editorMode = mode;
    originalPath = entry?.path || null;
    selectedPath = entry?.path || null;
    title.textContent = mode === 'edit' ? t('folder.editAsset') : t('folder.addAsset');
    save.textContent = mode === 'edit' ? t('common.save') : t('common.add');
    typeInput.value = entry?.type || assetTypes()[0];
    pathInput.value = entry?.path || '';
    setTextError(modalError, '');
    backdrop.classList.add('show');
    void loadGameSource(typeInput.value);
    typeInput.focus();
  }

  function openAddDialog() {
    openEditor('add');
  }

  window.addEventListener(LANGUAGE_CHANGED, () => {
    renderExtractionWarning();
    if (!backdrop.classList.contains('show')) return;
    title.textContent = editorMode === 'edit' ? t('folder.editAsset') : t('folder.addAsset');
    save.textContent = editorBusy
      ? t('folder.buildingIndex')
      : editorMode === 'edit'
        ? t('common.save')
        : t('common.add');
  });

  async function removeFolder(entry) {
    const confirmed = await confirmDialog(t('folder.removeAsset'));
    if (!confirmed) return;
    const response = await (await bridgeReady()).delete_asset_folder(entry.path);
    applyRegistryResponse(response);
  }

  add.addEventListener('click', openAddDialog);
  cancel.addEventListener('click', closeEditor);
  backdrop.addEventListener('click', (event) => {
    if (event.target === backdrop) closeEditor();
  });
  browse.addEventListener('click', async () => {
    const picked = await (await bridgeReady()).select_asset_folder();
    if (!picked) return;
    selectedPath = picked;
    pathInput.value = picked;
  });
  typeInput.addEventListener('change', () => void loadGameSource(typeInput.value));
  gameInputs.browse.addEventListener('click', async () => {
    const response = await (await bridgeReady()).select_game_source_folder(typeInput.value);
    if (!response) return;
    if (response.error) {
      setTextError(modalError, response.error);
      return;
    }
    gameGrants.folder = response;
    gameInputs.path.value = response.path;
  });
  gameInputs.mappingsBrowse.addEventListener('click', async () => {
    const response = await (await bridgeReady()).select_game_mappings(typeInput.value);
    if (!response) return;
    if (response.error) {
      setTextError(modalError, response.error);
      return;
    }
    gameGrants.mappings = response;
    gameInputs.mappings.value = response.path;
  });
  gameInputs.keyManifestBrowse.addEventListener('click', async () => {
    const revision = gameLoadRevision;
    try {
      const response = await (await bridgeReady()).select_game_key_manifest(typeInput.value);
      if (revision !== gameLoadRevision || !response) return;
      if (response.error) {
        setTextError(modalError, response.error);
        return;
      }
      gameGrants.keyManifest = response;
      gameInputs.keyManifest.value = response.path;
    } catch (error) {
      if (revision === gameLoadRevision) setTextError(modalError, error.message);
    }
  });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const path = selectedPath || pathInput.value.trim();
    if (!path) {
      setTextError(modalError, t('folder.chooseBrowse'));
      return;
    }
    const fields = assetFields(typeInput.value, 'folder');
    const gameType = fields.size > 0;
    let game = null;
    if (gameType) {
      const key = fields.has('aes_key') ? gameInputs.key.value.trim() : null;
      const keyManifest = fields.has('key_manifest') ? gameGrants.keyManifest : null;
      const folder = fields.has('game_folder') ? gameGrants.folder : null;
      const mappings = fields.has('mappings') ? gameGrants.mappings : null;
      if (
        (fields.has('game_folder') && !folder) ||
        (fields.has('mappings') && !mappings) ||
        (fields.has('aes_key') && !key) ||
        (fields.has('key_manifest') && !keyManifest)
      ) {
        setTextError(
          modalError,
          t(
            fields.has('key_manifest')
              ? 'folder.gameSourceManifestRequired'
              : fields.has('mappings')
                ? 'folder.gameSourceRequired'
                : 'folder.gameSourceKeyRequired',
          ),
        );
        return;
      }
      game = { folder: folder?.token ?? null, mappings: mappings?.token ?? null, key };
      if (keyManifest) game.keyManifest = keyManifest.token;
    }
    const originalSaveText = editorMode === 'edit' ? t('common.save') : t('common.add');
    editorBusy = true;
    typeInput.disabled = true;
    pathInput.disabled = true;
    browse.disabled = true;
    cancel.disabled = true;
    save.disabled = true;
    setGameInputsDisabled(true);
    save.textContent = t(gameType ? 'folder.readingGame' : 'folder.buildingIndex');
    try {
      const response =
        editorMode === 'edit'
          ? await (await bridgeReady()).edit_asset_folder(originalPath, typeInput.value, path, game)
          : await (await bridgeReady()).add_asset_folder(typeInput.value, path, game);
      if (response?.error) {
        setTextError(modalError, response.error);
        return;
      }
      applyRegistryResponse(response);
      closeEditor(true);
    } catch (caught) {
      setTextError(modalError, caught.message || String(caught));
    } finally {
      editorBusy = false;
      typeInput.disabled = false;
      pathInput.disabled = false;
      browse.disabled = false;
      cancel.disabled = false;
      save.disabled = false;
      setGameInputsDisabled(false);
      save.textContent = originalSaveText;
    }
  });

  const refresh = () =>
    bridgeReady()
      .then((api) => api.get_asset_folders())
      .then(applyRegistryResponse);
  void refresh().catch((caught) => setTextError(error, caught.message || String(caught)));

  return {
    refresh,
    openAddDialog,
    setActivePath: tree.setActivePath,
  };
}
