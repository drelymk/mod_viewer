// Track live sampler owners separately from texture loading and material construction.
const users = new Map();
const empty = new Set();
let meshKeys = new WeakMap();

export function clearTextureUsers() {
  users.clear();
  meshKeys = new WeakMap();
}

export function textureUsers(key) {
  return users.get(key) || empty;
}

export function forgetTextureKey(key) {
  for (const mesh of textureUsers(key)) meshKeys.get(mesh)?.delete(key);
  users.delete(key);
}

export function detachTextureUser(mesh) {
  for (const key of meshKeys.get(mesh) || []) {
    const owners = users.get(key);
    owners?.delete(mesh);
    if (!owners?.size) users.delete(key);
  }
  meshKeys.delete(mesh);
}

export function textureUserKeys(mesh) {
  return [...(meshKeys.get(mesh) || [])];
}

export function trackTextureUser(mesh, key) {
  if (!meshKeys.has(mesh)) meshKeys.set(mesh, new Set());
  meshKeys.get(mesh).add(key);
  if (!users.has(key)) users.set(key, new Set());
  users.get(key).add(mesh);
}
