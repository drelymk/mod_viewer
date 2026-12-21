// Draw a scene's node backdrop after the opaque geometry that writes depth.
//
// three draws a node background first, over every pixel, with depth testing
// off. The viewer's backdrops (scattering sky, clouds, procedural floors, the
// mirror) are the most expensive shading in the frame, and the model covers
// much of it. Drawn after the depth writers instead, depth-tested at the far
// plane where three already places the background sphere, it shades only the
// pixels nothing covers. Opaque items that write no depth (outline hulls,
// overlays) still draw after it: it would otherwise paint over them wherever
// they cover nothing else.

const deferredScenes = new WeakMap();

/**
 * Defer `scene`'s backdrop on `renderer` (after renderer.init()). Staging scenes
 * that precompile backdrops are deferred too, so their pipelines match the viewer's.
 */
export function deferBackgroundDraw(renderer, scene) {
  const background = renderer._background;
  if (!background) throw new Error('deferBackgroundDraw needs an initialized renderer.');
  let scenes = deferredScenes.get(renderer);
  if (scenes) {
    scenes.add(scene);
    return;
  }
  scenes = new WeakSet([scene]);
  deferredScenes.set(renderer, scenes);
  const update = background.update;
  background.update = function (target, renderList, renderContext) {
    const result = update.call(this, target, renderList, renderContext);
    if (!scenes.has(target)) return result;
    const mesh = this.get(target).backgroundMesh;
    const opaque = renderList.opaque;
    if (mesh && opaque[0]?.object === mesh) {
      if (!mesh.material.depthTest) {
        mesh.material.depthTest = true;
        mesh.material.needsUpdate = true;
      }
      const [item] = opaque.splice(0, 1);
      const index = opaque.findIndex(({ material }) => !material.depthWrite || !material.depthTest);
      opaque.splice(index < 0 ? opaque.length : index, 0, item);
    }
    return result;
  };
}
