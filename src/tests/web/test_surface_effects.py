"""WebGPU checks for auxiliary surface bindings."""

import pytest

from core.games.registry import asset_spec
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


@pytest.mark.parametrize("kind", ["hair", "relief", "single", "strand", "coat", "regions", "luster"])
def test_surface_preview_needs_all_maps_and_restores_pixels(module_page, kind):
    errors = []
    module_page.on("console", lambda event: errors.append(event.text) if event.type == "error" else None)
    archive = {
        "single": dict(slots=["single"], controls=dict(gain=1, low=0.6, high=1)),
        "strand": dict(slots=["strand"], controls=dict(power=1, offset=0)),
        "coat": dict(slots=["coat", "reflection"], controls=dict(thickness=1, normal=1, scale=3, lit=1, shade=0.8)),
        "regions": dict(slots=["region", "atlas", "cap_two"],
                        layers=[dict(code=50, row=9, slot="cap_two", low=0, high=1, gain=1)]),
        "luster": dict(slots=["anisotropy", "glitter", "crystal", "sparkle"],
                       controls=dict(direction=0, roughness=0.5, blend=0.5, glitter_gain=1, seed=2,
                                     scale_one=0.25, camera_speed=0.2, scatter=1, distortion=0.5)),
    }
    game, api = "wuwa", "wwmi"
    if kind in archive:
        game, api = ("silver_palace", "svp") if kind in ("luster", "coat") else ("nte", "nte")
        config = dict(archive[kind], kind=kind, uv=0)
    else:
        config = dict(asset_spec("WWMI").surface_effects["previews"][kind])
    if kind == "hair":
        config.update(slots=["hair_ramp", "hair_uv", "hair_noise"],
                      controls=dict(hair_center=0.7, hair_width=0.4, hair_gain=1, hair_noise=1))
    elif kind == "relief":
        config.update(uv=2, slots=["flow_map", "height_map", "coverage"],
                      controls=dict(relief_height=2, relief_min=4, relief_max=4, relief_scale=2,
                                    relief_flow=0.2, flow_scale=1, coverage_gain=1))
    result = module_page.evaluate("""async ({profile, surface, slots}) => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      if (!renderer.backend.isWebGPUBackend || renderer.backend.compatibilityMode) return null;
      const target = new T.RenderTarget(32, 32);
      renderer.setRenderTarget(target);
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 10);
      camera.position.z = 2;
      const key = new T.DirectionalLight(0xffffff, 1);
      key.position.z = 2;
      M.setFaceKeyLight(key);
      scene.add(key, new T.AmbientLight(0xffffff, 0.3));
      const geometry = new T.PlaneGeometry(2, 2);
      geometry.setAttribute('uv2', geometry.attributes.uv.clone());
      const material = M.createGameMaterial(profile, 0xffffff, {surface});
      const mesh = new T.Mesh(geometry, material);
      mesh.rotation.y = 0.6;
      scene.add(mesh);
      const pixels = new Uint8Array(256 * 4);
      for (let i = 0; i < 256; i++) pixels.set([i % 16 < 8 ? 30 : 200, 80, 80, 255], 4 * i);
      const diffuse = new T.DataTexture(pixels, 256, 1);
      diffuse.needsUpdate = true;
      const effect = new T.DataTexture(new Uint8Array([255, 90, 40, 255]), 1, 1);
      effect.needsUpdate = true;
      const region = new T.DataTexture(new Uint8Array([50, 255, 255, 255]), 1, 1);
      region.needsUpdate = true;
      const sample = async count => {
        const maps = slots.map((k,i)=>[k,i<count?(k==='region'?region:effect):null]);
        M.updateGameMaterialTextures(mesh, {diffuse, ...Object.fromEntries(maps)});
        await new Promise(requestAnimationFrame);
        renderer.render(scene, camera);
        return Array.from(await renderer.readRenderTargetPixelsAsync(target, 0, 0, 32, 32));
      };
      const plain = await sample(0), partial = await sample(slots.length-1);
      const active = await sample(slots.length), restored = await sample(0);
      if (slots.includes('region')) {
        region.image.data[0] = 75;
        region.needsUpdate = true;
        const unmatched = await sample(slots.length);
        if (!plain.every((v,i)=>v===unmatched[i])) throw Error('Unclassified region changed');
      }
      region.dispose();
      M.disposeGameMaterial(material);
      for (const resource of [material, geometry, diffuse, effect, target, renderer]) resource.dispose();
      const same = a => a.every((v,i)=>v===plain[i]);
      return [same(partial), same(active), same(restored)];
    }""", dict(profile=material_profile_for(game, api, material_kind="body").to_metadata(),
              surface={"archive" if kind in archive else kind: config}, slots=config["slots"]))
    assert not errors
    if result is None:
        pytest.skip("A core WebGPU adapter is unavailable")
    assert result == [True, False, True]
