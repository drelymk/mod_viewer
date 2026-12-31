// Shared WebGPU/TSL inverted-hull silhouette outlines.

import * as THREE from 'three/webgpu';
import {
  cameraProjectionMatrix,
  mix,
  normalViewGeometry,
  positionView,
  smoothstep,
  uniform,
  vec3,
  vec4,
} from 'three/tsl';
import { lighting } from '../mesh/character-lighting.js';
import { requestRender } from './render-scheduler.js';

const REFERENCE_OUTLINE_WIDTH_PIXELS = 0.75;
const MIN_OUTLINE_WIDTH_PIXELS = 0.5;
const MAX_OUTLINE_WIDTH_PIXELS = 1.5;
const outlineScalePerDepthNode = uniform(0);
const outlineViewDepth = positionView.z.negate().max(0.000001);
const outlineWidthView = outlineViewDepth.mul(outlineScalePerDepthNode);
// Keep vertex depth; the raster depth bias below also covers sloped surfaces.
const outlineNormalView = vec3(normalViewGeometry.xy, 0);
const selectionScalePerDepth = uniform(0);

function createOutlineMaterial(color, width = outlineWidthView) {
  const material = new THREE.MeshBasicNodeMaterial({
    color,
    side: THREE.BackSide,
    depthTest: true,
    // Equal-depth backfaces are already visible on the two-sided surface.
    depthFunc: THREE.LessDepth,
    depthWrite: false,
    // Screen-space expansion shifts a sloped triangle's interpolated depth.
    // Cover the maximum pixel displacement in both axes, plus rounding at
    // equal depth, so the hull cannot paint over its own two-sided surface.
    polygonOffset: true,
    polygonOffsetFactor: 2 * MAX_OUTLINE_WIDTH_PIXELS,
    polygonOffsetUnits: 1,
  });
  material.toneMapped = false;
  const displaced = positionView.add(outlineNormalView.mul(width));
  material.vertexNode = cameraProjectionMatrix.mul(vec4(displaced, 1));
  return material;
}

function authoredOutline({ object }) {
  const state = object.parent?.material?.userData?.gameMaterial;
  return state?.appearanceEnabled?.value && state.bindings.diffuse.enabledNode.value
    ? state.surface.material_outline
    : null;
}

const widthMultiplier = uniform(1).onObjectUpdate((frame) => authoredOutline(frame)?.width ?? 1);
const outlineMaterial = createOutlineMaterial(0x111318, outlineWidthView.mul(widthMultiplier));
const keyView = uniform(new THREE.Vector3());
const keyTint = uniform(new THREE.Color(0));
const litEdge = smoothstep(-0.25, 0.85, normalViewGeometry.dot(keyView));
const authoredInk = new THREE.Color();
const ink = uniform(new THREE.Color()).onObjectUpdate((frame, node) => {
  const config = authoredOutline(frame);
  const value = node.value.copy(outlineMaterial.color);
  if (config) value.lerp(authoredInk.fromArray(config.tint), config.intensity);
  return value;
});
outlineMaterial.colorNode = mix(ink, ink.mul(0.5).add(keyTint.mul(litEdge)), lighting.studioShading);

export function updateOutlineLight(light, camera) {
  keyView.value.subVectors(light.position, light.target.position).transformDirection(camera.matrixWorldInverse);
  keyTint.value.copy(light.color).multiplyScalar(0.095 * light.intensity);
}

const selectionOutlineMaterial = createOutlineMaterial(0xffd60a, outlineViewDepth.mul(selectionScalePerDepth));

const attachedOutlines = new Set();
let outlinesEnabled = false;
let suppressedByWireframe = false;
let suppressedByDebug = false;
let outlineViewportHeight = 0;
let outlineEffectiveFov = 0;
let outlineEffectiveWidthPixels = REFERENCE_OUTLINE_WIDTH_PIXELS;
let outlineProjectionSpan = 0;
let outlineReferenceProjectionSpan = 0;
let outlineProjectionRatio = 1;

function syncOutlineVisibility() {
  attachedOutlines.forEach(syncOutline);
}

/**
 * An inverted hull relies on its owner's own surface hiding the hull's inner back faces in depth. A blended
 * part draws after the opaque pass, so that surface never hides them and the hull paints the see-through
 * areas black. Its transparency comes from mesh state that survives material rebuilds, so it is stable.
 */
function seeThroughOwner(outline) {
  const material = outline.parent?.material;
  return material?.transparent === true || material?.userData?.gameMaterial?.blend?.cutoff != null;
}

function syncOutline(outline) {
  const selected = outline.userData.selectionSelected === true;
  outline.material = selected ? selectionOutlineMaterial : outlineMaterial;
  const allowed = !suppressedByWireframe && !suppressedByDebug;
  outline.visible = allowed && (selected || (outlinesEnabled && !seeThroughOwner(outline)));
}

/** Attach one outline child while retaining the base mesh's exact geometry. */
export function attachOutline(mesh) {
  if (!mesh?.isMesh) return null;
  const existing = mesh.userData?.viewerOutline;
  if (existing) {
    syncOutlineVisibility();
    return existing;
  }

  const outline = new THREE.Mesh(mesh.geometry, outlineMaterial);
  outline.name = `${mesh.name || 'mesh'}-viewer-outline`;
  outline.renderOrder = 1;
  outline.userData.isViewerOutline = true;
  outline.userData.selectionSelected = false;
  outline.raycast = () => {};
  mesh.add(outline);
  mesh.userData.viewerOutline = outline;
  attachedOutlines.add(outline);
  syncOutline(outline);
  return outline;
}

/** Show selection on the existing inverted hull without changing the surface. */
export function setMeshSelectionOutline(mesh, selected) {
  const outline = mesh?.userData?.viewerOutline;
  if (!outline) return false;
  outline.userData.selectionSelected = selected === true;
  syncOutline(outline);
  return true;
}

/** Remove the child reference without disposing shared geometry or material. */
export function detachOutline(mesh) {
  const outline = mesh?.userData?.viewerOutline;
  if (!outline) return null;
  mesh.remove(outline);
  // The shared material is never disposed, so only this event releases the
  // renderer's cached RenderObject (and the geometry it retains).
  outline.dispatchEvent({ type: 'dispose' });
  attachedOutlines.delete(outline);
  delete mesh.userData.viewerOutline;
  return outline;
}

export function setOutlinesEnabled(value) {
  outlinesEnabled = value === undefined ? !outlinesEnabled : !!value;
  syncOutlineVisibility();
  requestRender();
  return outlinesEnabled;
}

export function isOutlineEnabled() {
  return outlinesEnabled;
}

export function setOutlineSuppressedByWireframe(value) {
  suppressedByWireframe = !!value;
  syncOutlineVisibility();
  requestRender();
}

export function setOutlineSuppressedByDebug(value) {
  suppressedByDebug = !!value;
  syncOutlineVisibility();
  requestRender();
}

function effectiveFovRadians(camera) {
  const effectiveFov = typeof camera?.getEffectiveFOV === 'function' ? camera.getEffectiveFOV() : camera?.fov;
  const fovDegrees = Number(effectiveFov);
  if (!Number.isFinite(fovDegrees) || fovDegrees <= 0 || fovDegrees >= 180) return null;
  return {
    degrees: fovDegrees,
    radians: THREE.MathUtils.degToRad(fovDegrees),
  };
}

function projectionSpan(camera, target, fovRadians) {
  if (!camera?.position || !target) return 0;
  const distance = camera?.position?.distanceTo(target);
  const span = distance * Math.tan(fovRadians / 2);
  return Number.isFinite(span) && span > 0 ? span : 0;
}

/** Capture the fitted camera projection without changing it during Arcball zoom. */
export function resetOutlineProjectionReference(camera, target) {
  const fov = effectiveFovRadians(camera);
  outlineReferenceProjectionSpan = fov ? projectionSpan(camera, target, fov.radians) : 0;
  return outlineReferenceProjectionSpan;
}

/** Update the shared view-space extrusion scale from camera projection and CSS viewport. */
export function updateOutlineProjectionScale(camera, target, viewportHeight, pixelRatio = 1) {
  const height = Number(viewportHeight);
  const fov = effectiveFovRadians(camera);
  const currentSpan = fov ? projectionSpan(camera, target, fov.radians) : 0;
  if (!camera || !Number.isFinite(height) || height <= 0 || !fov || currentSpan <= 0) {
    outlineScalePerDepthNode.value = 0;
    selectionScalePerDepth.value = 0;
    outlineViewportHeight = 0;
    outlineEffectiveFov = 0;
    outlineEffectiveWidthPixels = 0;
    outlineProjectionSpan = 0;
    outlineProjectionRatio = 0;
    return 0;
  }
  const referenceSpan = outlineReferenceProjectionSpan > 0 ? outlineReferenceProjectionSpan : currentSpan;
  const ratio = referenceSpan / currentSpan;
  const effectiveWidthPixels = THREE.MathUtils.clamp(
    REFERENCE_OUTLINE_WIDTH_PIXELS * Math.sqrt(ratio),
    MIN_OUTLINE_WIDTH_PIXELS,
    MAX_OUTLINE_WIDTH_PIXELS,
  );
  const scalePerDepth = (2 * Math.tan(fov.radians / 2) * effectiveWidthPixels) / height;
  // Raster slopes use physical pixels while outline widths use CSS pixels.
  const ratioValue = Number(pixelRatio);
  const depthBias = 2 * MAX_OUTLINE_WIDTH_PIXELS * (Number.isFinite(ratioValue) && ratioValue > 0 ? ratioValue : 1);
  for (const material of [outlineMaterial, selectionOutlineMaterial]) {
    if (material.polygonOffsetFactor !== depthBias) {
      material.polygonOffsetFactor = depthBias;
      material.needsUpdate = true;
    }
  }
  outlineScalePerDepthNode.value = Number.isFinite(scalePerDepth) ? scalePerDepth : 0;
  // Subpixel yellow over bright surfaces can disappear during antialiasing.
  selectionScalePerDepth.value = outlineScalePerDepthNode.value * Math.max(1, 1.35 / effectiveWidthPixels);
  outlineViewportHeight = height;
  outlineEffectiveFov = fov.degrees;
  outlineEffectiveWidthPixels = effectiveWidthPixels;
  outlineProjectionSpan = currentSpan;
  outlineProjectionRatio = ratio;
  return outlineScalePerDepthNode.value;
}

export function getOutlineState(mesh) {
  const outline = mesh?.userData?.viewerOutline;
  return {
    attached: !!outline,
    visible: !!outline?.visible,
    selected: outline?.userData?.selectionSelected === true,
    material: outline?.material === selectionOutlineMaterial ? 'selection' : 'normal',
    globalEnabled: outlinesEnabled,
    referenceWidthPixels: REFERENCE_OUTLINE_WIDTH_PIXELS,
    minWidthPixels: MIN_OUTLINE_WIDTH_PIXELS,
    maxWidthPixels: MAX_OUTLINE_WIDTH_PIXELS,
    effectiveWidthPixels: outlineEffectiveWidthPixels,
    scaleMode: 'view-depth-adaptive',
    scalePerDepth: outlineScalePerDepthNode.value,
    viewportHeight: outlineViewportHeight,
    effectiveFov: outlineEffectiveFov,
    projectionSpan: outlineProjectionSpan,
    referenceProjectionSpan: outlineReferenceProjectionSpan,
    projectionRatio: outlineProjectionRatio,
    suppressedByWireframe,
    suppressedByDebug,
  };
}
