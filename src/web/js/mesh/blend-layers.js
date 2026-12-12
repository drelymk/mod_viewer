// The passes a blended part draws in, as children of its mesh (the plan is blendPlan in blend-state.js).

import * as THREE from 'three/webgpu';
import { BLEND_RANK_STEP, blendPlan } from './blend-state.js';
import { CHARACTER_AO_LAYER } from '../scene/viewer-layers.js';

// Every pass is the same geometry. The mesh keeps its own pass (its solid pixels when split, otherwise the whole
// blend); these children are added around it, in render order:
//
//   depth  a depth-only pass over the blended pixels, so only the nearest blended surface stays. It sorts just
//          before the pass that draws those pixels, and the offset pushes it slightly behind, so that
//          pass's nearest surface still passes its own depth.
//   layer  (split parts) the translucent pixels, drawn after the mesh's solid ones.
//
// Both children follow the mesh's geometry live; the layer also follows its current material (profile swaps,
// skinning wrappers), and the depth pass reads the opacity of that material (syncBlendLayers).

function follow(layer, mesh, properties) {
  for (const property of properties) {
    Object.defineProperty(layer, property, { get: () => mesh[property], set() {}, configurable: true });
  }
}

function configureLayer(layer, mesh, renderOrder) {
  layer.renderOrder = renderOrder;
  layer.layers.mask = mesh.layers.mask;
  // The AO pre-pass packs normals into an opaque target, so a blended part's own copies stay out of it.
  layer.layers.disable(CHARACTER_AO_LAYER);
  layer.castShadow = false;
  layer.receiveShadow = mesh.receiveShadow;
  // Its parent's bounds can be stale while a rig drags it; never cull a layer on its own.
  layer.frustumCulled = false;
  layer.raycast = () => {};
}

function depthMaterial(side) {
  return new THREE.MeshBasicNodeMaterial({
    side,
    transparent: true,
    colorWrite: false,
    polygonOffset: true,
    polygonOffsetFactor: 1,
    polygonOffsetUnits: 1,
    alphaTest: 0.001,
  });
}

function blendOf(mesh) {
  return mesh.material?.userData?.gameMaterial?.blend ?? null;
}

/** Whether *mesh*'s current material is a blended one (not on the AO pre-pass layer, no global outline). */
export function isBlended(mesh) {
  const blend = blendOf(mesh);
  return blend !== null && blendPlan(blend).blended;
}

/** Set the mesh's own pass and attach the children its plan calls for. Idempotent. */
export function attachBlendLayers(mesh) {
  const blend = blendOf(mesh);
  if (!blend || mesh.userData.blendLayers) return;
  const plan = blendPlan(blend);
  mesh.userData.blendLayer = 0;
  if (!plan.blended) return;
  if (!plan.nearest) {
    mesh.renderOrder = plan.order;
    return;
  }
  mesh.renderOrder = plan.order;

  const material = depthMaterial(mesh.material.side);
  const depth = new THREE.Mesh(undefined, material);
  follow(depth, mesh, ['geometry']);
  depth.name = `${mesh.name || 'mesh'}-blend-depth`;
  depth.userData.blendLayer = 1;
  // A split part's depth pass sits between its solid pass and its layer; a plain blend's sits just before it.
  configureLayer(depth, mesh, plan.split ? plan.order + BLEND_RANK_STEP / 4 : plan.order - BLEND_RANK_STEP / 2);
  const children = [depth];
  const layers = { depth, material, layer: null };

  if (plan.split) {
    const layer = new THREE.Mesh();
    follow(layer, mesh, ['geometry', 'material']);
    layer.name = `${mesh.name || 'mesh'}-blend-layer`;
    layer.userData.blendLayer = 1;
    configureLayer(layer, mesh, plan.order + BLEND_RANK_STEP / 2);
    layers.layer = layer;
    children.push(layer);
  }
  mesh.add(...children);
  mesh.userData.blendLayers = layers;
  syncBlendLayers(mesh);
}

/** Point the depth pass at the mesh's current material; call after the material is replaced. */
export function syncBlendLayers(mesh) {
  const layers = mesh?.userData?.blendLayers;
  if (!layers) return;
  const opacityNode = mesh.material?.opacityNode ?? null;
  if (layers.material.opacityNode === opacityNode) return;
  layers.material.opacityNode = opacityNode;
  layers.material.needsUpdate = true;
}

/** Remove the children. Their depth material is theirs to dispose; the mesh's material and geometry are not. */
export function detachBlendLayers(mesh) {
  const layers = mesh?.userData?.blendLayers;
  if (!layers) return;
  const children = [layers.depth, layers.layer].filter(Boolean);
  mesh.remove(...children);
  // A removed child's render object holds the shared geometry's cache entry until this event releases it.
  for (const child of children) child.dispatchEvent({ type: 'dispose' });
  layers.material.opacityNode = null;
  layers.material.dispose();
  delete mesh.userData.blendLayers;
}
