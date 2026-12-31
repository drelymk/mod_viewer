"""Pixel contracts for authored material controls and the shared coverage pass."""

import pytest

from core.materials.profiles import material_profile_for


@pytest.mark.parametrize("kind", [
    "uv_gradient", "vertex_gradient", "material_regions", "shadow_palette", "shadow_response", "surface_decal", "directional_specular",
    "depth_rim", "projected_hair_shadow", "material_outline",
])
def test_authored_pixels_restore(module_page, kind):
    errors = []
    module_page.on("console", lambda event: errors.append(event.text) if event.type == "error" else None)
    result = module_page.evaluate("""async ({profile,kind}) => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const O = await import('./js/scene/outline-renderer.js');
      const {createCharacterDepth} = await import('./js/scene/character-depth.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      if (!renderer.backend.isWebGPUBackend || renderer.backend.compatibilityMode) return null;
      renderer.setSize(64,64);
      const scene = new T.Scene();
      const camera = new T.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 3;
      const key = new T.DirectionalLight(0xffffff,1.8);
      key.position.set(0.4,0,1);
      if (kind==='shadow_palette') key.position.set(1,0,0.1);
      M.setFaceKeyLight(key);
      scene.add(key,new T.AmbientLight(0xffffff,0.25));
      const gradient = {uv:2,channel:'x',scale:1,invert:false,process:0,intensity:0.5,saturation:1,
                        tint:[1,0,0],strength:1};
      const configs = {
        uv_gradient: gradient,
        vertex_gradient: {...gradient,channel:'g'},
        shadow_palette:{tint:[1,0,0],strength:1,saturation:1},
        shadow_response:{alpha:false,slots:['body_mask'],threshold:0.3,width:0.1,offset:0,
                         padding:0.1,strength:1,channel:'g'},
        surface_decal:{uv:0,channel:'b',x:0,y:0,sx:1,sy:1,threshold:0.5,softness:0.01,tint:[1,0,0]},
        directional_specular:{uv:2,u:0.1,v:16,strength:0.3},
        depth_rim:{width:3,threshold:2,strength:0.6,tint:[1,1,1]},
        projected_hair_shadow:{role:'receiver',strength:1,offset:20,softness:1,tint:[0,0,0]},
        material_outline:{width:2,intensity:1,tint:[1,0,0]},
      };
      const surface = kind==='material_regions' ? {
        material_regions:{channel:'r',fabric_min:0.5,skin_min:0.9},
        shadow_palette:{...configs.shadow_palette,tint:[1,1,1],skin:[1,0,0]},
      } : {[kind]:configs[kind]};
      if(kind==='material_regions') key.position.set(1,0,0.1);
      const sphere = ['material_outline','depth_rim'].includes(kind);
      const geometry = sphere ? new T.SphereGeometry(0.7,48,32) : new T.PlaneGeometry(1.9,1.9);
      geometry.setAttribute('uv2',geometry.attributes.uv.clone());
      geometry.setAttribute('authoredColor',new T.Float32BufferAttribute(
        Array.from({length:geometry.attributes.position.count},()=>[1,0,1,1]).flat(),4));
      const mesh = new T.Mesh(geometry,M.createGameMaterial(profile,0xffffff,{surface}));
      scene.add(mesh);
      if(kind==='material_outline'){
        camera.fov=45;
        O.attachOutline(mesh);
        O.setOutlinesEnabled(true);
        O.updateOutlineProjectionScale(camera,new T.Vector3(),64);
      }
      const map = (...data) => {
        const t = new T.DataTexture(new Uint8Array(data),1,1);
        t.needsUpdate=true;
        return t;
      };
      const diffuse=map(90,110,120,255), mask=map(255,0,255,255);
      const caster = new T.SkinnedMesh(new T.PlaneGeometry(0.6,0.7),M.createGameMaterial(profile,0xffffff,{
        surface:{projected_hair_shadow:{role:'caster'},masked_band:{slots:['band_mask'],uv:0,
          offset_channel:'g',highlight_channel:'r',start:0.1,power:1,offset:0,cutoff:0,threshold:0.5,
          width:0.1,blend:0,bias:0,highlight_gain:0}}}));
      caster.position.z=0.2;
      const bone = new T.Bone();
      if (kind==='projected_hair_shadow') {
        caster.geometry.setAttribute('skinIndex',new T.Uint16BufferAttribute(new Uint16Array(16),4));
        caster.geometry.setAttribute('skinWeight',new T.Float32BufferAttribute([1,0,0,0,1,0,0,0,1,0,0,0,1,0,0,0],4));
        caster.add(bone);
        scene.add(caster);
        caster.bind(new T.Skeleton([bone]));
        caster.frustumCulled=false;
      }
      M.updateGameMaterialTextures(caster,{diffuse,band_mask:mask,appearanceEnabled:true});
      const field=createCharacterDepth(renderer,scene,camera);
      const target=new T.RenderTarget(64,64);
      renderer.setRenderTarget(target);
      async function sample(enabled,texture=mask) {
        M.updateGameMaterialTextures(mesh,{appearanceEnabled:enabled,diffuse,body_mask:texture,decal:texture,type_mask:texture});
        await new Promise(requestAnimationFrame);
        const pass=field.prepare(false);
        renderer.render(scene,camera);
        field.finish();
        const data=await renderer.readRenderTargetPixelsAsync(target,0,0,64,64);
        const left=data.reduce((s,x,i)=>s+(i%4===1 && i%256<128?x:0),0);
        return [0,1,2].map(c=>data.reduce((s,x,i)=>s+(i%4===c?x:0),0)).concat(pass,left);
      }
      renderer.render(scene,camera);
      const before=await sample(false), active=await sample(true), after=await sample(false);
      let other=null;
      if (kind==='shadow_response'||kind==='surface_decal') {
        mask.image.data.set([255,255,0,255]); mask.needsUpdate=true;
        other=await sample(true);
        const removed=await sample(true,null);
        if(removed.some((v,i)=>v!==before[i])) throw Error('Mask removal');
      }
      if (kind==='depth_rim'){
        M.setGameMaterialRimEnabled(mesh.material,false);
        if((await sample(true))[3]) throw Error('Disabled rim requested a pass');
        M.setGameMaterialRimEnabled(mesh.material,true);
        if(field.prepare(true)) throw Error('Debug view requested a pass');
        renderer.setSize(96,96);
        target.setSize(96,96);
        camera.zoom=1.1; camera.updateProjectionMatrix();
        const resized=await sample(true);
        const baseline=await sample(false);
        if(resized[0]<=baseline[0]) throw Error('Rim missing after resize');
      }
      if (kind==='material_regions') {
        const alternate=map(80,0,255,255);
        other=await sample(true,alternate);
        const restored=await sample(true);
        if(restored.some((v,i)=>v!==active[i])) throw Error('Lost region binding');
        alternate.dispose();
      }
      if(kind==='uv_gradient'){
        const original=mesh.material;
        const compare=async values=>{
          mesh.material=M.createGameMaterial(profile,0xffffff,{surface:{uv_gradient:{...gradient,...values}}});
          const pixels=await sample(true);
          M.disposeGameMaterial(mesh.material);
          mesh.material.dispose();
          mesh.material=original;
          return pixels;
        };
        const bright=await compare({intensity:1});
        const gray=await compare({saturation:0});
        if(bright[0]<=active[0] || gray[0]>=active[0] || gray[1]<=active[1]) throw Error('Gradient controls');
        const uv=geometry.attributes.uv2;
        uv.array.fill(1); uv.needsUpdate=true;
        other=await sample(true);
      }
      if (kind==='directional_specular') {
        const uv=geometry.attributes.uv2;
        for(let i=0;i<uv.count;i++) uv.setXY(i,uv.getY(i),uv.getX(i));
        uv.needsUpdate=true;
        other=await sample(true);
        uv.array.fill(0); uv.needsUpdate=true;
        const singular=await sample(true);
        if(singular.some((v,i)=>v!==before[i])) throw Error('Singular UV');
      }
      if (kind==='projected_hair_shadow') {
        caster.visible=false;
        other=await sample(true);
        const unshadowed=await sample(false);
        if(other.some((v,i)=>v!==unshadowed[i])) throw Error('Invisible caster');
        caster.visible=true;
        bone.position.x=3;
        const moved=await sample(true);
        if(!moved[3] || moved[1]!==unshadowed[1]) throw Error('Stale posed caster');
        bone.position.x=0;
        const reset=await sample(true);
        if(reset[1]!==active[1]) throw Error('Pose restoration');
        key.position.x=-0.4;
        const rotated=await sample(true);
        const reverse=await sample(false);
        if(!rotated[3] || reverse[4]-rotated[4]>=before[4]-active[4]) throw Error('Shadow direction');
        caster.skeleton.dispose();
      }
      O.detachOutline(mesh);
      field.dispose();
      for(const m of [mesh,caster]) {M.disposeGameMaterial(m.material);m.material.dispose();m.geometry.dispose();}
      for(const item of [diffuse,mask,target,renderer])item.dispose();
      return {before,active,after,other};
    }""", dict(kind=kind, profile=material_profile_for("wuwa", "wwmi", material_kind="body").to_metadata()))
    assert not errors
    if result is None:
        pytest.skip("WebGPU unavailable")
    before, active, other = (result[k] for k in ("before", "active", "other"))
    assert before == result["after"]
    assert active[3] == (kind in ("depth_rim", "projected_hair_shadow"))
    if kind in ("material_outline", "depth_rim", "directional_specular"):
        assert active[0] > before[0], result
    else:
        assert active[1] < before[1], result
    if kind in ("surface_decal", "material_regions", "uv_gradient"):
        assert other == before
    if kind == "shadow_response":
        assert other[1] > active[1]
    if kind == "directional_specular":
        assert other[0] < active[0]
    if kind == "projected_hair_shadow":
        assert not other[3]
