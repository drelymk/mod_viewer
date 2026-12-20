// Only emission bloom needs a second pass. All other modes render directly.
import * as THREE from 'three/webgpu';
import { emissive, mrt, output, pass } from 'three/tsl';
import { bloom } from 'three/addons/tsl/display/BloomNode.js';

const BLOOM_STRENGTH = 0.35;
const BLOOM_RADIUS = 0.2;
const BLOOM_THRESHOLD = 0;
const BLOOM_RESOLUTION_SCALE = 0.5;
let nextPipelineId = 0;

/** Create the one viewport render pipeline used by the scene renderer. */
export function createViewportRenderPipeline({ renderer, scene, camera }) {
  const renderPipeline = new THREE.RenderPipeline(renderer);
  const pipelineId = ++nextPipelineId;
  const syncCameraCoordinateSystem = () => {
    if (camera.coordinateSystem !== renderer.coordinateSystem) {
      camera.coordinateSystem = renderer.coordinateSystem;
      camera.updateProjectionMatrix();
    }
  };
  const bloomScenePass = pass(scene, camera);
  bloomScenePass.name = 'Viewport emission beauty pass';
  bloomScenePass.setMRT(mrt({ output, emissive }));
  const bloomPass = bloom(bloomScenePass.getTextureNode('emissive'), BLOOM_STRENGTH, BLOOM_RADIUS, BLOOM_THRESHOLD);
  bloomPass.setResolutionScale(BLOOM_RESOLUTION_SCALE);
  renderPipeline.outputNode = bloomScenePass.getTextureNode('output').add(bloomPass);

  let meshes = [];
  let bloomEnabled = false;
  let bloomAvailable = false;
  let bloomSuppressedByWireframe = false;
  let bloomSuppressedByDebug = false;
  let renderCount = 0;
  let directRenderCount = 0;
  let bloomOnlyRenderCount = 0;
  const shouldRenderBloom = () =>
    bloomEnabled && bloomAvailable && !bloomSuppressedByWireframe && !bloomSuppressedByDebug;
  const renderMode = () => (shouldRenderBloom() ? 'bloom' : 'direct');
  function setMeshes(nextMeshes = []) {
    meshes = [...new Set(nextMeshes.filter(Boolean))];
  }
  function adoptMeshes(nextMeshes = []) {
    const known = new Set(meshes);
    const added = nextMeshes.filter((mesh) => mesh && !known.has(mesh));
    if (added.length) meshes.push(...added);
    return added;
  }
  function forgetMeshes(nextMeshes = []) {
    const removed = new Set(nextMeshes);
    meshes = meshes.filter((mesh) => !removed.has(mesh));
  }
  function reset() {
    meshes = [];
    bloomAvailable = false;
  }
  function setBloomEnabled(value) {
    const next = value === true;
    const changed = next !== bloomEnabled;
    bloomEnabled = next;
    return changed;
  }
  function setBloomAvailable(value) {
    const next = value === true;
    const changed = next !== bloomAvailable;
    bloomAvailable = next;
    return changed;
  }
  function setBloomSuppressedByWireframe(value) {
    bloomSuppressedByWireframe = !!value;
  }
  function setBloomSuppressedByDebug(value) {
    bloomSuppressedByDebug = !!value;
  }
  function render() {
    const mode = renderMode();
    syncCameraCoordinateSystem();
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.NoToneMapping;
    try {
      if (mode === 'direct') {
        renderer.render(scene, camera);
        directRenderCount += 1;
      } else {
        renderPipeline.render();
        bloomOnlyRenderCount += 1;
      }
    } finally {
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      renderer.toneMapping = THREE.NoToneMapping;
    }
    renderCount += 1;
  }
  function getDebugState() {
    return {
      bloomEnabled,
      bloomAvailable,
      bloomEffective: shouldRenderBloom(),
      bloomSuppressedByWireframe,
      bloomSuppressedByDebug,
      bloomStrength: BLOOM_STRENGTH,
      bloomRadius: BLOOM_RADIUS,
      bloomThreshold: BLOOM_THRESHOLD,
      bloomResolutionScale: bloomPass.getResolutionScale(),
      activeRenderMode: renderMode(),
      pipelineId,
      renderCount,
      directRenderCount,
      bloomOnlyRenderCount,
      pipelineNeedsUpdate: renderPipeline.needsUpdate,
      hasRenderPipeline: !!renderPipeline,
      hasBloom: !!bloomPass,
      beautyCameraIsSource: bloomScenePass.camera === camera,
      cameraCoordinateSystem: camera.coordinateSystem,
      rendererCoordinateSystem: renderer.coordinateSystem,
    };
  }
  function dispose() {
    bloomPass.dispose?.();
    renderPipeline.dispose?.();
    bloomScenePass.renderTarget?.dispose?.();
  }
  return {
    render,
    setMeshes,
    adoptMeshes,
    forgetMeshes,
    getMeshes: () => [...meshes],
    reset,
    getBloomEnabled: () => bloomEnabled,
    setBloomEnabled,
    setBloomAvailable,
    setBloomSuppressedByWireframe,
    setBloomSuppressedByDebug,
    getDebugState,
    dispose,
  };
}
