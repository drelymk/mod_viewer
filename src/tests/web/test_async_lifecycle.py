"""Delayed UI work must remain scoped to its original model or preference request."""

import pytest


def test_preference_change_during_failed_save_drains_latest_values(module_page):
    assert module_page.evaluate("""async () => {
      const {createPreferencePersistence} = await import('./js/ui/preference-persistence.js');
      const writes = [];
      let release, started, retried;
      const first = new Promise(resolve => started = resolve);
      const second = new Promise(resolve => retried = resolve);
      window.pywebview = {api:{get:async()=>({value:{}}), set:async changes=>{
        writes.push(changes);
        if (writes.length===1) {
          started();
          await new Promise(resolve => release = resolve);
        } else retried();
        return {error:'save failed'};
      }}};
      const prefs = createPreferencePersistence({getMethod:'get',setMethod:'set',apply:()=>{}});
      await prefs.ready;
      prefs.change('grid', true);
      await first;
      prefs.change('wireframe', true);
      release();
      await second;
      await new Promise(resolve => setTimeout(resolve, 0));
      window.pywebview.api.set = async changes => { writes.push(changes); return {}; };
      await prefs.retry();
      return writes;
    }""") == [{"grid": True}, {"grid": True, "wireframe": True}, {"grid": True, "wireframe": True}]


@pytest.mark.parametrize("phase", ["queued", "rejected", "refresh"])
def test_humanoid_reset_does_not_mutate_new_session(module_page, phase):
    assert module_page.evaluate("""async phase => {
      const {createHumanoidRigEditSession} = await import('./js/weight-rig/humanoid-rig-edit-session.js');
      const {HUMANOID_CONTROL_RIG_VERSION:version} = await import('./js/weight-rig/humanoid-control-rig.js');
      let release, started, writes=0, changes=0;
      const ready = new Promise(resolve => started = resolve);
      const pause = () => new Promise(resolve => { release = resolve; started(); });
      const session = createHumanoidRigEditSession({
        getKnownMeshes:()=>[{userData:{modPath:'first'}}],
        notifyChanged:()=>changes++,
        clearPersist:async()=>{
          writes++;
          if(phase==='rejected'){await pause(); throw new Error('old save');}
          return {saved:true};
        },
        refreshHumanoidRig:pause,
      });
      session.setMetadata({version,controls:{}});
      const pending=session.reset();
      if(phase!=='queued') await ready;
      session.resetSession();
      const before=changes;
      release?.();
      const result=await pending;
      return result.stale && !session.snapshot().error && !session.snapshot().saving &&
        before===changes && writes===(phase==='queued'?0:1);
    }""", phase)


@pytest.mark.parametrize("failure", ["core", "panel"])
def test_optional_rig_activation_shares_retry_after_failure(module_page, failure):
    module_page.route("**/weight-rig-core.js", lambda route: route.fulfill(
        content_type="text/javascript", body="""
        export const weightRigApi={setRigMetadata(){
          if(window.phase==='core' && ++window.attempts===1) throw Error('core');
        },setHumanoidRigMetadata(){}};
        export function setWeightRigAssetContext(){}
        export function registerWeightRigMesh(){window.registered++;}
        export function unregisterWeightRigMesh(){window.registered--;}
        """))
    module_page.route("**/weight-rig-panel.js", lambda route: route.fulfill(
        content_type="text/javascript", body="""
        export function initWeightRigPanel(){if(window.phase==='panel' && ++window.attempts===1) throw Error('first initialization');}
        """))
    for module in ["rig-overlay-controller", "weight-rig-status"]:
        module_page.route(f"**/{module}.js", lambda route: route.fulfill(content_type="text/javascript", body="export {};"))
    assert module_page.evaluate("""async phase => {
      window.phase=phase;
      window.attempts=window.registered=0;
      const boundary=await import('./js/weight-rig/weight-rig-feature.js');
      boundary.registerSkinningMesh({});
      const load=boundary.loadWeightRigFeature;
      const failed=await Promise.allSettled([load(),load()]);
      if(!failed.every(item=>item.status==='rejected')||boundary.getLoadedWeightRigFeature()) return false;
      const [a,b]=await Promise.all([load(),load()]);
      return a===b && a===boundary.getLoadedWeightRigFeature() && attempts===2 && registered===1;
    }""", failure)


def test_superseded_backdrop_defers_lawn_until_reselected(module_page):
    result = module_page.evaluate("""async () => {
      const T = await import('three/webgpu');
      const {createEnvironmentController} = await import('./js/scene/environment.js');
      const renderer = {getRenderTarget:()=>null, getMRT:()=>null, setMRT:()=>{}, setRenderTarget:()=>{}};
      let count=0, grassStarts=0, started, finish;
      const compiling = new Promise(resolve=>started=resolve);
      const controller = createEnvironmentController({renderer, scene:new T.Scene(),
        ambientLight:new T.AmbientLight(), hemisphereLight:new T.HemisphereLight(), lightTarget:new T.Object3D(),
        precompile:()=>{grassStarts++;},
        precompileBackdrop:async()=>{
          if(++count===2) await new Promise(resolve=>{finish=resolve; started();});
        }});
      await controller.prepare();
      controller.setPreset('outdoor');
      const pending=controller.prepare();
      await compiling;
      controller.setPreset('default');
      finish();
      await pending;
      const cold=grassStarts===0;
      controller.setPreset('outdoor');
      await controller.prepare();
      const warm=grassStarts===1 && controller.getDebugState().grass.shown;
      controller.dispose();
      return {cold,warm,count};
    }""")
    assert result == {"cold": True, "warm": True, "count": 2}
