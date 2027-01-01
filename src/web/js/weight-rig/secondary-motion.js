import { MathUtils, Object3D, Quaternion, Vector3 } from 'three';
import {
  VRMSpringBoneJoint,
  VRMSpringBoneLimitCone,
  VRMSpringBoneManager,
} from '../../lib/pixiv-springbone/three-vrm-springbone-3.7.0.module.min.js';

import { rigStructure, bodyColliders, colliderGroup } from './secondary-rig.js';
export { collisionControls } from './secondary-rig.js';

// Pixiv SpringBone runs on a fixed clock. The adapter owns a separate transform
// tree so its rotations never alter the sampled clip or the viewer's rig.
export const SECONDARY_MOTION_SETTINGS = Object.freeze({
  stiffness: 0.3,
  referenceLength: 0.15,
  dragForce: 0.12,
  jointMaxBendDegrees: 35,
  ribbonMaxBendDegrees: 1.5,
  tailMaxBendDegrees: 2.5,
  hipMaxBendDegrees: 4,
});

const STEP = 1 / 120;
const MAX_FRAME_DELTA = 0.05;
const LOCAL_WIDTH = 10;
const masks = new WeakMap();
const chainSettings = new WeakMap();
const rotation = new Quaternion();
const simulatedRotation = new Quaternion();
const vector = new Vector3();
export function secondaryBoneMask(rig, clip) {
  if (masks.has(clip)) return masks.get(clip);
  const mask = new Uint8Array(rig.bones.length);
  let any = false;
  for (const index of Array.isArray(clip.secondary_bones) ? clip.secondary_bones : []) {
    if (Number.isInteger(index) && index >= 0 && index < mask.length) {
      mask[index] = 1;
      any = true;
    }
  }
  const result = any ? mask : null;
  masks.set(clip, result);
  return result;
}

export function secondaryBoneChains(rig, clip) {
  if (chainSettings.has(clip)) return chainSettings.get(clip);
  const bones = Array.isArray(clip.secondary_bones) ? clip.secondary_bones : [];
  const entries = Array.isArray(clip.secondary_chains) ? clip.secondary_chains : [];
  let result = null;
  if (entries.length === bones.length) {
    result = new Array(rig.bones.length).fill(null);
    bones.forEach((index, position) => {
      if (Number.isInteger(index) && index >= 0 && index < result.length && entries[position])
        result[index] = entries[position];
    });
    if (!result.some(Boolean)) result = null;
  }
  chainSettings.set(clip, result);
  return result;
}

export function intersectSecondaryMasks(first, second) {
  if (!first || !second) return null;
  const mask = new Uint8Array(first.length);
  let any = false;
  for (let index = 0; index < mask.length; index++) {
    if (first[index] && second[index]) {
      mask[index] = 1;
      any = true;
    }
  }
  return any ? mask : null;
}

function writePose(nodes, pose) {
  nodes.forEach((node, index) => {
    const base = index * LOCAL_WIDTH;
    node.position.fromArray(pose, base);
    node.quaternion.fromArray(pose, base + 3).normalize();
    node.scale.fromArray(pose, base + 7);
  });
}

// SpringBone's drag is applied once per update. Convert the per-game-frame
// damping to the fixed simulation step. Other game settings are approximations
// in SpringBone units, including gravity (which Pixiv integrates with delta).
function jointSettings(settings, chain, source, length) {
  if (!chain)
    return {
      stiffness: (settings.stiffness * length) / settings.referenceLength,
      dragForce: settings.dragForce,
      gravityPower: 0,
    };
  const frameRate = source.frame_rate || 60;
  const gravity = new Vector3().fromArray(source.gravity || [0, 0, 0]);
  const magnitude = gravity.length();
  return {
    stiffness: Math.max(0.001, chain.stiffness * frameRate * length * 0.5),
    dragForce: 1 - (1 - MathUtils.clamp(chain.damping, 0, 1)) ** (frameRate * STEP),
    gravityPower: magnitude * STEP * 0.5,
    gravityDir: magnitude ? gravity.normalize() : new Vector3(0, -1, 0),
  };
}

function gameCenter(joint, source, top, centers) {
  const location = MathUtils.clamp(source.world_damping_location ?? 0, 0, 1);
  const turn = MathUtils.clamp(source.world_damping_rotation ?? 0, 0, 1);
  if (!location && !turn) return;
  const center = new Object3D();
  joint.center = center;
  centers.push({ center, top, location, turn });
}

// Names only tune joints already admitted by the secondary-motion mask.
// Long chains accumulate small rotations, so give these regions tighter cones.
function genericBendLimit(name, settings) {
  const joint = String(name || '').toLowerCase();
  const general = settings.jointMaxBendDegrees;
  if (joint.includes('ribbon')) return settings.ribbonMaxBendDegrees ?? general;
  if (/tail|^dyn_pipe(?:back|side)/.test(joint)) return settings.tailMaxBendDegrees ?? general;
  if (/hip|body_thigh/.test(joint)) return settings.hipMaxBendDegrees ?? general;
  return general;
}

// In a serial chain each joint receives the motion already simulated upstream.
// Carry more of the anchor translation downstream and dissipate residual velocity.
// Read the anchor immediately before Pixiv steps this joint, after its parent.
class FollowingJoint extends VRMSpringBoneJoint {
  followParent(depth) {
    const links = depth + 1;
    this.center = new Object3D();
    this.follow = 1 - 1 / (links * links);
    this.settings.dragForce = 1 - (1 - this.settings.dragForce) ** Math.sqrt(links);
    this.updateCenter();
  }

  updateCenter() {
    this.center.position.setFromMatrixPosition(this.bone.parent.matrixWorld).multiplyScalar(this.follow);
    this.center.updateMatrixWorld(true);
  }

  update(delta) {
    this.updateCenter();
    super.update(delta);
  }
}

function chainTopology(rig, mask) {
  const tops = new Uint32Array(rig.bones.length);
  const depth = new Uint32Array(rig.bones.length);
  const descendants = new Int32Array(rig.bones.length);
  const aims = new Int32Array(rig.bones.length).fill(-1);
  for (let index = rig.bones.length - 1; index >= 0; index--) {
    const parent = rig.bones[index].parent;
    if (mask[index] && parent >= 0 && mask[parent]) descendants[parent] += descendants[index] + 1;
  }
  for (let index = 0; index < rig.bones.length; index++) {
    const parent = rig.bones[index].parent;
    tops[index] = parent < 0 ? index : tops[parent];
    if (!mask[index] || parent < 0 || !mask[parent]) continue;
    depth[index] = depth[parent] + 1;
    if (aims[parent] < 0 || descendants[index] > descendants[aims[parent]]) aims[parent] = index;
  }

  return { aims, depth, tops };
}

function buildState(rig, pose, mask, chains, settings) {
  const { aims, depth, tops } = chainTopology(rig, mask);
  const structure = rigStructure(rig);
  const { tips, positions, matrices } = structure;
  const root = new Object3D();
  const nodes = rig.bones.map(() => new Object3D());
  const springs = rig.bones.map(() => new Object3D());
  rig.bones.forEach((bone, index) => {
    if (bone.parent >= 0) {
      springs[bone.parent].add(nodes[index]);
    } else root.add(nodes[index]);
    nodes[index].add(springs[index]);
  });
  writePose(nodes, pose);
  const colliders = bodyColliders(rig, nodes, structure, mask);
  root.updateMatrixWorld(true);
  // Pixiv refreshes colliderMatrix only in updateWorldMatrix.
  for (const { collider } of colliders) collider.updateWorldMatrix(false, false);
  const manager = new VRMSpringBoneManager();
  const active = [];
  const centers = [];
  for (let index = 0; index < rig.bones.length; index++) {
    if (!mask[index]) continue;
    const parent = rig.bones[index].parent;
    const aim = aims[index];
    const chain = aim >= 0 ? chains?.[aim] : chains?.[index]?.tip;
    if (aim < 0 && parent >= 0 && mask[parent] && !chain) continue;
    let child = aim >= 0 ? nodes[aim] : null;
    if (!child) {
      child = new Object3D();
      if (chain?.offset) child.position.fromArray(chain.offset);
      else child.position.copy(tips[index]);
      springs[index].add(child);
    }
    // Zero-length segments cannot define a spring axis.
    if (child.position.lengthSq() < 1e-18) continue;
    const bindTail = aim < 0 ? child.position.clone().applyMatrix4(matrices[index]) : positions[aim];
    // A game tip inherits the owning segment's timing, gravity and world damping.
    const source = chains?.[aim] ?? chains?.[index];
    const length = positions[index].distanceTo(bindTail);
    const follow = !chain && depth[index] > 0;
    const Joint = follow ? FollowingJoint : VRMSpringBoneJoint;
    const joint = new Joint(
      springs[index],
      child,
      jointSettings(settings, chain, source, length),
      colliderGroup(colliders, rig.bones[index].name, bindTail, chain ? null : child.getWorldPosition(new Vector3())),
    );
    if (follow) joint.followParent(depth[index]);
    if (chain) gameCenter(joint, source, tops[index], centers);
    const degrees = chain ? chain.limit_angle : genericBendLimit(rig.bones[index].name, settings);
    if (degrees > 0 && degrees < 180)
      joint.limit = new VRMSpringBoneLimitCone({
        angle: (degrees * Math.PI) / 180,
      });
    manager.addJoint(joint);
    active.push(index);
  }
  updateCenters(centers, nodes);
  manager.setInitState();
  return {
    rig,
    root,
    nodes,
    springs,
    manager,
    active,
    centers,
    mask: Uint8Array.from(mask),
    chains,
    previous: Float64Array.from(pose),
    remainder: 0,
  };
}

const identity = new Quaternion();
const worldScale = new Vector3();
function updateCenters(centers, nodes) {
  for (const { center, top, location, turn } of centers) {
    nodes[top].matrixWorld.decompose(center.position, center.quaternion, worldScale);
    center.position.multiplyScalar(location);
    center.quaternion.slerp(identity, 1 - turn);
    center.updateMatrixWorld(true);
  }
}

export function createSecondaryMotion(overrides) {
  const settings = { ...SECONDARY_MOTION_SETTINGS, ...overrides };
  let state = null;
  function reset() {
    state = null;
  }
  function apply(rig, pose, mask, elapsed, chains = null, strength = 1) {
    if (!mask || strength <= 0) {
      reset();
      return pose;
    }
    const sameMask =
      state && state.mask.length === mask.length && state.mask.every((value, index) => value === mask[index]);
    if (!state || state.rig !== rig || state.chains !== chains || !sameMask) {
      state = buildState(rig, pose, mask, chains, settings);
      return pose;
    }
    const { nodes, root, manager, springs, active, previous, centers } = state;
    const duration = Number.isFinite(elapsed) ? Math.max(0, Math.min(elapsed, MAX_FRAME_DELTA)) : 0;
    // Interpolate the authored pose at each fixed step so playback rate does
    // not change the number of Pixiv updates or leave moving anchors behind.
    const total = state.remainder + duration;
    const steps = Math.floor((total + 1e-9) / STEP);
    const first = STEP - state.remainder;
    for (let step = 0; step < steps; step++) {
      const alpha = duration > 0 ? Math.min(1, (first + step * STEP) / duration) : 1;
      nodes.forEach((node, index) => {
        const base = index * LOCAL_WIDTH;
        node.position.fromArray(previous, base).lerp(vector.fromArray(pose, base), alpha);
        node.quaternion
          .fromArray(previous, base + 3)
          .slerp(rotation.fromArray(pose, base + 3), alpha)
          .normalize();
        node.scale.fromArray(previous, base + 7).lerp(vector.fromArray(pose, base + 7), alpha);
      });
      root.updateMatrixWorld(true);
      updateCenters(centers, nodes);
      manager.update(STEP);
    }
    state.remainder = Math.max(0, total - steps * STEP);
    previous.set(pose);
    writePose(nodes, pose);
    // Pixiv outputs offsets relative to each animated base transform.
    for (const index of active) {
      const base = index * LOCAL_WIDTH + 3;
      rotation.fromArray(pose, base);
      simulatedRotation.copy(rotation).multiply(springs[index].quaternion).normalize();
      rotation.slerp(simulatedRotation, Math.min(2, strength)).normalize().toArray(pose, base);
    }
    return pose;
  }
  return { apply, reset };
}
