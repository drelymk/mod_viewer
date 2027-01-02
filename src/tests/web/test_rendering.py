"""Real WebGPU output and control visibility with generated inputs."""

import base64
import io
import struct

import pytest
from PIL import Image, ImageChops
from app.assets.loader import AssetLoadResult, AssetMeshPart
from app.assets.loader.models import AssetTexture
from app.runtime import server
from core.geometry.transport import GeometryBlob
from core.materials.profiles import material_profile_for
from core.materials.resolution import render_features
from tests.support.dds_data import dx10_dds, mode6_block, uncompressed_dds

from .payloads import append_stream, model_payload, solid_texture, split_color_dds, textured_payload, weighted_payload
from .support import bridge_calls, expand_weight_rig_sections, mesh_pixel, mesh_pixels, open_model, project_mesh_points, wait_loaded, wait_texture, prepare_compute_clock, set_geometry_blob


def _open_fixture(viewer, payload, extra=None):
    page = viewer({'fixture-01': payload, **(extra or {})})
    open_model(page, 'fixture-01')
    wait_loaded(page, len(payload['meshes']))
    return page


def _activate_rig(page, *, humanoid=False):
    if humanoid:
        page.evaluate("""() => {
          window.modViewer.activeMeshes[0].userData.humanoidRestPositions = new Float32Array([
            -1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 2, 0, -1, 1.5, 0, 1, 1.5, 0,
          ]);
        }""")
    page.locator('#weight-rig-tab').click()
    expand_weight_rig_sections(page)
    page.evaluate("""async () => {
      const {weightRigApi} = await import('./js/weight-rig/weight-rig-core.js');
      window.__rigApi = weightRigApi;
    }""")
    page.wait_for_function('window.__rigApi.getModelRigState().loaded')


@pytest.mark.parametrize('mode', ['shape', 'pose', 'combined', 'swapped', 'sparse'])
def test_compute_animation_gpu_matches_cpu_and_preserves_tool_geometry(module_page, tmp_path, mode):
    from tests.support.animations import compute_mod, load_mod

    ini = compute_mod(tmp_path / 'mod', rotating_pose=True)
    _, built = load_mod(ini, ini.parent)
    entry = next(iter(built.meshes.values()))
    if mode == 'sparse':
        for shape in entry['animation_geometry']['shape_passes']:
            reference = shape['deltas']
            raw = built.geometry.data[reference['offset']:reference['offset'] + reference['length']]
            shape['deltas'] = built.geometry.add(b''.join(raw[index:index + 12] for index in range(0, len(raw), 24)))
    if mode in ('combined', 'swapped'):
        pose = entry['animation_geometry']['pose']
        for vertex, weights in enumerate(((.3, .4, .2, .1), (0, .6, .4, 0), (.5, -.2, .3, .4))):
            struct.pack_into('<4f', built.geometry.data, pose['blend']['weights']['offset'] + vertex * 16, *weights)
            struct.pack_into('<4i', built.geometry.data, pose['blend']['indices']['offset'] + vertex * 16, 0, 1, 0, 1)
        for frame in range(pose['frame_count']):
            offset = pose['frames']['offset'] + (frame * pose['bone_count'] + 1) * 56
            struct.pack_into('<6f4f4f', built.geometry.data, offset,
                             1.2, .8, 1.1, .5, -.1, .2, -.3, 0, 0, -(1 - .3 ** 2) ** .5, -.1, .2, -.05, .1)
    prepare_compute_clock(module_page)
    set_geometry_blob(module_page, built.geometry)
    result = module_page.evaluate('''async ({entry, mode}) => {
      const T = await import('three/webgpu');
      const gpu = await import('./js/mesh/deformation-gpu.js');
      const {decodeF32} = await import('./js/textures/decode.js');
      const runtime = window.__animation, controls = window.__controls;
      const renderer = new T.WebGPURenderer(); renderer._getFallback = null;
      try {await renderer.init();} catch {return {unavailable:true};}
      if (!renderer.backend.isWebGPUBackend || renderer.backend.compatibilityMode) return {unavailable:true};
      renderer._animation.stop();
      renderer.setSize(32,32);
      const errors = [];
      renderer.backend.device.addEventListener('uncapturederror', event => errors.push(event.error.message));
      const payload = structuredClone(entry.animation_geometry);
      if (mode === 'shape' || mode === 'sparse') payload.pose = null;
      if (mode === 'pose') payload.shape_passes = [];
      if (mode === 'combined') payload.coordinate_transform = 'identity';
      if (mode === 'swapped') payload.coordinate_transform = 'swap_yz_negate';
      if (mode === 'sparse') {
        payload.overlay = payload.position_only = true;
      }
      const makeMesh = () => {
        const geometry = new T.BufferGeometry();
        geometry.setAttribute('position',new T.BufferAttribute(decodeF32(entry.pos).slice(),3));
        geometry.setAttribute('normal',new T.BufferAttribute(decodeF32(payload.base_normals).slice(),3));
        geometry.setIndex([0,1,2]);
        const mesh = new T.Mesh(geometry,new T.MeshBasicNodeMaterial());
        mesh.userData.basePositions = geometry.attributes.position.array.slice();
        if (payload.overlay) {
          mesh.userData.humanoidRestPositions = mesh.userData.basePositions.map(value=>value+2);
          mesh.userData.humanoidRestNormals = geometry.attributes.normal.array.slice();
        }
        return mesh;
      };
      const sampleCpu = mesh => ({positions:[...mesh.geometry.attributes.position.array],
        normals:[...mesh.geometry.attributes.normal.array]});
      const cpu = makeMesh();
      runtime.registerAnimatedMesh(cpu,payload.track_id,payload);
      const expected = [];
      const times = [0,16.6,33.4,49.9,66.7,100];
      for (const time of times) {window.__frame(time);expected.push(sampleCpu(cpu));}
      runtime.resetAnimationRuntime(); controls.resetControlState();
      gpu.setAnimationComputeRenderer(renderer);
      const mesh = makeMesh(), rawPosition = mesh.geometry.attributes.position.array;
      const initial = [...rawPosition];
      if (!runtime.registerAnimatedMesh(mesh,payload.track_id,payload)) throw new Error('GPU track registration failed');
      const position = mesh.geometry.attributes.position, normal = mesh.geometry.attributes.normal;
      const scene = new T.Scene();mesh.frustumCulled=false;
      const camera = new T.PerspectiveCamera(60,1,.1,100);camera.position.z=10;
      gpu.withAnimationGpuAccess(()=>renderer.render(scene,camera));
      const retainedBuffers = renderer.info.memory.storageAttributes + renderer.info.memory.attributes;
      scene.add(mesh);
      // Loading can render the new model before its first animation tick.
      gpu.withAnimationGpuAccess(()=>renderer.render(scene,camera));
      const read = async attribute => mode === 'sparse' && attribute === normal ? [...attribute.array]
        : [...new Float32Array(await renderer.getArrayBufferAsync(attribute.data || attribute))];
      const actual = [];
      for (const time of times) {
        window.__frame(time);
        gpu.withAnimationGpuAccess(()=>renderer.render(scene,camera));
        actual.push({positions:await read(position),normals:await read(normal)});
      }
      const lazy = initial.every((value,index)=>rawPosition[index]===value);
      const mirror = sampleCpu(mesh);
      runtime.setAnimationPaused(true);
      const sleeping = window.__pendingFrames()===0;
      mesh.userData.animationSuspended=true;
      position.array.fill(7); position.needsUpdate=true;
      runtime.wakeAnimationRuntime();window.__frame(200);
      const owned = [...position.array];
      mesh.userData.animationSuspended=false;
      runtime.resumeAnimatedMesh(mesh);window.__frame(300);
      gpu.withAnimationGpuAccess(()=>renderer.render(scene,camera));
      const released = sampleCpu(mesh);
      const releasedGpu = await read(position);
      const stable = position===mesh.geometry.attributes.position && normal===mesh.geometry.attributes.normal;
      runtime.resetAnimationRuntime();gpu.setAnimationComputeRenderer(null);
      mesh.geometry.dispose();mesh.material.dispose();cpu.geometry.dispose();cpu.material.dispose();
      await renderer.backend.device.queue.onSubmittedWorkDone();
      const buffers = renderer.info.memory.storageAttributes + renderer.info.memory.attributes;
      renderer.dispose();
      return {expected,actual,lazy,mirror,sleeping,owned,released,releasedGpu,stable,errors,
        cleared:runtime.animationRuntimeSnapshot().clocks,
        buffers,retainedBuffers};
    }''', {'entry': entry, 'mode': mode})
    if result.get('unavailable'):
        pytest.skip('compute animation requires a compatible WebGPU device')
    assert result['errors'] == []
    for expected, actual in zip(result['expected'], result['actual'], strict=True):
        assert actual['positions'] == pytest.approx(expected['positions'], abs=2e-5)
        assert actual['normals'] == pytest.approx(expected['normals'], abs=2e-5)
    assert result['expected'][0]['positions'] != result['expected'][1]['positions']
    assert result['lazy'] and result['sleeping'] and result['stable']
    assert result['mirror']['positions'] == pytest.approx(result['expected'][-1]['positions'])
    assert result['mirror']['normals'] == pytest.approx(result['expected'][-1]['normals'])
    assert result['owned'] == [7] * len(result['owned'])
    assert result['releasedGpu'] == pytest.approx(result['released']['positions'], abs=2e-5)
    assert result['cleared'] == 0
    assert result['buffers'] == result['retainedBuffers']


@pytest.mark.parametrize('influences,morph', [(4, False), (8, False), (8, True)])
def test_asset_gpu_skinning_preserves_weights_normals_parts_and_release(module_page, influences, morph):
    result = module_page.evaluate('''async ({influences,morph}) => {
      const T=await import('three/webgpu');
      const {createSkinningRuntime}=await import('./js/weight-rig/skinning-runtime.js');
      const {createWeightRuntimeState}=await import('./js/weight-rig/weight-runtime.js');
      const cpu=await import('./js/weight-rig/weight-deformation.js');
      const gpu=await import('./js/mesh/deformation-gpu.js');
      const renderer=new T.WebGPURenderer();renderer._getFallback=null;
      try {await renderer.init();} catch {return {unavailable:true};}
      if (!renderer.backend.isWebGPUBackend || renderer.backend.compatibilityMode) return {unavailable:true};
      renderer._animation.stop();renderer.setSize(16,16);gpu.setAnimationComputeRenderer(renderer);
      const errors=[];
      renderer.backend.device.addEventListener('uncapturederror',event=>errors.push(event.error.message));
      const geometry=new T.BufferGeometry();
      geometry.setAttribute('position',new T.Float32BufferAttribute([0,0,0,1,0,0,0,1,0,1,1,0],3));
      geometry.setAttribute('normal',new T.Float32BufferAttribute([0,0,2,0,0,2,0,1,0,1,0,0],3));
      geometry.setIndex([0,1,2,1,3,2]);
      const mesh=new T.Mesh(geometry,new T.MeshBasicNodeMaterial());mesh.frustumCulled=false;
      const part=new T.Mesh(geometry.clone(),mesh.material);
      for (const name of ['position','normal']) part.geometry.setAttribute(name,geometry.attributes[name]);
      mesh.userData.looseParts=[part];
      const runtime=createWeightRuntimeState(),skin=createSkinningRuntime({...runtime,requestRender:()=>{}});
      const state=runtime.stateFor(mesh);
      const baseline=geometry.attributes.position.array.slice(),baseNormals=geometry.attributes.normal.array.slice();
      Object.assign(state,{loaded:true,baselinePositions:baseline,baselineNormals:baseNormals,
        influenceCount:influences,boneIds:[101,207,509],
        indices:Uint32Array.from({length:4*influences},(_,index)=>[101,207,509,101][index%4]),
        weights:Float32Array.from({length:4*influences},(_,index)=>[.2,.3,.1,.15][index%4]),
        poseActiveVertices:new Uint32Array([0,2,3]),poseTransforms:new Map(),poseRotations:new Map()});
      if (morph) state.animationMorph={ranges:new Float32Array([0,0,0,1,1,2,2,2]),
        entries:new Float32Array([0,0,0,2,0,1,0, 0,0,0,1,0,0,1]),weights:new Float32Array(1)};
      const raw=geometry.attributes.position.array,rawNormal=geometry.attributes.normal.array;
      const scene=new T.Scene();
      const camera=new T.PerspectiveCamera(60,1,.1,100);camera.position.z=10;
      renderer.render(scene,camera);
      const retainedBuffers=renderer.info.memory.storageAttributes+renderer.info.memory.attributes;
      scene.add(mesh);renderer.render(scene,camera);
      const expected=[],actual=[];let held=false;
      const read=async attribute=>[...new Float32Array(await renderer.getArrayBufferAsync(attribute.data))];
      for (const angle of [.2,.4,.8]) {
        const rotation=new T.Quaternion().setFromAxisAngle(new T.Vector3(0,0,1),angle);
        state.poseTransforms.set(101,new T.Matrix4().makeRotationFromQuaternion(rotation)
          .scale(new T.Vector3(1.2,.8,1.1)).setPosition(1,2,3));
        state.poseRotations.set(101,rotation);
        state.poseTransforms.set(207,new T.Matrix4().makeTranslation(-1,.5,0));
        state.poseRotations.set(207,new T.Quaternion());
        const basePosition=baseline.slice(),baseNormal=baseNormals.slice();
        if (morph) {
          state.animationMorph.weights[0]=angle;
          basePosition[5]+=2*angle;basePosition[8]+=angle;
          baseNormal[4]+=angle;baseNormal[8]+=angle;
          for(const vertex of [1,2]) {
            const offset=vertex*3,length=Math.hypot(...baseNormal.slice(offset,offset+3));
            for(let axis=0;axis<3;axis++)baseNormal[offset+axis]/=length;
          }
        }
        const positions=basePosition.slice(),normals=baseNormal.slice();
        cpu.applyWeightedTransformDeformationInto(positions,basePosition,state.indices,state.weights,influences,
          state.poseTransforms,state.poseActiveVertices);
        cpu.applyWeightedNormalDeformationInto(normals,baseNormal,state.indices,state.weights,influences,
          state.poseRotations,state.poseActiveVertices);
        expected.push({positions:[...positions],normals:[...normals]});
        skin.applyDeformation(mesh,state,{gpu:true,invalidateShadow:false});
        // The first dispatch waits for its pipeline; the mesh keeps its own buffers meanwhile.
        if (!actual.length) held=!geometry.attributes.position.isInterleavedBufferAttribute;
        await gpu.animationComputeSettled();
        gpu.withAnimationGpuAccess(()=>renderer.render(scene,camera));
        actual.push({positions:await read(geometry.attributes.position),normals:await read(geometry.attributes.normal)});
      }
      const lazy=raw.every((value,index)=>value===baseline[index]) &&
        rawNormal.every((value,index)=>value===baseNormals[index]);
      const shared=part.geometry.attributes.position===geometry.attributes.position;
      // Reading positions (as picking does) leaves the normal mirror pending.
      const positionsOnly=[...geometry.attributes.position.array];
      const normalData=geometry.attributes.normal.data;
      const normalsPending=normalData.mirroredEpoch!==normalData.poseEpoch;
      const mirror={positions:positionsOnly,normals:[...geometry.attributes.normal.array],normalsPending,
        normalsLanded:normalData.mirroredEpoch===normalData.poseEpoch};
      state.poseActiveVertices=new Uint32Array();state.poseTransforms=null;state.poseRotations=null;state.animationMorph=null;
      skin.applyDeformation(mesh,state,{invalidateShadow:false});skin.finalizeDeformationGeometry(mesh,state);
      const restored=[...geometry.attributes.position.array];
      const released=part.geometry.attributes.position===geometry.attributes.position && !state.animationGpu;
      skin.disposeMesh(mesh);part.geometry.dispose();geometry.dispose();mesh.material.dispose();
      await renderer.backend.device.queue.onSubmittedWorkDone();
      const buffers=renderer.info.memory.storageAttributes+renderer.info.memory.attributes;
      renderer.dispose();gpu.setAnimationComputeRenderer(null);
      return {expected,actual,held,lazy,shared,mirror,restored,released,errors,buffers,retainedBuffers};
    }''', {'influences': influences, 'morph': morph})
    if result.get('unavailable'):
        pytest.skip('GPU skinning requires a compatible WebGPU device')
    assert result['errors'] == []
    for expected, actual in zip(result['expected'], result['actual'], strict=True):
        assert actual['positions'] == pytest.approx(expected['positions'], abs=2e-5)
        assert actual['normals'] == pytest.approx(expected['normals'], abs=2e-5)
    assert result['held'] and result['lazy'] and result['shared'] and result['released']
    assert result['mirror']['positions'] == pytest.approx(result['expected'][-1]['positions'])
    assert result['mirror']['normals'] == pytest.approx(result['expected'][-1]['normals'])
    assert result['mirror']['normalsPending'] and result['mirror']['normalsLanded']
    assert result['restored'] == [0,0,0,1,0,0,0,1,0,1,1,0]
    assert result['buffers'] == result['retainedBuffers']


def test_environment_backgrounds_are_independent_of_model_geometry_and_clipping(viewer):
    page = viewer({'fixture-01': model_payload(), 'fixture-02': model_payload()})
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.evaluate("""async () => {
      const s = await import('./js/scene/scene.js'); await s.rendererReady;
      window.__environmentScene = s;
      window.__defaultBackdrop = s.scene.backgroundNode;
      s.setEnvironmentPreset('studio');
    }""")
    page.wait_for_function('window.__environmentScene.scene.backgroundNode?.isNode')
    assert page.evaluate('window.modViewer.activeMeshes.length') == 0
    open_model(page, 'fixture-01')
    wait_loaded(page)
    backgrounds = []
    presets = ['studio', 'indoor', 'outdoor', 'sunset', 'night']
    for preset in presets:
        page.evaluate('id => window.modViewer.setEnvironmentPreset(id)', preset)
        page.wait_for_function('!window.__environmentScene.getEnvironmentDebugState().preparationInFlight')
        independent = page.evaluate("""async () => {
          const s = window.__environmentScene;
          const key = s.scene.children.find(light => light.isDirectionalLight && light.castShadow);
          const presetLights = [];
          s.scene.traverse(light => {
            if(light.isLight && light !== key) presetLights.push(light);
          });
          const snapshot = () => JSON.stringify({
            lights:presetLights.map(light => [light.uuid,light.visible,light.intensity,light.color.getHex()]),
            environment:s.getEnvironmentDebugState().environmentTexture, intensity:s.scene.environmentIntensity,
            generations:s.getEnvironmentDebugState().totalPmremGenerationCount,
          });
          const original = snapshot(), position = key.position.clone();
          s.setKeyLightIntensity(0);
          const disabled = key.intensity === 0 && snapshot() === original;
          s.setKeyLightIntensity(1);
          return disabled && key.intensity === 1 && key.position.equals(position) && snapshot() === original;
        }""")
        assert independent
        colors = []
        for mode in ['direct', 'bloom']:
            previous = page.evaluate('window.modViewer.getRenderCount()')
            page.evaluate("""async mode => {
              const s = await import('./js/scene/scene.js');
              s.setBloomAvailable(true); s.setBloomEnabled(mode.includes('bloom'));
              const {requestRender} = await import('./js/scene/render-scheduler.js'); requestRender();
            }""", mode)
            page.wait_for_function('count => window.modViewer.getRenderCount() > count', arg=previous)
            with Image.open(io.BytesIO(page.screenshot())) as image:
                colors.append(image.convert('RGB').getpixel((700, 250)))
        assert all(max(abs(a-b) for a, b in zip(colors[0], color)) <= 2 for color in colors[1:])
        backgrounds.append(colors[0])
    assert len(set(backgrounds)) == len(presets)
    for preset, expected_color in zip(presets, backgrounds):
        result = page.evaluate("""async preset => {
          const s = await import('./js/scene/scene.js');
          const {Raycaster, Vector2} = await import('three/webgpu');
          const {getViewerRimLook} = await import('./js/mesh/material-profile.js');
          const children = [...s.scene.children];
          s.setEnvironmentPreset(preset);
          // The rim, the key's hue and the floor shadow's shade all follow the preset.
          const rimFollows = () => {
            const look = s.getEnvironmentPreset(), json = JSON.stringify;
            const key = s.scene.children.find(light => light.isDirectionalLight && light.castShadow);
            return json(getViewerRimLook()) === json(look.rim) && json(key.color.toArray()) === json(look.keyColor)
              && json(s.getCharacterShadowDebugState().shade) === json(look.shadowShade);
          };
          const presetRim = rimFollows();
          const presetMirror = s.getEnvironmentDebugState().mirror.shown;
          const presetMirrorShown = s.getEnvironmentDebugState().mirror.presetShown;
          const presetGrass = s.getEnvironmentDebugState().grass.shown;
          const background = s.scene.backgroundNode;
          const moving = s.getEnvironmentPreset().ambientMotion;
          const initial = {near:s.camera.near, far:s.camera.far, position:s.camera.position.clone()};
          // Unclipped, just before: a moving sky (drifting clouds) moves on between
          // this test's earlier screenshot and here, but not between these two frames.
          s.renderer.render(s.scene, s.camera);
          await s.renderer.backend.device.queue.onSubmittedWorkDone();
          const framedFrame = s.renderer.domElement.toDataURL();
          s.camera.near = 0.00001; s.camera.far = 0.01; s.camera.updateProjectionMatrix();
          s.camera.position.addScalar(100);
          s.renderer.render(s.scene, s.camera);
          await s.renderer.backend.device.queue.onSubmittedWorkDone();
          const clippedFrame = s.renderer.domElement.toDataURL();
          const rect = s.renderer.domElement.getBoundingClientRect();
          const isolated = s.scene.children.length === children.length && children.every(c => s.scene.children.includes(c));
          const raycaster = new Raycaster(); raycaster.setFromCamera(new Vector2(), s.camera);
          const picking = raycaster.intersectObjects(s.scene.children, true).every(hit => !hit.object.isSkyMesh);
          s.camera.near = initial.near; s.camera.far = initial.far; s.camera.updateProjectionMatrix();
          s.camera.position.copy(initial.position);
          s.setBloomEnabled(false);
          s.setEnvironmentPreset('default');
          while (s.getEnvironmentDebugState().preparationInFlight) await new Promise(requestAnimationFrame);
          const {mirror} = s.getEnvironmentDebugState();
          return {procedural:background.isNode, isolated, picking, fog:s.scene.fog, rim:presetRim && rimFollows(),
            mirror:!presetMirror && mirror.shown && mirror.active, presetMirrorShown,
            grass:[presetGrass, s.getEnvironmentDebugState().grass.shown],
            clippedFrame, framedFrame, moving, origin:[rect.left,rect.top],
            generations:s.getEnvironmentDebugState().totalPmremGenerationCount,
            restored:s.scene.background.isColor && s.scene.backgroundNode === window.__defaultBackdrop, active:s.getEnvironmentDebugState().environmentActive};
        }""", preset)
        left, top = result.pop('origin')

        def frame_color(key):
            with Image.open(io.BytesIO(base64.b64decode(result.pop(key).split(',', 1)[1]))) as image:
                return image.convert('RGB').getpixel((int(700-left), int(250-top)))

        clipped_color, framed_color = frame_color('clippedFrame'), frame_color('framedFrame')
        assert max(abs(a-b) for a, b in zip(framed_color, clipped_color)) <= 2, (preset, framed_color, clipped_color)
        # A still sky also matches the screenshot taken through the render pipeline earlier.
        if not result.pop('moving'):
            assert max(abs(a-b) for a, b in zip(expected_color, clipped_color)) <= 2, (preset, expected_color, clipped_color)
        assert result == {'procedural': True, 'isolated': True, 'picking': True, 'fog': None, 'rim': True, 'mirror': True,
                          'presetMirrorShown': preset == 'night', 'grass': [preset in ('outdoor', 'sunset'), False],
                          'generations': 6, 'restored': True, 'active': True}
    page.evaluate("window.modViewer.setEnvironmentPreset('indoor')")
    for scale in [0.001, 1000, 1]:
        page.evaluate("""async scale => {
          const s = await import('./js/scene/scene.js');
          const mesh = window.modViewer.activeMeshes[0]; mesh.scale.setScalar(scale);
          s.fitTo([mesh]); s.frameView([mesh]);
        }""", scale)
    # The floor is locked when a model is fitted (even with the key light off),
    # holds through translation, posing/physics invalidation and visibility,
    # and re-anchors only when a quarter turn re-seats the model.
    page.evaluate("""async () => {
      const s = await import('./js/scene/scene.js');
      const {requestRender} = await import('./js/scene/render-scheduler.js');
      const {Box3} = await import('three/webgpu');
      window.__floorStep = async action => {
        const count = window.modViewer.getRenderCount();
        await action(s, window.modViewer.activeMeshes[0]); requestRender();
        while(window.modViewer.getRenderCount() <= count) await new Promise(r => setTimeout(r, 10));
        const box = new Box3().setFromObject(window.modViewer.activeMeshes[0]);
        const {ground} = s.getEnvironmentDebugState(), shadow = s.getCharacterShadowDebugState();
        return {ground, lock:shadow.groundLockCount, groundHeight:shadow.groundHeight, groundVisible:shadow.groundVisible,
          frustum:shadow.shadowFrustum,
          base:[box.min.y, (box.min.x + box.max.x) / 2, (box.min.z + box.max.z) / 2]};
      };
    }""")

    def step(action):
        return page.evaluate(f'window.__floorStep({action})')

    def on_base(state):
        floor = [state['ground']['height'], *state['ground']['center']]
        return max(abs(a - b) for a, b in zip(floor, state['base'])) < 1e-6

    loaded = step('async () => {}')
    assert on_base(loaded) and loaded['groundVisible']
    held = [
        step("async (s, mesh) => s.translateModel([mesh], [0.5, 0.25, -0.5])"),
        step("async (s, mesh) => {mesh.scale.multiplyScalar(1.002); s.invalidateCharacterShadowGeometry();}"),
        step("async (s, mesh) => {mesh.visible = false; s.invalidateCharacterShadowVisibility();}"),
        step("async (s, mesh) => {mesh.visible = true; s.setKeyLightIntensity(0); s.translateModel([mesh], [0, 0.25, 0]);}"),
    ]
    assert all(state['ground'] == loaded['ground'] and state['lock'] == loaded['lock'] for state in held)
    assert not on_base(held[0]) and not held[-1]['groundVisible']
    # A posing-sized bound change keeps the shadow frustum extent and moves it
    # only by whole shadow-map texels, so shadow edges do not shimmer.
    before, after = held[0]['frustum'], held[1]['frustum']
    for low, high in ((0, 1), (2, 3)):
        extent = before[high] - before[low]
        assert abs((after[high] - after[low]) - extent) < 1e-9
        texels = ((after[low] + after[high]) - (before[low] + before[high])) / 2 / (extent / 2048)
        assert abs(texels - round(texels)) < 1e-6
    refitted = step("async (s, mesh) => s.fitTo([mesh])")
    assert on_base(refitted) and refitted['lock'] == loaded['lock'] + 1
    turned = step("async (s, mesh) => {s.setKeyLightIntensity(1); s.rotateModelHorizontalQuarterTurn([mesh]);}")
    assert on_base(turned) and turned['ground'] != refitted['ground'] and turned['groundVisible']
    assert abs(turned['groundHeight'] - turned['ground']['height']) < 1e-3
    # Playback replaces geometry bounds with padded posed boxes; Reset View
    # during playback must still seat the floor on the rest-pose base.
    reset = step("""async (s, mesh) => {
      mesh.geometry.boundingBox.min.y -= 0.5; s.invalidateCharacterShadowGeometry(); s.resetView();
    }""")
    assert reset['ground'] == refitted['ground'] and reset['lock'] == turned['lock'] + 1
    assert reset['ground']['height'] > reset['base'][0] + 0.4
    page.evaluate('window.modViewer.activeMeshes[0].geometry.computeBoundingBox()')
    page.locator('#view-gizmo .gizmo-axis[data-axis="z"][data-sign="1"]').press('Enter')
    page.locator('#camera-reset-view-btn').click()
    page.set_viewport_size({'width': 1400, 'height': 950})
    point = project_mesh_points(page, [[0.25, 0.25, 0]])[0]
    page.mouse.click(*point)
    assert page.locator('.draw-item.selected').count() == 1
    open_model(page, 'fixture-02')
    wait_loaded(page)
    assert page.evaluate('window.modViewer.getEnvironmentPreset().id') == 'indoor'
    assert page.evaluate('window.__environmentScene.getEnvironmentDebugState().totalPmremGenerationCount') == 6
    before = page.evaluate('window.modViewer.getRenderCount()')
    page.wait_for_timeout(250)
    assert page.evaluate('window.modViewer.getRenderCount()') == before
    assert errors == []


def test_environment_switches_prepare_off_the_frame_path(viewer):
    page = viewer({'fixture-01': model_payload()})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    result = page.evaluate("""async ids => {
      const s = await import('./js/scene/scene.js');
      const { requestRender } = await import('./js/scene/render-scheduler.js');
      const frames = async count => {
        for (let i = 0; i < count; i++) { requestRender(); await new Promise(requestAnimationFrame); }
      };
      await frames(4);
      // A synchronous pipeline stalls every frame until the GPU process compiles it.
      const device = s.renderer.backend.device, createRenderPipeline = device.createRenderPipeline;
      const nodes = s.renderer._nodes, getForRender = nodes.getForRender;
      const meshes = new Set(window.modViewer.activeMeshes);
      let sync = [], rebuilt = 0;
      device.createRenderPipeline = descriptor => {
        sync.push(descriptor.label);
        return createRenderPipeline.call(device, descriptor);
      };
      nodes.getForRender = (renderObject, useAsync = false) => {
        if (meshes.has(renderObject.object) && nodes.get(renderObject).nodeBuilderState === undefined) rebuilt++;
        return getForRender.call(nodes, renderObject, useAsync);
      };
      const applied = () => { sync = []; };
      window.addEventListener(s.ENVIRONMENT_APPLIED_EVENT, applied);
      const switches = [];
      try {
        for (const id of ids) {
          const previous = s.getEnvironmentPreset().id;
          s.setEnvironmentPreset(id);
          const kept = s.getEnvironmentPreset().id === previous;
          const faded = s.getEnvironmentDebugState().loadingFade;
          while (s.getEnvironmentPreset().id !== id || s.getEnvironmentDebugState().preparationInFlight) await frames(1);
          await frames(6);
          switches.push({id, kept, faded, syncAfterSwap: sync, fadedAfterSwap: s.getEnvironmentDebugState().loadingFade});
        }
      } finally {
        window.removeEventListener(s.ENVIRONMENT_APPLIED_EVENT, applied);
        device.createRenderPipeline = createRenderPipeline;
        nodes.getForRender = getForRender;
      }
      return {switches, rebuilt};
    }""", ['outdoor', 'studio', 'night', 'default', 'outdoor'])
    # A preset's first visit keeps the shown one, faded, until it is prepared; a prepared
    # preset shows at once. Neither builds a pipeline when drawn, and the model's shaders stay.
    def switch(id, kept):
        return {'id': id, 'kept': kept, 'faded': kept, 'syncAfterSwap': [], 'fadedAfterSwap': False}

    assert result == {'switches': [
        switch('outdoor', True),
        switch('studio', True),
        switch('night', True),
        switch('default', False),
        switch('outdoor', False),
    ], 'rebuilt': 0}, result


def test_portrait_map_switch_reuses_shader_graphs(viewer):
    payload = model_payload(3)
    profile = material_profile_for("silver_palace", "svp").to_metadata()
    payload["metadata"]["material_profiles"][profile["id"]] = profile
    paint, field = "diffuse::paint.png", "light_map::field.png"
    payload["textures"] = {paint: solid_texture((205, 180, 160)), field: solid_texture((125, 0, 0))}
    for entry, layer in zip(payload["meshes"].values(), ("face", "ring", "lash"), strict=True):
        proof = dict(features=[], textures={}, bindings=dict(tex_key=paint), portrait=dict(layer=layer))
        if layer == "face":
            proof.update(features=["face_sdf"], textures=dict(face_sdf=field))
            proof["portrait"]["blush"] = dict(model="mirrored_uv", center=[0.5, 0.5], offset_x=0.12,
                                              offset_y=0, offset_y_scale=0.1, radius_scale=0.01,
                                              width=0.1, smooth=0.7, color=[1, 0.5, 0.5])
        else:
            entry["blend_mode"] = "translucent"
        entry.update(tex_key=paint, material_profile_id=profile["id"], material_features=proof,
                     material_kind="face" if layer == "face" else "eye")
    page = _open_fixture(viewer, payload)
    wait_texture(page, role="face_sdf")
    result = page.evaluate("""async () => {
      const {setTextureDisplayMode} = await import('./js/scene/render-modes.js');
      const {renderer} = await import('./js/scene/scene.js');
      const meshes = modViewer.activeMeshes;
      const {requestRender} = await import('./js/scene/render-scheduler.js');
      for (let i = 0; i < 6; i++) { requestRender(); await new Promise(requestAnimationFrame); }
      const nodes = renderer._nodes, original = nodes.getForRender;
      const rebuilt = [];
      nodes.getForRender = function(object, ...args) {
        if (meshes.includes(object.object) && !this.get(object).nodeBuilderState)
          rebuilt.push(object.material.userData.gameMaterial.portrait.layer);
        return original.call(this, object, ...args);
      };
      try {
        for (const mode of ['diffuse-normal', 'diffuse', 'none', 'all']) {
          setTextureDisplayMode(mode, meshes);
          await new Promise(requestAnimationFrame);
          await new Promise(requestAnimationFrame);
          for (const mesh of meshes) {
            if (mesh.material.userData.gameMaterial.portraitEnabled.value !== (mode === 'all')) throw Error(mode);
          }
        }
        return rebuilt;
      } finally {
        nodes.getForRender = original;
      }
    }""")
    assert result == []


def test_webgpu_texture_and_visibility_reach_the_frame(viewer):
    payload = model_payload()
    payload['meshes']['mesh-00'].update(
        tex_key='diffuse::texture-01.png', texture_pool_id='pool-01',
        conditions=[[{'var': 'input01', 'value': '1', 'negate': False}]])
    payload['textures'] = {'diffuse::texture-01.png': solid_texture((240, 24, 24))}
    payload['texture_pools'] = {'pool-01': [{'tex_key': 'diffuse::texture-01.png', 'label': 'texture-01'}]}
    payload['controls']['toggles'] = {'KeyFixture': {
        'name': 'control-01', 'ini': 'source-01.ini', 'section': 'KeyFixture', 'wired': True,
        'vars': [{'var': 'input01', 'default': '1', 'values': ['1', '0']},
                 {'var': 'input02', 'default': '0', 'values': ['0', '1']}],
    }}
    payload['state']['defaults'] = {'input01': '1', 'input02': '0'}
    page = _open_fixture(viewer, payload)
    backend = page.evaluate("""async () => {
      const {renderer, rendererReady} = await import('./js/scene/scene.js');
      await rendererReady;
      return renderer.backend.isWebGPUBackend === true && renderer.backend.compatibilityMode !== true;
    }""")
    assert backend
    wait_texture(page)
    before = mesh_pixel(page)
    assert before[0] > before[1] + 25 and before[0] > before[2] + 25
    page.locator('#toggle-list .toggle-cycle-btn').first.click()
    page.wait_for_function('!window.modViewer.activeMeshes[0].visible')
    assert page.evaluate("""async () => {
      const {getControlState} = await import('./js/editing/control-state.js');
      return getControlState();
    }""") == {'input01': '0', 'input02': '1'}
    hidden = mesh_pixel(page)
    assert sum(abs(a - b) for a, b in zip(before, hidden)) > 60
    page.locator('#toggle-list .toggle-cycle-btn').first.click()
    page.wait_for_function('window.modViewer.activeMeshes[0].visible')
    restored = mesh_pixel(page)
    assert max(abs(a - b) for a, b in zip(before, restored)) < 15


def test_emission_bloom_render_graph_lifecycle(module_page):
    result = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const {createViewportRenderPipeline} = await import('./js/scene/viewport-render-pipeline.js');
      const renderer = new T.WebGPURenderer({antialias:true, samples:4});
      renderer._getFallback = null;
      const errors = [];
      renderer.onError = info => errors.push(info.message);
      renderer.setPixelRatio(1); renderer.setSize(320,320);
      document.body.append(renderer.domElement);
      await renderer.init();
      const scene = new T.Scene(); scene.background = new T.Color(0x203040);
      const ambient = new T.AmbientLight(0xffffff,1); scene.add(ambient);
      const key = new T.DirectionalLight(0xffffff,0); key.position.set(0,0,3); scene.add(key);
      const camera = new T.PerspectiveCamera(45,1,0.01,10);
      camera.position.z = 3;
      const standard = M.createGameMaterial(null,0xcccccc,{hasUv:false});
      const physical = M.createGameMaterial(profile,0xcccccc);
      M.setGameMaterialRimEnabled(standard,false); M.setGameMaterialRimEnabled(physical,false);
      const plate = new T.Mesh(new T.PlaneGeometry(2,2),standard);
      const contact = new T.Mesh(new T.BoxGeometry(0.65,0.65,0.09),physical);
      contact.position.z = 0.05;
      const emissionMaterial = new T.MeshStandardNodeMaterial({color:0,emissive:0xff6600});
      const emission = new T.Mesh(new T.PlaneGeometry(0.2,0.2),emissionMaterial);
      emission.position.set(-0.65,0.65,0.02);
      const transparentMaterial = new T.MeshStandardNodeMaterial({color:0xffffff,transparent:true,opacity:0.5});
      const transparent = new T.Mesh(new T.PlaneGeometry(0.2,0.2),transparentMaterial);
      transparent.position.set(0.65,0.65,0.02);
      const helperMaterial = new T.MeshBasicNodeMaterial({color:0xffffff});
      const helper = new T.Mesh(new T.PlaneGeometry(0.2,0.2),helperMaterial);
      helper.position.set(0.65,-0.65,0.02);
      const meshes = [plate,contact,emission,transparent];
      scene.add(...meshes,helper);
      const pipeline = createViewportRenderPipeline({renderer,scene,camera});
      const capture = async () => {
        await new Promise(requestAnimationFrame); pipeline.render();
        await renderer.backend.device.queue.onSubmittedWorkDone();
        return {image:renderer.domElement.toDataURL(), state:pipeline.getDebugState()};
      };
      try {
        const direct = await capture();
        pipeline.setBloomAvailable(true); pipeline.setBloomEnabled(true);
        const bloom = await capture();
        const memory = renderer.info.memory.textures;
        pipeline.setBloomSuppressedByWireframe(true);
        const wire = await capture();
        pipeline.setBloomSuppressedByWireframe(false);
        pipeline.setBloomSuppressedByDebug(true);
        const debug = await capture();
        pipeline.setBloomSuppressedByDebug(false);
        const repeated = await capture();
        const stableMemory = renderer.info.memory.textures === memory;
        pipeline.setBloomAvailable(false);
        const restored = await capture();
        return {direct,bloom,wire,debug,repeated,restored,stableMemory,errors,webgpu:renderer.backend.isWebGPUBackend===true};
      } finally {
        pipeline.dispose();
        for(const mesh of [...meshes,helper]) mesh.geometry.dispose();
        for(const material of [standard,physical]) {M.disposeGameMaterial(material); material.dispose();}
        emissionMaterial.dispose(); transparentMaterial.dispose(); helperMaterial.dispose();
        await renderer.dispose();
      }
    }""", material_profile_for('genshin', 'gimi').to_metadata())

    def pixels(name):
        data = result[name]['image'].split(',', 1)[1]
        with Image.open(io.BytesIO(base64.b64decode(data))) as image:
            return image.convert('RGB').copy()

    direct = pixels('direct')
    assert ImageChops.difference(direct, pixels('bloom')).getbbox()
    for name in ['direct', 'wire', 'debug', 'restored']:
        assert result[name]['state']['activeRenderMode'] == 'direct'
        assert pixels(name).tobytes() == direct.tobytes()
    assert result['bloom']['state']['activeRenderMode'] == 'bloom'
    assert pixels('bloom').tobytes() == pixels('repeated').tobytes()
    assert result['stableMemory'] and result['webgpu'] and result['errors'] == []


@pytest.mark.parametrize("kind,slot", [("face", "_FaceSdfMap"), ("eye", "_EyeMaskWithMatcap"), ("hair", "_LightMapTex")])
def test_native_binding_follows_live_semantics_visibility_and_replacement_rollback(viewer, kind, slot):
    payload = model_payload(2)
    profile = material_profile_for("genshin", "gimi").to_metadata()
    payload["metadata"]["material_profiles"][profile["id"]] = profile
    paint, field = "diffuse::01.png", "light_map::02.png"
    payload["textures"] = {paint: solid_texture((205, 180, 160)), field: solid_texture((125, 0, 0))}
    for entry in payload["meshes"].values():
        entry.update(tex_key=paint, material_profile_id=profile["id"], material_kind=kind)
    proof = dict(features=["face_sdf"], textures={slot: field}, bindings={"tex_key": paint})
    if kind == "hair":
        proof["features"] = ["hair_map", "normal_b_id", "light_map_ao"]
        proof["textures"]["_BumpMap"] = "normal_map::03.png"
        payload["textures"]["normal_map::03.png"] = solid_texture((128, 128, 255))
    if kind == "eye":
        proof["features"] = ["layered_iris"]
        proof["iris"] = dict(size=1, intensity=0.5, layers=[
            dict(slot="iris_layer_1", scale=0, intensity=1, additive=False)])
        proof["textures"].update(_BaseMatcapTex="diffuse::04.png", _ParallaxLayer1Tex="diffuse::05.png")
        payload["textures"].update({"diffuse::04.png": solid_texture((60, 100, 120)),
                                    "diffuse::05.png": solid_texture((180, 160, 100))})
    payload["meshes"]["mesh-00"]["material_features"] = render_features(proof, material_profile_for("genshin", "gimi"))
    page = _open_fixture(viewer, payload)
    role = {"face": "face_sdf", "eye": "eye_mask", "hair": "light_map"}[kind]
    if kind == "hair":
        wait_texture(page, role="normal_map")
    wait_texture(page, role=role)
    if kind == "eye":
        wait_texture(page, role="iris_layer_1")
        wait_texture(page, role="eye_matcap")
    page.evaluate("""async ({entries, profiles, role}) => {
      const [a,b] = modViewer.activeMeshes;
      const {setMeshTextureState,refreshMeshTexture} = await import('./js/mesh/mesh-factory.js');
      const {updateMeshSemantics} = await import('./js/mesh/mesh-state.js');
      const field = () => window.__getTexture(a.material,role);
      if (role === 'eye_mask') {
        for (const slot of ['eye_matcap','iris_layer_1']) {
          if (window.__getTexture(a.material,slot).colorSpace !== 'srgb') throw Error('iris color space');
        }
      }
      const initial = field();
      if (role === 'light_map') {
        if (a.userData.lightMapKey || a.userData.normalMapKey) throw Error('primary assignment changed');
        const flags = a.material.userData.gameMaterial.packed.flags.value;
        if (flags.x!==1 || flags.y!==1) throw Error('missing packed evidence');
      }
      if (initial.colorSpace !== '' || a.material === b.material) throw Error('incorrect native material sharing');
      const update = meshes => updateMeshSemantics(meshes,{materialProfiles:profiles}).success;
      const off = {...entries['mesh-00'],material_features:null};
      const users = await import('./js/mesh/texture-users.js');
      const keys = users.textureUserKeys(a);
      Object.defineProperty(a.userData,'textureRequestsDeferred',{configurable:true,
        get(){throw Error('binding failure');}});
      const applied = update({...entries,'mesh-00':off});
      delete a.userData.textureRequestsDeferred;
      if (applied || field()!==initial || !keys.every(key=>users.textureUsers(key).has(a)))
        throw Error('binding failure lost texture state');
      const broken = {...entries['mesh-01'],get conditions(){throw Error('fixture rollback')}};
      if (update({'mesh-00':off,'mesh-01':broken}) || field()!==initial || !a.userData.materialFeatures)
        throw Error('lost binding after rollback');
      if (!update({...entries,'mesh-00':off}) || field()) throw Error('stale binding');
      if (!update(entries) || field()!==initial) throw Error('failed to restore binding');
      if (role === 'face_sdf' || role === 'eye_mask') {
        const original = entries['mesh-00'];
        const missing = structuredClone(original.material_features);
        delete missing.renderTextures[role];
        const geometry = a.geometry;
        const graph = () => a.material.userData.gameMaterialSource;
        const enabled = () => role === 'face_sdf' ? graph().faceSdf : !!graph().iris;
        if (!enabled() || !update({...entries,'mesh-00':{...original,material_features:missing}}) || enabled())
          throw Error('missing descriptor did not disable graph');
        const plain = a.material;
        if (!update(entries) || !enabled() || a.material === plain || a.geometry !== geometry)
          throw Error('descriptor did not rebuild graph');
        const specialized = a.material;
        const alternate = structuredClone(original.material_features);
        alternate.renderTextures[role] += '-alternate';
        if (!update({...entries,'mesh-00':{...original,material_features:alternate}}) || a.material !== specialized)
          throw Error('compatible key rebuilt graph');
        if (!update(entries) || a.material !== specialized || a.geometry !== geometry)
          throw Error('restored descriptor changed graph');
      }
      a.visible=false;
      setMeshTextureState(a,{diffuse:'diffuse::03.png'},{render:false});
      if (field() || a.userData.materialFeatures) throw Error('changed diffuse');
      setMeshTextureState(a,{diffuse:entries['mesh-00'].tex_key},{render:false});
      if (field()) throw Error('hidden request');
      a.visible=true;
      refreshMeshTexture(a);
      if (field()!==initial) throw Error('lost binding after toggle');
    }""", dict(entries=payload["meshes"], profiles=payload["metadata"]["material_profiles"], role=role))


@pytest.mark.parametrize("embedded", [False, True])
def test_layered_iris_preserves_unmasked_pixels_and_requires_every_layer(module_page, embedded):
    import numpy as np

    result = module_page.evaluate("""async ([profile, embedded]) => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const {updateFaceFrame} = await import('./js/mesh/face-frame.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(64,4,{depthBuffer:false});
      renderer.setRenderTarget(target);
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const iris = {size:1,intensity:0.5,layers:[
        {slot:'iris_layer_1',scale:0,intensity:1,additive:false},
        {slot:'iris_layer_2',scale:-0.08,intensity:1,additive:true}]};
      if (embedded) {
        Object.assign(iris,{embedded:true,radius:0.45,feather:0.01});
        Object.assign(iris.layers[1],{scale:0.028,depth:0.4});
      }
      const material = M.createGameMaterial(profile,0xffffff,{iris});
      const mesh = new T.Mesh(new T.PlaneGeometry(2,2),material);
      mesh.userData.materialEvidence={iris}; scene.add(mesh);
      const textures = [];
      function strip(fn) {
        const pixels = Array.from({length:64},(_,i)=>fn(i)).flat();
        const t = new T.DataTexture(new Uint8Array(pixels),64,1);
        textures.push(t); t.needsUpdate=true; return t;
      }
      const layer = strip(i=>[0,90,0,i===40?255:0]);
      const maps = {diffuse:strip(()=>[50,60,70,255]),
        eye_mask:strip(i=>embedded?[0,0,125,255]:[0,0,0,i>=16&&i<48?255:0]),
        eye_matcap:strip(()=>[0,0,125,255]),
        iris_layer_1:strip(i=>[i===32?100:30,0,0,255])};
      if (embedded) delete maps.eye_matcap;
      const state = {baselinePositions:mesh.geometry.attributes.position.array,
        indices:new Uint32Array(4), weights:new Float32Array(4).fill(1), influenceCount:1};
      async function sample(angle,last) {
        updateFaceFrame(mesh,state,new Map([[0,new T.Matrix4().makeRotationY(angle)]]));
        M.updateGameMaterialTextures(mesh,{...maps,iris_layer_2:last});
        renderer.render(scene,camera);
        const data = await renderer.readRenderTargetPixelsAsync(target,0,0,64,4);
        return Array.from({length:64},(_,i)=>Array.from(data.slice(4*i,4*i+3)));
      }
      const result = [await sample(0,null),await sample(0,layer),await sample(1,layer),
        await sample(-1,layer),await sample(0,null)];
      M.disposeGameMaterial(material); material.dispose(); mesh.geometry.dispose();
      textures.forEach(t=>t.dispose()); renderer.setRenderTarget(null); target.dispose(); renderer.dispose();
      return result;
    }""", [material_profile_for("genshin", "gimi").to_metadata(), embedded])
    baseline, front, left, right, restored = map(np.asarray, result)
    assert np.array_equal(baseline, restored)
    for sample in (front, left, right):
        assert np.array_equal(sample[:16], baseline[:16])
        assert np.array_equal(sample[48:], baseline[48:])
        assert sample[:, 0].argmax() == 32 and sample[32, 2] > baseline[32, 2]
    assert front[:, 1].argmax() == 40
    assert {left[:, 1].argmax(), right[:, 1].argmax()} == ({38, 42} if embedded else {37, 43})


def test_native_ramp_tints_only_the_key_and_normal_strength_tracks_the_verified_map(module_page):
    result = module_page.evaluate("""async ([profile, normalProfile]) => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const S = await import('./js/mesh/material-sharing.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const light = new T.DirectionalLight(0xffffff,2);
      light.position.z = 2; scene.add(light);
      const target = new T.RenderTarget(4,4,{depthBuffer:false});
      renderer.setRenderTarget(target);
      const geometry = new T.PlaneGeometry(2,2);
      const ramp = {rgb:'00ff00'.repeat(256)+'ff0000'.repeat(256),strength:1};
      const material = M.createGameMaterial(profile,0xffffff,{hasUv:true,ramp});
      const mesh = new T.Mesh(geometry,material);
      scene.add(mesh);
      const diffuse = new T.DataTexture(new Uint8Array([180,180,180,255]),1,1);
      diffuse.needsUpdate = true;
      M.setFaceKeyLight(light);
      const sample = async (enabled) => {
        M.updateGameMaterialTextures(mesh,{diffuse,rampEnabled:enabled});
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,4,4);
        return Array.from(pixels.slice(0,3));
      };
      const baseline = await sample(false), tinted = await sample(true), restored = await sample(false);
      mesh.userData.materialProfile = normalProfile;
      mesh.userData.materialFeatures = {
        renderTextures:{normal_map:'normal_map::one'},
        features:['normal_strength'],normal_strength:0.5};
      const strength = (key) => {
        mesh.userData.normalMapKey = key;
        M.updateGameMaterialTextures(mesh,{normal_map_y_sign:-1,normal_map_strength:S.normalStrength(mesh)});
        return material.userData.gameMaterial.normalScaleNode.value.toArray();
      };
      const scales = [strength('normal_map::one'),strength('normal_map::two')];
      M.disposeGameMaterial(material); material.dispose(); diffuse.dispose();
      renderer.setRenderTarget(null); target.dispose(); geometry.dispose(); renderer.dispose();
      return {baseline,tinted,restored,scales};
    }""", [material_profile_for('wuwa', 'wwmi').to_metadata(),
            material_profile_for('genshin', 'gimi').to_metadata()])
    assert result["baseline"] == result["restored"]
    assert result["tinted"][0] > result["tinted"][1] + 20
    assert result["scales"] == [[0.5, -0.5], [1, -1]]


@pytest.mark.parametrize("api", ["gimi", "rabbitfx"])
def test_verified_normal_strength_renders_and_restores_for_each_profile(module_page, api):
    profile = material_profile_for("genshin", api).to_metadata()
    samples = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const {syncMaterialFeatures} = await import('./js/mesh/mesh-factory.js');
      const {normalStrength} = await import('./js/mesh/material-eligibility.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(4,4,{depthBuffer:false});
      renderer.setRenderTarget(target);
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z=2;
      const key = new T.DirectionalLight(0xffffff,2);
      key.position.set(1.4,0.3,2); scene.add(key);
      const geometry = new T.PlaneGeometry(2,2);
      const material = M.createGameMaterial(profile,0xffffff,{hasUv:true});
      const mesh = new T.Mesh(geometry,material); scene.add(mesh);
      const texture = bytes => {
        const t = new T.DataTexture(new Uint8Array(bytes),1,1);
        t.needsUpdate=true; return t;
      };
      const paint = texture([180,160,140,255]), normal = texture([220,140,255,255]);
      const data = mesh.userData;
      Object.assign(data,{materialProfile:profile,texKey:'diffuse::paint',normalMapKey:'normal_map::one'});
      const proof = scale => ({features:['normal_strength'],normal_strength:scale,
        bindings:{tex_key:'diffuse::paint',normal_map_key:'normal_map::one'},
        renderTextures:{normal_map:'normal_map::one'}});
      const sample = async (scale,key) => {
        data.materialEvidence=proof(scale); data.normalMapKey=key;
        syncMaterialFeatures(mesh);
        const strength=normalStrength(mesh);
        M.updateGameMaterialTextures(mesh,{diffuse:paint,normal_map:normal,
          normal_map_strength:strength,normal_map_y_sign:-1});
        renderer.render(scene,camera);
        const pixels=await renderer.readRenderTargetPixelsAsync(target,0,0,4,4);
        return {strength,pixel:Array.from(pixels.slice(0,3))};
      };
      const zero=await sample(0,'normal_map::one');
      const two=await sample(2,'normal_map::one');
      const changed=await sample(2,'normal_map::other');
      const restored=await sample(2,'normal_map::one');
      M.disposeGameMaterial(material); material.dispose();
      paint.dispose(); normal.dispose(); geometry.dispose(); target.dispose(); renderer.dispose();
      return {zero,two,changed,restored};
    }""", profile)
    assert [samples[key]["strength"] for key in ("zero", "two", "changed", "restored")] == [0, 2, 1, 2]
    assert samples["zero"]["pixel"] != samples["two"]["pixel"]
    assert samples["two"]["pixel"] == samples["restored"]["pixel"]


@pytest.mark.parametrize("kind", ["face", "standard", "embedded"])
def test_native_graphs_render_only_for_supported_profiles(module_page, kind):
    profiles = [material_profile_for("genshin", api).to_metadata() for api in ("gimi", "rabbitfx")]
    samples = module_page.evaluate("""async ([profiles,kind]) => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const {materialConstruction} = await import('./js/mesh/material-construction.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(4,4,{depthBuffer:false});
      renderer.setRenderTarget(target);
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z=2;
      const light = new T.DirectionalLight(0xffffff,2);
      light.position.set(1,0,0.3); scene.add(light); M.setFaceKeyLight(light);
      const geometry = new T.PlaneGeometry(2,2);
      const texture = bytes => {
        const t = new T.DataTexture(new Uint8Array(bytes),1,1); t.needsUpdate=true; return t;
      };
      const paint=texture([180,140,120,255]), mask=texture([0,0,0,255]), layer=texture([255,0,0,255]);
      const result = [];
      for (const profile of profiles) {
        const evidence={features:[kind==='face'?'face_sdf':'layered_iris'],
          renderTextures:{diffuse:'diffuse::paint',face_sdf:'light_map::face',
            eye_mask:'light_map::mask',iris_layer_1:'diffuse::layer'},
          iris:{size:1,intensity:1,layers:[{slot:'iris_layer_1',scale:0,intensity:1}]}};
        if (kind==='standard') evidence.renderTextures.eye_matcap='diffuse::base';
        if (kind==='embedded') Object.assign(evidence.iris,{embedded:true,radius:0.45,feather:0.02});
        const material=M.createGameMaterial(profile,0xffffff,materialConstruction(profile,evidence,{hasUv:true}));
        const mesh=new T.Mesh(geometry,material);
        Object.assign(mesh.userData,{materialKind:kind==='face'?'face':'eye',materialKindReliable:true});
        scene.add(mesh);
        async function sample(bound) {
          M.updateGameMaterialTextures(mesh,{diffuse:paint,...(bound?
            {face_sdf:mask,eye_mask:mask,eye_matcap:layer,iris_layer_1:layer}: {})});
          renderer.render(scene,camera);
          return Array.from(await renderer.readRenderTargetPixelsAsync(target,0,0,4,4));
        }
        result.push([await sample(false),await sample(true)]);
        scene.remove(mesh); M.disposeGameMaterial(material); material.dispose();
      }
      paint.dispose(); mask.dispose(); layer.dispose(); geometry.dispose(); target.dispose(); renderer.dispose();
      return result;
    }""", [profiles, kind])
    assert samples[0][0] != samples[0][1]
    assert samples[1][0] == samples[1][1]


@pytest.mark.parametrize("sdf", [False, True])
def test_face_light_fades_to_ordinary_skin_at_sides_and_jaw(module_page, sdf):
    ordinary, face = module_page.evaluate("""async ([profile, sdf]) => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const light = new T.DirectionalLight(0xffffff,2);
      light.position.set(1,0,-0.25);
      M.setFaceKeyLight(light);
      const target = new T.RenderTarget(64,33);
      renderer.setRenderTarget(target);
      const geometry = new T.PlaneGeometry(2,2);
      const material = M.createGameMaterial(profile,0xffffff,{faceSdf:sdf});
      const mesh = new T.Mesh(geometry,material);
      scene.add(mesh,light);
      const paint = new T.DataTexture(new Uint8Array([200,160,140,255]),1,1);
      paint.needsUpdate = true;
      const sample = async enabled => {
        if (sdf) {
          mesh.userData.materialKind = 'face';
          mesh.userData.materialEvidence = {features:['face_sdf']};
        } else {
          mesh.userData.materialKindOverride = enabled ? 'face' : null;
        }
        M.updateGameMaterialTextures(mesh,{diffuse:paint,face_sdf:sdf && enabled ? paint : null});
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,64,33);
        return [[32,16],[40,16],[51,16],[63,16],[32,30],[32,2]].map(
          ([x,y]) => pixels[4*(64*y+x)]);
      };
      const result = [await sample(false),await sample(true)];
      M.disposeGameMaterial(material); material.dispose(); paint.dispose();
      renderer.setRenderTarget(null); target.dispose(); geometry.dispose(); renderer.dispose();
      return result;
    }""", [material_profile_for('genshin', 'gimi').to_metadata(), sdf])
    center, inner, cheek, side, jaw, forehead = [abs(a - b) for a, b in zip(face, ordinary, strict=True)]
    assert center == inner and center > cheek > side, (face, ordinary)
    assert side <= 1 and jaw == 0 and forehead > jaw, (face, ordinary)


def test_face_sdf_mirrors_linear_map_and_restores_unbound_lighting(module_page):
    samples = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const light = new T.DirectionalLight(0xffffff,1);
      scene.add(light);
      const target = new T.RenderTarget(4,4,{depthBuffer:false});
      renderer.setRenderTarget(target);
      const geometry = new T.PlaneGeometry(2,2);
      const material = M.createGameMaterial(profile,0xffffff,{faceSdf:true});
      const mesh = new T.Mesh(geometry,material);
      scene.add(mesh);
      const diffuse = new T.DataTexture(new Uint8Array([180,140,120,255]),1,1);
      const sdf = new T.DataTexture(new Uint8Array([0,0,0,0,255,0,0,255]),2,1);
      diffuse.needsUpdate = sdf.needsUpdate = true;
      M.setFaceKeyLight(light);
      const sample = async (x,z,map) => {
        light.position.set(x,0,z);
        M.updateGameMaterialTextures(mesh,{diffuse,face_sdf:map});
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,4,4);
        return [pixels[0],pixels[12]];
      };
      const result = [await sample(1,0,null),await sample(-1,0,sdf),await sample(1,0,sdf),
        await sample(-0.001,1,sdf),await sample(0.001,1,sdf),await sample(1,0,null)];
      light.color.setRGB(0,0,1);
      // Let the renderer refresh its per-frame light color before readback.
      await new Promise(requestAnimationFrame);
      result.push(await sample(0,1,sdf));
      light.intensity = 0;
      scene.add(new T.AmbientLight(0xffffff,0.4));
      await new Promise(requestAnimationFrame);
      result.push(await sample(0,1,sdf),await sample(0,1,null));
      M.disposeGameMaterial(material); material.dispose(); diffuse.dispose(); sdf.dispose();
      renderer.setRenderTarget(null); target.dispose(); geometry.dispose(); renderer.dispose();
      return result;
    }""", material_profile_for('genshin', 'gimi').to_metadata())
    baseline, left, right, front_left, front_right, restored, blue, ambient, ordinary = samples
    assert max(blue) <= 1  # No red from a blue key.
    assert ambient == ordinary and min(ambient) > 0
    assert baseline == restored
    assert left == right[::-1] and abs(left[0] - left[1]) > 12
    assert front_left == front_right and abs(front_left[0] - front_left[1]) <= 1


@pytest.mark.parametrize("kind", ["face", "eye"])
def test_unbound_native_techniques_restore_studio_lighting(module_page, kind):
    result = module_page.evaluate("""async ([profile, kind]) => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(4,4,{depthBuffer:false});
      renderer.setRenderTarget(target);
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const light = new T.DirectionalLight(0xffffff,2);
      light.position.set(0.3,0.1,2);
      scene.add(light);
      M.setFaceKeyLight(light);
      const iris = {size:1,intensity:0.5,layers:[{slot:'iris_layer_1',scale:0,intensity:1}]};
      const native = M.createGameMaterial(profile,0xffffff,kind==='face'?{faceSdf:true}:{iris});
      const plain = M.createGameMaterial(profile,0xffffff);
      const geometry = new T.PlaneGeometry(2,2), mesh = new T.Mesh(geometry,native);
      Object.assign(mesh.userData,{materialKind:kind,materialKindReliable:true});
      scene.add(mesh);
      const paint = new T.DataTexture(new Uint8Array([180,140,120,255]),1,1);
      const map = new T.DataTexture(new Uint8Array([0,0,0,255]),1,1);
      paint.needsUpdate = map.needsUpdate = true;
      async function sample(material, maps) {
        mesh.material = material;
        M.updateGameMaterialTextures(mesh,maps);
        renderer.render(scene,camera);
        return Array.from(await renderer.readRenderTargetPixelsAsync(target,0,0,4,4));
      }
      const bound = kind==='face' ? {diffuse:paint,face_sdf:map} :
        {diffuse:paint,eye_mask:map,eye_matcap:map,iris_layer_1:map};
      await sample(native,bound);
      const unbound = await sample(native,Object.fromEntries(Object.keys(bound).filter(k=>k!=='diffuse').map(k=>[k,null])));
      const ordinary = await sample(plain,{diffuse:paint});
      for (const material of [native,plain]) { M.disposeGameMaterial(material); material.dispose(); }
      paint.dispose(); map.dispose(); geometry.dispose(); target.dispose(); renderer.dispose();
      return {unbound,ordinary};
    }""", [material_profile_for("genshin", "gimi").to_metadata(), kind])
    assert max(abs(a - b) for a, b in zip(result["unbound"], result["ordinary"], strict=True)) <= 1


def test_character_fill_tracks_camera_and_tints_shaded_normals(module_page):
    samples = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const material = M.createGameMaterial(null,0xffffff);
      M.setGameMaterialRimEnabled(material,false);
      const mesh = new T.Mesh(new T.PlaneGeometry(4,4),material);
      mesh.rotation.x = 1.2;
      scene.add(mesh,new T.AmbientLight(0xffffff,0.35));
      const target = new T.RenderTarget(4,4);
      renderer.setRenderTarget(target);
      const sample = async roll => {
        camera.rotation.z = roll;
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,1,1,1,1);
        return Array.from(pixels.slice(0,3));
      };
      try {
        const {setCharacterLighting} = await import('./js/mesh/character-lighting.js');
        scene.background = new T.Color(0x456789);
        const background = async () => Array.from(await renderer.readRenderTargetPixelsAsync(target,0,0,1,1));
        const shade = await sample(0), fill = await sample(Math.PI);
        const before = await background();
        setCharacterLighting('warmth',100);
        const warm = await sample(Math.PI), after = await background();
        setCharacterLighting('warmth',0);
        setCharacterLighting('cameraFill',0);
        const fixed = await sample(0), rolled = await sample(Math.PI);
        setCharacterLighting('shadowTint',0);
        const neutral = await sample(0);
        setCharacterLighting('ambientFill',0);
        const dim = await sample(0);
        setCharacterLighting('cameraFill',100);
        setCharacterLighting('shadowTint',100);
        setCharacterLighting('ambientFill',100);
        const restored = await sample(0);
        const key = new T.DirectionalLight(0xffffff,1);
        key.position.set(1,0,0); scene.add(key);
        setCharacterLighting('diffuseWrap',0);
        const grazing = await sample(0);
        setCharacterLighting('lightCoverage',200);
        const extended = await sample(0);
        key.position.set(0,1,0);
        const back = await sample(0);
        setCharacterLighting('lightCoverage',100);
        const backDefault = await sample(0);
        key.position.set(1,0,0);
        setCharacterLighting('diffuseWrap',100);
        const wrapped = await sample(0);
        scene.remove(key);
        const color = M.createGameMaterial(null,0xd49b82);
        M.setGameMaterialRimEnabled(color,false);
        mesh.material = color;
        try {
          const studio = await sample(Math.PI);
          setCharacterLighting('studioShading',0);
          const original = await sample(Math.PI);
          setCharacterLighting('studioShading',100);
          const full = await sample(Math.PI);
          return {shade,fill,warm,before,after,fixed,rolled,neutral,dim,restored,grazing,extended,back,backDefault,wrapped,studio,original,full};
        } finally {
          M.disposeGameMaterial(color); color.dispose();
        }
      } finally {
        renderer.setRenderTarget(null); target.dispose(); mesh.geometry.dispose();
        M.disposeGameMaterial(material); material.dispose(); renderer.dispose();
      }
    }""")
    shade, fill = samples['shade'], samples['fill']
    assert shade == samples['restored']
    assert samples['before'] == samples['after']
    warm = samples['warm']
    assert warm[0] > fill[0] + 15 and warm[2] < fill[2] - 25
    assert abs(warm[1] - fill[1]) <= 6
    assert min(shade) > 80 and shade[2] > shade[0] + 12, samples
    assert fill[0] > shade[0] + 20, samples
    assert samples['fixed'] == samples['rolled']
    assert max(samples['neutral']) - min(samples['neutral']) <= 1
    assert min(samples['neutral']) > max(samples['dim']) + 50
    assert samples['extended'][0] > samples['grazing'][0]
    assert samples['back'] == samples['backDefault']
    assert samples['wrapped'][0] > samples['grazing'][0] + 20
    original, studio, full = samples['original'], samples['studio'], samples['full']
    assert original[0] + 8 < studio[0] < full[0] < 255, samples
    assert studio[0] * original[2] > original[0] * studio[2], samples


def test_studio_shading_shapes_key_highlights_and_lit_hulls(module_page):
    samples = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const O = await import('./js/scene/outline-renderer.js');
      const {setCharacterLighting} = await import('./js/mesh/character-lighting.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const key = new T.DirectionalLight(0xffffff,1);
      key.position.set(0,0,1);
      M.setFaceKeyLight(key);
      const material = M.createGameMaterial(null,0x404040);
      M.setGameMaterialRimEnabled(material,false);
      const mesh = new T.Mesh(new T.PlaneGeometry(4,4),material);
      scene.add(mesh,key,new T.AmbientLight(0xffffff,0.55));
      const target = new T.RenderTarget(4,4);
      renderer.setRenderTarget(target);
      const sample = async (strength,kind='unknown') => {
        setCharacterLighting('studioShading',strength);
        Object.assign(mesh.userData,{materialKind:kind,materialKindReliable:true});
        M.updateGameMaterialTextures(mesh,{});
        O.updateOutlineLight(key,camera);
        renderer.render(scene,camera);
        return (await renderer.readRenderTargetPixelsAsync(target,1,1,1,1))[0];
      };
      try {
        const original = await sample(0), cloth = await sample(100);
        const skin = await sample(100,'face'), hair = await sample(100,'hair');
        const restored = await sample(0,'hair');
        key.position.z = -1;
        const back = await sample(0), shaded = await sample(100);
        // Isolate the inverted hull from its owner's depth and color.
        mesh.rotation.y = Math.PI;
        material.colorWrite = material.depthWrite = false;
        material.needsUpdate = true;
        O.attachOutline(mesh);
        O.setOutlinesEnabled(true);
        const lit = await sample(100), ink = await sample(0);
        key.position.z = 1;
        const dark = await sample(100);
        O.setMeshSelectionOutline(mesh,true);
        const selected = await sample(100);
        return {original,cloth,skin,hair,restored,back,shaded,lit,ink,dark,selected};
      } finally {
        O.detachOutline(mesh);
        renderer.setRenderTarget(null); target.dispose(); mesh.geometry.dispose();
        M.disposeGameMaterial(material); material.dispose(); renderer.dispose();
      }
    }""")
    assert samples['original'] == samples['restored'], samples
    assert samples['cloth'] < samples['skin'] < samples['hair'], samples
    assert samples['shaded'] < samples['back'], samples
    assert samples['dark'] < samples['lit'] - 10, samples
    assert samples['ink'] <= 2 and samples['selected'] == 255, samples


def test_archive_surface_channels_and_unbinding(module_page):
    result = module_page.evaluate("""async profiles => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const key = new T.DirectionalLight(0xffffff,1);
      key.position.set(0,0,2);
      scene.add(key);
      const target = new T.RenderTarget(4,4,{depthBuffer:false});
      renderer.setRenderTarget(target);
      const diffuse = new T.DataTexture(new Uint8Array([100,60,30,255]),1,1);
      diffuse.needsUpdate = true;
      const map = new T.DataTexture(new Uint8Array(4),1,1);
      const geometry = new T.PlaneGeometry(2,2);
      const results = [];
      for (const profile of profiles) {
        const material = M.createGameMaterial(profile,0xffffff);
        M.setGameMaterialRimEnabled(material,false);
        const mesh = new T.Mesh(geometry,material);
        scene.add(mesh);
        const sample = async (channels,emit=false) => {
          if(channels) {map.image.data.set(channels); map.needsUpdate=true;}
          M.updateGameMaterialTextures(mesh,{diffuse,material_map:channels?map:null,emission_map:emit?map:null});
          renderer.render(scene,camera);
          const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,4,4);
          return Array.from(pixels.slice(0,3));
        };
        results.push([await sample(null),await sample([0,210,0,0]),await sample([255,210,0,0]),
          await sample([0,128,0,0]),await sample([0,210,0,255],true),await sample(null)]);
        scene.remove(mesh); M.disposeGameMaterial(material); material.dispose();
      }
      geometry.dispose(); map.dispose(); diffuse.dispose();
      renderer.setRenderTarget(null); target.dispose(); renderer.dispose();
      return results;
    }""", [material_profile_for(game, api).to_metadata() for game, api in (("silver_palace", "svp"), ("nte", "nte"))])
    for initial, _, _, _, _, reset in result:
        assert initial == reset
    _, base, metal, polished, glow, _ = result[0]
    assert metal != base and sum(polished) > sum(base) and sum(glow) > sum(base)
    _, matte, shiny, green, alpha, _ = result[1]
    assert sum(shiny) > sum(matte)
    assert matte == green == alpha


def test_metal_reflections_remain_visible_across_environment_presets(module_page):
    samples = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const {createEnvironmentController,ENVIRONMENT_PRESETS} = await import('./js/scene/environment.js');
      const {setCharacterLighting} = await import('./js/mesh/character-lighting.js');
      const renderer = new T.WebGPURenderer();
      renderer._getFallback = null;
      await renderer.init();
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const ambientLight = new T.AmbientLight(0xffffff,0.55);
      const hemisphereLight = new T.HemisphereLight(0xffffff,0x30343f,0.35);
      const lightTarget = new T.Object3D();
      scene.add(ambientLight,hemisphereLight,lightTarget);
      const controller = createEnvironmentController({renderer,scene,ambientLight,hemisphereLight,lightTarget});
      const material = M.createGameMaterial(profile,0xffffff);
      M.setGameMaterialRimEnabled(material,false);
      const geometry = new T.PlaneGeometry(2,2);
      const mesh = new T.Mesh(geometry,material);
      scene.add(mesh);
      const diffuse = new T.DataTexture(new Uint8Array([180,140,90,255]),1,1);
      const packed = new T.DataTexture(new Uint8Array([255,100,0,0]),1,1);
      diffuse.needsUpdate = packed.needsUpdate = true;
      M.updateGameMaterialTextures(mesh,{diffuse,material_map:packed});
      const target = new T.RenderTarget(4,4);
      renderer.setRenderTarget(target);
      const read = async () => {
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,4,4);
        return Array.from(pixels.slice(0,3)).reduce((a,b)=>a+b,0);
      };
      const results = [];
      try {
        for (const id of Object.keys(ENVIRONMENT_PRESETS)) {
          controller.setPreset(id);
          await controller.prepare();
          const active = controller.getDebugState().environmentActive;
          const intensity = scene.environmentIntensity;
          setCharacterLighting('studioShading',0);
          const baseline = await read();
          setCharacterLighting('studioShading',65);
          const lit = await read();
          scene.environmentIntensity = 0;
          const dark = await read();
          scene.environmentIntensity = intensity;
          results.push({id,active,lit,dark,baseline});
        }
        // Isolate the camera card from the captured environment. With a fixed
        // roughness map and full metalness, diffuse shaping cannot add light.
        scene.environmentIntensity = 0;
        const turn = async angle => {
          mesh.rotation.y = angle;
          setCharacterLighting('studioShading',0);
          const off = await read();
          setCharacterLighting('studioShading',65);
          return (await read()) - off;
        };
        return {results, toward:await turn(-0.35), away:await turn(0.35)};
      } finally {
        controller.dispose();
        M.disposeGameMaterial(material);
        material.dispose(); geometry.dispose(); diffuse.dispose(); packed.dispose();
        renderer.setRenderTarget(null); target.dispose(); renderer.dispose();
      }
    }""", material_profile_for("silver_palace", "svp").to_metadata())
    assert samples["toward"] > samples["away"] > 0, samples
    for sample in samples["results"]:
        assert sample["active"] and sample["lit"] > max(sample["dark"], sample["baseline"]), sample


def test_verified_packed_channels_modify_independent_lighting_terms(module_page):
    samples = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const key = new T.DirectionalLight(0xffffff,1), ambient = new T.AmbientLight(0xffffff,1);
      key.position.set(0,0,2);
      scene.add(key,ambient);
      const material = M.createGameMaterial(profile,0xffffff);
      M.setGameMaterialRimEnabled(material,false);
      const mesh = new T.Mesh(new T.PlaneGeometry(2,2),material);
      scene.add(mesh);
      const target = new T.RenderTarget(4,4,{depthBuffer:false});
      renderer.setRenderTarget(target);
      const texture = values => {
        const t = new T.DataTexture(new Uint8Array(values),1,1);
        t.needsUpdate = true;
        return t;
      };
      const light = texture([0,128,128,0]), normal = texture([128,128,255,255]);
      const diffuse = texture([180,130,90,255]);
      const sample = async (packed,light_map=light,normal_map=normal) => {
        M.updateGameMaterialTextures(mesh,{diffuse,light_map,normal_map,packed});
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,4,4);
        return Array.from(pixels.slice(0,3));
      };
      const normalId = {normalKey:'normal_map::01.dds'};
      const ordinary = await sample(null);
      const sheen = await sample({hair:true});
      const neutral = await sample({ao:true});
      const missing = await sample({hair:true,ao:true},null);
      const unbound = await sample(null,null);
      light.image.data[1]=0; light.needsUpdate=true;
      const base = await sample(null);
      const contact = await sample({ao:true});
      // Light intensity is cached per frame. Remove the source entirely
      // so consecutive readbacks always exercise direct lighting alone.
      scene.remove(ambient);
      const direct = await sample(null);
      const directWithAO = await sample({ao:true});
      const idOn = await sample(normalId);
      normal.image.data[2]=0; normal.needsUpdate=true;
      const idOff = await sample(normalId);
      M.setMaterialDebugMode([material],'material-id');
      const low = await sample(normalId);
      normal.image.data[2]=255; normal.needsUpdate=true;
      const high = await sample(normalId);
      const fallback = await sample(null);
      const noNormal = await sample(normalId,light,null);
      M.disposeGameMaterial(material); material.dispose(); mesh.geometry.dispose();
      for(const t of [light,normal,diffuse]) t.dispose();
      renderer.setRenderTarget(null); target.dispose(); renderer.dispose();
      return {ordinary,sheen,neutral,missing,unbound,base,contact,direct,directWithAO,idOn,idOff,
        low,high,fallback,noNormal};
    }""", material_profile_for("genshin", "gimi").to_metadata())
    assert sum(samples["sheen"]) > sum(samples["ordinary"]) + 10
    assert samples["neutral"] == samples["ordinary"]
    assert samples["missing"] == samples["unbound"]
    assert samples["contact"] == samples["base"] == samples["ordinary"]
    assert samples["direct"] == samples["directWithAO"] == samples["idOn"] == samples["idOff"]
    assert samples["low"] == samples["fallback"] == samples["noNormal"]
    assert samples["high"] != samples["low"]


def test_genshin_light_map_preserves_glossy_response_with_character_lighting(module_page):
    result = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const light = new T.DirectionalLight(0xffffff,1);
      light.position.set(0,0,2); scene.add(light);
      const material = M.createGameMaterial(profile,0x000000);
      M.setGameMaterialRimEnabled(material,false);
      const mesh = new T.Mesh(new T.PlaneGeometry(2,2),material); scene.add(mesh);
      const packed = new T.DataTexture(new Uint8Array([0,128,0,255]),1,1);
      packed.needsUpdate = true;
      const target = new T.RenderTarget(4,4,{depthBuffer:false});
      renderer.setRenderTarget(target);
      const sample = async (roughness,map) => {
        material.roughness = roughness;
        M.updateGameMaterialTextures(mesh,{light_map:map});
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,4,4);
        return pixels[0]+pixels[1]+pixels[2];
      };
      try {
        const {setCharacterLighting} = await import('./js/mesh/character-lighting.js');
        const matte = await sample(1,packed);
        const version = material.version;
        const glossy = await sample(0.2,packed);
        setCharacterLighting('highlightCompression',0);
        const uncompressed = await sample(0.2,packed);
        setCharacterLighting('highlightCompression',100);
        const restored = await sample(0.2,packed);
        return {matte,glossy,uncompressed,restored,
          stable:material.version===version,webgpu:renderer.backend.isWebGPUBackend===true};
      } finally {
        renderer.setRenderTarget(null); target.dispose(); packed.dispose();
        mesh.geometry.dispose(); M.disposeGameMaterial(material); material.dispose(); renderer.dispose();
      }
    }""", material_profile_for('genshin', 'gimi').to_metadata())
    assert result['webgpu'] and result['stable']
    assert result['matte'] + 100 < result['glossy'] < 3 * 180, result
    assert result['uncompressed'] > result['glossy'] + 100, result
    assert abs(result['restored'] - result['glossy']) <= 3, result


def test_translucent_and_see_through_masked_materials_blend_over_what_is_behind_them(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const B = await import('./js/mesh/blend-layers.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      scene.add(new T.AmbientLight(0xffffff,2));
      const light = new T.DirectionalLight(0xffffff,1);
      light.position.set(0,0,2); scene.add(light);
      const back = M.createGameMaterial(null,0x0000ff,{hasUv:false});
      const backMesh = new T.Mesh(new T.PlaneGeometry(2,2),back); scene.add(backMesh);
      const texture = (alpha) => {
        const data = new T.DataTexture(new Uint8Array([255,0,0,alpha]),1,1);
        data.colorSpace = T.SRGBColorSpace; data.needsUpdate = true; return data;
      };
      const target = new T.RenderTarget(4,4,{depthBuffer:true});
      renderer.setRenderTarget(target);
      const sample = async (options, alpha) => {
        const front = M.createGameMaterial(null,0xff0000,{hasUv:true,blend:options});
        M.setGameMaterialRimEnabled(front,false);
        const mesh = new T.Mesh(new T.PlaneGeometry(2,2),front);
        mesh.position.z = 0.5; scene.add(mesh);
        const map = texture(alpha);
        M.updateGameMaterialTextures(mesh,{diffuse:map});
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,4,4);
        const flags = {transparent:front.transparent,depthWrite:front.depthWrite};
        scene.remove(mesh); mesh.geometry.dispose(); M.disposeGameMaterial(front); front.dispose(); map.dispose();
        return {red:pixels[0],blue:pixels[2],...flags};
      };
      // A see-through mask's red channel is the coverage the game's shader gives it. The target is 64x64 because
      // 16-pixel rows read back misaligned; the mean red over the target is the coverage times the front's red.
      const size = 64;
      // The mask is the part's own light map red channel; with a diffuse-alpha source the same coverage comes from
      // the diffuse alpha instead.
      const masked = async (red, source = 'light_map') => {
        const diffuseAlpha = source === 'diffuse_alpha';
        const remap = {offset:0,width:1,source};
        const front = M.createGameMaterial(null,0xff0000,{hasUv:true,blend:{seeThrough:remap}});
        M.setGameMaterialRimEnabled(front,false);
        const mesh = new T.Mesh(new T.PlaneGeometry(2,2),front);
        mesh.position.z = 0.5; scene.add(mesh);
        B.attachBlendLayers(mesh);
        const map = texture(diffuseAlpha ? red : 255);
        const mask = new T.DataTexture(new Uint8Array([red,0,0,255]),1,1);
        mask.colorSpace = T.NoColorSpace; mask.needsUpdate = true;
        M.updateGameMaterialTextures(mesh,diffuseAlpha ? {diffuse:map} : {diffuse:map,light_map:mask});
        const big = new T.RenderTarget(size,size,{depthBuffer:true});
        renderer.setRenderTarget(big);
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(big,0,0,size,size);
        let covered = 0, redSum = 0, blueSum = 0;
        for (let index = 0; index < size*size; index++) {
          if (pixels[index*4] > 100) covered++;
          redSum += pixels[index*4]; blueSum += pixels[index*4+2];
        }
        const flags = {transparent:front.transparent,depthWrite:front.depthWrite};
        renderer.setRenderTarget(target);
        B.detachBlendLayers(mesh);
        scene.remove(mesh); mesh.geometry.dispose(); M.disposeGameMaterial(front); front.dispose(); map.dispose(); mask.dispose(); big.dispose();
        return {coverage:covered/(size*size),meanRed:redSum/(size*size),meanBlue:blueSum/(size*size),...flags};
      };
      try {
        const opaque = await sample({},255);
        const solid = await sample({translucent:true,opacity:1},255);
        const half = await sample({translucent:true,opacity:0.5},255);
        const deep = await sample({translucent:true,depthWrite:true,opacity:0.5},255);
        const textureAlpha = await sample({translucent:true,opacity:1},0);
        const unset = await sample({translucent:true},255);
        const constant = await sample({translucent:true,constant:true,opacity:0.5},0);
        const cutout = await sample({cutoff:0.5},127);
        const kept = await sample({cutoff:0.5},128);
        const full = await sample({cutoff:1},255);
        const maskedSolid = await masked(255);
        const maskedHalf = await masked(128);
        const maskedCut = await masked(0);
        const alphaSolid = await masked(255, 'diffuse_alpha');
        const alphaCut = await masked(0, 'diffuse_alpha');
        return {cutout,kept,full,opaque,solid,half,deep,textureAlpha,unset,constant,maskedSolid,maskedHalf,maskedCut,alphaSolid,alphaCut,
                webgpu:renderer.backend.isWebGPUBackend===true};
      } finally {
        renderer.setRenderTarget(null); target.dispose();
        backMesh.geometry.dispose(); M.disposeGameMaterial(back); back.dispose(); renderer.dispose();
      }
    }""")
    assert result['webgpu']
    assert (result['opaque']['transparent'], result['opaque']['depthWrite']) == (False, True)
    assert not result['cutout']['transparent'] and result['cutout']['depthWrite']
    assert result['cutout']['blue'] > 100 and result['cutout']['red'] < 10
    assert result['kept']['red'] > 100 and result['kept']['blue'] < 10
    assert result['full']['red'] > 100 and result['full']['blue'] < 10
    assert (result['half']['transparent'], result['half']['depthWrite']) == (True, False)
    # A blended part the game also writes depth for blends the same but keeps depth writes (sorts like an opaque one).
    assert (result['deep']['transparent'], result['deep']['depthWrite']) == (True, True)
    assert result['deep']['red'] > 40 and result['deep']['blue'] > 40, result
    assert result['opaque']['blue'] < 10 and result['opaque']['red'] > 100, result
    assert result['solid']['blue'] < 10 and result['solid']['red'] > 100, result
    assert result['unset']['blue'] < 10, result
    assert result['half']['red'] > 40 and result['half']['blue'] > 40, result
    assert result['textureAlpha']['red'] < 10 and result['textureAlpha']['blue'] > 100, result
    # A mod's constant blend factor is the whole alpha: a fully transparent diffuse alpha does not hide the part.
    assert result['constant']['red'] > 40 and result['constant']['blue'] > 40, result
    # A see-through mask is blended with depth writes on: solid where the mask is 1, background where it is 0.
    for case in ('maskedSolid', 'maskedHalf', 'maskedCut', 'alphaSolid', 'alphaCut'):
        assert (result[case]['transparent'], result[case]['depthWrite']) == (True, True), result
    assert result['maskedSolid']['coverage'] > 0.95, result
    assert result['maskedCut']['coverage'] < 0.05, result
    assert result['alphaSolid']['coverage'] > 0.95 and result['alphaCut']['coverage'] < 0.05, result
    # Red 128 is a mask of about 0.5, so the coverage is 1.2 * smoothstep(0.5) = 0.6 of the solid front's red.
    assert result['maskedHalf']['meanRed'] > 40 and result['maskedHalf']['meanBlue'] > 40, result
    ratio = result['maskedHalf']['meanRed'] / result['maskedSolid']['meanRed']
    assert abs(ratio - 0.6) < 0.08, result


def test_mod_blends_composite_in_authored_order_and_hide_later_layers_behind_them(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const F = await import('./js/mesh/mesh-factory.js');
      const D = await import('./js/textures/decode.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const quad = (z) => new Float32Array([-1,-1,z, 1,-1,z, 1,1,z, -1,1,z]);
      const uvs = new Float32Array([0,0, 1,0, 1,1, 0,1]);
      const index = new Uint32Array([0,1,2, 0,2,3]);
      const parts = [quad(0.2), uvs, index, quad(0.6)];
      const blob = new Uint8Array(parts.reduce((total, part) => total + part.byteLength, 0));
      const refs = []; let offset = 0;
      for (const part of parts) {
        blob.set(new Uint8Array(part.buffer), offset);
        refs.push({offset, length: part.byteLength}); offset += part.byteLength;
      }
      D.setGeometryBlob(blob.buffer);
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const solid = (rgb) => {
        const data = new T.DataTexture(new Uint8Array([...rgb,255]),1,1);
        data.colorSpace = T.SRGBColorSpace; data.needsUpdate = true; return data;
      };
      const target = new T.RenderTarget(8,8,{depthBuffer:true});
      const render = async (order) => {
        const scene = new T.Scene();
        scene.add(new T.AmbientLight(0xffffff,2));
        const backMesh = new T.Mesh(new T.PlaneGeometry(2,2), M.createGameMaterial(null,0x0000ff,{hasUv:false}));
        backMesh.position.z = -0.5; scene.add(backMesh);
        const maps = [];
        // The green layer is nearer the camera than the red one; their authored ranks decide which is drawn first.
        for (const [name, z, rgb, rank] of [['red', refs[0], [255,0,0], order[0]], ['green', refs[3], [0,255,0], order[1]]]) {
          const mesh = F.buildMesh(name, {pos:z, uv:refs[1], idx:refs[2], blend_mode:'translucent', opacity:0.5,
                                         opacity_constant:true, blend_rank:rank});
          M.setGameMaterialRimEnabled(mesh.material,false);
          const map = solid(rgb); maps.push(map);
          M.updateGameMaterialTextures(mesh,{diffuse:map});
          scene.add(mesh);
        }
        renderer.setRenderTarget(target);
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,8,8);
        const orders = scene.children.filter((child) => child.isMesh).map((child) => child.renderOrder);
        scene.traverse((child) => { if (child.isMesh) { child.geometry.dispose(); child.material.dispose(); } });
        maps.forEach((map) => map.dispose());
        return {red:pixels[0], green:pixels[1], orders};
      };
      try {
        const redFirst = await render([0, 1]);
        const greenFirst = await render([1, 0]);
        return {redFirst, greenFirst, webgpu:renderer.backend.isWebGPUBackend===true};
      } finally {
        renderer.setRenderTarget(null); target.dispose(); renderer.dispose();
      }
    }""")
    assert result['webgpu']
    assert result['redFirst']['orders'][1:] == [1e-4, 2e-4] and result['greenFirst']['orders'][1:] == [2e-4, 1e-4], result
    # Drawn far to near, both layers blend over what is behind them and the last one dominates.
    assert result['redFirst']['green'] > result['redFirst']['red'] > 0, result
    # Drawn near to far, the first layer's depth pre-pass hides the later layer behind it (a garment's
    # lining seen through its outer surface) instead of stacking a second layer.
    assert result['greenFirst']['red'] == 0 and result['greenFirst']['green'] > 0, result


def test_a_blended_mod_draw_shows_one_layer_whatever_its_triangle_order(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const F = await import('./js/mesh/mesh-factory.js');
      const P = await import('./js/mesh/blend-layers.js');
      const D = await import('./js/textures/decode.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      // One draw holding two stacked quads (a coat flap over another), indexed far-first or near-first.
      const quad = (z) => [-1,-1,z, 1,-1,z, 1,1,z, -1,1,z];
      const parts = [
        new Float32Array([...quad(0.2), ...quad(0.6)]),
        new Float32Array([0,0, 1,0, 1,1, 0,1, 0,0, 1,0, 1,1, 0,1]),
        new Uint32Array([0,1,2, 0,2,3, 4,5,6, 4,6,7]),
        new Uint32Array([4,5,6, 4,6,7, 0,1,2, 0,2,3]),
        new Uint32Array([4,5,6, 4,6,7]),
      ];
      const blob = new Uint8Array(parts.reduce((total, part) => total + part.byteLength, 0));
      const refs = []; let offset = 0;
      for (const part of parts) {
        blob.set(new Uint8Array(part.buffer), offset);
        refs.push({offset, length: part.byteLength}); offset += part.byteLength;
      }
      D.setGeometryBlob(blob.buffer);
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const target = new T.RenderTarget(8,8,{depthBuffer:true});
      const render = async (idx) => {
        const scene = new T.Scene();
        scene.add(new T.AmbientLight(0xffffff,2));
        const backMaterial = M.createGameMaterial(null,0x0000ff,{hasUv:false});
        const backMesh = new T.Mesh(new T.PlaneGeometry(2,2), backMaterial);
        backMesh.position.z = -0.5; scene.add(backMesh);
        const mesh = F.buildMesh('layered', {pos:refs[0], uv:refs[1], idx, blend_mode:'translucent', opacity:0.5,
                                             opacity_constant:true, blend_rank:0});
        M.setGameMaterialRimEnabled(mesh.material,false);
        const map = new T.DataTexture(new Uint8Array([255,0,0,255]),1,1);
        map.colorSpace = T.SRGBColorSpace; map.needsUpdate = true;
        M.updateGameMaterialTextures(mesh,{diffuse:map});
        scene.add(mesh);
        renderer.setRenderTarget(target);
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,8,8);
        const prepass = mesh.userData.blendLayers.depth;
        const orders = [prepass.renderOrder, mesh.renderOrder];
        const shared = prepass.geometry === mesh.geometry && prepass.castShadow === false;
        P.detachBlendLayers(mesh);
        const detached = !mesh.children.includes(prepass) && !mesh.userData.blendLayers;
        mesh.geometry.dispose(); M.disposeGameMaterial(mesh.material); mesh.material.dispose(); map.dispose();
        backMesh.geometry.dispose(); backMaterial.dispose();
        return {pixel:[pixels[0], pixels[1], pixels[2]], orders, shared, detached};
      };
      try {
        return {farFirst:await render(refs[2]), nearFirst:await render(refs[3]), single:await render(refs[4]),
                webgpu:renderer.backend.isWebGPUBackend===true};
      } finally {
        renderer.setRenderTarget(null); target.dispose(); renderer.dispose();
      }
    }""")
    assert result['webgpu']
    far, near, single = result['farFirst'], result['nearFirst'], result['single']
    # The depth-only pass shares the draw's geometry, casts no shadow and runs just before its colour pass.
    assert far['shared'] and far['orders'][0] < far['orders'][1] and far['detached'], result
    # Its farther surface never shows: both triangle orders render exactly one layer over what is behind.
    assert far['pixel'] == near['pixel'] == single['pixel'], result
    assert single['pixel'][0] > 0 and single['pixel'][2] > 0, result


def test_blended_mod_parts_keep_only_the_side_proved_to_show_the_surface(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const sides = {};
      for (const value of ['front', 'back', undefined, 'sideways']) {
        const material = M.createGameMaterial(null, 0xff0000, {hasUv:false, blend:{side:value}});
        sides[String(value)] = material.side;
        M.disposeGameMaterial(material); material.dispose();
      }
      return {sides, front:T.FrontSide, back:T.BackSide, both:T.DoubleSide};
    }""")
    assert result['sides'] == {'front': result['front'], 'back': result['back'],
                               'undefined': result['both'], 'sideways': result['both']}


def test_shared_texture_uploads_preserve_role_specific_color_spaces(viewer):
    payload = textured_payload(2)
    payload['textures']['normal_map::texture-01.png'] = solid_texture((128, 128, 255))
    for mesh in payload['meshes'].values():
        mesh['normal_map_key'] = 'normal_map::texture-01.png'
    page = _open_fixture(viewer, payload)
    wait_texture(page)
    wait_texture(page, role='normal_map')
    result = page.evaluate("""async () => {
      const {getGameMaterialTexture} = await import('./js/mesh/material-profile.js');
      const [first, second] = window.modViewer.activeMeshes;
      const diffuse = getGameMaterialTexture(first.material, 'diffuse');
      const auxiliary = getGameMaterialTexture(first.material, 'normal_map');
      return {shared: diffuse === getGameMaterialTexture(second.material, 'diffuse'),
        separate: diffuse !== auxiliary, color: diffuse.colorSpace, data: auxiliary.colorSpace};
    }""")
    assert result == {'shared': True, 'separate': True, 'color': 'srgb', 'data': ''}


@pytest.mark.parametrize('asset_type', ['GIMI', 'ZZMI', 'NTE', 'SVP'])
def test_asset_packed_normal_shading_handles_empty_rg_and_retains_detail(viewer, tmp_path, asset_type):
    key = 'normal_map::texture-01.png'
    # The browser fixture rotates only ZZMI upright among these profiles.
    upright = asset_type == 'ZZMI'
    last_vertex = (0, 0, 1) if upright else (0, 1, 0)
    normal = (0, -1, 0) if upright else (0, 0, 1)
    part = AssetMeshPart(
        key='part-01', label='Component01', asset_type=asset_type,
        asset_path='Asset01', geometry_hash='12345678',
        component_name='Component01', classification='A',
        component_ordinal=0, first_index=0, index_count=3,
        positions=struct.pack('<9f', 0, 0, 0, 1, 0, 0, *last_vertex),
        indices=struct.pack('<3I', 0, 1, 2),
        normals=struct.pack('<9f', *(normal * 3)),
        uvs=struct.pack('<6f', 0, 0, 1, 0, 0, 1),
        textures={'normal_map': AssetTexture(
            'normal_map', 'texture-01.png', key, 'texture-01',
            uri=solid_texture((128, 128, 0)))})
    geometry = GeometryBlob()
    payload = AssetLoadResult.from_parts(
        asset_type, str(tmp_path), {'path': 'Asset01'}, [part],
        geometry=geometry).payload
    payload['_fixture_blob'] = bytes(geometry.data)
    page = _open_fixture(viewer, payload)
    wait_texture(page, role='normal_map')
    # The default key light starts in front of the model; this test places its own.
    page.evaluate("""async () => {
      const {scene, controls} = await import('./js/scene/scene.js');
      const light = scene.children.find(object => object.isDirectionalLight && object.castShadow);
      light.position.copy(controls.target); light.position.x -= 0.4; light.position.y += 0.6; light.position.z += 0.3;
    }""")
    sample = [[0.25, 0, 0.25] if upright else [0.25, 0.25, 0]]
    packed = mesh_pixels(page, sample)[0]
    page.evaluate("""async () => {
      const {updateGameMaterialTextures} = await import('./js/mesh/material-profile.js');
      const mesh = window.modViewer.activeMeshes[0];
      updateGameMaterialTextures(mesh, {normal_map: null});
    }""")
    geometry_normal = mesh_pixels(page, sample)[0]
    assert max(abs(a-b) for a,b in zip(packed, geometry_normal)) < 10
    page.evaluate("""async () => {
      const {DataTexture, RGBAFormat, UnsignedByteType, NoColorSpace} = await import('three');
      const {updateGameMaterialTextures} = await import('./js/mesh/material-profile.js');
      window.__setNormalPixels = rgba => {
        const texture = new DataTexture(new Uint8Array(rgba), 1, 1, RGBAFormat, UnsignedByteType);
        texture.colorSpace = NoColorSpace;
        texture.needsUpdate = true;
        updateGameMaterialTextures(window.modViewer.activeMeshes[0], {normal_map: texture});
      };
      window.__setNormalPixels([128, 128, 255, 0]);
    }""")
    other_blue = mesh_pixels(page, sample)[0]
    assert max(abs(a-b) for a,b in zip(packed, other_blue)) < 5
    page.evaluate('window.__setNormalPixels([220, 128, 0, 255])')
    tilted = mesh_pixels(page, sample)[0]
    assert max(abs(a-b) for a,b in zip(packed, tilted)) > 10, (
        packed, geometry_normal, other_blue, tilted,
        page.evaluate('window.modViewer.activeMeshes[0].material.userData.gameMaterial.normalPacking'))
    for empty in ([0, 0, 0, 0], [0, 0, 255, 255]):
        page.evaluate('rgba => window.__setNormalPixels(rgba)', empty)
        empty_normal = mesh_pixels(page, sample)[0]
        assert max(abs(a-b) for a,b in zip(empty_normal, geometry_normal)) < 5
    page.evaluate('window.__setNormalPixels([220, 128, 0, 255])')
    restored = mesh_pixels(page, sample)[0]
    assert max(abs(a-b) for a,b in zip(restored, tilted)) < 5


def test_failed_texture_uses_renderable_fallback_without_retry_and_new_source_recovers(viewer):
    broken = textured_payload()
    broken['textures']['diffuse::texture-01.png'] = '/texture/fixture-missing.png'
    page = viewer({'fixture-01': broken, 'fixture-02': textured_payload()})
    requests = []
    page.route('**/texture/fixture-missing.png', lambda route: (requests.append(route.request.url), route.fulfill(status=404)))
    open_model(page, 'fixture-01')
    wait_loaded(page)
    fallback = mesh_pixel(page)
    assert max(fallback) - min(fallback) < 20
    page.evaluate("""async () => {
      const {refreshMeshTexture} = await import('./js/mesh/mesh-factory.js');
      refreshMeshTexture(window.modViewer.activeMeshes[0]);
    }""")
    mesh_pixel(page)
    assert len(requests) == 1
    open_model(page, 'fixture-02')
    wait_loaded(page)
    wait_texture(page)
    recovered = mesh_pixel(page)
    assert recovered[0] > recovered[2] + 25


def test_replaced_pending_texture_cannot_apply_stale_pixels(viewer):
    payload = textured_payload()
    payload['textures']['diffuse::texture-01.png'] = '/texture/fixture-delayed.png'
    page = viewer({'fixture-01': payload})
    delayed = []
    page.route('**/texture/fixture-delayed.png', lambda route: delayed.append(route))
    open_model(page, 'fixture-01')
    wait_loaded(page)
    assert len(delayed) == 1
    page.evaluate("""async () => {
      const {setManualTexOverride} = await import('./js/mesh/mesh-state.js');
      setManualTexOverride(window.modViewer.activeMeshes[0], 'diffuse::texture-02.png');
    }""")
    wait_texture(page)
    before = mesh_pixel(page)
    delayed[0].fulfill(status=200, content_type='image/png', body=base64.b64decode(solid_texture((240, 24, 24)).split(',')[1]))
    after = mesh_pixel(page)
    assert after[2] > after[0] + 25
    assert max(abs(a-b) for a,b in zip(before, after)) < 15
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.texKey') == 'diffuse::texture-02.png'


def test_manual_texture_override_survives_controls_and_clear_restores_authored_binding(viewer):
    payload = textured_payload()
    payload['state']['defaults'] = {'input01': '0'}
    payload['meshes']['mesh-00']['texture_variants'] = [{
        'conditions': [[{'var': 'input01', 'value': '1', 'negate': False}]],
        'tex_key': 'diffuse::texture-02.png',
    }]
    page = _open_fixture(viewer, payload)
    result = page.evaluate("""async () => {
      const state = await import('./js/mesh/mesh-state.js');
      const controls = await import('./js/editing/control-state.js');
      const mesh = window.modViewer.activeMeshes[0];
      state.setManualTexOverride(mesh, 'diffuse::texture-01.png');
      controls.setControlValue('input01', '1'); state.applyTextureVariant(mesh);
      const sticky = mesh.userData.texKey;
      state.setManualTexOverride(mesh, null); const none = mesh.userData.texKey;
      state.setManualTexOverride(mesh, undefined); const automatic = mesh.userData.texKey;
      controls.setControlValue('input01', '0'); state.applyTextureVariant(mesh);
      return [sticky, none, automatic, mesh.userData.texKey];
    }""")
    assert result == ['diffuse::texture-01.png', None, 'diffuse::texture-02.png', 'diffuse::texture-01.png']


def test_color_preview_changes_pixels_and_reset_reuses_material_and_texture(viewer):
    page = _open_fixture(viewer, textured_payload())
    wait_texture(page)
    before = mesh_pixel(page)
    page.evaluate("""async () => {
      const {setMeshColorAdjustment} = await import('./js/mesh/mesh-color-session.js');
      const {getGameMaterialTexture} = await import('./js/mesh/material-profile.js');
      const mesh = window.modViewer.activeMeshes[0];
      window.__material = mesh.material;
      window.__texture = getGameMaterialTexture(mesh.material, 'diffuse');
      setMeshColorAdjustment(mesh, {brightness: 0.2});
    }""")
    changed = mesh_pixel(page)
    assert before[0] > changed[0] + 20
    result = page.evaluate("""async () => {
      const {resetMeshColorAdjustment} = await import('./js/mesh/mesh-color-session.js');
      const {getGameMaterialTexture} = await import('./js/mesh/material-profile.js');
      const mesh = window.modViewer.activeMeshes[0];
      resetMeshColorAdjustment(mesh);
      return mesh.material === window.__material && getGameMaterialTexture(mesh.material, 'diffuse') === window.__texture;
    }""")
    assert result
    restored = mesh_pixel(page)
    assert max(abs(a-b) for a,b in zip(before, restored)) < 15
    assert bridge_calls(page, 'textureSave') == []


def test_texture_save_requires_confirmation_flushes_metadata_and_blocks_duplicate_submit(viewer):
    page = _open_fixture(viewer, textured_payload(2, extension='dds'))
    page.evaluate("""async () => {
      const {setMeshColorAdjustment} = await import('./js/mesh/mesh-color-session.js');
      window.__unadjusted = window.modViewer.activeMeshes.map(mesh => mesh.material);
      for (const mesh of window.modViewer.activeMeshes) setMeshColorAdjustment(mesh, {brightness: 0.6}, {persist: true});
      window.modViewer.activeMeshes[1].visible = false;
      window.__bridge.blocked.textureSave = true;
    }""")
    page.locator('#inspector-tab').click()
    page.locator('.draw-item').first.click()
    page.locator('.inspector-texture-bake').click()
    page.locator('#texture-bake-modal-backdrop.show').wait_for()
    assert bridge_calls(page, 'textureSave') == []
    page.locator('#texture-bake-close').click()
    assert bridge_calls(page, 'textureSave') == []
    page.locator('.inspector-texture-bake').click()
    page.locator('#texture-bake-confirm').click()
    page.wait_for_function('window.__bridge.calls.some(call => call.name === "textureSave")')
    page.locator('#texture-bake-close').click()
    assert page.locator('#texture-bake-modal-backdrop.show').is_visible()
    page.locator('#texture-bake-confirm').evaluate('button => button.click()')
    assert len(bridge_calls(page, 'textureSave')) == 1
    request = bridge_calls(page, 'textureSave')[0]
    assert request[:2] == ['fixture-01', 'diffuse::texture-01.dds']
    assert len(request[2]) == 2
    assert len(request[3]) == 2
    calls = page.evaluate('window.__bridge.calls.map(call => call.name)')
    assert calls.index('color') < calls.index('textureSave')
    page.evaluate('window.__bridge.release("textureSave")')
    page.locator('#texture-bake-error').wait_for(state='visible')
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.colorAdjustment.brightness') == 0.6
    page.locator('#texture-bake-close').click()
    page.evaluate("""() => {
      const meshes = window.modViewer.activeMeshes;
      window.__bridge.results.textureSave = {
        status: 'ok', tex_key: 'diffuse::texture-01.dds', affected_tex_keys: ['diffuse::texture-01.dds'],
        saved_meshes: meshes.map(mesh => ({semantic_key: mesh.userData.semanticKey, metadata_key: mesh.userData.metadataKey})),
        metadata_reset: {cleared: meshes.map(mesh => mesh.userData.metadataKey), preserved: [], failed: []},
      };
    }""")
    page.locator('.inspector-texture-bake').click()
    page.locator('#texture-bake-confirm').click()
    page.wait_for_function('window.modViewer.activeMeshes.every(mesh => mesh.userData.colorAdjustment.brightness === 1)')
    page.locator('.texture-bake-summary').first.wait_for(state='visible')
    assert len(bridge_calls(page, 'textureSave')) == 2
    # The reset rejoins the already-built material the meshes shared before adjusting: nothing rebuilds.
    assert page.evaluate('window.modViewer.activeMeshes.every((mesh, i) => mesh.material === window.__unadjusted[i])')


def test_shape_changes_update_stable_attributes_and_restore_authored_normals(viewer):
    payload = model_payload()
    mesh = payload['meshes']['mesh-00']
    mesh['normal'] = append_stream(payload, 'f', [0,0,1] * 3)
    mesh['shape_targets'] = [{'var': 'shape01', 'pos': append_stream(payload, 'f', [0,0,0, 2,0,0, 0,2,0])}]
    payload['state']['defaults'] = {'shape01': '0'}
    page = _open_fixture(viewer, payload)
    result = page.evaluate("""async () => {
      const {refreshMeshes} = await import('./js/mesh/mesh-state.js');
      const {setControlValue} = await import('./js/editing/control-state.js');
      const mesh = window.modViewer.activeMeshes[0];
      const position = mesh.geometry.attributes.position;
      const normal = mesh.geometry.attributes.normal;
      const baseline = [...mesh.userData.basePositions];
      setControlValue('shape01', '1'); refreshMeshes({force: {shapes: true}});
      const shaped = [...position.array];
      const reference = mesh.geometry.clone(); reference.computeVertexNormals();
      const shapedNormals = {fast: [...normal.array], three: [...reference.attributes.normal.array]};
      setControlValue('shape01', '0'); refreshMeshes({force: {shapes: true}});
      return {shaped, shapedNormals, restored: [...position.array], baseline,
        stable: position === mesh.geometry.attributes.position && normal === mesh.geometry.attributes.normal,
        normals: [...normal.array]};
    }""")
    assert result['shaped'] == [0,0,0,2,0,0,0,2,0]
    # Derived shape normals match three's computeVertexNormals exactly.
    assert result['shapedNormals']['fast'] == result['shapedNormals']['three']
    assert result['restored'] == result['baseline'] == [0,0,0,1,0,0,0,1,0]
    assert result['normals'] == [0,0,1] * 3
    assert result['stable']


def test_animation_suspension_and_release_restore_canonical_geometry_then_resume(viewer, tmp_path):
    from tests.support.animations import compute_mod, load_mod

    ini = compute_mod(tmp_path / 'mod')
    parsed, built = load_mod(ini, ini.parent)
    compute = model_payload()
    compute['meshes'] = built.meshes
    compute['_fixture_blob'] = bytes(built.geometry.data)
    compute['state']['defaults'] = parsed.defaults
    compute['state']['defaults']['input02'] = '0'
    for entry in compute['meshes'].values():
        program = entry['animation_geometry']['program']
        program['external_variables'].append('input02')
        for command in program['commands']:
            command.setdefault('conditions', []).append({
                'kind': 'compare', 'op': '==', 'left': {'kind': 'variable', 'variable': 'input02'},
                'right': {'kind': 'literal', 'value': 1},
            })
    payload = model_payload(2)
    mesh = payload['meshes']['mesh-00']
    mesh['animation_id'] = 'clock-01'
    mesh['animation_geometry'] = {
        'frames': 2, 'frame_start': 0, 'position_frame_bytes': 36,
        'positions': append_stream(payload, 'f', [0,0,0,1,0,0,0,1,0, 0,0,0.5,1,0,0.5,0,1,0.5]),
    }
    payload['animations'] = {'clock-01': {'frame_start': 0, 'frame_end': 1, 'fps': 30}}
    mesh['conditions'] = [[{'var': 'input01', 'value': '1'}]]
    stationary = payload['meshes']['mesh-01']
    stationary['animation_id'] = 'track-static'
    stationary['animation_geometry'] = {
        **mesh['animation_geometry'], 'clock_ids': ['clock-01'], 'frames': 1,
        'positions': append_stream(payload, 'f', [0,0,0,1,0,0,0,1,0]),
    }
    payload['state']['defaults'] = {'input01': '0'}
    independent = model_payload(2)
    independent['animations'] = {}
    for index, entry in enumerate(independent['meshes'].values()):
        clock = f'clock-{index:02d}'
        entry['animation_id'] = clock
        entry['animation_geometry'] = {
            **mesh['animation_geometry'],
            'positions': append_stream(independent, 'f', [0,0,0,1,0,0,0,1,0, 0,0,.5,1,0,.5,0,1,.5]),
        }
        independent['animations'][clock] = {'frame_start': 0, 'frame_end': 1, 'fps': 30}
    page = _open_fixture(viewer, payload, {
        'fixture-02': model_payload(), 'fixture-03': compute, 'fixture-04': independent})
    assert page.locator('#animation-playback').is_hidden()
    assert page.locator('#animation-play-pause').is_hidden()
    page.evaluate('''async () => {
      const {setToggleValue, refreshAll} = await import('./js/mesh/visibility.js');
      window.__selectAnimation = value => { setToggleValue('input01', value); refreshAll(); };
      window.__selectAnimation('1');
    }''')
    page.wait_for_function('window.modViewer.activeMeshes[0].geometry.attributes.position.array[2] === 0.5')
    assert page.locator('#animation-playback').is_visible()
    assert page.locator('#animation-frame').is_visible()
    page.evaluate('window.__playbackButton = document.getElementById("animation-play-pause")')
    page.locator('.draw-item').nth(0).click()
    page.locator('#inspector-tab').click()
    page.evaluate('document.activeElement.blur()')
    page.keyboard.press('h')
    page.wait_for_function("document.getElementById('animation-play-pause').hidden")
    page.wait_for_function("import('./js/mesh/animation-runtime.js').then(m => !m.animationRuntimeSnapshot().rafActive)")
    page.locator('.inspector-visibility-btn').click()
    page.wait_for_function("!document.getElementById('animation-playback').hidden")
    version = page.evaluate('window.modViewer.activeMeshes[0].geometry.attributes.position.version')
    page.wait_for_function('version => window.modViewer.activeMeshes[0].geometry.attributes.position.version > version + 1', arg=version)
    # A press spanning playback frames must keep the same interactive target.
    pause = page.locator('#animation-play-pause')
    bounds = pause.bounding_box()
    page.mouse.move(bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
    page.mouse.down()
    mutations = page.evaluate('''async () => {
      const button = document.getElementById('animation-play-pause');
      let count = 0;
      const observer = new MutationObserver(records => { count += records.length; });
      observer.observe(button, {subtree:true, attributes:true, attributeFilter:['href','aria-label']});
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      observer.disconnect();
      return count;
    }''')
    page.mouse.up()
    assert mutations == 0
    assert pause.get_attribute('aria-label') == 'Play animation'
    page.locator('#animation-frame').evaluate('''slider => {
      slider.value = '1'; slider.dispatchEvent(new Event('input',{bubbles:true}));
    }''')
    assert page.locator('#animation-frame-counter').text_content() == '1 / 1'
    page.locator('#animation-play-pause').click()
    page.locator('#animation-stop').click()
    assert page.locator('#animation-play-pause').get_attribute('aria-label') == 'Play animation'
    assert page.locator('#animation-frame-counter').text_content() == '0 / 1'
    page.locator('#animation-frame').evaluate('''slider => {
      slider.value = '1'; slider.dispatchEvent(new Event('input',{bubbles:true}));
    }''')
    page.locator('.inspector-visibility-btn').click()
    page.wait_for_function("document.getElementById('animation-play-pause').hidden")
    page.locator('.inspector-visibility-btn').click()
    page.wait_for_function("!document.getElementById('animation-playback').hidden")
    assert page.evaluate("import('./js/mesh/animation-runtime.js').then(m => !m.animationRuntimeSnapshot().rafActive && m.getAnimationPlaybackState().frame === 1)")
    assert page.evaluate('window.modViewer.activeMeshes[0].geometry.attributes.position.array[2]') == .5
    page.evaluate('const mesh = window.modViewer.activeMeshes[0]; mesh.userData.animationSuspended = true; mesh.geometry.attributes.position.array.fill(7)')
    page.locator('#animation-frame').evaluate('''slider => {
      slider.value = '0'; slider.dispatchEvent(new Event('input',{bubbles:true}));
    }''')
    page.evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    assert page.evaluate('window.modViewer.activeMeshes[0].geometry.attributes.position.array.every(value => value === 7)')
    result = page.evaluate("""async () => {
      const {resumeAnimatedMesh} = await import('./js/mesh/animation-runtime.js');
      const mesh = window.modViewer.activeMeshes[0], position = mesh.geometry.attributes.position;
      mesh.userData.animationSuspended = false;
      const resumed = resumeAnimatedMesh(mesh);
      return {resumed, stable: mesh.geometry.attributes.position === position, canonical: [...position.array]};
    }""")
    assert result == {'resumed': True, 'stable': True, 'canonical': [0,0,0,1,0,0,0,1,0]}
    page.wait_for_function('window.modViewer.activeMeshes[0].geometry.attributes.position.array[2] === 0.5')
    assert page.evaluate("import('./js/mesh/animation-runtime.js').then(module => module.getAnimationPlaybackState().paused)")
    page.evaluate("window.__selectAnimation('0')")
    page.wait_for_function("document.getElementById('animation-playback').hidden")
    assert page.locator('#animation-play-pause').is_hidden()
    page.evaluate("window.__selectAnimation('1')")
    page.wait_for_function("!document.getElementById('animation-frame').hidden")
    assert page.locator('#animation-playback').is_visible()
    open_model(page, 'fixture-02')
    wait_loaded(page)
    assert page.locator('#animation-playback').is_hidden()
    assert page.locator('#animation-play-pause').is_hidden()
    assert page.evaluate("import('./js/mesh/animation-runtime.js').then(module => module.animationRuntimeSnapshot().clocks)") == 0
    open_model(page, 'fixture-01')
    wait_loaded(page, 2)
    assert page.locator('#animation-playback').is_hidden()
    page.evaluate("window.__selectAnimation('1')")
    page.wait_for_function("!document.getElementById('animation-playback').hidden")
    assert page.locator('#animation-play-pause').get_attribute('aria-label') == 'Pause animation'
    assert not page.evaluate("import('./js/mesh/animation-runtime.js').then(module => module.getAnimationPlaybackState().paused)")
    open_model(page, 'fixture-03')
    wait_loaded(page)
    assert page.locator('#animation-playback').is_hidden()
    assert page.locator('#animation-frame').is_hidden()
    assert page.locator('#animation-frame-counter').is_hidden()
    assert page.locator('#animation-play-pause').is_hidden()
    page.evaluate('''async () => {
      const {setToggleValue, refreshAll} = await import('./js/mesh/visibility.js');
      window.__selectCompute = value => { setToggleValue('input02', value); refreshAll(); };
      window.__selectCompute('1');
    }''')
    page.wait_for_function("!document.getElementById('animation-play-pause').hidden")
    assert page.locator('#animation-tools > #animation-play-pause').is_visible()
    assert page.evaluate('window.__playbackButton === document.getElementById("animation-play-pause")')
    assert page.evaluate("import('./js/mesh/animation-runtime.js').then(module => module.animationRuntimeSnapshot().rafActive)")
    assert not page.evaluate("import('./js/mesh/animation-runtime.js').then(module => module.getAnimationPlaybackState().paused)")
    page.locator('#animation-play-pause').click()
    assert page.locator('#animation-play-pause').get_attribute('aria-label') == 'Play animation'
    assert page.evaluate("import('./js/mesh/animation-runtime.js').then(module => !module.animationRuntimeSnapshot().rafActive)")
    page.evaluate("window.__selectCompute('0')")
    page.wait_for_function("document.getElementById('animation-play-pause').hidden")
    page.evaluate("window.__selectCompute('1')")
    page.wait_for_function("!document.getElementById('animation-play-pause').hidden")
    assert page.locator('#animation-play-pause').get_attribute('aria-label') == 'Play animation'
    assert page.evaluate("import('./js/mesh/animation-runtime.js').then(module => !module.animationRuntimeSnapshot().rafActive)")
    open_model(page, 'fixture-04')
    wait_loaded(page, 2)
    page.wait_for_function("document.getElementById('animation-play-pause').parentElement.id === 'animation-tools'")
    assert page.locator('#animation-playback').is_hidden()
    page.locator('#animation-play-pause').click()
    page.evaluate('''async () => {
      const {setManualMeshVisibility} = await import('./js/mesh/mesh-state.js');
      window.__setSecondVisible = visible => setManualMeshVisibility(window.modViewer.activeMeshes[1], visible);
      window.__setSecondVisible(false);
    }''')
    page.wait_for_function("!document.getElementById('animation-playback').hidden")
    assert page.locator('#animation-frame').is_visible()
    assert page.locator('#animation-play-pause').get_attribute('aria-label') == 'Play animation'
    page.evaluate('window.__setSecondVisible(true)')
    page.wait_for_function("document.getElementById('animation-play-pause').parentElement.id === 'animation-tools'")
    assert page.locator('#animation-playback').is_hidden()
    assert page.evaluate('window.__playbackButton === document.getElementById("animation-play-pause")')
    assert bridge_calls(page, 'preferencesSave') == []
    assert bridge_calls(page, 'export') == []


def test_wireframe_suppresses_outlines_and_restores_preference_without_rebuilding(viewer):
    page = _open_fixture(viewer, model_payload())
    result = page.evaluate("""async () => {
      const modes = await import('./js/scene/render-modes.js');
      const outlines = await import('./js/scene/outline-renderer.js');
      const mesh = window.modViewer.activeMeshes[0], material = mesh.material, geometry = mesh.geometry;
      outlines.setOutlinesEnabled(true);
      const enabled = outlines.getOutlineState(mesh).visible;
      modes.toggleWireframeMode([mesh]);
      const suppressed = outlines.getOutlineState(mesh).visible;
      const retained = outlines.isOutlineEnabled();
      modes.toggleWireframeMode([mesh]);
      return {enabled, suppressed, retained, restored: outlines.getOutlineState(mesh).visible,
        stable: mesh.material === material && mesh.geometry === geometry};
    }""")
    assert result == {'enabled': True, 'suppressed': False, 'retained': True, 'restored': True, 'stable': True}


def test_thin_surfaces_keep_depth_order_through_distant_and_close_zoom(viewer):
    payload = textured_payload(2)
    keys = list(payload['textures'])
    payload['textures'][keys[0]] = solid_texture((24, 240, 24))
    payload['textures'][keys[1]] = solid_texture((240, 24, 24))
    payload['meshes']['mesh-01'].update(
        pos=append_stream(payload, 'f', [0, 0, -0.001,
                                       1, 0, -0.001,
                                       0, 1, -0.001]),
        tex_key=keys[1])
    page = _open_fixture(viewer, payload)
    wait_texture(page, 0)
    wait_texture(page, 1)
    page.evaluate("""async () => {
      const {camera, controls} = await import('./js/scene/scene.js');
      window.__zoomCamera = camera; window.__zoomControls = controls;
      controls.target.set(0.25, 0.25, 0);
      // Render the rear layer last to expose any equal-depth collisions.
      window.modViewer.activeMeshes.forEach((mesh, index) => mesh.renderOrder = index);
    }""")
    states = []
    for distance in (2, 12, 0.02, 2):
        page.evaluate("""distance => {
          const camera = window.__zoomCamera, controls = window.__zoomControls;
          camera.position.copy(controls.target); camera.position.z += distance;
          camera.lookAt(controls.target); camera.updateMatrixWorld();
        }""", distance)
        pixel = mesh_pixels(page, [[0.25, 0.25, 0]])[0]
        assert pixel[1] > pixel[0] + 50, (distance, pixel)
        states.append(page.evaluate('window.__zoomCamera.near'))
    assert states[1] > states[0]
    assert 0 < states[2] < 0.02
    assert states[3] == states[0]


def test_outline_keeps_shallow_backfaces_behind_the_visible_surface(viewer):
    payload = model_payload(2)
    payload['meshes']['mesh-01'].update(
        pos=append_stream(payload, 'f', [0.2, 0.2, -0.001,
                                       0.2, 0.4, -0.001,
                                       0.4, 0.2, -0.001]))
    for mesh in payload['meshes'].values():
        mesh['normal'] = append_stream(payload, 'f', [0, 0, 1] * 3)
    page = _open_fixture(viewer, payload)
    before = mesh_pixel(page)
    page.evaluate("""async () => {
      const {setOutlinesEnabled} = await import('./js/scene/outline-renderer.js');
      setOutlinesEnabled(true);
    }""")
    outlined = mesh_pixel(page)
    assert max(abs(a - b) for a, b in zip(before, outlined)) < 15


@pytest.mark.parametrize('slope,pixel_ratio', [(0., 1), (0.5, 1), (-0.5, 1), (0.5, 2), (-0.5, 2)])
def test_outline_and_selection_preserve_coplanar_surface_with_visible_border(viewer, slope, pixel_ratio):
    payload = model_payload()
    mesh = payload['meshes']['mesh-00']
    mesh['pos'] = append_stream(payload, 'f', [0, 0, 0, 1, 0, slope, 0, 1, slope / 2])
    mesh['idx'] = append_stream(payload, 'I', [0, 2, 1])
    mesh['normal'] = append_stream(payload, 'f', [
        -0.707, 0, -0.707, 0.707, 0, -0.707, 0, 0.707, -0.707,
    ])
    page = _open_fixture(viewer, payload)
    page.evaluate("async ratio => {const {renderer} = await import('./js/scene/scene.js'); renderer.setPixelRatio(ratio);}", pixel_ratio)
    points = [[x, y, slope * (x + y / 2)] for x in (0.15, 0.3, 0.6)
              for y in (0.15, 0.3, 0.6) if x + y < 0.9]
    before = mesh_pixels(page, points)
    page.evaluate("""async () => {
      window.__outlines = await import('./js/scene/outline-renderer.js');
      window.__outlines.setOutlinesEnabled(true);
    }""")
    outlined = mesh_pixels(page, points)
    assert all(max(abs(a - b) for a, b in zip(old, new)) < 15
               for old, new in zip(before, outlined))
    page.evaluate("""async () => {
      const {selectMesh} = await import('./js/scene/selection.js');
      selectMesh(window.modViewer.activeMeshes[0]);
    }""")
    selected = mesh_pixels(page, points)
    assert all(max(abs(a - b) for a, b in zip(old, new)) < 15
               for old, new in zip(before, selected))
    corners = project_mesh_points(page, [[0, 0, 0], [1, 0, slope], [0, 1, slope / 2]])
    with Image.open(io.BytesIO(page.screenshot())) as image:
        rgb = image.convert('RGB')
        yellow = sum(
            r > 180 and g > 120 and b < 80
            for x in range(min(p[0] for p in corners) - 3,
                           max(p[0] for p in corners) + 4)
            for y in range(min(p[1] for p in corners) - 3,
                           max(p[1] for p in corners) + 4)
            for r, g, b in [rgb.getpixel((x, y))]
        )
    assert yellow > 20, 'The selection silhouette must remain visible'
    page.evaluate("""async () => {
      window.__outlines.setOutlinesEnabled(false);
      const {selectMesh} = await import('./js/scene/selection.js');
      selectMesh(null);
    }""")
    restored = mesh_pixels(page, points)
    assert all(max(abs(a - b) for a, b in zip(old, new)) < 15
               for old, new in zip(before, restored))


def _tall_box_payload():
    payload = model_payload()
    mesh = payload['meshes']['mesh-00']
    mesh['pos'] = append_stream(payload, 'f', [
        -0.5, 0, -0.5, 0.5, 0, -0.5, 0.5, 2, -0.5, -0.5, 2, -0.5,
        -0.5, 0, 0.5, 0.5, 0, 0.5, 0.5, 2, 0.5, -0.5, 2, 0.5,
    ])
    mesh['idx'] = append_stream(payload, 'I', [
        0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7,
        0, 1, 5, 0, 5, 4, 3, 7, 6, 3, 6, 2,
        0, 4, 7, 0, 7, 3, 1, 2, 6, 1, 6, 5,
    ])
    mesh['drawindexed'] = [36, 0, 0]
    mesh.pop('uv')
    return payload


def _open_outdoor_fixture(viewer):
    # The tall box on the outdoor preset's lawn, once that preset is shown.
    page = _open_fixture(viewer, _tall_box_payload())
    page.evaluate("""async () => {
      const s = await import('./js/scene/scene.js');
      s.setEnvironmentPreset('outdoor');
      while (s.getEnvironmentDebugState().preparationInFlight || s.getEnvironmentPreset().id !== 'outdoor')
        await new Promise(resolve => setTimeout(resolve, 0));
    }""")
    return page


def _linear_screenshot(page, clip):
    # The clip's pixels as linear RGB values (flat, channel-interleaved).
    with Image.open(io.BytesIO(page.screenshot(clip=clip))) as image:
        data = image.convert('RGB').tobytes()
    return [((v / 255 + 0.055) / 1.055) ** 2.4 for v in data]


def test_directional_shadows_keep_original_shape_with_a_low_angle_floor_fallback(viewer):
    page = _open_fixture(viewer, _tall_box_payload())
    midpoint = page.evaluate("""async () => {
      const {scene, camera, controls, setKeyLightIntensity} = await import('./js/scene/scene.js');
      const {requestRender} = await import('./js/scene/render-scheduler.js');
      scene.background.setHex(0x808080); scene.backgroundNode = null;
      camera.position.set(8, 7, 12);
      camera.lookAt(controls.target); camera.updateMatrixWorld();
      const light = scene.children.find(object => object.isDirectionalLight && object.castShadow);
      // The default light starts in front of the model; this test places it explicitly.
      light.position.set(-0.7, 2.05, 0.45);
      window.__shadowCameras = new Set();
      window.modViewer.activeMeshes[0].onBeforeShadow = (_renderer, _object, _camera, shadowCamera) =>
        window.__shadowCameras.add(shadowCamera.uuid);
      window.__lowerKeyLight = height => {
        window.__shadowCameras.clear(); light.position.set(-2, height, -2); requestRender();
      };
      setKeyLightIntensity(0);
      return controls.target.y;
    }""")
    points = [[1, -0.001, 1], [1.5, -0.001, -0.9], [3.5, -0.001, -2]]
    baseline = mesh_pixels(page, points)
    unshadowed = baseline[0]
    page.evaluate("""async () => {
      const {setKeyLightIntensity, invalidateCharacterShadowMap} = await import('./js/scene/scene.js');
      window.__shadowCameras.clear(); setKeyLightIntensity(1); invalidateCharacterShadowMap();
    }""")
    initial = mesh_pixels(page, points)
    assert page.evaluate('window.__shadowCameras.size') == 1
    assert sum(baseline[1]) - sum(initial[1]) > 30
    assert max(abs(a - b) for a, b in zip(baseline[2], initial[2])) < 5
    for height, maps in ((3, 1), (midpoint, 2), (-1, 1), (3, 1)):
        page.evaluate('height => window.__lowerKeyLight(height)', height)
        shadowed = mesh_pixels(page, [[1, -0.001, 1]])[0]
        assert page.evaluate('window.__shadowCameras.size') == maps
        if height > 0:
            assert sum(unshadowed) - sum(shadowed) > 30, height
        else:
            assert max(abs(a - b) for a, b in zip(unshadowed, shadowed)) < 5, height


def test_lawn_takes_the_floor_shadow_in_both_projections(viewer):
    page = _open_outdoor_fixture(viewer)
    midpoint = page.evaluate("""async () => {
      const {Vector3} = await import('three/webgpu');
      const s = await import('./js/scene/scene.js');
      const midpoint = s.controls.target.y;
      // Look low across the lawn where the box's shadow falls, so blades fill the view.
      const point = new Vector3(1, 0, 1).applyMatrix4(window.modViewer.activeMeshes[0].matrixWorld);
      s.camera.position.set(point.x + 1.8, point.y + 0.45, point.z + 1.8);
      s.controls.target.copy(point); s.camera.lookAt(point); s.controls.update();
      return midpoint;
    }""")
    [[x, y]] = project_mesh_points(page, [[1, 0, 1]])

    def lawn(casting):
        previous = page.evaluate('window.modViewer.getRenderCount()')
        page.evaluate("""async casting => {
          const s = await import('./js/scene/scene.js');
          window.modViewer.activeMeshes[0].castShadow = casting; s.invalidateCharacterShadowMap();
        }""", casting)
        page.wait_for_function('count => window.modViewer.getRenderCount() > count', arg=previous)
        linear = _linear_screenshot(page, {'x': x - 12, 'y': y - 12, 'width': 25, 'height': 25})
        return [sum(linear[channel::3]) / (len(linear) / 3) for channel in range(3)]

    # The blades darken as the floor between them does, by the preset's shade, for
    # the key's own projection and for the floor's steeper one at a low key.
    for height, floor_projected in ((3, False), (midpoint, True)):
        page.evaluate("""async height => {
          const {scene} = await import('./js/scene/scene.js');
          scene.children.find(light => light.isDirectionalLight && light.castShadow).position.set(-2, height, -2);
        }""", height)
        lit, shadowed = lawn(False), lawn(True)
        state = page.evaluate("""async () => {
          const s = await import('./js/scene/scene.js');
          const {shade, receiver} = s.getCharacterShadowDebugState();
          return {shade, receiver, grass: s.getEnvironmentDebugState().grass.visible};
        }""")
        ratios = [dark / light for dark, light in zip(shadowed, lit)]
        assert all(abs(ratio - shade) < 0.02 for ratio, shade in zip(ratios, state['shade'])), (height, ratios, state)
        assert state['grass'] and state['receiver'] == {'strength': 1, 'floorProjected': floor_projected}


def test_lawn_blades_grow_out_of_bare_ground_but_only_touch_it_in_turf(module_page):
    # A thin slab of lawn seen side-on: the bottom rows hold blade roots, rows a third
    # of the way up their lower parts, the top rows only the tips of the tallest
    # blades. The floor under every blade is magenta, first bare ground, then full
    # turf, where blades meet it only at the root: floor-coloured lower parts in
    # front of the model would read as raised ground its feet sink into.
    rows, width, height = 3, 256, 24
    result = module_page.evaluate("""async ({width, height, rows}) => {
      const T = await import('three/webgpu');
      const {uniform, vec3} = await import('three/tsl');
      const {createGrassField} = await import('./js/scene/grass-field.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene();
      scene.background = new T.Color(0x000000);
      const light = new T.DirectionalLight(0xffffff, 2);
      light.position.set(0.3, 1, 1); scene.add(light);
      scene.add(new T.AmbientLight(0xffffff, 1));
      const bare = uniform(1);
      const grass = createGrassField({scene, ground: () => ({color: vec3(1, 0, 1), bare})});
      grass.setGround(0, [0, 0], 1);
      grass.setLook({root: 0x40a020, tip: 0x60c030, straw: 0x60c030, dry: 0, transmit: 0});
      // Past the mown ring round the feet, where blades grow to full height.
      const span = 0.045;
      const camera = new T.OrthographicCamera(
        -span * width / height / 2, span * width / height / 2, span / 2, -span / 2, 1.94, 2.06);
      camera.position.set(0.6, span / 2, 2); camera.lookAt(0.6, span / 2, 0);
      const target = new T.RenderTarget(width, height, {depthBuffer: true});
      renderer.setRenderTarget(target);
      const bands = async () => {
        renderer.render(scene, camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target, 0, 0, width, height);
        const band = (first) => {
          const sum = [0, 0, 0]; let count = 0;
          for (let y = first; y < first + rows; y++) for (let x = 0; x < width; x++) {
            const i = (y * width + x) * 4;
            if (pixels[i] + pixels[i + 1] + pixels[i + 2] < 12) continue;
            for (let c = 0; c < 3; c++) sum[c] += pixels[i + c];
            count++;
          }
          return {mean: sum.map(v => v / Math.max(count, 1)), count};
        };
        // Read-back rows run top to bottom.
        return {top: band(0), low: band(height - 3 * rows), bottom: band(height - rows)};
      };
      try {
        const sand = await bands();
        bare.value = 0;
        return {sand, turf: await bands(), webgpu: renderer.backend.isWebGPUBackend === true};
      } finally {
        renderer.setRenderTarget(null); target.dispose(); grass.dispose(); renderer.dispose();
      }
    }""", {'width': width, 'height': height, 'rows': rows})
    assert result['webgpu'], result
    sand, turf = result['sand'], result['turf']
    assert sand['bottom']['count'] > 100 and sand['top']['count'] > 5, result
    for r, g, b in (sand['bottom']['mean'], turf['bottom']['mean']):
        assert r > 2 * g and b > 2 * g, result
    # On bare ground the floor's colour still leads a third of the way up.
    r, g, b = sand['low']['mean']
    assert r > g and b > g, result
    for r, g, b in (sand['top']['mean'], turf['low']['mean'], turf['top']['mean']):
        assert g > r and g > b, result


def test_lawn_turf_shades_each_blade_foot_only_at_close_range(module_page):
    # Plain white turf seen from above: at a fine pixel footprint every blade shades
    # its own foot, so the patch has dark spots; at a clump-wide footprint those
    # spots average away into the clumps' even dimming.
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const {float, positionWorld, uniform, vec3} = await import('three/tsl');
      const {createGrassField, lawnTurf} = await import('./js/scene/grass-field.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene();
      const grass = createGrassField({scene: new T.Scene()});
      const footprint = uniform(1e-4);
      const material = new T.MeshBasicNodeMaterial();
      material.colorNode = lawnTurf({
        stand: grass.stand(), point: positionWorld.xz, footprint, distance: float(10), turf: vec3(1), soil: vec3(1),
      });
      const size = 0.12, pixels = 128;
      const floor = new T.Mesh(new T.PlaneGeometry(size, size), material);
      floor.rotation.x = -Math.PI / 2; floor.position.set(0.6, 0, 0); scene.add(floor);
      const camera = new T.OrthographicCamera(-size / 2, size / 2, size / 2, -size / 2, 0.1, 2);
      camera.position.set(0.6, 1, 0); camera.lookAt(0.6, 0, 0);
      const target = new T.RenderTarget(pixels, pixels);
      renderer.setRenderTarget(target);
      const shades = async (value) => {
        footprint.value = value;
        renderer.render(scene, camera);
        const data = await renderer.readRenderTargetPixelsAsync(target, 0, 0, pixels, pixels);
        const red = [];
        for (let i = 0; i < data.length; i += 4) red.push(data[i]);
        red.sort((a, b) => a - b);
        return {dark: red[Math.floor(red.length * 0.02)], median: red[red.length >> 1]};
      };
      try {
        return {close: await shades(1e-4), far: await shades(0.03), webgpu: renderer.backend.isWebGPUBackend === true};
      } finally {
        renderer.setRenderTarget(null); target.dispose(); floor.geometry.dispose(); material.dispose();
        grass.dispose(); renderer.dispose();
      }
    }""")
    assert result['webgpu'], result
    close, far = result['close'], result['far']
    assert close['dark'] < far['dark'] - 25, result
    assert abs(close['median'] - far['median']) < 30, result


def test_lawn_turf_shows_earth_between_blades_only_near_the_camera(viewer):
    page = _open_outdoor_fixture(viewer)
    size = page.evaluate("""async () => {
      const s = await import('./js/scene/scene.js');
      // Only the turf, without the blades themselves, lit from away from the patch.
      s.scene.getObjectByName('viewer-grass').material.visible = false;
      s.scene.children.find(light => light.isDirectionalLight && light.castShadow).position.set(-2, 3, -2);
      const {modelBounds: {min, max}} = s.getCharacterShadowDebugState();
      return Math.hypot(max[0] - min[0], max[1] - min[1], max[2] - min[2]);
    }""")
    centre, reach = [-1, 0, -1], 0.2
    corners = [[centre[0] + dx, 0, centre[2] + dz] for dx in (-reach, reach) for dz in (-reach, reach)]

    def red_to_green(height):
        # Mean linear red over green of one turf patch, seen from straight above.
        previous = page.evaluate('window.modViewer.getRenderCount()')
        page.evaluate("""async ({point, height}) => {
          const {Vector3} = await import('three/webgpu');
          const s = await import('./js/scene/scene.js');
          const {requestRender} = await import('./js/scene/render-scheduler.js');
          const at = new Vector3(...point).applyMatrix4(window.modViewer.activeMeshes[0].matrixWorld);
          s.camera.position.set(at.x, at.y + height, at.z + height * 0.05);
          s.controls.target.copy(at); s.camera.lookAt(at); s.controls.update(); requestRender();
        }""", {'point': centre, 'height': height})
        page.wait_for_function('count => window.modViewer.getRenderCount() > count', arg=previous)
        xs, ys = zip(*project_mesh_points(page, corners))
        clip = {'x': min(xs), 'y': min(ys), 'width': max(xs) - min(xs), 'height': max(ys) - min(ys)}
        assert clip['width'] >= 8 and clip['height'] >= 8, clip
        linear = _linear_screenshot(page, clip)
        return sum(linear[0::3]) / sum(linear[1::3])

    # Up close the gaps between blades show earth; from afar the same patch is lawn.
    near, far = red_to_green(size * 0.2), red_to_green(size * 2)
    assert near > far * 1.1, (near, far)


def test_night_sky_twinkles_streaks_clouds_the_moon_and_hums_its_neon(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const {Fn, normalWorldGeometry, step, uniform, vec3} = await import('three/tsl');
      const {ENVIRONMENT_PRESETS, createRoomBackdrop, nightSky, shootingStars} =
        await import('./js/scene/environment.js');
      const [width, height] = [256, 144];
      const renderer = new T.WebGPURenderer();
      renderer.setPixelRatio(1); renderer.setSize(width, height);
      await renderer.init();
      const target = new T.RenderTarget(width, height);
      // The home view: level toward -z with a 45 degree vertical field.
      const camera = new T.PerspectiveCamera(45, width / height, 0.1, 10);
      camera.lookAt(0, 0, -1);
      const time = uniform(0);
      const scene = new T.Scene();
      // The whole frame, or the red mean of its central 4x4 pixels toward `look`.
      const draw = async (node, seconds = 0, look = null) => {
        scene.backgroundNode = node; time.value = seconds;
        const view = look ? camera.clone() : camera;
        if (look) view.lookAt(...look);
        renderer.setRenderTarget(target); renderer.render(scene, view); renderer.setRenderTarget(null);
        if (!look) return renderer.readRenderTargetPixelsAsync(target, 0, 0, width, height);
        const centre = await renderer.readRenderTargetPixelsAsync(target, width / 2 - 2, height / 2 - 2, 4, 4);
        return centre.filter((_, i) => i % 4 === 0).reduce((sum, value) => sum + value, 0) / 16;
      };
      const direction = normalWorldGeometry.normalize();
      // Which way up the read rows run.
      const sky = await draw(Fn(() => vec3(step(0, direction.y)))());
      const skyRow = sky[(height - 1) * width * 4] > 128 ? 1 : -1;
      const meteors = Fn(() => shootingStars(direction, time))();
      const frames = [];
      for (let i = 0; i <= 360; i += 1) {
        const pixels = await draw(meteors, i / 10);
        const lit = [];
        for (let p = 0; p < width * height; p += 1)
          if (pixels[p * 4] > 40) lit.push([p % width, Math.floor(p / width), pixels[p * 4]]);
        frames.push(lit);
      }
      // Each run of lit frames is one shooting star.
      const runs = [];
      frames.forEach((lit, i) => {
        if (!lit.length) return;
        if (frames[i - 1]?.length) runs.at(-1).push(lit); else runs.push([lit]);
      });
      const elongation = (lit) => {
        const n = lit.length, mx = lit.reduce((s, [x]) => s + x, 0) / n, my = lit.reduce((s, [, y]) => s + y, 0) / n;
        let xx = 0, yy = 0, xy = 0;
        for (const [x, y] of lit) { xx += (x - mx) ** 2; yy += (y - my) ** 2; xy += (x - mx) * (y - my); }
        const mean = (xx + yy) / 2, spread = Math.sqrt(((xx - yy) / 2) ** 2 + xy ** 2);
        return Math.sqrt((mean + spread) / Math.max(mean - spread, 1e-3));
      };
      const brightest = (lit) => lit.reduce((best, pixel) => (pixel[2] > best[2] ? pixel : best));
      const streaks = runs.map(run => {
        const longest = run.reduce((best, lit) => (lit.length > best.length ? lit : best));
        const [first, last] = [brightest(run[0]), brightest(run.at(-1))];
        return {seconds: run.length / 10, elongation: elongation(longest),
          falls: (first[1] - last[1]) * skyRow > 0};
      });
      // Twinkle between two moments without a shooting star: stars change, the sky's mean does not.
      const quiet = frames.findIndex((lit, i) => i >= 10 && !lit.length && !frames[i + 7]?.length);
      const night = Fn(() => nightSky(direction, ENVIRONMENT_PRESETS.night.backdrop.night, time))();
      const [a, b] = [await draw(night, quiet / 10), await draw(night, quiet / 10 + 0.7)];
      const again = await draw(night, quiet / 10);
      let changed = 0, sumA = 0, sumB = 0;
      for (let i = 0; i < a.length; i += 4) {
        if (Math.abs(a[i] - b[i]) > 8) changed += 1;
        sumA += a[i] + a[i + 1] + a[i + 2]; sumB += b[i] + b[i + 1] + b[i + 2];
      }
      // Clouds drift over the moon now and then; the room's neon glows hum, now and then stuttering.
      const preset = ENVIRONMENT_PRESETS.night;
      const room = createRoomBackdrop(preset, time);
      const backdrop = Fn(() => room(direction))();
      // Away from the moon (and the glows) only stars change: no cloud ever drifts there.
      camera.lookAt(0, 0.35, 1);
      const [early, late] = [await draw(backdrop, 0), await draw(backdrop, 90)];
      camera.lookAt(0, 0, -1);
      let farChanged = 0;
      for (let i = 0; i < early.length; i += 4) if (Math.abs(early[i] - late[i]) > 8) farChanged += 1;
      const moon = [];
      for (let t = 0; t < 240; t += 4) moon.push(await draw(backdrop, t, preset.backdrop.night.moonDirection));
      const [toward] = preset.backdrop.glows.map(({toward: [x, z]}) => [x, 0.11, z]);
      const neon = [];
      for (let t = 0; t < 60; t += 0.1) neon.push(await draw(backdrop, t, toward));
      const median = [...neon].sort((x, y) => x - y)[neon.length >> 1];
      renderer.dispose();
      const clear = Math.max(...moon);
      return {runs: runs.length, streaks, quiet, changed, mean: sumB / sumA,
        repeatable: again.every((value, i) => value === a[i]),
        moon: {dimmed: Math.min(...moon) / clear < 0.95, clear: moon.filter(v => v > clear - 3).length / moon.length,
          farChanged: farChanged / (width * height)},
        neon: {low: Math.min(...neon) / median, high: Math.max(...neon) / median,
          wavers: new Set(neon.map(Math.round)).size}};
    }""")
    # A shooting star every several seconds, each a brief elongated streak falling toward the horizon.
    assert 2 <= result['runs'] <= 12, result
    assert all(s['seconds'] <= 1.2 and s['elongation'] > 2.5 and s['falls'] for s in result['streaks']), result
    # Stars twinkle out of step: many change, the sky as a whole stays as bright, and a moment repeats exactly.
    assert result['quiet'] > 0 and result['changed'] >= 10, result
    assert 0.9 < result['mean'] < 1.1 and result['repeatable'], result
    # A passing cloud dims the moon, which is clear most of the time; the rest of the sky stays cloudless.
    assert result['moon']['dimmed'] and result['moon']['clear'] > 0.4, result
    assert result['moon']['farChanged'] < 0.03, result
    # The neon wavers gently and stutters at times, never dropping out or flaring.
    assert result['neon']['wavers'] >= 5 and 0.45 < result['neon']['low'] < 0.85, result
    assert result['neon']['high'] < 1.1, result


def test_water_and_night_sky_move_on_drawn_frames_or_with_ambient_motion(viewer):
    page = _open_outdoor_fixture(viewer)
    page.evaluate("""async () => {
      const s = await import('./js/scene/scene.js');
      // From the beach, out over open water.
      const {groundHeight, modelBounds: {min, max}} = s.getCharacterShadowDebugState();
      const size = Math.hypot(max[0] - min[0], max[1] - min[1], max[2] - min[2]);
      const [x, z] = [(min[0] + max[0]) / 2, (min[2] + max[2]) / 2];
      s.camera.position.set(x, groundHeight + size * 0.5, z + size * 2);
      s.controls.target.set(x, groundHeight, z + size * 3.5); s.camera.lookAt(s.controls.target); s.controls.update();
    }""")

    def shot():
        with Image.open(io.BytesIO(page.screenshot(clip={'x': 340, 'y': 520, 'width': 600, 'height': 240}))) as image:
            return image.convert('L').tobytes()

    def water(seconds):
        page.evaluate("""async seconds => {
          const {requestRender} = await import('./js/scene/render-scheduler.js');
          const end = performance.now() + seconds * 1000;
          while (performance.now() < end) { requestRender(); await new Promise(requestAnimationFrame); }
          requestRender(); await new Promise(requestAnimationFrame);
        }""", seconds)
        return shot()

    def assert_no_frames():
        count = page.evaluate('window.modViewer.getRenderCount()')
        page.wait_for_timeout(300)
        assert page.evaluate('window.modViewer.getRenderCount()') == count

    def change(before, after):
        return sum(abs(a - b) for a, b in zip(before, after)) / len(before)

    # A second of drawn frames moves the ripples, streaks and glints on (the
    # water stood still before it had a clock).
    start = water(0)
    assert change(start, water(1)) > 0.5
    # It never asks for frames of its own.
    assert_no_frames()

    def motion(enabled):
        page.evaluate("async enabled => (await import('./js/scene/scene.js')).setAmbientMotion(enabled)", enabled)

    def running():
        return page.evaluate(
            "async () => (await import('./js/scene/scene.js')).getEnvironmentDebugState().ambientMotion.running")

    # Ambient motion keeps it moving with no frames requested, until it is switched
    # off or a preset without moving scenery is shown.
    motion(True)
    assert running()
    before = shot()
    page.wait_for_timeout(1000)
    assert change(before, shot()) > 0.5
    motion(False)
    assert not running()
    page.wait_for_timeout(100)
    assert_no_frames()
    motion(True)
    def show(preset):
        page.evaluate("""async id => {
          const s = await import('./js/scene/scene.js');
          s.setEnvironmentPreset(id);
          while (s.getEnvironmentDebugState().preparationInFlight || s.getEnvironmentPreset().id !== id)
            await new Promise(resolve => setTimeout(resolve, 0));
        }""", preset)

    sky = {'x': 340, 'y': 120, 'width': 600, 'height': 300}

    def sky_moves(seconds):
        def sky_shot():
            with Image.open(io.BytesIO(page.screenshot(clip=sky))) as image:
                return image.convert('L').tobytes()

        page.evaluate("""async () => {
          const s = await import('./js/scene/scene.js');
          // Up into open sky, away from the model.
          const {x, y, z} = s.camera.position;
          s.controls.target.set(x, y + 0.35, z + 1); s.camera.lookAt(s.controls.target); s.controls.update();
        }""")
        before = sky_shot()
        page.wait_for_timeout(seconds * 1000)
        return sum(abs(a - b) > 8 for a, b in zip(before, sky_shot())) >= 5

    # Sunset's clouds drift on the same clock.
    show('sunset')
    assert running() and sky_moves(2)
    show('studio')
    assert not running()
    # So do Night's stars, so the lease runs there too.
    show('night')
    assert running() and sky_moves(1)


def test_close_zoom_surface_shadow_stays_smooth_without_redrawing_the_map(viewer):
    payload = model_payload()
    mesh = payload['meshes']['mesh-00']
    mesh.update(pos=append_stream(payload, 'f', [-4,-4,0, 4,-4,0, 4,4,0, -4,4,0]),
                idx=append_stream(payload, 'I', [0,1,2, 0,2,3]), drawindexed=[6,0,0])
    mesh.pop('uv')
    page = _open_fixture(viewer, payload)
    page.evaluate("""async () => {
      const THREE = await import('three/webgpu');
      const {scene, camera, controls, adoptModelMeshes,
        invalidateCharacterShadowGeometry} = await import('./js/scene/scene.js');
      const caster = new THREE.Mesh(new THREE.PlaneGeometry(8, 8),
        new THREE.MeshStandardNodeMaterial({side: THREE.DoubleSide}));
      caster.position.set(-4.685, 0, 0.6);
      caster.castShadow = true;
      scene.add(caster); adoptModelMeshes([caster]); caster.rotation.z = 0.35;
      const light = scene.children.find(object => object.isDirectionalLight && object.castShadow);
      light.position.set(-5, 2, 6);
      controls.target.set(0, 0, 0);
      camera.position.set(0, 0, 1.2);
      camera.lookAt(controls.target); camera.updateMatrixWorld(); controls.update();
      invalidateCharacterShadowGeometry();
    }""")
    states = []
    for distance in (1.2, 0.9):
        page.evaluate("""async distance => {
          const {camera, controls} = await import('./js/scene/scene.js');
          camera.position.z = distance;
          camera.lookAt(controls.target); camera.updateMatrixWorld(); controls.update();
        }""", distance)
        mesh_pixels(page, [[0,0,0]])
        center = project_mesh_points(page, [[0,0,0]])[0]
        clip = {'x': center[0]-180, 'y': center[1]-180, 'width': 360, 'height': 360}
        with Image.open(io.BytesIO(page.screenshot(clip=clip))) as image:
            gray = image.convert('L')
            rows = [[gray.getpixel((x, y)) for x in range(360)] for y in range(60, 300)]
        # A flat receiver has one monotonic transition; per-pixel sample noise
        # introduces repeated backwards steps inside that shadow edge.
        contrast = [row[-1] - row[0] for row in rows]
        # Keep a readable edge without the deep contrast of full key occlusion.
        assert min(contrast) >= 12 and max(contrast) <= 25
        backwards = sum(max(left-right, 0) for row in rows for left, right in zip(row, row[1:]))
        assert backwards < len(rows) / 2, backwards
        states.append(page.evaluate("""async () => {
          const {getCharacterShadowDebugState} = await import('./js/scene/scene.js');
          const {fitCount, shadowUpdateCount} = getCharacterShadowDebugState();
          return {fitCount, shadowUpdateCount};
        }"""))
    assert states[1] == states[0]
    page.locator('#lighting-btn').click()
    page.locator('#lighting-selfShadow').fill('0')
    page.keyboard.press('Escape')
    mesh_pixels(page, [[0,0,0]])
    with Image.open(io.BytesIO(page.screenshot(clip=clip))) as image:
        gray = image.convert('L')
        assert abs(gray.getpixel((359, 180)) - gray.getpixel((0, 180))) < 5


@pytest.mark.parametrize('format_id,mip_count', [
    *((fmt, 4) for fmt in (28, 29, 87, 88, 91, 93, 'rgba8', 'bgra8', 'rgbx8', 'bgrx8')),
    (28, 2), (29, 3), ('bgra8', 2), ('bgrx8', 3),
])
def test_uncompressed_dds_mips_keep_orientation_across_roles_and_reload(
        module_page, format_id, mip_count):
    bgra = format_id in (87, 88, 91, 93, 'bgra8', 'bgrx8')
    alpha = format_id not in (88, 93, 'rgbx8', 'bgrx8')
    top, bottom = (192, 32, 16), (16, 48, 192)

    def fixture(reverse):
        pixels = bytearray()
        for level in range(mip_count):
            size = 8 >> level
            for y in range(size):
                rgb = top if (y < size / 2) != reverse else bottom
                pixels.extend(bytes((*(rgb[::-1] if bgra else rgb),
                                     255 if alpha else 0)) * size)
        return uncompressed_dds(pixels, width=8, height=8, mip_count=mip_count,
                                dxgi_format=format_id if isinstance(format_id, int) else None,
                                bgra=bgra, alpha=alpha)

    data = {"initial": fixture(False), "reloaded": fixture(True)}
    module_page.route('**/mips-*.dds', lambda route: route.fulfill(
        content_type='image/vnd-ms.dds',
        body=data[route.request.url.rsplit('mips-', 1)[1].split('.')[0]]))
    result = module_page.evaluate('''async mipCount => {
      const T = await import('three/webgpu');
      const {uniform} = await import('three/tsl');
      const {loadDDSTexture,reloadDDSTexture} = await import('./js/textures/dds-loader.js');
      const {createGameMaterial,updateGameMaterialTextures,disposeGameMaterial} =
        await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      if(!renderer.backend.isWebGPUBackend || renderer.backend.compatibilityMode) {
        throw Error('Native WebGPU required');
      }
      const errors = [];
      renderer.backend.device.addEventListener('uncapturederror', event => errors.push(event.error.message));
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1,1,1,-1,0,2);camera.position.z=1;
      const quad = new T.Mesh(new T.PlaneGeometry(2,2));scene.add(quad);
      const gameMaterial = createGameMaterial(null,0xffffff);
      const mesh = new T.Mesh(quad.geometry, gameMaterial);
      const nodes = gameMaterial.userData.gameMaterial.bindings;
      const results = [];
      for(const role of ['diffuse','normal_map','normal_data','light_map','material_map','emission_map']) {
        const colorSpace = role === 'diffuse' ? T.SRGBColorSpace : T.NoColorSpace;
        const target = new T.RenderTarget(8,8,{depthBuffer:false,
          colorSpace:role === 'diffuse' ? T.SRGBColorSpace : T.LinearSRGBColorSpace});
        const mipLevel = uniform(0);
        const material = new T.MeshBasicNodeMaterial();
        material.colorNode = nodes[role].textureNode.level(mipLevel).setUpdateMatrix(true).rgb;
        material.toneMapped = false;quad.material=material;
        const sample = async () => {
          renderer.setRenderTarget(target);renderer.render(scene,camera);
          const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,8,8);
          return [1,6].map(y=>Array.from(pixels.slice(y*256+16,y*256+19)));
        };
        // Compile the actual stable binding before its lazy DDS arrives.
        await sample();
        const source = await new Promise((resolve,reject)=>loadDDSTexture('/mips-initial.dds',resolve,reject));
        source.colorSpace = colorSpace;
        updateGameMaterialTextures(mesh,{[role]:source});
        const levels = [];
        for(let level=0;level<mipCount;level++) {mipLevel.value=level;levels.push(await sample());}
        mipLevel.value=0;source.needsUpdate=true;
        const uploadedAgain=await sample();
        const reloaded=await reloadDDSTexture(source,'/mips-reloaded.dds');
        const changedLevels = [];
        for(let level=0;level<mipCount;level++) {mipLevel.value=level;changedLevels.push(await sample());}
        results.push({role,levels,uploadedAgain,changedLevels,stable:reloaded===source && nodes[role].textureNode.value===source});
        updateGameMaterialTextures(mesh,{[role]:null});
        source.dispose();material.dispose();target.dispose();
      }
      disposeGameMaterial(gameMaterial);gameMaterial.dispose();
      quad.geometry.dispose();renderer.dispose();
      return {results,errors};
    }''', mip_count)
    assert result['errors'] == []
    for state in result['results']:
        assert state['stable']
        expected = [[top, bottom] if (8 >> level) > 1 else [top, top]
                    for level in range(mip_count)]
        reversed_expected = [[bottom, top] if (8 >> level) > 1 else [bottom, bottom]
                             for level in range(mip_count)]
        for actual_levels, expected_levels in ((state['levels'], expected),
                                                (state['changedLevels'], reversed_expected)):
            assert all(max(abs(a-b) for a,b in zip(pixel, color)) <= 2
                       for actual, colors in zip(actual_levels, expected_levels)
                       for pixel, color in zip(actual, colors)), state
        assert all(max(abs(a-b) for a,b in zip(pixel, color)) <= 2
                   for pixel, color in zip(state['uploadedAgain'], [top, bottom])), state


@pytest.mark.parametrize('format_id', [None, 28, 29, 87, 88, 91, 93, 'rgbx8', 'bgrx8'])
def test_dds_upload_matches_reference_colors_and_orientation(viewer, tmp_path, format_id):
    dds = tmp_path / 'texture-01.dds'
    top, bottom = (255, 0, 0), (0, 0, 255)
    if format_id is None:
        dds.write_bytes(split_color_dds())
    else:
        top, bottom = (192, 32, 16), (16, 48, 192)
        bgra = format_id in (87, 88, 91, 93, 'bgrx8')
        alpha = format_id not in (88, 93, 'rgbx8', 'bgrx8')
        pixels = b''.join(bytes((*(color[::-1] if bgra else color), 255 if alpha else 0)) * 8
                          for color in (top, bottom))
        dds.write_bytes(uncompressed_dds(
            pixels, dxgi_format=format_id if isinstance(format_id, int) else None,
            bgra=bgra, alpha=alpha))
    reference = tmp_path / 'texture-02.png'
    with Image.new('RGB', (4, 4), top) as image:
        image.paste(bottom, (0, 2, 4, 4))
        image.save(reference)
    publication = server.begin_texture_publication(str(tmp_path))
    urls = [publication.register(str(path)) for path in [dds, reference]]
    publication.commit()
    payload = model_payload()
    mesh = payload['meshes']['mesh-00']
    mesh.update(pos=append_stream(payload, 'f', [0,0,0, 1,0,0, 1,1,0, 0,1,0]),
                uv=append_stream(payload, 'f', [0,0, 1,0, 1,1, 0,1]),
                idx=append_stream(payload, 'I', [0,1,2, 0,2,3]), drawindexed=[6,0,0],
                tex_key='diffuse::texture-01.dds')
    payload['textures'] = dict(zip(['diffuse::texture-01.dds', 'diffuse::texture-02.png'], urls))
    page = _open_fixture(viewer, payload)
    wait_texture(page)
    assert page.evaluate("""async compressed => {
      const {getGameMaterialTexture} = await import('./js/mesh/material-profile.js');
      const {renderer, rendererReady} = await import('./js/scene/scene.js');
      await rendererReady;
      const texture = getGameMaterialTexture(window.modViewer.activeMeshes[0].material, 'diffuse');
      return renderer.backend.isWebGPUBackend && !renderer.backend.compatibilityMode
        && texture.isCompressedTexture === compressed && texture.colorSpace === 'srgb';
    }""", format_id is None)
    points = [[0.5, 0.2, 0], [0.5, 0.8, 0]]
    compressed = mesh_pixels(page, points)
    page.locator('#inspector-tab').click()
    page.locator('.draw-item').click()
    page.locator('.inspector-uv-section summary').click()
    page.wait_for_function("document.querySelector('.inspector-uv-texture').dataset.previewReady === 'true'")
    uv_pixels = '''() => {
      const canvas = document.querySelector('.inspector-uv-texture');
      return [0.75,0.25].map(v => [...canvas.getContext('2d')
        .getImageData(canvas.width/2,canvas.height*v,1,1).data]);
    }'''
    compressed_uv = page.evaluate(uv_pixels)
    assert all(max(abs(a-b) for a,b in zip(actual, expected)) <= 2
               for actual, expected in zip(compressed_uv, [(*bottom, 255), (*top, 255)]))
    page.evaluate("""async () => {
      const {setManualTexOverride} = await import('./js/mesh/mesh-state.js');
      setManualTexOverride(window.modViewer.activeMeshes[0], 'diffuse::texture-02.png');
    }""")
    page.wait_for_function("""() => {
      const texture = window.__getTexture(window.modViewer.activeMeshes[0].material, 'diffuse');
      return texture?.image && !texture.isCompressedTexture;
    }""")
    reference_pixels = mesh_pixels(page, points)
    page.wait_for_function("document.querySelector('.inspector-uv-texture').dataset.previewReady === 'true'")
    assert page.evaluate(uv_pixels) == compressed_uv
    assert compressed[0][2] > compressed[0][0] + 60
    assert compressed[1][0] > compressed[1][2] + 60
    assert all(max(abs(a-b) for a,b in zip(left, right)) < 40
               for left, right in zip(compressed, reference_pixels))


def test_model_dds_sampling_repeats_tiled_uvs_across_reload(viewer):
    payload = model_payload()
    payload['meshes']['mesh-00']['tex_key'] = 'diffuse::texture-01.dds'
    payload['textures'] = {'diffuse::texture-01.dds': '/texture-01.dds'}
    page = viewer({'fixture-01': payload})
    page.route('**/texture-01.dds*', lambda route: route.fulfill(
        content_type='image/vnd-ms.dds', body=split_color_dds()))
    open_model(page, 'fixture-01')
    wait_loaded(page)
    wait_texture(page)
    points = [[.1,.2,0], [.1,.7,0]]
    baseline = mesh_pixels(page, points)
    assert max(abs(a-b) for a,b in zip(*baseline)) > 60
    for shift in (8, -8):
        assert page.evaluate('''async shift => {
          const T = await import('three');
          const {getGameMaterialTexture} = await import('./js/mesh/material-profile.js');
          const mesh = window.modViewer.activeMeshes[0], uv = mesh.geometry.attributes.uv;
          uv.array.set([shift,shift,shift+1,shift,shift,shift+1]); uv.needsUpdate = true;
          const texture = getGameMaterialTexture(mesh.material,'diffuse');
          return texture.wrapS === T.RepeatWrapping && texture.wrapT === T.RepeatWrapping;
        }''', shift)
        tiled = mesh_pixels(page, points)
        assert all(max(abs(a-b) for a,b in zip(before, after)) <= 2
                   for before, after in zip(baseline, tiled))
    page.evaluate('''async () => {
      const {reloadTextures} = await import('./js/mesh/mesh-factory.js');
      await reloadTextures(['diffuse::texture-01.dds'],{force:true});
    }''')
    assert all(max(abs(a-b) for a,b in zip(before, after)) <= 2
               for before, after in zip(baseline, mesh_pixels(page, points)))
    assert page.evaluate('''() => [...window.modViewer.activeMeshes[0].geometry.attributes.uv.array]''') == [
        -8, -8, -7, -8, -8, -7]


def test_unaligned_dds_replacement_fails_locally_and_preserves_viewer(viewer, tmp_path):
    path = tmp_path / 'texture-01.dds'
    path.write_bytes(split_color_dds())
    publication = server.begin_texture_publication(str(tmp_path))
    url = publication.register(str(path))
    publication.commit()
    # A published source can change before its lazy browser request arrives.
    path.write_bytes(dx10_dds(mode6_block() * 2, width=7, height=4, dxgi_format=99))
    try:
        payload = textured_payload()
        key = 'diffuse::texture-01.dds'
        payload['textures'] = {key: url}
        payload['meshes']['mesh-00']['tex_key'] = key
        page = viewer({'fixture-01': payload, 'fixture-02': model_payload()})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.evaluate('''async () => {
          const {hasTexture} = await import('./js/mesh/mesh-factory.js');
          window.hasFixtureTexture = hasTexture;
          const {renderer} = await import('./js/scene/scene.js');
          window.gpuErrors = [];
          renderer.backend.device.addEventListener('uncapturederror',event=>window.gpuErrors.push(event.error.message));
        }''')
        open_model(page, 'fixture-01')
        wait_loaded(page)
        page.wait_for_function('key => !window.hasFixtureTexture(key)', arg=key)
        mesh_pixel(page)
        assert page.locator('#renderer-error').is_hidden()
        open_model(page, 'fixture-02')
        wait_loaded(page)
        mesh_pixel(page)
        assert page.evaluate('window.gpuErrors') == []
        assert page.locator('#renderer-error').is_hidden()
        assert errors == []
    finally:
        publication.discard()


def test_active_uv_refreshes_when_dds_is_replaced_at_the_same_url(viewer, tmp_path):
    path = tmp_path / 'texture-01.dds'
    original = split_color_dds()
    path.write_bytes(original)
    publication = server.begin_texture_publication(str(tmp_path))
    url = publication.register(str(path))
    publication.commit()
    try:
        payload = textured_payload()
        payload['textures']['diffuse::texture-01.dds'] = url
        payload['meshes']['mesh-00']['tex_key'] = 'diffuse::texture-01.dds'
        page = _open_fixture(viewer, payload)
        wait_texture(page)
        page.locator('#inspector-tab').click()
        page.locator('.draw-item').click()
        page.locator('.inspector-uv-section summary').click()
        page.wait_for_function("document.querySelector('.inspector-uv-texture').dataset.previewReady === 'true'")
        page.locator('.inspector-uv-expand').click()
        page.evaluate('''() => {
          window.uvCanvas = document.querySelector('.inspector-uv-outlines');
          window.uvWireframe = uvCanvas.toDataURL();
          window.uvPixels = () => {
            const canvas = document.querySelector('.inspector-uv-texture');
            return [0.25,0.75].map(y=>[...canvas.getContext('2d')
              .getImageData(canvas.width/2,canvas.height*y,1,1).data]);
          };
        }''')
        page.wait_for_function('uvPixels()[0][0] > 240 && uvPixels()[1][2] > 240')
        path.write_bytes(original[:-4] + struct.pack('<I', 0x00005555))
        assert page.evaluate('''async url => {
          const {addTexture,getTexturePreviewSource} = await import('./js/mesh/mesh-factory.js');
          const {setManualTexOverride} = await import('./js/mesh/mesh-state.js');
          const mesh = window.modViewer.activeMeshes[0];
          addTexture(mesh.userData.texKey,url);
          setManualTexOverride(mesh,mesh.userData.texKey);
          return getTexturePreviewSource(mesh.userData.texKey) === url;
        }''', url)
        page.wait_for_function('uvPixels()[0][2] > 240 && uvPixels()[1][0] > 240')
        assert page.evaluate("uvCanvas === document.querySelector('.inspector-uv-outlines') && uvCanvas.toDataURL() === uvWireframe")
        assert page.locator('.uv-viewport').is_visible()
    finally:
        publication.release()


@pytest.mark.parametrize('alpha', [0, 128])
def test_menu_dds_canvas_preserves_pixels_and_viewport(viewer, tmp_path, alpha):
    expected = [(96, 144, 192, alpha), (192, 96, 48, alpha)]
    transparent_expected = expected if alpha else [(0, 0, 0, 0)] * 2
    blocks = []
    for *rgb, alpha in expected:
        bits = int.from_bytes(mode6_block(tuple((value, value) for value in rgb)), 'little')
        for offset in (49, 56):
            bits = (bits & ~(127 << offset)) | ((alpha >> 1) << offset)
        blocks.append(bits.to_bytes(16, 'little'))
    path = tmp_path / 'menu.dds'
    path.write_bytes(dx10_dds(b''.join(blocks), dxgi_format=99, width=4, height=8))
    publication = server.begin_texture_publication(str(tmp_path))
    url = publication.register_menu_image(str(path))
    publication.commit()
    try:
        page = _open_fixture(viewer, textured_payload())
        wait_texture(page)
        before_pixels = mesh_pixel(page)
        before_state = page.evaluate("""async url => {
          const {renderer} = await import('./js/scene/scene.js');
          window.previewState = () => [renderer.getRenderTarget()?.uuid || null,
            renderer.getClearAlpha(), renderer.getScissorTest(), renderer.outputColorSpace,
            renderer.toneMapping, renderer.getPixelRatio(), renderer.autoClear];
          window.previewReads = 0;
          const read = renderer.readRenderTargetPixelsAsync.bind(renderer);
          renderer.readRenderTargetPixelsAsync = (...args) => {window.previewReads++;return read(...args);};
          const before = previewState();
          const {buildMenuPanel} = await import('./js/panels/menu-panel.js');
          buildMenuPanel({option01: {name: 'Option01', var: 'option01', values: ['0', '1'],
            default: '0', image: url}});
          return before;
        }""", url)
        page.wait_for_function("document.querySelector('#menu-list canvas')?.dataset.previewReady === 'true'")
        result = page.evaluate("""() => ({state: previewState(), pixels: [64, 192].map(y =>
          [...document.querySelector('#menu-list canvas').getContext('2d').getImageData(128, y, 1, 1).data])})""")
        assert result['state'] == before_state
        assert all(max(abs(left - right) for left, right in zip(actual, reference)) <= 4
                   for actual, reference in zip(result['pixels'], transparent_expected))
        assert max(abs(left - right) for left, right in zip(before_pixels, mesh_pixel(page))) < 5
        page.evaluate('''async url => {
          const {addTexture} = await import('./js/mesh/mesh-factory.js');
          const {setManualTexOverride} = await import('./js/mesh/mesh-state.js');
          addTexture('diffuse::texture-03.dds',url);
          setManualTexOverride(window.modViewer.activeMeshes[0],'diffuse::texture-03.dds');
        }''', url)
        wait_texture(page)
        dds_requests = []
        page.on('request', lambda request: dds_requests.append(request.url)
                if request.url.split('?')[0] == url else None)
        page.evaluate('''async () => {
          const {renderer} = await import('./js/scene/scene.js');
          const {getReadyTextureForPreview} = await import('./js/mesh/mesh-factory.js');
          const texture = getReadyTextureForPreview('diffuse::texture-03.dds');
          window.uvBorrowedTexture = texture;
          window.uvTextureVersion = texture.version;
          window.uvTextureDisposals = 0;
          texture.addEventListener('dispose',()=>uvTextureDisposals++);
          window.uvPreviewTargets = [];
          const render = renderer.render.bind(renderer);
          renderer.render = (scene,camera) => {
            if(scene.children.some(child=>child.material?.map===texture)) {
              const target = renderer.getRenderTarget();
              uvPreviewTargets.push([target.width,target.height]);
            }
            return render(scene,camera);
          };
        }''')
        page.locator('#inspector-tab').click()
        page.locator('.draw-item').click()
        state_before_uv = page.evaluate('previewState()')
        page.locator('.inspector-uv-section summary').click()
        page.wait_for_function("document.querySelector('.inspector-uv-texture').dataset.previewReady === 'true'")
        uv = page.locator('.inspector-uv-texture').evaluate('''canvas => ({
          aspect:canvas.width/canvas.height,
          pixels:[0.25,0.75].map(y => [...canvas.getContext('2d')
            .getImageData(canvas.width/2,canvas.height*y,1,1).data])})''')
        assert 0.45 < uv['aspect'] < 0.6
        assert all(max(abs(left-right) for left,right in zip(actual,reference)) <= 4
                   for actual,reference in zip(uv['pixels'], [(*rgba[:3], 255) for rgba in expected]))
        alpha_preview = page.evaluate('''async url => {
          const {getDDSPreview} = await import('./js/textures/dds-preview.js');
          const canvas = await getDDSPreview(url,()=>true,{size:32,preserveAspect:true});
          return [0.25,0.75].map(y => [...canvas.getContext('2d')
            .getImageData(canvas.width/2,canvas.height*y,1,1).data]);
        }''', url)
        assert all(max(abs(left-right) for left,right in zip(actual,reference)) <= 4
                   for actual,reference in zip(alpha_preview, transparent_expected))
        assert page.evaluate('previewState()') == state_before_uv
        inline_size = page.evaluate('Math.max(...uvPreviewTargets.at(-1))')
        assert inline_size <= 512
        reads_before_expansion = page.evaluate('previewReads')
        page.locator('.inspector-uv-expand').click()
        page.wait_for_function('Math.max(...uvPreviewTargets.at(-1)) > 512')
        page.wait_for_function("document.querySelector('.uv-viewport-status').hidden")
        assert page.evaluate('previewReads') == reads_before_expansion + 1
        assert page.evaluate('''() => {
          const canvas = document.querySelector('.inspector-uv-texture');
          return Math.max(...uvPreviewTargets.at(-1)) >= Math.max(canvas.width,canvas.height)-32;
        }''')
        expanded_pixels = page.locator('.inspector-uv-texture').evaluate('''canvas =>
          [0.25,0.75].map(y => [...canvas.getContext('2d')
            .getImageData(canvas.width/2,canvas.height*y,1,1).data])''')
        assert expanded_pixels == uv['pixels']
        page.keyboard.press('Escape')
        assert page.locator('.uv-viewport').is_visible()
        page.locator('.uv-viewport-close').click()
        page.locator('.inspector-uv-expand').click()
        assert page.evaluate('previewReads') == reads_before_expansion + 1
        size_before_resize = page.evaluate('Math.max(...uvPreviewTargets.at(-1))')
        page.set_viewport_size({'width': 1440, 'height': 1200})
        page.wait_for_function('size => Math.max(...uvPreviewTargets.at(-1)) > size', arg=size_before_resize)
        page.wait_for_function("document.querySelector('.uv-viewport-status').hidden")
        assert page.evaluate('previewReads') == reads_before_expansion + 2
        page.set_viewport_size({'width': 1280, 'height': 900})
        page.locator('.uv-viewport-close').click()
        assert page.evaluate('previewReads') == reads_before_expansion + 2
        assert page.evaluate('uvBorrowedTexture.version === uvTextureVersion && uvTextureDisposals === 0')
        assert dds_requests == []
        assert page.evaluate('previewState()') == state_before_uv
        cache = page.evaluate('''async url => {
          const {getDDSPreview,clearDDSPreviews} = await import('./js/textures/dds-preview.js');
          const {getReadyTextureForPreview} = await import('./js/mesh/mesh-factory.js');
          const texture = getReadyTextureForPreview('diffuse::texture-03.dds');
          let disposals = 0; texture.addEventListener('dispose',()=>disposals++);
          const options = {size:32,preserveAspect:true,preserveAlpha:false,texture};
          const before = previewReads;
          const a = await getDDSPreview(url,()=>true,options);
          const b = await getDDSPreview(url,()=>true,options);
          const reused = a === b && previewReads === before;
          clearDDSPreviews();
          const [c,d] = await Promise.all([getDDSPreview(url,()=>true,options),getDDSPreview(url,()=>true,options)]);
          const shared = c === d && previewReads === before+1;
          for(let i=0;i<9;i++) await getDDSPreview(`${url}?fixture=${i}`,()=>true,options);
          const evictedBefore = previewReads;
          await getDDSPreview(url,()=>true,options);
          const bounded = previewReads === evictedBefore+1;
          clearDDSPreviews(url);
          await getDDSPreview(url,()=>true,options);
          const invalidated = previewReads===evictedBefore+2;
          clearDDSPreviews();
          const large = {size:2048,texture};
          const largeBefore = previewReads;
          await getDDSPreview(url,()=>true,large);
          await getDDSPreview(`${url}?fixture=large`,()=>true,large);
          await getDDSPreview(`${url}?fixture=large`,()=>true,large);
          const largeReused = previewReads===largeBefore+2;
          await getDDSPreview(url,()=>true,large);
          return {reused,shared,bounded,invalidated,disposals,
            byteBounded:largeReused && previewReads===largeBefore+3};
        }''', url)
        assert cache == {'reused': True, 'shared': True, 'bounded': True, 'invalidated': True,
                         'disposals': 0, 'byteBounded': True}
    finally:
        publication.release()


def test_weight_rig_lazy_load_pose_deforms_vertices_and_ui_reset_restores_them(viewer):
    payload, weights = weighted_payload(include_ineligible=True)
    page = _open_fixture(viewer, payload, {'fixture-weights': weights})
    page.evaluate('window.modViewer.activeMeshes[1].visible = false')
    assert bridge_calls(page, 'weights') == []
    _activate_rig(page, humanoid=True)

    assert page.evaluate("""() => {
      const rig = window.__rigApi;
      rig.beginWeightModelPicking();
      rig.beginRigJointPicking({type: 'selected-joint'});
      const rigOwnsPicking = !rig.getModelWeightState().picking
        && rig.getModelRigState().jointPickIntent?.type === 'selected-joint';
      rig.beginWeightModelPicking();
      const weightOwnsPicking = rig.getModelWeightState().picking && !rig.getModelRigState().jointPickIntent;
      rig.cancelWeightModelPicking();
      return rigOwnsPicking && weightOwnsPicking;
    }""")
    page.evaluate("""() => {
      const rig = window.__rigApi, source = rig.getModelWeightState().sources[0];
      rig.setBoneSelected(source.key, source.availableBoneIds.at(-1), true);
    }""")
    page.wait_for_function('window.__rigApi.getModelPhysicsState().participantCount > 0')
    assert page.evaluate("""() => {
      const rig = window.__rigApi, frequency = rig.getModelPhysicsState().frequencyHz;
      rig.setPhysicsFrequency(frequency + 1.25);
      const changed = rig.getModelPhysicsState().frequencyHz === frequency + 1.25;
      rig.resetModelPhysics();
      return changed && rig.getModelPhysicsState().frequencyHz === frequency;
    }""")
    assert page.evaluate("""() => {
      const rig = window.__rigApi;
      rig.clearSelectedBones();
      const physics = rig.getModelPhysicsState();
      return rig.getModelWeightState().selectedBones.length === 0 && !physics.enabled && physics.participantCount === 0;
    }""")

    joint = page.evaluate("""() => {
      const model = window.__rigApi.getModelRigState().model;
      window.__rigJoint = model.components[0].nodeIds.find(id => id !== model.components[0].rootId);
      window.__rigPosition = window.modViewer.activeMeshes[0].geometry.attributes.position;
      window.__rigBaseline = [...window.__rigPosition.array];
      return window.__rigJoint;
    }""")
    page.locator('.rig-bone-select').select_option(str(joint))
    baseline_pixel = mesh_pixel(page)
    assert page.evaluate("""() => {
      const rig = window.__rigApi;
      rig.setRigJointRotation(window.__rigJoint, [0, 0, Math.SQRT1_2, Math.SQRT1_2], {dragging: true});
      rig.finishRigJointPose(window.__rigJoint);
      return [...window.__rigPosition.array].some((value, i) => Math.abs(value-window.__rigBaseline[i]) > 1e-4);
    }""")
    posed_pixel = mesh_pixel(page)
    assert sum(abs(a-b) for a,b in zip(baseline_pixel, posed_pixel)) > 30
    page.locator('.rig-reset-pose').click()
    assert page.evaluate("""() =>
      window.modViewer.activeMeshes[0].geometry.attributes.position === window.__rigPosition
      && window.__rigPosition.array.every((value, i) => Math.abs(value-window.__rigBaseline[i]) < 1e-5)
    """)
    restored_pixel = mesh_pixel(page)
    assert max(abs(a-b) for a,b in zip(baseline_pixel, restored_pixel)) < 15

    restored = page.evaluate("""async () => {
      const rig = window.__rigApi, api = window.pywebview.api;
      const component = rig.getModelRigState().model.components[0], originalRoot = component.rootId;
      const presetRoot = component.nodeIds.find(id => id !== originalRoot);
      rig.setRigJointRoot(presetRoot);
      rig.setRigJointRotation(originalRoot, [0, 0, Math.SQRT1_2, Math.SQRT1_2]);
      rig.finishRigJointPose(originalRoot);
      let captured;
      const previousSave = api.save_rig_pose_preset;
      api.save_rig_pose_preset = async (path, preset) => {
        captured = preset;
        return {saved: true, presets: [preset]};
      };
      await rig.saveRigPosePreset('Pose 01');
      api.save_rig_pose_preset = previousSave;
      rig.resetRigPose();
      const applied = rig.applyRigPosePresetById(captured.id), state = rig.getModelRigState();
      return {success: applied.success, root: state.model.components[0].rootId,
        posed: Object.hasOwn(state.model.poseRotationByJointId, String(originalRoot)), expectedRoot: presetRoot};
    }""")
    assert restored['success'] and restored['posed']
    assert restored['root'] == restored['expectedRoot']
    assert bridge_calls(page, 'weights') == [['fixture-01']]


def test_weight_rig_overlapping_unregister_rebuilds_using_final_membership(viewer):
    payload, weights = weighted_payload(include_third_member=True)
    page = _open_fixture(viewer, payload, {'fixture-weights': weights})
    page.evaluate('window.modViewer.activeMeshes.slice(1).forEach(mesh => { mesh.visible = false; })')
    _activate_rig(page, humanoid=True)
    initial_joints = page.evaluate('window.__rigApi.getModelRigState().model.joints.length')

    for index in (1, 2):
        assert page.evaluate("""async index => {
          const {unregisterWeightRigMesh} = await import('./js/weight-rig/weight-rig-core.js');
          unregisterWeightRigMesh(window.modViewer.activeMeshes[index]);
          const state = window.__rigApi.getModelRigState();
          return state.loading && !state.loaded && state.model === null;
        }""", index)
    page.wait_for_function('window.__rigApi.getModelRigState().loaded && !window.__rigApi.getModelRigState().loading')
    rebuilt_joints = page.evaluate('window.__rigApi.getModelRigState().model.joints.length')
    assert initial_joints > rebuilt_joints == 2


def test_weight_rig_shape_change_invalidates_and_rebuilds_preserving_root(viewer):
    payload, weights = weighted_payload()
    payload['meshes']['mesh-00']['shape_targets'] = [
        {'var': 'shape01', 'pos': append_stream(payload, 'f', [0, 0, 0, 2, 0, 0, 0, 2, 0])},
    ]
    payload['state']['defaults'] = {'shape01': '0'}
    page = _open_fixture(viewer, payload, {'fixture-weights': weights})
    _activate_rig(page, humanoid=True)
    joint = page.evaluate("""() => {
      const rig = window.__rigApi, component = rig.getModelRigState().model.components[0];
      const joint = component.nodeIds.find(id => id !== component.rootId);
      rig.setRigJointRoot(joint);
      return joint;
    }""")

    assert page.evaluate("""async () => {
      const {setControlValue} = await import('./js/editing/control-state.js');
      const {refreshMeshes} = await import('./js/mesh/mesh-state.js');
      setControlValue('shape01', '1'); refreshMeshes({force: {shapes: true}});
      const state = window.__rigApi.getModelRigState();
      return !state.loaded && !state.loading && state.model === null;
    }""")
    rebuilt = page.evaluate("""async () => {
      await window.__rigApi.activateWeightRig();
      const state = window.__rigApi.getModelRigState();
      return {root: state.model.components[0].rootId, selected: state.selectedJointId};
    }""")
    assert rebuilt == {'root': joint, 'selected': None}


def test_weight_rig_collapsed_source_keeps_weights_and_other_physics_then_recovers(viewer):
    payload, weights = weighted_payload(include_second_member=True)
    weights['meshes']['mesh-01']['source'] = {
        'key': 'stream-02.buf|offset=0', 'file': 'stream-02.buf', 'bone_id_offset': 0,
    }
    payload['meshes']['mesh-01']['shape_targets'] = [
        {'var': 'shape01', 'pos': append_stream(payload, 'f', [0] * 9)},
    ]
    payload['state']['defaults'] = {'shape01': '0'}
    page = _open_fixture(viewer, payload, {'fixture-weights': weights})
    _activate_rig(page)
    page.evaluate("""() => {
      const rig = window.__rigApi;
      rig.getModelWeightState().sources.forEach(source => rig.setBoneSelected(source.key, source.availableBoneIds.at(-1), true));
    }""")
    page.wait_for_function('window.__rigApi.getModelPhysicsState().participantCount === 2')

    for value, participants, errors in [('1', 1, 1), ('0', 2, 0)]:
        state = page.evaluate("""async value => {
          const {setControlValue} = await import('./js/editing/control-state.js');
          const {refreshMeshes} = await import('./js/mesh/mesh-state.js');
          setControlValue('shape01', value); refreshMeshes({force: {shapes: true}});
          await window.__rigApi.activateWeightRig();
          const weight = window.__rigApi.getModelWeightState(), rig = window.__rigApi.getModelRigState();
          return {selections: weight.selectedBones.length, errors: Object.keys(rig.sourceErrors).length};
        }""", value)
        assert state == {'selections': 2, 'errors': errors}
        page.wait_for_function(
            'expected => window.__rigApi.getModelPhysicsState().participantCount === expected',
            arg=participants,
        )
        if errors:
            assert page.locator('.weight-rig-status').filter(has_text='Rig unavailable: no usable faces.').is_visible()


def test_clip_switch_that_rebuilds_one_mesh_session_holds_every_mesh_on_the_shown_pose(module_page):
    result = module_page.evaluate('''async () => {
      const T=await import('three/webgpu');
      const {createSkinningRuntime}=await import('./js/weight-rig/skinning-runtime.js');
      const {createWeightRuntimeState}=await import('./js/weight-rig/weight-runtime.js');
      const {createAnimationMeshSession}=await import('./js/weight-rig/rig-animation-meshes.js');
      const gpu=await import('./js/mesh/deformation-gpu.js');
      const renderer=new T.WebGPURenderer();renderer._getFallback=null;
      try {await renderer.init();} catch {return {unavailable:true};}
      if (!renderer.backend.isWebGPUBackend || renderer.backend.compatibilityMode) return {unavailable:true};
      renderer._animation.stop();renderer.setSize(16,16);gpu.setAnimationComputeRenderer(renderer);
      const runtime=createWeightRuntimeState(),skin=createSkinningRuntime({...runtime,requestRender:()=>{}});
      const scene=new T.Scene(),camera=new T.PerspectiveCamera(60,1,.1,100);camera.position.z=10;
      const rest=[0,0,0,1,0,0,0,1,0,1,1,0];
      const build=()=>{
        const geometry=new T.BufferGeometry();
        geometry.setAttribute('position',new T.Float32BufferAttribute(rest,3));
        geometry.setAttribute('normal',new T.Float32BufferAttribute([0,0,1,0,0,1,0,0,1,0,0,1],3));
        geometry.setIndex([0,1,2,1,3,2]);
        const mesh=new T.Mesh(geometry,new T.MeshBasicNodeMaterial());mesh.frustumCulled=false;
        const state=runtime.stateFor(mesh);
        Object.assign(state,{loaded:true,baselinePositions:new Float32Array(rest),
          baselineNormals:geometry.attributes.normal.array.slice(),influenceCount:4,boneIds:[101],
          indices:Uint32Array.from({length:16},()=>101),
          weights:Float32Array.from({length:16},(_,index)=>index%4?0:1)});
        scene.add(mesh);return {mesh,state};
      };
      const morph=()=>({ranges:new Float32Array([0,0,0,1,1,2,2,2]),
        entries:new Float32Array([0,0,0,2,0,1,0, 0,0,0,1,0,0,1]),weights:new Float32Array(1)});
      const plain=build(),morphed=build();
      morphed.state.animationMorph=morph();
      const states=new Map([plain,morphed].map(({mesh,state})=>[mesh,state]));
      const session=createAnimationMeshSession({states,skinningRuntime:skin,setVisibility:()=>{},
        invalidateShadow:()=>{},requestRender:()=>{}});
      session.prepare({meshes:new Map([plain,morphed].map(({mesh})=>[mesh,new Map([[101,0]])]))},{deform:true});
      const shift=x=>new Map([[0,new T.Matrix4().makeTranslation(x,0,0)]]);
      const moved=x=>rest.map((value,index)=>index%3===0?value+x:value);
      const read=async attribute=>[...new Float32Array(await renderer.getArrayBufferAsync(attribute.data))];
      // What the viewport draws: GPU storage when the mesh is bound to it, else its own array.
      const shown=({mesh})=>{
        const attribute=mesh.geometry.attributes.position;
        return attribute.isInterleavedBufferAttribute?read(attribute):Promise.resolve([...attribute.array]);
      };
      const show=async()=>{
        await gpu.animationComputeSettled();
        gpu.withAnimationGpuAccess(()=>renderer.render(scene,camera));
      };
      session.apply(shift(1));await show();
      const first=await Promise.all([plain,morphed].map(shown));
      // The next clip brings its own facial morphs: the second mesh's session is rebuilt.
      morphed.state.animationMorph=morph();
      session.apply(shift(3));
      const held=await Promise.all([plain,morphed].map(shown));
      await show();
      const next=await Promise.all([plain,morphed].map(shown));
      session.stop();
      for (const {mesh} of [plain,morphed]) {skin.disposeMesh(mesh);mesh.geometry.dispose();mesh.material.dispose();}
      renderer.dispose();gpu.setAnimationComputeRenderer(null);
      return {first,held,next,start:moved(1),target:moved(3)};
    }''')
    if result.get('unavailable'):
        pytest.skip('GPU skinning requires a compatible WebGPU device')
    # The rebuilt mesh never falls back to its rest buffers, and no mesh moves ahead of it.
    for meshes, expected in ((result['first'], result['start']), (result['held'], result['start']),
                             (result['next'], result['target'])):
        for positions in meshes:
            assert positions == pytest.approx(expected, abs=2e-5)


def test_effects_mask_red_channel_sets_the_opacity_of_a_part(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const L = await import('./js/mesh/blend-layers.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      scene.add(new T.AmbientLight(0xffffff,2));
      const light = new T.DirectionalLight(0xffffff,1);
      light.position.set(0,0,2); scene.add(light);
      const back = M.createGameMaterial(null,0x0000ff,{hasUv:false});
      const backMesh = new T.Mesh(new T.PlaneGeometry(2,2),back); scene.add(backMesh);
      const size = 64;
      const target = new T.RenderTarget(size,size,{depthBuffer:true});
      renderer.setRenderTarget(target);
      const sample = async (red, bind = true) => {
        const front = M.createGameMaterial(null,0xff0000,{hasUv:true,blend:{effectsMask:true}});
        M.setGameMaterialRimEnabled(front,false);
        const mesh = new T.Mesh(new T.PlaneGeometry(2,2),front);
        mesh.position.z = 0.5; scene.add(mesh);
        L.attachBlendLayers(mesh);
        const mask = new T.DataTexture(new Uint8Array([red,255,255,255]),1,1);
        mask.colorSpace = T.NoColorSpace; mask.needsUpdate = true;
        M.updateGameMaterialTextures(mesh,{opacity_map:bind ? mask : null});
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,size,size);
        let redSum = 0, blueSum = 0;
        for (let index = 0; index < size*size; index++) { redSum += pixels[index*4]; blueSum += pixels[index*4+2]; }
        const flags = {transparent:front.transparent,depthWrite:front.depthWrite,uses:M.usesOpacityMask(front)};
        L.detachBlendLayers(mesh);
        scene.remove(mesh); mesh.geometry.dispose(); M.disposeGameMaterial(front); front.dispose(); mask.dispose();
        return {red:redSum/(size*size),blue:blueSum/(size*size),...flags};
      };
      try {
        const plain = M.createGameMaterial(null,0xff0000,{hasUv:true});
        const plainFlags = {transparent:plain.transparent,uses:M.usesOpacityMask(plain)};
        M.disposeGameMaterial(plain); plain.dispose();
        return {plainFlags, solid:await sample(0), half:await sample(128), discarded:await sample(255),
                unbound:await sample(255,false), webgpu:renderer.backend.isWebGPUBackend===true};
      } finally {
        renderer.setRenderTarget(null); target.dispose();
        backMesh.geometry.dispose(); M.disposeGameMaterial(back); back.dispose(); renderer.dispose();
      }
    }""")
    assert result['webgpu']
    assert result['plainFlags'] == {'transparent': False, 'uses': False}
    for case in ('solid', 'half', 'discarded', 'unbound'):
        assert (result[case]['transparent'], result[case]['depthWrite'], result[case]['uses']) == (True, True, True)
    # Red 0 is solid, red 255 shows what is behind, and a mask that is not bound leaves the part solid.
    assert result['solid']['red'] > 100 and result['solid']['blue'] < 10, result
    assert result['discarded']['red'] < 10 and result['discarded']['blue'] > 100, result
    assert result['unbound']['red'] > 100 and result['unbound']['blue'] < 10, result
    ratio = result['half']['red'] / result['solid']['red']
    assert abs(ratio - 0.5) < 0.08 and result['half']['blue'] > 40, result


@pytest.mark.parametrize("kind", ["effects_mask", "see_through_light_map"])
def test_a_masked_part_shows_its_solid_and_translucent_pixels_whatever_their_order(module_page, kind):
    result = module_page.evaluate("""async (kind) => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const F = await import('./js/mesh/mesh-factory.js');
      const D = await import('./js/textures/decode.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      // One draw holding a far quad (solid red) and a near quad (green, half masked), indexed either way round.
      const quad = (z) => [-1,-1,z, 1,-1,z, 1,1,z, -1,1,z];
      const parts = [
        new Float32Array([...quad(0.2), ...quad(0.6)]),
        new Float32Array([0.75,0.5, 0.75,0.5, 0.75,0.5, 0.75,0.5, 0.25,0.5, 0.25,0.5, 0.25,0.5, 0.25,0.5]),
        new Uint32Array([0,1,2, 0,2,3, 4,5,6, 4,6,7]),
        new Uint32Array([4,5,6, 4,6,7, 0,1,2, 0,2,3]),
      ];
      const blob = new Uint8Array(parts.reduce((total, part) => total + part.byteLength, 0));
      const refs = []; let offset = 0;
      for (const part of parts) {
        blob.set(new Uint8Array(part.buffer), offset);
        refs.push({offset, length: part.byteLength}); offset += part.byteLength;
      }
      D.setGeometryBlob(blob.buffer);
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const size = 32;
      const target = new T.RenderTarget(size,size,{depthBuffer:true});
      const texture = (bytes, space) => {
        const data = new T.DataTexture(new Uint8Array(bytes),2,1);
        data.colorSpace = space; data.magFilter = T.NearestFilter; data.minFilter = T.NearestFilter;
        data.needsUpdate = true; return data;
      };
      const render = async (idx) => {
        const scene = new T.Scene();
        scene.add(new T.AmbientLight(0xffffff,2));
        const backMaterial = M.createGameMaterial(null,0x0000ff,{hasUv:false});
        const backMesh = new T.Mesh(new T.PlaneGeometry(2,2), backMaterial);
        backMesh.position.z = -0.5; scene.add(backMesh);
        // Either mask source splits the part the same way: an effects mask keeps 1 - red, an Asset's see-through
        // mask covers by its light map's red (here about half where red is 112).
        const effects = kind === 'effects_mask';
        const payload = effects ? {opacity_mask:true}
          : {blend_mode:'masked', translucent_mask:{source:'light_map', offset:0, width:1}};
        const mesh = F.buildMesh('masked', {pos:refs[0], uv:refs[1], idx, ...payload});
        M.setGameMaterialRimEnabled(mesh.material,false);
        const color = texture([0,255,0,255, 255,0,0,255], T.SRGBColorSpace);
        const mask = texture(effects ? [128,0,0,255, 0,0,0,255] : [112,0,0,255, 255,0,0,255], T.NoColorSpace);
        M.updateGameMaterialTextures(mesh,effects ? {diffuse:color,opacity_map:mask} : {diffuse:color,light_map:mask});
        scene.add(mesh);
        renderer.setRenderTarget(target);
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,size,size);
        let sums = [0,0,0];
        for (let index = 0; index < size*size; index++) for (let c = 0; c < 3; c++) sums[c] += pixels[index*4+c];
        const info = {mean:sums.map((value) => value/(size*size)), transparent:mesh.material.transparent,
                      depthWrite:mesh.material.depthWrite, layers:mesh.children.length};
        mesh.geometry.dispose(); M.disposeGameMaterial(mesh.material); mesh.material.dispose();
        color.dispose(); mask.dispose(); backMesh.geometry.dispose(); backMaterial.dispose();
        return info;
      };
      try {
        return {farFirst:await render(refs[2]), nearFirst:await render(refs[3]),
                webgpu:renderer.backend.isWebGPUBackend===true};
      } finally {
        renderer.setRenderTarget(null); target.dispose(); renderer.dispose();
      }
    }""", kind)
    assert result['webgpu']
    far, near = result['farFirst'], result['nearFirst']
    assert (far['transparent'], far['depthWrite'], far['layers']) == (True, True, 2), result
    # The half-masked green layer lets the red layer behind it show through (not the background), in both orders.
    assert far['mean'][0] > 25 and far['mean'][1] > 25 and far['mean'][2] < 10, result
    assert all(abs(a - b) <= 3 for a, b in zip(far['mean'], near['mean'])), result


def test_new_models_and_parts_build_main_and_mirror_shaders_before_their_first_frame(viewer):
    page = viewer({'fixture-01': model_payload(), 'fixture-02': model_payload()})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    mirror = page.evaluate("""async () => {
      const s = await import('./js/scene/scene.js');
      const { requestRender } = await import('./js/scene/render-scheduler.js');
      const mirrorDrawn = () => { const mirror = s.getEnvironmentDebugState().mirror;
        return mirror.shown && mirror.active && mirror.hasOutput; };
      // The first model's mirror pass is held while it warms, as a later model's is.
      for (let i = 0; i < 240 && !mirrorDrawn(); i++) { requestRender(); await new Promise(requestAnimationFrame); }
      // Record every shader built for the main view or the mirror (the shadow camera is orthographic).
      const nodes = s.renderer._nodes, build = nodes.getForRender.bind(nodes);
      window.__builds = [];
      nodes.getForRender = (renderObject, useAsync = false) => {
        if (nodes.get(renderObject).nodeBuilderState === undefined && renderObject.camera.isPerspectiveCamera) {
          window.__builds.push({object: renderObject.object, async: useAsync, main: renderObject.camera === s.camera,
            precompiling: s.renderer._isPreCompiling});
        }
        return build(renderObject, useAsync);
      };
      return mirrorDrawn();
    }""")
    assert mirror
    # A second model's main pass is warmed while frames are held; its mirror pass draws
    # nothing until its shaders are warmed after that first frame. Neither builds when drawn.
    open_model(page, 'fixture-02')
    wait_loaded(page)
    model = page.evaluate("""async () => {
      const s = await import('./js/scene/scene.js');
      const { requestRender } = await import('./js/scene/render-scheduler.js');
      for (let i = 0; i < 240 && s.getEnvironmentDebugState().mirror.held; i++) {
        requestRender(); await new Promise(requestAnimationFrame);
      }
      for (let i = 0; i < 4; i++) { requestRender(); await new Promise(requestAnimationFrame); }
      const meshes = new Set(window.modViewer.activeMeshes);
      const builds = window.__builds.splice(0).filter(item => meshes.has(item.object));
      return {
        warmedMain: builds.some(item => item.async && item.main),
        warmedMirror: builds.some(item => item.async && !item.main),
        syncWhenDrawn: builds.filter(item => !item.async).map(item => (item.main ? 'main' : 'mirror')),
      };
    }""")
    assert model == {'warmedMain': True, 'warmedMirror': True, 'syncWhenDrawn': []}, model
    result = page.evaluate("""async () => {
      const s = await import('./js/scene/scene.js');
      const { requestRender } = await import('./js/scene/render-scheduler.js');
      const builds = window.__builds;
      builds.length = 0;
      // A new part arrives held (no layers), as Asset Fill and props do.
      const source = window.modViewer.activeMeshes[0];
      const part = new source.constructor(source.geometry, source.material.clone());
      part.position.copy(source.position);
      s.scene.add(part);
      part.layers.mask = 0;
      await s.precompileObject(part, source.layers.mask);
      const precompiled = builds.splice(0);
      part.layers.mask = source.layers.mask;
      for (let i = 0; i < 4; i++) { requestRender(); await new Promise(requestAnimationFrame); }
      const drawn = builds.splice(0).filter(item => item.object === part);
      s.scene.remove(part);
      part.material.dispose();
      return {
        precompiledMain: precompiled.filter(item => item.object === part && item.async && item.main).length,
        precompiledMirror: precompiled.filter(item => item.object === part && item.async && !item.main).length,
        // The precompile must not draw a whole reflection, which builds every mesh synchronously.
        syncDuringPrecompile: precompiled.filter(item => !item.async && item.precompiling).length,
        syncWhenDrawn: drawn.map(item => (item.main ? 'main' : 'mirror')),
      };
    }""")
    assert result == {
        'precompiledMain': 1, 'precompiledMirror': 1, 'syncDuringPrecompile': 0, 'syncWhenDrawn': [],
    }, result
