"""WebGPU regression for the WuWa iris preview."""

from core.materials.profiles import material_profile_for


def test_eye_highlight_uses_scalar_and_rotated_uv(module_page):
    result = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(16, 16);
      renderer.setRenderTarget(target);
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 10);
      camera.position.z = 2;
      const key = new T.DirectionalLight(0xffffff, 1);
      key.position.z = 2;
      scene.add(key, new T.AmbientLight(0xffffff, 0.5));
      M.setFaceKeyLight(key);
      const texture = (data, w, h) => {
        const t = new T.DataTexture(new Uint8Array(data), w, h);
        t.needsUpdate = true;
        return t;
      };
      const diffuse = texture([30, 30, 30, 255], 1, 1);
      const glint = texture([0, 0, 0, 255, 0, 0, 255, 255,
                             0, 0, 0, 255, 0, 0, 0, 255], 2, 2);
      const geometry = new T.PlaneGeometry(2, 2);
      const materials = [];
      const sample = async (eyeColor, eyeRotation) => {
        const material = M.createGameMaterial(profile, 0xffffff, {portrait: {
          layer: 'iris', forward: 'y', glintChannel: 'b', glintPower: 0.45,
          eyePosition: [0.5, 0.5], eyeColor, eyeRotation,
        }});
        materials.push(material);
        const mesh = new T.Mesh(geometry, material);
        scene.add(mesh);
        M.updateGameMaterialTextures(mesh, {diffuse, glint, portraitEnabled: true});
        await new Promise(requestAnimationFrame);
        renderer.render(scene, camera);
        const pixels = Array.from(await renderer.readRenderTargetPixelsAsync(target, 0, 0, 16, 16));
        scene.remove(mesh);
        return pixels;
      };
      const a = await sample([3, 1, 3], 0);
      const b = await sample([1, 3, 1], 0);
      const c = await sample([3, 1, 3], Math.PI / 2);
      for (const material of materials) M.disposeGameMaterial(material);
      for (const resource of [geometry, diffuse, glint, target, renderer]) resource.dispose();
      return [a.every((v, i) => v === b[i]), a.some((v, i) => v !== c[i])];
    }""", material_profile_for("wuwa", "wwmi").to_metadata())
    assert result == [True, True]
