"""Ordered control replay independent of GPU availability."""

import math
import struct

import pytest

from tests.support.dds_data import uncompressed_dds
from app.assets.material_evidence import classify
from core.geometry.loose_parts import find_loose_part_groups
from core.games.registry import parse_profile
from core.materials.profiles import compose_material, material_profile_for

from .support import prepare_compute_clock, set_geometry_blob
from tests.support.material_model import prepare_verified_model
from app.mods import loader
from core.geometry.transport import GeometryBlob
from core.materials.resolution import MaterialResolver, render_features


def test_fresh_verified_material_selection_lifecycle(module_page, tmp_path, monkeypatch):
    context, payload, geometry = prepare_verified_model(tmp_path, monkeypatch)
    label, entry = next(iter(payload["meshes"].items()))
    assert entry["material_kind"] == "face"
    set_geometry_blob(module_page, geometry)
    module_page.evaluate("""async ({entry,profiles}) => {
      const {buildMesh,setMeshTextureState} = await import('./js/mesh/mesh-factory.js');
      const {disposeSharedMaterials,releaseMeshMaterial} = await import('./js/mesh/material-sharing.js');
      const {normalStrength} = await import('./js/mesh/material-eligibility.js');
      const profile = profiles[entry.material_profile_id];
      const options = {deferTextureRequests:true, sourceProfile:profiles[entry.material_source_profile_id],
        baseProfile:profiles[entry.material_base_profile_id]};
      const a = buildMesh('a',entry,profile,options), b = buildMesh('b',entry,profile,options);
      const geometry = a.geometry, original = a.material;
      if (a.material !== b.material || a.userData.materialKind !== 'face') throw Error('initial sharing');
      const state = {diffuse:entry.tex_key,normal_map:entry.normal_map_key,light_map:entry.light_map_key};
      const select = (changes) => setMeshTextureState(a,{...state,...changes},{render:false});
      for (const changes of [{diffuse:'diffuse::other.dds'}, {light_map:'light_map::other.dds'},
                             {normal_map:'normal_map::other.dds'}]) {
        select(changes);
        if (a.userData.materialKind !== 'unknown' || a.userData.materialKindReliable ||
            a.userData.materialProfile.id !== entry.material_base_profile_id || a.geometry !== geometry ||
            a.material === b.material) throw Error('fallback '+JSON.stringify(changes));
        const expected = changes.normal_map ? 1 : 0.5;
        if (normalStrength(a) !== expected || a.userData.materialFeatures?.features?.includes('face_sdf') ||
            a.material.userData.gameMaterial.studioRoughness.value !== 0.82) throw Error('effective features');
        select({});
        if (a.userData.materialKind !== 'face' || !a.userData.materialKindReliable ||
            a.userData.materialKindReason !== entry.material_source_kind.reason || a.material !== original ||
            normalStrength(a) !== 0.5 || a.material.userData.gameMaterial.studioRoughness.value !== 0.62)
          throw Error('restore');
      }
      releaseMeshMaterial(a); releaseMeshMaterial(b); disposeSharedMaterials();
      a.geometry.dispose(); b.geometry.dispose();
    }""", {"entry": entry, "profiles": payload["metadata"]["material_profiles"]})
    context.metadata = {"textures": {entry["identity"]["key"]: {
        "tex_key": "other.dds", "label": "Other", "manual": True}}}
    reloaded = loader.load_mod(context=context, geometry=GeometryBlob(), texture_source=lambda *_: "/registered",
                               hydrate_saved_textures=True)
    assert not reloaded.get("error")
    refreshed = loader.load_mesh_semantics(context, {label})
    for current in (reloaded["meshes"][label], refreshed["meshes"][label]):
        assert current["material_kind"] == "unknown"
        assert current["material_source_kind"]["kind"] == "face"
        assert current["material_profile_id"] == entry["material_base_profile_id"]


def test_exact_kind_live_replacement_uses_registered_profiles(module_page, tmp_path, monkeypatch):
    # A synthetic body classification exercises the shipped exact-kind rule.
    _, payload, geometry = prepare_verified_model(tmp_path, monkeypatch)
    entry = dict(next(iter(payload["meshes"].values())))
    for field in ("material_source_kind", "material_source_profile_id", "material_base_profile_id"):
        entry.pop(field, None)
    entry["material_kind_evidence"] = {"kind": "body", "reliable": True, "reason": "Synthetic proof"}
    resolver = MaterialResolver()
    resolver.resolve(entry, {"id": "wuwa", "texture_api": "rabbitfx"})
    set_geometry_blob(module_page, geometry)
    module_page.evaluate("""async ({entry,profiles}) => {
      const {buildMesh,setMeshTextureState,activateMeshTextures} = await import('./js/mesh/mesh-factory.js');
      const {releaseMeshMaterial,disposeSharedMaterials} = await import('./js/mesh/material-sharing.js');
      const source = profiles[entry.material_source_profile_id], base = profiles[entry.material_base_profile_id];
      const mesh = buildMesh('draw',entry,source,{deferTextureRequests:true,materialPending:true,sourceProfile:source,baseProfile:base});
      const geometry = mesh.geometry, original = mesh.material;
      const state = {diffuse:entry.tex_key,normal_map:entry.normal_map_key,light_map:entry.light_map_key};
      setMeshTextureState(mesh,{...state,diffuse:'diffuse::other.dds'},{render:false});
      if (mesh.material !== original || mesh.userData.materialProfile !== source) throw Error('premature activation');
      activateMeshTextures(mesh,{render:false});
      if (mesh.userData.materialProfile !== base || mesh.userData.materialKind !== 'unknown' ||
          mesh.material === original || mesh.geometry !== geometry) throw Error('base transition');
      setMeshTextureState(mesh,state,{render:false});
      if (mesh.userData.materialProfile !== source || mesh.userData.materialKind !== 'body' ||
          mesh.geometry !== geometry) throw Error('source transition');
      releaseMeshMaterial(mesh); disposeSharedMaterials(); geometry.dispose();
    }""", {"entry": entry, "profiles": resolver.profiles})


def test_saved_binding_selection_restores_source_kind_and_profile(module_page):
    base, source = [material_profile_for("wuwa", "rabbitfx", kind).to_metadata()
                    for kind in ("unknown", "body")]
    module_page.evaluate("""async ([base,source]) => {
      const T = await import('three/webgpu');
      const {createGameMaterial} = await import('./js/mesh/material-profile.js');
      const {setMeshTextureState} = await import('./js/mesh/mesh-factory.js');
      const {releaseMeshMaterial,disposeSharedMaterials} = await import('./js/mesh/material-sharing.js');
      const geometry = new T.PlaneGeometry(1,1);
      const mesh = new T.Mesh(geometry,createGameMaterial(base,0xffffff));
      const proof = {features:['face_sdf'], bindings:{tex_key:'diffuse::original'}};
      Object.assign(mesh.userData,{sharesMaterial:true,textureRequestsDeferred:true,
        materialProfile:base,materialChoices:{
          verified:{materialKind:'body',materialKindReliable:true,materialKindReason:'verified',materialProfile:source},
          fallback:{materialKind:'unknown',materialKindReliable:false,materialKindReason:'changed',materialProfile:base}},
        materialKind:'unknown',materialEvidence:proof});
      const select = (diffuse,normal) => setMeshTextureState(mesh,
        {diffuse,normal_map:normal},{render:false});
      select('diffuse::other',null);
      if (mesh.userData.materialProfile!==base || mesh.userData.materialKind!=='unknown')
        throw Error('saved fallback');
      select('diffuse::original',null);
      if (mesh.userData.materialProfile!==source || mesh.userData.materialKind!=='body')
        throw Error('source restoration '+JSON.stringify([mesh.userData.materialProfile?.id,
          mesh.userData.materialKind,mesh.userData.texKey,mesh.userData.normalMapKey,
          mesh.userData.materialChoices.verified]));
      select('diffuse::other',null);
      if (mesh.userData.materialProfile!==base || mesh.userData.materialKind!=='unknown' ||
          mesh.geometry!==geometry) throw Error('changed binding');
      releaseMeshMaterial(mesh); disposeSharedMaterials(); geometry.dispose();
    }""", [base, source])


def test_native_techniques_follow_effective_profile_through_replacement(module_page):
    profiles = [material_profile_for("genshin", api).to_metadata() for api in ("gimi", "rabbitfx")]
    module_page.evaluate("""async ([gimi, rabbit]) => {
      const T = await import('three/webgpu');
      const {materialConstruction} = await import('./js/mesh/material-construction.js');
      const {normalStrength,releaseMeshMaterial,disposeSharedMaterials} =
        await import('./js/mesh/material-sharing.js');
      const {createGameMaterial} = await import('./js/mesh/material-profile.js');
      const {setMeshTextureState} = await import('./js/mesh/mesh-factory.js');
      const {replaceMeshMaterial} = await import('./js/mesh/mesh-material-state.js');
      const {techniqueDescriptors} = await import('./js/mesh/material-eligibility.js');
      const raw = {
        features:['face_sdf','layered_iris','normal_strength'],normal_strength:0.5,
        renderTextures:{diffuse:'diffuse::paint',normal_map:'normal_map::normal',
          face_sdf:'light_map::face',eye_mask:'light_map::mask',
          eye_matcap:'diffuse::base',iris_layer_1:'diffuse::layer'},
        bindings:{tex_key:'diffuse::paint',normal_map_key:'normal_map::normal'},
        iris:{size:1,intensity:1,layers:[{slot:'iris_layer_1',scale:0,intensity:1,additive:false}]}
      };
      const options = {hasUv:true};
      for (const embedded of [false,true]) {
        const evidence = structuredClone(raw);
        if (embedded) {
          delete evidence.renderTextures.eye_matcap;
          Object.assign(evidence.iris,{embedded:true,radius:0.4,feather:0.1});
        }
        for (const [profile,enabled] of [[gimi,true],[rabbit,false],[null,false]]) {
          const descriptors = techniqueDescriptors(evidence,profile);
          const graph = materialConstruction(profile,evidence,options);
          if (descriptors.faceSdf!==enabled || !!descriptors.iris!==enabled ||
              graph.faceSdf!==enabled || !!graph.iris!==enabled) throw Error('capability');
          if (enabled && !!graph.iris.embedded!==embedded) throw Error('iris mode');
        }
      }
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('uv',new T.Float32BufferAttribute([0,0,1,0,0,1],2));
      const mesh = new T.Mesh(geometry,createGameMaterial(gimi,0xffffff,
        materialConstruction(gimi,raw,options)));
      Object.assign(mesh.userData,{sharesMaterial:true,textureRequestsDeferred:true,
        materialProfile:gimi,materialEvidence:raw,materialKind:'face',normalMapKey:'normal_map::normal',
        resolvedNormalMapKey:'normal_map::normal',
        texKey:'diffuse::paint'});
      setMeshTextureState(mesh,{diffuse:'diffuse::paint',normal_map:'normal_map::normal'},{render:false});
      const graph = () => mesh.material.userData.gameMaterialSource;
      if (!graph().faceSdf || !graph().iris || normalStrength(mesh)!==0.5) throw Error('initial');
      for (const profile of [rabbit,gimi,rabbit]) {
        replaceMeshMaterial(mesh,profile,{},{render:false});
        const enabled = profile===gimi;
        if (graph().faceSdf!==enabled || !!graph().iris!==enabled ||
            normalStrength(mesh)!==0.5 || mesh.geometry!==geometry) throw Error('replacement '+JSON.stringify([
              graph().faceSdf,!!graph().iris,normalStrength(mesh),mesh.userData.normalMapKey]));
      }
      releaseMeshMaterial(mesh); disposeSharedMaterials(); geometry.dispose();
    }""", profiles)


@pytest.mark.parametrize("api", ["gimi", "rabbitfx"])
def test_native_normal_strength_projection_and_binding_lifecycle(module_page, api):
    profile = material_profile_for("genshin", api).to_metadata()
    module_page.evaluate("""async profile => {
      const {syncMaterialFeatures} = await import('./js/mesh/mesh-factory.js');
      const {normalStrength} = await import('./js/mesh/material-sharing.js');
      const mesh = {userData:{materialProfile:profile,texKey:'diffuse::paint',normalMapKey:'normal_map::one'}};
      const proof = scale => ({features:['normal_strength'],normal_strength:scale,
        renderTextures:{normal_map:'normal_map::one'},bindings:{tex_key:'diffuse::paint',normal_map_key:'normal_map::one'}});
      if (profile.texture_api==='rabbitfx' && profile.packed_model) throw Error('profile capability');
      for (const [scale, expected] of [[0,0],[1,1],[2,2],[-1,1],[3,1],[null,1],[NaN,1]]) {
        mesh.userData.materialEvidence = proof(scale);
        syncMaterialFeatures(mesh);
        if (normalStrength(mesh)!==expected) throw Error('strength '+scale);
      }
      mesh.userData.materialEvidence = proof(0.5);
      syncMaterialFeatures(mesh);
      if (normalStrength(mesh)!==0.5) throw Error('verified');
      mesh.userData.materialEvidence.bindings.light_map_key = 'light_map::original';
      mesh.userData.lightMapKey = 'light_map::alternate';
      syncMaterialFeatures(mesh);
      if (normalStrength(mesh)!==0.5) throw Error('independent light map');
      mesh.userData.lightMapKey = 'light_map::original';
      mesh.userData.normalMapKey='normal_map::two'; syncMaterialFeatures(mesh);
      if (normalStrength(mesh)!==1) throw Error('replacement');
      mesh.userData.normalMapKey='normal_map::one'; syncMaterialFeatures(mesh);
      if (normalStrength(mesh)!==0.5) throw Error('restore');
      mesh.userData.materialEvidence = {...proof(0.5),renderTextures:{}}; syncMaterialFeatures(mesh);
      if (normalStrength(mesh)!==1) throw Error('missing binding');
      mesh.userData.materialEvidence = null; syncMaterialFeatures(mesh);
      if (normalStrength(mesh)!==1) throw Error('missing proof');
    }""", profile)


def test_verified_normal_strengths_split_and_rejoin_materials(module_page):
    profile = material_profile_for("genshin", "rabbitfx").to_metadata()
    module_page.evaluate("""async profile => {
      const T = await import('three/webgpu');
      const {createGameMaterial} = await import('./js/mesh/material-profile.js');
      const {setMeshTextureState,refreshMeshTexture} = await import('./js/mesh/mesh-factory.js');
      const {disposeSharedMaterials,releaseMeshMaterial} = await import('./js/mesh/material-sharing.js');
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('uv',new T.Float32BufferAttribute([0,0,1,0,0,1],2));
      const normal = 'normal_map::one';
      const make = scale => {
        const mesh = new T.Mesh(geometry,createGameMaterial(profile,0xffffff,{hasUv:true}));
        Object.assign(mesh.userData,{sharesMaterial:true,materialProfile:profile,
          materialEvidence:{features:['normal_strength'],normal_strength:scale,
            renderTextures:{normal_map:normal},
            bindings:{normal_map_key:normal}}});
        setMeshTextureState(mesh,{normal_map:normal},{render:false});
        return mesh;
      };
      const [a,b,c] = [make(0),make(2),make(0)];
      const first = a.material, second = b.material;
      if (first===second || c.material!==first) throw Error('strength sharing');
      b.userData.materialEvidence.normal_strength=0;
      refreshMeshTexture(b,{render:false});
      if (b.material!==first) throw Error('strength rejoin');
      b.userData.materialEvidence.normal_strength=2;
      refreshMeshTexture(b,{render:false});
      if (b.material!==second) throw Error('strength split');
      for (const mesh of [a,b,c]) releaseMeshMaterial(mesh);
      disposeSharedMaterials(); geometry.dispose();
    }""", profile)


def test_failed_replacement_restores_shared_material_membership(module_page):
    profiles = [material_profile_for("genshin", api).to_metadata() for api in ("gimi", "rabbitfx")]
    module_page.evaluate("""async ([oldProfile,newProfile]) => {
      const T = await import('three/webgpu');
      const {createGameMaterial} = await import('./js/mesh/material-profile.js');
      const {setMeshTextureState,refreshMeshTexture} = await import('./js/mesh/mesh-factory.js');
      const {replaceMeshMaterial} = await import('./js/mesh/mesh-material-state.js');
      const sharing = await import('./js/mesh/material-sharing.js');
      const users = await import('./js/mesh/texture-users.js');
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('uv',new T.Float32BufferAttribute([0,0,1,0,0,1],2));
      const make = profile => {
        const mesh = new T.Mesh(geometry,createGameMaterial(profile,0xffffff,{hasUv:true}));
        Object.assign(mesh.userData,{sharesMaterial:true,materialProfile:profile,fallbackColor:0xffffff});
        setMeshTextureState(mesh,{}, {render:false});
        return mesh;
      };
      const [a,b,c] = [make(oldProfile),make(oldProfile),make(newProfile)];
      const original = a.material, other = c.material;
      if (b.material!==original || other===original) throw Error('setup');
      users.trackTextureUser(a,'diffuse::original.png');
      geometry.setDrawRange(1,2);
      Object.defineProperty(a.userData,'textureRequestsDeferred',{configurable:true,
        get(){throw Error('failure after claim');}});
      let failed = false;
      try { replaceMeshMaterial(a,newProfile,{},{render:false}); }
      catch (error) { failed = error.message==='failure after claim'; }
      delete a.userData.textureRequestsDeferred;
      if (!failed || a.material!==original || b.material!==original || c.material!==other)
        throw Error('replacement rollback');
      if (!users.textureUsers('diffuse::original.png').has(a) ||
          geometry.drawRange.start!==1 || geometry.drawRange.count!==2)
        throw Error('texture tracking rollback');
      refreshMeshTexture(a,{render:false});
      if (a.material!==b.material || sharing.getMaterialSharingStats().users!==3)
        throw Error('ownership rollback');
      for (const mesh of [a,b,c]) sharing.releaseMeshMaterial(mesh);
      users.detachTextureUser(a);
      sharing.disposeSharedMaterials(); geometry.dispose();
    }""", profiles)


def test_packed_atlas_live_binding_requires_both_proven_channels(module_page):
    module_page.evaluate("""async () => {
      const {syncMaterialFeatures} = await import('./js/mesh/material-evidence.js');
      const proof={surface:{packed:{kind:'region_caps'}},bindings:{
        tex_key:'diffuse::paint',light_map_key:'light_map::first',material_map_key:'material_map::second'}};
      const mesh={userData:{materialEvidence:proof,texKey:'diffuse::paint',
        lightMapKey:'light_map::first',materialMapKey:'material_map::second'}};
      syncMaterialFeatures(mesh);
      if (mesh.userData.materialFeatures!==proof) throw Error('verified atlas');
      mesh.userData.materialMapKey=null;
      syncMaterialFeatures(mesh);
      if (mesh.userData.materialFeatures) throw Error('missing atlas channel');
      mesh.userData.materialMapKey='material_map::unrelated';
      syncMaterialFeatures(mesh);
      if (mesh.userData.materialFeatures) throw Error('unverified atlas channel');
    }""")


def test_fallback_profiles_and_live_technique_eligibility(module_page):
    fallbacks = [material_profile_for(game, api).to_metadata()
                 for game, api in (("unknown", "unknown"), ("hsr", "srmi"))]
    module_page.evaluate("""async ([first, second]) => {
      const {stageMaterialProfiles,clearMaterialProfiles:clear} = await import('./js/mesh/material-profiles.js');
      const {techniqueDescriptors,techniqueBindings} = await import('./js/mesh/material-eligibility.js');
      clear();
      const register = table => {const stage = stageMaterialProfiles(table);stage.commit();return stage.profiles;};
      const a = register({none:first}).none, b = register({none:second}).none;
      if (a === b || b.game !== second.game || register({none:structuredClone(first)}).none !== a)
        throw Error('fallback identity');
      let rejected = false;
      try { register({none:{...second,normal_xy:['r','g']}}); } catch { rejected = true; }
      if (!rejected) throw Error('conflicting fallback');
      const proof = {features:['layered_iris'],iris:{layers:[{slot:'iris_layer_1'}]},
        renderTextures:{eye_mask:'light_map::mask',eye_matcap:'diffuse::base',iris_layer_1:'diffuse::layer'}};
      const profile = {eye_model:'layered_iris'};
      const mesh = {userData:{materialFeatures:proof,materialKind:'eye',materialProfile:profile}};
      if (!techniqueDescriptors(proof,profile).iris || !techniqueBindings(mesh).irisKeys) throw Error('valid iris');
      mesh.userData.materialKindOverride = 'face';
      if (techniqueBindings(mesh).irisKeys) throw Error('override');
      mesh.userData.materialKindOverride = null;
      delete proof.renderTextures.iris_layer_1;
      if (techniqueDescriptors(proof,profile).iris || techniqueBindings(mesh).irisKeys) throw Error('missing layer');
      mesh.userData.materialFeatures = null;
      if (techniqueBindings(mesh).faceKey) throw Error('stale face');
      clear();
    }""", fallbacks)


def test_profile_declared_technique_and_bindings_are_shared(module_page):
    switches = {"face_sdf": "FaceEnabled", "hair_map": "HairEnabled"}
    bindings = {"diffuse": "Paint", "face_sdf": "FaceField", "light_map": "HairField"}
    game = parse_profile({
        "schema": 1, "id": "sample", "label": "Sample", "order": 50, "formats": ["rabbitfx"],
        "detection": {"evidence": {"rabbitfx_settextures": 60}},
        "materials": [{"texture_apis": ["rabbitfx"], "fields": {
            "native_bindings": bindings, "native_parameters": switches, "face_model": "directional_sdf",
            "packed_model": "character_packed", "shadow_mask": "light_map.g"}}],
    })
    profile = compose_material(game.id, game.materials, "rabbitfx", "unknown")
    proofs = []
    for switch, field, key in (("FaceEnabled", "FaceField", "light_map::face"),
                               ("HairEnabled", "HairField", "light_map::hair")):
        textures = {field: key}
        _, features, _ = classify({switch: 1}, textures, textures, bindings=bindings, parameters=switches)
        proofs.append(render_features({"features": features, "textures": textures}, profile))
    module_page.evaluate("""async ([profile, faceProof, hairProof]) => {
      const {stageMaterialProfiles,clearMaterialProfiles} = await import('./js/mesh/material-profiles.js');
      const {faceSdfKey,packedFeatures} = await import('./js/mesh/material-sharing.js');
      const {createGameMaterial,disposeGameMaterial} = await import('./js/mesh/material-profile.js');
      const evidence = faceProof;
      const mesh = {userData:{materialProfile:profile,materialKind:'face',materialFeatures:evidence}};
      if (faceSdfKey(mesh)!=='light_map::face')
        throw Error('profile binding');
      mesh.userData.materialKind='hair';
      mesh.userData.materialFeatures=hairProof;
      if (!packedFeatures(mesh)?.hair) throw Error('profile technique');
      const material=createGameMaterial(profile,0xffffff);
      if (!material.userData.gameMaterial.packed) throw Error('missing shader');
      disposeGameMaterial(material); material.dispose();
      const register = table => {const stage = stageMaterialProfiles(table);stage.commit();return stage.profiles;};
      const first=register({[profile.id]:profile});
      const second=register({[profile.id]:structuredClone(profile)});
      if (first[profile.id]!==second[profile.id]) throw Error('profile not shared');
      let rejected=false;
      try { register({[profile.id]:{...profile,packed_model:null}}); }
      catch { rejected=true; }
      clearMaterialProfiles();
      if (!rejected) throw Error('profile conflict');
    }""", [profile.to_metadata(), *proofs])


@pytest.mark.parametrize("by_position", [False, True])
def test_import_partition_matches_separate_by_loose_parts(module_page, by_position):
    points = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (3, 0, 0), (4, 0, 0),
              (3, 1, 0), (0, 0, 0), (1, 1, 0), (0, 1, 0)]
    triangles = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 2, 1)]
    expected = find_loose_part_groups(triangles, points, by_position=by_position)
    assert expected == ([[0, 2, 3], [1]] if by_position else [[0, 3], [1], [2]])
    actual = module_page.evaluate('''async ({points,triangles,by_position}) => {
      const T = await import('three/webgpu');
      const {findLoosePartGroups} = await import('./js/mesh/loose-parts.js');
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('position', new T.Float32BufferAttribute(points.flat(),3));
      geometry.setIndex(triangles.flat());
      const groups = findLoosePartGroups(new T.Mesh(geometry), {byPosition:by_position, tolerance:0});
      geometry.dispose();
      return groups.map(group => group.triangles);
    }''', dict(points=points, triangles=triangles, by_position=by_position))
    assert actual == expected


@pytest.mark.parametrize('dxgi_format,bgra,alpha,format_id', [
    (28, False, True, 'rgba8_unorm'), (29, False, True, 'rgba8_srgb'),
    (87, True, True, 'bgra8_unorm'), (91, True, True, 'bgra8_srgb'),
    (88, True, False, 'bgrx8_unorm'), (93, True, False, 'bgrx8_srgb'),
    (None, False, True, 'rgba8'), (None, True, True, 'bgra8'),
    (None, False, False, 'rgbx8'), (None, True, False, 'bgrx8'),
])
def test_uncompressed_dds_pixels_mips_and_texture_lifecycle(
        module_page, dxgi_format, bgra, alpha, format_id):
    pixels = bytes([11, 47, 193, 7]) * 15 + bytes([31, 61, 101, 127]) * 2 + bytes([5, 9, 13, 23])
    data = uncompressed_dds(pixels, width=3, height=5, mip_count=3,
                            dxgi_format=dxgi_format, bgra=bgra, alpha=alpha)
    module_page.route('**/fixture.dds', lambda route: route.fulfill(
        content_type='image/vnd-ms.dds', body=data))
    result = module_page.evaluate('''async data => {
      const {parseDDS,loadDDSTexture,reloadDDSTexture} = await import('./js/textures/dds-loader.js');
      const T = await import('three');
      const padded = new Uint8Array(data.length + 7); padded.set(data, 3);
      const bytes = padded.subarray(3,3+data.length);
      const parsed = parseDDS(bytes);
      const unchanged = data.every((v,i)=>v===bytes[i]);
      const rejected = [];
      let end = data.length - 72;
      for(const mip of parsed.mipmaps) {
        end += mip.data.length;
        try {parseDDS(bytes.subarray(0,end-1)); rejected.push(false);} catch {rejected.push(true);}
      }
      let texture;
      await new Promise((resolve,reject)=>{
        texture = loadDDSTexture('/fixture.dds',resolve,reject);
        texture.colorSpace = T.NoColorSpace;
      });
      const held = () => texture.mipmaps.every(m => m.data?.length > 0) && !!texture.onUpdate;
      const loaded = held();
      // Three.js calls onUpdate once writeTexture has copied every level.
      texture.onUpdate(texture);
      const released = {held:held(), data:texture.mipmaps.map(m => m.data),
        sizes:texture.mipmaps.map(m => [m.width,m.height]), image:texture.image};
      // A later upload request refetches instead of uploading released levels.
      const version = texture.version;
      texture.needsUpdate = true;
      const deferred = texture.version === version;
      for (let i = 0; i < 100 && !held(); i++) await new Promise(r => setTimeout(r, 10));
      const restored = held() && texture.version > version;
      texture.onUpdate(texture);
      await reloadDDSTexture(texture,'/fixture.dds');
      const uploads = {loaded, released, deferred, restored, reloaded:held()};
      const state = {data:texture.isDataTexture,compressed:texture.isCompressedTexture,
        flipY:texture.flipY,repeat:texture.repeat.toArray(),offset:texture.offset.toArray(),
        colorSpace:texture.colorSpace,filter:texture.minFilter===T.LinearMipmapLinearFilter,
        generateMipmaps:texture.generateMipmaps,mipCount:texture.mipmaps.length};
      texture.dispose();
      return {format:parsed.formatId,compressed:parsed.compressed,requiresBC:parsed.requiresBC,
        mips:parsed.mipmaps.map(m=>[m.width,m.height,[...m.data]]),unchanged,rejected,state,uploads};
    }''', list(data))
    expected_mips = []
    for width, height, pixel in [(3, 5, [11, 47, 193, 7]), (1, 2, [31, 61, 101, 127]), (1, 1, [5, 9, 13, 23])]:
        if bgra:
            pixel[0], pixel[2] = pixel[2], pixel[0]
        if not alpha:
            pixel[3] = 255
        expected_mips.append([width, height, pixel * (width * height)])
    assert result == {
        'format': format_id, 'compressed': False, 'requiresBC': False,
        'mips': expected_mips, 'unchanged': True, 'rejected': [True] * 3,
        'state': {'data': True, 'compressed': False, 'flipY': False,
                  'repeat': [1, -1], 'offset': [0, 1], 'colorSpace': '',
                  'filter': True, 'generateMipmaps': False, 'mipCount': 3},
        # Uploaded levels free the fetched file but keep their sizes; a later
        # upload request or reload restores fresh bytes before uploading.
        'uploads': {'loaded': True, 'deferred': True, 'restored': True, 'reloaded': True, 'released': {
            'held': False, 'data': [None] * 3, 'sizes': [[3, 5], [1, 2], [1, 1]],
            'image': {'width': 3, 'height': 5}}},
    }


@pytest.mark.parametrize('offset,value', [
    (80, 0), (128, 27), (128, 30), (128, 90), (128, 92),
    (132, 4), (136, 4), (140, 2),
])
def test_uncompressed_dds_rejects_unsupported_resources(module_page, offset, value):
    data = uncompressed_dds(bytes(64), dxgi_format=29)
    assert module_page.evaluate('''({data,offset,value}) => import('./js/textures/dds-loader.js').then(({parseDDS})=>{
      const bytes = new Uint8Array(data);
      new DataView(bytes.buffer).setUint32(offset,value,true);
      try {parseDDS(bytes); return false;} catch {return true;}
    })''', dict(data=list(data), offset=offset, value=value))


@pytest.mark.parametrize('indexed,start,count,membership,expected', [
    (True, 3, 3, None, [1]),
    (False, 0, 3, None, [0]),
    (True, 3, 3, [2, 0], [0]),
    (True, 0, 0, None, []),
])
def test_uv_triangles_use_draw_range_and_authored_part_identity(
        module_page, indexed, start, count, membership, expected):
    result = module_page.evaluate('''async ({indexed,start,count,membership}) => {
      const T = await import('three/webgpu');
      const {forEachUVTriangle} = await import('./js/panels/uv-view.js');
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('position', new T.Float32BufferAttribute(new Float32Array(18),3));
      geometry.setAttribute('uv', new T.Float32BufferAttribute([0,0,1,0,0,1,0,0,1,0,0,1],2));
      if(indexed) geometry.setIndex([0,1,2,3,4,5]);
      geometry.setDrawRange(start,count);
      const mesh = new T.Mesh(geometry);
      if(membership) mesh.userData.loosePartTriangles = membership;
      const triangles = [];
      forEachUVTriangle(mesh, (uv,a,b,c,id) => triangles.push(id));
      return triangles;
    }''', dict(indexed=indexed, start=start, count=count, membership=membership))
    assert result == expected


def test_uv_stale_dds_preview_and_failed_preview_keep_outlines(module_page):
    module_page.route('**/js/textures/dds-preview.js', lambda route: route.fulfill(
        content_type='text/javascript', body='''
window.uvPending = [];
export function clearDDSPreviews() {}
export function getDDSPreview(url,isCurrent) {
  const canvas = document.createElement('canvas');
  return new Promise((resolve,reject) => window.uvPending.push({canvas,url,isCurrent,resolve,reject}));
}
'''))
    module_page.evaluate('''async () => {
      const T = await import('three/webgpu');
      const {addTexture} = await import('./js/mesh/mesh-factory.js');
      const {createUVView} = await import('./js/panels/uv-view.js');
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('position',new T.Float32BufferAttribute([0,0,0,1,0,0,0,1,0],3));
      geometry.setAttribute('uv',new T.Float32BufferAttribute([0,0,1,0,0,1],2));
      geometry.setIndex([0,1,2]);
      const mesh = new T.Mesh(geometry); mesh.userData.texKey = 'diffuse::texture-01.dds';
      addTexture(mesh.userData.texKey,'/texture-01.dds');
      const create = (expanded=true) => {
        const view = createUVView(mesh,{expanded,onExpanded:()=>{},getFaceSelection:()=>window.uvFace});
        document.body.append(view.section); void view.sync(); return view;
      };
      const collapsed = create(false);
      window.lazyUV = window.uvPending.length === 0;
      collapsed.dispose(); collapsed.section.remove();
      const old = create();
      window.oldCanvas = old.section.querySelector('.inspector-uv-outlines');
      old.dispose(); old.section.remove();
      window.uvCurrent = create();
      window.uvFace = {source:mesh,triangles:new Set([0])};
      window.uvCurrent.syncSelection(); void window.uvCurrent.sync();
      const next = new T.Mesh(geometry); next.userData.texKey = 'diffuse::texture-02.dds';
      addTexture(next.userData.texKey,'/texture-02.dds');
      window.uvCurrent.setMesh(next); void window.uvCurrent.sync();
      window.hasUVLines = () => {
        const canvas = document.querySelector('.inspector-uv-outlines');
        return canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height).data.some((v,i)=>i%4===3&&v>0);
      };
    }''')
    assert module_page.evaluate('uvPending.length') == 3
    assert module_page.evaluate('lazyUV')
    assert module_page.evaluate('!uvPending[0].isCurrent() && !uvPending[1].isCurrent() && uvPending[2].isCurrent() && oldCanvas.width === 1')
    module_page.evaluate('uvPending[0].resolve(); uvPending[1].resolve(); uvPending[2].reject(new Error("fixture failure"))')
    module_page.wait_for_function('document.querySelector("[role=status]").textContent.includes("unavailable")')
    assert module_page.evaluate('hasUVLines()')
    module_page.evaluate('uvCurrent.dispose()')
    assert module_page.evaluate('!uvPending[2].isCurrent() && document.querySelector("canvas").width === 1')


def test_uv_view_repeats_texture_across_authored_tiles(module_page):
    module_page.route('**/js/textures/dds-preview.js', lambda route: route.fulfill(
        content_type='text/javascript', body='''
export function clearDDSPreviews() {}
export async function getDDSPreview() {
  const canvas = document.createElement('canvas'); canvas.width = canvas.height = 8;
  const context = canvas.getContext('2d');
  context.fillStyle = 'rgb(240,40,20)'; context.fillRect(0,0,4,8);
  context.fillStyle = 'rgb(20,40,240)'; context.fillRect(4,0,4,8);
  return canvas;
}
'''))
    result = module_page.evaluate('''async () => {
      const T = await import('three/webgpu');
      const {addTexture} = await import('./js/mesh/mesh-factory.js');
      const {createUVView} = await import('./js/panels/uv-view.js');
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('position', new T.Float32BufferAttribute([0,0,0,1,0,0,0,1,0],3));
      const uv = new T.Float32BufferAttribute([8,8,9,8,8,9],2);
      geometry.setAttribute('uv',uv); geometry.setIndex([0,1,2]);
      const original = [...uv.array];
      const mesh = new T.Mesh(geometry); mesh.userData.texKey = 'diffuse::texture-01.dds';
      addTexture(mesh.userData.texKey,'/texture-01.dds');
      const view = createUVView(mesh,{expanded:true,getFaceSelection:()=>null});
      document.body.append(view.section); await view.sync();
      const canvas = view.section.querySelector('.inspector-uv-texture');
      const dpr = Math.min(devicePixelRatio || 1, 2);
      const width = (canvas.width - 16*dpr)/9, height = (canvas.height - 16*dpr)/9;
      const pixel = (u,v) => [...canvas.getContext('2d').getImageData(
        Math.round(8*dpr + u*width),Math.round(8*dpr + (9-v)*height),1,1).data];
      const colors = [pixel(.25,.5),pixel(8.25,8.5),pixel(8.75,8.5)];
      const unchanged = original.every((value,index)=>uv.array[index]===value);
      const warning = view.section.querySelector('.inspector-uv-warning').textContent;
      view.dispose(); return {colors,unchanged,warning};
    }''')
    assert result['colors'] == [[240, 40, 20, 255], [240, 40, 20, 255], [20, 40, 240, 255]]
    assert result['unchanged']
    assert 'outside' in result['warning']


def test_uv_view_retains_wireframe_and_visits_only_selected_faces(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three/webgpu');
      const {createUVView} = await import('./js/panels/uv-view.js');
      const geometry = new T.BufferGeometry();
      const count = 2000;
      geometry.setAttribute('position',new T.Float32BufferAttribute(new Float32Array(count*9),3));
      const values = new Float32Array(count*6);
      for(let i=0;i<values.length;i+=6) values.set([0,0,1,0,0,1],i);
      const uv = new T.Float32BufferAttribute(values,2);
      geometry.setAttribute('uv',uv);
      const original = uv.getX.bind(uv); let reads=0;
      uv.getX = vertex => {reads++;return original(vertex);};
      const mesh = new T.Mesh(geometry);
      let face = null;
      const view = createUVView(mesh,{expanded:true,getFaceSelection:()=>face});
      document.body.append(view.section); await view.sync();
      const built = reads > count;
      reads = 0; await view.sync();
      const stable = reads === 0;
      for(let i=0;i<50;i++) {
        face = {source:mesh,triangles:new Set([i])}; view.syncSelection();
      }
      const selectionReads = reads;
      view.section.open = false; await new Promise(r=>requestAnimationFrame(r));
      view.section.open = true; await view.sync();
      const retained = reads === selectionReads;
      geometry.setDrawRange(3,3); await view.sync();
      const invalidated = reads > selectionReads;
      view.dispose();
      return {built,stable,selectionReads,retained,invalidated};
    }''')
    assert result == {'built': True, 'stable': True, 'selectionReads': 300,
                      'retained': True, 'invalidated': True}


def test_environment_capture_cache_and_disposal_lifecycle(module_page):
    module_page.route('**/vendor/three.webgpu.js', lambda route: route.fulfill(
        content_type='text/javascript', body="""
export * from './three.webgpu.js?environment-contract';
import * as T from './three.webgpu.js?environment-contract';
const probe = window.environmentProbe = {captures:[], rooms:[], targets:[], generators:0, disposed:0};
function target(kind) {
  const value = new T.RenderTarget(1, 1);
  const record = {kind, disposed:0}; probe.targets.push(record);
  value.addEventListener('dispose', () => record.disposed++);
  return value;
}
export class PMREMGenerator {
  constructor() {probe.generators++;}
  fromScene(scene, sigma, near, far, {size}) {
    if(scene.backgroundNode) {
      probe.captures.push({node:scene.backgroundNode, size, cards:scene.children.filter(
        child => child.material?.emissiveIntensity > 0).length});
      scene.backgroundNode.addEventListener('dispose', () => probe.disposed++);
    } else {
      const main = scene.children.find(child => child.material?.emissive?.getHex() > 0);
      probe.rooms.push({id:scene.userData.iblPresetId, direction:main.position.clone().normalize().toArray(),
        cards:scene.children.filter(child => child.material?.emissiveIntensity > 0).length});
    }
    if(probe.fail && scene.backgroundNode) throw new Error('capture failed');
    return target('pmrem');
  }
  dispose() {probe.disposed++;}
}
export const RendererUtils = {
  saveRendererState: renderer => {
    if(probe.failState) throw new Error('renderer state failed');
    return {...renderer.state};
  },
  restoreRendererState: (renderer, state) => {renderer.state = state;},
};
"""))
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const {createEnvironmentController} = await import('./js/scene/environment.js');
      const scene = new T.Scene(); scene.background = new T.Color(0x123456);
      const original = scene.background;
      const ambientLight = new T.AmbientLight(0xffffff, 0.55);
      const hemisphereLight = new T.HemisphereLight(0xffffff, 0x30343f, 0.35);
      const lightTarget = new T.Object3D();
      const renderer = {getRenderTarget:()=>null, getActiveCubeFace:()=>0,
        getActiveMipmapLevel:()=>0, getMRT:()=>null, setMRT:value=>{renderer.state.mrt=value;},
        setRenderTarget:()=>{}, state:{mrt:'original'}};
      let notifications = 0;
      const create = () => createEnvironmentController({renderer, scene, ambientLight,
        hemisphereLight, lightTarget, onVisualChange:()=>notifications++});
      const controller = create();
      await controller.prepare();
      const cold = environmentProbe.generators;
      controller.setPreset('outdoor');
      // The shown preset changes only once the requested one is prepared, faded meanwhile.
      const waiting = controller.getPreset().id === 'default' && controller.getDebugState().requested === 'outdoor'
        && controller.getDebugState().mirror.shown && controller.getDebugState().loadingFade;
      await controller.prepare();
      const unfaded = !controller.getDebugState().loadingFade;
      const outdoor = scene.backgroundNode;
      const sun = controller.getDebugState().atmosphere.sunDirection;
      const direction = lightTarget.children[0].position.clone().normalize().toArray();
      const consistent = sun.every((v,i) => Math.abs(v-direction[i])<1e-10)
        && JSON.stringify(sun) === JSON.stringify(controller.getDominantLightDirection())
        && environmentProbe.captures[0].node.isNode && environmentProbe.captures[0].node !== outdoor;
      const ground = () => JSON.stringify(controller.getDebugState().ground);
      controller.setGround({y:-2, center:[1,3], size:4});
      const placed = ground() === JSON.stringify({height:-2, center:[1,3], scale:4})
        && controller.getDebugState().floorActive && scene.backgroundNode === outdoor;
      controller.setGround(null);
      const grounded = ground() === JSON.stringify({height:0, center:[0,0], scale:2});
      const derived = hemisphereLight.groundColor.getHex() === controller.getPreset().lightColors.ground
        && controller.getPreset().palette.floor === controller.getPreset().atmosphere.groundColor;
      controller.setPreset('indoor'); controller.setPreset('studio'); await controller.prepare();
      const skipped = !controller.getDebugState().resources.indoor.attempted;
      const rooms = {};
      let roomDisposals = 0;
      for(const id of ['studio','indoor']) {
        controller.setPreset(id); await controller.prepare();
        rooms[id] = {node:scene.backgroundNode, texture:controller.getDebugState().environmentTexture};
        scene.backgroundNode.addEventListener('dispose', () => roomDisposals++);
      }
      const roomLighting = environmentProbe.rooms.every(capture => {
        if(capture.id === 'default') return capture.cards >= 3 && scene.environmentIntensity > 0;
        controller.setPreset(capture.id);
        return capture.direction.every((v,i) => Math.abs(v-controller.getDominantLightDirection()[i])<1e-10);
      });
      controller.setPreset('sunset'); await controller.prepare();
      const sunset = scene.backgroundNode !== outdoor && controller.getDominantLightDirection()[1] < 0.2;
      let roomReuse = true;
      for(let i=0;i<5;i++) {
        controller.setPreset('default');
        for(const id of ['studio','indoor','outdoor']) {
          controller.setPreset(id); await controller.prepare();
          if(rooms[id]) roomReuse &&= scene.backgroundNode === rooms[id].node
            && controller.getDebugState().environmentTexture === rooms[id].texture;
        }
      }
      const reused = scene.backgroundNode === outdoor && controller.getDebugState().totalPmremGenerationCount === 5
        && environmentProbe.captures.every(capture => capture.cards > 0);
      controller.dispose(); controller.dispose();
      const restored = scene.background === original && !scene.backgroundNode && !scene.environmentNode
        && ambientLight.intensity === 0.55 && hemisphereLight.intensity === 0.35 && lightTarget.children.length === 0;
      const balanced = environmentProbe.targets.every(target => target.disposed === 1);
      const rejected = !controller.setPreset('outdoor');
      const pending = create(); pending.setPreset('outdoor');
      const preparation = pending.prepare(); pending.dispose(); await preparation;
      environmentProbe.fail = true;
      const failing = create(); failing.setPreset('outdoor'); await failing.prepare();
      const failure = failing.getDebugState();
      const failedCaptures = environmentProbe.captures.length;
      await failing.prepare();
      const passive = environmentProbe.captures.length === failedCaptures;
      environmentProbe.fail = false;
      failing.setPreset('outdoor'); failing.setPreset('outdoor'); await failing.prepare();
      const recovered = failing.getDebugState().environmentActive
        && environmentProbe.captures.length === failedCaptures + 1;
      failing.setPreset('outdoor'); await failing.prepare();
      const cachedRecovery = environmentProbe.captures.length === failedCaptures + 1;
      failing.dispose();
      const unhandled = [];
      window.addEventListener('unhandledrejection', event => unhandled.push(String(event.reason)));
      const unexpected = create(); await unexpected.prepare();
      environmentProbe.failState = true;
      unexpected.setPreset('outdoor');
      while(unexpected.getDebugState().preparationInFlight) await new Promise(r => setTimeout(r,0));
      await new Promise(r => setTimeout(r,0));
      const stateFailure = unexpected.getDebugState().resources.outdoor.error === 'renderer state failed';
      unexpected.dispose();
      return {cold, waiting, unfaded, consistent, placed, grounded, derived, smallReflections:environmentProbe.captures.every(c => c.size === 256), skipped, sunset, reused, restored,
        roomLighting, roomReuse, roomDisposals,
        balanced, rejected, captures:environmentProbe.captures.length, notifications,
        failure:!failure.environmentActive && !!failure.resources.outdoor.error,
        allDisposed:environmentProbe.targets.every(target => target.disposed === 1),
        generators:environmentProbe.generators, disposed:environmentProbe.disposed,
        rendererRestored:renderer.state.mrt === 'original', passive, recovered, cachedRecovery,
        stateFailure, unhandled};
    }""")
    assert result == {
        'cold': 1, 'waiting': True, 'unfaded': True, 'consistent': True, 'placed': True, 'grounded': True, 'derived': True,
        'smallReflections': True, 'skipped': True, 'sunset': True,
        'reused': True, 'restored': True, 'balanced': True, 'rejected': True,
        'captures': 4, 'notifications': 38, 'failure': True, 'allDisposed': True,
        'roomLighting': True, 'roomReuse': True, 'roomDisposals': 2,
        'generators': 3, 'disposed': 7, 'rendererRestored': True,
        'passive': True, 'recovered': True, 'cachedRecovery': True,
        'stateFailure': True, 'unhandled': [],
    }


def route_semantic_refresh_stubs(module_page):
    stubs = {
        'mesh/visibility.js': """
export const refreshAll = value => window.effects.push(['refresh', value]);
export const setStateRules = () => window.effects.push(['controls']);
export const updateMeshSemantics = () => {
  window.effects.push(['meshes']);
  return {success: !window.rejectMeshes, materialChangedMeshes: ['changed-01']};
};
""",
        'panels/mesh-panel.js': """
export const refreshAutomaticTextureBoundaries = () => {};
export const refreshMeshAssetDiagnostics = () => {};
""",
        'panels/menu-panel.js': 'export const buildMenuPanel = () => {};',
        'panels/toggle-panel.js': 'export const buildTogglePanel = () => {};',
        'panels/present-panel.js': """
export const buildPresentPanel = (value, context) => window.effects.push(['present', context]);
""",
        'panels/health-report.js': """
export const refreshHealthReport = () => window.effects.push(['health']);
export const setAssetResolution = () => {};
""",
        'i18n/index.js': 'export const t = key => key;',
        'ui/dialogs.js': "export const alertDialog = async () => {window.effects.push(['dialog']);};",
    }
    for path, source in stubs.items():
        module_page.route(f'**/js/{path}', lambda route, *, source=source: route.fulfill(
            content_type='text/javascript', body=source))


def test_semantic_refresh_endpoint_routing_and_completion_order(module_page):
    route_semantic_refresh_stubs(module_page)
    result = module_page.evaluate("""async () => {
      const refresh = await import('./js/app/semantic-refresh.js');
      const {viewerState} = await import('./js/app/state.js');
      viewerState.currentModPath = 'mod-01';
      window.effects = [];
      const requests = [];
      const api = {};
      for (const endpoint of ['get_present_state', 'get_control_state', 'get_mesh_semantics', 'get_semantic_state']) {
        api[endpoint] = async path => {requests.push([endpoint, path]); return {present: {}, controls: {}, meshes: {}};};
      }
      window.pywebview = {api};
      const handlers = {
        syncViewportControlPlacement: () => effects.push(['placement']),
        refreshPendingState: async (path, current) => {
          await Promise.resolve(); effects.push(['pending', path, current()]);
        },
      };
      const change = {selectedPosition: 2, applySelection: true};
      const snapshots = [];
      for (const [name, args] of [
        ['refreshPresentState', [change, handlers]], ['refreshControlSemantics', [handlers]],
        ['refreshMeshSemantics', [handlers]], ['refreshSemanticState', [handlers, change]],
      ]) {
        effects.length = 0;
        const success = await refresh[name](...args);
        snapshots.push({success, effects: structuredClone(effects), request: requests.at(-1)});
      }
      return snapshots;
    }""")
    for snapshot, endpoint, mesh_updates, control_updates in zip(
            result,
            ['get_present_state', 'get_control_state', 'get_mesh_semantics', 'get_semantic_state'],
            [0, 0, 1, 1], [0, 1, 0, 1]):
        assert snapshot['success'] is True
        assert snapshot['request'] == [endpoint, 'mod-01']
        effects = snapshot['effects']
        assert sum(item[0] == 'meshes' for item in effects) == mesh_updates
        assert sum(item[0] == 'controls' for item in effects) == control_updates
        assert effects[-2:] == [['pending', 'mod-01', True], ['health']]
        if mesh_updates:
            assert next(item[1] for item in effects if item[0] == 'refresh') == {
                'force': {'visibility': True, 'textures': True},
                'additionalMeshes': ['changed-01']}
        else:
            present = next(item[1] for item in effects if item[0] == 'present')
            assert present['modPath'] == 'mod-01'
    assert result[0]['effects'][0] == [
        'present', {'modPath': 'mod-01', 'onChange': None,
                    'selectedPosition': 2, 'applySelection': True}]


def test_read_only_kind_preview_failure_stale_and_auto(module_page):
    route_semantic_refresh_stubs(module_page)
    module_page.evaluate("""async () => {
      const {previewComponentMaterialKind:preview} = await import('./js/app/semantic-refresh.js');
      const {viewerState:s} = await import('./js/app/state.js');
      window.effects = [];
      s.currentModPath = 'sample';
      s.transientMaterialKinds = [];
      const requests = [];
      window.pywebview = {api:{get_mesh_semantics:(path,choices) =>
        new Promise((resolve,reject) => requests.push({path,choices,resolve,reject}))}};
      const choice = (component,kind) => ({source:'sample.ini',component,kind});
      const done = () => ({meshes:{}});
      const first = preview(choice('part-a','body'));
      requests.shift().resolve(done());
      if (!await first || s.transientMaterialKinds[0].kind!=='body') throw Error('preview');
      const failed = preview(choice('part-a','hair'));
      requests.shift().reject(Error('network'));
      if (await failed || s.transientMaterialKinds[0].kind!=='body') throw Error('network failure');
      window.rejectMeshes = true;
      const rejected = preview(choice('part-a','hair'));
      requests.shift().resolve(done());
      if (await rejected || s.transientMaterialKinds[0].kind!=='body') throw Error('apply failure');
      window.rejectMeshes = false;
      const stale = preview(choice('part-a','hair'));
      const latest = preview(choice('part-b','eye'));
      const older = requests.shift(), newer = requests.shift();
      if (!newer.choices.some(x=>x.component==='part-a' && x.kind==='hair')) throw Error('lost pending choice');
      newer.resolve(done());
      if (!await latest) throw Error('latest');
      older.resolve(done());
      if (await stale || !s.transientMaterialKinds.some(x=>x.kind==='hair') ||
          !s.transientMaterialKinds.some(x=>x.component==='part-b')) throw Error('stale');
      const auto = preview(choice('part-a','auto'));
      const autoRequest = requests.shift();
      if (autoRequest.choices.find(x=>x.component==='part-a').kind!=='auto') throw Error('auto request');
      autoRequest.resolve(done());
      if (!await auto) throw Error('auto');
      const switched = preview(choice('part-a','hair'));
      s.currentModPath = 'another';
      requests.shift().resolve(done());
      if (await switched || s.transientMaterialKinds.some(x=>x.kind==='hair')) throw Error('source switch');
    }""")


@pytest.mark.parametrize("older_first", [False, True])
@pytest.mark.parametrize("failure", [False, True])
def test_kind_previews_preserve_independent_choices_and_control_refresh(module_page, older_first, failure):
    route_semantic_refresh_stubs(module_page)
    module_page.evaluate("""async ({olderFirst, failure}) => {
      const {previewComponentMaterialKind:preview, refreshSemanticState:refresh} =
        await import('./js/app/semantic-refresh.js');
      const {viewerState:s} = await import('./js/app/state.js');
      s.currentModPath='sample'; s.transientMaterialKinds=[]; s.pendingMaterialKinds=null;
      window.effects=[];
      const requests=[];
      const request=(path,choices)=>new Promise((resolve,reject)=>requests.push({choices,resolve,reject}));
      window.pywebview={api:{get_mesh_semantics:request,get_semantic_state:request}};
      const choice=(component,kind)=>({source:'sample.ini',component,kind});
      const a=preview(choice('a','hair')), b=preview(choice('b','eye'));
      const first=requests.shift(), second=requests.shift();
      if (olderFirst) {first.resolve({meshes:{}}); await a;}
      if (failure) {
        second.reject(Error('network'));
        await new Promise(resolve=>setTimeout(resolve,0));
        const retry=requests.shift();
        if (!retry || retry.choices.length!==1 || retry.choices[0].component!=='a') throw Error('retry');
        retry.resolve({meshes:{}});
      } else second.resolve({meshes:{}});
      await b;
      if (!olderFirst) {first.resolve({meshes:{}}); await a;}
      if (!s.transientMaterialKinds.some(x=>x.component==='a') ||
          s.transientMaterialKinds.some(x=>x.component==='b')===failure) throw Error('choices');
      const pending=preview(choice('a','body'));
      const controls=refresh();
      const p=requests.shift(), c=requests.shift();
      if (!c.choices.some(x=>x.component==='a' && x.kind==='body')) throw Error('control choices');
      c.resolve({meshes:{},controls:{},state:{}});
      await controls;
      p.resolve({meshes:{}}); await pending;
      if (s.transientMaterialKinds.find(x=>x.component==='a').kind!=='body') throw Error('control race');
      const full=refresh(), previewDuringControls=preview(choice('b','body'));
      const fullOld=requests.shift(), fullNew=requests.shift();
      if (!fullNew.choices.some(x=>x.component==='b' && x.kind==='body')) throw Error('full retry');
      window.effects.length=0;
      fullNew.resolve({meshes:{},controls:{},state:{}}); await previewDuringControls;
      fullOld.resolve({meshes:{},controls:{},state:{}}); await full;
      if (!window.effects.some(x=>x[0]==='controls') ||
          s.transientMaterialKinds.find(x=>x.component==='b').kind!=='body') throw Error('lost controls');
      const old=preview(choice('a','hair')), last=preview(choice('a','face'));
      const r1=requests.shift(), r2=requests.shift();
      r2.resolve({meshes:{}}); await last; r1.resolve({meshes:{}}); await old;
      if (s.transientMaterialKinds.find(x=>x.component==='a').kind!=='face') throw Error('last wins');
    }""", {"olderFirst": older_first, "failure": failure})


def test_payload_meshes_consume_identity_for_mod_and_asset_choices(module_page):
    stubs = {
        'mesh-factory.js': """
            export const buildMesh = () => {window.built++; return {userData: {}};};
            export const detachTextureUser = mesh => {window.detached = mesh.userData.semanticKey;};
        """,
        'mesh-state.js': """
            export const addMesh = () => {if (window.failAdd) throw Error("registration failed");};
            export const refreshFaceSeams = () => {};
            export const removeMeshes = () => {};
        """,
        'color-adjustment.js': 'export const normalizeColorAdjustment = value => value || null;',
        'mesh-color-session.js': 'export const syncMeshColorAdjustment = () => {};',
        'animation-runtime.js': 'export const registerAnimatedMesh = () => {};',
    }
    for path, source in stubs.items():
        module_page.route(f'**/js/mesh/{path}', lambda route, *, source=source: route.fulfill(
            content_type='text/javascript', body=source))
    result = module_page.evaluate("""async () => {
      const {buildPayloadMeshes} = await import('./js/mesh/mesh-model-builder.js');
      window.built = 0;
      const entries = {
        'mesh-01': {component: 'Component01', drawindexed: [3,0,0], identity: {key: 'identity-01'}},
        'asset-01': {component: 'Component01', drawindexed: [3,0,0], identity: {key: 'identity-02'}, asset_fill: true},
      };
      const meshes = buildPayloadMeshes(entries, 'mod-01', {
        'identity-01': 'Name01', 'identity-02': 'Name02', 'Component01::3,0,0': 'LegacyName',
      }, {}, {colorAdjustments: {'identity-01': {hue: 30}}});
      const choices = [...meshes].map(([key, mesh]) => ({key, metadataKey: mesh.userData.metadataKey,
        name: mesh.userData.displayName, adjustment: mesh.userData.colorAdjustment,
        identityShared: mesh.userData.identity === entries[key].identity}));
      let rejected = false;
      try {buildPayloadMeshes({'invalid-01': {component: 'Component01', drawindexed: [3,0,0]}});}
      catch {rejected = true;}
      window.failAdd = true;
      try {buildPayloadMeshes(entries);}
      catch (error) {if (error.message !== 'registration failed') throw error;}
      const {stageMaterialProfiles,clearMaterialProfiles} =
        await import('./js/mesh/material-profiles.js');
      clearMaterialProfiles();
      window.failAdd = false;
      const stage = stageMaterialProfiles({'sample':{id:'sample',value:1}});
      buildPayloadMeshes(entries,null,{}, {}, {profileStage:stage});
      // A later insertion failure leaves the stage uncommitted.
      stageMaterialProfiles({'sample':{id:'sample',value:2}}).commit();
      let conflict = false;
      try {stage.commit();} catch {conflict = true;}
      if (!conflict) throw Error('stale profile stage committed');
      clearMaterialProfiles();
      return {choices, rejected, built, detached: window.detached};
    }""")
    assert result == {
        'choices': [
            {'key': 'mesh-01', 'metadataKey': 'identity-01', 'name': 'Name01',
             'adjustment': {'hue': 30}, 'identityShared': True},
            {'key': 'asset-01', 'metadataKey': 'identity-02', 'name': 'Name02',
             'adjustment': None, 'identityShared': True},
        ], 'rejected': True, 'built': 5, 'detached': 'mesh-01'}


def test_face_frame_tracks_palette_and_resets_without_reading_geometry(module_page):
    module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const {updateFaceFrame,headLightDirection} = await import('./js/mesh/face-frame.js');
      const {faceSdfKey} = await import('./js/mesh/material-sharing.js');
      const {createGameMaterial,disposeGameMaterial} = await import('./js/mesh/material-profile.js');
      const {attachBlendLayers,detachBlendLayers} = await import('./js/mesh/blend-layers.js');
      const mesh = new T.Object3D();
      const material = createGameMaterial(null,0xffffff,{blend:{effectsMask:true}});
      mesh.material = material;
      attachBlendLayers(mesh);
      const layer = mesh.userData.blendLayers.layer;
      const proof = {features:['face_sdf'],renderTextures:{face_sdf:'light_map::01.dds'}};
      Object.assign(mesh.userData,{materialProfile:{packed_model:"character_packed",face_model:"directional_sdf",eye_model:"layered_iris"},materialKind:'face' ,materialEvidence:proof,materialFeatures:proof});
      const key = new T.Vector3(0,0,1);
      function check(x,z) {
        for (const object of [mesh, layer]) {
          if (headLightDirection(object,key).distanceTo(new T.Vector3(x,0,z)) > 1e-5) throw Error('head direction');
        }
      }
      check(0,1);
      const state = {baselinePositions:new Float32Array([-1,0,0,1,0,0,0,-1,0,0,1,0]),
        indices:new Uint32Array(4), weights:new Float32Array(4).fill(1), influenceCount:1};
      updateFaceFrame(mesh,state,new Map([[0,new T.Matrix4().makeRotationY(Math.PI/2)]]));
      check(-1,0);
      mesh.rotation.y=-Math.PI/2; mesh.updateMatrixWorld();
      check(0,1);
      updateFaceFrame(mesh);
      check(1,0);
      if (faceSdfKey(mesh)!==proof.renderTextures.face_sdf) throw Error('missing key');
      mesh.userData.materialKindOverride='hair';
      if (faceSdfKey(mesh)) throw Error('incompatible override');
      mesh.userData.materialKindOverride=null;
      mesh.userData.materialFeatures=null;
      if (faceSdfKey(mesh)) throw Error('stale proof');
      const {irisKeys} = await import('./js/mesh/iris.js');
      const textures = {eye_mask:'light_map::02.dds',eye_matcap:'diffuse::03.dds',
        iris_layer_1:'diffuse::04.dds',iris_layer_2:'diffuse::05.dds'};
      const iris = {layers:[{slot:'iris_layer_2'}]};
      const eye = {renderTextures:textures,features:['layered_iris'],iris};
      Object.assign(mesh.userData,{materialKind:'eye',materialFeatures:eye,materialEvidence:eye});
      updateFaceFrame(mesh,state,new Map([[0,new T.Matrix4().makeRotationY(Math.PI/2)]]));
      check(0,1);
      if (Object.keys(irisKeys(mesh)).length!==3 || irisKeys(mesh).iris_layer_1)
        throw Error('unused layer');
      mesh.userData.materialKindOverride='face';
      if (irisKeys(mesh)) throw Error('incompatible eye override');
      mesh.userData.materialKindOverride=null;
      textures.eye_mask='diffuse::02.dds';
      if (irisKeys(mesh)) throw Error('nonlinear mask');
      textures.eye_mask='light_map::02.dds';
      detachBlendLayers(mesh);
      disposeGameMaterial(material); material.dispose();
      const {packedFeatures} = await import('./js/mesh/material-sharing.js');
      eye.features.push('normal_b_id');
      textures.normal_map='normal_map::07.dds';
      mesh.userData.materialKindOverride='eye';
      if (!packedFeatures(mesh)?.normalKey) throw Error('matching eye override lost material ID');
      mesh.userData.materialKindOverride=null;
      const packed = {features:['hair_map','normal_b_id','light_map_ao'],
        renderTextures:{light_map:'light_map::06.dds',normal_map:'normal_map::07.dds'}};
      mesh.userData.materialFeatures={...packed,features:['light_map_ao']};
      if (packedFeatures(mesh)) throw Error('color AO requested an auxiliary map');
      Object.assign(mesh.userData,{materialKind:'hair',materialFeatures:packed});
      if (!packedFeatures(mesh)?.hair) throw Error('missing hair lighting');
      mesh.userData.materialKindOverride='face';
      if (packedFeatures(mesh)) throw Error('conflicting override');
      mesh.userData.materialKindOverride=null;
      delete packed.renderTextures.light_map;
      const remaining = packedFeatures(mesh);
      if (remaining.hair || !remaining.normalKey) throw Error('dependent ID');
      mesh.userData.materialProfile={packed_model:null};
      if (packedFeatures(mesh)) throw Error('unsupported packed model');
    }""")


def test_equal_mesh_inputs_share_one_material_and_split_or_rejoin_on_change(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const {createGameMaterial, getGameMaterialTexture, updateGameMaterialTextures} =
        await import('./js/mesh/material-profile.js');
      const sharing = await import('./js/mesh/material-sharing.js');
      const {refreshMeshTexture, setMeshTextureState} = await import('./js/mesh/mesh-factory.js');
      const {setMeshColorAdjustment} = await import('./js/mesh/mesh-color-session.js');
      const {replaceMeshMaterial} = await import('./js/mesh/mesh-material-state.js');
      const disposed = new Set(), seen = new Set();
      const track = material => {
        if (!seen.has(material)) { seen.add(material); material.addEventListener('dispose', () => disposed.add(material)); }
        return material;
      };
      const profile = {id: 'profile-01'};
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('position', new T.Float32BufferAttribute([0, 0, 0, 1, 0, 0, 0, 1, 0], 3));
      geometry.setAttribute('uv', new T.Float32BufferAttribute([0, 0, 1, 0, 0, 1], 2));
      const base = {diffuse: 'diffuse::Textures/Part01.dds', light_map: 'light_map::Textures/Part01_Light.dds'};
      const alternate = {...base, diffuse: 'diffuse::Textures/Part01_Alt.dds'};
      const make = () => {
        const mesh = new T.Mesh(geometry, track(createGameMaterial(profile, 0xcccccc, {hasUv: true})));
        Object.assign(mesh.userData, {sharesMaterial: true, materialProfile: profile, fallbackColor: 0xcccccc});
        setMeshTextureState(mesh, base, {render: false});
        return mesh;
      };
      const [a, b, c] = [make(), make(), make()];
      const evidence = {features:['hair_map'], bindings:{tex_key:base.diffuse,light_map_key:base.light_map}};
      a.userData.materialEvidence = evidence;
      refreshMeshTexture(a,{render:false});
      if (a.userData.materialFeatures !== evidence || b.userData.materialFeatures) throw Error('shared evidence');
      const shared = track(a.material);
      const built = {oneMaterial: b.material === shared && c.material === shared, duplicatesDisposed: disposed.size};
      setMeshTextureState(a, alternate, {render: false});
      if (a.userData.materialFeatures) throw Error('stale material features');
      const variant = track(a.material);
      setMeshTextureState(b, alternate, {render: false});
      const variantGroup = {split: variant !== shared && c.material === shared, joined: b.material === variant};
      setMeshTextureState(a, base, {render: false});
      setMeshTextureState(b, base, {render: false});
      if (a.userData.materialFeatures !== evidence) throw Error('missing restored features');
      const rejoined = a.material === shared && b.material === shared && !disposed.has(variant);
      b.userData.materialKind = 'hair';
      refreshMeshTexture(b, {render:false});
      if (b.material !== shared) throw Error('weak kind changed reflections');
      b.userData.materialKindReliable = true;
      refreshMeshTexture(b, {render:false});
      if (b.material === shared) throw Error('hair changed shared reflections');
      b.userData.materialKindReliable = false;
      refreshMeshTexture(b, {render:false});
      if (b.material !== shared) throw Error('reflection group did not rejoin');
      setMeshColorAdjustment(c, {brightness: 0.5}, {render: false});
      const adjusted = track(c.material);
      const brightness = material => material.userData.gameMaterial.colorBrightnessNode.value;
      const color = {own: adjusted !== shared, values: [brightness(shared), brightness(adjusted)]};
      const texture = new T.Texture();
      updateGameMaterialTextures(a, {diffuse: texture});
      b.visible = false;
      const hidden = {skipped: refreshMeshTexture(b, {render: false}) === false,
        kept: getGameMaterialTexture(shared, 'diffuse') === texture};
      const materials = sharing.getMaterialSharingStats().materials;
      replaceMeshMaterial(c, profile, {}, {render: false});
      const replaced = {sameGroup: c.material === adjusted, groupKept: !disposed.has(adjusted),
        noNewMaterial: sharing.getMaterialSharingStats().materials === materials};
      sharing.releaseMeshMaterial(a);
      sharing.releaseMeshMaterial(b);
      const released = !disposed.has(shared);
      sharing.disposeSharedMaterials();
      return {built, variantGroup, rejoined, color, hidden, replaced, released,
        finallyDisposed: [shared, variant, adjusted].every(material => disposed.has(material)),
        stats: sharing.getMaterialSharingStats()};
    }""")
    assert result == {
        'built': {'oneMaterial': True, 'duplicatesDisposed': 2},
        'variantGroup': {'split': True, 'joined': True},
        'rejoined': True,
        'color': {'own': True, 'values': [1, 0.5]},
        'hidden': {'skipped': True, 'kept': True},
        # The replacement built for an equal group is dropped in favour of that group.
        'replaced': {'sameGroup': True, 'groupKept': True, 'noNewMaterial': True},
        'released': True,
        'finallyDisposed': True,
        'stats': {'groups': 0, 'materials': 0, 'users': 0},
    }


def test_mirror_hold_counts_releases_once_per_hold(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const {createEnvironmentController} = await import('./js/scene/environment.js');
      const renderer = {getRenderTarget: () => null, getMRT: () => null, setMRT: () => {}, setRenderTarget: () => {}};
      const controller = createEnvironmentController({renderer, scene: new T.Scene(),
        ambientLight: new T.AmbientLight(), hemisphereLight: new T.HemisphereLight(), lightTarget: new T.Object3D()});
      const held = () => controller.getDebugState().mirror.held;
      const first = controller.holdReflection(), second = controller.holdReflection();
      const states = [held()];
      first(); first();
      states.push(held());
      second();
      states.push(held());
      controller.dispose();
      return states;
    }""")
    assert result == [True, True, False]


def test_model_skinning_prefetch_is_taken_once_for_its_path(module_page):
    module_page.route('**/js/ui/settings.js', lambda route: route.fulfill(
        content_type='text/javascript',
        body='export const getAutoLoadSections = async () => window.autoSections;'))
    result = module_page.evaluate("""async () => {
      const calls = [];
      const api = {get_model_skinning_preview: async path => {
        calls.push(path);
        if (window.failNext) { window.failNext = false; throw new Error('preview failed'); }
        return {path, call: calls.length};
      }};
      window.pywebview = {api};
      const prefetch = await import('./js/app/model-skinning-prefetch.js');
      window.autoSections = {animation: true, rig: false};
      prefetch.prefetchModelSkinning('mod-01');
      const taken = await prefetch.takeModelSkinningPreview(api, 'mod-01');
      const again = await prefetch.takeModelSkinningPreview(api, 'mod-01');
      prefetch.prefetchModelSkinning('mod-01');
      const otherPath = await prefetch.takeModelSkinningPreview(api, 'mod-02');
      prefetch.clearModelSkinningPrefetch();
      const cleared = await prefetch.takeModelSkinningPreview(api, 'mod-01');
      window.autoSections = {animation: false};
      prefetch.prefetchModelSkinning('mod-01');
      const skipped = await prefetch.takeModelSkinningPreview(api, 'mod-01');
      window.autoSections = {animation: true};
      window.failNext = true;
      prefetch.prefetchModelSkinning('mod-01');
      const recovered = await prefetch.takeModelSkinningPreview(api, 'mod-01');
      return {taken, again, otherPath, cleared, skipped, recovered, calls};
    }""")
    assert result == {
        'taken': {'path': 'mod-01', 'call': 1},
        'again': {'path': 'mod-01', 'call': 2},
        # mod-02 asks itself; the unclaimed mod-01 prefetch (call 4) is dropped.
        'otherPath': {'path': 'mod-02', 'call': 3},
        'cleared': {'path': 'mod-01', 'call': 5},
        'skipped': {'path': 'mod-01', 'call': 6},
        'recovered': {'path': 'mod-01', 'call': 8},
        'calls': ['mod-01', 'mod-01', 'mod-02'] + ['mod-01'] * 5,
    }


def test_condition_table_expands_shared_variant_conditions_at_the_bridge_boundary(module_page):
    result = module_page.evaluate("""async () => {
      const {expandConditionTable} = await import('./js/app/condition-table.js');
      const table = [[{var: 'toggle_a', value: '1', negate: false}]];
      const payload = {
        condition_table: table,
        meshes: {
          'mesh-01': {texture_variants: [{conditions: 0, file: 'a.dds'}]},
          'mesh-02': {light_map_variants: [{conditions: 0, file: 'b.dds'}]},
        },
      };
      const expanded = expandConditionTable(payload);
      const slots = [[{slot: 2, resource: 'ResourceColor'}]];
      const evidence = expandConditionTable({slot_evidence_table: slots, meshes: {
        a: {asset_slot_evidence: 0}, b: {asset_slot_evidence: 0},
      }});
      const first = expanded.meshes['mesh-01'].texture_variants[0].conditions;
      const second = expanded.meshes['mesh-02'].light_map_variants[0].conditions;
      const plain = {meshes: {}};
      let rejected = false;
      try {expandConditionTable({condition_table: table, meshes: {'mesh-03': {
        texture_variants: [{conditions: 5}]}}});}
      catch {rejected = true;}
      return {
        deepEqual: JSON.stringify(first) === JSON.stringify(table[0]),
        shared: first === second && first === table[0],
        tableRemoved: !('condition_table' in expanded) && !('slot_evidence_table' in evidence),
        evidenceShared: Object.values(evidence.meshes).every(m => m.asset_slot_evidence === slots[0]),
        plainUnchanged: expandConditionTable(plain) === plain,
        rejected,
      };
    }""")
    assert result == {
        'deepEqual': True, 'shared': True, 'tableRemoved': True, 'evidenceShared': True,
        'plainUnchanged': True, 'rejected': True,
    }


def test_menu_paired_actions_preserve_independent_states_through_rebuilds(module_page):
    module_page.route('**/js/mesh/visibility.js', lambda route: route.fulfill(
        content_type='text/javascript', body="""
export {getControlValue as getToggleValue, setControlValue as setToggleValue}
  from '../editing/control-state.js';
export {syncViews as refreshAll} from '../scene/view-sync.js';
"""))
    result = module_page.evaluate("""async () => {
      document.body.innerHTML = '<div id="menu-panel"><div id="menu-list"></div></div>';
      const {buildMenuPanel} = await import('./js/panels/menu-panel.js');
      const {getControlValue} = await import('./js/editing/control-state.js');
      const menu = {pair: {name:'Mode',var:'Mode',values:['0','1'],default:'0',slot:0,
        cycles:[{var:'Mode',values:['0','1'],default:'0'},
                {var:'Accent',values:['0','1'],default:'1'}]},
        palette:{name:'Palette',var:'Palette',values:['0','2','1'],default:'0',slot:1}};
      const states = [];
      const capture = () => states.push({mode:getControlValue('Mode'),accent:getControlValue('Accent'),
        palette:getControlValue('Palette'),labels:[...document.querySelectorAll('.menu-value')].map(e=>e.textContent)});
      buildMenuPanel(menu); capture();
      document.querySelector('.menu-item button').click(); capture();
      buildMenuPanel(menu); capture();
      document.querySelector('.menu-item button').click();
      for(let i=0;i<3;i++) {document.querySelectorAll('.menu-item button')[1].click();capture();}
      return states;
    }""")
    assert result == [
        {'mode': '0', 'accent': '1', 'palette': '0', 'labels': ['0, 1', '0']},
        {'mode': '1', 'accent': '0', 'palette': '0', 'labels': ['1, 0', '0']},
        {'mode': '1', 'accent': '0', 'palette': '0', 'labels': ['1, 0', '0']},
        {'mode': '0', 'accent': '1', 'palette': '2', 'labels': ['0, 1', '2']},
        {'mode': '0', 'accent': '1', 'palette': '1', 'labels': ['0, 1', '1']},
        {'mode': '0', 'accent': '1', 'palette': '0', 'labels': ['0, 1', '0']},
    ]


def test_menu_grid_keeps_four_columns_and_icon_fallback_through_rebuilds(module_page):
    module_page.route('**/js/mesh/visibility.js', lambda route: route.fulfill(
        content_type='text/javascript', body="""
export {getControlValue as getToggleValue, setControlValue as setToggleValue}
  from '../editing/control-state.js';
export {syncViews as refreshAll} from '../scene/view-sync.js';
"""))
    module_page.route('**/js/textures/dds-preview.js', lambda route: route.fulfill(
        content_type='text/javascript', body="""
export const renderDDSPreview = async (canvas, url, current) => {
  window.previewCurrent = current;
  await new Promise(resolve => {window.finishPreview = resolve;});
};
export function clearDDSPreviews() {}
"""))
    module_page.evaluate("""async () => {
      const style = document.createElement('link');
      style.rel = 'stylesheet'; style.href = './css/app.css';
      await new Promise((resolve, reject) => {
        style.onload = resolve; style.onerror = reject;
        document.head.append(style);
      });
      document.body.innerHTML = '<div id="menu-panel"><div id="menu-list"></div></div>';
      const {buildMenuPanel} = await import('./js/panels/menu-panel.js');
      window.menuFixture = {build: buildMenuPanel, menu: Object.fromEntries(
        Array.from({length: 5}, (_, index) => [`option${index}`, {
          name: `option${index}`, var: `option${index}`, slot: index,
          source: null, values: ['0', '1'], default: '0', effects: [],
        }]))};
      buildMenuPanel(window.menuFixture.menu);
    }""")
    columns = "getComputedStyle(document.querySelector('#menu-list')).gridTemplateColumns.split(' ').length"
    assert module_page.evaluate(columns) == 4
    assert module_page.locator('.menu-item .ui-icon').count() == 5
    module_page.get_by_role('button', name='Cycle $option0 (menu slot 0)').click()
    assert module_page.locator('.menu-value').first.inner_text() == '1'

    module_page.set_viewport_size({"width": 800, "height": 600})
    module_page.evaluate("""() => {
      const {menu, build} = window.menuFixture;
      for (const [index, info] of Object.values(menu).entries()) {
        info.source = index < 4 ? 'source01' : 'source02';
      }
      menu.option0.image = './fixture-missing-image.png';
      menu.option4.image = 'data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"/>';
      build(menu);
    }""")
    module_page.wait_for_function("""() =>
      document.querySelectorAll('.menu-item .ui-icon').length === 4 &&
      document.querySelector('.menu-item img')?.naturalWidth > 0
    """)
    assert module_page.evaluate(columns) == 4
    assert module_page.evaluate("""() => [...document.querySelectorAll('.toggle-src-items')]
      .every(items => getComputedStyle(items).gridTemplateColumns.split(' ').length === 4)
    """)
    module_page.locator('.toggle-src-hdr').first.click()
    assert not module_page.locator('.toggle-src-items').first.is_visible()
    module_page.evaluate("window.menuFixture.build({})")
    assert not module_page.locator('#menu-panel').is_visible()
    module_page.evaluate("window.menuFixture.build(window.menuFixture.menu)")
    assert module_page.locator('#menu-panel').is_visible()
    assert module_page.locator('.menu-item').count() == 5

    module_page.evaluate("""() => {
      menuFixture.menu.option0.image = './texture.dds';
      menuFixture.build(menuFixture.menu);
    }""")
    module_page.wait_for_function('window.previewCurrent !== undefined')
    assert module_page.evaluate('previewCurrent()')
    module_page.evaluate('menuFixture.build({})')
    assert not module_page.evaluate('previewCurrent()')
    module_page.evaluate('finishPreview()')


def test_outline_zoom_keeps_distant_edges_visible_and_restores_reference(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three');
      const {resetOutlineProjectionReference, updateOutlineProjectionScale,
        getOutlineState} = await import('./js/scene/outline-renderer.js');
      const camera = new THREE.PerspectiveCamera(50, 1, 0.1, 1000);
      const target = new THREE.Vector3();
      camera.position.set(0, 0, 10);
      const snapshot = () => {
        updateOutlineProjectionScale(camera, target, 800);
        const state = getOutlineState();
        return {pixels: state.effectiveWidthPixels,
          extrusion: state.scalePerDepth * camera.position.distanceTo(target)};
      };
      resetOutlineProjectionReference(camera, target);
      const fitted = snapshot();
      camera.position.z = 40;
      const distant = snapshot();
      camera.position.z = 160;
      const farther = snapshot();
      camera.position.z = 1;
      const close = snapshot();
      camera.position.z = 10;
      const restored = snapshot();
      return {fitted, distant, farther, close, restored};
    }""")
    fitted = result['fitted']
    assert result['distant']['pixels'] == pytest.approx(0.5)
    assert result['farther']['pixels'] == pytest.approx(result['distant']['pixels'])
    assert result['distant']['pixels'] < fitted['pixels'] < result['close']['pixels']
    assert result['close']['pixels'] == pytest.approx(1.5)
    assert result['restored'] == pytest.approx(fitted)


def test_render_holds_keep_requests_until_every_hold_is_released(module_page):
    result = module_page.evaluate("""async () => {
      const {holdRendering, requestRender, setRenderCallback} = await import('./js/scene/render-scheduler.js?holds');
      const frames = (count) => new Promise((resolve) => {
        const step = (left) => (left ? requestAnimationFrame(() => step(left - 1)) : resolve());
        step(count);
      });
      let renders = 0;
      setRenderCallback(() => { renders += 1; });
      await frames(2);
      const settled = renders;
      // A frame already scheduled when the hold begins waits too.
      requestRender();
      const outer = holdRendering(), inner = holdRendering();
      requestRender();
      await frames(3);
      const held = renders - settled;
      outer();
      outer();
      await frames(3);
      const stillHeld = renders - settled;
      inner();
      await frames(3);
      return {held, stillHeld, released: renders - settled};
    }""")
    assert result == {'held': 0, 'stillHeld': 0, 'released': 1}


def test_kept_rendering_paces_idle_frames_adds_none_to_playback_and_holds_still_pause_it(module_page):
    result = module_page.evaluate("""async () => {
      const {holdRendering, keepRendering, requestRender, setRenderCallback} =
        await import('./js/scene/render-scheduler.js?keep');
      let renders = 0;
      setRenderCallback(() => { renders += 1; });
      // Frames drawn over `ms`; with `playback`, frames requested up to 60 a second, as rig playback does.
      const run = (ms, playback = false) => new Promise((resolve) => {
        const before = renders;
        const end = performance.now() + ms;
        let last = -Infinity, requests = 0;
        const step = (now) => {
          if (playback && now - last >= 1000 / 60 - 2) { last = now; requests += 1; requestRender(); }
          if (now < end) requestAnimationFrame(step);
          else resolve({drawn: renders - before, requests});
        };
        requestAnimationFrame(step);
      });
      await run(100);
      const release = keepRendering();
      const idle = (await run(1000)).drawn;
      const playback = await run(1000, true);
      const hold = holdRendering();
      const held = (await run(200)).drawn;
      hold();
      const resumed = (await run(500)).drawn;
      release();
      release();
      await run(100);
      const stopped = (await run(300)).drawn;
      return {
        idle: idle >= 24 && idle <= 31 || idle,
        // One frame either way at the run's edges (the idle lease's last, playback's last).
        playback: Math.abs(playback.drawn - playback.requests) <= 1 || playback,
        held, resumed: resumed >= 10 || resumed, stopped,
      };
    }""")
    # About 30 frames a second alone, none beyond playback's own, none while held.
    assert result == {'idle': True, 'playback': True, 'held': 0, 'resumed': True, 'stopped': 0}


def test_detached_outline_emits_dispose_so_renderer_cache_releases_geometry(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three');
      const {attachOutline, detachOutline} = await import('./js/scene/outline-renderer.js');
      const mesh = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.MeshBasicMaterial());
      const outline = attachOutline(mesh);
      let disposed = 0;
      outline.addEventListener('dispose', () => { disposed += 1; });
      detachOutline(mesh);
      return disposed;
    }""")
    assert result == 1


def test_global_outline_skips_blended_parts_but_selection_still_shows(module_page):
    # A blended part cannot hide its own inverted hull, which would paint its see-through areas black.
    result = module_page.evaluate("""async () => {
      const THREE = await import('three');
      const outlines = await import('./js/scene/outline-renderer.js');
      const make = (transparent) => new THREE.Mesh(
        new THREE.BufferGeometry(), new THREE.MeshBasicMaterial({transparent}));
      const opaque = make(false), blended = make(true);
      outlines.attachOutline(opaque);
      outlines.attachOutline(blended);
      const before = outlines.isOutlineEnabled();
      outlines.setOutlinesEnabled(true);
      const visible = () => [opaque, blended].map((mesh) => outlines.getOutlineState(mesh).visible);
      const enabled = visible();
      outlines.setMeshSelectionOutline(blended, true);
      const selected = visible();
      outlines.setMeshSelectionOutline(blended, false);
      const deselected = visible();
      outlines.setOutlinesEnabled(before);
      outlines.detachOutline(opaque);
      outlines.detachOutline(blended);
      return {enabled, selected, deselected};
    }""")
    assert result == {'enabled': [True, False], 'selected': [True, True], 'deselected': [True, False]}


def test_camera_clipping_tracks_zoom_pan_and_model_lifecycle(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three');
      const {createCameraFrame} = await import('./js/scene/camera-frame.js');
      const {computeModelBounds} = await import('./js/scene/model-bounds.js');
      const camera = new THREE.PerspectiveCamera(45, 2, 0.001, 1000);
      camera.coordinateSystem = THREE.WebGPUCoordinateSystem;
      const renderer = {domElement: {getBoundingClientRect: () =>
        ({left: 0, top: 0, width: 800, height: 600})}};
      const controls = {target: new THREE.Vector3(), saveState() {}, setCamera() {},
        update() {camera.lookAt(this.target); camera.updateMatrixWorld();}};
      const mesh = new THREE.Mesh(new THREE.BoxGeometry(2, 4, 0.02));
      const grid = new THREE.GridHelper();
      const frame = createCameraFrame({camera, renderer, controls, grid});
      frame.fitTo([mesh]);
      const minimumNear = mesh.geometry.boundingBox.getSize(new THREE.Vector3()).length() * 0.0005;
      mesh.geometry.computeBoundingBox = () => {throw new Error('Cached bounds must not rescan vertices');};
      const snapshot = (meshes = [mesh]) => {
        frame.updateClipping();
        const box = computeModelBounds(meshes, {visibleOnly: true});
        const depths = [];
        if (!box.isEmpty()) for (const x of [box.min.x, box.max.x])
          for (const y of [box.min.y, box.max.y]) for (const z of [box.min.z, box.max.z])
            depths.push(new THREE.Vector3(x, y, z).project(camera).z);
        // The near plane must not clip the floor (grid, shadow, mirror) at the
        // bottom of the view, where it is closest to the camera.
        const ray = new THREE.Ray(camera.position.clone(),
          new THREE.Vector3(0, -1, 0.5).unproject(camera).sub(camera.position).normalize());
        const hit = ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 1, 0), -grid.position.y), new THREE.Vector3());
        return {near: camera.near, far: camera.far, depths, floor: hit ? hit.project(camera).z : null};
      };
      const fitted = snapshot();
      const offset = camera.position.clone().sub(controls.target);
      camera.position.copy(controls.target).addScaledVector(offset, 4); controls.update();
      const distant = snapshot();
      const pan = new THREE.Vector3(8000, 0, 0);
      camera.position.add(pan); controls.target.add(pan); controls.update();
      const panned = snapshot();
      frame.translateModel([mesh], pan);
      const translated = snapshot();
      const added = new THREE.Mesh(new THREE.BoxGeometry(0.2, 0.2, 0.2));
      added.position.z = camera.position.z - 0.4;
      frame.adoptModelMeshes([added]);
      const adopted = snapshot([mesh, added]);
      added.visible = false;
      const hidden = snapshot([mesh, added]);
      frame.forgetModelMeshes([added]); added.visible = true;
      const removed = snapshot();
      frame.rotateModelQuarterTurn([mesh]);
      const rotated = snapshot();
      frame.resetView();
      const restored = snapshot();
      controls.target.set(0, 0, 0); camera.position.set(0, 0, 0.02); controls.update();
      const close = snapshot();
      camera.position.set(0, 0, 0); controls.target.set(0, 0, -1); controls.update();
      const inside = snapshot();
      mesh.visible = false;
      const empty = snapshot();
      frame.resetModelOrientation();
      const replacement = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1));
      replacement.position.z = 20;
      frame.fitTo([replacement]);
      const switched = snapshot([replacement]);
      return {minimumNear, fitted, distant, panned, translated, adopted, hidden,
        removed, rotated, restored, close, inside, empty, switched};
    }""")
    for name in ('fitted', 'distant', 'panned', 'translated', 'adopted',
                 'hidden', 'removed', 'rotated', 'restored', 'close', 'switched'):
        state = result[name]
        assert 0 < state['near'] < state['far'], name
        assert all(0 <= depth <= 1 for depth in state['depths']), name
    # Zooming out widens the near plane, but never past the visible floor.
    for name in ('fitted', 'distant'):
        assert result[name]['floor'] is not None and 0 <= result[name]['floor'] <= 1, name
    assert result['distant']['near'] >= result['fitted']['near']
    assert result['panned']['near'] == pytest.approx(result['distant']['near'])
    assert result['translated']['near'] == pytest.approx(result['panned']['near'])
    assert result['adopted']['near'] < result['translated']['near'] / 10
    assert result['hidden']['near'] == pytest.approx(result['removed']['near'])
    assert result['restored'].keys() == result['fitted'].keys()
    for key, value in result['fitted'].items():
        assert result['restored'][key] == pytest.approx(value)
    assert 0 < result['close']['near'] < 0.01
    assert result['inside']['near'] == pytest.approx(result['minimumNear'])
    assert result['empty']['near'] == pytest.approx(result['minimumNear'])


def test_key_light_home_position_is_front_left_so_the_shadow_falls_behind_at_forty_five_degrees(module_page):
    offset = module_page.evaluate("""async () => {
      const THREE = await import('three/webgpu');
      const {createKeyLightController} = await import('./js/scene/key-light-controller.js');
      const light = new THREE.DirectionalLight();
      const renderer = {domElement: document.createElement('canvas')};
      const scene = new THREE.Scene();
      const camera = new THREE.PerspectiveCamera();
      const controls = {target: new THREE.Vector3(2, 1, -3)};
      camera.position.copy(controls.target).add(new THREE.Vector3(0, 0, 10));
      camera.lookAt(controls.target); camera.updateMatrixWorld();
      createKeyLightController({scene, light, renderer, camera, controls}).rebase();
      return light.position.clone().sub(controls.target).applyQuaternion(camera.quaternion.clone().invert()).toArray();
    }""")
    x, y, z = offset
    assert x < 0 and z > 0
    assert -x == pytest.approx(z)
    assert y == pytest.approx(math.hypot(x, z))


def test_key_light_projection_and_locked_floor_survive_mesh_changes(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three/webgpu');
      const {createCharacterShadowController} = await import('./js/scene/character-shadow-controller.js');
      const {createKeyLightController} = await import('./js/scene/key-light-controller.js');
      const renderer = {shadowMap: {}, domElement: document.createElement('canvas')};
      const scene = new THREE.Scene(), light = new THREE.DirectionalLight();
      scene.add(light, light.target);
      const camera = new THREE.PerspectiveCamera();
      camera.position.set(0, 0, 10);
      const controls = {target: new THREE.Vector3(7, 4, -3)};
      const mesh = new THREE.Mesh(new THREE.BoxGeometry(2, 4, 2));
      mesh.position.copy(controls.target);
      const alternate = new THREE.Mesh(mesh.geometry);
      alternate.position.set(7, -6, -3); alternate.visible = false;
      const grid = new THREE.GridHelper();
      scene.add(mesh, alternate, grid);
      const key = createKeyLightController({scene, light, renderer, camera, controls});
      const shadow = createCharacterShadowController({scene, light, renderer, grid});
      shadow.setMeshes([mesh, alternate]);
      const box = new THREE.Box3().setFromObject(mesh);
      key.rebase(); key.update();
      const projection = () => ({position: light.position.toArray(), target: light.target.position.toArray()});
      const before = projection();
      shadow.update();
      const after = projection();
      const direction = new THREE.Vector3().fromArray(before.position).sub(controls.target).normalize();
      light.position.copy(controls.target).addScaledVector(direction, 0.05);
      key.update(); shadow.update();
      const depths = [];
      for (const x of [box.min.x, box.max.x]) for (const y of [box.min.y, box.max.y])
        for (const z of [box.min.z, box.max.z])
          depths.push(new THREE.Vector3(x,y,z).project(light.shadow.camera).z);
      const floors = [];
      for (const alternativeVisible of [false, true, false]) {
        mesh.visible = !alternativeVisible; alternate.visible = alternativeVisible;
        shadow.invalidateVisibility(); shadow.update();
        const ground = scene.children.find(object => object.userData.isViewerGround);
        floors.push({grid: grid.position.y, ground: ground.position.y});
      }
      mesh.visible = false;
      shadow.invalidateVisibility(); shadow.update();
      const clearedFloors = [grid.position.y];
      mesh.visible = true;
      shadow.invalidateVisibility(); shadow.update();
      clearedFloors.push(grid.position.y);
      // An applied clip seats the floor on its own ground; an unusable anchor
      // and a stopped clip fall back to the rest base, and reset forgets it.
      const anchoredFloors = [];
      const seat = anchor => { shadow.setGroundAnchor(anchor); shadow.update(); anchoredFloors.push(grid.position.y); };
      seat(() => 1.25); seat(() => null); seat(() => 1.25); seat(null);
      const anchoredState = shadow.getDebugState().groundAnchored;
      shadow.setGroundAnchor(() => 1.25);
      shadow.reset(); clearedFloors.push(grid.position.y);
      shadow.setMeshes([mesh]); shadow.update(); anchoredFloors.push(grid.position.y);
      return {before, after, depths, floors, clearedFloors, anchoredFloors, anchoredState,
        parallel: light.shadow.camera.isOrthographicCamera};
    }""")
    assert result['after'] == result['before']
    assert result['parallel']
    assert all(abs(depth) <= 1 for depth in result['depths'])
    # The floor locks to the visible base at load; outfit swaps never move it.
    for floor, expected in zip(result['floors'], [2, 2, 2]):
        assert floor['grid'] == expected
        assert expected - 0.01 < floor['ground'] < expected
    assert result['clearedFloors'] == [2, 2, 0]
    assert result['anchoredFloors'] == [1.25, 2, 1.25, 2, 2]
    assert result['anchoredState'] is False


def test_game_rig_ground_maps_the_avatar_plane_through_mesh_space(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three');
      const {rigGroundAnchor} = await import('./js/weight-rig/rig-ground.js');
      const half = Math.SQRT1_2;
      // Avatar y-up stored as mesh z-up, with the Avatar origin 0.3 above the mesh origin.
      const rig = {bones: [{name: 'mesh-space', parent: -1, translation: [0, 0, 0.3], rotation: [half, 0, 0, half]},
                           {name: 'root', parent: 0, translation: [0, 0, 0], rotation: [0, 0, 0, 1]}]};
      const scene = new THREE.Scene();
      const mesh = new THREE.Mesh(); mesh.rotation.x = -Math.PI / 2; mesh.position.y = 1;
      const detached = new THREE.Mesh();
      scene.add(mesh);
      const level = rigGroundAnchor(rig, [detached, mesh]);
      const outside = rigGroundAnchor(rig, [detached]);
      const seated = level();
      mesh.rotation.x = 0;
      const tilted = level();
      const plain = rigGroundAnchor({bones: rig.bones.slice(1)}, [mesh]);
      return {seated, tilted, outside: outside(), plain};
    }""")
    assert result['seated'] == pytest.approx(1.3)
    assert result == {'seated': result['seated'], 'tilted': None, 'outside': None, 'plain': None}


def test_preference_bridge_readiness_and_serial_writes_preserve_latest_choices(module_page):
    result = module_page.evaluate("""async () => {
      const {createPreferencePersistence} = await import('./js/ui/preference-persistence.js');
      const applied = [], writes = [], stored = {};
      let loadResolve, writeResolve, firstWriteResolve, finishedResolve;
      let active = 0, maxActive = 0;
      const firstWrite = new Promise(resolve => firstWriteResolve = resolve);
      const finished = new Promise(resolve => finishedResolve = resolve);
      const prefs = createPreferencePersistence({getMethod:'get_viewer_preferences',
        setMethod:'set_viewer_preferences', apply:(key,value)=>applied.push([key,value])});
      prefs.change('grid', false);
      prefs.change('environment', 'studio', {persist:false});
      window.pywebview = {api:{
        get_viewer_preferences:()=>new Promise(resolve => loadResolve=resolve),
        set_viewer_preferences:async changes=>{
          active++; maxActive=Math.max(maxActive,active); writes.push(changes);
          if(writes.length===1) {
            firstWriteResolve(); await new Promise(resolve=>writeResolve=resolve);
          }
          Object.assign(stored,changes); active--;
          if(changes.panelOpacity===58) finishedResolve();
          return {value:{...stored}};
        },
      }};
      window.dispatchEvent(new Event('pywebviewready'));
      await Promise.resolve();
      loadResolve({value:{grid:true,environment:'indoor',bloom:true}});
      await firstWrite;
      window.pywebview.api.get_viewer_preferences = async()=>({value:{...stored}});
      const panel = createPreferencePersistence({getMethod:'get_viewer_preferences',
        setMethod:'set_viewer_preferences', apply:()=>{}});
      await panel.ready;
      panel.change('panelOpacity',35);
      await Promise.resolve();
      panel.change('panelOpacity',58);
      prefs.change('grid',true);
      prefs.change('wireframe',true);
      prefs.change('environment','studio');
      writeResolve(); await finished; await prefs.ready; await panel.ready;
      const count = writes.length, restored = {};
      window.pywebview.api.get_viewer_preferences = async()=>({value:{...stored}});
      const restoredPrefs = createPreferencePersistence({getMethod:'get_viewer_preferences',
        setMethod:'set_viewer_preferences', apply:(key,value)=>restored[key]=value});
      await restoredPrefs.ready;
      return {applied,writes,stored,restored,maxActive,noStartupSave:writes.length===count};
    }""")
    assert result == {
        'applied': [['bloom', True]],
        'writes': [{'grid': False}, {'panelOpacity': 35},
                   {'grid': True, 'wireframe': True, 'environment': 'studio'},
                   {'panelOpacity': 58}],
        'stored': {'grid': True, 'wireframe': True, 'environment': 'studio', 'panelOpacity': 58},
        'restored': {'grid': True, 'wireframe': True, 'environment': 'studio', 'panelOpacity': 58},
        'maxActive': 1, 'noStartupSave': True,
    }


def test_required_persistence_reports_failures_and_retains_pending_choices(module_page):
    _stub_mesh_scene(module_page)
    result = module_page.evaluate("""async () => {
      const {createPreferencePersistence} = await import('./js/ui/preference-persistence.js');
      const {saveTextureState} = await import('./js/mesh/mesh-texture-state.js');
      const {persistCurrentMeshColorAdjustment, flushMeshColorAdjustmentPersistence} =
        await import('./js/mesh/mesh-color-session.js');
      const {viewerState} = await import('./js/app/state.js');
      const {initPersistenceFeedback} = await import('./js/ui/persistence-feedback.js');
      document.body.innerHTML = '<div id="dialog-backdrop" class="show"></div>';
      initPersistenceFeedback();
      const errors = [], writes = [];
      window.addEventListener('viewer-persistence-error', event => errors.push(event.detail.message));
      window.pywebview = {api:{}};
      const api = window.pywebview.api;
      const preferences = createPreferencePersistence({getMethod:'get_viewer_preferences',
        setMethod:'set_viewer_preferences', apply:()=>{}});
      preferences.change('grid', false);
      await preferences.ready;
      Object.assign(viewerState, {currentModPath:'mod-01', currentSource:{kind:'mod', readOnly:false}});
      const mesh = {userData:{modPath:'mod-01', metadataKey:'mesh-01'}};
      const rejected = async request => {try {await request; return false;} catch {return true;}};
      const missingTexture = await rejected(saveTextureState('mod-01'));
      const missingColor = await rejected(persistCurrentMeshColorAdjustment(mesh));
      const flushRejected = await rejected(flushMeshColorAdjustmentPersistence(mesh));
      let resolveWrite;
      const saved = new Promise(resolve => resolveWrite=resolve);
      api.get_viewer_preferences = async()=>({value:{grid:true}});
      api.set_viewer_preferences = async changes=>{writes.push(changes); resolveWrite(); return {};};
      preferences.change('wireframe', true); await saved;
      api.save_mesh_textures = async()=>({error:'fixture backend error'});
      const backendError = await rejected(saveTextureState('mod-01'));
      api.save_mesh_color_adjustment = async()=>{throw new Error('fixture rejected write');};
      const writeError = await rejected(persistCurrentMeshColorAdjustment(mesh));
      const count = errors.length;
      const notice = document.getElementById('persistence-feedback');
      const {setLocale, t} = await import('./js/i18n/index.js');
      setLocale('ja');
      const feedback = notice.querySelector('span').textContent === t('errors.viewerPersistence') &&
        document.querySelectorAll('#persistence-feedback').length === 1 &&
        document.getElementById('dialog-backdrop').classList.contains('show');
      notice.querySelector('button').click();
      const dismissed = document.getElementById('persistence-feedback') === null;
      viewerState.currentSource = {kind:'mod', readOnly:true};
      const archiveBlocked = saveTextureState('mod-01') === undefined &&
        persistCurrentMeshColorAdjustment(mesh) === null;
      viewerState.currentSource = {kind:'asset'};
      const assetBlocked = saveTextureState('mod-01') === undefined &&
        persistCurrentMeshColorAdjustment(mesh) === null;
      return {missingTexture, missingColor, flushRejected, backendError, writeError,
        writes, archiveBlocked, assetBlocked, feedback, dismissed, errorCount:count, unchanged:errors.length===count};
    }""")
    assert result == {
        'missingTexture': True, 'missingColor': True, 'flushRejected': True,
        'backendError': True, 'writeError': True,
        'writes': [{'grid': False, 'wireframe': True}],
        'feedback': True, 'dismissed': True,
        'archiveBlocked': True, 'assetBlocked': True, 'errorCount': 5, 'unchanged': True,
    }


def test_mod_library_reveals_open_mod_through_lazy_registry_lifecycle(module_page):
    result = module_page.evaluate("""async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
      const {initModFolderPanel} = await import('./js/panels/mod-folder-panel.js');
      const {LANGUAGE_CHANGED} = await import('./js/i18n/index.js');
      const root = {name:'Library',path:'Root-01'};
      const category = {name:'Category',path:'Root-01/Category'};
      const mod = {name:'Mod',path:'Root-01/Category/Mod-01'};
      const archive = {name:'Archive',path:'Root-01/archive.zip',kind:'archive',expandable:false};
      const calls = [], switches = [];
      let releaseRegistry, releaseCategory = null, categoryStarted;
      const registry = new Promise(resolve=>releaseRegistry=resolve);
      const initialCategory = new Promise(resolve=>categoryStarted=resolve);
      window.pywebview = {api:{
        get_mod_folders:()=>registry,
        list_subfolders:async path=>{
          calls.push(path);
          if(path===root.path) return {folders:[category,archive,{name:'Other',path:'Root-01/other'}]};
          if(path===category.path) {
            if(categoryStarted) categoryStarted();
            if(releaseCategory===null) return new Promise(resolve=>releaseCategory=resolve);
            return {folders:[mod]};
          }
          throw new Error('Unexpected folder enumeration');
        },
      }};
      const panel = initModFolderPanel({switchMod:async path=>{switches.push(path);return true;}});
      const row = path => [...document.querySelectorAll('.mod-folder-row')]
        .find(row=>row.getAttribute('data-mod-folder-path')===path);
      const expanded = path => row(path)?.querySelector('.mod-folder-expand').getAttribute('aria-expanded')==='true';
      const waitFor = predicate => new Promise(resolve=>{
        if(predicate()) return resolve();
        const observer = new MutationObserver(()=>{
          if(predicate()) {observer.disconnect();resolve();}
        });
        observer.observe(document.getElementById('mod-folder-list'),{subtree:true,childList:true,attributes:true});
      });
      const loaded = path => window.dispatchEvent(new CustomEvent('mod-viewer-mod-loaded',{detail:{path}}));
      loaded('ROOT-01\\\\CATEGORY\\\\MOD-01\\\\');
      releaseRegistry({folders:[root,{name:'Other library',path:'root-02'}]});
      await initialCategory;
      const detachedCategory = releaseCategory;
      releaseCategory = null;
      window.dispatchEvent(new Event(LANGUAGE_CHANGED));
      await Promise.resolve();
      if(typeof releaseCategory!=='function') throw new Error('Restored expansion did not resume loading');
      detachedCategory({folders:[]});
      releaseCategory({folders:[mod]});
      await waitFor(()=>row(mod.path)?.classList.contains('active'));
      const startup = expanded(root.path) && expanded(category.path) && !expanded(mod.path) &&
        !expanded('root-02') && calls.join('|')===[root.path,category.path,category.path].join('|');
      row(root.path).querySelector('.mod-folder-expand').click();
      loaded(mod.path);
      await waitFor(()=>expanded(root.path) && expanded(category.path));
      const reopened = row(mod.path).classList.contains('active') && calls.length===3;
      await panel.refresh();
      await waitFor(()=>row(mod.path)?.classList.contains('active'));
      const refreshed = expanded(root.path) && expanded(category.path) && calls.length===5;

      window.dispatchEvent(new Event('mod-viewer-mod-load-started'));
      await panel.refresh();
      const started = new Promise(resolve=>categoryStarted=resolve);
      releaseCategory = null;
      loaded(mod.path);
      await started;
      window.dispatchEvent(new Event('mod-viewer-mod-load-started'));
      loaded(archive.path);
      releaseCategory({folders:[mod]});
      await waitFor(()=>!!row(mod.path));
      const switched = row(archive.path).classList.contains('active') && !row(mod.path).classList.contains('active');
      await panel.setActivePath(mod.path);
      const resumed = row(mod.path).classList.contains('active') && calls.length===7;
      row(archive.path).querySelector('.mod-folder-select').click();
      await waitFor(()=>row(archive.path).classList.contains('active'));
      return {startup,reopened,refreshed,switched,resumed,switches,calls};
    }""")
    assert result == {
        'startup': True, 'reopened': True, 'refreshed': True, 'switched': True, 'resumed': True,
        'switches': ['Root-01/archive.zip'],
        'calls': ['Root-01', 'Root-01/Category', 'Root-01/Category'] + ['Root-01', 'Root-01/Category'] * 2,
    }


def test_bridge_readiness_is_shared_by_folders_and_presets_and_reports_failures(module_page):
    result = module_page.evaluate("""async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
      const {bridgeReady} = await import('./js/app/bridge.js');
      const {initModFolderPanel} = await import('./js/panels/mod-folder-panel.js');
      const {initAssetFolderPanel} = await import('./js/panels/asset-folder-panel.js');
      const {createRigPresetSession} = await import('./js/weight-rig/rig-preset-session.js');
      const {createRigRuntimeState} = await import('./js/weight-rig/weight-runtime.js');
      const calls = [];
      const nativeAdd = window.addEventListener.bind(window);
      let listeners = 0;
      window.addEventListener = (name, ...args) => {
        if (name === 'pywebviewready') listeners++;
        return nativeAdd(name, ...args);
      };
      const folders = initModFolderPanel({switchMod:()=>{}, onRegistryChanged:()=>{}});
      const assets = initAssetFolderPanel();
      const runtime = createRigRuntimeState();
      const signature = JSON.stringify(['source-01#bone=1']);
      const rig = {joints:[{jointId:1,signature}], poseRotationByJointId:new Map()};
      Object.assign(runtime.modelRigState, {loaded:true,explicitRootSignatures:new Set([signature])});
      const presets = createRigPresetSession({state:runtime.rigPresetState,
        getModelRig:()=>rig, getModelRigState:()=>runtime.modelRigState,
        getKnownMeshes:()=>[{userData:{modPath:'mod-01'}}]});
      const queued = presets.save('pose-01');
      const shared = bridgeReady() === bridgeReady();
      await Promise.resolve();
      const waiting = calls.length === 0 && runtime.rigPresetState.loading;
      const api = {
        get_mod_folders:async()=>{calls.push('folders');return {folders:[]};},
        get_asset_folders:async()=>{calls.push('assets');return {folders:[]};},
        save_rig_pose_preset:async(path,preset)=>{calls.push('save');return {saved:true};},
      };
      window.pywebview = {api};
      window.dispatchEvent(new Event('pywebviewready'));
      const saved = await queued;
      await Promise.all([folders.refresh(),assets.refresh()]);
      const id = saved.preset.id;
      const missing = await presets.remove(id);
      const presetFailure = !missing.saved && !!runtime.rigPresetState.error;
      delete api.get_asset_folders;
      let folderFailure = false;
      try {await assets.refresh();} catch {folderFailure=true;}
      api.delete_rig_pose_preset = async()=>({saved:true});
      const retried = await presets.remove(id);
      const retry = retried.saved && runtime.rigPresetState.presets.length===0;
      presets.setMetadata({version:1,presets:[saved.preset]});
      let releaseWrite, entered;
      const started = new Promise(resolve=>entered=resolve);
      api.rename_rig_pose_preset = async()=>{entered();return new Promise(resolve=>releaseWrite=resolve);};
      const oldRename = presets.rename(id,'pose-renamed');
      await started;
      presets.setMetadata({version:1,presets:[]});
      releaseWrite({saved:true,presets:[saved.preset]});
      const staleCompletion = (await oldRename).stale && runtime.rigPresetState.presets.length===0;
      presets.setMetadata({version:1,presets:[saved.preset]});
      let rejectWrite, deleting;
      const deleteStarted = new Promise(resolve=>deleting=resolve);
      api.delete_rig_pose_preset = async()=>{deleting();return new Promise((resolve,reject)=>rejectWrite=reject);};
      const oldDelete = presets.remove(id);
      await deleteStarted;
      presets.setMetadata({version:1,presets:[]});
      rejectWrite(new Error('fixture failure'));
      await oldDelete;
      const staleFailure = runtime.rigPresetState.error===null && !runtime.rigPresetState.loading;
      const staleWrite = presets.save('pose-02');
      presets.reset();
      const stale = await staleWrite;
      return {listeners,shared,waiting,saved:saved.saved,folderFailure,presetFailure,
        retry,staleCompletion,staleFailure,
        stale:stale.stale && !stale.saved, writes:calls.filter(call=>call==='save').length};
    }""")
    assert result == {'listeners': 1, 'shared': True, 'waiting': True, 'saved': True,
                      'folderFailure': True, 'presetFailure': True, 'retry': True,
                      'stale': True, 'staleCompletion': True, 'staleFailure': True, 'writes': 1}


def test_geometry_decoder_rejects_invalid_references_and_uses_shared_views(module_page):
    result = module_page.evaluate("""async () => {
      const {setGeometryBlob, decodeF32, decodeU32, decodeI32} = await import('./js/textures/decode.js');
      const rejected = action => {try {action(); return false;} catch {return true;}};
      const unloaded = rejected(()=>decodeF32({offset:0,length:4}));
      const blob = new ArrayBuffer(16); new Float32Array(blob).set([1,2,3,4]);
      setGeometryBlob(blob);
      const invalid = ['AAAA', null, {}, {offset:-4,length:4}, {offset:1,length:4},
        {offset:0,length:3}, {offset:0,length:20}, {offset:Infinity,length:4}];
      const refs = invalid.map(value => rejected(()=>decodeF32(value)));
      const view = decodeF32({offset:4,length:8});
      const shared = [decodeU32,decodeI32].every(decode=>decode({offset:0,length:4}).buffer===blob);
      new Float32Array(blob)[1] = 7;
      return {unloaded, refs, shared:shared && view.buffer===blob, values:[...view]};
    }""")
    assert result == {'unloaded': True, 'refs': [True] * 8, 'shared': True, 'values': [7, 3]}


def test_refresh_meshes_requires_options_and_accepts_explicit_intent(module_page):
    _stub_mesh_scene(module_page)
    result = module_page.evaluate("""async () => {
      const {refreshMeshes} = await import('./js/mesh/mesh-state.js');
      let omitted = false, nullOptions = false;
      try {refreshMeshes();} catch (error) {omitted=error instanceof TypeError;}
      try {refreshMeshes(null);} catch (error) {nullOptions=error instanceof TypeError;}
      const empty = refreshMeshes({});
      const forced = refreshMeshes({force:{visibility:true,textures:true,shapes:true}});
      return {omitted, nullOptions, empty, forced};
    }""")
    unchanged = {'visibilityChanged': False, 'texturesChanged': False,
                 'shapesChanged': False, 'changedMeshes': []}
    assert result == {'omitted': True, 'nullOptions': True, 'empty': unchanged, 'forced': unchanged}


def test_appearance_controls_share_persistence_and_save_explicit_defaults(module_page):
    module_page.evaluate("""async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
      const saved = window.__preferences = {panelOpacity:35, language:'ja', writes:[]};
      window.pywebview = {api:{
        get_viewer_preferences:async()=>({value:{panelOpacity:saved.panelOpacity,language:saved.language}}),
        set_viewer_preferences:async changes=>{
          Object.assign(saved,changes); saved.writes.push(changes); return {value:changes};
        },
      }};
      const settings = await import('./js/ui/settings.js');
      settings.initSettingsDialog();
    }""")
    module_page.wait_for_function('document.getElementById("panel-opacity").value === "35" && document.getElementById("app-language").value === "ja"')
    assert module_page.evaluate('window.__preferences.writes') == []
    module_page.evaluate("""() => {
      const opacity=document.getElementById('panel-opacity'); opacity.value='0';
      opacity.dispatchEvent(new Event('input',{bubbles:true}));
    }""")
    assert module_page.evaluate('window.__preferences.writes') == []
    assert module_page.evaluate('document.documentElement.style.getPropertyValue("--panel-opacity")') == '0'
    module_page.evaluate("""() => {
      const opacity=document.getElementById('panel-opacity');
      opacity.dispatchEvent(new Event('change',{bubbles:true}));
      const language=document.getElementById('app-language'); language.value='es';
      language.dispatchEvent(new Event('change',{bubbles:true}));
    }""")
    module_page.wait_for_function('window.__preferences.language === "es"')
    module_page.evaluate("""() => {
      const opacity=document.getElementById('panel-opacity'); opacity.value='58';
      opacity.dispatchEvent(new Event('input',{bubbles:true}));
      opacity.dispatchEvent(new Event('change',{bubbles:true}));
      const language=document.getElementById('app-language'); language.value='en';
      language.dispatchEvent(new Event('change',{bubbles:true}));
    }""")
    module_page.wait_for_function('window.__preferences.language === "en"')
    assert module_page.evaluate('window.__preferences') == {
        'panelOpacity': 58, 'language': 'en',
        'writes': [{'panelOpacity': 0, 'language': 'es'}, {'panelOpacity': 58, 'language': 'en'}],
    }


def test_panel_opacity_preserves_functional_feedback_and_fades_only_surfaces(module_page):
    module_page.add_style_tag(url=module_page.url.replace('/__module_test__.html', '/css/app.css'))
    module_page.add_style_tag(content='* { transition: none !important; }')
    result = module_page.evaluate("""async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
      window.pywebview = {api:{get_viewer_preferences:async()=>({value:{}})}};
      const settings = await import('./js/ui/settings.js');
      await settings.initSettingsDialog().ready;
      const future = document.createElement('section');
      future.className = 'panel-surface';
      future.innerHTML = '<button class="ui-button">Example</button>';
      document.body.append(future);
      const editor = document.getElementById('ini-editor-text');
      editor.classList.add('ace_editor');
      editor.innerHTML = '<div class="ace_gutter"></div><div class="ace_search"><input class="ace_search_field"></div>';
      const targets = [...document.querySelectorAll(`.panel-surface, .dock-tabs, .right-dock-tabs,
        #toolbar, #mod-path, #ini-view-btn, #health-btn, #export-btn, #footer,
        #tool-panel, #animation-playback, #inspector-panel, #weight-rig-panel, #sidebar,
        .ui-popover, .open-mod-menu, .ini-file-menu, .panel-action-menu,
        #ini-editor-text, .ace_gutter, .ace_search, .ace_search_field,
        .health-filters button:not(.active), .modal-field input, .modal-field select,
        .ui-button, .settings-language select, .modal-backdrop, .dialog-backdrop`)];
      const canvas = document.createElement('canvas'); canvas.width = canvas.height = 1;
      const ctx = canvas.getContext('2d', {willReadFrequently:true});
      const alpha = color => {
        ctx.clearRect(0,0,1,1); ctx.fillStyle = color; ctx.fillRect(0,0,1,1);
        return ctx.getImageData(0,0,1,1).data[3];
      };
      const slider = document.getElementById('panel-opacity');
      const snapshot = value => {
        slider.value = String(value); slider.dispatchEvent(new Event('input'));
        return targets.map(node => {
          const style = getComputedStyle(node);
          return {alpha:alpha(style.backgroundColor), color:style.color, opacity:style.opacity};
        });
      };
      const full = snapshot(100), empty = snapshot(0), partial = snapshot(58);
      const feedback = document.createElement('div');
      feedback.innerHTML = `
        <button class="ui-popover-option selected"></button>
        <button class="weight-picker-view-option active"></button>
        <button class="rig-influence selected"></button>
        <button class="inspector-texture-option selected"></button>
        <button class="asset-folder-switch" aria-checked="true"></button>
        <div class="folder-row active"></div><div class="draw-item selected"></div>
        <button class="dock-tab active"></button><button class="right-dock-tab active"></button>
        <span class="rig-joint-pick-label">Joint 01</span>`;
      document.body.append(feedback);
      editor.insertAdjacentHTML('beforeend', '<div class="ace_marker-layer"><span class="ace_selection"></span><span class="ace_active-line"></span></div>');
      const indicators = [...feedback.children, ...editor.querySelectorAll('.ace_marker-layer span'),
        document.querySelector('.health-filters button.active')];
      const toolStates = [
        ['wire-btn','active',''], ['outline-btn','active',''],
        ['bloom-btn','active',''], ['grid-btn','','off'],
        ['shading-btn','','off'],
        ['texture-btn','','off'], ['texture-btn','diffuse-normal','off'],
        ['texture-btn','diffuse-only','off'], ['lighting-btn','active',''],
        ['glossy-btn','active','off'],
        ['glossy-btn','partial','off'], ['light-btn','active','off'],
        ['light-btn','partial','off'], ['trackball-btn','active','off'],
      ];
      const functionalSnapshot = value => {
        slider.value = String(value); slider.dispatchEvent(new Event('input'));
        const styles = indicators.map(node => getComputedStyle(node).backgroundColor);
        const tools = toolStates.map(([id,on,off]) => {
          const node = document.getElementById(id);
          node.className = `tool-btn ${on}`;
          const enabled = getComputedStyle(node).backgroundColor;
          node.className = `tool-btn ${off}`;
          const disabled = getComputedStyle(node).backgroundColor;
          return {enabled, disabled};
        });
        return {styles, tools};
      };
      const normalFeedback = functionalSnapshot(100);
      const feedbackStable = [0,5,58].every(value => {
        const state = functionalSnapshot(value);
        return state.styles.every((color,i) => color === normalFeedback.styles[i] && alpha(color) > 0)
          && state.tools.every((tool,i) => tool.enabled === normalFeedback.tools[i].enabled
            && alpha(tool.enabled) > 0 && tool.enabled !== tool.disabled);
      });
      const label = feedback.querySelector('.rig-joint-pick-label');
      const annotationOpaque = [0,5,58,100].every(value => {
        slider.value = String(value); slider.dispatchEvent(new Event('input'));
        return alpha(getComputedStyle(label).backgroundColor) === 255;
      });
      slider.value = '58'; slider.dispatchEvent(new Event('input'));
      return {
        feedbackStable, annotationOpaque,
        moved: !document.getElementById('appearance-btn') && !document.getElementById('language-btn')
          && !!document.querySelector('#settings-dialog #panel-opacity')
          && !!document.querySelector('#settings-dialog #app-language'),
        opaque:empty.flatMap((item,i) => item.alpha ? [targets[i].id || targets[i].className] : []),
        unscaled:partial.flatMap((item,i) => full[i].alpha !== 0 && !(item.alpha > 0 && item.alpha < full[i].alpha)
          ? [targets[i].id || targets[i].className] : []),
        foreground:empty.every((item,i) => item.color === full[i].color && item.opacity === full[i].opacity),
        future:alpha(getComputedStyle(future).backgroundColor),
        blur:getComputedStyle(future).backdropFilter,
      };
    }""")
    assert result == {
        'moved': True, 'opaque': [], 'unscaled': [], 'foreground': True,
        'future': 148, 'blur': 'blur(5.8px)',
        'feedbackStable': True, 'annotationOpaque': True,
    }


def test_model_texture_completion_waits_for_requested_maps_and_releases_evicted_loads(module_page):
    result = module_page.evaluate('''async () => {
      const T=await import('three');
      const factory=await import('./js/mesh/mesh-factory.js');
      const callbacks=[];
      const original=T.TextureLoader.prototype.load;
      T.TextureLoader.prototype.load=function(url,ready,progress,error) {
        const texture=new T.Texture();callbacks.push({ready,error,texture});return texture;
      };
      const mesh=new T.Mesh(new T.BufferGeometry(),new T.MeshBasicMaterial());
      mesh.userData.texKey='diffuse::texture01.png';
      factory.setTextures({'diffuse::texture01.png':'/texture01.png','diffuse::hidden.png':'/hidden.png'});
      factory.refreshMeshTexture(mesh,{render:false});
      let finished=false;
      const waiting=factory.waitForModelTextures(()=>true).then(()=>{finished=true;});
      await Promise.resolve();
      const deferred=!finished && callbacks.length===1;
      callbacks[0].ready(callbacks[0].texture);await waiting;
      const ready=finished;
      factory.addTexture('diffuse::texture01.png','/texture02.png');
      factory.refreshMeshTexture(mesh,{render:false});
      const failed=factory.waitForModelTextures(()=>true);
      callbacks[1].error(new Error('Fixture texture unavailable'));await failed;
      factory.addTexture('diffuse::texture01.png','/texture03.png');
      factory.refreshMeshTexture(mesh,{render:false});
      const removed=factory.waitForModelTextures(()=>true);
      factory.detachTextureUser(mesh);
      const material=mesh.material;
      let touched=false;
      Object.defineProperty(mesh,'material',{configurable:true,get(){touched=true;return material;}});
      await Promise.resolve();
      Object.defineProperty(mesh,'material',{value:material,writable:true});
      factory.removeTextures(['diffuse::texture01.png']);await removed;
      factory.addTexture('diffuse::texture01.png','/texture04.png');
      factory.refreshMeshTexture(mesh,{render:false});
      const reset=factory.waitForModelTextures(()=>true);
      factory.setTextures(null);await reset;
      callbacks[2].ready(callbacks[2].texture);callbacks[3].error(new Error('Fixture stale texture'));
      T.TextureLoader.prototype.load=original;
      mesh.material.dispose();mesh.geometry.dispose();
      return {deferred,ready,touched,requests:callbacks.length};
    }''')
    assert result == {'deferred': True, 'ready': True, 'touched': False, 'requests': 4}


def test_settings_wait_for_saved_preference_and_preserve_changes_during_load(module_page):
    result = module_page.evaluate("""async () => {
      document.body.innerHTML = `<button id="settings-btn"></button>
        <div id="settings-backdrop"><section id="settings-dialog">
          <button id="settings-close"></button><input id="settings-auto-restore" type="checkbox">
          <input id="settings-auto-load-weight" type="checkbox">
          <input id="settings-auto-load-rig" type="checkbox">
          <input id="settings-auto-load-animation" type="checkbox">
          <button id="settings-done"></button></section></div>`;
      let resolveRead;
      let resolveSaved;
      const saved = new Promise(resolve => {resolveSaved = resolve;});
      const writes = [];
      window.pywebview = {api:{
        get_viewer_preferences: () => new Promise(resolve => {resolveRead = resolve;}),
        set_viewer_preferences: async changes => {
          writes.push(changes);
          if (writes.length === 3) resolveSaved();
          return {value:changes};
        },
      }};
      const settings = await import('./js/ui/settings.js');
      const persistence = settings.initSettingsDialog();
      let checked = false;
      const reading = settings.shouldAutoRestoreMissingAssetParts().then(value => {checked = true; return value;});
      let rigChecked = false;
      const rigReading = settings.getAutoLoadSections().then(value => {rigChecked = true; return value;});
      await Promise.resolve();
      const waiting = !checked && !rigChecked;
      const input = document.getElementById('settings-auto-restore');
      input.checked = true;
      input.dispatchEvent(new Event('change'));
      resolveRead({value:{autoRestoreMissingAssetParts:false, grid:false}});
      await persistence.ready;
      const enabled = await reading;
      const rigDefault = await rigReading;
      const rigInput = document.getElementById('settings-auto-load-rig');
      rigInput.checked = true;
      rigInput.dispatchEvent(new Event('change'));
      const rigEnabled = await settings.getAutoLoadSections();
      input.checked = false;
      input.dispatchEvent(new Event('change'));
      const disabled = await settings.shouldAutoRestoreMissingAssetParts();
      await saved;
      return {waiting, enabled, disabled, rigDefault, rigEnabled, checked:input.checked, writes};
    }""")
    assert result == {
        'waiting': True, 'enabled': True, 'disabled': False, 'checked': False,
        'rigDefault': {'weight': False, 'rig': False, 'animation': False},
        'rigEnabled': {'weight': False, 'rig': True, 'animation': False},
        'writes': [{'autoRestoreMissingAssetParts': True}, {'autoLoadRig': True},
                   {'autoRestoreMissingAssetParts': False}],
    }


def _prepare_rig_overlay(page, orthographic=False):
    page.evaluate("""async orthographic => {
      const THREE = await import('three/webgpu');
      const overlay = await import('./js/scene/rig-overlay-controller.js');
      const canvas = document.createElement('canvas');
      canvas.style.cssText = 'width:800px;height:600px';
      document.body.appendChild(canvas);
      const captured = new Set();
      canvas.setPointerCapture = id => captured.add(id);
      canvas.hasPointerCapture = id => captured.has(id);
      canvas.releasePointerCapture = id => captured.delete(id);
      const camera = orthographic ? new THREE.OrthographicCamera(-2,2,1.5,-1.5,0.1,100)
        : new THREE.PerspectiveCamera(50, 4/3, 0.1, 100);
      camera.position.z = 5; camera.updateMatrixWorld();
      const scene = new THREE.Scene(), mesh = new THREE.Object3D();
      scene.add(mesh);
      const positions = {chest:[0,0.6,0], pelvis:[0,-0.4,0], neck:[0,0.8,0], head:[0,1,0],
        leftShoulder:[-0.35,0.6,0], leftElbow:[-0.6,0.3,0], leftHand:[-0.9,0,0],
        rightShoulder:[0.35,0.6,0], rightElbow:[0.6,0.3,0], rightHand:[0.9,0,0],
        leftHip:[-0.2,-0.4,0], leftKnee:[-0.2,-0.8,0], leftFoot:[-0.2,-1.2,0],
        rightHip:[0.2,-0.4,0], rightKnee:[0.2,-0.8,0], rightFoot:[0.2,-1.2,0]};
      const rig = {available:true, accepted:true, source:'humanoid_control_rig',
        controls:Object.fromEntries(Object.entries(positions).map(([key,position]) => [key,{position}]))};
      const joints = [0,1,2].map(jointId => ({jointId, restCenter:[jointId*0.5,0,0], restPivot:[jointId*0.5,0,0]}));
      const snapshot = {selectedJointId:1, rotationSnapDegrees:15, jointPickIntent:null,
        model:{key:'model-01', structureRevision:1, joints, humanoidControlRig:rig,
          components:[{rootId:0,nodeIds:[0,1,2]}], forestEdges:[{jointA:0,jointB:1},{jointA:1,jointB:2}]},
        ik:{enabled:false, available:true, controlKeys:['leftShoulder','leftElbow','leftHand']},
        humanoidRigEdit:{editing:false, controls:structuredClone(rig.controls), mappedJointIdByControl:{}}};
      const arcball = Object.assign(new THREE.EventDispatcher(), {enabled:true,
        leftRotation:true, unsetMouseAction(){this.leftRotation=false;}, setMouseAction(){this.leftRotation=true;}});
      const calls = {rotations:[], solves:[], finished:[], carries:[], drafts:[], picks:[], surfaces:[], unavailable:0};
      const ctx = window.__overlay = {THREE, overlay, canvas, camera, scene, mesh, snapshot, arcball, captured, calls,
        frameReads:0, frames:new Map(joints.map(joint => [joint.jointId,{pivot:[...joint.restPivot],
          gizmoRotation:[0,0,0,1], parentRotation:[0,0,0,1], restRotation:[0,0,0,1]}]))};
      ctx.notify = () => window.dispatchEvent(new CustomEvent('mod-viewer-model-rig-changed',{detail:ctx.snapshot}));
      ctx.pointer = (type, id, x, y, button=0, extra={}) => canvas.dispatchEvent(new PointerEvent(type,
        {pointerId:id, clientX:x, clientY:y, button, bubbles:true, cancelable:true, ...extra}));
      ctx.screen = point => overlay.projectRigPointToClient({point,camera,canvas,worldMatrix:ctx.controller.group.matrixWorld});
      ctx.controller = overlay.createRigOverlayController({scene,camera,canvas,arcballControls:arcball,
        getMeshes:()=>[mesh], getRigState:()=>ctx.snapshot, getHumanoidRigEditSnapshot:()=>ctx.snapshot.humanoidRigEdit,
        getRigJointPoseFrame:id=>{ctx.frameReads++; return ctx.frames.get(id);},
        setRigJointRotation:(id,q,options)=>calls.rotations.push({id,q:q.toArray(),options}),
        solveRigIkTarget:(target,options)=>{calls.solves.push({target,options});
          ctx.snapshot.model.humanoidControlRig.controls[ctx.snapshot.ik.controlKeys[2]].position=[...target]; ctx.notify();},
        finishRigJointPose:id=>calls.finished.push(id), onRigJointPicked:id=>calls.picks.push(id),
        onRigSurfacePickRequested:point=>calls.surfaces.push(point),
        onTransformControlsUnavailable:()=>calls.unavailable++,
        beginHumanoidControlCarry:key=>{calls.carries.push('begin'); ctx.snapshot.humanoidRigEdit.carryingControlKey=key; ctx.notify(); return true;},
        finishHumanoidControlCarry:()=>{calls.carries.push('finish'); ctx.snapshot.humanoidRigEdit.carryingControlKey=null; ctx.notify();},
        cancelHumanoidControlCarry:()=>{calls.carries.push('cancel'); ctx.snapshot.humanoidRigEdit.carryingControlKey=null; ctx.notify();},
        updateHumanoidControlDraft:(key,point,options)=>{calls.drafts.push({key,point,options});
          ctx.snapshot.humanoidRigEdit.controls[key].position=point;},
      });
      ctx.controller.refresh();
    }""", orthographic)


def test_rig_overlay_pose_edit_and_disposal_restore_interaction_ownership(module_page):
    _prepare_rig_overlay(module_page)
    result = module_page.evaluate("""async () => {
      const ctx = window.__overlay, {controller,snapshot,arcball,canvas,calls} = ctx;
      const controls = await controller.ensureTransformControls();
      ctx.pointer('pointerdown',7,400,300);
      controls.dragging=true;
      const blocked = !arcball.enabled && ctx.overlay.isRigTransformInteractionActive();
      snapshot.humanoidRigEdit.editing=true; ctx.notify();
      const editRestored = arcball.enabled && !ctx.overlay.isRigTransformInteractionActive()
        && !controller.getDebugState().controlsAttached && ctx.captured.size===0;
      const point = ctx.screen(snapshot.humanoidRigEdit.controls.leftHand.position);
      ctx.pointer('pointerdown',11,point.x,point.y);
      const carrying = controller.getDebugState().carryingControlKey==='leftHand'
        && !arcball.leftRotation && ctx.captured.has(11);
      controller.dispose(); controller.dispose();
      ctx.pointer('pointermove',11,point.x+20,point.y);
      return {blocked,editRestored,carrying, enabled:arcball.enabled,leftRotation:arcball.leftRotation,
        captures:ctx.captured.size,cursor:canvas.style.cursor,carries:calls.carries,
        noDraftAfterDispose:calls.drafts.length===0,
        removed:controller.group.parent===null, interaction:ctx.overlay.isRigTransformInteractionActive()};
    }""")
    assert result == {'blocked':True,'editRestored':True,'carrying':True,'enabled':True,'leftRotation':True,
                      'captures':0,'cursor':'','carries':['begin','cancel'],'noDraftAfterDispose':True,
                      'removed':True,'interaction':False}


def test_rig_overlay_joint_pick_uses_own_pointer_and_releases_capture_on_exit(module_page):
    _prepare_rig_overlay(module_page)
    result = module_page.evaluate("""async () => {
      const ctx = window.__overlay; await ctx.controller.ensureTransformControls();
      ctx.snapshot.jointPickIntent={kind:'select'}; ctx.notify();
      const p = ctx.screen([0.5,0,0]);
      ctx.pointer('pointerdown',11,p.x,p.y);
      ctx.pointer('pointerup',22,p.x,p.y);
      const foreignIgnored = ctx.calls.picks.length===0 && ctx.captured.has(11);
      ctx.pointer('pointerup',11,p.x,p.y);
      ctx.pointer('pointerdown',33,p.x,p.y);
      ctx.snapshot.jointPickIntent=null; ctx.notify();
      const released = ctx.captured.size===0;
      ctx.controller.dispose();
      return {foreignIgnored,released,picks:ctx.calls.picks,surfaces:ctx.calls.surfaces.length};
    }""")
    assert result == {'foreignIgnored':True,'released':True,'picks':[1],'surfaces':0}


def test_rig_overlay_pick_and_control_carry_preserve_navigation_and_magnetic_exclusions(module_page):
    _prepare_rig_overlay(module_page)
    result = module_page.evaluate("""async () => {
      const ctx=window.__overlay, {controller,snapshot,calls}=ctx;
      await controller.ensureTransformControls();
      snapshot.jointPickIntent={kind:'select'}; ctx.notify();
      const joint=ctx.screen([0.5,0,0]);
      ctx.pointer('pointermove',11,joint.x,joint.y);
      const acquired=controller.getDebugState().hoveredJointId===1;
      ctx.pointer('pointermove',11,joint.x+10,joint.y);
      const retained=controller.getDebugState().hoveredJointId===1;
      ctx.pointer('pointermove',11,joint.x+14,joint.y);
      const released=controller.getDebugState().hoveredJointId===null;
      ctx.pointer('pointerdown',11,joint.x,joint.y,0,{altKey:true});
      const altFree=ctx.captured.size===0;
      ctx.pointer('pointerdown',11,20,20); ctx.pointer('pointerup',11,20,20);
      ctx.pointer('pointerdown',11,joint.x,joint.y); ctx.pointer('pointerup',11,joint.x+5,joint.y);
      const surfaceOnly=calls.surfaces.length===1 && calls.picks.length===0;
      snapshot.jointPickIntent=null; snapshot.humanoidRigEdit.editing=true;
      snapshot.humanoidRigEdit.mappedJointIdByControl={leftShoulder:0,leftHand:2}; ctx.notify();
      const hand=ctx.screen(snapshot.humanoidRigEdit.controls.leftHand.position);
      ctx.pointer('pointerdown',11,hand.x,hand.y); ctx.pointer('pointerup',11,hand.x,hand.y);
      const carrySurvivesRelease=controller.getDebugState().carryingControlKey==='leftHand' && ctx.captured.size===0;
      const excluded=ctx.screen([0,0,0]); ctx.pointer('pointermove',11,excluded.x,excluded.y);
      const otherMappingExcluded=calls.drafts.at(-1).options.candidateJointId!==0;
      const mappedDistance=calls.drafts.at(-1).options.mappedDistance;
      ctx.pointer('pointermove',11,joint.x,joint.y);
      const nearest=calls.drafts.at(-1).options;
      const beforeNavigation=calls.drafts.length;
      ctx.pointer('pointerdown',22,joint.x,joint.y,2);
      ctx.camera.position.x+=0.1; ctx.camera.updateMatrixWorld(); ctx.arcball.dispatchEvent({type:'change'});
      ctx.pointer('pointermove',11,joint.x+10,joint.y,0,{buttons:2});
      const navigationFree=calls.drafts.length===beforeNavigation && ctx.arcball.enabled;
      ctx.pointer('pointerup',22,joint.x+10,joint.y,2);
      ctx.pointer('pointerdown',11,joint.x+10,joint.y);
      const finished=ctx.arcball.leftRotation && controller.getDebugState().carryingControlKey===null;
      const next=ctx.screen(snapshot.humanoidRigEdit.controls.leftHand.position);
      ctx.pointer('pointerdown',11,next.x,next.y);
      document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',cancelable:true}));
      const cancelled=ctx.arcball.leftRotation && ctx.captured.size===0 && controller.getDebugState().carryingControlKey===null;
      controller.dispose();
      return {acquired,retained,released,altFree,surfaceOnly,carrySurvivesRelease,otherMappingExcluded,
        mappedDistanceFinite:Number.isFinite(mappedDistance),magneticJoint:nearest.candidateJointId,
        magneticDistance:nearest.candidateDistance,navigationFree,finished,cancelled,carries:calls.carries};
    }""")
    assert all(result[key] for key in ('acquired','retained','released','altFree','surfaceOnly',
                                     'carrySurvivesRelease','otherMappingExcluded','mappedDistanceFinite',
                                     'navigationFree','finished','cancelled')), result
    assert result['magneticJoint'] == 1
    assert result['magneticDistance'] == pytest.approx(0)
    assert result['carries'] == ['begin','finish','begin','cancel']


@pytest.mark.parametrize('orthographic', [False, True])
def test_rig_overlay_bulk_pose_updates_do_not_select_joint_zero(module_page, orthographic):
    _prepare_rig_overlay(module_page, orthographic)
    result = module_page.evaluate("""() => {
      const ctx=window.__overlay, {controller,snapshot}=ctx;
      snapshot.selectedJointId=null; ctx.notify();
      window.dispatchEvent(new CustomEvent('mod-viewer-model-rig-pose-changed',
        {detail:{jointId:null,jointIds:[0,1]}}));
      window.dispatchEvent(new CustomEvent('mod-viewer-model-rig-pose-changed',
        {detail:{jointId:null,jointIds:[0,1]}}));
      const state=controller.getDebugState();
      controller.dispose();
      return state.selectedJointIndicatorVisible;
    }""")
    assert result is False


@pytest.mark.parametrize('orthographic', [False, True])
def test_rig_overlay_projection_and_pick_ties_are_deterministic(module_page, orthographic):
    _prepare_rig_overlay(module_page, orthographic)
    result = module_page.evaluate("""async () => {
      const ctx=window.__overlay; await ctx.controller.ensureTransformControls();
      const params={camera:ctx.camera,canvas:ctx.canvas,worldMatrix:ctx.controller.group.matrixWorld};
      const pointer=ctx.screen([0,0,0]);
      const ties=ctx.overlay.findNearestRigJoint({...params,pointer,candidates:[
        {jointId:2,pivot:[0,0,0]},{jointId:1,pivot:[0,0,0]}]});
      const depth=ctx.overlay.findNearestRigJoint({...params,pointer,candidates:[
        {jointId:1,pivot:[0,0,0]},{jointId:5,pivot:[0,0,0.5]}]});
      const control=ctx.overlay.findNearestHumanoidControl({...params,pointer,controls:{
        control02:[0,0,0],control01:[0,0,0]}});
      const clipped=ctx.overlay.projectRigPointToClient({...params,point:[0,0,6]})===null;
      const outside=ctx.overlay.findNearestRigJoint({...params,pointer:{x:-100,y:-100},
        candidates:[{jointId:0,pivot:[0,0,0]}]})===null;
      ctx.controller.dispose();
      return {tie:ties.jointId,ordered:ties.candidates.map(item=>item.jointId),depth:depth.jointId,
        control:control.key,clipped,outside};
    }""")
    assert result == {'tie':1,'ordered':[1,2],'depth':5,'control':'control01','clipped':True,'outside':True}


def test_rig_overlay_fk_ik_gestures_keep_proxy_ownership_and_finalize_once(module_page):
    _prepare_rig_overlay(module_page)
    result = module_page.evaluate("""async () => {
      const ctx=window.__overlay, {THREE,controller,snapshot,calls,frames}=ctx;
      const controls=await controller.ensureTransformControls();
      const parent=new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1,0,0),0.3);
      const rest=new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0,1,0),0.2);
      const delta=new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0,0,1),0.4);
      frames.get(1).parentRotation=parent.toArray(); frames.get(1).restRotation=rest.toArray(); ctx.notify();
      ctx.pointer('pointerdown',11,400,300);
      controls.dragging=true;
      ctx.pointer('pointerup',22,400,300);
      const foreignIgnored=controls.dragging && !ctx.arcball.enabled && ctx.captured.has(11);
      controls.object.quaternion.copy(parent).multiply(delta).multiply(rest);
      const owned=controls.object.quaternion.clone();
      controls.dispatchEvent({type:'objectChange'});
      window.dispatchEvent(new CustomEvent('mod-viewer-model-rig-pose-changed',{detail:{jointId:1}}));
      ctx.notify();
      const preserved=controls.object.quaternion.angleTo(owned)<1e-6;
      const converted=new THREE.Quaternion(...calls.rotations[0].q).angleTo(delta)<1e-6;
      const snap=controls.rotationSnap;
      controls.dragging=false;
      controls.dispatchEvent({type:'dragging-changed',value:false});
      ctx.pointer('pointerup',11,400,300);
      const releaseDeferred=ctx.overlay.isRigTransformInteractionActive();
      snapshot.ik.enabled=true; snapshot.selectedJointId=null; ctx.notify();
      controls.dragging=true;
      await Promise.resolve();
      const newerProtected=ctx.overlay.isRigTransformInteractionActive();
      const target=[-0.8,0.1,0.05]; controls.object.position.set(...target);
      controls.dispatchEvent({type:'objectChange'});
      const ikOwned=controls.object.position.toArray();
      controls.dragging=false;
      controls.dispatchEvent({type:'dragging-changed',value:false});
      await Promise.resolve();
      const endpoint=controls.object.position.toArray();
      const finished={fk:[...calls.finished], ik:calls.solves.map(call=>call.options.dragging)};
      const restored=ctx.arcball.enabled && !ctx.overlay.isRigTransformInteractionActive();
      snapshot.ik.enabled=false; snapshot.selectedJointId=1; ctx.notify();
      ctx.pointer('pointerdown',33,400,300); controls.dragging=true;
      ctx.pointer('pointercancel',33,400,300); await Promise.resolve();
      const cancelled=!controls.dragging && ctx.arcball.enabled && !ctx.overlay.isRigTransformInteractionActive()
        && !ctx.captured.has(33) && calls.finished.length===2;
      controller.dispose();
      return {preserved,converted,snap,releaseDeferred,newerProtected,ikOwned,endpoint,finished,restored,foreignIgnored,cancelled};
    }""")
    assert result['preserved'] and result['converted'] and result['foreignIgnored'] and result['cancelled']
    assert result['snap'] == pytest.approx(0.2617993877991494)
    assert result['releaseDeferred'] and result['newerProtected'] and result['restored']
    assert result['ikOwned'] == result['endpoint'] == [-0.8, 0.1, 0.05]
    assert result['finished'] == {'fk':[1], 'ik':[True,False]}


@pytest.mark.parametrize('orthographic', [False, True])
def test_rig_overlay_reuses_visible_geometry_and_keeps_scaled_marker_sizes(module_page, orthographic):
    _prepare_rig_overlay(module_page, orthographic)
    result = module_page.evaluate("""async () => {
      const ctx=window.__overlay, {THREE,controller,snapshot,mesh}=ctx;
      await controller.ensureTransformControls();
      const find=name=>controller.group.getObjectByName(name);
      const lines=controller.group.children[0].children.find(item=>item.isLineSegments);
      const marker=find('viewer-inferred-rig-model-joint-markers');
      const materials=()=>controller.group.children.find(item=>item.name==='viewer-humanoid-control-rig-overlay')
        .children.filter(item=>item.isSprite).map(item=>item.material.uuid);
      const original={geometry:lines.geometry.uuid,materials:JSON.stringify(materials())};
      ctx.frameReads=0;
      window.dispatchEvent(new CustomEvent('mod-viewer-model-rig-pose-changed',{detail:{jointId:1}}));
      const reads=ctx.frameReads;
      const color=new THREE.Color(); marker.getColorAt(0,color);
      const defaultColor=color.toArray();
      snapshot.humanoidRigEdit.editing=true; ctx.notify();
      const reused=lines.geometry.uuid===original.geometry && JSON.stringify(materials())===original.materials;
      snapshot.humanoidRigEdit.candidateJointId=0; ctx.notify();
      marker.getColorAt(0,color); const candidateColor=color.toArray();
      snapshot.humanoidRigEdit.candidateJointId=null;
      const widths=[];
      for(const modelScale of [1,3]) {
        mesh.scale.setScalar(modelScale);
        window.dispatchEvent(new CustomEvent('mod-viewer-model-transform-changed'));
        const sprite=find('viewer-humanoid-point-leftHand');
        const left=sprite.position.clone(), right=sprite.position.clone();
        left.x-=sprite.scale.x/2; right.x+=sprite.scale.x/2;
        widths.push(Math.abs(ctx.screen(right).x-ctx.screen(left).x));
      }
      const pointObjects=[]; controller.group.traverse(item=>{if(item.isPoints)pointObjects.push(item);});
      snapshot.model={...snapshot.model,key:'model-02',joints:snapshot.model.joints.map(joint=>
        ({...joint,restPivot:[joint.jointId,0,0]}))};
      ctx.notify();
      const changedModelRebuilt=controller.getDebugState().rebuildCount===2;
      controller.dispose();
      return {reused,widths,defaultColor,candidateColor,reads,pointObjects:pointObjects.length,changedModelRebuilt};
    }""")
    assert result['reused'] and result['changedModelRebuilt']
    assert result['widths'] == pytest.approx([10,10])
    assert result['defaultColor'] == pytest.approx([0.29,0.42,0.5])
    assert result['candidateColor'] == pytest.approx([1,0.78,0.08])
    assert result['reads'] <= 4
    assert result['pointObjects'] == 1


@pytest.mark.parametrize('interrupt', ['edit', 'dispose', 'failure'])
def test_rig_overlay_lazy_controls_ignore_interrupted_load_then_recover(module_page, interrupt):
    routes = []
    module_page.route('**/TransformControls.js', lambda route: routes.append(route))
    with module_page.expect_request('**/TransformControls.js'):
        _prepare_rig_overlay(module_page)
    module_page.evaluate("""interrupt => {
      const ctx=window.__overlay;
      ctx.pending=ctx.controller.ensureTransformControls();
      if (interrupt==='dispose') ctx.controller.dispose();
      else if (interrupt==='edit') {ctx.snapshot.humanoidRigEdit.editing=true; ctx.notify();}
    }""", interrupt)
    assert len(routes) == 1
    if interrupt == 'failure':
        routes[0].abort()
    else:
        routes[0].continue_()
    result = module_page.evaluate("""async interrupt => {
      const ctx=window.__overlay;
      const pending=await ctx.pending;
      const skipped=pending===null && !ctx.controller.getDebugState().controlsCreated;
      let recovered=true;
      if(interrupt==='edit') {
        ctx.snapshot.humanoidRigEdit.editing=false; ctx.notify();
        recovered=!!(await ctx.controller.ensureTransformControls());
      }
      const unavailable=ctx.calls.unavailable;
      ctx.controller.dispose();
      return {skipped,recovered,unavailable};
    }""", interrupt)
    assert result == {'skipped':True,'recovered':True,'unavailable':int(interrupt == 'failure')}


def test_rig_overlay_picking_follows_runtime_fk_ik_and_reset(module_page):
    _prepare_rig_overlay(module_page)
    result = module_page.evaluate("""async () => {
      const ctx=window.__overlay, {THREE,controller}=ctx;
      const {createRigPoseRuntime}=await import('./js/weight-rig/rig-pose-runtime.js');
      const binding=await import('./js/weight-rig/humanoid-rig-binding.js');
      const ik=await import('./js/weight-rig/humanoid-rig-ik.js');
      const deformation=await import('./js/weight-rig/weight-deformation.js');
      const controlRig=structuredClone(ctx.snapshot.model.humanoidControlRig);
      const keys=['leftShoulder','leftElbow','leftHand'], sourceKey='stream-01.buf';
      const joints=keys.map((key,jointId)=>({jointId,signature:`joint-${jointId}`,
        restPivot:[...controlRig.controls[key].position],
        restCenter:controlRig.controls[key].position.map((v,i)=>v+(i===2?0.05:0)),
        members:[{sourceKey,boneId:jointId}]}));
      const component={componentId:0,rootId:0,nodeIds:[0,1,2],parentById:{0:null,1:0,2:1},
        childrenById:{0:[1],1:[2],2:[]}};
      const source={sourceKey,boneIds:[0,1,2],poseRotationByBoneId:new Map(),
        inferredForest:{components:[component],componentByBoneId:{0:0,1:0,2:0}}};
      const rig={joints,components:[component],componentByJointId:new Map([[0,0],[1,0],[2,0]]),
        inferredForest:{components:[component]},sourceRigs:[source],structureRevision:2,
        edges:[{jointA:0,jointB:1},{jointA:1,jointB:2}],
        centerByJointId:new Map(joints.map(j=>[j.jointId,j.restCenter])),
        jointPivotByJointId:new Map(joints.map(j=>[j.jointId,j.restPivot])),
        restFrameByJointId:new Map(joints.map(j=>[j.jointId,new THREE.Quaternion()])),
        poseRotationByJointId:new Map(),poseTransforms:new Map(),poseRotations:new Map(),
        poseTransformCache:new Map(),
        sourceTransformAliases:new Map(),sourceRotationAliases:new Map(),
        poseActiveVerticesByMesh:new Map(),poseSourceBoneIdsByMesh:new Map(),poseAffectedJointIds:new Set(),
        humanoidControlRig:controlRig};
      rig.defaultComponents=[component]; rig.defaultComponentByJointId=new Map(rig.componentByJointId);
      rig.defaultJointPivotByJointId=new Map(rig.jointPivotByJointId);
      rig.defaultRestFrameByJointId=new Map(rig.restFrameByJointId);
      rig.defaultRestDirectionByJointId=new Map(); rig.defaultRestContinuationChildByJointId=new Map();
      rig.humanoidBinding=binding.buildHumanoidRigBinding({modelRig:rig,controlRig,
        controlMappings:new Map(keys.map((key,jointId)=>[key,{jointId}]))});
      const baseline=new Float32Array(joints.flatMap(j=>j.restPivot));
      const skin={indices:new Uint32Array([0,1,2]),weights:new Float32Array([1,1,1]),influenceCount:1};
      let vertices=new Float32Array(baseline);
      const state={loaded:true,humanoidPose:{},ikEnabled:false,selectedJointId:1,explicitRootSignatures:new Set()};
      const publish=()=>{ctx.snapshot.selectedJointId=state.selectedJointId;
        ctx.snapshot.model={key:'model-01',structureRevision:rig.structureRevision,joints:rig.joints,
          components:rig.components,forestEdges:rig.edges,humanoidControlRig:{...controlRig,
            controls:Object.fromEntries(Object.entries(controlRig.controls).map(([key,control])=>
              [key,{...control,position:state.humanoidPose[key]||control.position}]))}}; ctx.notify();};
      const runtime=createRigPoseRuntime({state,getRig:()=>rig,sourceSkinningRigs:new Map([[sourceKey,source]]),
        skinningRuntime:{applyDeformation:()=>{vertices=deformation.applyWeightedTransformDeformation(
          baseline,skin.indices,skin.weights,1,skin.poseTransforms);return true;},finalizeDeformationGeometry:()=>false},
        physicsRuntime:{forEachRigMesh:(_rig,callback)=>callback(ctx.mesh,skin)},hasActivePhysics:()=>false,
        getModelJointId:(_source,id)=>id,quaternionIsIdentity:q=>Math.abs(q.w)>1-1e-10,
        notifyChanged:publish,notifyPoseChanged:(_source,id)=>window.dispatchEvent(new CustomEvent(
          'mod-viewer-model-rig-pose-changed',{detail:{jointId:id}})),requestRender:()=>{},
        cloneForest:structuredClone,invalidateShadow:()=>{},getPrimaryLimb:()=>({available:true,role:'left_arm',keys}),
        solveControlIk:ik.solveHumanoidControlIk,mergeLimbPose:ik.mergeHumanoidLimbPose});
      ctx.frames={get:id=>runtime.getFrame(id)};
      publish(); await controller.ensureTransformControls();
      const close=(a,b)=>a.every((v,i)=>Math.abs(v-b[i])<1e-5);
      const inspect=()=>{
        ctx.snapshot.jointPickIntent={type:'selected-joint'}; publish();
        const markers=controller.group.getObjectByName('viewer-inferred-rig-model-joint-markers');
        const matrix=new THREE.Matrix4();
        return joints.every(j=>{const frame=runtime.getFrame(j.jointId); markers.getMatrixAt(j.jointId,matrix);
          const transformedCenter=new THREE.Vector3(...j.restCenter).applyMatrix4(
            rig.poseTransforms.get(j.jointId)||new THREE.Matrix4()).toArray();
          const parent=new THREE.Quaternion(...frame.parentRotation), local=rig.poseRotationByJointId.get(j.jointId)||new THREE.Quaternion();
          const recovered=parent.multiply(local).multiply(new THREE.Quaternion(...frame.restRotation));
          return close(frame.pivot,[...vertices.slice(j.jointId*3,j.jointId*3+3)])
            && close(frame.center,transformedCenter) && close(new THREE.Vector3().setFromMatrixPosition(matrix).toArray(),frame.pivot)
            && recovered.angleTo(new THREE.Quaternion(...frame.gizmoRotation))<1e-5;});
      };
      const before=baseline.slice(6,9);
      const fkApplied=runtime.setRotation(1,new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0,0,1),-0.7),{dragging:true});
      const fkFollows=inspect(), fkMoved=!close([...vertices.slice(6,9)],[...before]);
      ctx.snapshot.jointPickIntent=null; publish(); state.ikEnabled=true;
      const target=[...controlRig.controls.leftHand.position]; target[1]+=0.25;target[2]+=0.05;
      const solved=runtime.solveTarget(target);
      const ikFollows=inspect(),ikMoved=!close([...vertices.slice(6,9)],[...before]);
      const hand=ctx.screen(runtime.getFrame(2).pivot);
      ctx.pointer('pointermove',11,hand.x,hand.y);
      const raisedHover=controller.getDebugState().hoveredJointId===2;
      ctx.pointer('pointerdown',11,hand.x,hand.y);ctx.pointer('pointerup',11,hand.x,hand.y);
      const old=ctx.screen(before);ctx.pointer('pointermove',11,old.x,old.y);
      const staleMiss=controller.getDebugState().hoveredJointId!==2;
      const reset=runtime.resetPose(); publish();
      const resetFollows=inspect(),restored=close([...vertices],[...baseline]);
      controller.dispose();
      return {fkApplied,fkFollows,fkMoved,ikApplied:solved.applied,ikFollows,ikMoved,raisedHover,staleMiss,
        picked:ctx.calls.picks,reset,resetFollows,restored,authoredUnchanged:close([...baseline],joints.flatMap(j=>j.restPivot))};
    }""")
    assert result.pop('picked') == [2]
    assert all(result.values()), result


def _stub_mesh_scene(page):
    page.route('**/js/panels/health-report.js', lambda route: route.fulfill(
        content_type='text/javascript', body='export function setHealthReport() {}\nexport function refreshHealthReport() {}'))
    page.route('**/js/scene/scene.js', lambda route: route.fulfill(
        content_type='text/javascript', body="""
export const scene = {};
export function invalidateCharacterShadowGeometry() {}
export function invalidateCharacterShadowVisibility() {}
export function forgetModelMeshes() {}
export function resetCharacterShadows() {}
export function resetModelOrientation() {}
export function setBloomSuppressedByWireframe() {}
"""))


def test_control_replay_and_refresh_preserve_legal_live_values(module_page):
    result = module_page.evaluate("""async () => {
      const state = await import('./js/editing/control-state.js');
      state.resetControlState();
      const condition = (variable, value) => [[{var: variable, value, negate: false}]];
      const controls = {toggles: {key01: {vars: [{var: 'input01', values: ['0', '1']}]}}};
      const rules = [
        {var: 'derived01', value: '1', conditions: condition('input01', '1')},
        {var: 'derived02', value: '1', conditions: condition('derived01', '1')},
      ];
      state.setControlStateRules(rules, {input01: '0', derived01: '0', derived02: '0'}, controls);
      state.setControlValue('input01', '1');
      state.replayControlStateRules();
      const visible = state.dnfSatisfied(condition('derived02', '1'));
      state.reconcileControlState(rules, {input01: '0', derived01: '0', derived02: '0'}, controls);
      const preserved = state.getControlValue('input01');
      controls.toggles.key01.vars[0].values = ['0'];
      state.reconcileControlState([], {input01: '0'}, controls);
      return {visible, preserved, final: state.getControlState()};
    }""")
    assert result == {'visible': True, 'preserved': '1', 'final': {'input01': '0'}}


def test_loose_partition_merge_and_cleanup_preserve_authored_triangle_identity(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three/webgpu');
      const parts = await import('./js/mesh/loose-parts.js');
      const create = () => {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.Float32BufferAttribute([
          0,0,0, 1,0,0, 0,1,0, 4,0,0, 5,0,0, 4,1,0, 8,0,0, 9,0,0, 8,1,0], 3));
        geometry.setIndex([0,1,2,3,4,5,6,7,8]);
        return new THREE.Mesh(geometry, new THREE.MeshBasicNodeMaterial());
      };
      const source = create(), sibling = create();
      const position = source.geometry.attributes.position;
      const index = source.geometry.index;
      const originalRange = {...source.geometry.drawRange};
      const partition = parts.separateLooseParts(source);
      const other = parts.separateLooseParts(sibling);
      partition[0].userData.loosePartLabel = 'part-01';
      partition[0].visible = false;
      partition[0].userData.manualVisible = false;
      partition[0].position.set(1, 2, 3);
      const snapshot = parts.snapshotLooseParts(source);
      const initial = partition.map(part => part.userData.loosePartTriangles);
      const shared = partition.every(part => part.geometry.attributes.position === position && part.material === source.material);
      const crossSource = parts.canMergeLooseParts([partition[0], other[0]]);
      parts.mergeLooseParts([partition[2], partition[0]]);
      const merged = parts.getLooseParts(source).map(part => part.userData.loosePartTriangles);
      parts.restoreLooseParts(source, snapshot);
      const restoredParts = parts.getLooseParts(source);
      const restoredSnapshot = JSON.stringify(parts.snapshotLooseParts(source)) === JSON.stringify(snapshot);
      const restoredShared = restoredParts.every(part => part.geometry.attributes.position === position && part.material === source.material);
      parts.clearLooseParts(source);
      parts.clearLooseParts(sibling);
      return {initial, shared, crossSource, merged, restoredSnapshot, restoredShared, clean: parts.getLooseParts(source).length === 0,
        restored: source.geometry.index === index && source.geometry.drawRange.count === originalRange.count};
    }""")
    assert result['initial'] == [[0], [1], [2]]
    assert result['shared'] and result['restored'] and result['clean']
    assert result['restoredSnapshot'] and result['restoredShared']
    assert result['crossSource'] is False
    assert sorted(result['merged']) == [[0, 2], [1]]


@pytest.mark.parametrize('scenario,expected', [
    ('empty_gap', False), ('empty_corner', False), ('enclosing', True),
    ('crossing_edge', True), ('unsampled_triangle', True), ('draw_range', False),
    ('nonindexed', True), ('hidden', False), ('degenerate', False),
])
def test_mesh_rectangle_requires_drawn_triangle_intersection(module_page, scenario, expected):
    result = module_page.evaluate('''async scenario => {
      const THREE = await import('three/webgpu');
      const picking = await import('./js/scene/model-picking.js');
      const center = [-0.8,-0.8,0, 0.8,-0.8,0, 0,0.8,0];
      const outside = [-0.9,-0.2,0, -0.6,-0.2,0, -0.9,0.2,0];
      const fixtures = {
        empty_gap: [...outside, 0.6,-0.2,0, 0.9,-0.2,0, 0.9,0.2,0],
        empty_corner: [-0.8,-0.8,0, 0.8,-0.8,0, -0.8,0.8,0],
        enclosing: center,
        crossing_edge: [-0.8,-0.02,0, 0.8,-0.02,0, 0.8,0.02,0],
        draw_range: [...center, ...outside],
        degenerate: [-0.8,-0.8,0, 0.8,0.8,0, 0,0,0],
        unsampled_triangle: Array.from({length:512}, (_, face) => face === 1 ? center : outside).flat(),
      };
      const coordinates = fixtures[scenario] || center;
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute(coordinates, 3));
      if (scenario !== 'nonindexed') geometry.setIndex(Array.from({length:coordinates.length / 3}, (_, i) => i));
      if (scenario === 'draw_range') geometry.setDrawRange(3,3);
      const mesh = new THREE.Mesh(geometry);
      mesh.visible = scenario !== 'hidden';
      mesh.raycast = () => {throw new Error('Rectangle selection must not raycast');};
      const camera = new THREE.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 5; camera.lookAt(0,0,0); camera.updateMatrixWorld(true);
      const canvas = {getBoundingClientRect: () => ({left:100, top:50, width:400, height:400})};
      const selectionRect = scenario === 'empty_corner'
        ? {left:410, top:120, right:430, bottom:140}
        : {left:290, top:240, right:310, bottom:260};
      const options = {mesh, camera, canvas, selectionRect};
      return {hit:picking.meshIntersectsClientRect(options),
        selected:picking.meshesInClientRect({...options, meshes:[mesh]}).includes(mesh)};
    }''', scenario)
    assert result == {'hit': expected, 'selected': expected}


def test_face_rectangle_and_raycast_preserve_draw_range_identity(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three/webgpu');
      const picking = await import('./js/scene/model-picking.js');
      const parts = await import('./js/mesh/loose-parts.js');
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute([
        -0.8,-0.8,0, 0.8,-0.8,0, 0,0.8,0,
        -0.8,-0.8,-1, 0.8,-0.8,-1, 0,0.8,-1,
        -0.8,-0.8,-2, 0.8,-0.8,-2, 0,0.8,-2], 3));
      geometry.setIndex([0,1,2,3,4,5,6,7,8]);
      const material = new THREE.MeshBasicNodeMaterial({side: THREE.DoubleSide});
      const mesh = new THREE.Mesh(geometry, material);
      const camera = new THREE.OrthographicCamera(-2,2,2,-2,0.1,10);
      camera.position.z = 5; camera.lookAt(0,0,0); camera.updateMatrixWorld(true);
      const canvas = {getBoundingClientRect: () => ({left:0, top:0, width:400, height:400})};
      const options = {mesh, camera, canvas, selectionRect:{left:120, top:120, right:280, bottom:280}};
      const through = picking.trianglesInClientRect(options);
      geometry.setDrawRange(3,3);
      const rangedBox = picking.trianglesInClientRect(options);
      const hits = picking.raycastModelHitsAtClientPoint({clientX:200, clientY:200, camera, canvas, meshes:[mesh]});
      const clickFaces = hits.map(hit => picking.authoredTriangleOrdinal(hit.object, hit.faceIndex));
      const outsideRange = [0,2].map(face => picking.authoredTriangleOrdinal(mesh, face));
      geometry.setDrawRange(0,Infinity);
      const split = parts.separateSelectedTriangles(mesh, [0,2]);
      split.selected.geometry.setDrawRange(3,3);
      const partBox = picking.trianglesInClientRect({...options, mesh:split.selected});
      const partHit = picking.raycastModelAtClientPoint({clientX:200, clientY:200, camera, canvas, meshes:[split.selected]});
      const partFace = picking.authoredTriangleOrdinal(partHit.object, partHit.faceIndex);
      parts.clearLooseParts(mesh);
      return {through, rangedBox, clickFaces, outsideRange, partBox, partFace};
    }""")
    assert result == {'through': [0, 1, 2], 'rangedBox': [1], 'clickFaces': [1],
                      'outsideRange': [None, None], 'partBox': [2], 'partFace': 2}


def test_large_face_rectangle_selects_through_without_raycasting(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three/webgpu');
      const {trianglesInClientRect} = await import('./js/scene/model-picking.js');
      const count = 12000;
      const geometry = new THREE.BufferGeometry();
      const positions = new Float32Array(count * 9);
      const indices = new Uint32Array(count * 3);
      for (let face = 0; face < count; face++) {
        positions.set([-0.5,-0.5,0, 0.5,-0.5,0, 0,0.5,0], face * 9);
        indices.set([face * 3, face * 3 + 1, face * 3 + 2], face * 3);
      }
      geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
      geometry.setIndex(new THREE.BufferAttribute(indices, 1));
      const mesh = new THREE.Mesh(geometry);
      mesh.raycast = () => {throw new Error('Rectangle selection must not raycast');};
      const camera = new THREE.OrthographicCamera(-1,1,1,-1,0.1,10);
      camera.position.z = 5; camera.lookAt(0,0,0); camera.updateMatrixWorld(true);
      const selected = trianglesInClientRect({mesh, camera,
        canvas:{getBoundingClientRect:() => ({left:0, top:0, width:400, height:400})},
        selectionRect:{left:0, top:0, right:400, bottom:400}});
      return {count: selected.length, first: selected[0], last: selected.at(-1)};
    }""")
    assert result == {'count': 12000, 'first': 0, 'last': 11999}


def test_bvh_picking_matches_mesh_raycast_through_pose_changes(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three/webgpu');
      const picking = await import('./js/scene/model-picking.js');
      const bvh = await import('./js/scene/mesh-bvh.js');
      let seed = 1234567;
      const random = () => {
        seed = (seed + 0x6d2b79f5) | 0;
        let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
        t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
      };
      const soup = (count) => Float32Array.from({length: count * 9}, () => (random() - 0.5) * 2);
      const canvas = {getBoundingClientRect: () => ({left: 0, top: 0, width: 200, height: 200})};
      const camera = new THREE.PerspectiveCamera(50, 1, 0.1, 50);
      camera.position.set(0.2, 0.1, 4); camera.lookAt(0, 0, 0); camera.updateMatrixWorld(true);
      const points = [];
      for (let x = 20; x < 200; x += 36) for (let y = 20; y < 200; y += 36) points.push([x, y]);

      const mismatches = [];
      let checks = 0;
      let hitCount = 0;
      const compare = (label, mesh) => {
        for (const [x, y] of points) {
          const raycaster = new THREE.Raycaster();
          raycaster.setFromCamera(new THREE.Vector2((x / 200) * 2 - 1, -(y / 200) * 2 + 1), camera);
          const expected = raycaster.intersectObject(mesh, false);
          const options = {clientX: x, clientY: y, canvas, camera, meshes: [mesh]};
          const actual = picking.raycastModelHitsAtClientPoint(options);
          const first = picking.raycastModelAtClientPoint(options);
          checks += 1;
          hitCount += expected.length;
          const same = expected.length === actual.length && expected.every((hit, i) =>
            hit.faceIndex === actual[i].faceIndex
            && Math.abs(hit.distance - actual[i].distance) < 1e-4
            && hit.point.distanceTo(actual[i].point) < 1e-4
            && hit.face.a === actual[i].face.a && hit.face.b === actual[i].face.b && hit.face.c === actual[i].face.c
            && hit.face.normal.distanceTo(actual[i].face.normal) < 1e-4);
          const firstSame = expected.length === 0 ? first === null
            : first?.faceIndex === expected[0].faceIndex && Math.abs(first.distance - expected[0].distance) < 1e-4;
          if (!same || !firstSame) mismatches.push(label + '@' + x + ',' + y);
        }
      };

      const material = (side) => new THREE.MeshBasicNodeMaterial({side});
      const build = (positions, {indexed, side}) => {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
        if (indexed) {
          const count = positions.length / 3;
          geometry.setIndex(new THREE.BufferAttribute(Uint32Array.from({length: count}, (_, i) => (i * 7) % count), 1));
        }
        return new THREE.Mesh(geometry, material(side));
      };

      for (const side of [THREE.FrontSide, THREE.BackSide, THREE.DoubleSide]) {
        for (const indexed of [false, true]) {
          const mesh = build(soup(1500), {indexed, side});
          compare(`soup-side${side}-indexed${indexed}`, mesh);
        }
      }

      const ranged = build(soup(900), {indexed: true, side: THREE.DoubleSide});
      ranged.geometry.setDrawRange(30, 1200);
      compare('draw-range', ranged);
      // A start inside a triangle keeps three's face records (first index at the start).
      ranged.geometry.setDrawRange(31, 1200);
      compare('draw-range-unaligned', ranged);
      ranged.geometry.setDrawRange(0, Infinity);
      compare('draw-range-reset', ranged);

      const moved = build(soup(1200), {indexed: false, side: THREE.DoubleSide});
      moved.scale.set(1, 2, 0.5); moved.rotation.set(0.4, 0.7, 0.1); moved.position.set(0.3, -0.2, 0.1);
      moved.updateMatrixWorld(true);
      compare('transformed', moved);

      // Interleaved positions mutated in place with only the pose epoch advancing,
      // as GPU deformation mirrors do.
      const positions = soup(1000);
      const stride = 6;
      const data = new THREE.InterleavedBuffer(new Float32Array((positions.length / 3) * stride), stride);
      for (let v = 0; v < positions.length / 3; v++) data.array.set(positions.subarray(v * 3, v * 3 + 3), v * stride);
      data.poseEpoch = 0;
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.InterleavedBufferAttribute(data, 3, 0));
      const posed = new THREE.Mesh(geometry, material(THREE.DoubleSide));
      compare('interleaved-initial', posed);
      const builtOnce = bvh.hasBvh(posed);
      for (let step = 1; step <= 3; step++) {
        for (let v = 0; v < positions.length / 3; v++) {
          data.array[v * stride] += (random() - 0.4) * 0.3;
          data.array[v * stride + 1] += (random() - 0.4) * 0.3;
        }
        data.poseEpoch += 1;
        compare('interleaved-pose-' + step, posed);
      }
      // A version bump (CPU edit) is picked up the same way.
      data.array[0] += 0.5; data.needsUpdate = true;
      compare('interleaved-version', posed);
      const settle = () => new Promise((resolve) => setTimeout(resolve, 900));

      // GPU-deformation-style buffers: reading `array` lands a pending pose (counted),
      // `peekArray` does not.
      const gpuLike = (positions) => {
        const data = new THREE.InterleavedBuffer(positions, 3);
        let array = data.array;
        let pending = null;
        const counter = {mirrors: 0};
        data.poseEpoch = 0;
        data.mirroredEpoch = 0;
        Object.defineProperty(data, 'array', {configurable: true,
          get() {
            if (pending) { pending(array); pending = null; counter.mirrors += 1; data.mirroredEpoch = data.poseEpoch; }
            return array;
          },
          set(value) { array = value; }});
        Object.defineProperty(data, 'peekArray', {value: () => array});
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.InterleavedBufferAttribute(data, 3, 0));
        geometry.computeBoundingSphere();
        const mesh = new THREE.Mesh(geometry, material(THREE.DoubleSide));
        const dispatch = (move) => { pending = move; data.poseEpoch += 1; };
        return {mesh, counter, dispatch};
      };
      const shift = (dx, dz = 0) => (array) => {
        for (let i = 0; i < array.length; i += 3) { array[i] += dx; array[i + 2] += dz; }
      };
      const near = gpuLike(Float32Array.from([-3, -3, 1, 3, -3, 1, 3, 3, 1, -3, -3, 1, 3, 3, 1, -3, 3, 1]));
      const behind = gpuLike(soup(800).map((value, i) => (i % 3 === 2 ? value - 3 : value)));
      // Idle prewarm indexes the arrays as they stand and never mirrors a pending pose.
      near.dispatch(shift(0.05));
      behind.dispatch(shift(0.05));
      bvh.prewarmPickingBvh([near.mesh, behind.mesh]);
      await settle();
      const prewarm = {built: [bvh.hasBvh(near.mesh), bvh.hasBvh(behind.mesh)],
        mirrors: [near.counter.mirrors, behind.counter.mirrors]};
      // The nearer hit ends the search before the mesh behind it refits (and mirrors).
      const center = {clientX: 100, clientY: 100, canvas, camera, meshes: [behind.mesh, near.mesh]};
      const nearest = picking.raycastModelAtClientPoint(center);
      const skipped = {object: nearest?.object === near.mesh,
        mirrors: [near.counter.mirrors, behind.counter.mirrors]};
      compare('gpu-near', near.mesh);
      compare('gpu-behind', behind.mesh);

      // Swapping the position attribute (GPU binding or releasing) keeps the tree.
      const swappedTree = bvh.ensureBvh(near.mesh);
      const released = new Float32Array(near.mesh.geometry.attributes.position.array);
      for (let i = 0; i < released.length; i += 3) released[i] -= 0.2;
      near.mesh.geometry.setAttribute('position', new THREE.BufferAttribute(released, 3));
      const adopted = bvh.ensureBvh(near.mesh) === swappedTree;
      compare('gpu-released', near.mesh);

      // Meshes the fast path cannot represent keep three's raycast.
      const own = build(soup(100), {indexed: false, side: THREE.DoubleSide});
      let ownCalls = 0;
      own.raycast = () => { ownCalls += 1; };
      picking.raycastModelHitsAtClientPoint({clientX: 100, clientY: 100, canvas, camera, meshes: [own]});
      const multi = build(soup(100), {indexed: false, side: THREE.DoubleSide});
      multi.material = [material(THREE.DoubleSide)];
      return {checks, hitCount, mismatches, builtOnce, ownCalls, prewarm, skipped, adopted,
        eligible: [bvh.bvhEligible(own), bvh.bvhEligible(multi), bvh.bvhEligible(posed)]};
    }""")
    assert result['mismatches'] == []
    assert result['hitCount'] > 200 and result['checks'] >= 300
    assert result['builtOnce'] is True
    assert result['prewarm'] == {'built': [True, True], 'mirrors': [0, 0]}
    assert result['skipped'] == {'object': True, 'mirrors': [1, 0]}
    assert result['adopted'] is True
    assert result['ownCalls'] == 1
    assert result['eligible'] == [False, False, True]


def test_weight_selection_keeps_equal_bone_ids_scoped_to_exact_sources(module_page):
    result = module_page.evaluate("""async () => {
      const weights = await import('./js/weight-rig/weight-selection.js');
      const selection = weights.normalizeBoneSelection([
        {source: 'folder-01/stream.buf', bone_id_offset: 0, bone_ids: [2, 2, 4]},
        {source: 'folder-02/stream.buf', bone_id_offset: 0, bone_ids: [2]},
        {source: 'folder-01/stream.buf', bone_id_offset: 0, bone_ids: [6]},
      ]);
      const first = [...weights.selectionForSource(selection, 'folder-01/stream.buf|offset=0')];
      const serialized = weights.serializeBoneSelection(selection);
      return {first, serialized, count: weights.selectedBoneCount(selection)};
    }""")
    assert result['first'] == [2, 4, 6]
    assert result['count'] == 4
    assert [entry['source'] for entry in result['serialized']] == ['folder-01/stream.buf', 'folder-02/stream.buf']
    assert [entry['bone_ids'] for entry in result['serialized']] == [[2, 4, 6], [2]]


def test_saved_humanoid_arm_rebinds_after_builder_change_and_deforms_vertices(module_page):
    result = module_page.evaluate("""async () => {
      const humanoid = await import('./js/weight-rig/humanoid-control-rig.js');
      const bindingApi = await import('./js/weight-rig/humanoid-rig-binding.js');
      const ik = await import('./js/weight-rig/humanoid-rig-ik.js');
      const deformation = await import('./js/weight-rig/weight-deformation.js');
      const automatic = humanoid.buildHumanoidControlRig({meshes: [{userData: {
        humanoidRestPositions: new Float32Array([-1,0,0, 1,0,0, 0,2,0, -1,1.5,0, 1,1.5,0]),
      }}]});
      const keys = ['leftShoulder', 'leftElbow', 'leftHand'];
      const positions = ['rightHand', ...keys].map(key => automatic.controls[key].position);
      const model = {joints: positions.map((restPivot, jointId) => ({jointId, restPivot})),
        components: [{rootId: 0, nodeIds: [0], parentById: {0: null}, childrenById: {0: []}},
          {rootId: 1, nodeIds: [1,2,3], parentById: {1: null, 2: 1, 3: 2},
            childrenById: {1: [2], 2: [3], 3: []}}]};
      const baseline = new Float32Array(positions.flat());
      const indices = new Uint32Array([10,11,12,13]);
      const weights = new Float32Array([1,1,1,1]);
      const authored = {indices: [...indices], weights: [...weights]};
      const target = [...positions[3]]; target[1] += 0.1; target[2] += 0.05;
      const rows = [];
      for (const version of [1, 2, humanoid.MODEL_RIG_BUILDER_VERSION - 1, humanoid.MODEL_RIG_BUILDER_VERSION]) {
        const current = version === humanoid.MODEL_RIG_BUILDER_VERSION;
        const saved = {version: humanoid.HUMANOID_CONTROL_RIG_VERSION,
          model_rig_builder_version: version, controls: Object.fromEntries(keys.map((key, index) =>
            [key, {semantic: automatic.controls[key].semantic, joint_id: index + (current ? 1 : 0)}]))};
        const originalSaved = JSON.stringify(saved);
        const mappings = humanoid.resolveHumanoidControlMappings({savedOverrides: saved, modelRig: model});
        const controlRig = humanoid.applyHumanoidControlRigOverrides({automaticRig: automatic,
          savedOverrides: saved, modelRig: model, resolvedMappings: mappings});
        const binding = bindingApi.buildHumanoidRigBinding({controlRig, modelRig: model, controlMappings: mappings});
        const solved = ik.solveHumanoidControlIk({controlRig, role: 'left_arm', target});
        const posedControls = ik.mergeHumanoidLimbPose({}, solved.positions, solved.keys);
        const deform = pose => {
          const driver = bindingApi.buildHumanoidDriverBaseTransforms({binding, controlRig,
            modelRig: model, posedControls: pose});
          const aliases = new Map([...driver.result].map(([id, matrix]) => [id + 10, matrix]));
          return deformation.applyWeightedTransformDeformation(baseline, indices, weights, 1, aliases);
        };
        const posed = deform(posedControls), restored = deform(null);
        const close = (actual, expected) => actual.every((value, i) => Math.abs(value - expected[i]) < 1e-5);
        rows.push({current, mappedIds: [...mappings.values()].map(value => value.jointId),
          rejected: [...mappings.rejectedControlKeys],
          anchors: keys.map(key => binding.diagnostics.bindingsByControl[key].anchorJointId),
          reached: solved.reached, handFollows: close([...posed.slice(9,12)], solved.end),
          handMoved: !close([...posed.slice(9,12)], positions[3]),
          otherHandUnchanged: close([...posed.slice(0,3)], positions[0]),
          restored: close([...restored], [...baseline]), savedUnchanged: JSON.stringify(saved) === originalSaved});
      }
      return {rows, authoredUnchanged: JSON.stringify(authored) ===
        JSON.stringify({indices: [...indices], weights: [...weights]})};
    }""")
    assert result['authoredUnchanged']
    for row in result['rows']:
        assert row['mappedIds'] == ([1, 2, 3] if row['current'] else [])
        assert row['rejected'] == []
        assert row['anchors'] == [1, 2, 3]
        assert all(row[key] for key in ('reached', 'handFollows', 'handMoved',
                                       'otherHandUnchanged', 'restored', 'savedUnchanged'))


@pytest.mark.parametrize(('builder', 'joint_id', 'valid_semantic'), [
    (None, 0, True), (0, 0, True), ('future', 0, True), (True, 0, True),
    (1, -1, True), (1, None, True), (1, '0', True), (1, 0, False),
    ('current', -1, True), ('current', 99, True),
])
def test_invalid_humanoid_mapping_provenance_stays_unbound(module_page, builder, joint_id, valid_semantic):
    result = module_page.evaluate("""async ({builder, jointId, validSemantic}) => {
      const humanoid = await import('./js/weight-rig/humanoid-control-rig.js');
      if (builder === 'current') builder = humanoid.MODEL_RIG_BUILDER_VERSION;
      if (builder === 'future') builder = humanoid.MODEL_RIG_BUILDER_VERSION + 1;
      const semantic = validSemantic ? {sideN: -0.2, height01: 0.7, depthN: 0} : {height01: 0.7};
      const mappings = humanoid.resolveHumanoidControlMappings({
        savedOverrides: {model_rig_builder_version: builder,
          controls: {leftHand: {joint_id: jointId, semantic}}},
        modelRig: {joints: [{jointId: 0}]},
      });
      return {mapped: [...mappings], rejected: [...mappings.rejectedControlKeys]};
    }""", {'builder': builder, 'jointId': joint_id, 'validSemantic': valid_semantic})
    assert result == {'mapped': [], 'rejected': ['leftHand']}


@pytest.fixture
def model_rig_page(module_page):
    module_page.evaluate("""async () => {
      window.__reconciliation = await import('./js/weight-rig/weight-rig-reconcile.js');
      window.__sourceRig = (sourceKey, rows, modelWide = false, direction = [1, 0, 0]) => {
        const nodes = rows.map(([boneId, center, parent, weight = 1]) => ({
          boneId, weightedCenter: center, weightedRadius: 1, totalWeight: weight, affectedVertexCount: 32,
        }));
        const parentById = Object.fromEntries(rows.map(([id, , parent]) => [id, parent]));
        const childrenById = Object.fromEntries(rows.map(([id]) => [id,
          rows.filter(([, , parent]) => parent === id).map(([child]) => child)]));
        const components = rows.filter(([, , parent]) => parent === null).map(([rootId], componentId) => {
          const nodeIds = [], depthById = {[rootId]: 0}, pending = [rootId];
          while (pending.length) {
            const id = pending.shift(); nodeIds.push(id);
            childrenById[id].forEach(child => {depthById[child] = depthById[id] + 1; pending.push(child);});
          }
          return {componentId, rootId, nodeIds, depthById,
            parentById: Object.fromEntries(nodeIds.map(id => [id, parentById[id]])),
            childrenById: Object.fromEntries(nodeIds.map(id => [id, childrenById[id]])),
            edges: nodeIds.filter(id => parentById[id] !== null).map(id =>
              ({boneA: parentById[id], boneB: id, treeEdgeScore: 1})),
          };
        });
        return {sourceKey, boneIdsModelWide: modelWide, boneIds: nodes.map(node => node.boneId),
          influenceGraph: {nodes, relationships: components.flatMap(component => component.edges)},
          inferredForest: {components, componentByBoneId: new Map(components.flatMap(component =>
            component.nodeIds.map(id => [id, component.componentId])))},
          centerByBoneId: new Map(nodes.map(node => [node.boneId, node.weightedCenter])),
          restDirectionByBoneId: new Map(nodes.map(node => [node.boneId, direction])),
          restFrameEvidenceByBoneId: new Map(nodes.map(node => [node.boneId, {directionSource: 'geometry'}])),
          restFrameByBoneId: new Map(), jointPivotByBoneId: new Map(),
        };
      };
      window.__buildRig = (rigs, options = {}, work = {}) =>
        window.__reconciliation.buildModelRigCooperative(rigs, options,
          {budget: {checkpoint: async () => {}}, ...work});
    }""")
    return module_page


@pytest.mark.parametrize(('marked', 'model_wide'), [(False, False), (True, False), (True, True)])
def test_model_rig_preserves_exact_sources_and_stable_rebuild(model_rig_page, marked, model_wide):
    result = model_rig_page.evaluate("""async ({marked, modelWide}) => {
      const {sourceBoneKey} = window.__reconciliation;
      const keys = [1, 2].map(id => marked ? `stream#bone=part-0${id}.buf|offset=0`
        : `folder-0${id}/stream.buf|offset=0`);
      const rigs = keys.map(key => window.__sourceRig(key, [[1, [0, 0, 0], null]], modelWide));
      const first = await window.__buildRig(rigs);
      const permuted = await window.__buildRig([...rigs].reverse());
      const rebuilt = await window.__buildRig(rigs);
      const signature = rig => rig.joints.map(joint => [joint.jointId, joint.signature]);
      const separate = await window.__buildRig([
        window.__sourceRig(keys[0], [[1, [0, 0, 0], null]], true),
        window.__sourceRig(keys[1], [[1, [10, 0, 0], null]], false),
      ], {modelReferenceRadius: 1});
      return {jointCount: first.joints.length, members: first.joints.flatMap(joint => joint.members.map(member => member.sourceKey)),
        mapped: keys.map(key => first.sourceBoneToModelJointMap.get(sourceBoneKey(key, 1))),
        stable: JSON.stringify(signature(first)) === JSON.stringify(signature(permuted)),
        rebuilt: JSON.stringify(signature(first)) === JSON.stringify(signature(rebuilt)),
        separateCount: separate.joints.length};
    }""", {'marked': marked, 'modelWide': model_wide})
    assert result['jointCount'] == (1 if model_wide else 2)
    assert len(set(result['members'])) == 2
    assert result['mapped'] == ([0, 0] if model_wide else [0, 1])
    assert result['stable'] and result['rebuilt']
    assert result['separateCount'] == 2


@pytest.mark.parametrize(('model_wide', 'same_domain', 'joint_count'), [
    (True, True, 1), (True, False, 2), (False, True, 2),
])
def test_model_rig_requires_validated_ids_in_matching_domains(model_rig_page, model_wide, same_domain, joint_count):
    result = model_rig_page.evaluate("""async ({modelWide,sameDomain}) => {
      const a=window.__sourceRig('stream-01',[[1,[0,0,0],null]],true);
      const b=window.__sourceRig('stream-02',[[1,[0,0,0],null]],modelWide);
      a.boneIdDomain='palette01'; b.boneIdDomain=sameDomain ? 'palette01' : 'palette02';
      for (const rig of [a,b]) Object.defineProperty(rig,'vertexEvidence',{
        get() {throw new Error('Model rig assembly must not read vertex evidence');}});
      const built=await window.__buildRig([a,b]);
      return {count:built.joints.length,mode:built.sourceBindingMode};
    }""", {'modelWide':model_wide,'sameDomain':same_domain})
    assert result['count'] == joint_count
    assert result['mode'] == ('shared' if joint_count == 1 else 'independent')


def test_independent_sources_bind_shared_controls_pose_and_reset_without_vertex_matching(model_rig_page):
    result = model_rig_page.evaluate("""async () => {
      const humanoid = await import('./js/weight-rig/humanoid-control-rig.js');
      const bindings = await import('./js/weight-rig/humanoid-rig-binding.js');
      const ik = await import('./js/weight-rig/humanoid-rig-ik.js');
      const deformation = await import('./js/weight-rig/weight-deformation.js');
      const {sourceBoneKey} = window.__reconciliation;
      const controlRig = humanoid.buildHumanoidControlRig({meshes:[{userData:{
        humanoidRestPositions:new Float32Array([-1,0,0, 1,0,0, 0,2,0, -1,1.5,0, 1,1.5,0])}}]});
      const keys = ['leftShoulder','leftElbow','leftHand','rightHand'];
      const points = keys.map(key => controlRig.controls[key].position);
      const rigs = ['source-01','source-02'].map(key => window.__sourceRig(key,
        points.map((point,i) => [i+1,point,i === 1 || i === 2 ? i : null])));
      rigs.push(window.__sourceRig('source-03',[[3,points[2],null]]));
      for (const rig of rigs) Object.defineProperty(rig,'vertexEvidence',{
        get() {throw new Error('Independent binding must not read vertex evidence');}});
      const options = {};
      const model = await window.__buildRig(rigs,options);
      const original = JSON.stringify(model);
      const reversed = await window.__buildRig([...rigs].reverse(),options);
      const rebuilt = await window.__buildRig(rigs,options);
      const mappings = new Map([['leftElbow',{controlKey:'leftElbow',jointId:
        model.sourceBoneToModelJointMap.get(sourceBoneKey('source-01',2))}]]);
      const binding = bindings.buildHumanoidRigBinding({controlRig,modelRig:model,controlMappings:mappings});
      const target = [...points[2]]; target[1] += .1; target[2] += .05;
      const solved = ik.solveHumanoidControlIk({controlRig,role:'left_arm',target});
      const pose = ik.mergeHumanoidLimbPose({},solved.positions,solved.keys);
      const rows = rigs.map(source => {
        const ids = source.boneIds;
        const baseline = new Float32Array(ids.flatMap(id => source.centerByBoneId.get(id)));
        const indices = new Uint32Array(ids), weights = new Float32Array(ids.length).fill(1);
        const before = JSON.stringify([baseline,indices,weights]);
        const deform = posedControls => {
          const transforms = bindings.buildHumanoidDriverBaseTransforms({binding,controlRig,modelRig:model,
            posedControls}).result;
          const aliases = new Map(ids.map(id => [id,transforms.get(
            model.sourceBoneToModelJointMap.get(sourceBoneKey(source.sourceKey,id)))]));
          return deformation.applyWeightedTransformDeformation(baseline,indices,weights,1,aliases);
        };
        const rest = deform(null), posed = deform(pose), reset = deform(null);
        const close = (a,b) => a.every((value,i) => Math.abs(value-b[i]) < 1e-5);
        return {rest:close([...rest],[...baseline]),reset:close([...reset],[...baseline]),
          handFollows:close([...posed.slice(ids.indexOf(3)*3,ids.indexOf(3)*3+3)],solved.end),
          otherHand:!ids.includes(4) || close([...posed.slice(ids.indexOf(4)*3)],points[3]),
          authoredUnchanged:before===JSON.stringify([baseline,indices,weights])};
      });
      const partial = await window.__buildRig([window.__sourceRig('source-04',
        [[1,[0,0,0],null],[2,[.001,0,0],1]])],options);
      const partialControls = {...controlRig,controls:{...controlRig.controls,
        head:{position:[0,0,0]},neck:{position:[0,-.1,0]},leftShoulder:{position:[.05,0,0]}}};
      const partialBinding = bindings.buildHumanoidRigBinding({controlRig:partialControls,modelRig:partial});
      return {mode:model.sourceBindingMode,identity:model.reconciliation.identityMode,
        jointCount:model.joints.length,mapSize:model.sourceBoneToModelJointMap.size,
        separate:model.joints.every(joint => joint.members.length===1),
        localEdges:model.edges.every(edge => model.joints[edge.jointA].members[0].sourceKey===
          model.joints[edge.jointB].members[0].sourceKey),
        partialControls:[...partialBinding.jointBindings.values()].map(value => value.controlKey),
        stable:original===JSON.stringify(reversed) && original===JSON.stringify(rebuilt),
        unbound:binding.unboundJointIds,rows,
        mapped:binding.diagnostics.bindingsBySource['source-01'].bindingsByControl.leftElbow.source,
        automatic:binding.diagnostics.bindingsBySource['source-02'].bindingsByControl.leftElbow.source};
    }""")
    assert result['mode'] == 'independent' and result['identity'] == 'source-local'
    assert result['jointCount'] == result['mapSize'] == 9
    assert result['separate'] and result['localEdges'] and result['stable']
    assert result['unbound'] == []
    assert result['partialControls'] == ['head', 'head']
    assert result['mapped'] == 'mapped' and result['automatic'] == 'automatic'
    assert all(all(row.values()) for row in result['rows'])


@pytest.mark.parametrize('independent', [False, True])
def test_mapped_head_binds_disconnected_source_joints_without_replacing_anchor(model_rig_page, independent):
    result = model_rig_page.evaluate("""async independent => {
      const humanoid = await import('./js/weight-rig/humanoid-control-rig.js');
      const bindings = await import('./js/weight-rig/humanoid-rig-binding.js');
      const deformation = await import('./js/weight-rig/weight-deformation.js');
      const controlRig = humanoid.buildHumanoidControlRig({meshes:[{userData:{
        humanoidRestPositions:new Float32Array([-1,0,0, 1,0,0, 0,2,0, -1,1.5,0, 1,1.5,0])}}]});
      const head = controlRig.controls.head.position;
      const points = [[head[0],head[1]+.01,head[2]],head,[head[0]+.005,head[1],head[2]]];
      const source = window.__sourceRig('source-01',points.map((point,i) => [i+1,point,i===2 ? 2 : null]),
        !independent);
      const model = await window.__buildRig([source]);
      const mappings = new Map([['head',{controlKey:'head',jointId:0}]]);
      const binding = bindings.buildHumanoidRigBinding({controlRig,modelRig:model,controlMappings:mappings});
      const diagnostics = independent ? binding.diagnostics.bindingsBySource['source-01'] : binding.diagnostics;
      const neck = controlRig.controls.neck.position;
      const direction = head.map((value,i) => value-neck[i]+[.03,0,.02][i]);
      const length = Math.hypot(...head.map((value,i) => value-neck[i]));
      const target = neck.map((value,i) => value+direction[i]*length/Math.hypot(...direction));
      const baseline = new Float32Array(points.flat());
      const indices = new Uint32Array([0,1,2]), weights = new Float32Array([1,1,1]);
      const deform = posedControls => {
        const transforms = bindings.buildHumanoidDriverBaseTransforms({binding,controlRig,modelRig:model,
          posedControls}).result;
        return deformation.applyWeightedTransformDeformation(baseline,indices,weights,1,transforms);
      };
      const posed = deform({head:target}), reset = deform(null);
      const rejected = new Map(); rejected.rejectedControlKeys = new Set(['head']);
      const rejectedBinding = bindings.buildHumanoidRigBinding({controlRig,modelRig:model,controlMappings:rejected});
      const close = (actual,expected) => actual.every((value,i) => Math.abs(value-expected[i])<1e-5);
      return {owners:model.joints.map(joint => binding.jointBindings.get(joint.jointId)?.controlKey || null),
        anchor:diagnostics.bindingsByControl.head.anchorJointId,source:diagnostics.bindingsByControl.head.source,
        method:binding.jointBindings.get(0).bindingMethod,
        extraAnchor:binding.jointBindings.get(1)?.anchorJointId ?? null,
        follows:close([...posed.slice(3,6)],independent ? target : head),
        reset:close([...reset],[...baseline]),rejected:rejectedBinding.unboundJointIds};
    }""", independent)
    assert result['owners'] == (['head'] * 3 if independent else ['head', None, None])
    assert result['anchor'] == 0 and result['source'] == 'mapped'
    assert result['method'] == 'manual_control_mapping'
    assert result['extraAnchor'] == (0 if independent else None)
    assert result['follows'] and result['reset']
    assert result['rejected'] == [0, 1, 2]


def test_model_rig_skips_vertex_work_and_keeps_independent_chains(model_rig_page):
    result = model_rig_page.evaluate("""async () => {
      const source = window.__sourceRig('source-01', [[1, [0, 0, 0], null]]);
      Object.defineProperty(source,'vertexEvidence',{
        get() {throw new Error('Unused vertex evidence was read');}});
      const single = await window.__buildRig([source]);
      const empty = window.__sourceRig('source-02', []);
      const withEmpty = await window.__buildRig([source, empty]);
      const chain = (key, first) => window.__sourceRig(key, Array.from({length: 100}, (_,i) =>
        [first+i, [i, 0, 0], i ? first+i-1 : null]));
      let completeCheckpoints = 0;
      const complete = await window.__buildRig([chain('source-01', 1), chain('source-02', 201)], {},
        {budget: {checkpoint: async () => {completeCheckpoints += 1;}}});
      return {singleCount: single.joints.length, withEmptyCount: withEmpty.joints.length,
        completeCount: complete.joints.length, edges: complete.edges.length,
        completedWithoutVertexWork: completeCheckpoints < 100,
        separateSources: complete.joints.every(joint => joint.members.length === 1)};
    }""")
    assert result == {'singleCount': 1, 'withEmptyCount': 1, 'completeCount': 200,
                      'edges': 198, 'completedWithoutVertexWork': True, 'separateSources': True}


@pytest.mark.parametrize('model_wide', [False, True])
def test_model_rig_cancels_at_collection_and_graph_checkpoints(model_rig_page, model_wide):
    result = model_rig_page.evaluate("""async modelWide => {
      const options = {};
      const rigs = ['source-01', 'source-02'].map((key, source) => window.__sourceRig(key,
        Array.from({length: 12}, (_, i) => {
          const first = modelWide ? 1 : source * 100 + 1;
          return [first + i, [i, 0, 0], i ? first + i - 1 : null];
        }), modelWide));
      for (const rig of rigs) Object.defineProperty(rig,'vertexEvidence',{
        get() {throw new Error('Cancelled model rig assembly must not read vertex evidence');}});
      const authored = rigs.map(rig => JSON.stringify(rig.influenceGraph));
      let totalCheckpoints = 0;
      const expected = await window.__buildRig(rigs, options,
        {budget: {checkpoint: async () => {totalCheckpoints += 1;}}});
      const cancelled = [];
      for (const cancelAt of [1, 2, ...[0.25, 0.5, 0.75].map(part => Math.ceil(totalCheckpoints * part)), totalCheckpoints]) {
        let current = true, checkpoints = 0;
        const result = await window.__buildRig(rigs, options, {isCurrent: () => current,
          budget: {checkpoint: async () => {
            await new Promise(resolve => setTimeout(resolve, 0));
            if (++checkpoints === cancelAt) current = false;
          }}});
        cancelled.push(result === null);
      }
      const recovered = await window.__buildRig(rigs,options);
      return {cancelled, graphCheckpoints: totalCheckpoints > 4,
        authoredUnchanged: rigs.every((rig, i) => JSON.stringify(rig.influenceGraph) === authored[i]),
        recovered: JSON.stringify(recovered) === JSON.stringify(expected)};
    }""", model_wide)
    assert result == {'cancelled': [True] * 6, 'graphCheckpoints': True,
                      'authoredUnchanged': True, 'recovered': True}


@pytest.mark.parametrize('parent', [3, 99])
def test_model_rig_recovers_source_cycles_and_missing_parents(model_rig_page, parent):
    result = model_rig_page.evaluate("""async parent => {
      const rig = window.__sourceRig('source-01',
        [[1, [0, 0, 0], null], [2, [1, 0, 0], 1], [3, [2, 0, 0], 2]]);
      rig.inferredForest.components[0].parentById[1] = parent;
      const built = await window.__buildRig([rig]);
      const component = built.components[0];
      return {joints: built.joints.length, edges: built.edges.length, root: component.rootId,
        roots: Object.values(component.parentById).filter(value => value === null).length,
        reachable: component.nodeIds.every(id => Number.isFinite(component.depthById[id]))};
    }""", parent)
    assert result == {'joints': 3, 'edges': 2, 'root': 0, 'roots': 1, 'reachable': True}


def test_model_rig_preserves_first_source_edge_provenance_and_sync_rerooting(model_rig_page):
    result = model_rig_page.evaluate("""async () => {
      const rig = window.__sourceRig('source-01',
        [[1, [0,0,0], null], [2, [1,0,0], 1], [3, [10,0,0], null], [4, [11,0,0], 3]]);
      rig.inferredForest.components[0].edges = [
        {boneA: '2', boneB: '1', treeEdgeScore: 0.25},
        {boneA: 1, boneB: 2, treeEdgeScore: 0.75},
      ];
      rig.influenceGraph.relationships = [
        {boneA: '2', boneB: '1', jointCenter: [0.4,0,0], jointWeightTotal: 2},
        {boneA: 1, boneB: 2, jointCenter: [0.8,0,0], jointWeightTotal: 8},
        {boneA: 3, boneB: 4, jointCenter: [10.5,0,0], jointWeightTotal: 3},
      ];
      const before = JSON.stringify(rig.influenceGraph);
      const built = await window.__buildRig([rig]);
      const edges = [...built.edges].sort((a,b) => a.jointA - b.jointA);
      const roots = Object.fromEntries(built.components.map(component =>
        [component.componentId, component.nodeIds.at(-1)]));
      const oriented = window.__reconciliation.orientModelRigForest(built.joints, built.edges, roots);
      return {scores: edges.map(edge => edge.combinedTreeScore),
        provenance: edges.map(edge => edge.sourceEdges[0]),
        synchronous: !(oriented instanceof Promise),
        roots: oriented.components.map(component => component.rootId),
        parents: built.joints.map(joint => joint.parentId),
        authoredUnchanged: JSON.stringify(rig.influenceGraph) === before};
    }""")
    assert result == {'scores': [0.25, 1], 'provenance': [
        {'sourceKey': 'source-01', 'parentBoneId': 1, 'childBoneId': 2,
         'treeEdgeScore': 0.25, 'jointCenter': [0.4, 0, 0], 'jointWeightTotal': 2},
        {'sourceKey': 'source-01', 'parentBoneId': 3, 'childBoneId': 4,
         'treeEdgeScore': 1, 'jointCenter': [10.5, 0, 0], 'jointWeightTotal': 3}],
        'synchronous': True, 'roots': [1, 3], 'parents': [1, None, 3, None], 'authoredUnchanged': True}


@pytest.mark.parametrize('host_count', [1, 2])
@pytest.mark.parametrize('extra_accessory', [False, True])
def test_model_rig_preserves_nearby_source_hierarchies_without_attachments(model_rig_page, host_count, extra_accessory):
    result = model_rig_page.evaluate("""async ({hostCount,extraAccessory}) => {
      const {sourceBoneKey} = window.__reconciliation;
      const rigs = Array.from({length:hostCount},(_,i) => window.__sourceRig(`source-0${i+1}`,
        [[10,[-2,0,0],null],[11,[0,0,0],10],[12,[2,0,0],11]]));
      rigs.push(window.__sourceRig('source-03',[[20,[0,0,.5],null],[21,[0,0,.08],20]]));
      if (extraAccessory) rigs.push(window.__sourceRig('source-04',[[30,[0,0,1],null],[31,[0,0,.58],30]]));
      const built = await window.__buildRig(rigs);
      const reversed = await window.__buildRig([...rigs].reverse());
      const id = (key,bone) => built.sourceBoneToModelJointMap.get(sourceBoneKey(key,bone));
      return {components:built.components.length,joints:built.joints.length,edges:built.edges.length,
        preserved:rigs.every(rig => rig.inferredForest.components.every(component =>
          Object.entries(component.parentById).every(([bone,parent]) => built.joints[id(rig.sourceKey,bone)].parentId===
            (parent===null ? null : id(rig.sourceKey,parent))))),
        sourceEdges:built.edges.every(edge => built.joints[edge.jointA].members[0].sourceKey===
          built.joints[edge.jointB].members[0].sourceKey),
        stable:JSON.stringify(built)===JSON.stringify(reversed)};
    }""", {'hostCount':host_count,'extraAccessory':extra_accessory})
    assert result == {'components':host_count + 1 + extra_accessory,
                      'joints':host_count * 3 + 2 + extra_accessory * 2,
                      'edges':host_count * 2 + 1 + extra_accessory,
                      'preserved':True,'sourceEdges':True,'stable':True}


def test_weight_session_preserves_model_wide_descriptor_through_saved_selection_and_save(module_page):
    result = module_page.evaluate("""async () => {
      const selection = await import('./js/weight-rig/weight-selection.js');
      const {createWeightRuntimeState} = await import('./js/weight-rig/weight-runtime.js');
      const {createWeightModelSession} = await import('./js/weight-rig/weight-model-session.js');
      const runtime = createWeightRuntimeState();
      const mesh = {userData: {modPath: 'fixture-root', semanticKey: 'mesh-a'}, geometry: {index: null}};
      runtime.knownMeshes.add(mesh);
      const sourceKey = 'fixture/stream.buf|offset=7';
      const descriptor = {sourceKey, sourceFile: 'fixture/stream.buf', boneIdOffset: 7, boneIdsModelWide: true};
      let saved = null;
      const refreshedSelections = [];
      const snapshot = () => ({
        loaded: runtime.modelWeightState.loaded,
        selectedBones: selection.selectionRecordsFromMap(
          runtime.modelWeightState.selectedBonesBySource, runtime.modelWeightState.sourceDescriptors),
      });
      const session = createWeightModelSession({
        modelWeightState: runtime.modelWeightState,
        states: runtime.states,
        stateFor: runtime.stateFor,
        knownMeshes: runtime.knownMeshes,
        modelWeightSnapshot: snapshot,
        selectionMapFromEntries: selection.selectionMapFromEntries,
        sourceSelectionEntries: map => selection.sourceSelectionEntries(map, runtime.modelWeightState.sourceDescriptors),
        refreshSelectedWeightMask: (_mesh, _state, boneIds) => refreshedSelections.push([...(boneIds || [])]),
        updateModelWeightHeatmap: () => {},
        installSkinningEntry: () => {
          const state = runtime.stateFor(mesh);
          Object.assign(state, {loaded: true, skinningSourceKey: sourceKey, boneIds: [3, 5], influenceCount: 1,
            indices: new Uint32Array([3, 5]), weights: new Float32Array([1, 0]), baselinePositions: new Float32Array([0, 0, 0])});
          return {source: descriptor};
        },
        syncPhysicsToSelection: () => true,
        serializeBoneSelection: selection.serializeBoneSelection,
        eligibleSkinningMesh: () => true,
        notifyChanged: () => {}, requestRender: () => {}, getGeneration: () => 1,
      });
      const previousApi = window.pywebview?.api;
      const loading = session.ensureLoaded();
      const waitedForBridge = runtime.modelWeightState.loading && !runtime.modelWeightState.loaded;
      window.pywebview = {api: {
        get_model_skinning_preview: async () => ({
          saved_bones: [{source: descriptor.sourceFile, source_key: sourceKey, bone_id_offset: 7, bone_ids: [3]}],
          meshes: {'mesh-a': {status: 'ok'}}, data: null,
        }),
        save_weight_selection: async (path, entries) => {
          saved = {path, entries};
          return {saved: true, selected_bones: entries};
        },
      }};
      try {
        window.dispatchEvent(new Event('pywebviewready'));
        const ready = await loading;
        const beforeMasks = {
          selected: ready.selectedBones[0]?.boneIds,
          descriptor: runtime.modelWeightState.sourceDescriptors.get(sourceKey)?.boneIdsModelWide,
          masksRestored: runtime.modelWeightState.savedSelectionMasksRestored,
        };
        session.setBoneSelected(sourceKey, 5, true);
        await session.restoreSavedSelection();
        await session.saveSelection();
        const saver = window.pywebview.api.save_weight_selection;
        delete window.pywebview.api.save_weight_selection;
        await session.saveSelection();
        const saveFailureReported = !!runtime.modelWeightState.selectionSaveError;
        window.pywebview.api.save_weight_selection = saver;
        await session.saveSelection();
        return {waitedForBridge,saveFailureReported,
          beforeMasks,
          refreshedSelections,
          afterSave: selection.selectionRecordsFromMap(
            runtime.modelWeightState.selectedBonesBySource, runtime.modelWeightState.sourceDescriptors),
          descriptorAfterSave: runtime.modelWeightState.sourceDescriptors.get(sourceKey)?.boneIdsModelWide,
          saved: saved && {path: saved.path, entries: saved.entries},
        };
      } finally {
        window.pywebview = {api: previousApi};
      }
    }""")
    assert result['waitedForBridge'] and result['saveFailureReported']
    assert result['beforeMasks'] == {'selected': [3], 'descriptor': True, 'masksRestored': False}
    assert result['refreshedSelections'] == [[3, 5], [3, 5]]
    assert result['afterSave'][0]['boneIds'] == [3, 5]
    assert result['afterSave'][0]['boneIdsModelWide'] is True
    assert result['descriptorAfterSave'] is True
    assert result['saved']['path'] == 'fixture-root'
    assert result['saved']['entries'][0]['bone_ids'] == [3, 5]


def test_weight_rig_activation_runs_branches_in_parallel_and_retries_only_failures(module_page):
    result = module_page.evaluate("""async () => {
      const {createWeightRigActivationSession} = await import('./js/weight-rig/weight-rig-activation-session.js');
      let generation = 4, releasePaint, releaseRig;
      const paintGate = new Promise(resolve => { releasePaint = resolve; });
      const rigGate = new Promise(resolve => { releaseRig = resolve; });
      const calls = [];
      let rigAttempt = 0;
      const session = createWeightRigActivationSession({
        getGeneration: () => generation,
        ensureWeightsLoaded: async () => { calls.push('weights'); return {loaded: true}; },
        waitForWeightReadyPaint: async () => { calls.push('paint-wait'); await paintGate; calls.push('painted'); },
        branches: {
          weight: async () => { calls.push('weight'); return {selection: true}; },
          rig: async () => {
            calls.push('rig'); rigAttempt += 1;
            if (rigAttempt === 1) { await rigGate; return {loaded: false, error: 'fixture rig failure'}; }
            return {loaded: true};
          },
          animation: async () => { calls.push('animation'); return {clips: []}; },
        },
      });
      const first = session.activate();
      const duplicate = session.activate();
      await Promise.resolve();
      const beforePaint = [...calls];
      releasePaint();
      while (!calls.includes('animation')) await new Promise(resolve => setTimeout(resolve, 0));
      // Every branch started while the Rig was still building.
      const whileRigBuilds = [...calls];
      releaseRig();
      const firstResult = await first;
      const retryResult = await session.activate();
      const afterRetry = [...calls];
      await session.activate();
      return {samePromise: first === duplicate, beforePaint, whileRigBuilds, firstRig: firstResult.rig,
        retryRig: retryResult.rig, afterRetry, afterComplete: calls};
    }""")
    assert result['samePromise'] is True
    assert result['beforePaint'] == ['weights', 'paint-wait']
    assert result['whileRigBuilds'] == ['weights', 'paint-wait', 'painted', 'weight', 'rig', 'animation']
    assert result['firstRig']['error'] == 'fixture rig failure'
    assert result['retryRig']['loaded'] is True
    assert result['afterRetry'].count('weight') == 1
    assert result['afterRetry'].count('animation') == 1
    assert result['afterRetry'].count('rig') == 2
    # Once every branch succeeded, activation only rechecks the shared weights.
    assert result['afterComplete'] == [*result['afterRetry'], 'weights']


def test_weight_rig_activation_cancels_after_model_rebaseline(module_page):
    result = module_page.evaluate("""async () => {
      const {createWeightRigActivationSession} = await import('./js/weight-rig/weight-rig-activation-session.js');
      let generation = 2, releasePaint;
      const paintGate = new Promise(resolve => { releasePaint = resolve; });
      const calls = [];
      const branch = name => async () => { calls.push(name); return {loaded: true}; };
      const session = createWeightRigActivationSession({
        getGeneration: () => generation,
        ensureWeightsLoaded: async () => ({loaded: true}),
        waitForWeightReadyPaint: async () => paintGate,
        branches: {weight: branch('weight'), rig: branch('rig'), animation: branch('animation')},
      });
      const pending = session.activate();
      await Promise.resolve();
      session.invalidate();
      releasePaint();
      const result = await pending;
      return {result, calls};
    }""")
    assert result['result']['stale'] is True
    assert result['calls'] == []


def test_weight_rig_activation_loads_only_requested_branches_and_shares_running_work(module_page):
    result = module_page.evaluate("""async () => {
      const {createWeightRigActivationSession} = await import('./js/weight-rig/weight-rig-activation-session.js');
      let releaseRig;
      const rigGate = new Promise(resolve => { releaseRig = resolve; });
      const calls = [];
      const session = createWeightRigActivationSession({
        getGeneration: () => 1,
        ensureWeightsLoaded: async () => ({loaded: true}),
        waitForWeightReadyPaint: async () => {},
        branches: {
          weight: async () => { calls.push('weight'); return {selection: true}; },
          rig: async () => { calls.push('rig'); await rigGate; return {loaded: true}; },
          animation: async () => { calls.push('animation'); return {clips: []}; },
        },
      });
      const animation = await session.activate(['animation']);
      const afterAnimation = [...calls];
      const rigRequest = session.activate(['rig']);
      const everything = session.activate();
      while (!calls.includes('weight')) await new Promise(resolve => setTimeout(resolve, 0));
      releaseRig();
      const [rig, all] = await Promise.all([rigRequest, everything]);
      const finished = [...calls];
      session.invalidate();
      await session.activate(['weight']);
      return {animationKeys: Object.keys(animation).sort(), afterAnimation, rigKeys: Object.keys(rig).sort(),
        allKeys: Object.keys(all).sort(), stale: [animation.stale, rig.stale, all.stale], finished, final: calls};
    }""")
    assert result['animationKeys'] == ['animation', 'stale', 'weights']
    assert result['afterAnimation'] == ['animation']
    assert result['rigKeys'] == ['rig', 'stale', 'weights']
    assert result['allKeys'] == ['animation', 'rig', 'stale', 'weight', 'weights']
    assert result['stale'] == [False, False, False]
    # The Rig ran once for both overlapping requests and finished branches were not repeated.
    assert result['finished'] == ['animation', 'rig', 'weight']
    assert result['final'] == ['animation', 'rig', 'weight', 'weight']


def test_source_rig_surface_failure_recovery_and_cache_lifecycle(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three');
      const {createRigSourceSession} = await import('./js/weight-rig/rig-model-session.js');
      const {createSkinningRuntime} = await import('./js/weight-rig/skinning-runtime.js');
      const {createWeightRuntimeState} = await import('./js/weight-rig/weight-runtime.js');
      const runtime = createWeightRuntimeState();
      const skin = createSkinningRuntime({...runtime, requestRender: () => {}});
      const sourceKey = 'fixture/stream.buf|offset=0';
      const otherKey = 'fixture/stream-02.buf|offset=0';
      const makeMesh = (name, boneId, source, triangles) => {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.Float32BufferAttribute([0,0,0, 1,0,0, 0,1,0], 3));
        geometry.setIndex(triangles);
        const mesh = new THREE.Mesh(geometry);
        mesh.userData.semanticKey = name;
        const state = runtime.stateFor(mesh);
        Object.assign(state, {loaded: true, skinningSourceKey: source, influenceCount: 1,
          boneIds: [boneId], indices: new Uint32Array(3).fill(boneId), weights: new Float32Array([1,1,1])});
        runtime.knownMeshes.add(mesh);
        runtime.modelWeightState.sourceDescriptors.set(source, {sourceKey: source, sourceFile: 'fixture/stream.buf', boneIdOffset: 0});
        return mesh;
      };
      const first = makeMesh('mesh-01', 1, sourceKey, [0,1,2]);
      const duplicate = makeMesh('mesh-02', 1, sourceKey, [0,1,2]);
      const invalid = makeMesh('mesh-03', 2, sourceKey, [0,0,0]);
      const sourceSkinningRigs = new Map();
      let preparationCount = 0;
      const session = createRigSourceSession({...runtime, sourceSkinningRigs,
        ensureRigMeshPrepared: (...args) => { preparationCount++; return skin.ensureRigMeshPrepared(...args); },
        ensureInfluenceGraphCooperative: (...args) => skin.ensureInfluenceGraphCooperative(...args),
        rebuildRestFrames: () => {}, cloneForest: structuredClone});
      let rejected = false;
      try { await session.buildAllCooperative(); } catch (error) { rejected = error.message.includes('triangle geometry'); }
      const missing = {rejected, committed: sourceSkinningRigs.size, errors: Object.keys(session.getErrors())};
      const other = makeMesh('mesh-04', 3, otherKey, [0,1,2]);
      const partial = await session.buildAllCooperative();
      invalid.geometry.setIndex([0,1,2]);
      skin.rebaseAfterShapeChange(invalid);
      const members = [first, duplicate, invalid];
      const repaired = await session.ensureCooperative(sourceKey, members);
      const callsAfterBuild = preparationCount;
      const cached = await session.ensureCooperative(sourceKey, members);
      return {missing, partial: partial.map(rig => rig.sourceKey), sameObject: repaired === cached,
        callsAfterBuild, callsAfterCacheHit: preparationCount, errors: session.getErrors(),
        memberCount: repaired.influenceGraph.memberCount, uniqueMemberCount: repaired.influenceGraph.uniqueMemberCount,
        meshCount: repaired.meshes.size,
        mode: repaired.influenceGraph.evidenceMode,
        weightsUsable: [...runtime.knownMeshes].every(mesh => runtime.stateFor(mesh).loaded),
        noVertexPreparation: [...runtime.knownMeshes].every(mesh => !('influenceNodes' in runtime.stateFor(mesh))),
        authoredWeights: [...runtime.stateFor(first).weights]};
    }""")
    assert result['missing'] == {'rejected': True, 'committed': 0, 'errors': ['fixture/stream.buf|offset=0']}
    assert result['partial'] == ['fixture/stream-02.buf|offset=0']
    assert result['sameObject'] and result['weightsUsable'] and result['noVertexPreparation']
    assert result['callsAfterCacheHit'] == result['callsAfterBuild']
    assert result['errors'] == {}
    assert result['memberCount'] == result['meshCount'] == 3
    assert result['uniqueMemberCount'] == 2
    assert result['mode'] == 'surface'
    assert result['authoredWeights'] == [1, 1, 1]


def test_skinning_install_requires_canonical_wire_fields(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three');
      const {createSkinningRuntime} = await import('./js/weight-rig/skinning-runtime.js');
      const {createWeightRuntimeState} = await import('./js/weight-rig/weight-runtime.js');
      const {aggregateModelWeightBoneStats} = await import('./js/weight-rig/weight-runtime.js');
      const runtime = createWeightRuntimeState();
      const skin = createSkinningRuntime({...runtime, requestRender: () => {}});
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute([0,0,0, 1,0,0, 0,1,0], 3));
      const mesh = new THREE.Mesh(geometry);
      const buffer = new ArrayBuffer(24);
      new Uint32Array(buffer, 0, 3).set([1,2,1]);
      new Float32Array(buffer, 12, 3).set([1,0.5,1]);
      const entry = {vertex_count: 3, influence_count: 1, bone_ids: [1,2],
        source: {key: 'fixture/stream.buf|offset=0', file: 'fixture/stream.buf', bone_id_offset: 0},
        data: {indices: {offset: 0, length: 12, type: 'u32'}, weights: {offset: 12, length: 12, type: 'f32'}},
        weight_stats: {'1': {affected_vertex_count: 2, total_weight: 2}, '2': {affected_vertex_count: 1, total_weight: 0.5}}};
      const variants = [{bone_ids: undefined}, {bone_ids: null}, {bone_ids: [true]}, {bone_ids: [-1]},
        {bone_ids: [1.5]}, {weight_stats: {'1': {affectedVertexCount: 2, totalWeight: 2}}}];
      const rejected = variants.map(overrides => {
        try { skin.installSkinningEntry(mesh, {...entry, ...overrides}, buffer); return false; }
        catch { return !runtime.stateFor(mesh).loaded; }
      });
      skin.installSkinningEntry(mesh, entry, buffer);
      return {rejected, bones: runtime.stateFor(mesh).boneIds,
        stats: aggregateModelWeightBoneStats([runtime.stateFor(mesh).weightBoneStats])};
    }""")
    assert result['rejected'] == [True] * 6
    assert result['bones'] == [1, 2]
    assert result['stats'] == {'1': {'affectedVertexCount': 2, 'averageInfluence': 1},
                               '2': {'affectedVertexCount': 1, 'averageInfluence': 0.5}}


def test_surface_graph_rebaseline_discards_inflight_evidence(module_page):
    result = module_page.evaluate("""async () => {
      const THREE = await import('three');
      const {createSkinningRuntime} = await import('./js/weight-rig/skinning-runtime.js');
      const {createWeightRuntimeState} = await import('./js/weight-rig/weight-runtime.js');
      const runtime = createWeightRuntimeState();
      const skin = createSkinningRuntime({...runtime, requestRender: () => {}});
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute([0,0,0, 1,0,0, 0,1,0], 3));
      geometry.setIndex([0,1,2]);
      const mesh = new THREE.Mesh(geometry);
      const state = runtime.stateFor(mesh);
      Object.assign(state, {loaded: true, indices: new Uint32Array([1,1,1]), weights: new Float32Array([1,1,1]),
        boneIds: [1], influenceCount: 1});
      let release, started;
      const ready = new Promise(resolve => started = resolve);
      const paused = new Promise(resolve => release = resolve);
      const old = skin.ensureInfluenceGraphCooperative(mesh, state, {budget: {checkpoint: async () => {started(); await paused;}}});
      await ready;
      skin.rebaseAfterShapeChange(mesh, {positions: new Float32Array([10,0,0, 11,0,0, 10,1,0])});
      const current = await skin.ensureInfluenceGraphCooperative(mesh, state);
      release();
      const obsolete = await old;
      const cached = await skin.ensureInfluenceGraphCooperative(mesh, state);
      return {obsolete: obsolete === null, cachePreserved: current === cached,
        center: current.nodes[0].weightedCenter, weights: [...state.weights]};
    }""")
    assert result['obsolete'] and result['cachePreserved']
    assert result['center'] == pytest.approx([10 + 1 / 3, 1 / 3, 0])
    assert result['weights'] == [1, 1, 1]


def test_surface_graph_worker_pool_matches_cooperative_build_and_falls_back(module_page):
    result = module_page.evaluate("""async () => {
      const surface = await import('./js/weight-rig/weight-rig-surface.js');
      const {createSurfaceGraphPool, buildSurfaceInfluenceGraphParallel} =
        await import('./js/weight-rig/surface-graph-pool.js');
      const positions = new Float32Array([0,0,0, 1,0,0, 0,1,0, 1,1,0, 2,1,0]);
      const triangles = new Uint16Array([0,1,2, 1,3,2, 1,4,3]);
      // Skin arrays are views into one shared download buffer.
      const shared = new ArrayBuffer(256);
      const indices = new Uint32Array(shared, 32, 10);
      indices.set([1,2, 2,3, 1,3, 3,0, 2,3]);
      const weights = new Float32Array(shared, 96, 10);
      weights.set([0.5,0.5, 1,0, 0.25,0.75, 1,0, 0.4,0.6]);
      const args = [positions, triangles, indices, weights, 2, [1,2,3], 2];
      const expected = await surface.buildSurfaceInfluenceGraphCooperative(...args);
      const pool = createSurfaceGraphPool({size: 2});
      const parallel = await Promise.all([0,1,2].map(() => buildSurfaceInfluenceGraphParallel(...args, {pool})));
      const stale = await buildSurfaceInfluenceGraphParallel(...args, {pool, isCurrent: () => false});
      pool.terminate();
      const missing = createSurfaceGraphPool({createWorker: () => null});
      const broken = createSurfaceGraphPool({createWorker: () =>
        new Worker(new URL('./js/weight-rig/missing-surface-worker.js', location.href), {type: 'module'})});
      const fallbacks = await Promise.all([missing, broken].map(item => buildSurfaceInfluenceGraphParallel(...args, {pool: item})));
      return {expected, parallel, stale, fallbacks, unavailable: [missing.available, broken.available],
        inputsIntact: shared.byteLength === 256 && positions.length === 15 && indices[9] === 3};
    }""")
    assert result['parallel'] == [result['expected']] * 3
    assert result['fallbacks'] == [result['expected']] * 2
    assert result['stale'] is None
    assert result['unavailable'] == [False, False]
    assert result['inputsIntact']
    assert result['expected']['validTriangleCount'] == 3


def test_control_conditions_preserve_or_groups_negation_and_contradictions(module_page):
    result = module_page.evaluate("""async () => {
      const state = await import('./js/editing/control-state.js');
      state.resetControlState(); state.setControlValue('input01', '1');
      const is = value => ({var: 'input01', value, negate: false});
      const not = value => ({var: 'input01', value, negate: true});
      return [state.dnfSatisfied([]), state.dnfSatisfied([[is('0'), is('1')]]),
        state.dnfSatisfied([[is('0')], [is('1')]]), state.dnfSatisfied([[not('1')]]),
        state.dnfSatisfied([[not('0')]])];
    }""")
    assert result == [True, False, True, False, True]


@pytest.mark.parametrize("change", ["all", "indices", "ranges"],
                         ids=["all-attributes", "topology-only", "draw-ranges"])
def test_joined_buffer_animation_playback_restores_topology_and_uvs(module_page, tmp_path, change):
    from tests.support.animations import joined_baked_mod, load_mod, read_sections, save_sections

    ini = joined_baked_mod(tmp_path, change="all" if change == "ranges" else change)
    if change == "ranges":
        sections = read_sections(ini)
        for kind in ("position", "texcoord"):
            (tmp_path / f"{kind}.buf").write_bytes(b"".join(
                (tmp_path / f"{kind}{frame}.buf").read_bytes() for frame in range(3)))
        indices = []
        commands = ["vb0 = ResourcePosition", "vb1 = ResourceTexcoord", "ib = ResourceIB"]
        for frame in range(3):
            values = [0, 1, 2, 1, 3, 2] if frame == 0 else [0, 2, 1, 1, 2, 2]
            indices.extend(vertex + frame * 5 for vertex in values)
            commands.extend([f"if $frame == {frame}", f"drawindexed = 6, {frame * 6}, 0", "endif"])
        (tmp_path / "index.buf").write_bytes(struct.pack("<18I", *indices))
        for section in list(sections):
            if section.startswith(("TextureOverride", "CommandList", "Resource")):
                del sections[section]
        sections.update({
            "TextureOverrideModel": commands,
            "ResourcePosition": ["filename = position.buf", "stride = 40"],
            "ResourceTexcoord": ["filename = texcoord.buf", "stride = 8"],
            "ResourceIB": ["filename = index.buf", "format = DXGI_FORMAT_R32_UINT"],
        })
        save_sections(ini, sections)
    _, built = load_mod(ini, tmp_path)
    entry = list(built.meshes.values())[-1]
    prepare_compute_clock(module_page)
    set_geometry_blob(module_page, built.geometry)
    result = module_page.evaluate('''async ({entry, clocks}) => {
      const T = await import('three/webgpu');
      const {decodeF32, decodeU32} = await import('./js/textures/decode.js');
      const runtime = window.__animation, controls = window.__controls;
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('position', new T.BufferAttribute(decodeF32(entry.pos).slice(), 3));
      geometry.setAttribute('normal', new T.BufferAttribute(decodeF32(entry.normal).slice(), 3));
      geometry.setAttribute('uv', new T.BufferAttribute(decodeF32(entry.uv).slice(), 2));
      geometry.setIndex(new T.BufferAttribute(decodeU32(entry.idx).slice(), 1));
      const mesh = new T.Mesh(geometry);
      mesh.userData.basePositions = geometry.attributes.position.array.slice();
      mesh.userData.baseNormals = geometry.attributes.normal.array.slice();
      const snapshot = () => ({z:geometry.attributes.position.array[2],
        indices:[...geometry.index.array], uv:[...geometry.attributes.uv.array]});
      const indexAttribute = geometry.index, uvAttribute = geometry.attributes.uv;
      const clock = Object.values(clocks)[0];
      clock.conditions = [[{var:'enabled',value:'1'}]];
      controls.setControlValue('enabled','1');
      const registered = runtime.registerAnimatedMesh(mesh,entry.animation_id,entry.animation_geometry,clocks);
      window.__frame(1000);
      const canonical = snapshot();
      const baseVersions = [indexAttribute.version,uvAttribute.version];
      runtime.resumeAnimatedMesh(mesh);
      const canonicalNoUpload = indexAttribute.version === baseVersions[0] &&
        uvAttribute.version === baseVersions[1];
      runtime.setAnimationFrame(1);
      const selected = snapshot();
      const indexVersion = indexAttribute.version, uvVersion = uvAttribute.version;
      runtime.setAnimationFrame(2);
      const unchangedIndex = indexAttribute.version === indexVersion;
      const uvUploaded = uvAttribute.version !== uvVersion;
      runtime.setAnimationFrame(1);
      mesh.userData.animationSuspended = true;
      runtime.setAnimationFrame(2);
      const suspended = snapshot();
      mesh.userData.animationSuspended = false;
      runtime.resumeAnimatedMesh(mesh);
      const restored = snapshot();
      const restoredVersions = [indexAttribute.version,uvAttribute.version];
      runtime.resumeAnimatedMesh(mesh);
      const repeatedRestoreNoUpload = indexAttribute.version === restoredVersions[0] &&
        uvAttribute.version === restoredVersions[1];
      runtime.setAnimationFrame(2);
      const resumed = snapshot();
      runtime.setAnimationPaused(false); window.__frame(2000);
      controls.setControlValue('enabled','0'); runtime.wakeAnimationRuntime(); window.__frame(2001);
      const disabled = snapshot();
      const stable = geometry.index === indexAttribute && geometry.attributes.uv === uvAttribute;
      runtime.resetAnimationRuntime();
      return {registered,canonical,selected,suspended,restored,resumed,disabled,stable,
        unchangedIndex,uvUploaded,canonicalNoUpload,repeatedRestoreNoUpload};
    }''', {'entry': entry, 'clocks': built.animations})
    assert result['registered'] and result['stable']
    assert result['canonicalNoUpload'] and result['repeatedRestoreNoUpload']
    assert result['unchangedIndex']
    moving = change in {"all", "ranges"}
    assert result['uvUploaded'] == moving
    assert result['canonical'] == result['restored'] == result['disabled']
    assert result['selected'] == result['suspended']
    expected_indices = [0, 2, 1, 1, 2, 2] if change == "ranges" else [0, 2, 1, 1, 3, 2]
    assert result['selected'] == {'z': 1 if moving else 0,
                                  'indices': expected_indices,
                                  'uv': ([.125, .875, .625, .875, .125, .375, .625, .375]
                                         if moving else result['canonical']['uv'])}
    assert result['resumed'] == {'z': 2 if moving else 0,
                                 'indices': expected_indices,
                                 'uv': ([.25, .75, .75, .75, .25, .25, .75, .25]
                                        if moving else result['canonical']['uv'])}


def test_baked_playback_pause_seek_controls_and_ownership_lifecycle(module_page):
    prepare_compute_clock(module_page)
    result = module_page.evaluate('''async () => {
      const T = await import('three/webgpu');
      const runtime = window.__animation, controls = window.__controls, mesh = window.__mesh;
      const append = window.__appendGeometry;
      const other = new T.Mesh(mesh.geometry.clone());
      other.userData.basePositions = mesh.userData.basePositions.slice();
      const frames = [0,1,2].flatMap(z => [0,0,z,1,0,z,0,1,z]);
      const geometry = {frames:3,frame_start:10,position_frame_bytes:36,
        positions:append(new Float32Array(frames))};
      const clock = {frame_start:10,frame_end:12,fps:2,
        conditions:[[{var:'input01',value:'1'}]]};
      const stationary = new T.Mesh(mesh.geometry.clone());
      stationary.userData.basePositions = mesh.userData.basePositions.slice();
      controls.setControlValue('input01','1');
      runtime.registerAnimatedMesh(stationary,'track-static',{...geometry,clock_ids:['clock-01'],
        frames:1,positions:append(new Float32Array([0,0,0,1,0,0,0,1,0]))},
        {'clock-01':clock});
      window.__frame(1000);
      const stationaryState = runtime.getAnimationPlaybackState();
      const staticHidden = !stationaryState.hasModAnimation && !stationaryState.available && window.__pendingFrames() === 0;
      runtime.registerAnimatedMesh(mesh,'clock-01',geometry,{'clock-01':clock});
      runtime.registerAnimatedMesh(other,'clock-01',geometry,{'clock-01':clock});
      const decoded = mesh.userData.animationState.positions;
      const positions = mesh.geometry.attributes.position;
      window.__frame(1000); window.__frame(1600);
      const before = runtime.getAnimationPlaybackState();
      const controlState = JSON.stringify(controls.getControlState());
      runtime.setAnimationPaused(true);
      const frozen = [...positions.array], sleeping = window.__pendingFrames() === 0;
      const noControlWrites = JSON.stringify(controls.getControlState()) === controlState;
      runtime.setAnimationPaused(false); window.__frame(12000);
      const resumed = [...positions.array];
      window.__frame(12400);
      const advanced = [...positions.array];
      const sought = runtime.setAnimationFrame(11), selected = [...positions.array];
      const seekingPaused = runtime.getAnimationPlaybackState().paused && window.__pendingFrames() === 0;
      runtime.setAnimationPaused(false); window.__frame(20000);
      const seekResumed = [...positions.array];
      window.__frame(20500);
      const seekAdvanced = [...positions.array];
      mesh.userData.animationSuspended = true; positions.array.fill(7);
      runtime.setAnimationFrame(10);
      const owned = [...positions.array], otherFrame = [...other.geometry.attributes.position.array];
      mesh.userData.animationSuspended = false; runtime.resumeAnimatedMesh(mesh);
      window.__frame(30000);
      const released = [...positions.array];
      controls.setControlValue('input01','0'); runtime.wakeAnimationRuntime(); window.__frame(30010);
      const disabled = [...positions.array], disabledState = runtime.getAnimationPlaybackState();
      const inactive = disabledState.hasModAnimation && !disabledState.available && disabledState.frame === null;
      controls.setControlValue('input01','1'); runtime.wakeAnimationRuntime(); window.__frame(30020);
      const activated = runtime.getAnimationPlaybackState();
      const late = new T.Mesh(mesh.geometry.clone());
      late.userData.basePositions = mesh.userData.basePositions.slice();
      runtime.registerAnimatedMesh(late,'track-02',{...geometry,clock_ids:['clock-01']},{'clock-01':clock});
      window.__frame(30030);
      const shared = runtime.getAnimationPlaybackState().frame === 10 && runtime.setAnimationFrame(11) &&
        late.geometry.attributes.position.array[2] === 1;
      mesh.visible = other.visible = late.visible = false;
      runtime.wakeAnimationRuntime(); window.__frame(30040);
      const hidden = !runtime.getAnimationPlaybackState().available;
      mesh.visible = other.visible = late.visible = true;
      const independent = new T.Mesh(mesh.geometry.clone());
      independent.userData.basePositions = mesh.userData.basePositions.slice();
      runtime.registerAnimatedMesh(independent,'clock-02',geometry,{'clock-02':clock});
      window.__frame(30050);
      const ambiguous = runtime.getAnimationPlaybackState();
      const refused = !runtime.setAnimationFrame(12);
      runtime.resetAnimationRuntime();
      const cleared = runtime.getAnimationPlaybackState();
      runtime.registerAnimatedMesh(mesh,'clock-01',geometry,{'clock-01':clock}); window.__frame(40000);
      const automatic = !runtime.getAnimationPlaybackState().paused && window.__pendingFrames() === 1;
      runtime.resetAnimationRuntime();
      return {staticHidden,shared,hidden,before,frozen,sleeping,noControlWrites,resumed,advanced,sought,selected,seekingPaused,
        seekResumed,seekAdvanced,owned,otherFrame,released,disabled,inactive,activated,ambiguous,refused,
        cleared,automatic,stable:mesh.geometry.attributes.position === positions &&
          decoded.buffer === mesh.userData.animationState.positions.buffer};
    }''')
    def frame(z):
        return [0, 0, z, 1, 0, z, 0, 1, z]
    assert result['before'] == {
        'hasModAnimation': True, 'available': True, 'canSeek': True, 'paused': False,
        'frameStart': 10, 'frameEnd': 12, 'frame': 11}
    assert result['staticHidden'] and result['shared'] and result['hidden']
    assert result['sleeping'] and result['noControlWrites'] and result['stable']
    assert result['frozen'] == result['resumed'] == result['selected'] == result['seekResumed'] == frame(1)
    assert result['advanced'] == result['seekAdvanced'] == frame(2)
    assert result['sought'] and result['seekingPaused']
    assert result['owned'] == [7] * 9
    assert result['otherFrame'] == result['released'] == result['disabled'] == frame(0)
    assert result['inactive'] and result['activated']['frame'] == 10
    assert result['ambiguous']['available'] and not result['ambiguous']['canSeek'] and result['refused']
    assert result['cleared'] == {
        'hasModAnimation': False, 'available': False, 'canSeek': False, 'paused': False,
        'frameStart': None, 'frameEnd': None, 'frame': None}
    assert result['automatic']


@pytest.mark.parametrize("pose_only", [False, True], ids=["shape-and-pose", "pose-only"])
def test_shared_compute_program_plays_pauses_resets_and_releases(module_page, tmp_path, pose_only):
    from tests.support.animations import POSE_SHADER, compute_mod, load_mod, read_sections, save_sections

    ini = compute_mod(tmp_path / "mod", shared_outputs=True, rotating_pose=True)
    sections = read_sections(ini)
    sections["CustomShaderPose"] = [
        line.replace("30 * $dt", "10 * $dt") for line in sections["CustomShaderPose"]]
    if pose_only:
        del sections["CustomShaderShape"]
        (ini.parent / "pose.hlsl").write_text(
            POSE_SHADER.replace("numthreads(64, 1, 1)", "numthreads(1, 1, 1)"), encoding="utf-8")
        for section in ("CustomShaderPose", "CustomShaderPose02"):
            sections[section] = [
                line.replace("ResourcePosition.1", "ResourcePosition.2").replace(
                    "Dispatch = 1, 1, 1", "Dispatch = 3, 1, 1") for line in sections[section]]
    save_sections(ini, sections)
    _, built = load_mod(ini, ini.parent)
    entries = list(built.meshes.values())
    assert len(entries) == 2
    prepare_compute_clock(module_page)
    set_geometry_blob(module_page, built.geometry)
    result = module_page.evaluate("""async entries => {
      const THREE = await import('three/webgpu');
      const {decodeF32} = await import('./js/textures/decode.js');
      const runtime = window.__animation, controls = window.__controls;
      const meshes = entries.map(entry => {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.Float32BufferAttribute(decodeF32(entry.pos), 3));
        geometry.setAttribute('normal', new THREE.Float32BufferAttribute(
          decodeF32(entry.animation_geometry.base_normals), 3));
        const mesh = new THREE.Mesh(geometry);
        mesh.userData.basePositions = geometry.attributes.position.array.slice();
        return mesh;
      });
      const attributes = meshes.map(mesh => ({...mesh.geometry.attributes}));
      const registered = entries.map((entry, index) => runtime.registerAnimatedMesh(
        meshes[index], entry.animation_geometry.track_id, entry.animation_geometry));
      const positions = () => meshes.map(mesh => [...mesh.geometry.attributes.position.array]);
      window.__frame(0);
      const first = positions();
      window.__frame(10);
      const throttled = positions();
      window.__frame(20);
      const at60Hz = positions();
      window.__frame(40);
      const advanced = positions();
      const controlState = JSON.stringify(controls.getControlState());
      runtime.setAnimationPaused(true);
      const viewerPaused = positions(), viewerSleeping = window.__pendingFrames() === 0;
      const unchangedControls = JSON.stringify(controls.getControlState()) === controlState;
      const noFrames = runtime.getAnimationPlaybackState().frame === null && !runtime.setAnimationFrame(1);
      meshes[0].userData.animationSuspended = true;
      meshes[0].geometry.attributes.position.array.fill(7);
      runtime.wakeAnimationRuntime(); window.__frame(2000);
      const viewerOwned = positions();
      meshes[0].userData.animationSuspended = false; runtime.resumeAnimatedMesh(meshes[0]);
      window.__frame(3000);
      const viewerReleased = positions(), releasedSleeping = window.__pendingFrames() === 0;
      runtime.setAnimationPaused(false); window.__frame(4000);
      const viewerResumed = positions();
      controls.setControlValue('pause', '1'); window.__frame(4040);
      const paused = positions(), sleeping = window.__pendingFrames() === 0;
      controls.setControlValue('pause', '0'); runtime.wakeAnimationRuntime(); window.__frame(9000);
      const resumed = positions();
      window.__frame(9040);
      const continued = positions();
      controls.setControlValue('anime_state', '1'); runtime.wakeAnimationRuntime(); window.__frame(9040);
      const reset = positions(), trigger = controls.getControlValue('anime_state');
      runtime.resetAnimationRuntime();
      return {registered, first, throttled, at60Hz, advanced, paused, resumed, continued, reset, trigger, sleeping,
        viewerPaused,viewerResumed,viewerSleeping,unchangedControls,noFrames,
        viewerOwned,viewerReleased,releasedSleeping,
        stable: meshes.every((mesh, index) =>
          mesh.geometry.attributes.position === attributes[index].position &&
          mesh.geometry.attributes.normal === attributes[index].normal),
        normals: [...meshes[0].geometry.attributes.normal.array],
        cleared: runtime.animationRuntimeSnapshot().clocks, pending: window.__pendingFrames()};
    }""", entries)
    assert result["registered"] == [True, True]
    assert result["stable"] and result["sleeping"]
    assert result['viewerPaused'] == result['viewerResumed'] == result['advanced']
    assert result['viewerSleeping'] and result['unchangedControls'] and result['noFrames']
    assert result['viewerOwned'][0] == [7] * 9
    assert result['viewerOwned'][1] == result['advanced'][1]
    assert result['viewerReleased'] == result['advanced'] and result['releasedSleeping']
    for state in ("first", "advanced", "paused", "resumed", "continued", "reset"):
        assert result[state][0] == pytest.approx(result[state][1])
    def positions(phase, translation, interpolation):
        weight = 0 if pose_only else (
            .5 * (math.sin(phase * 30) + 1) + math.sin((phase - .05236) * 30) + 1)
        qz = interpolation * 2 ** -.5
        qw = 1 - interpolation + interpolation * 2 ** -.5
        angle = 2 * math.atan2(qz, qw)
        cosine, sine = math.cos(angle), math.sin(angle)
        return [value for x, y in (
            (weight + translation, 0), (1 + 2 * weight + translation, 0),
            (3 * weight + translation, 1))
            for value in (cosine * x - sine * y, sine * x + cosine * y + .1, 0)]
    assert result["first"][0] == pytest.approx(positions(0, .25, 0), abs=1e-5)
    assert result["throttled"] == result["first"]
    assert result["at60Hz"][0] == pytest.approx(positions(.002, .35, .2))
    assert result["advanced"][0] == pytest.approx(positions(.004, .45, .4))
    assert result["paused"] == result["resumed"] == result["advanced"]
    assert result["continued"][0] == pytest.approx(positions(.008, .65, .8))
    assert result["reset"][0] == pytest.approx(positions(.008, .25, 0))
    assert result["trigger"] == "0"
    assert result["normals"] == [0, 1, 0] * 3
    assert result["cleared"] == result["pending"] == 0


@pytest.mark.parametrize("target_size", [0, 80], ids=["empty-target", "partial-target"])
def test_branched_compute_children_play_separately_together_and_keep_missing_vertices(
        module_page, tmp_path, target_size):
    from tests.support.animations import branched_compute_mod, load_mod

    ini = branched_compute_mod(tmp_path / "mod")
    target = ini.parent / "key1.buf"
    target.write_bytes(target.read_bytes()[:target_size])
    _, built = load_mod(ini, ini.parent)
    entry = next(iter(built.meshes.values()))
    prepare_compute_clock(module_page)
    set_geometry_blob(module_page, built.geometry)
    result = module_page.evaluate("""async entry => {
      const {decodeF32} = await import('./js/textures/decode.js');
      const runtime = window.__animation, controls = window.__controls, mesh = window.__mesh;
      window.__position.array.set(decodeF32(entry.pos));
      mesh.userData.basePositions = window.__position.array.slice();
      const attributes = {...mesh.geometry.attributes};
      const registered = runtime.registerAnimatedMesh(mesh, entry.animation_geometry.track_id,
        entry.animation_geometry);
      const positions = () => [...window.__position.array];
      const select = (mode, now) => {
        controls.setControlValue('mode', mode); runtime.wakeAnimationRuntime(); window.__frame(now);
        return positions();
      };
      window.__frame(0); const first = positions();
      window.__frame(40); const advanced = positions();
      runtime.setAnimationPaused(true);
      const second = select('2', 5000);
      const pausedControls = runtime.getAnimationPlaybackState().paused && window.__pendingFrames() === 0;
      runtime.setAnimationPaused(false); window.__frame(6000);
      const resumed = positions();
      window.__frame(6040); const secondAdvanced = positions();
      const both = select('3', 6080);
      window.__frame(6120); const bothAdvanced = positions();
      controls.setControlValue('hidden', '1'); runtime.wakeAnimationRuntime(); window.__frame(6160);
      window.__frame(6200);
      const blocked = positions(), sleeping = window.__pendingFrames() === 0;
      controls.setControlValue('hidden', '0');
      const restarted = select('1', 9000);
      // Mutating a guard inside its selected branch must not select another branch.
      runtime.resetAnimationRuntime(); controls.resetControlState();
      const program = entry.animation_geometry.program;
      const start = program.commands.findIndex(command => command.op === 'if') + 1;
      program.commands.splice(start, 0,
        {op: 'set', variable: 'mode', expression: {kind: 'literal', value: 2}},
        {op: 'set', variable: 'hidden', expression: {kind: 'literal', value: 1}});
      runtime.registerAnimatedMesh(mesh, entry.animation_geometry.track_id, entry.animation_geometry);
      window.__frame(0); const selectedBranch = positions();
      runtime.resetAnimationRuntime();
      return {registered, first, advanced, second, secondAdvanced, both, bothAdvanced,
        blocked, sleeping, restarted, selectedBranch,pausedControls,resumed,
        stable: mesh.geometry.attributes.position === attributes.position &&
          mesh.geometry.attributes.normal === attributes.normal};
    }""", entry)
    def positions(first, second):
        first = first if target_size else 0
        return [first + 2 * second, 0, 0, 1 + 2 * first + 4 * second, 0, 0, 6 * second, 1, 0]
    initial, advanced = .5, .5 * (math.sin(.004 * 30) + 1)
    later = .5 * (math.sin(.008 * 30) + 1)
    assert result["registered"] and result["stable"] and result["sleeping"]
    assert result['pausedControls'] and result['resumed'] == result['second']
    assert result["first"] == pytest.approx(positions(initial, 0))
    assert result["advanced"] == pytest.approx(positions(advanced, 0))
    assert result["second"] == pytest.approx(positions(0, initial))
    assert result["secondAdvanced"] == pytest.approx(positions(0, advanced))
    assert result["both"] == pytest.approx(positions(advanced, advanced))
    assert result["bothAdvanced"] == pytest.approx(positions(later, later))
    assert result["blocked"] == pytest.approx(positions(0, 0))
    assert result["restarted"] == result["selectedBranch"] == pytest.approx(positions(initial, 0))


@pytest.mark.parametrize("source, values, expected", [
    ("$a == 1 && ($b != 0 || !$c)", {"a": 1, "b": 0, "c": 0}, True),
    ("$a == 1 && ($b != 0 || !$c)", {"a": 0, "b": 1, "c": 0}, False),
    ("($a >= .5 && $a <= 1.) || $b < -1", {"a": .75, "b": 0}, True),
    ("$a > 1 || $a !== 1", {"a": 1}, False),
    ("!($a === 1) && $b", {"a": 0, "b": 2}, True),
    ("($a + .5) * 2 == 3", {"a": 1}, True),
])
def test_shared_condition_compiler_and_runtime_agree(module_page, source, values, expected):
    from core.ini.condition import compile_expression

    expression = compile_expression(source)
    result = module_page.evaluate("""async ({expression, values}) => {
      const {evaluateCondition, compareValues} = await import('./js/editing/conditions.js');
      const controls = await import('./js/editing/control-state.js');
      controls.resetControlState();
      for (const [name, value] of Object.entries(values)) controls.setControlValue(name, String(value));
      const shared = Object.fromEntries(Object.keys(values).map(name => [name, controls.getControlValue(name)]));
      return {condition: evaluateCondition(expression, {variables: shared, dt: 0}),
        controls: controls.dnfSatisfied([[{var: 'a', value: String(values.a), negate: false}]]),
        comparison: compareValues(shared.a, '==', String(values.a))};
    }""", {"expression": expression, "values": values})
    assert result == {"condition": expected, "controls": True, "comparison": True}


def test_sparse_compute_overlay_retains_rest_geometry_and_independent_pass_state(module_page):
    prepare_compute_clock(module_page)
    result = module_page.evaluate("""() => {
      const runtime = window.__animation, controls = window.__controls, mesh = window.__mesh;
      const append = window.__appendGeometry, variable = window.__variable;
      mesh.userData.humanoidRestPositions = new Float32Array([10,0,0, 11,0,0, 10,1,0]);
      mesh.userData.humanoidRestNormals = new Float32Array([0,0,1, 0,0,1, 0,0,1]);
      window.__position.array.set(mesh.userData.humanoidRestPositions);
      window.__normal.array.set(mesh.userData.humanoidRestNormals);
      controls.setControlValue('input01', '1'); controls.setControlValue('input02', '0');
      const commands = ['input01','input02'].flatMap((input, pass) => [
        window.__advance('phase' + pass, pass + 1, window.__enabled(input)),
        {op: 'dispatch', track_id: 'track-01', kind: 'shape', pass,
          phase: variable('phase' + pass)},
      ]);
      const registered = runtime.registerAnimatedMesh(mesh, 'track-01', {
        kind: 'gimi_compute', program_id: 'program-01', track_id: 'track-01', vertex_count: 3,
        program: {external_variables: ['input01','input02'], initials: {phase0: 0.2, phase1: 0.3}, commands},
        overlay: true, position_only: true, pose: null,
        shape_passes: [[1,0,0, 1,0,0, 1,0,0], [0,2,0, 0,2,0, 0,2,0]].map(deltas => ({
          deltas: append(new Float32Array(deltas)), weight_operation: {kind: 'linear'}})),
      });
      window.__frame(0);
      const first = [...window.__position.array];
      controls.setControlValue('input02', '1'); runtime.wakeAnimationRuntime();
      window.__frame(100); window.__frame(200);
      const both = [...window.__position.array];
      controls.setControlValue('input01', '0'); runtime.wakeAnimationRuntime();
      window.__frame(300); window.__frame(400);
      const independent = [...window.__position.array];
      controls.setControlValue('input02', '0'); runtime.wakeAnimationRuntime(); window.__frame(500);
      const frozen = [...window.__position.array], sleeping = window.__pendingFrames() === 0;
      runtime.resetAnimationRuntime();
      return {registered, first, both, independent, frozen, sleeping,
        stable: window.__position === mesh.geometry.attributes.position,
        normals: [...window.__normal.array], baseline: [...mesh.userData.basePositions]};
    }""")
    assert result['registered'] and result['stable'] and result['sleeping']
    assert result['first'] == pytest.approx([10.2,0.6,0, 11.2,0.6,0, 10.2,1.6,0])
    assert result['both'][0] > result['first'][0]
    assert result['both'][1] > result['first'][1]
    assert result['independent'][0] == pytest.approx(result['both'][0])
    assert result['independent'][1] > result['both'][1]
    assert result['frozen'] == result['independent']
    assert result['normals'] == [0,0,1] * 3
    assert result['baseline'] == [0,0,0,1,0,0,0,1,0]


def test_menu_header_delete_stages_cleanup_and_keeps_shape_sliders(module_page):
    module_page.route('**/js/mesh/visibility.js', lambda route: route.fulfill(
        content_type='text/javascript', body="""
export {getControlValue as getToggleValue, setControlValue as setToggleValue}
  from '../editing/control-state.js';
export {syncViews as refreshAll} from '../scene/view-sync.js';
"""))
    module_page.route('**/js/ui/dialogs.js', lambda route: route.fulfill(
        content_type='text/javascript', body="""
export const confirmDialog = async () => window.deferConfirmation
  ? new Promise(resolve => { window.answerConfirmation = resolve; }) : window.confirmAnswer;
export const alertDialog = async message => window.menuErrors.push(message);
"""))
    module_page.evaluate("""async () => {
      const html = new DOMParser().parseFromString(await (await fetch('/')).text(), 'text/html');
      const panel = html.querySelector('#menu-panel');
      document.body.replaceChildren(panel);
      const {buildMenuPanel} = await import('./js/panels/menu-panel.js');
      const shape = {kind:'shape_slider',name:'Amount',var:'Amount',min:0,max:1,step:0.1,default:0.5};
      const menu = {mode:{name:'Mode',var:'Mode',values:['0','1'],default:'0',slot:1}, shape};
      window.menuCalls = []; window.menuErrors = []; window.menuChanges = [];
      window.confirmAnswer = false;
      window.pywebview = {api:{delete_menu_toggles: async path => {
        window.menuCalls.push(path); return window.menuResult || {ok:true,pending:true};
      }}};
      const context = {modPath:'fixture-mod', onChange:async change => {
        window.menuChanges.push(change); buildMenuPanel({shape}, context);
      }};
      window.menuDeleteFixture = {build:buildMenuPanel, menu, context};
      buildMenuPanel(menu, context);
    }""")
    button = module_page.locator('#menu-delete-btn')
    assert button.is_visible()
    assert module_page.locator('#menu-panel > .panel-hdr > #menu-delete-btn').count() == 1
    assert button.get_attribute('aria-label') == 'Delete menu toggles'
    button.click()
    module_page.wait_for_function("!document.querySelector('#menu-delete-btn').disabled")
    assert module_page.evaluate('window.menuCalls') == []
    module_page.evaluate("window.confirmAnswer = true; window.menuResult = {error:'fixture rejection'}")
    button.click()
    module_page.wait_for_function('window.menuErrors.length === 1')
    assert module_page.locator('.menu-item').count() == 2
    assert module_page.evaluate('window.menuChanges') == []
    module_page.evaluate('window.menuResult = null')
    button.click()
    module_page.wait_for_function("document.querySelector('#menu-delete-btn').hidden")
    assert module_page.locator('.menu-slider').count() == 1
    assert module_page.evaluate('window.menuChanges') == [{'type': 'delete'}]
    module_page.evaluate("""() => {
      const {build,menu,context} = window.menuDeleteFixture;
      window.deferConfirmation = true; build(menu, context);
    }""")
    button.click()
    module_page.wait_for_function("typeof window.answerConfirmation === 'function'")
    module_page.evaluate("""() => {
      const {build,menu} = window.menuDeleteFixture;
      build(menu, {modPath:'other-mod', readOnly:true});
      window.answerConfirmation(true);
    }""")
    module_page.wait_for_function("!document.querySelector('#menu-delete-btn').disabled")
    assert not button.is_visible()
    assert module_page.evaluate('window.menuCalls') == ['fixture-mod', 'fixture-mod']


def test_shape_slider_applies_once_after_it_settles_or_on_release(module_page):
    module_page.route('**/js/mesh/visibility.js', lambda route: route.fulfill(
        content_type='text/javascript', body="""
export {getControlValue as getToggleValue, setControlValue as setToggleValue}
  from '../editing/control-state.js';
export {syncViews as refreshAll} from '../scene/view-sync.js';
"""))
    result = module_page.evaluate("""async () => {
      document.body.innerHTML = '<div id="menu-panel"><div id="menu-list"></div></div>';
      const {buildMenuPanel} = await import('./js/panels/menu-panel.js');
      const {getToggleValue, setToggleValue} = await import('./js/mesh/visibility.js');
      const shape = {kind:'shape_slider',name:'Amount',var:'Amount',min:0,max:1,step:0.1,default:0};
      setToggleValue('Amount', '0');
      buildMenuPanel({shape}, {modPath:'fixture-mod'});
      const slider = document.querySelector('.menu-slider');
      const label = document.querySelector('.menu-slider-item .menu-value');
      const drag = value => { slider.value = value; slider.dispatchEvent(new Event('input', {bubbles:true})); };
      const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
      const out = {};
      drag('0.2'); drag('0.4'); drag('0.6');
      out.labelDuringDrag = label.textContent;
      out.appliedDuringDrag = getToggleValue('Amount');
      await wait(400);
      out.appliedAfterSettle = getToggleValue('Amount');
      drag('0.8');
      slider.dispatchEvent(new Event('change', {bubbles:true}));
      out.appliedOnRelease = getToggleValue('Amount');
      return out;
    }""")
    assert result == {
        'labelDuringDrag': '0.60',
        'appliedDuringDrag': '0',
        'appliedAfterSettle': '0.6',
        'appliedOnRelease': '0.8',
    }


def test_default_animation_lookup_follows_name_list_priority_then_own_sequence_shared(module_page):
    result = module_page.evaluate('''async () => {
      const {setDefaultAnimations, findDefaultAnimationId, gameKindFromPayload} = await import('./js/app/default-animation.js');
      const {viewerState} = await import('./js/app/state.js');
      const {setGameProfiles} = await import('./js/app/game-profiles.js');
      setGameProfiles({games: [
        {id: 'genshin', label: 'Genshin Impact', assetType: 'GIMI', view: {uprightRotation: false, initialRotationYDeg: 0}},
        {id: 'zzz', label: 'Zenless Zone Zero', assetType: 'ZZMI', view: {uprightRotation: true, initialRotationYDeg: 0}},
        {id: 'wuwa', label: 'Wuthering Waves', assetType: 'WWMI', view: {uprightRotation: true, initialRotationYDeg: 180}},
        {id: 'hsr', label: 'Honkai: Star Rail', assetType: null, view: {uprightRotation: false, initialRotationYDeg: 0}},
      ]});
      const state = {
        clips: [{id: 'x1', name: 'Idle', shared: true}, {id: 'x2', name: 'Lib / Dash', clip: 'Dash', shared: true}, {id: 'c1', name: 'Walk'}, {id: 'c2', name: 'Idle'}],
        sequences: [{id: 's1', name: 'Combo'}],
      };
      viewerState.gameKind = 'GIMI';
      setDefaultAnimations({GIMI: 'idle'});
      const matched = findDefaultAnimationId(state);
      setDefaultAnimations({GIMI: 'COMBO'});
      const sequence = findDefaultAnimationId(state);
      setDefaultAnimations({GIMI: 'Missing; ; combo ;Walk'});
      const listed = findDefaultAnimationId(state);
      setDefaultAnimations({GIMI: 'walk;Combo'});
      const ordered = findDefaultAnimationId(state);
      setDefaultAnimations({GIMI: 'Missing'});
      const unmatched = findDefaultAnimationId(state);
      setDefaultAnimations({GIMI: 'missing;dash'});
      const sharedLabel = findDefaultAnimationId(state);
      setDefaultAnimations({});
      const unset = findDefaultAnimationId(state);
      viewerState.gameKind = null;
      return {
        matched, sequence, listed, ordered, unmatched, sharedLabel, unset,
        kinds: [
          gameKindFromPayload({asset: {type: 'WWMI'}}),
          gameKindFromPayload({game: {id: 'genshin'}}),
          gameKindFromPayload({game: {id: 'zzz'}}),
          gameKindFromPayload({game: {id: 'wuwa'}}),
          gameKindFromPayload({}),
        ],
      };
    }''')
    assert result == {
        'matched': 'c2', 'sequence': 's1', 'listed': 's1', 'ordered': 'c1', 'unmatched': None, 'sharedLabel': 'x2', 'unset': None,
        'kinds': ['WWMI', 'GIMI', 'ZZMI', 'WWMI', None],
    }


def test_upright_rotation_and_game_kind_follow_loaded_game_profiles(module_page):
    result = module_page.evaluate('''async () => {
      const {setGameProfiles} = await import('./js/app/game-profiles.js');
      const {shouldApplyUprightRotation} = await import('./js/scene/camera-frame.js');
      const {gameKindFromPayload} = await import('./js/app/default-animation.js');
      setGameProfiles({games: [
        {id: 'examplegame', label: 'Example Game', assetType: 'EXMI', view: {uprightRotation: true, initialRotationYDeg: 0}},
        {id: 'genshin', label: 'Genshin Impact', assetType: 'GIMI', view: {uprightRotation: false, initialRotationYDeg: 0}},
      ]});
      const flat = {x: 1, y: 1, z: 1};
      const tall = {x: 1, y: 1, z: 3};
      return {
        profileTrue: shouldApplyUprightRotation({gameId: 'examplegame', rawSize: flat}),
        profileFalse: shouldApplyUprightRotation({gameId: 'genshin', rawSize: tall}),
        unknownTall: shouldApplyUprightRotation({gameId: 'unknown', rawSize: tall}),
        unknownFlat: shouldApplyUprightRotation({gameId: 'unknown', rawSize: flat}),
        kind: gameKindFromPayload({game: {id: 'examplegame'}}),
      };
    }''')
    assert result == {
        'profileTrue': True, 'profileFalse': False, 'unknownTall': True,
        'unknownFlat': False, 'kind': 'EXMI',
    }


def _png_data_uri(width, height):
    import base64
    import zlib

    def chunk(kind, body):
        payload = kind + body
        return (struct.pack('>I', len(body)) + payload
                + struct.pack('>I', zlib.crc32(payload) & 0xFFFFFFFF))

    rows = b''.join(b'\x00' + b'\x80\x40\x20\xff' * width for _ in range(height))
    png = (b'\x89PNG\r\n\x1a\n'
           + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))
    return 'data:image/png;base64,' + base64.b64encode(png).decode()


def test_texture_larger_than_gpu_limit_is_rejected_with_its_size(module_page):
    result = module_page.evaluate('''async uri => {
      const factory = await import('./js/mesh/mesh-factory.js');
      const limits = await import('./js/textures/gpu-limits.js');
      const key = 'diffuse::wide.png';
      const events = [];
      window.addEventListener('mod-viewer-texture-load-error', event => events.push(event.detail));
      const attempt = async max => {
        limits.setMaxTextureDimension(max);
        factory.setTextures({[key]: uri});
        try { await factory.reloadTextures([key]); } catch { /* rejection is the contract */ }
        return {usable: factory.hasTexture(key), ready: !!factory.getReadyTextureForPreview(key)};
      };
      const rejected = await attempt(4);
      const accepted = await attempt(16);
      limits.setMaxTextureDimension(Infinity);
      return {rejected, accepted, events};
    }''', _png_data_uri(8, 2))
    assert result['rejected'] == {'usable': False, 'ready': False}
    assert result['accepted'] == {'usable': True, 'ready': True}
    assert [event['oversized'] for event in result['events']] == [
        {'width': 8, 'height': 2, 'max': 4}]


def test_loose_part_dialog_position_option_and_tolerance(module_page):
    result = module_page.evaluate('''async () => {
      const html = await (await fetch('/')).text();
      const doc = new DOMParser().parseFromString(html, 'text/html');
      document.body.append(doc.querySelector('#dialog-backdrop'));
      const {rangeInputDialog} = await import('./js/ui/dialogs.js');
      const options = {label:'Tolerance', min:0, max:0.01, step:0.0001, checkboxKey:'mesh.joinByPosition'};
      const first = rangeInputDialog('Separate', options);
      const checkbox = document.querySelector('#dialog-range-checkbox');
      const input = document.querySelector('#dialog-range-input');
      const initial = [checkbox.checked, input.disabled];
      checkbox.click();
      input.value = '0.001';
      document.querySelector('#dialog-ok').click();
      const selected = await first;
      const second = rangeInputDialog('Separate', options);
      const reset = [checkbox.checked, input.disabled];
      document.querySelector('#dialog-cancel').click();
      return {initial, selected, reset, cancelled:await second};
    }''')
    assert result == dict(initial=[False, True], selected=dict(value=0.001, checked=True),
                          reset=[False, True], cancelled=None)


def test_loose_part_position_tolerance_is_opt_in(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three/webgpu');
      const {findLoosePartGroups} = await import('./js/mesh/loose-parts.js');
      const geometry = new T.BufferGeometry();
      geometry.setAttribute('position', new T.Float32BufferAttribute([
        0,0,0, 1,0,0, 0,1,0, 0.0005,0,0, 2,0,0, 2,1,0
      ], 3));
      geometry.setIndex([0,1,2,3,4,5]);
      const mesh = new T.Mesh(geometry);
      const count = options => findLoosePartGroups(mesh, options).length;
      const counts = [count({tolerance:0.001}), count({byPosition:true}),
        count({byPosition:true,tolerance:0.001})];
      geometry.dispose();
      return counts;
    }''')
    assert result == [2, 2, 1]
