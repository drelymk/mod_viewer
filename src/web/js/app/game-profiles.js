// Game profiles from the bridge: the only source of game ids, labels, Asset types and view values.

import { bridgeReady } from './bridge.js';

let games = [];
let loading = null;

export function setGameProfiles(value) {
  games = Array.isArray(value?.games) ? value.games : [];
}

// One read-only bridge call per page load; every startup path awaits this before using profiles.
export function loadGameProfiles() {
  loading ??= bridgeReady()
    .then((api) => api.get_game_profiles())
    .then((value) => setGameProfiles(value));
  return loading;
}

export function gameProfile(id) {
  const key = String(id || '')
    .trim()
    .toLowerCase();
  return games.find((game) => game.id === key) || null;
}

const DIALOG_FIELDS = { addAsset: 'addAssetFields', folder: 'folderFields', settings: 'settingsFields' };

// Dialog fields a profile lists for an Asset type ('addAsset', 'folder' or 'settings'); unlisted fields are never shown.
export function assetFields(type, dialog) {
  const game = games.find((item) => item.assetType === type);
  return new Set(game?.[DIALOG_FIELDS[dialog]] ?? []);
}

// Listed fields that may stay empty (a mappings file only some mods need).
export function optionalAssetFields(type) {
  const game = games.find((item) => item.assetType === type);
  return new Set(game?.optionalFields ?? []);
}

export function assetTypes() {
  return games.map((game) => game.assetType).filter(Boolean);
}
