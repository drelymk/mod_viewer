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
    .then((value) => {
      setGameProfiles(value);
      return value;
    });
  return loading;
}

export function gameProfile(id) {
  const key = String(id || '')
    .trim()
    .toLowerCase();
  return games.find((game) => game.id === key) || null;
}

export function gameProfileForAssetType(type) {
  return games.find((game) => game.assetType && game.assetType === type) || null;
}

export function assetTypes() {
  return games.map((game) => game.assetType).filter(Boolean);
}
