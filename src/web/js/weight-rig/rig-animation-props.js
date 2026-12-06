import {
  Bone,
  BufferAttribute,
  BufferGeometry,
  DetachedBindMode,
  DoubleSide,
  Matrix4,
  MeshStandardNodeMaterial,
  Quaternion,
  Skeleton,
  SkinnedMesh,
  Uint16BufferAttribute,
  Vector3,
} from 'three';
import { invalidateCharacterShadowMap } from '../scene/shadow-invalidation.js';

// Game props that the capture never drew. Extraction skins them in asset space, so
// clip bone transforms apply to them directly. They exist only while a clip is applied:
// hidden at rest, in manual posing and after Stop.
//
// Rigid props are skinned to rig bones. Animated props have their own skeleton: per
// clip, a track gives each prop bone's asset-space transform relative to its placement,
// and the socket's clip transform (none for a null socket) is applied on top. An
// animated prop shows only inside its track's clip window (start..end seconds); its
// animation plays from the window's start and holds its last frame.
//
// A rigid prop with clip windows shows only inside a window of the playing clip; a rigid
// prop without windows (older libraries) shows whenever a clip is applied.
//
// The viewer's Show props toggle (on by default) shows or hides every prop of every game.
//
// Props load per clip: `prepare` names the clips about to play, the backend returns only the
// props those clips show, and a prop already held is reused (it only gains the new clips'
// tracks or windows). Loads run one at a time so a held prop's id list is always current.
const LAYOUT = 'prop-v1';
const TRACK_LAYOUT = 'prop-track-v1';
// Scaling props store each bone's asset-space affine delta: f32 3x4 rows, row-major.
const AFFINE_TRACK_LAYOUT = 'prop-track-v2';
// Per vertex: f32 position/normal/uv (32 bytes), u16x4 joints, f32x4 weights; then u32 indices.
const VERTEX_BYTES = 56;
// Per track frame and prop bone: f32 xyz translation and xyzw quaternion (v1) or 3x4 rows (v2).
const TRACK_FLOATS = { [TRACK_LAYOUT]: 7, [AFFINE_TRACK_LAYOUT]: 12 };
const IDENTITY = new Matrix4();
const ONE = new Vector3(1, 1, 1);

function propMesh(descriptor, buffer, boneCount, textured) {
  const vertices = descriptor.vertex_count;
  const indices = descriptor.index_count;
  const records = new Float32Array(buffer, 0, vertices * 8);
  const joints = new Uint16Array(buffer, vertices * 32, vertices * 4);
  const weights = new Float32Array(buffer, vertices * 40, vertices * 4);
  const triangles = new Uint32Array(buffer, vertices * VERTEX_BYTES, indices);
  const position = new Float32Array(vertices * 3);
  const normal = new Float32Array(vertices * 3);
  const uv = new Float32Array(vertices * 2);
  // Strided copies: a view per vertex would allocate hundreds of thousands of typed
  // arrays on the main thread, the very frames the clip is playing in.
  for (let vertex = 0; vertex < vertices; vertex++) {
    const source = vertex * 8;
    const point = vertex * 3;
    position[point] = records[source];
    position[point + 1] = records[source + 1];
    position[point + 2] = records[source + 2];
    normal[point] = records[source + 3];
    normal[point + 1] = records[source + 4];
    normal[point + 2] = records[source + 5];
    uv[vertex * 2] = records[source + 6];
    uv[vertex * 2 + 1] = records[source + 7];
  }
  // Each prop gets a compact skeleton of only the (rig or prop) bones it uses.
  const palette = [];
  const slots = new Map();
  const skinIndex = new Uint16Array(vertices * 4);
  for (let slot = 0; slot < joints.length; slot++) {
    // Unweighted slots contribute nothing; they reuse the first bone.
    if (!(weights[slot] > 0)) continue;
    const bone = joints[slot];
    if (bone >= boneCount) throw new Error('The prop does not match the loaded rig.');
    if (!slots.has(bone)) {
      slots.set(bone, palette.length);
      palette.push(bone);
    }
    skinIndex[slot] = slots.get(bone);
  }
  const geometry = new BufferGeometry();
  geometry.setAttribute('position', new BufferAttribute(position, 3));
  geometry.setAttribute('normal', new BufferAttribute(normal, 3));
  geometry.setAttribute('uv', new BufferAttribute(uv, 2));
  geometry.setAttribute('skinIndex', new Uint16BufferAttribute(skinIndex, 4));
  geometry.setAttribute('skinWeight', new BufferAttribute(new Float32Array(weights), 4));
  geometry.setIndex(new BufferAttribute(new Uint32Array(triangles), 1));
  // Props without proven textures stay a neutral untextured material.
  const material =
    textured?.material ||
    new MeshStandardNodeMaterial({
      color: 0x9aa0a8,
      metalness: 0.35,
      roughness: 0.5,
      side: DoubleSide,
    });
  // Bones stay outside the scene graph; their world matrices are asset-space deltas,
  // and an identity bind keeps the prop vertices in asset space.
  const bones = palette.map(() => {
    const bone = new Bone();
    bone.matrixAutoUpdate = false;
    bone.matrixWorldAutoUpdate = false;
    return bone;
  });
  const mesh = new SkinnedMesh(geometry, material);
  mesh.name = descriptor.name;
  mesh.userData.animationProp = true;
  mesh.bindMode = DetachedBindMode;
  mesh.bind(
    new Skeleton(
      bones,
      palette.map(() => new Matrix4()),
    ),
    new Matrix4(),
  );
  mesh.frustumCulled = false;
  mesh.matrixAutoUpdate = false;
  // Props join the character's shadow pass like the body meshes do.
  mesh.castShadow = mesh.receiveShadow = true;
  textured?.bind(mesh);
  return { mesh, palette, textured };
}

function disposeProp({ mesh, textured }) {
  mesh.removeFromParent();
  mesh.geometry.dispose();
  textured?.dispose();
  mesh.material.dispose();
  mesh.skeleton.dispose();
}

// Validated per-clip track views of an animated prop, or null when unusable.
function propTracks(descriptor, buffer) {
  const bones = descriptor.bone_count;
  const floats = TRACK_FLOATS[descriptor.tracks.layout];
  if ((descriptor.socket !== null && !Number.isInteger(descriptor.socket)) || !Number.isInteger(bones) || bones < 1)
    return null;
  const tracks = new Map();
  for (const [clip, track] of Object.entries(descriptor.tracks.clips || {})) {
    const { offset, frame_count: frames, duration, start, end } = track || {};
    const size = frames * bones * floats * 4;
    if (
      !Number.isInteger(offset) ||
      !Number.isInteger(frames) ||
      frames < 2 ||
      !(duration > 0) ||
      !(start >= 0) ||
      !(end > start) ||
      offset % 4 ||
      offset + size > buffer.byteLength
    )
      return null;
    tracks.set(clip, {
      values: new Float32Array(buffer, offset, size / 4),
      frames,
      duration,
      start,
      end,
      floats,
    });
  }
  return tracks.size ? tracks : null;
}

// A rigid prop's clip windows as Map clip -> [[start, end], ...], or null when invalid.
function propWindows(descriptor) {
  const raw = descriptor.visible;
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const windows = new Map();
  for (const [clip, pairs] of Object.entries(raw)) {
    if (!Array.isArray(pairs) || !pairs.length) return null;
    const list = [];
    for (const pair of pairs) {
      if (!Array.isArray(pair) || pair.length !== 2) return null;
      const [start, end] = pair;
      if (!Number.isFinite(start) || !Number.isFinite(end) || !(start >= 0) || !(end >= start)) return null;
      list.push([start, end]);
    }
    windows.set(clip, list);
  }
  return windows.size ? windows : null;
}

// The backend answers at most this many clips per prop load.
const MAX_CLIPS_PER_LOAD = 64;

const SAMPLE = {
  translation: new Vector3(),
  next: new Vector3(),
  rotation: new Quaternion(),
  following: new Quaternion(),
  matrix: new Matrix4(),
  rows: new Float32Array(12),
};

// The prop bones' socket-relative transforms at a clip time, set onto the skeleton.
function poseTrack(prop, track, socket, time) {
  const position = Math.max(0, Math.min(1, (time - track.start) / track.duration)) * (track.frames - 1);
  const first = Math.floor(position);
  const second = Math.min(first + 1, track.frames - 1);
  const weight = position - first;
  const bones = prop.animation.boneCount;
  const floats = track.floats;
  prop.palette.forEach((bone, slot) => {
    const a = (first * bones + bone) * floats;
    const b = (second * bones + bone) * floats;
    const values = track.values;
    if (floats === 12) {
      // Adjacent frames are close; interpolating the affine rows keeps scale-to-zero exact.
      const rows = SAMPLE.rows;
      for (let index = 0; index < 12; index++)
        rows[index] = values[a + index] + (values[b + index] - values[a + index]) * weight;
      SAMPLE.matrix.set(...rows, 0, 0, 0, 1);
    } else {
      SAMPLE.translation.fromArray(values, a).lerp(SAMPLE.next.fromArray(values, b), weight);
      SAMPLE.rotation.fromArray(values, a + 3).slerp(SAMPLE.following.fromArray(values, b + 3), weight);
      SAMPLE.matrix.compose(SAMPLE.translation, SAMPLE.rotation, ONE);
    }
    prop.mesh.skeleton.bones[slot].matrixWorld.multiplyMatrices(socket, SAMPLE.matrix);
  });
}

// `materialFor(descriptor, reference, session)` may return {material, bind(mesh), dispose()}
// for a prop with textures; null keeps the untextured material.
// `whenReady(meshes, isCurrent)` resolves once built props can be drawn without
// flashing untextured or stalling on their first frame.
export function createAnimationProps({
  loadProps,
  getScene,
  requestRender,
  materialFor = () => null,
  whenReady = () => Promise.resolve(),
}) {
  let rig = null;
  let generation = 0;
  // Held props by id; `done` holds the clip ids (or null for "every clip") already loaded.
  const props = new Map();
  const done = new Set();
  let queue = Promise.resolve();
  let reference = null;
  let transforms = null;
  let playback = null;
  let showProps = true;
  function visible(prop) {
    if (!transforms || !showProps) return false;
    if (prop.windows) {
      const windows = playback && prop.windows.get(playback.clip);
      return !!windows && windows.some(([start, end]) => playback.time >= start - 1e-6 && playback.time <= end + 1e-6);
    }
    if (!prop.animation) return true;
    const track = playback && prop.animation.tracks.get(playback.clip);
    return !!track && playback.time >= track.start - 1e-6 && playback.time <= track.end + 1e-6;
  }
  function update() {
    const scene = getScene();
    let broken = null;
    for (const prop of props.values()) {
      if (!visible(prop)) {
        prop.mesh.removeFromParent();
        continue;
      }
      try {
        if (prop.animation) {
          // A null socket is a placement fixed in asset space.
          const socket = (prop.animation.socket !== null && transforms.get(prop.animation.socket)) || IDENTITY;
          poseTrack(prop, prop.animation.tracks.get(playback.clip), socket, playback.time);
        } else {
          prop.palette.forEach((bone, slot) => {
            prop.mesh.skeleton.bones[slot].matrixWorld.copy(transforms.get(bone) || IDENTITY);
          });
        }
        prop.mesh.skeleton.update();
        if (prop.mesh.parent !== scene) scene.add(prop.mesh);
      } catch {
        // Props are optional: one that cannot pose is dropped rather than throwing into the
        // playback frame, which would end the clip's animation loop.
        (broken ||= []).push(prop);
      }
    }
    if (broken) {
      broken.forEach((prop) => props.delete(prop.id));
      broken.forEach(disposeProp);
    }
    // Props move every frame, so the cached shadow map must be redrawn with them.
    invalidateCharacterShadowMap({ request: false });
    requestRender();
  }
  function dispose() {
    generation += 1;
    props.forEach(disposeProp);
    props.clear();
    done.clear();
    rig = null;
    transforms = null;
    playback = null;
  }
  async function download(data, size) {
    if (data?.length !== size) return null;
    const response = await fetch(data.url, { cache: 'no-store' });
    // A refused or missing blob is transient: it throws so the clip's load is retried later.
    if (!response.ok) throw new Error('The prop download failed.');
    const buffer = await response.arrayBuffer();
    return buffer.byteLength === size ? buffer : null;
  }
  async function build(target, descriptor, current) {
    const size = descriptor.vertex_count * VERTEX_BYTES + descriptor.index_count * 4;
    if (descriptor.layout !== LAYOUT) return null;
    const animated = !!descriptor.tracks;
    if (animated && !TRACK_FLOATS[descriptor.tracks.layout]) return null;
    const [buffer, trackBuffer] = await Promise.all([
      download(descriptor.data, size),
      animated ? download(descriptor.tracks, descriptor.tracks.length) : null,
    ]);
    if (current !== generation || !buffer) return null;
    const tracks = animated && trackBuffer ? propTracks(descriptor, trackBuffer) : null;
    if (animated && (!tracks || descriptor.socket >= target.bones.length)) return null;
    const windowed = !animated && descriptor.visible !== undefined;
    const windows = windowed ? propWindows(descriptor) : null;
    if (windowed && !windows) return null;
    const textured = materialFor(descriptor, reference, target.animation_session);
    let prop;
    try {
      prop = propMesh(descriptor, buffer, animated ? descriptor.bone_count : target.bones.length, textured);
    } catch (error) {
      textured?.dispose();
      textured?.material?.dispose();
      throw error;
    }
    prop.id = descriptor.id;
    if (animated)
      prop.animation = {
        socket: descriptor.socket,
        boneCount: descriptor.bone_count,
        tracks,
      };
    if (windows) prop.windows = windows;
    // Follow the body's model transform (orientation, placement) every frame.
    prop.mesh.updateMatrixWorld = function updateMatrixWorld() {
      this.matrixWorld.copy(reference?.matrixWorld || IDENTITY);
    };
    return prop;
  }
  // A held prop gains the tracks or windows of newly loaded clips; its geometry is reused.
  async function extend(prop, descriptor, current) {
    if (prop.animation) {
      const trackBuffer = descriptor.tracks ? await download(descriptor.tracks, descriptor.tracks.length) : null;
      if (current !== generation) return null;
      const tracks = trackBuffer ? propTracks(descriptor, trackBuffer) : null;
      if (tracks) tracks.forEach((track, clip) => prop.animation.tracks.set(clip, track));
    } else if (prop.windows) {
      const windows = descriptor.visible ? propWindows(descriptor) : null;
      if (windows) windows.forEach((list, clip) => prop.windows.set(clip, list));
    }
    return null;
  }
  async function load(target, current, clips) {
    const need = clips ? clips.filter((clip) => !done.has(clip)) : done.has(null) ? [] : null;
    if (current !== generation || (need && !need.length)) return;
    const response = await loadProps(target.animation_session, need, [...props.keys()]);
    if (current !== generation) return;
    if (response?.status !== 'ok' || !Array.isArray(response.props)) return;
    // The clips' props download together, in catalog order, so playback never waits on them in turn.
    // One prop failing leaves the rest usable; a failed clip is requested again next time.
    const results = await Promise.allSettled(
      response.props.map((descriptor) => {
        const held = props.get(descriptor.id);
        return held ? extend(held, descriptor, current) : build(target, descriptor, current);
      }),
    );
    const fresh = results
      .filter((result) => result.status === 'fulfilled' && result.value)
      .map((result) => result.value);
    const failed = results.some((result) => result.status === 'rejected');
    if (current === generation && fresh.length) {
      await whenReady(
        fresh.map((prop) => prop.mesh),
        () => current === generation,
      );
    }
    if (current !== generation) {
      fresh.forEach(disposeProp);
      return;
    }
    fresh.forEach((prop) => props.set(prop.id, prop));
    if (!failed) (need || [null]).forEach((clip) => done.add(clip));
    update();
  }
  return {
    // Load the props the `clips` show (every prop when null); a different rig replaces them.
    prepare(target, referenceMesh, clips = null) {
      reference = referenceMesh || null;
      // A rebuilt binding hands back an equal rig under the same session: keep the loaded
      // props (and their textures and pipelines) instead of fetching and compiling again.
      if (!(target === rig || (target?.animation_session && target.animation_session === rig?.animation_session))) {
        dispose();
      }
      rig = target;
      if (!target?.animation_props?.length || !target.animation_session) return;
      const current = generation;
      const wanted = Array.isArray(clips) ? [...new Set(clips.filter((clip) => typeof clip === 'string'))] : null;
      // Props are optional; a failed load keeps the clip playing without them.
      const batches = [];
      if (!wanted) batches.push(null);
      else
        for (let index = 0; index < wanted.length; index += MAX_CLIPS_PER_LOAD)
          batches.push(wanted.slice(index, index + MAX_CLIPS_PER_LOAD));
      for (const batch of batches) queue = queue.then(() => load(target, current, batch)).catch(() => {});
    },
    // `current` is the {clip, time} the pose was sampled at; animated props sync with it.
    apply(next, current = null) {
      transforms = next;
      playback = current && typeof current.clip === 'string' && Number.isFinite(current.time) ? current : null;
      update();
    },
    hide() {
      transforms = null;
      playback = null;
      update();
    },
    // Whether props are shown at all; on by default.
    setShowProps(value) {
      showProps = !!value;
      update();
    },
    get showProps() {
      return showProps;
    },
    dispose,
  };
}
