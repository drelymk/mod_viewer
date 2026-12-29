"""Progressive package preview lifecycle with a delayed native bridge."""

from tests.support.dds_data import dx10_dds
from .payloads import model_payload, solid_texture, split_color_dds, weighted_payload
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


def test_embedded_texture_choice_updates_uv_and_clears(viewer):
    payload = model_payload()
    payload["meshes"]["mesh-00"]["package_material"] = "Slot"
    key = "diffuse::Items/Color.dds"
    status = dict(session="preview", revision=1, done=False, rig_session=None, skinned=[],
                  textures={}, bindings={}, warnings=[])
    payload["metadata"].update(source_kind="game_package", source_read_only=True, asset={},
                               package_mod=dict(character="a", characters=[{"id": "a"}], direct=status.copy()))
    cached = model_payload()
    cached["meshes"]["mesh-00"]["package_material"] = "Slot"
    normal = "normal_map::Items/Surface.dds"
    cached["textures"].update({key: "/sample.dds", normal: "/normal.dds"})
    ready = dict(status, session="next", done=True, textures_complete=True, candidates={key: "color", normal: "normal"},
                 automatic={"mesh-00": {"diffuse": key, "normal_map": normal}},
                 selections={"mesh-00": {"normal_map": None}}, textures=cached["textures"])
    cached["metadata"].update(source_kind="game_package", source_read_only=True, asset={},
                              package_mod=dict(character="a", characters=[{"id": "a"}], direct=ready))
    page = viewer({"model": payload, "cached": cached})
    page.route("**/normal.dds*", lambda route: route.fulfill(
        content_type="image/vnd-ms.dds", body=dx10_dds(bytes([128] * 16), dxgi_format=83)))
    page.route("**/sample.dds*", lambda route: route.fulfill(content_type="image/vnd-ms.dds", body=split_color_dds()))
    page.evaluate("""() => {
      const api = window.pywebview.api;
      api.cancel_package_preview = async () => true;
      window.saved = [];
      api.get_package_preview = () => new Promise(resolve => {window.finish = resolve;});
      api.save_package_texture = async (...args) => {window.saved.push(args); return {saved:true};};
    }""")
    open_model(page, "model")
    wait_loaded(page)
    page.locator("#inspector-tab").click()
    page.locator(".draw-item").click()
    page.wait_for_function("!!window.finish")
    status.update(revision=2, textures_complete=True, done=True, candidates={key: "color"}, textures={key: "/sample.dds"})
    status["suggestions"] = {"mesh-00": {"diffuse": [key, 70]}}
    page.evaluate("status => window.finish(status)", status)
    assert "70%" in page.locator('.package-choices [data-texture-value]:has(canvas)').inner_text()
    page.locator('.package-choices canvas[data-preview-ready="true"]').wait_for()
    assert not page.evaluate("!!window.modViewer.activeMeshes[0].userData.texKey")
    page.locator(".package-choices canvas").click()
    page.locator(".inspector-uv-section summary").click()
    page.locator('.inspector-uv-texture[data-preview-ready="true"]').wait_for()
    page.locator('.package-choices [data-texture-value=""]').click()
    page.wait_for_function("!window.modViewer.activeMeshes[0].userData.texKey")
    assert page.evaluate("window.saved") == [["preview", "mesh-00", "diffuse", value] for value in (key, None)]
    open_model(page, "cached")
    wait_loaded(page)
    assert page.evaluate("window.modViewer.activeMeshes[0].userData.texKey") == key
    page.locator(".draw-item").click()
    page.locator('.package-choices .selected canvas').wait_for()
    assert not page.evaluate("!!window.modViewer.activeMeshes[0].userData.normalMapKey")
    assert "Automatic" in page.locator('.package-choices .selected').first.inner_text()
    assert len(page.evaluate("window.saved")) == 2
    button = page.locator(f'.package-choices [data-texture-value="{normal}"]')
    button.scroll_into_view_if_needed()
    button.locator('canvas[data-preview-ready="true"]').wait_for()
    button.click()
    page.wait_for_function("key => window.modViewer.activeMeshes[0].userData.normalMapKey === key", arg=normal)
    assert page.evaluate("window.modViewer.activeMeshes[0].userData.texKey") == key
    assert page.evaluate("window.saved.at(-1)") == ["next", "mesh-00", "normal_map", normal]


def test_linked_texture_picker_preserves_overrides_through_late_rig_status(viewer):
    payload = model_payload()
    payload["meshes"]["mesh-00"].update(package_material="Slot", texture_pending=True, blend_mode="masked")
    asset = "diffuse::asset/root/Original.dds"
    mod = "diffuse::Items/Replacement.dds"
    status = dict(session="linked", revision=1, done=False, rig_session=None, skinned=[],
                  textures={}, bindings={}, warnings=[])
    payload["metadata"].update(source_kind="game_package", source_read_only=True, asset={},
                               package_mod=dict(character="a", characters=[{"id": "a"}], direct=status.copy()))
    page = viewer({"linked": payload})
    page.route("**/*.dds*", lambda route: route.fulfill(content_type="image/vnd-ms.dds", body=split_color_dds()))
    page.evaluate("""() => {
      const api = window.pywebview.api;
      window.polls = [];
      api.get_package_preview = () => new Promise(resolve => window.polls.push(resolve));
      api.save_package_texture = async (...args) => {window.choice = args; return {saved:true};};
    }""")
    open_model(page, "linked")
    wait_loaded(page)
    page.wait_for_function("window.polls.length === 1")
    status.update(revision=2, textures_complete=True, candidates={asset: "resolved", mod: "color"},
                  bindings={"mesh-00": asset}, automatic={"mesh-00": {"diffuse": asset}},
                  textures={asset: "/original.dds", mod: "/mod.dds"}, selections={"mesh-00": {"diffuse": None}})
    page.evaluate("status => window.polls[0](status)", status)
    page.wait_for_function("window.polls.length === 2")
    assert page.evaluate("""() => {
        const mesh = window.modViewer.activeMeshes[0];
        return !mesh.userData.texKey && mesh.geometry.drawRange.count === Infinity;
    }""")
    page.locator("#inspector-tab").click()
    page.locator(".draw-item").click()
    assert "Original (Asset)" in page.locator(f'[data-texture-value="{asset}"]').inner_text()
    page.locator(f'[data-texture-value="{mod}"]').click()
    page.wait_for_function("key => window.modViewer.activeMeshes[0].userData.texKey === key", arg=mod)
    status.update(revision=3, done=True, selections={"mesh-00": {"diffuse": mod}})
    page.evaluate("status => window.polls[1](status)", status)
    page.wait_for_function("!document.getElementById('weight-rig-panel').inert")
    assert page.evaluate("window.modViewer.activeMeshes[0].userData.texKey") == mod
    assert page.evaluate("window.choice") == ["linked", "mesh-00", "diffuse", mod]
