// Synchronize viewport and MESHES-row selection, expanding collapsed ancestors as needed.
// Ctrl toggles selection; Ctrl-drag selects visible geometry inside a rectangle.

import * as THREE from 'three/webgpu';
import { camera, controls, frameView, renderer } from './scene.js';
import { setRightDockTab } from '../panels/right-dock.js';
import { activeMeshes } from '../mesh/visibility.js';
import { meshUnderlyingVisible, setManualMeshVisibility } from '../mesh/mesh-state.js';
import { notifyMeshStateChanged } from '../mesh/mesh-state-events.js';
import { noteRecordMeshEdit } from '../editing/record-session.js';
import { getMeshView } from '../mesh/mesh-view-bindings.js';
import { setMeshSelectionOutline } from './outline-renderer.js';
import {
  authoredTriangleOrdinal,
  meshesInClientRect,
  modelPickTargets,
  raycastModelAtClientPoint,
  raycastModelHitsAtClientPoint,
  trianglesInClientRect,
} from './model-picking.js';
import { prewarmPickingBvh } from './mesh-bvh.js';
import { requestRender } from './render-scheduler.js';
import {
  getLoosePartSource,
  getLooseParts,
  findLoosePartGroups,
  isLoosePart,
  indicesForTriangles,
  setLoosePartSelectionCleanup,
  separateSelectedTriangles,
} from '../mesh/loose-parts.js';
import { isRigTransformInteractionActive, isRigJointPickingActive } from './rig-overlay-state.js';

const DRAG_THRESHOLD_PIXELS = 5;
export const FACE_SELECTION_MODES = Object.freeze(['set', 'extend', 'subtract', 'difference', 'intersect']);

const selected = new Set();
let primary = null;
let downX = 0;
let downY = 0;
let boxGesture = null;
let selectionBox = null;
let faceSelection = null;
let selectionInitialized = false;

function setHighlight(mesh, on) {
  setMeshSelectionOutline(mesh, on);
}

function setRowSelected(mesh, on) {
  const row = getMeshView(mesh)?.row;
  if (!row) return;
  row.classList.toggle('selected', on);
  row.querySelector('.mesh-name')?.setAttribute('aria-pressed', String(on));
}

/** Un-collapse every collapsed group/source section a row is hiding inside,
 * so far as the row's own MESHES panel -- but never force the panel itself
 * back open if the user had it collapsed. */
function expandAncestorsAndScrollTo(row) {
  let el = row.parentElement;
  while (el && !el.id) {
    if (el.classList && el.classList.contains('collapsed')) {
      el.classList.remove('collapsed');
      const toggle = el.previousElementSibling?.querySelector?.('.group-toggle');
      toggle?.classList.remove('collapsed');
      toggle?.setAttribute('aria-expanded', 'true');
    }
    el = el.parentElement;
  }
  row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

function dispatchSelectionChanged() {
  window.dispatchEvent(
    new CustomEvent('mod-viewer-mesh-selected', {
      detail: { mesh: primary, meshes: [...selected] },
    }),
  );
  requestRender();
}

function replaceSelection(meshes, nextPrimary) {
  const next = new Set(meshes.filter(Boolean));
  for (const mesh of selected) {
    if (!next.has(mesh)) {
      setHighlight(mesh, false);
      setRowSelected(mesh, false);
    }
  }
  for (const mesh of next) {
    if (!selected.has(mesh)) {
      setHighlight(mesh, true);
      setRowSelected(mesh, true);
    }
  }
  selected.clear();
  next.forEach((mesh) => selected.add(mesh));
  primary = next.has(nextPrimary) ? nextPrimary : [...next].pop() || null;
  if (primary) {
    const row = getMeshView(primary)?.row;
    if (row) expandAncestorsAndScrollTo(row);
  }
  dispatchSelectionChanged();
}

export function selectMesh(mesh) {
  const next = mesh ? [mesh] : [];
  if (selected.size === next.length && primary === mesh && (!mesh || selected.has(mesh))) return;
  replaceSelection(next, mesh);
}

export function selectMeshes(meshes, nextPrimary = null) {
  replaceSelection(meshes, nextPrimary);
}

export function toggleMeshSelection(mesh) {
  if (!mesh) return false;
  const next = new Set(selected);
  if (next.has(mesh)) {
    next.delete(mesh);
    const remaining = [...next];
    replaceSelection(remaining, primary === mesh ? remaining.at(-1) : primary);
    return false;
  }
  next.add(mesh);
  replaceSelection([...next], mesh);
  return true;
}

export function addMeshesToSelection(meshes) {
  const additions = [...new Set(meshes || [])].filter((mesh) => !selected.has(mesh));
  if (!additions.length) return false;
  replaceSelection([...selected, ...additions], additions.at(-1));
  return true;
}

export function clearSelection() {
  selectMesh(null);
}

export function getSelectedMeshes() {
  return [...selected];
}

export function getPrimarySelectedMesh() {
  return primary;
}

export function isMeshSelected(mesh) {
  return selected.has(mesh);
}

/** Apply one visibility value to a group, preserving mixed-state intent. */
export function setMeshesVisibility(meshes, visible) {
  const targets = new Set(meshes);
  if (visible) {
    for (const mesh of meshes) {
      const source = getLoosePartSource(mesh);
      if (source && !meshUnderlyingVisible(source)) targets.add(source);
    }
  }
  for (const mesh of targets) {
    if (!isLoosePart(mesh)) noteRecordMeshEdit(mesh);
    setManualMeshVisibility(mesh, visible, { notify: false, render: false });
  }
  notifyMeshStateChanged([...targets]);
  requestRender();
}

/** A selected eye applies its new value uniformly to the current selection. */
export function toggleMeshVisibility(mesh) {
  setMeshesVisibility(isMeshSelected(mesh) ? getSelectedMeshes() : [mesh], !meshUnderlyingVisible(mesh));
}

export function getMeshEditSource(mesh) {
  return getLoosePartSource(mesh) || mesh || null;
}

export function getActiveMeshEditSource() {
  if (faceSelection) return faceSelection.source;
  return activeMeshes.find((mesh) => getLooseParts(mesh).length) || null;
}

export function canEditMesh(mesh) {
  const source = getMeshEditSource(mesh);
  const activeSource = getActiveMeshEditSource();
  return !!source && (!activeSource || activeSource === source);
}

export function getFaceSelection() {
  return faceSelection;
}

export function getSelectedFaceTriangles() {
  return faceSelection ? [...faceSelection.triangles] : [];
}

function createFaceOverlay(state) {
  const topologyOverlay = new THREE.Mesh(
    state.target.geometry,
    new THREE.MeshBasicNodeMaterial({
      color: 0xffffff,
      wireframe: true,
      depthTest: true,
      depthWrite: false,
      side: THREE.DoubleSide,
    }),
  );
  topologyOverlay.name = `${state.target.name || 'mesh'}-face-topology`;
  topologyOverlay.frustumCulled = false;
  topologyOverlay.renderOrder = 1000;
  topologyOverlay.userData.meshEditTopologyOverlay = true;
  topologyOverlay.raycast = () => {};
  state.target.add(topologyOverlay);
  state.topologyOverlay = topologyOverlay;

  const source = state.source;
  const geometry = new THREE.BufferGeometry();
  for (const [name, attribute] of Object.entries(source.geometry.attributes || {})) {
    if (attribute) geometry.setAttribute(name, attribute);
  }
  for (const [name, attributes] of Object.entries(source.geometry.morphAttributes || {})) {
    geometry.morphAttributes[name] = [...attributes];
  }
  geometry.morphTargetsRelative = source.geometry.morphTargetsRelative;
  geometry.setIndex(new THREE.BufferAttribute(new Uint32Array(), 1));
  const overlay = new THREE.Mesh(
    geometry,
    new THREE.MeshBasicNodeMaterial({
      color: 0xffdf5d,
      transparent: true,
      opacity: 0.55,
      depthTest: false,
      depthWrite: false,
      side: THREE.DoubleSide,
    }),
  );
  overlay.name = `${state.target.name || 'mesh'}-face-selection`;
  overlay.frustumCulled = false;
  overlay.renderOrder = 1001;
  overlay.userData.meshEditFaceOverlay = true;
  overlay.raycast = () => {};
  state.target.add(overlay);
  state.overlay = overlay;
}

function updateFaceOverlay() {
  if (!faceSelection) return;
  if (faceSelection.topologyOverlay) {
    faceSelection.topologyOverlay.visible = faceSelection.target.visible;
  }
  if (!faceSelection.overlay) return;
  const indices = indicesForTriangles(faceSelection.source.geometry, [...faceSelection.triangles]);
  if (!indices) return;
  faceSelection.overlay.geometry.setIndex(new THREE.BufferAttribute(indices, 1));
  faceSelection.overlay.visible = faceSelection.target.visible;
}

function notifyFaceSelectionChanged() {
  window.dispatchEvent(new CustomEvent('mod-viewer-face-selection-changed'));
}

function rememberFaceSelection() {
  window.dispatchEvent(
    new CustomEvent('mod-viewer-mesh-edit-before-change', { detail: { source: faceSelection.source } }),
  );
}

function availableFaceTriangles() {
  const target = faceSelection.target;
  return (
    target.userData.loosePartTriangles ||
    Array.from({ length: Math.floor(target.geometry.index.count / 3) }, (_, index) => index).filter(
      (triangle) => authoredTriangleOrdinal(target, triangle) !== null,
    )
  );
}

export function setSelectedFaceTriangles(triangles) {
  if (!faceSelection) return false;
  const allowed = new Set(availableFaceTriangles());
  const next = new Set(triangles.filter((triangle) => allowed.has(triangle)));
  if (
    next.size === faceSelection.triangles.size &&
    [...next].every((triangle) => faceSelection.triangles.has(triangle))
  )
    return false;
  rememberFaceSelection();
  faceSelection.triangles = next;
  updateFaceOverlay();
  notifyFaceSelectionChanged();
  requestRender();
  return true;
}

export function invertFaceSelection() {
  if (!faceSelection) return false;
  return setSelectedFaceTriangles(
    availableFaceTriangles().filter((triangle) => !faceSelection.triangles.has(triangle)),
  );
}

export function selectConnectedFaces() {
  if (!faceSelection?.triangles.size) return false;
  const groups = findLoosePartGroups(faceSelection.target);
  const triangles = groups.flatMap((group) => {
    const authored = group.triangles.map((triangle) => authoredTriangleOrdinal(faceSelection.target, triangle));
    return authored.some((triangle) => faceSelection.triangles.has(triangle)) ? authored : [];
  });
  return setSelectedFaceTriangles([...faceSelection.triangles, ...triangles]);
}

export function setFaceSelectionThrough(value) {
  if (!faceSelection) return;
  faceSelection.selectThrough = !!value;
  notifyFaceSelectionChanged();
}

export function setFaceSelectionMode(mode) {
  if (!faceSelection || !FACE_SELECTION_MODES.includes(mode)) return false;
  faceSelection.mode = mode;
  notifyFaceSelectionChanged();
  return true;
}

function combineFaceSelection(triangles) {
  if (!faceSelection) return;
  const previous = faceSelection.triangles;
  const hits = new Set(triangles);
  switch (faceSelection.mode) {
    case 'extend':
      return setSelectedFaceTriangles([...previous, ...hits]);
    case 'subtract':
      return setSelectedFaceTriangles([...previous].filter((triangle) => !hits.has(triangle)));
    case 'difference':
      return setSelectedFaceTriangles([
        ...[...previous].filter((triangle) => !hits.has(triangle)),
        ...[...hits].filter((triangle) => !previous.has(triangle)),
      ]);
    case 'intersect':
      return setSelectedFaceTriangles([...previous].filter((triangle) => hits.has(triangle)));
    default:
      return setSelectedFaceTriangles([...hits]);
  }
}

function disposeFaceOverlay(state) {
  const topologyOverlay = state?.topologyOverlay;
  if (topologyOverlay) {
    topologyOverlay.removeFromParent();
    topologyOverlay.material?.dispose?.();
    state.topologyOverlay = null;
  }
  const overlay = state?.overlay;
  if (!overlay) return;
  overlay.removeFromParent();
  overlay.geometry?.dispose?.();
  overlay.material?.dispose?.();
  state.overlay = null;
}

export function beginFaceSelection(target) {
  const source = getMeshEditSource(target);
  const parts = getLooseParts(source);
  if (
    !source ||
    !target ||
    (parts.length && !parts.includes(target)) ||
    (faceSelection && (faceSelection.source !== source || faceSelection.target !== target))
  )
    return false;
  if (faceSelection) return true;
  const activeSource = getActiveMeshEditSource();
  if (activeSource && activeSource !== source) return false;
  faceSelection = {
    source,
    target,
    triangles: new Set(),
    topologyOverlay: null,
    overlay: null,
    selectThrough: false,
    mode: 'set',
  };
  createFaceOverlay(faceSelection);
  selectMesh(target);
  notifyFaceSelectionChanged();
  requestRender();
  return true;
}

function clearFaceSelectionState() {
  const state = faceSelection;
  if (!state) return null;
  disposeFaceOverlay(state);
  faceSelection = null;
  notifyFaceSelectionChanged();
  requestRender();
  return state;
}

export function cancelFaceSelection() {
  if (faceSelection) rememberFaceSelection();
  return !!clearFaceSelectionState();
}

export function applyFaceSelection({ label = null } = {}) {
  if (!faceSelection) return null;
  const state = faceSelection;
  const selectedTriangles = [...state.triangles];
  const targetCount = Array.isArray(state.target.userData?.loosePartTriangles)
    ? state.target.userData.loosePartTriangles.length
    : Math.floor(Number(state.source.geometry?.index?.count || 0) / 3);
  if (!selectedTriangles.length || selectedTriangles.length >= targetCount) {
    return null;
  }
  rememberFaceSelection();
  clearFaceSelectionState();
  const result = separateSelectedTriangles(state.target, selectedTriangles, { label });
  if (!result) return null;
  return result;
}

export function resetMeshEditState() {
  if (faceSelection) clearFaceSelectionState();
}

function removeMeshFromSelection(mesh) {
  if (!selected.has(mesh)) return;
  const remaining = [...selected].filter((candidate) => candidate !== mesh);
  replaceSelection(remaining, primary === mesh ? remaining.at(-1) : primary);
}

setLoosePartSelectionCleanup(removeMeshFromSelection);

function ensureSelectionBox() {
  if (selectionBox) return selectionBox;
  selectionBox = document.createElement('div');
  selectionBox.className = 'mesh-selection-box';
  selectionBox.hidden = true;
  document.body.appendChild(selectionBox);
  return selectionBox;
}

function canvasRect() {
  const rect = renderer.domElement.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0 ? rect : null;
}

function clampClientPoint(value, start, size) {
  return Math.min(start + size, Math.max(start, value));
}

function updateSelectionBox(event) {
  const gesture = boxGesture;
  const rect = gesture?.canvasRect;
  if (!gesture || !rect) return null;
  const currentX = clampClientPoint(event.clientX, rect.left, rect.width);
  const currentY = clampClientPoint(event.clientY, rect.top, rect.height);
  const left = Math.min(gesture.startX, currentX);
  const top = Math.min(gesture.startY, currentY);
  const right = Math.max(gesture.startX, currentX);
  const bottom = Math.max(gesture.startY, currentY);
  const box = ensureSelectionBox();
  box.style.left = `${left}px`;
  box.style.top = `${top}px`;
  box.style.width = `${right - left}px`;
  box.style.height = `${bottom - top}px`;
  box.hidden = false;
  return { left, top, right, bottom };
}

function restoreBoxGesture(event) {
  const gesture = boxGesture;
  if (!gesture || event.pointerId !== gesture.pointerId) return null;
  if (renderer.domElement.hasPointerCapture?.(event.pointerId)) {
    try {
      renderer.domElement.releasePointerCapture(event.pointerId);
    } catch {
      /* best effort */
    }
  }
  controls.enabled = gesture.controlsEnabled;
  if (selectionBox) selectionBox.hidden = true;
  boxGesture = null;
  return gesture;
}

function onPointerDown(event) {
  renderer.domElement.focus({ preventScroll: true });
  downX = event.clientX;
  downY = event.clientY;
  if (
    event.button !== 0 ||
    !event.ctrlKey ||
    event.defaultPrevented ||
    isRigTransformInteractionActive() ||
    isRigJointPickingActive()
  )
    return;
  const rect = canvasRect();
  if (!rect) return;
  boxGesture = {
    pointerId: event.pointerId,
    startX: clampClientPoint(event.clientX, rect.left, rect.width),
    startY: clampClientPoint(event.clientY, rect.top, rect.height),
    canvasRect: rect,
    controlsEnabled: controls.enabled,
    dragging: false,
  };
  controls.enabled = false;
  event.preventDefault();
  event.stopPropagation();
  try {
    renderer.domElement.setPointerCapture(event.pointerId);
  } catch {
    /* best effort */
  }
}

function onPointerMove(event) {
  if (!boxGesture || event.pointerId !== boxGesture.pointerId) return;
  if (!boxGesture.dragging && Math.hypot(event.clientX - downX, event.clientY - downY) <= DRAG_THRESHOLD_PIXELS) return;
  boxGesture.dragging = true;
  updateSelectionBox(event);
  event.preventDefault();
  event.stopPropagation();
}

function onPointerUp(event) {
  if (event.button !== 0) return;
  if (isRigTransformInteractionActive() || isRigJointPickingActive()) return;
  if (boxGesture && event.pointerId === boxGesture.pointerId) {
    const gesture = boxGesture;
    const rect = gesture.dragging ? updateSelectionBox(event) : null;
    restoreBoxGesture(event);
    if (gesture.dragging && rect) {
      if (faceSelection) {
        const triangles = trianglesInClientRect({
          mesh: faceSelection.target,
          camera,
          canvas: renderer.domElement,
          selectionRect: rect,
        });
        combineFaceSelection(triangles);
      } else {
        addMeshesToSelection(
          meshesInClientRect({
            meshes: activeMeshes,
            camera,
            canvas: renderer.domElement,
            selectionRect: rect,
          }),
        );
      }
      return;
    }
    const hit = raycastModelAtClientPoint({
      clientX: event.clientX,
      clientY: event.clientY,
      canvas: renderer.domElement,
      camera,
      meshes: faceSelection?.selectThrough ? [faceSelection.target] : activeMeshes,
    });
    if (faceSelection) {
      updateFaceSelectionFromClick(event, hit);
      return;
    }
    toggleMeshSelection(hit?.object || null);
    return;
  }
  if (Math.hypot(event.clientX - downX, event.clientY - downY) > DRAG_THRESHOLD_PIXELS) return;
  if (faceSelection) {
    const hit = raycastModelAtClientPoint({
      clientX: event.clientX,
      clientY: event.clientY,
      canvas: renderer.domElement,
      camera,
      meshes: faceSelection.selectThrough ? [faceSelection.target] : activeMeshes,
    });
    updateFaceSelectionFromClick(event, hit);
    return;
  }
  const hit = raycastModelAtClientPoint({
    clientX: event.clientX,
    clientY: event.clientY,
    canvas: renderer.domElement,
    camera,
    meshes: activeMeshes,
  });
  if (event.ctrlKey) toggleMeshSelection(hit?.object || null);
  else selectMesh(hit?.object || null);
}

function updateFaceSelectionFromClick(event, hit) {
  if (!faceSelection || (hit && hit.object !== faceSelection.target)) return;
  if (!hit) {
    if (!event.ctrlKey) combineFaceSelection([]);
    return;
  }
  const triangle = authoredTriangleOrdinal(hit.object, hit.faceIndex);
  if (triangle === null) return;
  const triangles = faceSelection.selectThrough
    ? raycastModelHitsAtClientPoint({
        clientX: event.clientX,
        clientY: event.clientY,
        canvas: renderer.domElement,
        camera,
        meshes: [faceSelection.target],
      })
        .map((item) => authoredTriangleOrdinal(item.object, item.faceIndex))
        .filter((item) => item !== null)
    : [triangle];
  if (event.ctrlKey) {
    const next = new Set(faceSelection.triangles);
    const remove = triangles.every((item) => next.has(item));
    triangles.forEach((item) => (remove ? next.delete(item) : next.add(item)));
    setSelectedFaceTriangles([...next]);
  } else {
    combineFaceSelection(triangles);
  }
}

function onPointerCancel(event) {
  restoreBoxGesture(event);
}

function onViewportDoubleClick(event) {
  if (
    event.button !== 0 ||
    event.defaultPrevented ||
    faceSelection ||
    boxGesture ||
    isRigTransformInteractionActive() ||
    isRigJointPickingActive()
  )
    return;
  const hit = raycastModelAtClientPoint({
    clientX: event.clientX,
    clientY: event.clientY,
    canvas: renderer.domElement,
    camera,
    meshes: activeMeshes,
  });
  if (!hit) return;
  selectMesh(hit.object);
  frameView([hit.object]);
  setRightDockTab('inspector');
}

function onViewportContextMenu(event) {
  if (isRigTransformInteractionActive() || isRigJointPickingActive()) return;
  const hit = raycastModelAtClientPoint({
    clientX: event.clientX,
    clientY: event.clientY,
    canvas: renderer.domElement,
    camera,
    meshes: faceSelection ? [faceSelection.target] : activeMeshes,
  });
  if (!hit || (faceSelection && hit.object !== faceSelection.target)) return;
  event.preventDefault();
  event.stopPropagation();
  window.dispatchEvent(
    new CustomEvent('mod-viewer-mesh-contextmenu', {
      detail: {
        mesh: hit.object,
        clientX: event.clientX,
        clientY: event.clientY,
      },
    }),
  );
}

function onKeyDown(event) {
  if (event.key === 'Escape' && faceSelection) {
    event.preventDefault();
    cancelFaceSelection();
    return;
  }
  const key = event.key.toLowerCase();
  const selectAll = key === 'a' && event.ctrlKey && !event.shiftKey;
  if (
    (!selectAll && !['h', 'f'].includes(key)) ||
    event.defaultPrevented ||
    event.repeat ||
    (event.ctrlKey && !selectAll) ||
    event.metaKey ||
    event.altKey ||
    event.isComposing ||
    document.querySelector('.modal-backdrop.show, .dialog-backdrop.show') ||
    (faceSelection && !selectAll) ||
    isRigTransformInteractionActive() ||
    isRigJointPickingActive()
  )
    return;
  const target = event.target;
  if (
    target instanceof Element &&
    (target.closest('input, textarea, select, .ace_editor, [role="textbox"]') || target.isContentEditable)
  )
    return;
  if (selectAll && faceSelection) {
    if (document.body.classList.contains('feature-edit-mesh-off')) return;
    event.preventDefault();
    setSelectedFaceTriangles(availableFaceTriangles());
    return;
  }
  if (selectAll) {
    const canvas = renderer.domElement;
    const inPanel = target?.closest?.('#sidebar') || document.querySelector('#sidebar:hover');
    const inViewport = target === canvas || canvas.matches(':hover');
    if (!inPanel && !inViewport) return;
    // Rows hidden by the MESHES filter are excluded; collapsed rows still count.
    const meshes = inPanel
      ? activeMeshes
          .flatMap((mesh) => (getMeshView(mesh)?.row?.isConnected ? [mesh] : getLooseParts(mesh)))
          .filter((mesh) => !getMeshView(mesh)?.row?.closest('.filtered-out'))
      : modelPickTargets(activeMeshes);
    event.preventDefault();
    selectMeshes(meshes, meshes.includes(primary) ? primary : null);
    return;
  }
  if (target instanceof Element && target.closest('button') && !target.closest('#sidebar, .inspector-visibility-btn'))
    return;
  const meshes = getSelectedMeshes();
  if (!meshes.length) return;
  event.preventDefault();
  if (key === 'f') {
    frameView(meshes);
    return;
  }
  setMeshesVisibility(meshes, false);
}

export function initSelection() {
  if (selectionInitialized) return;
  selectionInitialized = true;
  const canvas = renderer.domElement;
  canvas.tabIndex = 0;
  canvas.addEventListener('pointerdown', onPointerDown, { capture: true });
  canvas.addEventListener('pointermove', onPointerMove, { capture: true });
  canvas.addEventListener('pointerup', onPointerUp);
  canvas.addEventListener('pointercancel', onPointerCancel);
  canvas.addEventListener('lostpointercapture', onPointerCancel);
  canvas.addEventListener('dblclick', onViewportDoubleClick);
  canvas.addEventListener('contextmenu', onViewportContextMenu);
  document.addEventListener('keydown', onKeyDown);
}

// Build picking hierarchies in idle slices so the first click never scans every triangle.
for (const event of ['mod-viewer-mod-loaded', 'mod-viewer-asset-loaded', 'mod-viewer-mesh-state-changed']) {
  window.addEventListener(event, () => prewarmPickingBvh(modelPickTargets(activeMeshes)));
}
window.addEventListener('mod-viewer-mod-load-started', resetMeshEditState);
window.addEventListener('mod-viewer-asset-load-started', resetMeshEditState);
