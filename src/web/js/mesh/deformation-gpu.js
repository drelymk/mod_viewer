// Shared scalar storage buffers for GPU deformation and lazy CPU tool access.
import * as THREE from 'three/webgpu';
import { storage } from 'three/tsl';
import { getLooseParts } from './loose-parts.js';

let renderer = null;
let gpuAccess = false;
let onDeferredFlush = null;
let precompileRender = null;
// Sessions created with deferUntilCompiled keep their mesh's own buffers until
// their compute pipeline has compiled asynchronously. All of them then bind and
// dispatch in the same task, so a starting clip appears on every mesh at once
// instead of stalling the GPU queue with synchronous pipeline creation.
const compiling = new Set();
const deferred = new Set();
let settledWaiters = [];
// While a caller holds, every dispatch queues so a batch of sessions can start together.
let holds = 0;

export function setAnimationComputeRenderer(value, { onFlush = null, precompile = null } = {}) {
  renderer = value;
  onDeferredFlush = onFlush;
  precompileRender = precompile;
}

function flushDeferred() {
  if (compiling.size || holds) return;
  const ready = [...deferred];
  deferred.clear();
  for (const flush of ready) flush();
  if (ready.length) onDeferredFlush?.();
  settledWaiters.splice(0).forEach((resolve) => resolve());
}

/** Whether a deferred deformation is still waiting for its compute pipeline. */
export function animationComputePending() {
  return compiling.size > 0 || deferred.size > 0 || holds > 0;
}

/** Resolves once no deferred deformation is waiting for its compute pipeline. */
export function animationComputeSettled() {
  if (!animationComputePending()) return Promise.resolve();
  return new Promise((resolve) => settledWaiters.push(resolve));
}

/**
 * Runs `callback` with every deformation dispatch queued. Sessions it creates then start
 * compiling before any session already running moves, so one frame never shows a mix of the
 * old and new poses; the queued poses flush together once nothing is compiling.
 */
export function holdAnimationCompute(callback) {
  holds += 1;
  try {
    return callback();
  } finally {
    holds -= 1;
    flushDeferred();
  }
}

export function withAnimationGpuAccess(callback) {
  const previous = gpuAccess;
  gpuAccess = true;
  try {
    return callback();
  } finally {
    gpuAccess = previous;
  }
}

export function gpuDeformationSupported(sizes) {
  return renderer && sizes.every((bytes) => bytes <= renderer.backend.device.limits.maxStorageBufferBindingSize);
}

export function createGpuDeformation(
  mesh,
  { normal = true, canMirror = () => true, materialize, deferUntilCompiled = false, splitMirror = false },
) {
  if (!renderer) return null;
  const computeRenderer = renderer;
  const inputs = [];
  const outputs = new Map();
  let pending = null;
  // Outputs the pending snapshot has not reached on the CPU yet. With `splitMirror`,
  // `materialize(snapshot, names)` can land one output (a picker reading positions
  // need not pay for normals); otherwise every output lands together.
  const pendingOutputs = new Set();
  let mirroring = false;
  let compute = null;
  let disposed = false;
  let bound = false;
  let ready = !deferUntilCompiled;
  let queued = null;
  function mirror(name = null) {
    if (gpuAccess || mirroring || !pending) return;
    if (name !== null && !pendingOutputs.has(name)) return;
    const snapshot = pending;
    const names = new Set(name !== null && splitMirror ? [name] : pendingOutputs);
    for (const output of names) pendingOutputs.delete(output);
    if (!pendingOutputs.size) pending = null;
    if (!canMirror()) {
      pending = null;
      pendingOutputs.clear();
      return;
    }
    mirroring = true;
    try {
      materialize(snapshot, names);
      for (const output of names) {
        const { data } = outputs.get(output).attribute;
        data.mirroredEpoch = data.poseEpoch;
      }
    } finally {
      mirroring = false;
    }
  }
  const readBuffer = (array, type = 'float') => {
    const attribute = new THREE.StorageBufferAttribute(array, 1);
    inputs.push(attribute);
    return storage(attribute, type, array.length).toReadOnly();
  };
  const writeBuffer = (name) => {
    const original = mesh.geometry.attributes[name];
    // Scalar storage with a three-float vertex stride avoids WGSL vec3 padding.
    const data = new THREE.InterleavedBuffer(original.array, 3);
    // Each dispatch changes the posed vertices without a version bump; consumers that cache
    // CPU-side acceleration structures key on this counter.
    data.poseEpoch = 0;
    // Pose the CPU array currently holds, and a read that does not force a mirror, so a
    // consumer can index the array now and re-measure only when it actually needs the pose.
    data.mirroredEpoch = 0;
    let array = data.array;
    data.peekArray = () => array;
    Object.defineProperty(data, 'array', {
      configurable: true,
      get() {
        mirror(name);
        return array;
      },
      set(value) {
        array = value;
      },
    });
    const attribute = new THREE.InterleavedBufferAttribute(data, 3, 0);
    // A draw may upload this buffer before its first compute dispatch.
    attribute.isStorageBufferAttribute = true;
    const node = storage(data, 'float', array.length);
    outputs.set(name, { original, attribute, version: data.version });
    return node;
  };
  const position = writeBuffer('position');
  const normalBuffer = normal ? writeBuffer('normal') : null;
  function bind() {
    if (bound) return;
    bound = true;
    for (const [name, { original, attribute }] of outputs) {
      mesh.geometry.setAttribute(name, attribute);
      for (const part of getLooseParts(mesh)) {
        if (part.geometry.attributes[name] === original) part.geometry.setAttribute(name, attribute);
      }
    }
  }
  if (!deferUntilCompiled) bind();
  function run(node, snapshot) {
    compute = node;
    withAnimationGpuAccess(() => computeRenderer.compute(compute));
    pending = snapshot;
    for (const output of outputs.keys()) pendingOutputs.add(output);
    for (const { attribute } of outputs.values()) attribute.data.poseEpoch += 1;
    // Rig/shape edits can leave a CPU upload pending in the vertex binding.
    // Mirror once on ownership changes so that upload agrees with this pose.
    for (const output of outputs.values()) {
      const current = output.attribute.data.version;
      if (current !== output.version) mirror();
      output.version = current;
    }
  }
  function flush() {
    if (disposed || !queued) return;
    const { node, snapshot } = queued;
    queued = null;
    bind();
    run(node, snapshot);
  }
  function unqueue() {
    queued = null;
    deferred.delete(flush);
    flushDeferred();
  }
  // Render shaders are cached by material and buffer layout, so an undrawn stand-in
  // with the storage buffers warms what the mesh draws once it binds them. Its
  // geometry shares the mesh's buffers and is never disposed for that reason.
  function standIn() {
    const source = mesh.geometry;
    const geometry = new THREE.BufferGeometry();
    geometry.setIndex(source.index);
    for (const [name, attribute] of Object.entries(source.attributes)) {
      geometry.setAttribute(name, outputs.get(name)?.attribute || attribute);
    }
    geometry.morphAttributes = source.morphAttributes;
    geometry.morphTargetsRelative = source.morphTargetsRelative;
    geometry.groups = source.groups;
    geometry.drawRange = source.drawRange;
    const object = new THREE.Mesh(geometry, mesh.material);
    object.layers.mask = mesh.layers.mask;
    object.castShadow = mesh.castShadow;
    object.receiveShadow = mesh.receiveShadow;
    object.renderOrder = mesh.renderOrder;
    object.frustumCulled = false;
    return object;
  }
  function compile(node) {
    compiling.add(flush);
    // A failed precompile only falls back to building the pipeline on dispatch.
    new Promise((resolve) => resolve(withAnimationGpuAccess(() => computeRenderer.compileComputeAsync(node))))
      .then(() => {
        if (!disposed && precompileRender) return precompileRender(standIn());
      })
      .catch((error) => console.warn('Could not precompile GPU deformation:', error))
      .then(() => {
        ready = true;
        compiling.delete(flush);
        flushDeferred();
      });
  }
  function dispose() {
    if (disposed) return;
    disposed = true;
    pending = null;
    compiling.delete(flush);
    unqueue();
    compute?.dispose();
    // Pinned Three has no BufferAttribute.dispose(). Its attribute manager
    // releases both backend buffers and the render/compute cache entries.
    for (const attribute of inputs) computeRenderer._attributes.delete(attribute);
    for (const [name, { original, attribute }] of outputs) {
      computeRenderer._attributes.delete(attribute);
      computeRenderer._attributes.delete(attribute.data);
      Object.defineProperty(attribute.data, 'array', { value: original.array, writable: true, configurable: true });
      if (!bound) continue;
      original.needsUpdate = true;
      mesh.geometry.setAttribute(name, original);
      for (const part of getLooseParts(mesh)) {
        if (part.geometry.attributes[name] === attribute) part.geometry.setAttribute(name, original);
      }
    }
    mesh.geometry.removeEventListener('dispose', dispose);
  }
  mesh.geometry.addEventListener('dispose', dispose);
  return {
    position,
    normal: normalBuffer,
    readBuffer,
    materialize: () => mirror(),
    dispose,
    discard() {
      pending = null;
      if (queued) unqueue();
    },
    dispatch(node, snapshot) {
      // A rebuilt session compiling elsewhere holds this one too, so every mesh switches together.
      if (ready && !queued && !compiling.size && !holds) {
        bind();
        run(node, snapshot);
        return;
      }
      // Until every deferred pipeline is ready the mesh keeps showing its own
      // buffers (or its last dispatched pose); only the latest requested pose is dispatched. A session always
      // dispatches the same node, which settling flushes.
      queued = { node, snapshot };
      deferred.add(flush);
      if (!compute) {
        compute = node;
        compile(node);
      }
    },
  };
}
