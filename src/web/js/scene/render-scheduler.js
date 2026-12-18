// Coalesced on-demand viewport rendering.

let renderCallback = null;
let dirty = false;
let frameId = null;
let holds = 0;
let keeps = 0;
let lastRender = -Infinity;
// A lease draws a frame only once none has drawn for this long, so playback, which
// already draws at least as often, gets no extra frames. The gap stays within the wind
// clock's step, so kept scenery moves at full speed. The tolerance absorbs jitter.
const KEPT_INTERVAL = 1000 / 30 - 2;

function schedule() {
  if (frameId !== null || !renderCallback || holds) return;
  frameId = requestAnimationFrame((now) => {
    frameId = null;
    // A frame requested before a hold began waits for its release.
    if (!renderCallback || holds) return;
    if (dirty || (keeps && now - lastRender >= KEPT_INTERVAL)) {
      dirty = false;
      lastRender = now;
      renderCallback();
    }
    if (dirty || keeps) schedule();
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
    if (!holds && (dirty || keeps)) schedule();
  };
}

/** Keep frames drawing, 30 a second when nothing else draws (a hold still pauses them),
 * until the returned release is called; leases nest, and releasing twice is harmless.
 * For scenery that moves on its own. */
export function keepRendering() {
  keeps += 1;
  schedule();
  let released = false;
  return () => {
    if (released) return;
    released = true;
    keeps -= 1;
  };
}

/** Install the scene renderer after its dependencies have been created. */
export function setRenderCallback(callback) {
  renderCallback = callback;
  schedule();
}
