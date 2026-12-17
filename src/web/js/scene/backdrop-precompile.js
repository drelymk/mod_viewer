// Build environment backdrops' and sky captures' pipelines off the frame path.
//
// A backdrop's first frame would build its pipeline synchronously, and the
// scattering skies take seconds of GPU compilation, during which no frame
// presents. Each backdrop instead compiles asynchronously in a staging scene of
// its own, drawn the way the viewer draws backdrops (`background-order.js`).
// Pipelines depend on generated code, material state and attachment formats, not
// on the scene, so the viewer's backdrop finds the staged pipeline when it is
// shown; the staging scene keeps it cached for later visits. Sky captures compile
// the same way for PMREMGenerator.fromScene()'s attachments, so a capture only draws.
//
// These cover the viewer's direct main pass (AO and bloom render through their
// own targets), as model precompiles do.

import * as THREE from 'three/webgpu';
import { deferBackgroundDraw } from './background-order.js';

// PMREMGenerator.fromScene() draws into a half-float RGBA target with depth; a small
// target with the same attachments stands in for it.
const CAPTURE_ATTACHMENTS = Object.freeze({
  type: THREE.HalfFloatType,
  format: THREE.RGBAFormat,
  colorSpace: THREE.LinearSRGBColorSpace,
  depthBuffer: true,
  generateMipmaps: false,
});

/** Precompile backdrops for `camera`'s main pass and sky captures on `renderer`. */
export function createBackdropPrecompiler({ renderer, camera }) {
  const stages = new Map();
  const functionGeometry = new THREE.PlaneGeometry();
  let captureTarget = null;

  /** Build `node`'s backdrop pipeline; resolves once it is built. */
  async function backdrop(node) {
    let entry = stages.get(node);
    if (!entry) {
      const stage = new THREE.Scene();
      stage.backgroundNode = node;
      deferBackgroundDraw(renderer, stage);
      entry = { stage, functions: buildFunctions(node, stage) };
      stages.set(node, entry);
      node.addEventListener('dispose', () => stages.delete(node));
    }
    await entry.functions;
    return renderer.compileAsync(entry.stage, camera);
  }

  // three caches each layout function's code on the backend the first time a shader
  // uses it, and that first shader declares the functions in another order than
  // every later one. A throwaway build, which creates no pipeline, takes that first
  // use, so the staged pipeline's code matches the shown backdrop's.
  async function buildFunctions(node, stage) {
    const material = new THREE.MeshBasicNodeMaterial();
    material.lights = false;
    material.fog = false;
    material.colorNode = node;
    try {
      const builder = renderer.backend.createNodeBuilder(new THREE.Mesh(functionGeometry, material), renderer);
      builder.scene = stage;
      builder.camera = camera;
      builder.material = material;
      builder.context.material = material;
      builder.lightsNode = renderer.lighting.getNode(stage);
      await builder.buildAsync();
    } catch (error) {
      // The staged build then takes the first use; only its pipeline is wasted.
      console.debug('Backdrop functions could not be prepared.', error);
    } finally {
      material.dispose();
    }
  }

  /** Build `captureScene`'s pipelines for a PMREM capture between `near` and `far`. */
  function capture(captureScene, near, far) {
    captureTarget ||= new THREE.RenderTarget(16, 16, CAPTURE_ATTACHMENTS);
    const cubeCamera = new THREE.PerspectiveCamera(90, 1, near, far);
    // Only compileAsync's synchronous start reads the target; it then builds in steps.
    const state = THREE.RendererUtils.saveRendererState(renderer);
    try {
      renderer.setMRT(null);
      renderer.setRenderTarget(captureTarget);
      return renderer.compileAsync(captureScene, cubeCamera);
    } finally {
      THREE.RendererUtils.restoreRendererState(renderer, state);
    }
  }

  function dispose() {
    stages.clear();
    functionGeometry.dispose();
    captureTarget?.dispose();
    captureTarget = null;
  }

  return { backdrop, capture, dispose };
}
