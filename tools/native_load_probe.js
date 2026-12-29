async function measureNativeLoad(path) {
  try {
    const viewer = window.modViewer;
    const { waitForModelTextures } = await import('/js/mesh/mesh-factory.js');
    window.__modViewerBenchmark = { enabled: true };
    const loading = document.getElementById('loading');
    let previous = viewer.getRenderCount();
    const pending = viewer.switchMod(path);
    const frame = new Promise((resolve) => {
      function observe() {
        if (document.getElementById('dialog-message')?.getClientRects().length) {
          window.__nativeResult = { error: document.getElementById('dialog-message').textContent };
          return;
        }
        if (!viewer.activeMeshes.length) previous = viewer.getRenderCount();
        if (viewer.activeMeshes.length && !loading.classList.contains('show') && viewer.getRenderCount() > previous) {
          resolve(performance.now());
          return;
        }
        requestAnimationFrame(observe);
      }
      requestAnimationFrame(observe);
    });
    if (!(await pending)) throw new Error('Mod switch failed');
    const textures = waitForModelTextures(() => true).then(() => performance.now());
    const [visible, settled] = await Promise.all([frame, textures]);
    const timing = viewer.getLoadBenchmark();
    window.__nativeResult = {
      ...timing,
      first_model_frame_seconds: (visible - timing.started) / 1000,
      textures_settled_seconds: (settled - timing.started) / 1000,
    };
  } catch (error) {
    window.__nativeResult = { error: String(error) };
  }
}
