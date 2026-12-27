"""Progressive package preview lifecycle with a delayed native bridge."""

from .payloads import solid_texture, weighted_payload
from .support import bridge_calls, expand_weight_rig_sections, open_model, wait_loaded


def test_direct_package_updates_live_meshes_and_preserves_manual_pose(viewer):
    payload, weights = weighted_payload(include_ineligible=True)
    payload["meshes"]["mesh-00"]["skinning_available"] = False
    payload["meshes"]["mesh-01"].update(texture_pending=True, blend_mode="translucent")
    status = dict(session="session-a", revision=1, done=False, rig_complete=False,
                  rig_session=None, skinned=[], bindings={}, textures={}, warnings=[])
    payload["metadata"].update(
        source_kind="game_package", source_read_only=True, asset={"rig_session": None},
        package_mod=dict(character="a", characters=[{"id": "a"}, {"id": "b"}], direct=status.copy()))
    bones = [dict(name=f"Joint{i}", parent=i - 1, translation=[0, i, 0], rotation=[0, 0, 0, 1])
             for i in range(3)]
    weights["game_rigs"] = {"rig": dict(id="rig", version=2, bones=bones, animations=[])}
    weights["meshes"]["mesh-00"].update(game_rig_id="rig", game_bone_map={"0": 1, "1": 2})
    broken = {**payload, "_fixture_missing_geometry": True}
    page = viewer({"model": payload, "fixture-weights": weights, "broken": broken})
    page.evaluate("""() => {
      const api = window.pywebview.api;
      window.polls = [];
      window.cancelled = [];
      api.cancel_package_preview = async id => window.cancelled.push(id);
      api.get_package_preview = (id, rev) => new Promise(resolve => {
        window.polls.push({id, rev, resolve});
      });
      api.get_asset_skinning_preview = async () => {
        const data = await window.__fixtureLoad('fixture-weights');
        if (window.complete) data.game_rigs.rig.animations = [{id:'clip', name:'Clip'}];
        return data;
      };
      api.load_package_mod_character = async (...args) => {
        window.changed = args;
        const data = await window.__fixtureLoad('model');
        const info = data.metadata.package_mod;
        info.character = 'b';
        info.direct.session = 'session-b';
        return data;
      };
    }""")
    open_model(page, "model")
    wait_loaded(page, 2)
    assert bridge_calls(page, "load") == [["model", False, True]]
    page.wait_for_function("window.polls.length === 1")
    assert page.evaluate("document.getElementById('weight-rig-panel').inert")
    assert page.evaluate("window.modViewer.activeMeshes[1].geometry.drawRange.count") == 0
    page.evaluate("""async () => {
      const {setManualMeshVisibility, setManualTexOverride} = await import('./js/mesh/mesh-state.js');
      window.before = [...window.modViewer.activeMeshes];
      setManualTexOverride(window.before[0], null);
      setManualMeshVisibility(window.before[1], false);
    }""")
    key = "diffuse::folder/fixture.png"
    status.update(revision=2, textures_complete=True, bindings=dict.fromkeys(payload["meshes"], key),
                  textures={key: solid_texture((255, 128, 0))}, rig_session="early", skinned=["mesh-00"])
    page.evaluate("status => window.polls[0].resolve(status)", status)
    page.wait_for_function("window.polls.length === 2")
    assert page.evaluate("""async key => {
      const factory = await import('./js/mesh/mesh-factory.js');
      return !!factory.getTexturePreviewSource(key) && !factory.getReadyTextureForPreview(key);
    }""", key)
    assert page.evaluate("""() => {
      const [a,b] = window.modViewer.activeMeshes;
      return a === before[0] && b === before[1] && !b.visible && !a.userData.texKey &&
        a.userData.skinningAvailable && a.userData.texturePool.length === 1 && !!b.userData.texKey;
    }""")
    page.locator("#weight-rig-tab").click()
    expand_weight_rig_sections(page)
    page.evaluate("""async () => {
      window.rig = (await import('./js/weight-rig/weight-rig-core.js')).weightRigApi;
    }""")
    page.wait_for_function("!!window.rig.getModelRigState().model")
    page.evaluate("""() => {
      rig.setRigJointRotation(1,[0,0,Math.SQRT1_2,Math.SQRT1_2]);
      rig.finishRigJointPose(1);
      window.complete = true;
    }""")
    normal = "normal_map::folder/surface.png"
    status["textures"][normal] = solid_texture((128, 128, 0))
    status.update(revision=3, done=True, rig_complete=True, normal_bindings={"mesh-01": normal})
    page.evaluate("status => polls[1].resolve(status)", status)
    page.wait_for_function("window.rig.getRigAnimationState().clips.length === 1")
    assert page.evaluate("rig.hasManualPose() && !rig.getRigAnimationState().selected")
    assert page.evaluate("before[1].userData.normalMapKey") == normal
    assert page.evaluate("before[1].userData.texKey") == key
    page.locator("#package-character").select_option("b")
    page.wait_for_function("window.polls.length === 3")
    assert page.evaluate("window.changed") == ["model", "b", False, True]
    assert page.evaluate("window.cancelled") == ["session-a"]
    open_model(page, "model")
    page.wait_for_function("window.polls.length === 4")
    status["session"] = "session-b"
    page.evaluate("status => polls[2].resolve(status)", status)
    assert page.evaluate("window.cancelled") == ["session-a", "session-b"]
    assert page.evaluate("!window.modViewer.activeMeshes[0].userData.skinningAvailable")
    page.evaluate("polls[3].resolve({error:'Preview ended'})")
    page.wait_for_function("!document.getElementById('weight-rig-panel').inert")
    assert page.evaluate("window.modViewer.activeMeshes[1].geometry.drawRange.count === Infinity")
    open_model(page, "broken")
    page.locator("#dialog-backdrop.show").wait_for()
    assert page.evaluate("window.cancelled") == ["session-a", "session-b", "session-a", "session-a"]
    assert page.evaluate("window.modViewer.activeMeshes.length") == 0
