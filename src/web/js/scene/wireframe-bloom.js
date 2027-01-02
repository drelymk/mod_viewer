// Connect display modes to the viewport without initializing the viewport in
// modules that only build or inspect materials.
let updateBloom = () => {};

export function setWireframeBloomHandler(handler) {
  updateBloom = handler;
}

export function updateWireframeBloom(value) {
  updateBloom(value);
}
