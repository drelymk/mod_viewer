"""Viewer look lifecycle and native WebGPU lighting readback."""

import os
from pathlib import Path

from PIL import Image, ImageChops

from .support import bridge_calls, open_model, wait_loaded
from .payloads import model_payload


def select_character_look(page, look):
    page.locator("#character-look-btn").click()
    page.locator(f'#character-look-menu [data-character-look="{look}"]').click()


def test_character_look_restores_without_changing_manual_controls(viewer):
    page = viewer({"fixture-01": model_payload()}, preferences={
        "characterLook": "anime-studio", "environmentLight": True, "ambientFill": 43,
    })
    page.wait_for_function("""async () => {
      const scene = await import('./js/scene/scene.js');
      return document.querySelector('#character-look-btn use').getAttribute('href') === '#icon-look-anime-studio' &&
        scene.getCharacterLightingState().status === 'ready';
    }""")
    open_model(page, "fixture-01")
    wait_loaded(page)
    page.locator("#light-btn").click()
    assert page.locator("#environment-light").is_enabled()
    assert page.locator("#environment-light").is_checked()
    assert page.locator("#light-slider").is_disabled()
    page.locator("#light-btn").click()
    page.locator("#lighting-btn").click()
    assert page.locator("#lighting-ambientFill").input_value() == "43"
    page.locator("#lighting-btn").click()
    page.locator("#character-look-btn").click()
    assert page.locator("#character-look-menu [role=menuitemradio]").count() == 4
    assert page.locator('#character-look-menu [aria-checked="true"]').get_attribute("data-character-look") == "anime-studio"
    assert page.locator('#character-look-menu [aria-checked="true"]').get_attribute("data-tip")
    page.keyboard.press("ArrowRight")
    assert page.locator('#character-look-menu [data-character-look="environment-matched"]').evaluate(
        "element => element === document.activeElement"
    )
    page.keyboard.press("Escape")
    assert page.locator("#character-look-menu").is_hidden()
    assert page.locator("#character-look-btn").evaluate("element => element === document.activeElement")
    page.locator("#character-look-btn").click()
    page.locator('#character-look-menu [data-character-look="environment-matched"]').click()
    page.locator("#light-btn").click()
    assert page.locator("#environment-light").is_enabled()
    assert page.locator("#light-slider").is_disabled()
    page.locator("#light-btn").click()
    page.locator("#lighting-btn").click()
    page.locator("#lighting-reset").click()
    assert page.locator("#character-look-btn use").get_attribute("href") == "#icon-look-classic"
    assert page.locator("#lighting-ambientFill").input_value() == "100"
    page.wait_for_function("""() => window.__bridge.calls.some(call =>
      call.name === 'preferencesSave' && call.args[0]?.characterLook === 'classic')""")
    assert all("characterLook" not in str(call) or "classic" in str(call) or
               "environment-matched" in str(call) for call in bridge_calls(page, "preferencesSave"))
    if directory := os.environ.get("MOD_VIEWER_LOOK_EVIDENCE"):
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        page.locator("#environment-tab-studio").click()
        page.wait_for_function('window.modViewer.getEnvironmentPreset().id === "studio"')
        for look in ("classic", "anime-studio"):
            count = page.evaluate("window.modViewer.getRenderCount()")
            select_character_look(page, look)
            page.wait_for_function("n => window.modViewer.getRenderCount() > n", arg=count)
            page.locator("#canvas-container").screenshot(path=output / f"studio-{look}.png")
        with Image.open(output / "studio-classic.png") as before, Image.open(output / "studio-anime-studio.png") as after:
            ImageChops.difference(before.convert("RGB"), after.convert("RGB")).save(output / "studio-difference.png")


def test_character_look_hdr_and_display_readback(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const L = await import('./js/mesh/character-lighting.js');
      const E = await import('./js/scene/environment.js');
      const renderer = new T.WebGPURenderer();
      renderer._getFallback = null;
      await renderer.init();
      renderer._animation.stop();
      renderer.setSize(64, 64);
      renderer.toneMapping = T.NoToneMapping;
      const scene = new T.Scene();
      const ambient = new T.AmbientLight(0xffffff, .55);
      const hemi = new T.HemisphereLight(0xffffff, 0x30343f, .35);
      const key = new T.DirectionalLight(0xffffff, 1);
      key.position.set(-1, 1, 1);
      scene.add(ambient, hemi, key, key.target);
      M.setFaceKeyLight(key);
      const camera = new T.OrthographicCamera(-1, 1, 1, -1, .1, 10);
      camera.position.z = 3;
      const geometry = new T.SphereGeometry(.8, 48, 32);
      const material = M.createGameMaterial(null, 0xffffff);
      const mesh = new T.Mesh(geometry, material);
      scene.add(mesh);
      const env = E.createEnvironmentController({
        renderer, scene, ambientLight: ambient, hemisphereLight: hemi, lightTarget: key.target,
      });
      const hdr = new T.RenderTarget(64, 64, {
        type: T.HalfFloatType, colorSpace: T.LinearSRGBColorSpace,
      });
      const sdr = new T.RenderTarget(64, 64, {colorSpace: T.SRGBColorSpace});
      const read = async target => {
        renderer.setRenderTarget(target);
        renderer.render(scene, camera);
        renderer.setRenderTarget(null);
        return renderer.readRenderTargetPixelsAsync(target, 0, 0, 64, 64);
      };
      const measure = async () => {
        const h = await read(hdr), s = await read(sdr);
        let n = 0, over = 0, peak = 0, sum = 0, display = 0, clipped = 0;
        const channels = [0, 0, 0];
        let low = Infinity, high = 0;
        for (let y = 0; y < 64; y++) for (let x = 0; x < 64; x++) {
          if ((x - 31.5)**2 + (y - 31.5)**2 > 22**2) continue;
          const i = (y * 64 + x) * 4;
          const rgb = [0, 1, 2].map(c => T.DataUtils.fromHalfFloat(h[i+c]));
          const p = Math.max(...rgb);
          n++; if (p > 1) over++; peak = Math.max(peak, p);
          sum += (rgb[0] + rgb[1] + rgb[2]) / 3;
          rgb.forEach((v, c) => channels[c] += v);
          low = Math.min(low, (rgb[0] + rgb[1] + rgb[2]) / 3);
          high = Math.max(high, (rgb[0] + rgb[1] + rgb[2]) / 3);
          display += (s[i] + s[i+1] + s[i+2]) / 3;
          if (Math.max(s[i], s[i+1], s[i+2]) === 255) clipped++;
        }
        return {over: over/n, peak, mean: sum/n, display: display/n, clipped: clipped/n,
          channels: channels.map(v => v/n), variation: high-low};
      };
      const results = {};
      try {
        await env.prepare();
        for (const preset of ['default', 'studio', 'indoor', 'outdoor', 'sunset', 'night']) {
          env.setPreset(preset);
          await env.prepare();
          const p = env.getPreset();
          key.color.setRGB(...p.keyColor);
          for (const look of ['classic', 'anime-studio', 'inspection', 'environment-matched']) {
            L.setCharacterLook(look);
            env.setCharacterLook(look, false);
            key.color.setRGB(...(['inspection', 'anime-studio'].includes(look) ? [1,1,1] : p.keyColor));
            key.intensity = look === 'classic' ? 1 : look === 'anime-studio' ? .88 :
              look === 'inspection' ? .9 : .9;
            results[preset + '/' + look] = await measure();
          }
        }
        const programs = () => [renderer._pipelines.programs.vertex.size, renderer._pipelines.programs.fragment.size];
        const warmPrograms = programs(), timings = {};
        renderer.setRenderTarget(hdr);
        for (const look of ['classic', 'anime-studio']) {
          L.setCharacterLook(look); env.setCharacterLook(look, false);
          key.color.setRGB(...(look === 'classic' ? E.ENVIRONMENT_PRESETS.night.keyColor : [1,1,1]));
          key.intensity = look === 'classic' ? 1 : .88;
          const start = performance.now();
          for (let i = 0; i < 20; i++) {
            mesh.rotation.y = i * .05;
            renderer.render(scene, camera);
          }
          await renderer.backend.device.queue.onSubmittedWorkDone();
          timings[look] = (performance.now() - start) / 20;
        }
        renderer.setRenderTarget(null);
        results.benchmark = {warmPrograms, finalPrograms: programs(), msPerFrame: timings,
          captures: env.getDebugState().totalPmremGenerationCount};
        const {uniform} = await import('three/tsl');
        const swatch = uniform(new T.Color(0xcfa08a));
        material.colorNode = swatch; material.needsUpdate = true;
        mesh.rotation.y = 0;
        results.pale = await measure();
        swatch.value.setHex(0x326db5); results.blue = await measure();
        swatch.value.setHex(0x17141c); results.dark = await measure();
        swatch.value.setHex(0xffffff); material.metalness = 1; material.roughness = .22;
        results.metal = await measure();
        return results;
      } finally {
        L.setCharacterLook('classic');
        env.dispose(); hdr.dispose(); sdr.dispose(); geometry.dispose();
        M.disposeGameMaterial(material); material.dispose(); renderer.dispose();
      }
    }""")
    print("\nCharacter lighting HDR and SDR:", result)
    for preset in ("default", "studio", "outdoor"):
        classic = result[f"{preset}/classic"]
        anime = result[f"{preset}/anime-studio"]
        assert anime["over"] < classic["over"] * 0.5, (preset, classic, anime)
        assert anime["mean"] > 0.15
    for look in ("anime-studio", "inspection"):
        baseline = result[f"default/{look}"]["mean"]
        for preset in ("studio", "indoor", "outdoor", "sunset", "night"):
            assert abs(result[f"{preset}/{look}"]["mean"] - baseline) < 0.025
    assert result["benchmark"]["warmPrograms"] == result["benchmark"]["finalPrograms"]
    assert result["blue"]["channels"][2] > result["blue"]["channels"][0]
    assert result["dark"]["mean"] < result["pale"]["mean"]
    assert result["pale"]["variation"] > 0.02
    assert result["metal"]["mean"] > 0.01


def test_neutral_capture_commits_only_when_ready_and_retries_explicitly(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const L = await import('./js/mesh/character-lighting.js');
      const E = await import('./js/scene/environment.js');
      const {createCharacterLookTransition} = await import('./js/scene/character-look-transition.js');
      const renderer = new T.WebGPURenderer();
      renderer._getFallback = null;
      await renderer.init(); renderer._animation.stop(); renderer.setSize(32, 32);
      const scene = new T.Scene(), ambient = new T.AmbientLight(0xffffff, .55);
      const hemi = new T.HemisphereLight(0xffffff, 0x30343f, .35);
      const key = new T.DirectionalLight(0xffffff, 1);
      key.position.set(-1, 1, 1); scene.add(ambient, hemi, key, key.target);
      M.setFaceKeyLight(key);
      const camera = new T.OrthographicCamera(-1, 1, 1, -1, .1, 10);
      camera.position.z = 3;
      const geometry = new T.SphereGeometry(.8, 32, 24);
      const material = M.createGameMaterial(null, 0xffffff);
      scene.add(new T.Mesh(geometry, material));
      const target = new T.RenderTarget(32, 32, {type: T.HalfFloatType, colorSpace: T.LinearSRGBColorSpace});
      const gates = [];
      let fail = true, defaultAttempts = 0, applied = 'classic';
      const original = T.PMREMGenerator.prototype.fromScene;
      T.PMREMGenerator.prototype.fromScene = function(capture, ...args) {
        if (capture.userData.iblPresetId === 'default') {
          defaultAttempts++;
          if (fail) throw Error('fixture capture failure');
        }
        return original.call(this, capture, ...args);
      };
      const env = E.createEnvironmentController({
        renderer, scene, ambientLight: ambient, hemisphereLight: hemi, lightTarget: key.target,
        precompileCapture: capture => capture.userData.iblPresetId === 'default'
          ? new Promise(resolve => gates.push(resolve)) : undefined,
        onPresetApplied: () => key.color.setRGB(...env.getPreset().keyColor),
      });
      const transition = createCharacterLookTransition({
        neutralReady: env.isNeutralCaptureReady,
        prepareNeutral: env.prepareNeutralCapture,
        apply(look) {
          applied = look; L.setCharacterLook(look); env.setCharacterLook(look, false);
          const neutral = look === 'inspection' || look === 'anime-studio';
          key.color.setRGB(...(neutral ? [1,1,1] : env.getPreset().keyColor));
          key.intensity = neutral ? .88 : look === 'classic' ? 1 : .9;
        },
      });
      const until = async predicate => {
        for (let i = 0; i < 1000; i++) {
          if (predicate()) return;
          await new Promise(resolve => setTimeout(resolve, 5));
        }
        throw Error('transition timeout');
      };
      const pixel = async () => {
        renderer.setRenderTarget(target); renderer.render(scene, camera); renderer.setRenderTarget(null);
        return Array.from(await renderer.readRenderTargetPixelsAsync(target, 16, 16, 1, 1));
      };
      const programs = () => [renderer._pipelines.programs.vertex.size, renderer._pipelines.programs.fragment.size];
      try {
        env.setPreset('outdoor'); await env.prepare();
        const backdrop = scene.backgroundNode, node = scene.environmentNode;
        const texture = node.value, before = await pixel(), warmed = programs();
        transition.request('inspection');
        await until(() => gates.length === 1);
        transition.request('classic'); gates.shift()();
        await until(() => !env.getDebugState().preparationInFlight);
        const canceledAttempts = defaultAttempts;
        transition.request('anime-studio');
        await until(() => gates.length === 1);
        const pending = await pixel();
        const intact = applied === 'classic' && node.value === texture && scene.backgroundNode === backdrop;
        transition.request('environment-matched');
        transition.request('inspection');
        await until(() => env.getDebugState().preparationInFlight);
        gates.shift()();
        await until(() => transition.getState().status === 'failed');
        const failure = {applied, attempts: defaultAttempts, textureUnchanged: node.value === texture};
        // Passive scene synchronization must not retry a failed capture.
        env.setCharacterLook('environment-matched', false);
        env.setPreset('outdoor'); await env.prepare();
        await new Promise(resolve => setTimeout(resolve, 20));
        const passiveAttempts = defaultAttempts;
        fail = false; transition.request('anime-studio', true);
        await until(() => gates.length === 1); gates.shift()();
        await until(() => transition.getState().status === 'ready');
        await pixel();
        const committed = {applied, attempts: defaultAttempts, sameNode: scene.environmentNode === node,
          sameBackdrop: scene.backgroundNode === backdrop, neutralTexture: node.value !== texture,
          outdoorCaptures: env.getDebugState().resources.outdoor.generationCount, programs: programs()};
        transition.request('environment-matched');
        const restoredWater = node.value === texture && scene.backgroundNode === backdrop;
        transition.dispose();
        // A disposed viewer must neither generate nor apply an outstanding room.
        const scene2 = new T.Scene(), key2 = new T.DirectionalLight();
        const ambient2 = new T.AmbientLight(), hemi2 = new T.HemisphereLight();
        scene2.add(key2, key2.target, ambient2, hemi2);
        let release, appliedAfterDispose = false;
        const env2 = E.createEnvironmentController({renderer, scene: scene2, ambientLight: ambient2,
          hemisphereLight: hemi2, lightTarget: key2.target,
          precompileCapture: capture => capture.userData.iblPresetId === 'default'
            ? new Promise(resolve => { release = resolve; }) : undefined});
        env2.setPreset('indoor'); await env2.prepare();
        const transition2 = createCharacterLookTransition({neutralReady: env2.isNeutralCaptureReady,
          prepareNeutral: env2.prepareNeutralCapture, apply: () => { appliedAfterDispose = true; }});
        transition2.request('inspection');
        await until(() => !!release);
        transition2.dispose(); env2.dispose(); release();
        await new Promise(resolve => setTimeout(resolve, 20));
        return {before, pending, intact, canceledAttempts, failure, passiveAttempts, committed, restoredWater, warmed,
          appliedAfterDispose, attemptsAfterDispose: defaultAttempts};
      } finally {
        transition.dispose(); env.dispose(); T.PMREMGenerator.prototype.fromScene = original;
        target.dispose(); geometry.dispose(); M.disposeGameMaterial(material); material.dispose(); renderer.dispose();
        L.setCharacterLook('classic');
      }
    }""")
    assert result["intact"] and result["before"] == result["pending"], result
    assert result["canceledAttempts"] == 0
    assert result["failure"] == {"applied": "environment-matched", "attempts": 1, "textureUnchanged": True}
    assert result["passiveAttempts"] == 1
    assert result["committed"]["applied"] == "anime-studio"
    assert result["committed"]["attempts"] == 2
    assert result["committed"]["sameNode"] and result["committed"]["sameBackdrop"]
    assert result["committed"]["neutralTexture"] and result["restoredWater"]
    assert result["committed"]["outdoorCaptures"] == 1
    assert result["committed"]["programs"] == result["warmed"]
    assert not result["appliedAfterDispose"] and result["attemptsAfterDispose"] == 2
