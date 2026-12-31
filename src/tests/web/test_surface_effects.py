"""WebGPU checks for auxiliary surface bindings."""

from core.materials.profiles import material_profile_for


def test_surface_bindings_restore_the_unmodified_material(module_page):
    result = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(4, 4);
      renderer.setRenderTarget(target);
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 10);
      camera.position.z = 2;
      const light = new T.DirectionalLight(0xffffff, 1);
      light.position.z = 2;
      scene.add(light, new T.AmbientLight(0xffffff, 0.5));
      const geometry = new T.PlaneGeometry(2, 2);
      const material = M.createGameMaterial(profile, 0xffffff, {
        surface: {matcap: true, matcapStrength: 1, matcapMetalStrength: 5}
      });
      const mesh = new T.Mesh(geometry, material);
      scene.add(mesh);
      const tex = bytes => {
        const t = new T.DataTexture(new Uint8Array(bytes), 1, 1);
        t.needsUpdate = true;
        return t;
      };
      const diffuse = tex([60, 60, 60, 255]), effect = tex([180, 30, 10, 255]);
      const sample = async (matcap) => {
        M.updateGameMaterialTextures(mesh, {diffuse, matcap});
        await new Promise(requestAnimationFrame);
        renderer.render(scene, camera);
        return Array.from((await renderer.readRenderTargetPixelsAsync(target, 0, 0, 4, 4)).slice(0, 4));
      };
      M.updateGameMaterialTextures(mesh, {});
      renderer.render(scene, camera);
      const samples = [await sample(null), await sample(effect), await sample(null)];
      scene.remove(light);
      samples.push(await sample(null), await sample(effect));
      M.disposeGameMaterial(material);
      for (const resource of [material, geometry, diffuse, effect, target, renderer]) resource.dispose();
      return samples;
    }""", material_profile_for("wuwa", "wwmi", material_kind="body").to_metadata())
    plain, matcap, restored, ambient, ambient_matcap = result
    assert plain == restored
    assert matcap != plain
    assert ambient == ambient_matcap


def test_eye_mask_limits_secondary_highlight(module_page):
    errors = []
    module_page.on("console", lambda event: errors.append(event.text) if event.type == "error" else None)
    result = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(4, 4);
      renderer.setRenderTarget(target);
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 10);
      camera.position.z = 2;
      const key = new T.DirectionalLight(0xffffff, 1);
      key.position.z = 2;
      scene.add(key, new T.AmbientLight(0xffffff, 0.5));
      M.setFaceKeyLight(key);
      const geometry = new T.PlaneGeometry(2, 2);
      const material = M.createGameMaterial(profile, 0xffffff, {portrait: {
        layer: 'iris', forward: 'y', channels: 'r', glintChannel: 'b', eyeMask: true, eyeWidth: [1, 1],
        eyeMaskChannel: 'r', eyeMaskCutoutChannel: 'a', eyePosition: [0.46, 0.45],
        eyeScale: 0.8, eyeColor: [0.8, 0.4, 0.7],
      }});
      const mesh = new T.Mesh(geometry, material);
      scene.add(mesh);
      const tex = bytes => {
        const t = new T.DataTexture(new Uint8Array(bytes), 1, 1);
        t.needsUpdate = true;
        return t;
      };
      const diffuse = tex([60, 60, 60, 255]), glint = tex([0, 0, 0, 255]);
      const open = tex([255, 0, 0, 0]), closed = tex([255, 0, 0, 255]);
      const sample = async eye_mask => {
        M.updateGameMaterialTextures(mesh, {diffuse, glint, eye_mask, portraitEnabled: true});
        await new Promise(requestAnimationFrame);
        renderer.render(scene, camera);
        return Array.from((await renderer.readRenderTargetPixelsAsync(target, 0, 0, 4, 4)).slice(0, 4));
      };
      const samples = [await sample(null), await sample(open), await sample(closed)];
      M.disposeGameMaterial(material);
      for (const resource of [material, geometry, diffuse, glint, open, closed, target, renderer]) resource.dispose();
      return samples;
    }""", material_profile_for("wuwa", "wwmi").to_metadata())
    plain, open_mask, closed_mask = result
    assert not errors
    assert open_mask[0] > plain[0], (plain, open_mask, closed_mask)
    assert closed_mask == plain
