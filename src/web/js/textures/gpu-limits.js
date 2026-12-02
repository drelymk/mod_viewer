// Largest 2D texture the WebGPU device can create. WebGPU rejects an oversized
// upload as an unrecoverable device error, so images are checked before upload.

let maxTextureDimension = Infinity;

export function setMaxTextureDimension(value) {
  maxTextureDimension = Number.isFinite(value) && value > 0 ? value : Infinity;
}

export function getMaxTextureDimension() {
  return maxTextureDimension;
}

/** Returns `{ width, height, max }` when the texture cannot be uploaded, else null. */
export function oversizedTexture(texture) {
  const width = texture?.image?.width || 0;
  const height = texture?.image?.height || 0;
  return width > maxTextureDimension || height > maxTextureDimension
    ? { width, height, max: maxTextureDimension }
    : null;
}
