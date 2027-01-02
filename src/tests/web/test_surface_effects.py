"""WebGPU checks for auxiliary surface bindings."""

from dataclasses import replace

import pytest

from core.games.registry import asset_spec
from core.materials.profiles import material_profile_for
from core.materials.resolution import render_features


def test_strand_frame_is_per_vertex_and_orthogonal(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const { prepareStrandFrame } = await import('./js/mesh/strand-frame.js');
      const geometry = new T.PlaneGeometry(2, 2, 2, 2);
      const position = geometry.attributes.position;
      for (let i = 0; i < position.count; i++) {
        position.setZ(i, 0.3 * position.getX(i) ** 2 + 0.2 * position.getY(i) ** 2);
      }
      geometry.computeVertexNormals();
      const prepared = prepareStrandFrame(geometry, T);
      const axis = geometry.attributes.strandAxis;
      const normal = geometry.attributes.strandRestNormal;
      let error = 0;
      for (let i = 0; i < axis.count; i++) {
        const a = new T.Vector3().fromBufferAttribute(axis, i);
        const n = new T.Vector3().fromBufferAttribute(normal, i);
        error = Math.max(error, Math.abs(a.length() - 1), Math.abs(a.dot(n)));
      }
      const variation = new T.Vector3().fromBufferAttribute(axis, 0)
        .distanceTo(new T.Vector3().fromBufferAttribute(axis, axis.count - 1));
      geometry.dispose();
      return { prepared, error, variation };
    }""")
    assert result["prepared"]
    assert result["error"] < 1e-5
    assert result["variation"] > 0.01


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
    assert not errors, "\n".join(errors)
    assert open_mask[0] > plain[0], (plain, open_mask, closed_mask)
    assert closed_mask == plain


@pytest.mark.parametrize("kind", [
    "hair", "relief", "single", "strand", "strand_ramp", "hair_highlight", "coat", "regions", "luster", "glitter_pattern", "metal", "caps",
    "shadow", "stockings", "masked_band", "palette",
])
def test_surface_preview_needs_all_maps_and_restores_pixels(module_page, kind):
    errors = []
    module_page.on("console", lambda event: errors.append(event.text) if event.type == "error" else None)
    archive = {
        "single": dict(slots=["single"], controls=dict(gain=1, low=0.6, high=1)),
        "strand": dict(slots=["strand"], controls=dict(power=1, offset=0)),
        "strand_ramp": dict(slots=["strand", "atlas"], row=0, controls=dict(power=1, offset=0, stretch=1)),
        "hair_highlight": dict(slots=["specular_mask"], lobes=[dict(roughness=0.5, shift=0.1, width=1, color=[1, 0, 0])]),
        "coat": dict(slots=["coat", "reflection"], controls=dict(thickness=1, normal=1, scale=3, lit=1, shade=0.8)),
        "regions": dict(slots=["region", "atlas", "cap_two"],
                        layers=[dict(code=50, row=9, slot="cap_two", low=0, high=1, gain=1)]),
        "luster": dict(slots=["anisotropy", "glitter", "crystal", "sparkle"],
                       controls=dict(direction=0, roughness=0.5, blend=0.5, glitter_gain=1, seed=2,
                                     scale_one=0.25, camera_speed=0.2, scatter=1, distortion=0.5)),
        "glitter_pattern": dict(slots=["glitter", "glitter_map"],
                                controls=dict(glitter_gain=4, seed=0, scale_one=0.8, camera_speed=5,
                                              glitter_tiling=[4, 4, 0, 0], glitter_color=[0.88, 0.43, 0.11, 1],
                                              glitter_hue=0.6, glitter_highlight=8, glitter_star=True)),
    }
    game, api = "wuwa", "wwmi"
    if kind == "palette":
        game, api = "nte", "nte"
        config = dict(palette=asset_spec("NTE").archive_effects["hair_palette"], slots=["band_mask"], uv=0)
    elif kind == "masked_band":
        config = dict(asset_spec("WWMI").surface_effects[kind], slots=["band_mask"], uv=0)
    elif kind == "metal":
        game, api = "genshin", "gimi"
        config = dict(kind=kind, slots=["packed_metal"], scale=1, brightness=2, dark=[0.5] * 3, light=[2] * 3)
    elif kind == "shadow":
        game, api = "genshin", "gimi"
        config = dict(kind=kind, slots=["packed_shadow"], area=0.55, width=1)
    elif kind == "stockings":
        game, api = "genshin", "gimi"
        config = dict(kind=kind, slots=["packed_stockings"], scale=2, strength=1.25)
    elif kind == "caps":
        game, api = "zzz", "zzmi"
        config = dict(kind="region_caps", slots=["packed_cap0", "packed_cap1", "packed_cap2"],
                      layers=[dict(region=i, mode=i, slot=f"packed_cap{i}", color=1, alpha=1, tint=[1] * 3)
                              for i in range(3)])
    elif kind in archive:
        game, api = ("silver_palace", "svp") if kind in ("luster", "glitter_pattern", "coat", "hair_highlight") else ("nte", "nte")
        effect_kind = {"strand_ramp": "strand", "glitter_pattern": "luster"}.get(kind, kind)
        config = dict(archive[kind], kind=effect_kind, uv=0)
    else:
        config = dict(asset_spec("WWMI").surface_effects["previews"][kind])
    if kind == "hair":
        config.update(slots=["hair_ramp", "hair_uv", "hair_noise"],
                      controls=dict(hair_center=0.7, hair_width=0.4, hair_gain=1, hair_noise=1))
    elif kind == "relief":
        config.update(uv=2, slots=["flow_map", "height_map", "coverage"],
                      controls=dict(relief_height=2, relief_min=4, relief_max=4, relief_scale=2,
                                    relief_flow=0.2, flow_scale=1, coverage_gain=1))
    profile = material_profile_for(game, api, material_kind="body")
    if kind in ("strand", "strand_ramp"):
        # Exercise the optional strand renderer separately from the labelled mask profile.
        assert "strand" not in profile.surface_models
        profile = replace(profile, surface_models=(*profile.surface_models, "strand"))
    key = "highlights" if kind in archive else "packed" if kind in ("metal", "caps", "shadow", "stockings") else kind
    if kind == "palette":
        key = "masked_band"
    proof = {"surface": {key: config}, "textures": {}}
    assert "surface" not in render_features(proof, replace(profile, surface_models=()))
    surface = render_features(proof, profile)["surface"]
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
      if (['strand', 'hair_highlight', 'luster'].includes(surface.highlights?.kind)) {
        const { prepareStrandFrame } = await import('./js/mesh/strand-frame.js');
        prepareStrandFrame(geometry, T);
      }
      if (surface.masked_band) key.position.set(-1, 0, 0.08);
      const {materialConstruction} = await import('./js/mesh/material-construction.js');
      const options = materialConstruction(profile, {surface}, {hasUv:true});
      if (!options.surface)
        throw Error('surface profile selection');
      const material = M.createGameMaterial(profile, 0xffffff, options);
      const mesh = new T.Mesh(geometry, material);
      mesh.rotation.y = 0.6;
      scene.add(mesh);
      const pixels = new Uint8Array(256 * 4);
      for (let i = 0; i < 256; i++) pixels.set([i % 16 < 8 ? 30 : 200, 80, 80, 255], 4 * i);
      const diffuse = new T.DataTexture(pixels, 256, 1);
      diffuse.needsUpdate = true;
      const effect = new T.DataTexture(new Uint8Array([255, surface.masked_band ? 200 : 90, 40, 255]), 1, 1);
      effect.needsUpdate = true;
      const pattern = new T.DataTexture(new Uint8Array([255, 255, 255, 255]), 1, 1);
      pattern.needsUpdate = true;
      const region = new T.DataTexture(new Uint8Array([50, 255, 255, 255]), 1, 1);
      region.needsUpdate = true;
      const idMap = new T.DataTexture(new Uint8Array([255, 0, 0, 255]), 1, 1);
      const coverageMap = new T.DataTexture(new Uint8Array([0, 0, 255, 255]), 1, 1);
      idMap.needsUpdate = coverageMap.needsUpdate = true;
      const sample = async (count, mask = idMap, coverage = coverageMap) => {
        const maps = slots.map((k,i)=>[k,i<count?(k==='region'?region:k==='glitter_map'?pattern:effect):null]);
        const packed = surface.packed ? {light_map: mask, material_map: coverage} : {};
        M.updateGameMaterialTextures(mesh, {diffuse, ...packed, ...Object.fromEntries(maps)});
        await new Promise(requestAnimationFrame);
        renderer.render(scene, camera);
        return Array.from(await renderer.readRenderTargetPixelsAsync(target, 0, 0, 32, 32));
      };
      if (surface.packed) {
        // Compile before any lazy texture arrives, as in an Asset preview.
        renderer.render(scene, camera);
        await new Promise(requestAnimationFrame);
      }
      const plain = await sample(0), partial = await sample(slots.length-1);
      const active = await sample(slots.length), restored = await sample(0);
      let channelSums;
      if (surface.highlights?.kind === 'hair_highlight') {
        const change = [0, 0, 0];
        active.forEach((v, i) => { if (i % 4 < 3) change[i % 4] += v - plain[i]; });
        if (!(change[0] > Math.abs(change[2]))) throw Error('Hair highlight lost its authored tint');
      }
      if (slots.includes('glitter_map')) {
        pattern.image.data.fill(0, 0, 3);
        pattern.needsUpdate = true;
        const blackPattern = await sample(slots.length);
        if (!plain.every((v,i)=>v===blackPattern[i])) throw Error('Black glitter pattern contributed light');
        pattern.image.data.fill(255, 0, 3);
        pattern.needsUpdate = true;
      }
      if (surface.hair) {
        // A bright ramp must not add a veil over black paint.
        for (let i = 0; i < pixels.length; i += 4) pixels.fill(0, i, i + 3);
        diffuse.needsUpdate = true;
        const black = await sample(0), ramped = await sample(slots.length);
        if (!black.every((v,i)=>v===ramped[i])) throw Error('Hair ramp brightened black paint');
      }
      if (surface.masked_band?.palette) {
        channelSums = [];
        for (const rgb of [[255,66,0], [255,185,0], [0,66,255], [0,66,0]]) {
          effect.image.data.set(rgb);
          effect.needsUpdate = true;
          const pixels = await sample(1);
          channelSums.push(pixels.reduce((a,b)=>a+b,0));
          if (rgb[0] === 0 && rgb[2] === 0 && !pixels.every((v,i)=>v===plain[i]))
            throw Error('Green background changed the hair');
        }
      } else if (surface.masked_band) {
        effect.image.data[0] = 0;
        effect.needsUpdate = true;
        const noHighlight = await sample(1);
        // Both green values exceed the hard cutoff. Only the offset moves the band.
        effect.image.data[1] = 74;
        effect.needsUpdate = true;
        const dark = await sample(1);
        const sum = pixels => pixels.reduce((a,b)=>a+b,0);
        channelSums = [active, noHighlight, dark].map(sum);
        key.intensity = 0;
        const unlit = await sample(1);
        effect.image.data[0] = 255;
        effect.needsUpdate = true;
        const painted = await sample(1);
        const shadedGain = sum(painted) - sum(unlit);
        key.position.set(0, 0, 2);
        key.intensity = 1;
        const litPaint = await sample(1);
        effect.image.data[0] = 0;
        effect.needsUpdate = true;
        const litBase = await sample(1);
        // Highlight compression brings the two gains closer together on screen.
        const ratio = shadedGain / (sum(litPaint) - sum(litBase));
        if (!(ratio > 0.4 && ratio < 0.8)) throw Error('Unexpected shaded hair gain: ' + ratio);
        key.intensity = 0;
        const gradient = new T.DataTexture(new Uint8Array([0,74,0,255, 255,74,0,255]), 2, 1);
        gradient.magFilter = gradient.minFilter = T.LinearFilter;
        gradient.needsUpdate = true;
        M.updateGameMaterialTextures(mesh, {diffuse, band_mask: gradient});
        renderer.render(scene, camera);
        const row = await renderer.readRenderTargetPixelsAsync(target, 0, 16, 32, 1);
        const levels = new Set(row.filter((_, i) => i % 4 === 1));
        gradient.dispose();
        if (levels.size < 8) throw Error('Magnified hair mask has stepped edges: ' + [...levels]);
      }
      if (surface.packed) {
        const off = new T.DataTexture(new Uint8Array([0, 0, 0, 255]), 1, 1);
        off.needsUpdate = true;
        // Only metals and region layers use the red channel as an activation mask.
        const inactive = [[null, coverageMap]];
        if (surface.packed.kind === 'metal' || surface.packed.layers) inactive.push([off, coverageMap]);
        if (surface.packed.layers) inactive.push([idMap, off]);
        for (const [mask, coverage] of inactive) {
          const before = await sample(0, mask, coverage);
          const after = await sample(slots.length, mask, coverage);
          if (!before.every((v,i)=>v===after[i])) throw Error('Inactive Unity preview changed pixels');
        }
        if (surface.packed.layers) {
          for (const code of [180, 130]) {
            const band = new T.DataTexture(new Uint8Array([code, 0, 0, 255]), 1, 1);
            band.needsUpdate = true;
            const before = await sample(0, band);
            const after = await sample(slots.length, band);
            if (before.every((v,i)=>v===after[i])) throw Error('Missing reflection band');
            band.dispose();
          }
        }
        off.dispose();
      }
      if (slots.includes('region')) {
        region.image.data[0] = 75;
        region.needsUpdate = true;
        const unmatched = await sample(slots.length);
        if (!plain.every((v,i)=>v===unmatched[i])) throw Error('Unclassified region changed');
      }
      idMap.dispose();
      coverageMap.dispose();
      region.dispose();
      pattern.dispose();
      M.disposeGameMaterial(material);
      for (const resource of [material, geometry, diffuse, effect, target, renderer]) resource.dispose();
      const same = a => a.every((v,i)=>v===plain[i]);
      return [same(partial), same(active), same(restored), ...(channelSums || [])];
    }""", dict(profile=profile.to_metadata(), surface=surface, slots=config["slots"]))
    assert not errors
    if result is None:
        pytest.skip("A core WebGPU adapter is unavailable")
    assert result[:3] == [True, False, True]
    if kind == "masked_band":
        assert result[3] > result[4] > result[5], result
    if kind == "palette":
        assert result[3] > result[4] > result[5] > result[6], result
