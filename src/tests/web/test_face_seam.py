"""Face-to-body contacts in indexed rest geometry."""

import pytest

from core.materials.profiles import material_profile_for


@pytest.mark.parametrize("scale,z_up", [(0.01, False), (100, True)])
def test_face_distance_follows_fold_across_uv_split(module_page, scale, z_up):
    result = module_page.evaluate("""async ([scale,zUp]) => {
      const T = await import('three/webgpu');
      const {updateFaceSeams} = await import('./js/mesh/face-seam.js');
      function mesh(kind, points, indices) {
        const g = new T.BufferGeometry();
        const rest = new Float32Array(points.flatMap(([x,y,z])=>zUp?[x,z,y]:[x,y,z]).map(v=>v*scale));
        g.setAttribute('position',new T.BufferAttribute(rest.slice(),3));
        g.setIndex(indices);
        const m = new T.Mesh(g);
        Object.assign(m.userData,{materialKind:kind, materialKindReliable:true, humanoidRestPositions:rest,
          materialEvidence:{portrait:{forward:zUp?'y':'z'}}});
        return m;
      }
      const row = (y,z) => [[0,y,z],[1,y,z]];
      const face = mesh('face',[...row(0,0),...row(.03,0),...row(.03,0),...row(.03,.04),...row(1,.04)],
        [0,1,2,1,3,2,4,5,6,5,7,6,6,7,8,7,9,8]);
      // No coincident body vertices. Both seam points lie near the long edge.
      const body = mesh('body',[[-1,-.002,0],[2,-.002,0],[0,-1,0]],[0,1,2]);
      const touch = mesh('body',[[0,0,0],[-1,0,0],[0,-1,0]],[0,1,2]);
      const attr = () => face.geometry.attributes.faceDistance;
      let refreshes = 0;
      const sync = other => updateFaceSeams([face,other],()=>refreshes++);
      sync(touch);
      const isolated = !!attr();
      body.userData.materialKindReliable = false;
      sync(body);
      const weak = !!attr();
      body.userData.materialKindOverride = 'body';
      face.geometry.attributes.position.array.fill(7);
      sync(body);
      const field = attr();
      sync(body);
      const cached = field === attr();
      face.userData.materialKindOverride = 'hair';
      sync(body);
      const cleared = !attr();
      face.userData.materialKindOverride = null;
      sync(body);
      sync(touch);
      return {cleared,isolated,weak,cached,refreshes,removed:!attr(),values:[...field.array]};
    }""", [scale, z_up])
    assert result.pop("values")[:8] == pytest.approx([0, 0, 0.2, 0.2, 0.2, 0.2, 7 / 15, 7 / 15])
    assert result == dict(isolated=False, weak=False, cached=True, cleared=True, refreshes=4, removed=True)


def test_face_seam_matches_ordinary_lighting_with_all_portrait_maps(module_page):
    samples = module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const M = await import('./js/mesh/material-profile.js');
      const renderer = new T.WebGPURenderer();
      await renderer.init();
      const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,.1,10);
      camera.position.z = 2;
      const key = new T.DirectionalLight(0xffffff,1);
      key.position.set(.2,0,1);
      M.setFaceKeyLight(key);
      scene.add(key,new T.AmbientLight(0xffffff,.8));
      const target = new T.RenderTarget(4,4);
      renderer.setRenderTarget(target);
      const geometry = new T.PlaneGeometry(2,2);
      const weight = new T.BufferAttribute(new Float32Array(4),1);
      geometry.setAttribute('faceDistance',weight);
      const mesh = new T.Mesh(geometry,M.createGameMaterial(profile,0xffffff,{
        faceSdf:true,portrait:{layer:'face',forward:'z',highlight:1,lip:1}
      }));
      scene.add(mesh);
      const tex = new T.DataTexture(new Uint8Array([150,130,90,255]),1,1);
      tex.needsUpdate = true;
      const sample = async (enabled,value) => {
        weight.array.fill(value);
        weight.needsUpdate = true;
        mesh.userData.materialKindOverride = enabled?'face':null;
        const map = enabled?tex:null;
        M.updateGameMaterialTextures(mesh,{diffuse:tex,portraitEnabled:enabled,face_sdf:map,
          occlusion:map,specular:map,transition:map,expression:map});
        renderer.render(scene,camera);
        return [...(await renderer.readRenderTargetPixelsAsync(target,0,0,4,4)).slice(0,3)];
      };
      const result = [await sample(false,0),await sample(true,0),await sample(true,1)];
      M.disposeGameMaterial(mesh.material); mesh.material.dispose(); tex.dispose();
      renderer.setRenderTarget(null); target.dispose(); geometry.dispose(); renderer.dispose();
      return result;
    }""", material_profile_for('genshin', 'gimi').to_metadata())
    ordinary, seam, center = samples
    assert ordinary == seam and min(ordinary) > 0 and center != seam, samples


def test_unclassified_neck_and_connected_face_sections(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const {updateFaceSeams} = await import('./js/mesh/face-seam.js');
      function strip(kind,ys,xs=[0,.1,.2,.3]) {
        const geometry = new T.BufferGeometry();
        const points = ys.flatMap(y=>xs.flatMap(x=>[x,y,0]));
        geometry.setAttribute('position',new T.Float32BufferAttribute(points,3));
        const indices = [];
        for(let i=0;i<ys.length-1;i++) for(let j=0;j<xs.length-1;j++) {
          const a=i*xs.length+j,b=a+xs.length;
          indices.push(a,b,a+1,b,b+1,a+1);
        }
        geometry.setIndex(indices);
        const mesh=new T.Mesh(geometry);
        Object.assign(mesh.userData,{materialKind:kind,materialKindReliable:kind!=='unknown'});
        return mesh;
      }
      const lower=strip('face',[0,.06]), upper=strip('face',[.06,.09,1]);
      const separate=strip('face',[2,3]);
      const neck=strip('unknown',[-1,-.002],[-.2,.5]);
      const sync=(...parts)=>updateFaceSeams([upper,lower,separate,...parts],()=>{});
      const field=m=>m.geometry.attributes.faceDistance;
      const rejected=[];
      for(const kind of ['eye','hair','special','accessory','face']){
        sync(strip(kind,[-1,-.002],[-.2,.5]));
        rejected.push(!field(lower));
      }
      // Too short, interior edge, wrong side, and a mesh not extending below.
      for(const candidate of [strip('unknown',[-1,0],[0,.2]),strip('unknown',[-1,0,.5],[-.2,.5]),
          strip('unknown',[-1,1],[-.2,.5]),strip('unknown',[-.02,0])]){
        sync(candidate);
        rejected.push(!field(lower));
      }
      sync(neck);
      const values=[field(lower).getX(0),field(lower).getX(4),field(upper).getX(0),field(upper).getX(4)];
      const independent=!field(separate);
      const original=field(lower);
      sync(neck);
      const cached=field(lower)===original;
      // A verified contact at the opposite edge takes precedence over inference.
      sync(neck,strip('body',[1,1.2]));
      const priority=[field(upper).getX(8),field(lower).getX(0)];
      neck.userData.materialKindOverride='hair';
      sync(neck);
      return {values,priority,cached,independent,rejected,removed:!field(lower)&&!field(upper),
        unchanged:neck.userData.materialKind==='unknown'};
    }""")
    assert result["values"] == pytest.approx([0, 0.4, 0.4, 0.6])
    assert result["priority"] == [0, 1]
    assert all(result["rejected"])
    assert result["cached"] and result["independent"] and result["removed"] and result["unchanged"]
