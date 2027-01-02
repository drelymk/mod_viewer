"""Viewer look lifecycle and native WebGPU lighting readback."""

import os
from pathlib import Path

from PIL import Image, ImageChops

from .support import bridge_calls, open_model, wait_loaded
from .payloads import model_payload


def test_character_look_restores_without_changing_manual_controls(viewer):
    page = viewer({"fixture-01": model_payload()}, preferences={
        "characterLook": "anime-studio", "environmentLight": True, "ambientFill": 43,
    })
    page.wait_for_function("document.querySelector('#character-look').value === 'anime-studio'")
    open_model(page, "fixture-01")
    wait_loaded(page)
    page.locator("#light-btn").click()
    assert page.locator("#environment-light").is_disabled()
    assert page.locator("#environment-light").is_checked()
    assert page.locator("#light-slider").is_enabled()
    page.locator("#light-btn").click()
    page.locator("#lighting-btn").click()
    assert page.locator("#lighting-ambientFill").input_value() == "43"
    page.locator("#character-look").select_option("environment-matched")
    page.locator("#light-btn").click()
    assert page.locator("#environment-light").is_enabled()
    assert page.locator("#light-slider").is_disabled()
    page.locator("#light-btn").click()
    page.locator("#lighting-btn").click()
    page.locator("#lighting-reset").click()
    assert page.locator("#character-look").input_value() == "classic"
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
            page.locator("#lighting-btn").click()
            page.locator("#character-look").select_option(look)
            page.locator("#lighting-btn").click()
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
        for (const preset of ['default', 'studio', 'outdoor', 'sunset', 'night']) {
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
        for preset in ("studio", "outdoor", "sunset", "night"):
            assert abs(result[f"{preset}/{look}"]["mean"] - baseline) < 0.025
    assert result["benchmark"]["warmPrograms"] == result["benchmark"]["finalPrograms"]
    assert result["blue"]["channels"][2] > result["blue"]["channels"][0]
    assert result["dark"]["mean"] < result["pale"]["mean"]
    assert result["pale"]["variation"] > 0.02
    assert result["metal"]["mean"] > 0.01
