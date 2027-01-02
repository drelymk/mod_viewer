// Three.js scene composition and the WebGPU-native on-demand viewport renderer.

import * as THREE from 'three/webgpu';
import { ArcballControls } from 'three/addons/controls/ArcballControls.js';
import { createBackdropPrecompiler } from './backdrop-precompile.js';
import { deferBackgroundDraw } from './background-order.js';
import { createCameraFrame } from './camera-frame.js';
import { createCharacterShadowController } from './character-shadow-controller.js';
import { createCharacterLookTransition } from './character-look-transition.js';
import { createEnvironmentController } from './environment.js';
import { createKeyLightController } from './key-light-controller.js';
import {
  resetOutlineProjectionReference,
  updateOutlineLight,
  updateOutlineProjectionScale,
} from './outline-renderer.js';
import { holdRendering, keepRendering, requestRender, setRenderCallback } from './render-scheduler.js';
import { setCharacterShadowGeometryInvalidator, setCharacterShadowMapInvalidator } from './shadow-invalidation.js';
import { createViewportRenderPipeline } from './viewport-render-pipeline.js';
import { createViewGizmoController } from './view-gizmo-controller.js';
import { createViewerGrid } from './viewer-grid.js';
import { createPhysicsDragController } from './physics-drag-controller.js';
import { t } from '../i18n/index.js';
import { setMaxTextureDimension } from '../textures/gpu-limits.js';
import { waitForModelTextures } from '../mesh/mesh-factory.js';
import { setAnimationComputeRenderer, withAnimationGpuAccess } from '../mesh/deformation-gpu.js';
import { setFaceKeyLight, setViewerRimLook } from '../mesh/material-profile.js';
import { getCharacterLook, setCharacterLook as setLook } from '../mesh/character-lighting.js';
import { setWireframeBloomHandler } from './wireframe-bloom.js';

const container = document.getElementById('canvas-container');
const openButton = document.getElementById('open-btn');
const rendererError = document.getElementById('renderer-error');
let rendererStopped = false;

export const renderer = new THREE.WebGPURenderer({
  antialias: true,
  samples: 4,
  alpha: false,
});
// WebGPURenderer installs an automatic WebGL2 fallback callback. This
// application is intentionally WebGPU-only, so disable that private hook
// before init and verify the actual backend after init as a second guard.
renderer._getFallback = null;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.NoToneMapping;
renderer.toneMappingExposure = 1;
renderer.setClearColor(0x0d1117, 1);
renderer.setClearAlpha(1);
renderer.setPixelRatio(devicePixelRatio);
renderer.setSize(container.clientWidth, container.clientHeight);
container.appendChild(renderer.domElement);

function showRendererError(message) {
  rendererStopped = true;
  openButton.disabled = true;
  if (!rendererError) return;
  const detail = rendererError.querySelector('.renderer-error-detail');
  if (detail) detail.textContent = message;
  rendererError.classList.add('show');
}

function failRenderer(message) {
  if (rendererStopped) return;
  rendererStopped = true;
  showRendererError(message);
}

function rendererFailureMessage(error) {
  const detail = error?.message ? ` (${error.message})` : '';
  return t('renderer.failure', { detail });
}

async function initializeRenderer() {
  if (!globalThis.navigator?.gpu || typeof globalThis.navigator.gpu.requestAdapter !== 'function') {
    throw new Error('This browser does not expose navigator.gpu.');
  }
  const adapter = await globalThis.navigator.gpu.requestAdapter({
    powerPreference: 'high-performance',
    featureLevel: 'core',
  });
  if (!adapter) throw new Error('No WebGPU adapter is available.');
  const device = await adapter.requestDevice({
    requiredFeatures: ['texture-compression-bc'],
  });
  if (!device) throw new Error('The WebGPU device could not be created.');
  setMaxTextureDimension(device.limits?.maxTextureDimension2D);

  // WebGPUBackend accepts an application-owned device through its public
  // parameters object. Supplying the preflighted device keeps renderer.init()
  // from attempting an implicit backend choice.
  renderer.backend.parameters.device = device;
  await renderer.init();
  if (
    renderer.backend?.isWebGPUBackend !== true ||
    renderer.backend.compatibilityMode !== false ||
    renderer.samples !== 4
  ) {
    throw new Error('The renderer initialized with a non-WebGPU backend.');
  }
  return true;
}

export function isRendererAvailable() {
  return (
    !rendererStopped &&
    renderer.backend?.isWebGPUBackend === true &&
    renderer.backend.compatibilityMode === false &&
    renderer.samples === 4
  );
}

renderer.onDeviceLost = (info) => {
  failRenderer(
    t('renderer.deviceLost', {
      detail: info?.message || 'unknown reason',
    }),
  );
};
renderer.onError = (info) => {
  failRenderer(
    t('renderer.unrecoverable', {
      detail: info?.message || 'unknown error',
    }),
  );
};

export const scene = new THREE.Scene();
scene.background = new THREE.Color(0x0d1117);
const ambientLight = new THREE.AmbientLight(0xffffff, 0.55);
const hemisphereLight = new THREE.HemisphereLight(0xffffff, 0x30343f, 0.35);
scene.add(ambientLight, hemisphereLight);

// Manual and environment lighting share the directional key and its shadow.
const keyLight = new THREE.DirectionalLight(0xffffff, 1);
keyLight.position.set(5, 10, 7);
scene.add(keyLight, keyLight.target);
setFaceKeyLight(keyLight);

const grid = createViewerGrid();
scene.add(grid);

export const camera = new THREE.PerspectiveCamera(45, container.clientWidth / container.clientHeight, 0.001, 1000);
camera.position.set(0, 1, 3);

export const controls = new ArcballControls(camera, renderer.domElement, scene);
controls.target.set(0, 0, 0);
controls.enableAnimations = true;
controls.enableFocus = false;
// Keep wheel zoom anchored to the point under the cursor for model inspection.
controls.cursorZoom = true;
// Model-scaled clipping belongs to cameraFrame; Arcball must not overwrite it.
controls.adjustNearFar = false;
controls.setGizmosVisible(false);

const physicsDragController = createPhysicsDragController({
  canvas: renderer.domElement,
  camera,
  controls,
  onMotion: (detail) => window.dispatchEvent(new CustomEvent('mod-viewer-virtual-model-motion', { detail })),
  requestRender,
});

export function setPhysicsInteractionEnabled(enabled) {
  return physicsDragController.setEnabled(enabled);
}

// Fired on window whenever the shown environment preset (or its capture) changes;
// a selected preset shows only once it is prepared.
export const ENVIRONMENT_APPLIED_EVENT = 'mod-viewer-environment-applied';
// Before the environment, whose lawn shows the model's shadow as the floor does.
const characterShadowController = createCharacterShadowController({
  renderer,
  scene,
  light: keyLight,
  camera,
  grid,
  onGroundChange: (frame) => environmentController.setGround(frame),
});
const backdropPrecompiler = createBackdropPrecompiler({ renderer, camera });
const environmentController = createEnvironmentController({
  renderer,
  scene,
  ambientLight,
  hemisphereLight,
  lightTarget: keyLight.target,
  onVisualChange: requestRender,
  onPresetApplied: () => {
    applyEnvironmentLook();
    window.dispatchEvent(new Event(ENVIRONMENT_APPLIED_EVENT));
  },
  keepRendering,
  // The outdoor presets' lawn builds its shaders before it first shows.
  precompile: precompileObject,
  precompileBackdrop: backdropPrecompiler.backdrop,
  precompileCapture: backdropPrecompiler.capture,
  precompileMirror: warmMirrorPass,
  receiverShade: characterShadowController.receiverShade,
});
window.addEventListener('pagehide', (event) => {
  if (event.persisted) return;
  lookTransition.dispose();
  environmentController.dispose();
  backdropPrecompiler.dispose();
});
const keyLightController = createKeyLightController({
  scene,
  camera,
  renderer,
  controls,
  light: keyLight,
  onChange: requestRender,
});
let environmentLightPreference = false;
export const CHARACTER_LOOK_EVENT = 'mod-viewer-character-look-status';
const lookTransition = createCharacterLookTransition({
  neutralReady: () => environmentController.isNeutralCaptureReady(),
  async prepareNeutral(retry, isCurrent) {
    if (!(await rendererReady) || !isCurrent()) return false;
    return environmentController.prepareNeutralCapture(retry, isCurrent);
  },
  apply(look) {
    setLook(look);
    applyEnvironmentLook();
    requestRender();
  },
  onChange: () => window.dispatchEvent(new Event(CHARACTER_LOOK_EVENT)),
});

function syncCharacterLight() {
  const look = getCharacterLook();
  const neutral = look === 'inspection' || look === 'anime-studio';
  const synced = environmentLightPreference && !neutral;
  const scale =
    look === 'classic' ? 1 : look === 'inspection' ? 0.9 : look === 'anime-studio' ? 0.88 : synced ? 0.72 : 0.9;
  keyLightController.setIntensityScale(scale);
  keyLightController.setEnvironmentLight(synced, getEnvironmentPreset().keyDirection);
  environmentController.setCharacterLook(look, synced);
}

// Update the key alongside the shown backdrop and floor shadow.
function applyEnvironmentLook() {
  const preset = environmentController.getPreset();
  const neutral = ['inspection', 'anime-studio'].includes(getCharacterLook());
  setViewerRimLook(neutral ? getNeutralRim() : preset.rim);
  keyLight.color.setRGB(...(neutral ? [1, 1, 1] : preset.keyColor));
  syncCharacterLight();
  const look = getCharacterLook();
  const ratio = neutral ? 1.5 : look === 'environment-matched' ? (environmentLightPreference ? 0.9 : 1.1) : 1;
  characterShadowController.setShade(
    look === 'classic' ? preset.shadowShade : preset.shadowShade.map((shade) => shade / (shade + (1 - shade) * ratio)),
  );
}
function getNeutralRim() {
  return environmentController.getNeutralRim();
}
applyEnvironmentLook();

const viewportRenderPipeline = createViewportRenderPipeline({
  renderer,
  scene,
  camera,
});
setWireframeBloomHandler(setBloomSuppressedByWireframe);
setCharacterShadowMapInvalidator(({ request = true } = {}) => {
  characterShadowController.invalidateMap();
  if (request) requestRender();
});
setCharacterShadowGeometryInvalidator(({ request = true } = {}) => {
  characterShadowController.invalidateGeometry();
  if (request) requestRender();
});
const viewGizmoController = createViewGizmoController({
  camera,
  controls,
  element: document.getElementById('view-gizmo'),
  onChange: requestRender,
});
const cameraFrame = createCameraFrame({
  camera,
  renderer,
  controls,
  grid,
  cancelViewSnap: viewGizmoController.cancelSnap,
  onModelFit: keyLightController.rebase,
  onOrientationChanged: (detail) => {
    if (typeof window === 'undefined') return;
    window.dispatchEvent(
      new CustomEvent('mod-viewer-model-orientation-changed', {
        detail,
      }),
    );
  },
});

new ResizeObserver(() => {
  cameraFrame.resize(container.clientWidth, container.clientHeight);
  requestRender();
}).observe(container);

let renderCount = 0;

function renderFrame() {
  if (rendererStopped || !renderer.hasInitialized() || renderer.backend?.isWebGPUBackend !== true) return;
  const snapActive = viewGizmoController.updateSnap();
  keyLightController.update();
  characterShadowController.update();
  cameraFrame.updateViewport();
  cameraFrame.updateClipping();
  updateOutlineLight(keyLight, camera);
  updateOutlineProjectionScale(camera, controls.target, renderer.domElement.clientHeight, renderer.getPixelRatio());
  viewGizmoController.updateAxes();
  withAnimationGpuAccess(() => viewportRenderPipeline.render());
  renderCount += 1;
  if (snapActive) requestRender();
}

setRenderCallback(renderFrame);
controls.addEventListener('change', requestRender);

export const rendererReady = initializeRenderer()
  .then(() => {
    if (!isRendererAvailable()) {
      throw new Error('The renderer is not using the required WebGPU core backend.');
    }
    // Before the first frame, so the backdrop's pipeline is built depth-tested.
    deferBackgroundDraw(renderer, scene);
    // Deferred GPU deformations bind their buffers after the requesting frame.
    setAnimationComputeRenderer(renderer, {
      onFlush: () => invalidateCharacterShadowGeometry(),
      precompile: precompileObject,
    });
    requestRender();
    openButton.disabled = !isRendererAvailable();
    void environmentController.prepare().catch((error) => {
      // Optional IBL must not make renderer startup unusable.
      console.debug('Environment preparation failed; using baseline lighting.', error);
    });
    return true;
  })
  .catch((error) => {
    showRendererError(rendererFailureMessage(error));
    return false;
  });

/**
 * Select an environment preset; false for an unknown one. It shows (with its look)
 * at once when prepared, otherwise once it is prepared in the background.
 */
export function setEnvironmentPreset(id) {
  return environmentController.setPreset(id);
}

/** The shown environment preset. */
export function getEnvironmentPreset() {
  return environmentController.getPreset();
}

/** Keep moving environment scenery (lawn, water) in motion when nothing else draws frames. */
export function setAmbientMotion(enabled) {
  environmentController.setAmbientMotion(enabled);
}

export function getEnvironmentDebugState() {
  return environmentController.getDebugState();
}

export function toggleGrid() {
  grid.visible = !grid.visible;
  const button = document.getElementById('grid-btn');
  button.classList.toggle('off', !grid.visible);
  button.setAttribute('aria-pressed', String(grid.visible));
  button.setAttribute('aria-label', `Grid visibility: ${grid.visible ? 'on' : 'off'}`);
  requestRender();
}

export function toggleTrackballGizmo() {
  viewGizmoController.toggle();
}

export function setKeyLightIntensity(value) {
  const changed = keyLightController.setIntensity(value);
  if (changed) requestRender();
  return changed;
}

export function getKeyLightIntensity() {
  return keyLightController.getIntensity();
}

export function isEnvironmentLightEnabled() {
  return environmentLightPreference;
}

export function setEnvironmentLight(enabled) {
  environmentLightPreference = enabled === true;
  applyEnvironmentLook();
}

export function getCharacterLightingState() {
  return lookTransition.getState();
}

export function setCharacterLightingLook(look, retry = false) {
  return lookTransition.request(look, retry);
}

export function frameView(meshes = [], direction = null, targetYOffset = 0) {
  cameraFrame.frameView(meshes, direction, targetYOffset);
  resetOutlineProjectionReference(camera, controls.target);
  requestRender();
}

export function resetView() {
  const reset = cameraFrame.resetView();
  const restoredMeshes = reset?.meshes || [];
  resetOutlineProjectionReference(camera, controls.target);
  // Reset and quarter turns re-seat the model, so the floor re-anchors;
  // other transforms keep the floor locked from load.
  characterShadowController.reanchorGround();
  notifyModelTransformChanged(restoredMeshes, 'reset-view', reset?.translationDeltaWorld || null);
  requestRender();
}

export function getModelTransformState() {
  return cameraFrame.getModelTransformState();
}

function translationArray(delta) {
  if (!delta) return null;
  const values = delta.isVector3
    ? [delta.x, delta.y, delta.z]
    : Array.isArray(delta)
      ? delta
      : [delta.x, delta.y, delta.z];
  if (values.length < 3) return null;
  const normalized = values.slice(0, 3).map(Number);
  return normalized.every(Number.isFinite) ? normalized : null;
}

function kinematicsPayload(kinematics) {
  const velocity = translationArray(kinematics?.linearVelocityWorld);
  return velocity ? { linearVelocityWorld: velocity } : null;
}

function modelTransformPayload(value) {
  const state = value || cameraFrame.getModelTransformState();
  const orientation = state?.orientation;
  const translation = state?.translation;
  if (!orientation || !translation) return null;
  const orientationValues = orientation.isQuaternion
    ? [orientation.x, orientation.y, orientation.z, orientation.w]
    : orientation;
  const translationValues = translation.isVector3 ? [translation.x, translation.y, translation.z] : translation;
  const normalizedOrientation = orientationValues?.slice?.(0, 4).map(Number);
  const normalizedTranslation = translationValues?.slice?.(0, 3).map(Number);
  if (
    normalizedOrientation?.length !== 4 ||
    !normalizedOrientation.every(Number.isFinite) ||
    normalizedTranslation?.length !== 3 ||
    !normalizedTranslation.every(Number.isFinite)
  )
    return null;
  return {
    orientation: normalizedOrientation,
    translation: normalizedTranslation,
  };
}

function notifyModelTransformChanged(meshes, reason, translationDeltaWorld = null, kinematics = null) {
  if (!meshes?.length || typeof window === 'undefined') return;
  const detail = {
    meshes,
    reason,
    translationDeltaWorld: translationArray(translationDeltaWorld),
    modelTransform: modelTransformPayload(),
  };
  const normalizedKinematics = kinematicsPayload(kinematics);
  if (normalizedKinematics) detail.kinematics = normalizedKinematics;
  window.dispatchEvent(
    new CustomEvent('mod-viewer-model-transform-changed', {
      detail,
    }),
  );
}

export function translateModel(meshes = [], delta, options = {}) {
  const changedMeshes = cameraFrame.translateModel(meshes, delta);
  const deltaWorld = translationArray(delta);
  const kinematics = kinematicsPayload(options?.kinematics);
  const eventMeshes = changedMeshes.length ? changedMeshes : meshes;
  if (!deltaWorld || !Array.isArray(eventMeshes) || !eventMeshes.length || (!changedMeshes.length && !kinematics))
    return [];
  if (changedMeshes.length) {
    characterShadowController.invalidateGeometry();
  }
  notifyModelTransformChanged(eventMeshes, 'translate', deltaWorld, kinematics);
  requestRender();
  return changedMeshes;
}

export function adoptModelMeshes(meshes = []) {
  const adopted = cameraFrame.adoptModelMeshes(meshes);
  characterShadowController.adoptMeshes(meshes);
  requestRender();
  return adopted;
}

export function fitTo(meshes, options) {
  cameraFrame.fitTo(meshes, options);
  if (!options?.preserveCamera) {
    resetOutlineProjectionReference(camera, controls.target);
  }
  characterShadowController.setMeshes(meshes);
  requestRender();
}

export function forgetModelMeshes(meshes = []) {
  cameraFrame.forgetModelMeshes(meshes);
  characterShadowController.forgetMeshes(meshes);
  requestRender();
}

export function resetModelOrientation(options) {
  cameraFrame.resetModelOrientation(options);
}

export function resetEmptyViewport() {
  cameraFrame.resetEmptyView();
  resetOutlineProjectionReference(camera, controls.target);
  requestRender();
}

export function resetCharacterShadows() {
  characterShadowController.reset();
  viewportRenderPipeline.setBloomAvailable(false);
}

/** Seat the shared floor on an applied clip's ground; null restores the rest base. */
export function setCharacterGroundAnchor(anchor, { request = true } = {}) {
  characterShadowController.setGroundAnchor(anchor);
  if (request) requestRender();
}

export function invalidateCharacterShadowGeometry({ request = true } = {}) {
  characterShadowController.invalidateGeometry();
  if (request) requestRender();
}

export function invalidateCharacterShadowVisibility({ request = true } = {}) {
  characterShadowController.invalidateVisibility();
  if (request) requestRender();
}

export function invalidateCharacterShadowMap({ request = true } = {}) {
  characterShadowController.invalidateMap();
  if (request) requestRender();
}

export function invalidateCharacterShadowFit({ request = true } = {}) {
  characterShadowController.invalidateVisibility();
  if (request) requestRender();
}

export function getCharacterShadowDebugState() {
  return characterShadowController.getDebugState();
}

export function getViewportRenderPipelineDebugState() {
  return viewportRenderPipeline.getDebugState();
}

export function setBloomEnabled(value) {
  const changed = viewportRenderPipeline.setBloomEnabled(value);
  if (changed) requestRender();
  return changed;
}

export function setBloomAvailable(value) {
  const changed = viewportRenderPipeline.setBloomAvailable(value);
  if (changed) requestRender();
  return changed;
}

export function getBloomEnabled() {
  return viewportRenderPipeline.getBloomEnabled();
}

export function setBloomSuppressedByWireframe(value) {
  viewportRenderPipeline.setBloomSuppressedByWireframe(value);
  requestRender();
}

export function setBloomSuppressedByDebug(value) {
  viewportRenderPipeline.setBloomSuppressedByDebug(value);
  requestRender();
}

export function rotateModelQuarterTurn(meshes = []) {
  const changedMeshes = cameraFrame.rotateModelQuarterTurn(meshes);
  characterShadowController.reanchorGround();
  notifyModelTransformChanged(changedMeshes, 'rotate-y');
  requestRender();
}

export function rotateModelHorizontalQuarterTurn(meshes = []) {
  const changedMeshes = cameraFrame.rotateModelHorizontalQuarterTurn(meshes);
  characterShadowController.reanchorGround();
  notifyModelTransformChanged(changedMeshes, 'rotate-x');
  requestRender();
}

// Build one object's shaders and pipelines without drawing it. `layersMask` is the
// mask it will render with; a held object is projected under it only for the
// synchronous start of compileAsync, which then builds nodes in yielding steps. The
// mirror floor's reflection pass has its own shaders, so it is warmed too while shown.
export async function precompileObject(object, layersMask = object.layers.mask) {
  if (!isRendererAvailable()) return;
  const previous = object.layers.mask;
  object.layers.mask = layersMask;
  const pending = [];
  try {
    pending.push(renderer.compileAsync(object, camera, scene));
    pending.push(environmentController.compileReflection(object, camera));
  } finally {
    object.layers.mask = previous;
  }
  await Promise.all(pending);
}

// Wait for requested textures, then precompile each [object, layers mask] entry so
// it first appears textured and without a shader-build stall.
export async function prepareToDraw(entries, isCurrent) {
  await waitForModelTextures(isCurrent);
  // One at a time: these warm while the viewport keeps drawing, and concurrent
  // compiles would pack several shader builds between two frames.
  for (const [object, mask] of entries) {
    if (!isCurrent()) return;
    if (object.isMesh && mask) await precompileObject(object, mask);
  }
}

// A newly displayed model's first frame would build every visible part's shaders
// synchronously in each pass (one long stall). Hold viewport frames while the main
// pass builds in yielding steps; the bound keeps a lost device from freezing the
// viewport. The mirror floor's reflection pass shows nothing until its own shaders
// are built after that first frame, so it neither delays the model nor stalls it.
const MODEL_WARMUP_LIMIT_MS = 4000;
const warmupLimit = () => new Promise((resolve) => setTimeout(resolve, MODEL_WARMUP_LIMIT_MS));
export async function warmModelShaders(meshes) {
  if (!isRendererAvailable()) return;
  const visible = meshes.filter((mesh) => mesh.visible);
  const releaseReflection = environmentController.holdReflection();
  const release = holdRendering();
  try {
    const warm = Promise.all(visible.map((mesh) => renderer.compileAsync(mesh, camera, scene))).catch(
      // The first frame builds whatever could not be precompiled.
      (error) => console.warn('Could not prepare model shaders:', error),
    );
    await Promise.race([warm, warmupLimit()]);
  } finally {
    release();
  }
  void warmReflection(visible).finally(() => {
    releaseReflection();
    requestRender();
  });
}

// Build `meshes`' mirror-pass shaders, bounded like the main-pass warm-up.
function compileReflections(meshes) {
  const warm = Promise.all(meshes.map((mesh) => environmentController.compileReflection(mesh, camera)));
  return Promise.race([warm, warmupLimit()]);
}

// Entering a mirror backdrop: build the shown model's mirror-pass shaders, which a
// model shown under another backdrop has not; null when there is no model.
function warmMirrorPass() {
  const meshes = characterShadowController.getVisibleMeshes();
  return meshes.length && isRendererAvailable() ? compileReflections(meshes) : null;
}

async function warmReflection(meshes) {
  // Wait for the first model frame so the reflection builds never sit in front of it.
  await new Promise((resolve) => requestAnimationFrame(() => resolve()));
  await compileReflections(meshes).catch((error) =>
    console.warn('Could not prepare mirror reflection shaders:', error),
  );
}

export function getRenderCount() {
  return renderCount;
}
