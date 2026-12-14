// Coalesced on-demand viewport rendering.

let renderCallback = null;
let dirty = false;
let frameId = null;
let holds = 0;

function schedule() {
  if (frameId !== null || !renderCallback || holds) return;
  frameId = requestAnimationFrame(() => {
    frameId = null;
    // A frame requested before a hold began waits for its release.
    if (!renderCallback || !dirty || holds) return;
    dirty = false;
    renderCallback();
    if (dirty) schedule();
  });
}

/** Request one viewport render. Multiple changes before the next animation
 * frame are coalesced so idle scenes submit no new GPU work. */
export function requestRender() {
  dirty = true;
  schedule();
}

/** Hold viewport frames (requests are kept) until the returned release is called;
 * holds nest, and releasing twice is harmless. */
export function holdRendering() {
  holds += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    holds -= 1;
    if (!holds && dirty) schedule();
  };
}

/** Install the scene renderer after its dependencies have been created. */
export function setRenderCallback(callback) {
  renderCallback = callback;
  schedule();
}
