import { Matrix4, Quaternion, Vector3 } from 'three';
import { getLocale, t } from '../i18n/index.js';
import { mergeClipMorphs, sampleMergedMorphWeights, sampleMorphWeights } from './animation-morphs.js';
import { createIdleBlink, idleBlinkWeight, sampleIdleBlink } from './idle-blink.js';
import {
  createSecondaryMotion,
  intersectSecondaryMasks,
  secondaryBoneChains,
  secondaryBoneMask,
} from './secondary-motion.js';

// The locale-aware natural name order every animation picker shares.
export function sortRigAnimations(items) {
  const locale = getLocale();
  return [...items].sort((left, right) =>
    left.name.localeCompare(right.name, locale, {
      numeric: true,
      sensitivity: 'base',
    }),
  );
}

// The Asset's own clips, then the game-wide shared clips it can play, each locale-sorted.
export function splitRigClips(clips) {
  return {
    own: sortRigAnimations(clips.filter((clip) => !clip.shared)),
    shared: sortRigAnimations(clips.filter((clip) => clip.shared)),
  };
}

// Marks sequences and props paired by clip names rather than game data.
export const BY_NAME_MARK = '\u{1F517}';

function animationOption(item) {
  if (!item.by_name) return new Option(item.name, item.id);
  const option = new Option(`${BY_NAME_MARK} ${item.name}`, item.id);
  option.dataset.tip = t('animation.byNameHint');
  return option;
}

// Every clip picker shows the same locale-sorted order after the Rest option;
// authored sequences and then shared clips follow in their own groups. Returns the combined order.
export function fillRigClipSelect(select, clips, sequences = []) {
  const { own, shared } = splitRigClips(clips);
  const sortedSequences = sortRigAnimations(sequences);
  select.replaceChildren(new Option(t('weightRig.animationRest'), ''));
  own.forEach((clip) => select.add(new Option(clip.name, clip.id)));
  for (const [label, items] of [
    ['weightRig.animationSequences', sortedSequences],
    ['animation.filterShared', shared],
  ]) {
    if (!items.length) continue;
    const group = document.createElement('optgroup');
    group.label = t(label);
    items.forEach((item) => group.appendChild(animationOption(item)));
    select.appendChild(group);
  }
  return [...own, ...sortedSequences, ...shared];
}

function animationError(key) {
  return Object.assign(new Error(t(key)), { translationKey: key });
}

// The bind pose is constant per rig; compute its inverse world matrices once.
const bindCache = new WeakMap();
const translationA = new Vector3();
const translationB = new Vector3();
const rotationA = new Quaternion();
const rotationB = new Quaternion();
const scaleA = new Vector3();
const scaleB = new Vector3();
const LOCAL_WIDTH = 10;
const NO_SEQUENCES = Object.freeze([]);
// Decoded clip data a selected sequence may keep resident (a six-step combo is
// about 17 MiB).
const SEQUENCE_CACHE_BYTES = 128 * 1024 * 1024;

function bindPose(rig) {
  let cached = bindCache.get(rig);
  if (!cached) {
    const worlds = [];
    const scales = rig.bones.map((bone) => new Vector3(...(bone.scale || [1, 1, 1])));
    rig.bones.forEach((bone, index) => {
      const world = new Matrix4().compose(
        new Vector3(...bone.translation),
        new Quaternion(...bone.rotation),
        scales[index],
      );
      if (bone.parent >= 0) world.premultiply(worlds[bone.parent]);
      worlds.push(world);
    });
    const size = rig.bones.length * LOCAL_WIDTH;
    cached = {
      scales,
      inverse: worlds.map((world) => world.invert()),
      worlds: rig.bones.map(() => new Matrix4()),
      // Local-pose scratch: two sampled poses and their blend, kept in double
      // precision so a sampled pose matches direct composition exactly.
      locals: [new Float64Array(size), new Float64Array(size), new Float64Array(size)],
    };
    bindCache.set(rig, cached);
  }
  return cached;
}

// The two frames around a clip time and the blend between them.
function sampledFrames(clip, time) {
  const position = Math.max(0, Math.min(1, time / clip.duration)) * (clip.frame_count - 1);
  const first = Math.floor(position);
  return [first, Math.min(first + 1, clip.frame_count - 1), position - first];
}

// Local translation, rotation and scale per bone (10 numbers) at a clip time.
export function sampleLocalPose(rig, clip, values, time, out, subset = null) {
  const [first, second, alpha] = sampledFrames(clip, time);
  const count = rig.bones.length;
  const width = clip.layout === 'frame-major-tqs-f32le' ? 10 : 7;
  const { scales } = bindPose(rig);
  for (let row = 0; row < (subset ? subset.length : count); row++) {
    const index = subset ? subset[row] : row;
    const a = (first * count + index) * width;
    const b = (second * count + index) * width;
    const target = index * LOCAL_WIDTH;
    translationA.fromArray(values, a).lerp(translationB.fromArray(values, b), alpha).toArray(out, target);
    rotationA
      .fromArray(values, a + 3)
      .slerp(rotationB.fromArray(values, b + 3), alpha)
      .toArray(out, target + 3);
    const scale =
      width === 10 ? scaleA.fromArray(values, a + 7).lerp(scaleB.fromArray(values, b + 7), alpha) : scales[index];
    scale.toArray(out, target + 7);
  }
  return out;
}

const UNIT_SCALE = new Vector3(1, 1, 1);
const motionMatrix = new Matrix4();
const ROOT_MOTION_WIDTH = 7;

// The clip's Animator-space root motion (MotionT.xyz, MotionQ.xyzw) at a clip time.
// Its per-frame track follows the bone transforms and morph weights.
function rootMotionAt({ clip, values }, time, out) {
  const [first, second, alpha] = sampledFrames(clip, time);
  const width = clip.layout === 'frame-major-tqs-f32le' ? 10 : 7;
  const base = clip.frame_count * (clip.bone_count * width + (clip.morphs?.names.length || 0));
  const a = base + first * ROOT_MOTION_WIDTH;
  const b = base + second * ROOT_MOTION_WIDTH;
  translationA.fromArray(values, a).lerp(translationB.fromArray(values, b), alpha);
  rotationA.fromArray(values, a + 3).slerp(rotationB.fromArray(values, b + 3), alpha);
  return out.compose(translationA, rotationA, UNIT_SCALE);
}

// Clips place the character absolutely, while the game moves it by root-motion deltas.
// The offset that starts a clip's root motion at the origin, facing forward, at a clip time;
// null for a clip without a track, which keeps its own placement.
function anchorRootMotion(entry, time) {
  const bone = entry.clip.root_motion?.bone;
  return bone === undefined ? null : { bone, matrix: rootMotionAt(entry, time, new Matrix4()).invert() };
}

// Carry the travel across a step change so the entering clip's root motion starts where
// the leaving one was. A step without a shared root-motion space keeps the offset.
function carryRootMotion(offset, leaving, leaveTime, entering, enterTime) {
  const bone = entering.clip.root_motion?.bone;
  if (bone === undefined || leaving.clip.root_motion?.bone !== bone || (offset && offset.bone !== bone)) return offset;
  const matrix = rootMotionAt(leaving, leaveTime, new Matrix4());
  if (offset) matrix.premultiply(offset.matrix);
  matrix.multiply(rootMotionAt(entering, enterTime, motionMatrix).invert());
  return { bone, matrix };
}

// Move the whole character by a carried offset in its root-motion (Animator) space.
function applyRootMotion(rig, locals, offset) {
  if (!offset || offset.bone >= rig.bones.length) return locals;
  const target = offset.bone * LOCAL_WIDTH;
  motionMatrix
    .compose(
      translationA.fromArray(locals, target),
      rotationA.fromArray(locals, target + 3),
      scaleA.fromArray(locals, target + 7),
    )
    .multiply(offset.matrix)
    .decompose(translationA, rotationA, scaleA);
  translationA.toArray(locals, target);
  rotationA.toArray(locals, target + 3);
  scaleA.toArray(locals, target + 7);
  return locals;
}

// Crossfade two local poses; rotations take the shortest path.
export function blendLocalPose(from, to, weight, out) {
  for (let target = 0; target < out.length; target += LOCAL_WIDTH) {
    translationA.fromArray(from, target).lerp(translationB.fromArray(to, target), weight).toArray(out, target);
    rotationA
      .fromArray(from, target + 3)
      .slerp(rotationB.fromArray(to, target + 3), weight)
      .toArray(out, target + 3);
    scaleA
      .fromArray(from, target + 7)
      .lerp(scaleB.fromArray(to, target + 7), weight)
      .toArray(out, target + 7);
  }
  return out;
}

// Animated world times inverse rest world, per bone.
export function composePose(rig, locals) {
  const { inverse, worlds } = bindPose(rig);
  const result = new Map();
  for (let index = 0; index < rig.bones.length; index++) {
    const target = index * LOCAL_WIDTH;
    const world = worlds[index].compose(
      translationA.fromArray(locals, target),
      rotationA.fromArray(locals, target + 3),
      scaleA.fromArray(locals, target + 7),
    );
    const parent = rig.bones[index].parent;
    if (parent >= 0) world.premultiply(worlds[parent]);
    result.set(index, new Matrix4().multiplyMatrices(world, inverse[index]));
  }
  return result;
}

export function sampleAnimation(rig, clip, values, time) {
  return composePose(rig, sampleLocalPose(rig, clip, values, time, bindPose(rig).locals[0]));
}

// Unreal adds translation and scale locally. Mesh-space aim offsets rotate the
// original component-space pose, then recover each local against its new parent.
export function applyFacialLayer(rig, locals, layer, time, weight) {
  if (!layer || !weight || !layer.clip.keyed_bones.length) return locals;
  const { clip, values } = layer;
  const size = rig.bones.length;
  const mesh = clip.additive === 'mesh';
  const samples = (layer.samples ??= new Float64Array(size * LOCAL_WIDTH));
  const delta = sampleLocalPose(rig, clip, values, time, samples, clip.keyed_bones);
  if (mesh && !layer.worlds) layer.worlds = rig.bones.map(() => new Quaternion());
  const worlds = mesh ? layer.worlds : null;
  if (mesh) {
    rig.bones.forEach(({ parent }, i) => {
      worlds[i].fromArray(locals, i * LOCAL_WIDTH + 3);
      if (parent >= 0) worlds[i].premultiply(worlds[parent]);
    });
  }
  for (const i of clip.keyed_bones) {
    if (rig.bones[i].parent < 0) continue;
    const offset = i * LOCAL_WIDTH;
    for (let axis = 0; axis < 3; axis++) {
      locals[offset + axis] += weight * delta[offset + axis];
      locals[offset + 7 + axis] *= 1 + weight * (delta[offset + 7 + axis] - 1);
    }
    rotationA.identity().slerp(rotationB.fromArray(delta, offset + 3), weight);
    if (mesh) worlds[i].premultiply(rotationA).normalize();
    else
      rotationA
        .multiply(rotationB.fromArray(locals, offset + 3))
        .normalize()
        .toArray(locals, offset + 3);
  }
  if (mesh) {
    rig.bones.forEach(({ parent }, i) => {
      if (parent >= 0)
        rotationA
          .copy(worlds[parent])
          .invert()
          .multiply(worlds[i])
          .toArray(locals, i * LOCAL_WIDTH + 3);
    });
  }
  return locals;
}

export function createRigAnimation({
  getRig,
  loadClip,
  applyPose,
  suspendPhysics,
  prepare,
  notify,
  hasCharacters = () => false,
  // Resolves once the first pose is on screen; the clock starts only then.
  waitForPose = () => Promise.resolve(),
  sequenceCacheBytes = SEQUENCE_CACHE_BYTES,
}) {
  let generation = 0;
  let selected = null;
  let facial = null;
  let facialWeight = 1;
  let facialRequest = 0;
  let facialLoading = false;
  let facialTime = 0;
  let pendingFace = Promise.resolve();
  let clip = null;
  let values = null;
  let playing = false;
  let loading = false;
  let error = null;
  let errorKey = null;
  let time = 0;
  // Clips without facial curves borrow the library's eye-closing shapes. The idle
  // clock runs across loops so short clips still blink.
  let idle = null;
  let idleTime = 0;
  let frame = null;
  let last = 0;
  // Spring-bone chains the clips leave at rest are simulated on top of playback;
  // `elapsed` is the playback time the next pose should advance them by.
  const secondary = createSecondaryMotion();
  let secondaryEnabled = true;
  let secondaryStrength = 0.5;
  let elapsedForPose = 0;
  // A sequence downloads its distinct step clips once, within a byte budget, so
  // step changes never wait for a download; combo steps can leave a fraction of a
  // second after they start. Steps beyond the budget load one handoff ahead.
  let sequence = null;
  let cache = null;
  // With every step clip cached, one merged facial source stays bound for the
  // whole sequence so step changes never rebind mesh morphs.
  let faces = null;
  let step = 0;
  let next = null;
  let outgoing = null;
  // Root-motion travel carried into the active step (null: the clip's own placement).
  let motion = null;
  let fadeElapsed = 0;
  let fadeDuration = 0;
  // Backend loads replace the previous publication, so step downloads never overlap.
  let stepLoad = null;
  // A stable empty list keeps pickers from rebuilding on every tick.
  const sequences = () => getRig()?.animation_sequences || NO_SEQUENCES;
  // A sequence timeline is its steps' start-to-leave spans laid end to end;
  // crossfades overlap the next step's start, so they add no length.
  const span = (entry) => Math.max(0, entry.leave - entry.start);
  const sequenceDuration = () => sequence.steps.reduce((total, entry) => total + span(entry), 0);
  const sequenceTime = () => {
    let offset = 0;
    for (let index = 0; index < step; index++) offset += span(sequence.steps[index]);
    const current = sequence.steps[step];
    return offset + Math.max(0, Math.min(span(current), time - current.start));
  };
  const snapshot = () => ({
    clips: getRig()?.animations || [],
    facialLayers: getRig()?.facial_layers || NO_SEQUENCES,
    facialId: facial?.clip.id || '',
    facialWeight,
    secondaryEnabled,
    secondaryStrength,
    hasSecondary: !!clip?.secondary_bones?.length || !!outgoing?.clip.secondary_bones?.length,
    facialLoading,
    sequences: sequences(),
    // Whether the rig has game props, which the Show props toggle shows or hides.
    hasProps: !!getRig()?.animation_props?.length,
    // Whether the rig draws several characters, which the Hide still characters toggle filters.
    hasCharacters: !!hasCharacters(),
    selected,
    playing,
    loading,
    error,
    errorKey,
    time,
    duration: clip?.duration || 0,
    step: sequence ? step : null,
    stepCount: sequence ? sequence.steps.length : 0,
    sequenceTime: sequence ? sequenceTime() : null,
    sequenceDuration: sequence ? sequenceDuration() : 0,
  });
  const changed = () => notify(snapshot());
  const pose = ({ finalize = !playing } = {}) => {
    const rig = getRig();
    if (!clip || !values || rig?.id !== clip.skeleton_id) return;
    let transforms;
    let morphs;
    // The clip and time props sync with; a crossfade hands over halfway, like morphs.
    let playback = { clip: clip.id, time };
    const elapsed = elapsedForPose;
    elapsedForPose = 0;
    // Clips whose facial weights hold the eyes open carry their own blink channels;
    // paused playback keeps the eyes open.
    const layerTime = facial ? facialTime % facial.clip.duration : 0;
    const overlay = (locals) => applyFacialLayer(rig, locals, facial, layerTime, facialWeight);
    const blink = playing ? idleBlinkWeight(idleTime) : 0;
    if (outgoing && fadeDuration > 0) {
      const weight = Math.min(1, fadeElapsed / fadeDuration);
      const [from, to, blended] = bindPose(rig).locals;
      applyRootMotion(rig, sampleLocalPose(rig, outgoing.clip, outgoing.values, outgoing.time, from), outgoing.motion);
      applyRootMotion(rig, sampleLocalPose(rig, clip, values, time, to), motion);
      const mask = intersectSecondaryMasks(secondaryBoneMask(rig, outgoing.clip), secondaryBoneMask(rig, clip));
      transforms = composePose(
        rig,
        secondary.apply(
          rig,
          overlay(blendLocalPose(from, to, weight, blended)),
          mask,
          elapsed,
          secondaryBoneChains(rig, clip),
          secondaryEnabled ? 2 * secondaryStrength : 0,
        ),
      );
      if (weight < 0.5) playback = { clip: outgoing.clip.id, time: outgoing.time };
      if (faces) {
        morphs = sampleMergedMorphWeights(
          faces,
          [
            [outgoing.clip, outgoing.values, outgoing.time, 1 - weight],
            [clip, values, time, weight],
          ],
          blink,
        );
      } else {
        // Without a merged source each clip keeps its own sparse targets, so
        // facial weights switch halfway.
        morphs =
          weight < 0.5
            ? sampleMorphWeights(outgoing.clip, outgoing.values, outgoing.time, blink)
            : sampleMorphWeights(clip, values, time, blink);
      }
    } else {
      const locals = applyRootMotion(rig, sampleLocalPose(rig, clip, values, time, bindPose(rig).locals[0]), motion);
      transforms = composePose(
        rig,
        secondary.apply(
          rig,
          overlay(locals),
          secondaryBoneMask(rig, clip),
          elapsed,
          secondaryBoneChains(rig, clip),
          secondaryEnabled ? 2 * secondaryStrength : 0,
        ),
      );
      morphs = faces
        ? sampleMergedMorphWeights(faces, [[clip, values, time, 1]], blink)
        : sampleMorphWeights(clip, values, time, blink);
    }
    if (facial?.clip.morphs) {
      const source = sampleMorphWeights(facial.clip, facial.values, layerTime);
      if (morphs) {
        if (facial.body !== morphs) {
          facial.body = morphs;
          facial.merged = mergeClipMorphs([{ morphs }, facial.clip]);
        }
        const merged = facial.merged;
        if (merged) {
          merged.weights.fill(0);
          for (const part of [morphs, source]) {
            const map = merged.maps.get(part);
            part.weights.forEach(
              (value, i) => (merged.weights[map[i]] += value * (part === source ? facialWeight : 1)),
            );
          }
          morphs = merged;
        }
      } else {
        source.weights.forEach((value, i) => (source.weights[i] = value * facialWeight));
        morphs = source;
      }
    }
    // The bones the playing clips key (both during a crossfade) tell which characters stay still.
    const keyed = [clip.keyed_bones, ...(outgoing && fadeDuration > 0 ? [outgoing.clip.keyed_bones] : [])];
    applyPose(transforms, {
      finalize,
      morphs: morphs || sampleIdleBlink(idle, idleTime, playing),
      playback,
      keyed,
    });
  };
  function cancel() {
    if (frame !== null) cancelAnimationFrame(frame);
    frame = null;
  }
  function clearSequence() {
    sequence = null;
    cache = null;
    faces = null;
    step = 0;
    next = null;
    outgoing = null;
    motion = null;
    fadeElapsed = 0;
    fadeDuration = 0;
  }
  // Abandons any pending facial layer download and restarts the layer's clock.
  function cancelFacial() {
    facialRequest++;
    facialLoading = false;
    facialTime = 0;
  }
  function fail(failure, current) {
    if (current !== generation) return;
    cancelFacial();
    facial = null;
    cancel();
    playing = false;
    clip = null;
    values = null;
    idle = null;
    time = 0;
    secondary.reset();
    clearSequence();
    applyPose(null);
    suspendPhysics(false);
    loading = false;
    error = failure.message;
    errorKey = failure.translationKey || null;
    changed();
  }
  // Load the step after the active one in the background.
  function preload(current) {
    const index = (step + 1) % sequence.steps.length;
    const id = sequence.steps[index].clip;
    if (id === clip.id || cache.has(id)) {
      next = cache.get(id) || { clip, values };
      return;
    }
    loadStep(id, current).then(
      (entry) => {
        if (entry && current === generation && sequence) next = entry;
      },
      (failure) => fail(failure, current),
    );
  }
  // Queue a step download behind any in flight; superseded requests are skipped.
  function loadStep(id, current) {
    const rig = getRig();
    const start = () => (current === generation ? loadEntry(rig, id, current) : null);
    // With nothing in flight the download starts now, not a microtask later.
    const result = stepLoad ? stepLoad.then(start) : Promise.resolve(start());
    const settled = result.catch(() => null);
    stepLoad = settled;
    settled.then(() => {
      if (stepLoad === settled) stepLoad = null;
    });
    return result;
  }
  // Seek to a position on the sequence timeline. A resident step clip applies at
  // once; otherwise the current pose holds until that clip has downloaded.
  function seekSequence(value) {
    const total = sequenceDuration();
    let remaining = Math.max(0, Math.min(total, value));
    let index = 0;
    while (index < sequence.steps.length - 1 && remaining >= span(sequence.steps[index])) {
      remaining -= span(sequence.steps[index]);
      index += 1;
    }
    const target = sequence.steps[index];
    // A new generation drops downloads and handoffs queued for the old position.
    const current = ++generation;
    const shown = { clip, values };
    const apply = (entry) => {
      // Replay the travel the earlier steps carry from the first step's origin. Steps no
      // longer resident cannot be replayed, so the seeked step then starts at the origin.
      const resident = (id) => (id === entry.clip.id ? entry : id === shown.clip.id ? shown : cache?.get(id));
      const head = resident(sequence.steps[0].clip);
      motion = head ? anchorRootMotion(head, sequence.steps[0].start) : undefined;
      for (let number = 0; number < index && motion !== undefined; number++) {
        const [leaving, entering] = [number, number + 1].map((at) => resident(sequence.steps[at].clip));
        if (!leaving || !entering) {
          motion = undefined;
          break;
        }
        motion = carryRootMotion(
          motion,
          leaving,
          sequence.steps[number].leave,
          entering,
          sequence.steps[number + 1].start,
        );
      }
      if (motion === undefined) motion = anchorRootMotion(entry, target.start);
      ({ clip, values } = entry);
      step = index;
      time = target.start + remaining;
      next = null;
      outgoing = null;
      fadeElapsed = 0;
      fadeDuration = 0;
      last = performance.now();
      secondary.reset();
      preload(current);
      pose();
      changed();
    };
    const resident = target.clip === clip.id ? { clip, values } : cache?.get(target.clip);
    if (resident) {
      apply(resident);
      return;
    }
    loadStep(target.clip, current).then(
      (entry) => {
        if (entry && current === generation && sequence) apply(entry);
      },
      (failure) => fail(failure, current),
    );
  }
  function beginStep(current) {
    const leaving = sequence.steps[step];
    const index = (step + 1) % sequence.steps.length;
    const enterTime = index === 0 && sequence.cyclic ? sequence.restart : sequence.steps[index].start;
    // Returning to the first step puts the character back at its origin once per pass.
    const carried =
      index === 0
        ? anchorRootMotion(next, enterTime)
        : carryRootMotion(motion, { clip, values }, leaving.leave, next, enterTime);
    outgoing = leaving.fade > 0 ? { clip, values, time: leaving.leave, motion } : null;
    fadeElapsed = 0;
    fadeDuration = leaving.fade;
    ({ clip, values } = next);
    motion = carried;
    next = null;
    step = index;
    time = enterTime;
    if (!outgoing) preload(current);
  }
  function advanceSequence(elapsed) {
    const current = generation;
    if (outgoing) {
      outgoing.time = Math.min(outgoing.time + elapsed, outgoing.clip.duration);
      time = Math.min(time + elapsed, sequence.steps[step].leave);
      fadeElapsed += elapsed;
      if (fadeElapsed >= fadeDuration) {
        outgoing = null;
        preload(current);
      }
      return;
    }
    const leave = sequence.steps[step].leave;
    const reached = time + elapsed;
    time = Math.min(reached, leave);
    // Hold the leaving pose until the next step has downloaded.
    if (time < leave || !next) return;
    beginStep(current);
    // The frame's time past the leave belongs to the entering step, so the handoff
    // frame advances as far as every other frame instead of stalling at the leave.
    if (reached > leave) advanceSequence(reached - leave);
  }
  function tick(now) {
    frame = null;
    if (!playing || !clip) return;
    // Allow display-timing jitter so a 60 Hz display steps every frame.
    if (now - last >= 1000 / 60 - 2) {
      const elapsed = (now - last) / 1000;
      if (sequence) advanceSequence(elapsed);
      else time = (time + elapsed) % clip.duration;
      idleTime += elapsed;
      facialTime += elapsed;
      last = now;
      elapsedForPose = elapsed;
      pose();
      changed();
    }
    frame = requestAnimationFrame(tick);
  }
  function setPlaying(value) {
    playing = !!value && !!clip && !loading;
    cancel();
    if (playing) {
      last = performance.now();
      frame = requestAnimationFrame(tick);
    } else pose();
    changed();
  }
  function stop() {
    generation += 1;
    cancel();
    playing = false;
    loading = false;
    selected = null;
    cancelFacial();
    facial = null;
    facialWeight = 1;
    clip = null;
    values = null;
    idle = null;
    time = 0;
    idleTime = 0;
    error = null;
    errorKey = null;
    secondary.reset();
    clearSequence();
    applyPose(null);
    suspendPhysics(false);
    changed();
  }
  // The clip ids the shown clip or sequence can play: the props they show load on demand.
  function playingClips() {
    if (sequence) return [...new Set(sequence.steps.map((step) => step.clip))];
    return clip ? [clip.id] : [];
  }
  // Download and validate one catalog clip; null when the selection went stale.
  async function loadEntry(rig, id, current) {
    const response = await loadClip(rig.animation_session, id);
    if (current !== generation || getRig() !== rig) return null;
    if (response?.status !== 'ok')
      throw response?.error ? new Error(response.error) : animationError('animation.unavailable');
    const metadata = response.clip;
    const width =
      metadata.layout === 'frame-major-tqs-f32le' && metadata.version === 2
        ? 10
        : (!metadata.layout || metadata.layout === 'frame-major-tq-f32le') &&
            (metadata.version === undefined || metadata.version === 1)
          ? 7
          : 0;
    if (!width) throw animationError('animation.rigMismatch');
    if (metadata.skeleton_id !== rig.id || metadata.bone_count !== rig.bones.length)
      throw animationError('animation.rigMismatch');
    const motionBone = metadata.root_motion?.bone;
    if (metadata.root_motion && !(Number.isInteger(motionBone) && motionBone >= 0 && motionBone < rig.bones.length))
      throw animationError('animation.rigMismatch');
    const download = await fetch(metadata.data.url, { cache: 'no-store' });
    if (!download.ok) throw animationError('animation.downloadFailed');
    const buffer = await download.arrayBuffer();
    if (current !== generation || getRig() !== rig) return null;
    if (
      buffer.byteLength !== metadata.data.length ||
      buffer.byteLength !==
        metadata.frame_count *
          (rig.bones.length * width * 4 +
            (metadata.morphs?.names.length || 0) * 4 +
            (metadata.root_motion ? ROOT_MOTION_WIDTH * 4 : 0))
    )
      throw animationError('animation.downloadIncomplete');
    if (metadata.morphs) {
      const response = await fetch(metadata.morphs.data.url, {
        cache: 'no-store',
      });
      if (!response.ok) throw animationError('animation.downloadFailed');
      const targets = await response.arrayBuffer();
      if (current !== generation || getRig() !== rig) return null;
      if (targets.byteLength !== metadata.morphs.data.length) throw animationError('animation.downloadIncomplete');
      metadata.morphs.buffer = targets;
      metadata.morphs.weights = new Float32Array(metadata.morphs.names.length);
    }
    let blink = null;
    if (!metadata.morphs && metadata.idle_morphs) {
      // Shared eye shapes are optional; a failed download keeps the clip playable.
      try {
        const shapes = await fetch(metadata.idle_morphs.data.url, {
          cache: 'no-store',
        });
        const targets = shapes.ok ? await shapes.arrayBuffer() : null;
        if (targets?.byteLength === metadata.idle_morphs.data.length) {
          blink = createIdleBlink(metadata.idle_morphs, targets);
        }
      } catch {
        blink = null;
      }
      if (current !== generation || getRig() !== rig) return null;
    }
    return { clip: metadata, values: new Float32Array(buffer), blink };
  }
  // The first two steps are always held. Later distinct clips are kept while the
  // cached total stays within budget; downloads are sequential because each
  // backend load replaces the previous publication.
  async function loadSequence(rig, chosen, current) {
    const stored = new Map();
    const held = new Map();
    let bytes = 0;
    let full = false;
    for (const [number, entryStep] of chosen.steps.entries()) {
      let entry = held.get(entryStep.clip) || stored.get(entryStep.clip);
      if (!entry) {
        if (full && number > 1) continue;
        entry = await loadEntry(rig, entryStep.clip, current);
        if (!entry) return null;
      }
      if (number < 2) held.set(entryStep.clip, entry);
      if (!stored.has(entryStep.clip)) {
        const size = entry.values.byteLength + (entry.clip.morphs?.buffer?.byteLength || 0);
        if (!full && bytes + size <= sequenceCacheBytes) {
          stored.set(entryStep.clip, entry);
          bytes += size;
        } else full = true;
      }
    }
    return {
      first: held.get(chosen.steps[0].clip),
      second: held.get(chosen.steps[1].clip),
      stored,
    };
  }
  async function select(id) {
    const rig = getRig();
    const chosen = id ? sequences().find((entry) => entry.id === id) || null : null;
    if (!id || (!chosen && !rig?.animations?.some((entry) => entry.id === id))) {
      stop();
      return;
    }
    // Hold the displayed pose until the replacement is ready.
    cancel();
    playing = false;
    error = null;
    errorKey = null;
    const current = ++generation;
    selected = id;
    cancelFacial();
    loading = true;
    changed();
    try {
      let first;
      let second = null;
      let stored = null;
      if (chosen) {
        const loaded = await loadSequence(rig, chosen, current);
        if (!loaded) return;
        ({ first, second, stored } = loaded);
      } else {
        first = await loadEntry(rig, id, current);
        if (!first) return;
      }
      clearSequence();
      sequence = chosen;
      cache = stored;
      faces =
        chosen && chosen.steps.every((entryStep) => stored.has(entryStep.clip))
          ? mergeClipMorphs([...stored.values()].map((entry) => entry.clip))
          : null;
      next = second;
      clip = first.clip;
      values = first.values;
      idle = first.blink;
      time = chosen ? chosen.steps[0].start : 0;
      // Every clip and sequence starts its root motion at the origin, as the game plays it.
      motion = anchorRootMotion(first, time);
      idleTime = 0;
      loading = false;
      secondary.reset();
      prepare(playingClips());
      suspendPhysics(true);
      pose({ finalize: false });
      await waitForPose();
      if (current !== generation) return;
      setPlaying(true);
    } catch (failure) {
      fail(failure, current);
    }
  }
  // Re-attach the shown clip after what it deforms through changed (the model
  // rig was installed or Physics attached) while it played. A clip still
  // downloading prepares itself once it arrives.
  function rebind() {
    if (!clip || loading) return;
    applyPose(null);
    prepare(playingClips());
    suspendPhysics(true);
    pose();
  }
  async function selectFacial(id) {
    const rig = getRig();
    if (!clip || loading || (id && !rig?.facial_layers?.some((entry) => entry.id === id))) return;
    const request = ++facialRequest;
    const current = generation;
    facialLoading = !!id;
    error = errorKey = null;
    changed();
    try {
      // A new layer publication releases the previous layer's URLs. Serialize
      // downloads within this slot independently of body sequence prefetch.
      if (id) {
        const download = pendingFace.then(() => (request === facialRequest ? loadEntry(rig, id, current) : null));
        pendingFace = download.catch(() => undefined);
        const entry = await download;
        if (!entry || request !== facialRequest || current !== generation) return;
        if (!entry.clip.additive || !Array.isArray(entry.clip.keyed_bones))
          throw animationError('animation.rigMismatch');
        facial = entry;
      } else facial = null;
      facialTime = 0;
      pose();
    } catch (failure) {
      if (request === facialRequest) {
        error = failure.message;
        errorKey = failure.translationKey || null;
      }
    } finally {
      if (request === facialRequest) {
        facialLoading = false;
        changed();
      }
    }
  }
  return {
    snapshot,
    selectFacial,
    setSecondaryMotion({ enabled = secondaryEnabled, strength = secondaryStrength }) {
      secondaryEnabled = !!enabled;
      secondaryStrength = Math.max(0, Math.min(1, Number(strength) || 0));
      if (!secondaryEnabled || !secondaryStrength) secondary.reset();
      if (clip && !loading) pose();
      changed();
    },
    setFacialWeight(value) {
      facialWeight = Math.max(0, Math.min(1, Number(value) || 0));
      if (facial && !loading) pose();
      changed();
    },
    select,
    stop,
    rebind,
    setPlaying,
    // Clips seek in clip seconds; sequences seek along their whole timeline.
    seek(value) {
      if (!clip || loading) return;
      facialTime = Math.max(0, Number(value) || 0);
      if (sequence) {
        seekSequence(Number(value) || 0);
        return;
      }
      time = Math.max(0, Math.min(clip.duration, Number(value) || 0));
      last = performance.now();
      secondary.reset();
      pose();
      changed();
    },
  };
}
