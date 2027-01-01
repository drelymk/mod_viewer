import { Line3, Object3D, Quaternion, Vector3 } from 'three';
import {
  VRMSpringBoneCollider,
  VRMSpringBoneColliderShapeCapsule,
} from '../../lib/pixiv-springbone/three-vrm-springbone-3.7.0.module.min.js';

const vector = new Vector3();
const structures = new WeakMap();
// Fractions of head-to-foot height in bind space.
const BODY = Object.freeze({
  tip: 1 / 16,
  head: 0.065,
  crown: 0.045,
  torso: 0.105,
  chest: 0.085,
  hips: 0.085,
  upperArm: 0.045,
  forearm: 0.035,
  thigh: 0.065,
  calf: 0.045,
});
const axes = [
  new Vector3(1, 0, 0),
  new Vector3(-1, 0, 0),
  new Vector3(0, 1, 0),
  new Vector3(0, -1, 0),
  new Vector3(0, 0, 1),
  new Vector3(0, 0, -1),
];

// A rig without reliable anatomy still has a scale unless all origins coincide.
function typicalLength(rig, positions) {
  const lengths = rig.bones
    .flatMap(({ parent }, i) => (parent < 0 ? [] : [positions[i].distanceTo(positions[parent])]))
    .filter((length) => length > 0)
    .sort((a, b) => a - b);
  return lengths[Math.floor(lengths.length / 2)] ?? 0.1;
}

export function rigStructure(rig) {
  if (structures.has(rig)) return structures.get(rig);
  const worlds = [];
  // Bind orientation is used only to choose the direction of an isolated tip.
  const root = new Object3D();
  for (const bone of rig.bones) {
    const node = new Object3D();
    node.position.fromArray(bone.translation);
    node.quaternion.fromArray(bone.rotation).normalize();
    node.scale.fromArray(bone.scale || [1, 1, 1]);
    if (bone.parent >= 0) worlds[bone.parent].add(node);
    else root.add(node);
    worlds.push(node);
  }
  root.updateMatrixWorld(true);
  const positions = worlds.map((node) => node.getWorldPosition(new Vector3()));
  const matrices = worlds.map((node) => node.matrixWorld.clone());
  const controls = collisionControls(rig, positions);
  const head = positions[controls.head];
  const left = positions[controls.leftFoot];
  const right = positions[controls.rightFoot];
  const down = head && left && right ? left.clone().add(right).multiplyScalar(0.5).sub(head) : new Vector3();
  const height = down.length();
  const tipLength = height ? height * BODY.tip : typicalLength(rig, positions);
  if (!height) down.set(0, -1, 0);
  down.normalize();
  const tips = worlds.map((node, index) => {
    const q = node.getWorldQuaternion(new Quaternion());
    let best = axes[0];
    let score = -Infinity;
    for (const axis of axes) {
      const value = vector.copy(axis).applyQuaternion(q).dot(down);
      if (value > score) {
        score = value;
        best = axis;
      }
    }
    const scale = vector.copy(best).applyMatrix4(node.matrixWorld).distanceTo(positions[index]);
    return best.clone().multiplyScalar(scale ? tipLength / scale : 0);
  });
  const result = { tips, positions, matrices, controls, height, down };
  structures.set(rig, result);
  return result;
}

// Some archive rigs lack explicit humanoid controls. Accept canonical joint
// names only when unique and consistent with the skeleton and its proportions.
export function collisionControls(rig, positions) {
  if (rig.humanoid_controls) return rig.humanoid_controls;
  const aliases = {
    pelvis: ['pelvis', 'hips'],
    chest: ['chest', 'upperchest', 'spine_03'],
    neck: ['neck', 'neck_01'],
    head: ['head'],
  };
  for (const [side, suffix] of [
    ['left', 'l'],
    ['right', 'r'],
  ]) {
    aliases[side + 'Shoulder'] = ['upperarm_' + suffix, side + 'upperarm'];
    aliases[side + 'Elbow'] = ['lowerarm_' + suffix, side + 'lowerarm'];
    aliases[side + 'Hand'] = ['hand_' + suffix, side + 'hand'];
    aliases[side + 'Hip'] = ['thigh_' + suffix, side + 'upperleg', side + 'upleg'];
    aliases[side + 'Knee'] = ['calf_' + suffix, side + 'lowerleg', side + 'leg'];
    aliases[side + 'Foot'] = ['foot_' + suffix, side + 'foot'];
  }
  const byName = new Map();
  rig.bones.forEach((bone, i) => {
    const name = String(bone.name || '').toLowerCase();
    byName.set(name, byName.has(name) ? -1 : i);
  });
  const controls = {};
  for (const [key, names] of Object.entries(aliases)) {
    const index = names.map((name) => byName.get(name)).find((i) => i !== undefined);
    if (!Number.isInteger(index) || index < 0) return {};
    controls[key] = index;
  }
  if (new Set(Object.values(controls)).size !== Object.keys(controls).length) return {};
  for (const chain of [
    ['pelvis', 'chest', 'neck', 'head'],
    ['chest', 'leftShoulder', 'leftElbow', 'leftHand'],
    ['chest', 'rightShoulder', 'rightElbow', 'rightHand'],
    ['pelvis', 'leftHip', 'leftKnee', 'leftFoot'],
    ['pelvis', 'rightHip', 'rightKnee', 'rightFoot'],
  ]) {
    for (let n = 1; n < chain.length; n++) {
      const start = controls[chain[n - 1]],
        end = controls[chain[n]];
      let parent = rig.bones[end].parent;
      while (parent >= 0 && parent !== start) parent = rig.bones[parent].parent;
      if (parent !== start || positions[start].distanceToSquared(positions[end]) < 1e-12) return {};
    }
  }
  const up = positions[controls.head]
    .clone()
    .sub(positions[controls.leftFoot].clone().add(positions[controls.rightFoot]).multiplyScalar(0.5));
  const height = up.length();
  if (height < 1e-6) return {};
  up.normalize();
  const hipHeight = positions[controls.pelvis].clone().sub(positions[controls.head]).dot(up);
  const width = positions[controls.leftHip].distanceTo(positions[controls.rightHip]);
  if (hipHeight > -height * 0.25 || hipHeight < -height * 0.85 || width < height * 0.03 || width > height * 0.5)
    return {};
  return controls;
}

// Approximate the body with capsules in the humanoid control spaces.
// A collider under a simulated joint would create a feedback dependency.
export function bodyColliders(rig, nodes, { controls, positions, matrices, height, down }, mask) {
  if (!height) return [];
  const up = down.clone().negate();
  const result = [];
  function add(start, end, radius, region, extend = 0, attachment = start) {
    const anchor = controls[attachment];
    const beginning = controls[start];
    const finish = controls[end];
    if (!positions[anchor] || !positions[beginning] || !positions[finish]) return;
    for (let i = anchor; i >= 0; i = rig.bones[i].parent) if (mask[i]) return;
    const a = positions[beginning].clone();
    const b = positions[finish].clone().addScaledVector(up, extend * height);
    if (a.distanceToSquared(b) < 1e-12) return;
    const inverse = matrices[anchor].clone().invert();
    const localA = a.clone().applyMatrix4(inverse);
    const localB = b.clone().applyMatrix4(inverse);
    const collider = new VRMSpringBoneCollider(
      new VRMSpringBoneColliderShapeCapsule({
        radius: radius * height,
        tail: localB.sub(localA),
      }),
    );
    collider.position.copy(localA);
    nodes[anchor].add(collider);
    result.push({
      collider,
      line: new Line3(a, b),
      radius: radius * height,
      region,
    });
  }
  add('neck', 'head', BODY.head, 'head', BODY.crown);
  add('pelvis', 'chest', BODY.torso, 'torso');
  add('chest', 'neck', BODY.chest, 'torso');
  add('leftHip', 'rightHip', BODY.hips, 'hips', 0, 'pelvis');
  for (const side of ['left', 'right']) {
    add(side + 'Shoulder', side + 'Elbow', BODY.upperArm, 'arms');
    add(side + 'Elbow', side + 'Hand', BODY.forearm, 'arms');
    add(side + 'Hip', side + 'Knee', BODY.thigh, 'legs');
    add(side + 'Knee', side + 'Foot', BODY.calf, 'legs');
  }
  return result;
}

export function colliderGroup(colliders, name, bindTail, initialTail) {
  const joint = String(name || '').toLowerCase();
  const hair = /hair|head|pigtail/.test(joint);
  const regions = hair
    ? ['head', 'torso', 'arms']
    : /tail|pipeback|pipeside/.test(joint)
      ? ['torso', 'hips', 'legs']
      : /ribbon|skirt|hip|thigh/.test(joint)
        ? ['torso', 'hips', 'arms', 'legs']
        : ['head', 'torso', 'hips', 'arms', 'legs'];
  // Hair can start draped through the chest or arms. Keep bind-clear
  // contacts active so the solver can lift strands out of the opening pose.
  const nearby = colliders.filter(
    ({ line, radius, region, collider }) =>
      regions.includes(region) &&
      (hair ||
        !initialTail ||
        collider.shape.calculateCollision(collider.colliderMatrix, initialTail, 0, vector) > 0) &&
      line.closestPointToPoint(bindTail, true, new Vector3()).distanceTo(bindTail) > radius,
  );
  return nearby.length ? [{ colliders: nearby.map(({ collider }) => collider) }] : [];
}
