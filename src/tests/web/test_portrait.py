"""Profile-independent WebGPU portrait layer checks."""

from core.materials.profiles import material_profile_for


def test_portrait_layers_and_disabled_fallback(module_page):
    errors = []
    module_page.on("console", lambda event: errors.append(event.text) if event.type == "error" else None)
    samples = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const target = new T.RenderTarget(4,4);
      renderer.setRenderTarget(target);
      const scene = new T.Scene();
      scene.background = new T.Color(0.3,0.3,0.3);
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 2;
      const key = new T.DirectionalLight(0xffffff,1);
      scene.add(key,new T.AmbientLight(0xffffff,0.5));
      M.setFaceKeyLight(key);
      const geometry = new T.PlaneGeometry(2,2);
      const tex = bytes => {
        const t = new T.DataTexture(new Uint8Array(bytes),bytes.length/4,1);
        t.needsUpdate = true;
        return t;
      };
      const diffuse = tex([70,70,70,255]), glow = tex([100,0,0,255]);
      const sdf = tex([0,0,0,255,255,255,0,255]);
      const result = {};
      for (const layer of ['face','iris','pupil','ring','lash','cornea','skin']) {
        const face = layer === 'face';
        const material = M.createGameMaterial(profile,0xffffff,{
          faceSdf:face || layer==='iris', portrait:{layer,forward:'y',
            channels:face?'rg':'r',mirror:face?'right':'left'},
          blend:{translucent:!face && layer!=='pupil' && layer!=='skin',opacity:0.6}
        });
        const mesh = new T.Mesh(geometry,material);
        scene.add(mesh);
        const version = material.version;
        const sample = async (on,x) => {
          key.position.set(x,0,0);
          M.updateGameMaterialTextures(mesh,{diffuse,portraitEnabled:on,face_sdf:on?sdf:null,
            glint:on?glow:null,matcap:on?glow:null,glow:on?glow:null,specular:on?glow:null});
          await new Promise(requestAnimationFrame);
          renderer.render(scene,camera);
          const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,4,4);
          return [pixels[0],pixels[12]];
        };
        result[layer] = [await sample(false,1),await sample(true,1),await sample(true,-1),await sample(false,1)];
        if (material.version !== version) throw Error(layer + ' invalidated the material');
        scene.remove(mesh);
        M.disposeGameMaterial(material);
        material.dispose();
      }
      const material = M.createGameMaterial(profile,0xffffff);
      const mesh = new T.Mesh(geometry,material);
      scene.add(mesh);
      key.position.set(0,0,1);
      target.setSize(64,4);
      renderer.setRenderTarget(target);
      const generic = async (kind,reliable,override) => {
        Object.assign(mesh.userData,{materialKind:kind,materialKindReliable:reliable,materialKindOverride:override});
        M.updateGameMaterialTextures(mesh,{diffuse});
        await new Promise(requestAnimationFrame);
        renderer.render(scene,camera);
        const pixels = await renderer.readRenderTargetPixelsAsync(target,0,0,64,4);
        return [pixels[0],pixels[4*(64+32)]];
      };
      result.generic = [await generic('unknown',false),await generic('eye',false),
        await generic('eye',true),await generic('unknown',false,'eye'),await generic('face',true)];
      M.disposeGameMaterial(material);
      material.dispose();
      renderer.setRenderTarget(null);
      for (const resource of [target,geometry,diffuse,glow,sdf,renderer]) resource.dispose();
      return result;
    }""", material_profile_for("silver_palace", "svp").to_metadata())
    assert not errors
    plain, weak, eye, override, face = samples.pop("generic")
    assert plain == weak and eye == override and eye[0] > plain[0]
    assert face[0] == plain[0] and face[1] != plain[1]
    for layer, (before, left, right, restored) in samples.items():
        assert before == restored, layer
        if layer == "skin":
            assert left == right == before
            continue
        assert left != before, layer
        if layer in ("face", "iris"):
            assert left == right[::-1] and left[0] != left[1]
    assert (samples["face"][1][0] > samples["face"][1][1]) != (samples["iris"][1][0] > samples["iris"][1][1])
