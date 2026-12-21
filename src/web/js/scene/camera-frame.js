// Camera/model framing, clipping and orientation over the whole canvas.

import * as THREE from 'three';
import { computeModelBounds } from './model-bounds.js';
import { gameProfile } from '../app/game-profiles.js';

const INITIAL_CAMERA_DIRECTION = new THREE.Vector3(0, 0, 1);
// The home view (load and Reset View) leaves room under the model for the
// floor, shadow and mirror: it sits back farther and aims slightly below the
// model's centre, so the model fills about three fifths of the view height.
// Only the camera moves; render resolution and detail are unchanged.
const HOME_DISTANCE_SCALE = 1.45;
const HOME_TARGET_DROP = 0.15;
// The near plane stops at this fraction of the nearest visible floor depth,
// but not below MIN_NEAR_FRACTION of the model depth (thin-layer precision).
const FLOOR_NEAR_MARGIN = 0.9;
const MIN_NEAR_FRACTION = 0.05;
const CORNERS = [
  [-1, -1],
  [1, -1],
  [-1, 1],
  [1, 1],
];
const FLOOR_RAY = new THREE.Vector3();
const INITIAL_CAMERA_UP = new THREE.Vector3(0, 1, 0);

export function shouldApplyUprightRotation({ gameId, rawSize } = {}) {
  const id = String(gameId || '')
    .trim()
    .toLowerCase();
  const profile = gameProfile(id);
  if (profile) return Boolean(profile.view?.uprightRotation);
  if (id && id !== 'unknown') return false;
  return Number(rawSize?.z) > Number(rawSize?.y) * 1.5 && Number(rawSize?.z) > Number(rawSize?.x) * 1.15;
}

export function createCameraFrame({
  camera,
  renderer,
  controls,
  grid,
  cancelViewSnap,
  onModelFit,
  onOrientationChanged,
}) {
  const initialPosition = camera.position.clone();
  const initialTarget = controls.target.clone();
  const initialNear = camera.near;
  const initialFar = camera.far;
  const initialGridPosition = grid.position.clone();
  const initialGridScale = grid.scale.clone();
  let homeView = null;
  let clipNear = camera.near;
  let clipFar = camera.far;
  let clippingMeshes = [];
  let orientationInitialized = false;
  const uprightRotation = new THREE.Quaternion();
  const baseFacingRotation = new THREE.Quaternion();
  const modelRotation = new THREE.Quaternion();
  let modelOrientationRevision = 0;
  let modelPivot = null;
  const modelTranslation = new THREE.Vector3();

  /** Floating docks overlay the canvas and never affect the projection. */
  function updateViewport() {
    camera.updateProjectionMatrix();
  }

  function resize(width, height) {
    camera.aspect = width / height;
    renderer.setSize(width, height);
    updateViewport();
  }

  // View depth of the nearest visible point of the ground plane (the grid,
  // shadow receiver and mirror share it), or Infinity when it is out of view.
  // Linear depth over the visible floor polygon is smallest at a frustum
  // corner ray, so the four corners bound it.
  function nearestFloorDepth() {
    const height = camera.position.y - grid.position.y;
    if (!(height > 0)) return Infinity;
    const tanY = Math.tan(THREE.MathUtils.degToRad(camera.fov * 0.5)) / (camera.zoom || 1);
    const tanX = tanY * camera.aspect;
    let nearest = Infinity;
    for (const [sx, sy] of CORNERS) {
      // transformDirection normalizes; scale back to one unit of view depth.
      const length = Math.hypot(sx * tanX, sy * tanY, 1);
      const descent = -FLOOR_RAY.set(sx * tanX, sy * tanY, -1).transformDirection(camera.matrixWorld).y * length;
      if (descent > 1e-6) nearest = Math.min(nearest, height / descent);
    }
    return nearest;
  }

  function updateClipping() {
    // Arcball can restore startup planes during scaling; reapply model-scaled
    // clipping after its update.
    const viewDistance = camera.position.distanceTo(controls.target);
    camera.updateWorldMatrix(true, false);
    const bounds = computeModelBounds(clippingMeshes, { visibleOnly: true });
    if (!bounds.isEmpty()) bounds.applyMatrix4(camera.matrixWorldInverse);
    const nearestDepth = bounds.isEmpty() ? 0 : -bounds.max.z;
    const farthestDepth = bounds.isEmpty() ? 0 : -bounds.min.z;
    // A tiny fixed near plane loses separation between thin surfaces at distance.
    // Keep half the space before the closest bounds free for close inspection,
    // pulled in so the floor in front of the model is not clipped.
    const modelNear = nearestDepth * 0.5;
    const floorNear = Math.max(nearestFloorDepth() * FLOOR_NEAR_MARGIN, nearestDepth * MIN_NEAR_FRACTION);
    const requiredNear = Math.max(clipNear, Math.min(modelNear, floorNear));
    const requiredFar = Math.max(clipFar, viewDistance * 4, farthestDepth * 1.5, 100);
    if (camera.near !== requiredNear || camera.far !== requiredFar) {
      camera.near = requiredNear;
      camera.far = requiredFar;
      camera.updateProjectionMatrix();
    }
  }

  function frameView(meshes = [], direction = null, targetYOffset = 0, distanceScale = 1) {
    const box = computeModelBounds(meshes);
    if (box.isEmpty()) return;
    if (!clippingMeshes.length) clippingMeshes = [...meshes];
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    center.y += targetYOffset;
    const radius = Math.max(size.length() * 0.5, 0.001);
    updateViewport();
    const narrowScale = Math.max(1, 1 / camera.aspect);
    const distance =
      (radius / Math.tan(THREE.MathUtils.degToRad(camera.fov * 0.5))) * 1.15 * narrowScale * distanceScale;
    const offset = direction ? direction.clone().normalize() : camera.position.clone().sub(controls.target).normalize();
    if (offset.lengthSq() < 0.01) offset.set(0.3, 0.5, 1).normalize();
    controls.target.copy(center);
    camera.position.copy(center).addScaledVector(offset, distance);
    camera.near = radius * 0.001;
    camera.far = Math.max(radius * 100, 100);
    clipNear = camera.near;
    clipFar = camera.far;
    camera.updateProjectionMatrix();
    controls.update();
    updateClipping();
  }

  function frameHome(meshes, height) {
    frameView(meshes, INITIAL_CAMERA_DIRECTION, -height * HOME_TARGET_DROP, HOME_DISTANCE_SCALE);
  }

  function currentModelPivot() {
    return modelPivot ? modelPivot.clone().add(modelTranslation) : null;
  }

  function getModelTransformState() {
    const baseOrientation = baseFacingRotation.clone().multiply(uprightRotation).normalize();
    return {
      orientation: modelRotation.clone().multiply(baseOrientation).normalize(),
      baseOrientation,
      userRotation: modelRotation.clone(),
      translation: modelTranslation.clone(),
      pivot: currentModelPivot(),
      orientationInitialized,
      modelOrientationRevision,
    };
  }

  function rotateMeshesAroundCenter(meshes, rotation, centerOverride = null) {
    if (!meshes.length) return [];
    // The post-upright pivot is stable; recomputing an AABB center after each
    // turn makes asymmetric models drift.
    let center = centerOverride?.clone() || currentModelPivot();
    if (!center) {
      const box = computeModelBounds(meshes);
      if (box.isEmpty()) return [];
      center = box.getCenter(new THREE.Vector3());
    }
    meshes.forEach((mesh) => {
      mesh.position.sub(center).applyQuaternion(rotation).add(center);
      mesh.quaternion.premultiply(rotation);
    });
    return meshes;
  }

  function rotateModelQuarterTurn(meshes = []) {
    if (!meshes.length) return [];
    const rotation = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), Math.PI / 2);
    const changed = rotateMeshesAroundCenter(meshes, rotation, currentModelPivot());
    if (!changed.length) return [];
    modelRotation.premultiply(rotation);
    return changed;
  }

  function rotateModelHorizontalQuarterTurn(meshes = []) {
    if (!meshes.length) return [];
    const rotation = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), Math.PI / 2);
    const changed = rotateMeshesAroundCenter(meshes, rotation, currentModelPivot());
    if (!changed.length) return [];
    modelRotation.premultiply(rotation);
    return changed;
  }

  function applyCurrentModelOrientation(meshes = [], { includeUserRotation = true } = {}) {
    if (!orientationInitialized || !modelPivot || !meshes.length) return;
    meshes.forEach((mesh) => mesh.quaternion.copy(uprightRotation));
    rotateMeshesAroundCenter(meshes, baseFacingRotation, modelPivot);
    if (includeUserRotation) rotateMeshesAroundCenter(meshes, modelRotation, modelPivot);
  }

  function adoptModelMeshes(meshes = []) {
    if (!orientationInitialized || !homeView || !meshes.length) return [];
    const known = new Set(homeView.meshes.map((item) => item.mesh));
    const added = meshes.filter((mesh) => mesh && !known.has(mesh));
    if (!added.length) return [];
    applyCurrentModelOrientation(added, { includeUserRotation: false });
    const homeTransforms = added.map((mesh) => ({
      mesh,
      quaternion: mesh.quaternion.clone(),
      position: mesh.position.clone(),
    }));
    rotateMeshesAroundCenter(added, modelRotation, modelPivot);
    added.forEach((mesh) => mesh.position.add(modelTranslation));
    homeView.meshes.push(...homeTransforms);
    clippingMeshes.push(...added.filter((mesh) => !clippingMeshes.includes(mesh)));
    return added;
  }

  function forgetModelMeshes(meshes = []) {
    if (!meshes.length) return;
    const removed = new Set(meshes);
    clippingMeshes = clippingMeshes.filter((mesh) => !removed.has(mesh));
    if (homeView) homeView.meshes = homeView.meshes.filter((item) => !removed.has(item.mesh));
  }

  function resetModelOrientation({ preserveRotation = false } = {}) {
    orientationInitialized = false;
    uprightRotation.identity();
    baseFacingRotation.identity();
    if (!preserveRotation) {
      modelRotation.identity();
      modelTranslation.set(0, 0, 0);
    }
    modelPivot = null;
    homeView = null;
    clippingMeshes = [];
  }

  function resetEmptyView() {
    cancelViewSnap?.();
    controls.target.copy(initialTarget);
    camera.position.copy(initialPosition);
    camera.up.copy(INITIAL_CAMERA_UP);
    camera.zoom = 1;
    camera.near = clipNear = initialNear;
    camera.far = clipFar = initialFar;
    grid.position.copy(initialGridPosition);
    grid.scale.copy(initialGridScale);
    camera.updateProjectionMatrix();
    controls.update();
    controls.saveState();
  }

  function resetView() {
    if (!homeView) {
      return {
        meshes: [],
        translationDeltaWorld: new THREE.Vector3(),
      };
    }
    cancelViewSnap?.();
    const previousTranslation = modelTranslation.clone();
    homeView.meshes.forEach(({ mesh, quaternion, position }) => {
      mesh.quaternion.copy(quaternion);
      mesh.position.copy(position);
    });
    const restoredMeshes = homeView.meshes.map(({ mesh }) => mesh);
    modelRotation.identity();
    modelTranslation.set(0, 0, 0);
    const box = computeModelBounds(homeView.meshes.map(({ mesh }) => mesh));
    if (box.isEmpty()) {
      return {
        meshes: restoredMeshes,
        translationDeltaWorld: previousTranslation.multiplyScalar(-1),
      };
    }
    const size = box.getSize(new THREE.Vector3());
    camera.up.copy(INITIAL_CAMERA_UP);
    frameHome(
      homeView.meshes.map(({ mesh }) => mesh),
      size.y,
    );
    camera.updateMatrix();
    camera.updateMatrixWorld();
    controls.setCamera(camera);
    controls.saveState();
    return {
      meshes: restoredMeshes,
      translationDeltaWorld: previousTranslation.multiplyScalar(-1),
    };
  }

  function translationVector(delta) {
    const values = delta?.isVector3
      ? [delta.x, delta.y, delta.z]
      : Array.isArray(delta)
        ? delta
        : [delta?.x, delta?.y, delta?.z];
    if (values.length < 3) return null;
    const vector = new THREE.Vector3(Number(values[0]), Number(values[1]), Number(values[2]));
    return Number.isFinite(vector.x) && Number.isFinite(vector.y) && Number.isFinite(vector.z) ? vector : null;
  }

  function translateModel(meshes = [], delta) {
    if (!Array.isArray(meshes) || !meshes.length) return [];
    const vector = translationVector(delta);
    if (!vector || vector.lengthSq() === 0) return [];
    meshes.forEach((mesh) => mesh.position.add(vector));
    modelTranslation.add(vector);
    return meshes;
  }

  function fitTo(
    meshes,
    { preserveCamera = false, preserveHomeView = false, gameId = null, initialRotationY = 0 } = {},
  ) {
    clippingMeshes = [...meshes];
    let orientationChanged = false;
    const preservedView = preserveCamera
      ? {
          position: camera.position.clone(),
          quaternion: camera.quaternion.clone(),
          up: camera.up.clone(),
          target: controls.target.clone(),
          zoom: camera.zoom,
        }
      : null;
    let homeMeshTransforms = null;
    if (!orientationInitialized && meshes.length) {
      const rawBox = computeModelBounds(meshes);
      const rawSize = rawBox.getSize(new THREE.Vector3());
      uprightRotation.identity();
      if (shouldApplyUprightRotation({ gameId, rawSize })) {
        uprightRotation.setFromAxisAngle(new THREE.Vector3(1, 0, 0), -Math.PI / 2);
      }
      meshes.forEach((mesh) => mesh.quaternion.copy(uprightRotation));
      const uprightBox = computeModelBounds(meshes);
      baseFacingRotation.identity();
      if (!uprightBox.isEmpty()) {
        modelPivot = uprightBox.getCenter(new THREE.Vector3());
        if (Number.isFinite(initialRotationY) && initialRotationY !== 0) {
          baseFacingRotation.setFromAxisAngle(new THREE.Vector3(0, 1, 0), initialRotationY);
          // Capture the base game orientation in homeView.  Manual turns are
          // tracked separately in modelRotation and can still be reset.
          rotateMeshesAroundCenter(meshes, baseFacingRotation, modelPivot);
        }
      }
      homeMeshTransforms = meshes.map((mesh) => ({
        mesh,
        quaternion: mesh.quaternion.clone(),
        position: mesh.position.clone(),
      }));
      rotateMeshesAroundCenter(meshes, modelRotation, modelPivot);
      meshes.forEach((mesh) => mesh.position.add(modelTranslation));
      orientationInitialized = true;
      modelOrientationRevision += 1;
      orientationChanged = true;
    }
    const box = computeModelBounds(meshes);
    if (box.isEmpty()) return;

    const boxSize = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    if (!modelPivot) modelPivot = center.clone();
    const size = boxSize.length();
    const dimensions = [boxSize.x, boxSize.y, boxSize.z].sort((a, b) => a - b);
    grid.scale.setScalar(Math.max(1.5, dimensions[1]));
    grid.position.set(center.x, box.min.y, center.z);

    camera.near = size * 0.0005;
    camera.far = size * 50;
    clipNear = camera.near;
    clipFar = camera.far;
    camera.updateProjectionMatrix();

    cancelViewSnap?.();
    camera.up.copy(INITIAL_CAMERA_UP);
    frameHome(meshes, boxSize.y);
    onModelFit?.(size);
    if (!preserveHomeView) {
      homeView = {
        position: camera.position.clone(),
        target: controls.target.clone(),
        near: camera.near,
        far: camera.far,
        meshes:
          homeMeshTransforms ||
          meshes.map((mesh) => ({
            mesh,
            quaternion: mesh.quaternion.clone(),
            position: mesh.position.clone(),
          })),
      };
    }
    if (preservedView) {
      camera.position.copy(preservedView.position);
      camera.up.copy(preservedView.up);
      camera.zoom = preservedView.zoom;
      controls.target.copy(preservedView.target);
      camera.updateProjectionMatrix();
    }
    camera.updateMatrix();
    controls.update();
    if (preservedView) {
      // Arcball update synchronizes its target and position but reconstructs
      // camera orientation. Restore its exact pre-reload roll/orientation only
      // after that synchronization, then make it the new saved control state.
      camera.quaternion.copy(preservedView.quaternion);
      camera.updateMatrix();
      camera.updateMatrixWorld();
    }
    updateClipping();
    controls.saveState();
    if (orientationChanged) onOrientationChanged?.(getModelTransformState());
  }

  return {
    adoptModelMeshes,
    fitTo,
    frameView,
    forgetModelMeshes,
    getModelTransformState,
    resetEmptyView,
    resetModelOrientation,
    resetView,
    resize,
    translateModel,
    rotateModelHorizontalQuarterTurn,
    rotateModelQuarterTurn,
    updateClipping,
    updateViewport,
  };
}
