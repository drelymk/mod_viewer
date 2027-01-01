"""Dedicated WebGPU checks for the profile-selected static blush model."""

from core.materials.profiles import material_profile_for


def test_face_multiplier_preview_and_disabled_fallback(module_page):
    result = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(16, 16);
      renderer.setRenderTarget(target);
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1, 1, 1, -1, .1, 500);
      camera.position.z = 2;
      const geometry = new T.PlaneGeometry(2, 2);
      geometry.setAttribute('uv1', new T.Float32BufferAttribute([.1,.5, .1,.5, .1,.5, .1,.5], 2));
      const mat = M.createGameMaterial(profile, 0xffffff, {
        faceSdf: true, portrait: {layer:'face', forward:'y', faceColor:[1, .5, .45],
          faceColorUv:1, faceColorChannel:'a', faceColorFade:[100,300]},
      });
      const mesh = new T.Mesh(geometry, mat);
      const key = new T.DirectionalLight(0xffffff, 1);
      key.position.z = 2;
      scene.add(mesh, key, new T.AmbientLight(0xffffff, .5));
      M.setFaceKeyLight(key);
      const make = (alpha = 255) => {
        const tex = new T.DataTexture(new Uint8Array([255, 255, 255, alpha]), 1, 1);
        tex.needsUpdate = true;
        return tex;
      };
      const diffuse = make(), opaque = make();
      const sdf = new T.DataTexture(new Uint8Array([
        255,255,255,0, 255,255,255,255, 255,255,255,255, 255,255,255,0,
      ]), 4, 1);
      sdf.needsUpdate = true;
      const sample = async (enabled, mask = sdf) => {
        M.updateGameMaterialTextures(mesh, {diffuse, face_sdf:mask, portraitEnabled:enabled});
        await new Promise(requestAnimationFrame);
        renderer.render(scene, camera);
        return Array.from(await renderer.readRenderTargetPixelsAsync(target, 8, 8, 1, 1));
      };
      const on = await sample(true), off = await sample(false), restored = await sample(true);
      const unmasked = await sample(true, opaque);
      camera.position.z = 200;
      const middle = await sample(true);
      camera.position.z = 400;
      const far = await sample(true), farOff = await sample(false);
      M.disposeGameMaterial(mat);
      renderer.setRenderTarget(null);
      for (const item of [mat, geometry, diffuse, sdf, opaque, target, renderer]) item.dispose();
      return {on, off, restored, unmasked, middle, far, farOff};
    }""", material_profile_for("nte", "nte").to_metadata())
    assert result["on"] == result["restored"]
    assert result["unmasked"] == result["off"]
    assert result["far"] == result["farOff"]
    assert result["on"][1] < result["middle"][1] < result["off"][1]
    assert abs(result["on"][0] - result["off"][0]) <= 2
    assert result["on"][1] < result["off"][1] and result["on"][2] < result["off"][2]


def test_mirrored_static_blush_and_disabled_fallback(module_page):
    result = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const { portraitBaseColor } = await import('./js/mesh/portrait.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(128, 128);
      renderer.setRenderTarget(target);
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 10);
      camera.position.z = 2;
      const enabled = T.TSL.uniform(true);
      const state = {
        portrait: { layer: 'face', blush: {
          model: 'mirrored_uv', center: [0.5, 0.5], offset_x: 0.12, offset_y: 0,
          offset_y_scale: 0.1, radius_scale: 0.01, width: 0.1, smooth: 0.7, color: [1, 0.5, 0.5],
        }},
        portraitEnabled: enabled, bindings: { diffuse: { enabledNode: T.TSL.uniform(true) } },
      };
      const material = new T.MeshBasicNodeMaterial();
      material.colorNode = portraitBaseColor(state, T.TSL.vec3(1));
      const geometry = new T.PlaneGeometry(2, 2);
      scene.add(new T.Mesh(geometry, material));
      const sample = async () => {
        await new Promise(requestAnimationFrame);
        renderer.render(scene, camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target, 0, 0, 128, 128);
        const pixel = (x, y) => Array.from(pixels.slice(4 * (y * 128 + x), 4 * (y * 128 + x) + 3));
        return [pixel(48, 64), pixel(79, 64), pixel(64, 20)];
      };
      const on = await sample();
      enabled.value = false;
      const off = await sample();
      enabled.value = true;
      state.bindings.diffuse.enabledNode.value = false;
      const noDiffuse = await sample();
      const M = await import('./js/mesh/material-profile.js');
      const gameMaterial = M.createGameMaterial(profile, 0xffffff, {
        faceSdf: true, portrait: { layer: 'face', forward: 'y', blush: state.portrait.blush },
      });
      const mesh = scene.children[0];
      mesh.material = gameMaterial;
      if (gameMaterial.userData.gameMaterial.bindings.expression) throw Error('Unused expression binding');
      const diffuse = new T.DataTexture(new Uint8Array([255, 255, 255, 255]), 1, 1);
      const sdf = new T.DataTexture(new Uint8Array([128, 128, 128, 255]), 1, 1);
      diffuse.needsUpdate = sdf.needsUpdate = true;
      const key = new T.DirectionalLight(0xffffff, 1);
      key.position.z = 2;
      scene.add(key, new T.AmbientLight(0xffffff, 0.5));
      M.setFaceKeyLight(key);
      M.updateGameMaterialTextures(mesh, { diffuse, face_sdf: sdf, portraitEnabled: true });
      const integratedOn = await sample();
      M.updateGameMaterialTextures(mesh, { diffuse, face_sdf: sdf, portraitEnabled: false });
      const integratedOff = await sample();
      M.disposeGameMaterial(gameMaterial);
      for (const item of [gameMaterial, diffuse, sdf]) item.dispose();
      renderer.setRenderTarget(null);
      for (const item of [geometry, material, target, renderer]) item.dispose();
      return {on, off, noDiffuse, integratedOn, integratedOff};
    }""", material_profile_for("silver_palace", "svp").to_metadata())
    left, right, outside = result["on"]
    assert left == right
    assert left[0] > left[1] == left[2], result
    assert outside[0] == outside[1] == outside[2]
    assert result["off"] == result["noDiffuse"] == [outside, outside, outside]
    assert result["integratedOn"][0] != result["integratedOff"][0]
    assert result["integratedOn"][2] == result["integratedOff"][2]
