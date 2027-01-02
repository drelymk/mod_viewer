"""Selection reaches the Inspector without changing staged source state."""

import math

import pytest

from core.materials.profiles import material_profile_for

from .payloads import append_stream, controlled_payload, model_payload, textured_payload
from .support import bridge_calls, open_model, project_mesh_points, wait_loaded, widen_for_viewport_clicks


@pytest.mark.parametrize("order", ["older-first", "newer-first", "controls", "failure"])
def test_inspector_kind_tracks_coalesced_live_override(viewer, order):
    payload = model_payload(2)
    profile = material_profile_for("genshin", "gimi").to_metadata()
    payload["metadata"].update(source_kind="zip", source_read_only=True,
                               material_profiles={profile["id"]: profile})
    for i, mesh in enumerate(payload["meshes"].values()):
        mesh.update(source="source-01.ini", material_profile_id=profile["id"],
                    material_kind_override="hair" if i == 0 else None)
    page = viewer({"fixture-01": payload})
    open_model(page, "fixture-01")
    wait_loaded(page, 2)
    page.evaluate("""async () => {
      const base = await window.__fixtureLoad('fixture-01', false);
      window.kindRequests = [];
      const request = (path, choices) => new Promise((resolve,reject) => {
        const meshes = structuredClone(base.meshes);
        for (const choice of choices || []) {
          for (const mesh of Object.values(meshes)) {
            if (mesh.component === choice.component)
              mesh.material_kind_override = choice.kind === 'auto' ? null : choice.kind;
          }
        }
        window.kindRequests.push({resolve:()=>resolve({meshes, controls:base.controls, state:base.state,
          material_profiles:base.metadata.material_profiles}), reject});
      });
      window.pywebview.api.get_mesh_semantics = request;
      window.pywebview.api.get_semantic_state = request;
    }""")
    page.locator("#inspector-tab").click()
    headers = page.locator(".group-hdr .group-name")
    control = page.locator(".inspector-material-kind-control")
    headers.nth(0).click()
    assert control.input_value() == "hair"
    control.select_option("auto")
    page.wait_for_function("window.kindRequests.length === 1")
    if order == "controls":
        page.evaluate("() => { void window.modViewer.refreshSemanticState(); }")
    else:
        headers.nth(1).click()
        control.select_option("eye")
        headers.nth(0).click()
    page.wait_for_function("window.kindRequests.length === 2")
    if order == "older-first":
        page.evaluate("window.kindRequests[0].resolve()")
        page.wait_for_function("window.modViewer.activeMeshes[0].userData.materialKindOverride === 'hair'")
    if order == "failure":
        page.evaluate("window.kindRequests[1].reject(Error('fixture failure'))")
        page.locator("#dialog-backdrop.show").wait_for()
        page.locator("#dialog-ok").click()
        page.wait_for_function("window.kindRequests.length === 3")
        page.evaluate("window.kindRequests[2].resolve()")
    else:
        page.evaluate("window.kindRequests[1].resolve()")
    page.wait_for_function("window.modViewer.activeMeshes[0].userData.materialKindOverride === null")
    if order != "older-first":
        page.evaluate("window.kindRequests[0].resolve()")
    if order == "controls":
        headers.nth(0).click()
    page.wait_for_function("""() => {
      const control = document.querySelector('.inspector-material-kind-control');
      return control && !control.disabled && control.value === 'auto';
    }""")
    assert control.input_value() == "auto"
    assert page.evaluate("window.modViewer.activeMeshes[0].userData.componentDescriptor.getMaterialKind()") is None
    if order != "controls":
        headers.nth(1).click()
        assert control.input_value() == ("auto" if order == "failure" else "eye")


def test_ini_header_remove_failure_retry_sibling_identity_last_ini_and_read_only(viewer):
    payload = model_payload(4)
    inis = ['one/Part.ini', 'one/Part.ini', 'one/Other.ini', 'two/Part.ini']
    for mesh, ini in zip(payload['meshes'].values(), inis):
        mesh['source'] = ini.split('/')[0]
        mesh['identity']['source'] = ini
        mesh['sources'][0]['ini'] = ini
    archive = model_payload()
    archive['metadata'].update(source_kind='zip', source_read_only=True)
    page = viewer({'fixture-01': payload, 'fixture-02': archive})
    page.evaluate("""() => {
      const api = window.pywebview.api, load = api.load_mod, remove = api.remove_ini;
      const removed = new Map();
      api.load_mod = async (...args) => {
        const payload = await load(...args), names = removed.get(args[0]) || [];
        payload.meshes = Object.fromEntries(Object.entries(payload.meshes)
          .filter(([, mesh]) => !names.includes(mesh.identity.source)));
        return payload;
      };
      api.remove_ini = async (path, ini) => {
        const result = await remove(path, ini);
        if (result.saved) removed.set(path, [...(removed.get(path) || []), ini]);
        return result;
      };
    }""")
    open_model(page, 'fixture-01')
    wait_loaded(page, 4)
    assert page.locator('.mesh-ini-hdr .group-name').all_text_contents() == ['one/Part.ini', 'one/Other.ini']
    menu = page.locator('.mesh-context-menu [data-i18n="mesh.removeIni"]')
    first = page.locator('.mesh-ini-hdr').first
    first.locator('.group-toggle').click()
    first.click(button='right')
    assert menu.inner_text() == 'Remove'
    page.evaluate("window.__bridge.results.iniRemove = {error:'synthetic save failure'}")
    menu.click()
    page.locator('#dialog-backdrop.show').wait_for()
    assert 'synthetic save failure' in page.locator('#dialog-message').inner_text()
    page.locator('#dialog-ok').click()
    assert page.evaluate('window.modViewer.activeMeshes.length') == 4
    page.evaluate("""() => {
      window.__bridge.results.iniRemove = {saved:true};
      window.__bridge.blocked.iniRemove = true;
    }""")
    first.click(button='right')
    menu.click()
    page.wait_for_function('window.__bridge.calls.filter(call => call.name === "iniRemove").length === 2')
    assert page.evaluate("window.modViewer.switchMod('fixture-02')") is False
    page.evaluate("window.__bridge.release('iniRemove')")
    wait_loaded(page, 2)
    assert bridge_calls(page, 'iniRemove') == [['fixture-01', 'one/Part.ini']] * 2
    assert page.locator('.mesh-ini-hdr .group-name').all_text_contents() == []
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.userData.identity.source)') == ['one/Other.ini', 'two/Part.ini']
    for remaining in (1, 0):
        page.locator('.mesh-src-hdr').first.click(button='right')
        menu.click()
        page.wait_for_function('count => window.modViewer.activeMeshes.length === count', arg=remaining)
        page.wait_for_function('!document.querySelector("#loading").classList.contains("show")')
    assert page.locator('.mesh-src-hdr').count() == 0
    assert bridge_calls(page, 'export') == []
    assert not page.locator('#dialog-backdrop.show').count()
    open_model(page, 'fixture-02')
    wait_loaded(page)
    page.locator('.mesh-src-hdr').click(button='right')
    assert page.locator('.mesh-context-menu:visible').count() == 0
    assert len(bridge_calls(page, 'iniRemove')) == 4


def test_unavailable_texture_selection_reports_localized_error_without_mutation(viewer):
    payload = textured_payload()
    unavailable = 'diffuse::texture-03.dds'
    payload['texture_pools']['pool-01'].append({
        'tex_key': unavailable, 'file': 'texture-03.dds', 'label': 'texture-03'})
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.locator('#inspector-tab').click()
    page.locator('.draw-item').click()
    messages = []
    for locale in ('en', 'zh-CN', 'ja', 'ko', 'es', 'ru'):
        page.evaluate("""async locale => {
          const {setLocale} = await import('./js/i18n/index.js');
          setLocale(locale);
        }""", locale)
        page.locator(f'.inspector-texture-option[data-texture-value="{unavailable}"]').click()
        page.locator('#dialog-backdrop.show').wait_for()
        message = page.locator('#dialog-message').inner_text()
        expected = page.evaluate("""async () => {
          const {t} = await import('./js/i18n/index.js');
          return t('texture.loadFailed', {file: 'texture-03.dds'});
        }""")
        assert message == expected
        messages.append(message)
        page.locator('#dialog-ok').click()
        assert page.evaluate('window.modViewer.activeMeshes[0].userData.manualTexOverride === undefined')
    assert len(set(messages)) == len(messages)
    assert bridge_calls(page, 'textures') == []
    assert bridge_calls(page, 'export') == []
    page.locator('.inspector-texture-option[data-texture-value="diffuse::texture-02.png"]').click()
    page.wait_for_function('window.modViewer.activeMeshes[0].userData.manualTexOverride === "diffuse::texture-02.png"')
    assert len(bridge_calls(page, 'textures')) == 1
    page.locator('.inspector-manage-textures').click()
    page.evaluate("""() => {
      window.pywebview.api.pick_texture_file = async () => ({
        error: 'untranslated fixture error', error_code: 'texture_load_failed', file: 'texture-03.dds'
      });
    }""")
    page.locator('#texm-add').click()
    page.locator('#texm-list [role="alert"]').wait_for()
    assert page.locator('#texm-list [role="alert"]').inner_text() == messages[-1]
    page.evaluate("""async () => {
      const {setLocale} = await import('./js/i18n/index.js');
      setLocale('en');
    }""")
    assert page.locator('#texm-list [role="alert"]').inner_text() == messages[0]
    assert page.locator('.texm-row').count() == 3
    page.locator('.texm-map-cell').first.click()
    assert page.locator('#texm-list [role="alert"]').inner_text() == messages[0]
    assert len(bridge_calls(page, 'textures')) == 1


def test_delayed_texture_load_errors_only_report_the_current_manual_choice(viewer):
    payload = textured_payload()
    for index in (3, 4):
        key = f'diffuse::texture-{index:02d}.dds'
        payload['textures'][key] = f'/fixture-{index:02d}.dds'
        payload['texture_pools']['pool-01'].append({
            'tex_key': key, 'label': f'texture-{index:02d}'})
    page = viewer({'fixture-01': payload})
    pending = []
    page.route('**/fixture-03.dds', lambda route: route.fulfill(
        status=200, content_type='image/vnd-ms.dds', body=b'unsupported DDS'))
    page.route('**/fixture-04.dds', lambda route: pending.append(route))
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.evaluate("""() => {
      window.__textureErrors = [];
      window.addEventListener('mod-viewer-texture-load-error', event =>
        window.__textureErrors.push(event.detail.key));
    }""")
    page.locator('#inspector-tab').click()
    page.locator('.draw-item').click()
    page.locator('.inspector-texture-option[data-texture-value="diffuse::texture-03.dds"]').click()
    page.locator('#dialog-backdrop.show').wait_for()
    assert 'texture-03.dds' in page.locator('#dialog-message').inner_text()
    page.locator('#dialog-ok').click()
    with page.expect_request('**/fixture-04.dds'):
        page.locator('.inspector-texture-option[data-texture-value="diffuse::texture-04.dds"]').click()
    page.locator('.inspector-texture-option[data-texture-value="diffuse::texture-02.png"]').click()
    assert len(pending) == 1
    pending[0].fulfill(status=200, content_type='image/vnd-ms.dds', body=b'unsupported DDS')
    page.wait_for_function('window.__textureErrors.includes("diffuse::texture-04.dds")')
    assert page.locator('#dialog-backdrop').is_hidden()
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.manualTexOverride === "diffuse::texture-02.png"')
    assert bridge_calls(page, 'export') == []


def test_key_light_drag_restores_controls_after_capture_loss_and_release(viewer):
    page = viewer({'fixture-01': model_payload()})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    marker = page.evaluate("""async () => {
      const {scene, camera, renderer, controls} = await import('./js/scene/scene.js');
      const {requestRender} = await import('./js/scene/render-scheduler.js');
      const light = scene.children.find(object => object.isDirectionalLight && object.castShadow);
      // The default light starts above the frame; bring its handle into view.
      light.position.copy(controls.target); light.position.x -= 0.4; light.position.y += 0.6; light.position.z += 0.3;
      requestRender();
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const point = light.position.clone().project(camera), rect = renderer.domElement.getBoundingClientRect();
      window.__lightDrag = {canvas: renderer.domElement, controls};
      window.addEventListener('pointerdown', event => window.__lightDrag.pointerId = event.pointerId,
        {capture: true});
      return [rect.left + (point.x + 1) * rect.width / 2, rect.top + (1 - point.y) * rect.height / 2];
    }""")
    for enabled, lose_capture in ((True, True), (False, False)):
        page.evaluate('enabled => window.__lightDrag.controls.enabled = enabled', enabled)
        page.mouse.move(*marker)
        page.mouse.down()
        page.mouse.move(marker[0] + 1, marker[1] + 1)
        assert not page.evaluate('window.__lightDrag.controls.enabled')
        if lose_capture:
            page.evaluate('window.__lightDrag.canvas.releasePointerCapture(window.__lightDrag.pointerId)')
            page.mouse.move(5, 5)
            page.wait_for_function('window.__lightDrag.controls.enabled')
        page.mouse.up()
        assert page.evaluate('window.__lightDrag.controls.enabled') == enabled


def test_environment_light_follows_shown_preset_and_restores_manual_light(viewer):
    page = viewer({'fixture-01': model_payload()})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.evaluate("""async () => {
      const viewer = await import('./js/scene/scene.js');
      const light = viewer.scene.children.find(object => object.isDirectionalLight && object.castShadow);
      const handle = viewer.scene.children.find(object => object.isSprite && object.renderOrder === 1000);
      light.position.copy(viewer.controls.target).addScalar(0.5);
      window.readKey = () => ({
        intensity: light.intensity,
        position: light.position.toArray(),
        direction: light.position.clone().sub(light.target.position).normalize().toArray(),
        handleVisible: handle.visible,
      });
      window.currentPreset = viewer.getEnvironmentPreset;
    }""")
    button = page.locator('#light-btn')
    slider = page.locator('#light-slider')
    checkbox = page.get_by_role('checkbox', name='Environment light')
    button.click()
    slider.fill('40')
    manual = page.evaluate('readKey()')
    assert manual['handleVisible']
    checkbox.check()
    assert checkbox.is_checked()
    assert slider.is_disabled()
    assert slider.input_value() == '100'
    assert page.locator('#light-value').inner_text() == '100%'
    assert page.evaluate('readKey()') == {**manual, 'intensity': 1.5, 'handleVisible': False}
    button.click()

    for preset, direction in (
        ('studio', None),
        ('indoor', '[-0.51, 0.18, -1]'),
        ('outdoor', 'currentPreset().atmosphere.sunDirection'),
        ('sunset', 'currentPreset().atmosphere.sunDirection'),
        ('night', 'currentPreset().backdrop.night.moonDirection'),
        ('default', None),
    ):
        page.locator(f'#environment-tab-{preset}').click()
        page.wait_for_function('id => currentPreset().id === id', arg=preset, timeout=30000)
        shown = page.evaluate('readKey()')
        assert shown['intensity'] == 1.5
        assert not shown['handleVisible']
        if direction is None:
            assert shown['position'] == manual['position']
        else:
            vector = page.evaluate(direction)
            assert shown['direction'] == pytest.approx([axis / math.hypot(*vector) for axis in vector])

    button.click()
    checkbox.uncheck()
    assert slider.is_enabled()
    assert slider.input_value() == '40'
    assert page.evaluate('readKey()') == manual


def test_selection_and_panel_navigation_preserve_loaded_geometry(viewer):
    payload = model_payload(3)
    payload['meshes']['mesh-01']['component'] = 'component-00'
    payload['meshes']['mesh-01']['identity']['component'] = 'component-00'
    for index, mesh in enumerate(payload['meshes'].values()):
        x = index * 2
        mesh['pos'] = append_stream(payload, 'f', [x,0,0, x+1,0,0, x,1,0])
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page, 3)
    page.evaluate("""async () => {
      const THREE = await import('three/webgpu');
      const {camera, controls} = await import('./js/scene/scene.js');
      const {computeModelBounds} = await import('./js/scene/model-bounds.js');
      const {getSelectedMeshes} = await import('./js/scene/selection.js');
      window.__originalMeshes = [...window.modViewer.activeMeshes];
      window.__view = () => ({position: camera.position.toArray(), target: controls.target.toArray()});
      window.__isFramed = () => {
        const center = computeModelBounds(getSelectedMeshes()).getCenter(new THREE.Vector3());
        return controls.target.distanceTo(center) < 1e-6 &&
          camera.getWorldDirection(new THREE.Vector3()).angleTo(center.sub(camera.position)) < 1e-6;
      };
      window.__viewDistance = () => camera.position.distanceTo(controls.target);
    }""")
    rows = page.locator('.draw-item')
    status = page.locator('#selected-mesh-status')
    assert page.locator('#controls-panel').is_visible()
    initial_view = page.evaluate('window.__view()')
    rows.nth(0).click()
    assert page.locator('.draw-item.selected').count() == 1
    assert page.locator('#controls-panel').is_visible()
    assert status.inner_text() == 'component-00 > mesh-00'
    assert page.evaluate('window.__view()') == initial_view
    rows.nth(1).click(modifiers=['Control'])
    assert page.locator('.draw-item.selected').count() == 2
    assert status.inner_text() == '2 meshes selected · component-00'
    rows.nth(2).click(modifiers=['Control'])
    assert status.inner_text() == '3 meshes selected · 2 components'
    page.evaluate("import('./js/i18n/index.js').then(module => module.setLocale('ja'))")
    assert status.inner_text() == '3 個のメッシュを選択 · 2 個のコンポーネント'
    page.evaluate("import('./js/i18n/index.js').then(module => module.setLocale('en'))")
    assert status.inner_text() == '3 meshes selected · 2 components'
    rows.nth(2).click(modifiers=['Control'])
    assert page.locator('.draw-item.selected').count() == 2
    assert page.locator('#controls-panel').is_visible()

    rows.nth(2).click()
    empty = project_mesh_points(page, [[0.7, 0.7, 0], [0.85, 0.85, 0]])
    page.keyboard.down('Control')
    page.mouse.move(*empty[0])
    page.mouse.down()
    page.mouse.move(*empty[1], steps=5)
    page.mouse.up()
    page.keyboard.up('Control')
    assert page.locator('.draw-item.selected').count() == 1
    assert rows.nth(2).evaluate('row => row.classList.contains("selected")')
    points = project_mesh_points(page, [[-0.1, 1.1, 0], [3.1, -0.1, 0]])
    page.keyboard.down('Control')
    page.mouse.move(*points[0])
    page.mouse.down()
    page.mouse.move(*points[1], steps=5)
    page.mouse.up()
    page.keyboard.up('Control')
    assert page.locator('.draw-item.selected').count() == 3
    assert page.locator('#controls-panel').is_visible()
    rows.nth(2).click()
    first = rows.nth(0).bounding_box()
    second = rows.nth(1).bounding_box()
    page.keyboard.down('Control')
    page.mouse.move(first['x'] + first['width'] - 5, first['y'] + first['height'] / 2)
    page.mouse.down()
    page.mouse.move(second['x'] + second['width'] - 5, second['y'] + second['height'] / 2, steps=5)
    page.mouse.up()
    page.keyboard.up('Control')
    assert page.locator('.draw-item.selected').count() == 3
    assert page.locator('#controls-panel').is_visible()

    page.locator('.group-hdr .group-name').first.click()
    assert status.inner_text() == 'component-00'
    assert page.locator('.draw-item.selected').count() == 0
    assert page.locator('#controls-panel').is_visible()
    point = project_mesh_points(page, [[2.25, 0.25, 0]])[0]
    page.mouse.click(*point)
    assert page.locator('.draw-item.selected').count() == 1
    assert 'selected' in rows.nth(1).get_attribute('class')
    assert page.locator('#controls-panel').is_visible()

    page.locator('#inspector-tab').click()
    rows.nth(0).click()
    assert status.inner_text() == 'component-00 > mesh-00'
    assert page.locator('#inspector-content').is_visible()
    page.locator('#controls-tab').click()
    assert page.locator('#inspector-panel').is_hidden()
    rows.nth(1).click(modifiers=['Control'])
    # A different hit prevents the preceding single-click from consuming this double-click.
    point = project_mesh_points(page, [[0.25, 0.25, 0]])[0]
    page.evaluate("""async () => {
      const {controls} = await import('./js/scene/scene.js');
      controls.focusAnimationTime = 20;
    }""")
    page.mouse.dblclick(*point)
    assert page.locator('#inspector-panel').is_visible()
    assert page.locator('.draw-item.selected').count() == 1
    assert 'selected' in rows.nth(0).get_attribute('class')
    assert page.evaluate("""async () => {
      const {controls} = await import('./js/scene/scene.js');
      const started = performance.now();
      let frames = 0;
      await new Promise(resolve => {
        const nextFrame = now => {
          if (++frames >= 3 && now - started >= controls.focusAnimationTime) resolve();
          else requestAnimationFrame(nextFrame);
        };
        requestAnimationFrame(nextFrame);
      });
      return window.__isFramed();
    }""")
    single_distance = page.evaluate('window.__viewDistance()')

    page.locator('#controls-tab').click()
    rows.nth(1).click(modifiers=['Control'])
    page.keyboard.press('f')
    assert page.evaluate('window.__isFramed()')
    assert page.evaluate('window.__viewDistance()') > single_distance
    assert page.locator('#controls-panel').is_visible()
    rows.nth(2).click()
    page.keyboard.press('f')
    assert page.evaluate('window.__isFramed()')
    assert page.locator('#controls-panel').is_visible()

    for click_name in (False, True):
        if page.locator('#controls-panel').is_hidden():
            page.locator('#controls-tab').click()
        rows.nth(2).click(modifiers=['Control'])
        if click_name:
            rows.nth(0).locator('.mesh-name').dblclick(modifiers=['Control'])
        else:
            box = rows.nth(0).bounding_box()
            rows.nth(0).dblclick(position={'x': box['width'] - 5, 'y': box['height'] / 2})
        assert page.locator('#inspector-panel').is_visible()
        assert page.locator('.draw-item.selected').count() == 1
        assert 'selected' in rows.nth(0).get_attribute('class')
        assert page.evaluate('window.__isFramed()')
        assert page.locator('.mesh-name-input').count() == 0

    page.locator('#controls-tab').click()
    rows.nth(0).locator('.mesh-state-btn').dblclick()
    assert page.locator('#controls-panel').is_visible()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    rows.nth(0).click(button='right')
    assert page.locator('#controls-panel').is_visible()
    page.locator('[data-i18n="mesh.rename"]').click()
    editor = page.locator('.mesh-name-input')
    editor.fill('mesh-renamed')
    view = page.evaluate('window.__view()')
    editor.dblclick()
    assert page.locator('#controls-panel').is_visible()
    assert page.evaluate('window.__view()') == view
    editor.press('Enter')
    assert rows.nth(0).locator('.mesh-name').inner_text() == 'mesh-renamed'
    assert status.inner_text() == 'component-00 > mesh-renamed'
    assert len(bridge_calls(page, 'names')) == 1
    rows.nth(0).click(button='right')
    page.locator('[data-i18n="mesh.rename"]').click()
    editor.fill('mesh-cancelled')
    editor.press('Escape')
    assert rows.nth(0).locator('.mesh-name').inner_text() == 'mesh-renamed'
    assert len(bridge_calls(page, 'names')) == 1

    page.locator('.group-hdr .group-name').first.click()
    view = page.evaluate('window.__view()')
    page.keyboard.press('f')
    assert page.evaluate('window.__view()') == view
    rows.nth(0).click()
    rect = page.locator('#canvas-container canvas').first.bounding_box()
    page.mouse.dblclick(rect['x'] + rect['width'] / 2, rect['y'] + rect['height'] * 0.9)
    assert page.locator('#controls-panel').is_visible()
    assert status.inner_text() == ''
    assert page.evaluate('window.__view()') == view
    assert page.evaluate('window.modViewer.activeMeshes.every((mesh, i) => mesh === window.__originalMeshes[i])')
    assert bridge_calls(page, 'export') == []
    assert bridge_calls(page, 'load') == [['fixture-01', False, True]]


def test_shift_click_ranges_follow_expanded_rows_and_preserve_selection_contract(viewer):
    payload = model_payload(6)
    for index, mesh in enumerate(payload['meshes'].values()):
        mesh['source'] = f'source-{index // 4:02d}.ini'
    page = viewer({'fixture-01': payload, 'fixture-02': model_payload(2)})
    open_model(page, 'fixture-01')
    wait_loaded(page, 6)
    page.evaluate("""() => {
      window.__selectionEvents = [];
      window.addEventListener('mod-viewer-mesh-selected', ({detail}) => {
        const meshes = window.modViewer.activeMeshes;
        window.__selectionEvents.push({primary: meshes.indexOf(detail.mesh),
          selected: detail.meshes.map(mesh => meshes.indexOf(mesh)).sort((a, b) => a - b)});
      });
    }""")
    rows = page.locator('.draw-item')

    def assert_selection(indices, primary):
        assert rows.evaluate_all("""rows => rows.flatMap((row, index) =>
          row.classList.contains('selected') ? [index] : [])""") == indices
        assert page.evaluate('window.__selectionEvents.at(-1)') == {
            'primary': primary, 'selected': indices}

    rows.nth(2).click(modifiers=['Shift'])
    assert_selection([2], 2)
    count = page.evaluate('window.__selectionEvents.length')
    rows.nth(5).click(modifiers=['Shift'])
    assert_selection([2, 3, 4, 5], 5)
    assert page.evaluate('window.__selectionEvents.length') == count + 1
    rows.nth(3).click(modifiers=['Shift'])
    assert_selection([2, 3], 3)
    rows.nth(0).click(modifiers=['Shift'])
    assert_selection([0, 1, 2], 0)
    rows.nth(5).click(modifiers=['Control'])
    assert_selection([0, 1, 2, 5], 5)
    rows.nth(4).click(modifiers=['Control', 'Shift'])
    assert_selection([0, 1, 2, 4, 5], 4)
    rows.nth(3).click(modifiers=['Shift'])
    assert_selection([3, 4, 5], 3)
    rows.nth(0).click()
    assert_selection([0], 0)
    page.locator('.group-hdr .group-toggle').nth(2).click()
    rows.nth(1).locator('.mesh-state-btn').click()
    rows.nth(4).click(modifiers=['Shift'])
    assert_selection([0, 1, 3, 4], 4)
    assert page.locator('.group-items.collapsed').count() == 1
    assert not page.evaluate('window.modViewer.activeMeshes[1].visible')
    assert page.evaluate('window.getSelection().toString()') == ''
    rows.nth(5).locator('.mesh-state-btn').click(modifiers=['Shift'])
    assert_selection([0, 1, 3, 4], 4)
    rows.nth(3).click(modifiers=['Shift'])
    assert_selection([0, 1, 3], 3)
    page.locator('.group-hdr .group-name').first.click()
    rows.nth(5).click(modifiers=['Shift'])
    assert_selection([5], 5)
    page.evaluate("""async () => {
      const {selectMesh} = await import('./js/scene/selection.js');
      selectMesh(window.modViewer.activeMeshes[1]);
    }""")
    rows.nth(4).click(modifiers=['Shift'])
    assert_selection([1, 3, 4], 4)
    page.locator('.mesh-src-hdr .group-toggle').first.click()
    rows.nth(5).click(modifiers=['Shift'])
    assert_selection([5], 5)
    assert page.locator('.mesh-src-items.collapsed').count() == 1
    open_model(page, 'fixture-02')
    wait_loaded(page, 2)
    rows.nth(1).click(modifiers=['Shift'])
    assert_selection([1], 1)
    for operation in ('record', 'export', 'names'):
        assert bridge_calls(page, operation) == []
    assert page.evaluate('Object.values(window.__bridge.pending).every(value => !value)')


def test_visibility_eyes_keyboard_and_reset_synchronize_without_staging(viewer):
    page = viewer({'fixture-01': model_payload(3)})
    open_model(page, 'fixture-01')
    wait_loaded(page, 3)
    page.locator('#inspector-tab').click()
    rows = page.locator('.draw-item')
    rows.nth(0).click()
    eye = page.locator('.inspector-visibility-btn')
    button = rows.nth(0).locator('.mesh-state-btn')
    page.evaluate('window.__inspectorEye = document.querySelector(".inspector-visibility-btn")')
    eye.click()
    page.wait_for_function('!window.modViewer.activeMeshes[0].visible')
    assert eye.get_attribute('aria-pressed') == button.get_attribute('aria-pressed') == 'false'
    assert 'state-manual' in eye.get_attribute('class')
    assert page.locator('.draw-item.selected').count() == 1
    assert page.evaluate('window.modViewer.activeMeshes[1].visible')
    eye.click()
    assert eye.get_attribute('aria-pressed') == button.get_attribute('aria-pressed') == 'true'
    assert 'state-manual' not in eye.get_attribute('class')
    button.click()
    assert eye.get_attribute('aria-pressed') == 'false'
    page.keyboard.press('h')
    assert not page.evaluate('window.modViewer.activeMeshes[0].visible')
    rows.nth(0).click()
    for _ in range(2):
        page.keyboard.press('h')
        assert not page.evaluate('window.modViewer.activeMeshes[0].visible')
        assert eye.get_attribute('aria-pressed') == button.get_attribute('aria-pressed') == 'false'
        assert page.locator('.draw-item.selected').count() == 1
    eye.click()
    assert page.evaluate('window.__inspectorEye === document.querySelector(".inspector-visibility-btn")')

    rows.nth(1).locator('.mesh-state-btn').click()
    rows.nth(1).click(modifiers=['Control'])
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, False, True]
    eye.click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, True, True]
    button.click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [False, False, True]
    button.click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    rows.nth(2).locator('.mesh-state-btn').click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, True, False]
    assert page.locator('.draw-item.selected').count() == 2
    rows.nth(2).locator('.mesh-state-btn').click()
    page.locator('#mesh-list').focus()
    for _ in range(2):
        page.keyboard.press('h')
        assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [False, False, True]
        assert page.locator('.draw-item.selected').count() == 2
        assert eye.get_attribute('aria-pressed') == 'false'
    page.evaluate("""async () => {
      const {resetMeshState} = await import('./js/mesh/visibility.js');
      resetMeshState();
    }""")
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    assert button.get_attribute('aria-pressed') == 'true'
    assert eye.get_attribute('aria-pressed') == 'true'

    rows.nth(1).click()
    rows.nth(1).click(button='right')
    page.locator('[data-i18n="mesh.rename"]').click()
    page.evaluate("""async () => {
      const {camera, controls} = await import('./js/scene/scene.js');
      window.__view = () => ({position: camera.position.toArray(), target: controls.target.toArray()});
    }""")
    view = page.evaluate('window.__view()')
    for key in ('h', 'f'):
        page.keyboard.press(key)
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    assert page.evaluate('window.__view()') == view
    page.keyboard.press('Escape')
    for tag in ('textarea', 'select', 'button', 'div'):
        page.evaluate("""tag => {
          const editor = document.createElement(tag);
          editor.id = 'fixture-editor';
          if (tag === 'div') editor.contentEditable = 'true';
          document.body.appendChild(editor);
          editor.focus();
        }""", tag)
        for key in ('h', 'f'):
            page.keyboard.press(key)
        assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
        assert page.evaluate('window.__view()') == view
        page.evaluate('document.getElementById("fixture-editor").remove()')
    for interaction in ('transform', 'picking'):
        page.evaluate("""async interaction => {
          const rig = await import('./js/scene/rig-overlay-state.js');
          window.__setRigInteraction = interaction === 'transform'
            ? rig.setRigTransformInteractionActive : rig.setRigJointPickingActive;
          window.__setRigInteraction(true);
        }""", interaction)
        for key in ('h', 'f'):
            page.keyboard.press(key)
        assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
        assert page.evaluate('window.__view()') == view
        page.evaluate('window.__setRigInteraction(false)')
    for key in ('Control+h', 'Alt+h', 'Meta+h', 'Control+f', 'Alt+f', 'Meta+f'):
        page.keyboard.press(key)
        assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
        assert page.evaluate('window.__view()') == view
    assert page.locator('.draw-item.selected').count() == 1
    page.locator('.group-hdr .group-name').first.click()
    assert eye.count() == 0
    page.keyboard.press('h')
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    assert page.locator('.draw-item.selected').count() == 0
    assert bridge_calls(page, 'names') == []
    assert bridge_calls(page, 'record') == []
    assert bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')


def test_mesh_select_all_respects_panel_viewport_and_editing_context(viewer):
    page = viewer({'fixture-01': model_payload(4)})
    open_model(page, 'fixture-01')
    wait_loaded(page, 4)
    rows = page.locator('.draw-item')
    rows.nth(1).locator('.mesh-state-btn').click()
    page.locator('.group-hdr .group-toggle').nth(2).click()
    page.locator('#mesh-list').focus()
    page.keyboard.press('Control+a')
    assert page.locator('.draw-item.selected').count() == 4
    assert page.locator('#mesh-list').evaluate('''list => {
      const style = getComputedStyle(list);
      return document.activeElement === list && style.boxShadow === 'none' && style.outlineStyle === 'none';
    }''')
    assert rows.nth(0).evaluate("row => getComputedStyle(row).outlineStyle !== 'none'")
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, False, True, True]
    page.keyboard.press('h')
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => !mesh.visible)')
    rows.nth(0).locator('.mesh-state-btn').click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    rows.nth(1).click()
    rows.nth(1).locator('.mesh-state-btn').click()
    canvas = page.locator('#canvas-container > canvas')
    canvas.focus()
    page.mouse.move(2, 2)
    page.keyboard.press('Control+a')
    assert page.locator('.draw-item.selected').count() == 3
    assert not rows.nth(1).evaluate('row => row.classList.contains("selected")')
    page.keyboard.press('h')
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => !mesh.visible)')
    page.keyboard.press('Control+a')
    assert page.locator('.draw-item.selected').count() == 0
    page.locator('#reset-state-btn').click()
    rows.nth(0).click()
    if page.locator('#controls-panel').is_hidden():
        page.locator('#controls-tab').click()
    page.locator('#controls-panel').evaluate("panel => {panel.tabIndex = 0; panel.focus();}")
    page.locator('#controls-panel').hover(position={'x': 10, 'y': 10})
    page.keyboard.press('Control+a')
    assert page.locator('.draw-item.selected').count() == 1
    for tag in ('input', 'textarea', 'div'):
        page.evaluate("""tag => {
          const editor = document.createElement(tag);
          editor.id = 'fixture-editor';
          if (tag === 'div') editor.contentEditable = 'true';
          document.getElementById('mesh-list').appendChild(editor);
          editor.focus();
        }""", tag)
        page.keyboard.press('Control+a')
        assert page.locator('.draw-item.selected').count() == 1
        page.evaluate('document.getElementById("fixture-editor").remove()')
    for interaction in ('transform', 'picking'):
        page.evaluate("""async interaction => {
          const rig = await import('./js/scene/rig-overlay-state.js');
          window.__setRigInteraction = interaction === 'transform'
            ? rig.setRigTransformInteractionActive : rig.setRigJointPickingActive;
          window.__setRigInteraction(true);
        }""", interaction)
        canvas.focus()
        page.keyboard.press('Control+a')
        assert page.locator('.draw-item.selected').count() == 1
        page.evaluate('window.__setRigInteraction(false)')
    rows.nth(0).click(button='right')
    page.locator('[data-i18n="mesh.rename"]').click()
    page.keyboard.press('Control+a')
    assert page.locator('.draw-item.selected').count() == 1
    page.keyboard.press('Escape')
    assert bridge_calls(page, 'record') == bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')


def test_mesh_filter_counts_and_select_all_follow_filter_without_staging(viewer):
    payload = model_payload(6)
    inis = ['alpha/Part.ini'] * 3 + ['beta/Part.ini'] * 3
    components = ['ComponentAlpha', 'ComponentAlpha', 'ComponentBeta'] + ['ComponentGamma'] * 3
    for mesh, ini, component in zip(payload['meshes'].values(), inis, components):
        mesh['source'] = ini.split('/')[0]
        mesh['component'] = component
        mesh['identity']['source'] = ini
        mesh['identity']['component'] = component
        mesh['sources'][0]['ini'] = ini
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page, 6)

    def displayed():
        return page.evaluate("""() => [...document.querySelectorAll('#mesh-list .draw-item')]
          .filter(row => row.getBoundingClientRect().height > 0).length""")

    def gamma_header():
        return page.locator('.group-hdr', has_text='ComponentGamma')

    search = page.locator('#mesh-search')
    count = page.locator('#mesh-filter-count')

    assert '6' in count.inner_text()
    assert page.locator('.group-hdr .group-count').all_inner_texts() == ['2/2', '1/1', '3/3']

    page.locator('.draw-item').nth(3).locator('.mesh-state-btn').click()
    assert gamma_header().locator('.group-count').inner_text() == '2/3'
    assert 'partial' in (gamma_header().locator('.group-count').get_attribute('class') or '')
    assert page.locator('.mesh-src-hdr', has_text='beta').locator('.group-count').inner_text() == '2/3'

    search.fill('gamma')
    assert displayed() == 3
    assert '3 of 6' in count.inner_text()
    assert page.locator('.group-hdr', has_text='ComponentAlpha').is_hidden()
    assert page.locator('.mesh-src-hdr', has_text='alpha').is_hidden()

    search.fill('')
    gamma_header().locator('.group-toggle').click()
    search.fill('gamma')
    assert displayed() == 3
    assert gamma_header().locator('.group-toggle').is_hidden()
    search.fill('')
    assert displayed() == 3
    gamma_header().locator('.group-toggle').click()
    assert displayed() == 6

    page.locator('[data-mesh-filter="hidden"]').click()
    assert displayed() == 1
    page.locator('[data-mesh-filter="visible"]').click()
    assert displayed() == 5
    page.locator('[data-mesh-filter="all"]').click()
    assert displayed() == 6

    search.fill('alpha')
    page.evaluate('document.activeElement.blur()')
    page.locator('#mesh-list').hover()
    page.keyboard.press('Control+a')
    assert page.evaluate("""() => {
      const shown = [...document.querySelectorAll('#mesh-list .draw-item')]
        .filter(row => row.getBoundingClientRect().height > 0);
      const selected = [...document.querySelectorAll('#mesh-list .draw-item.selected')];
      return shown.length === 3 && selected.length === 3 && selected.every(row => shown.includes(row));
    }""")

    search.fill('zzz-no-match')
    assert page.locator('#mesh-filter-empty').is_visible()
    search.fill('')
    page.locator('[data-mesh-filter="hidden"]').click()
    assert displayed() == 1

    open_model(page, 'fixture-01')
    wait_loaded(page, 6)
    assert search.input_value() == ''
    assert page.locator('[data-mesh-filter="all"]').get_attribute('aria-pressed') == 'true'
    assert displayed() == 6
    assert bridge_calls(page, 'record') == bridge_calls(page, 'export') == []


def test_toggle_visibility_changes_only_wired_meshes(viewer):
    payload = controlled_payload(4)
    payload['controls']['toggles']['KeyFixture02'] = {
        'name': 'control-02', 'ini': 'source-01.ini', 'section': 'KeyFixture02', 'wired': True,
        'vars': [{'var': 'input02', 'default': '0', 'values': ['0', '1']}],
    }
    payload['state']['defaults'].update(input02='0', derived01='0')
    payload['state']['rules'] = [
        {'var': 'derived01', 'value': str(value),
         'conditions': [[{'var': 'input01', 'value': str(value), 'negate': False}]]}
        for value in (0, 1)]
    payload['meshes']['mesh-01']['conditions'][0][0]['var'] = 'input02'
    payload['meshes']['mesh-02']['conditions'] = []
    payload['meshes']['mesh-03']['conditions'][0][0]['var'] = 'derived01'
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page, 4)
    rows = page.locator('.draw-item')
    for index in (1, 2):
        rows.nth(index).locator('.mesh-state-btn').click()
    if page.locator('#controls-panel').is_hidden():
        page.locator('#controls-tab').click()
    cycles = page.locator('#toggle-list .toggle-cycle-btn')
    cycles.nth(0).click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => !mesh.visible)')
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.userData.manuallyToggled)') == [False, True, True, False]
    rows.nth(0).locator('.mesh-state-btn').click()
    cycles.nth(1).click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, False, False, False]
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.userData.manuallyToggled)') == [True, False, True, False]
    cycles.nth(0).click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, False, False, True]
    cycles.nth(1).click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, True, False, True]
    page.evaluate("""async () => {
      const {refreshAll} = await import('./js/mesh/visibility.js');
      refreshAll();
    }""")
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, True, False, True]
    assert rows.nth(2).locator('.mesh-state-btn').get_attribute('aria-pressed') == 'false'
    assert bridge_calls(page, 'record') == bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')


def test_toggle_row_steps_both_ways_and_actions_menu_yields_to_recording(viewer):
    payload = controlled_payload()
    payload['controls']['toggles']['KeyFixture']['vars'][0]['values'] = ['0', '1', '2']
    payload['controls']['toggles']['KeyFixture02'] = {
        'name': 'control-02', 'ini': 'source-01.ini', 'section': 'KeyFixture02', 'wired': True,
        'vars': [{'var': 'input02', 'default': '0', 'values': ['0', '1']}],
    }
    payload['state']['defaults']['input02'] = '0'
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    if page.locator('#controls-panel').is_hidden():
        page.locator('#controls-tab').click()

    three = page.locator('.toggle-item', has_text='control-01')
    two = page.locator('.toggle-item', has_text='control-02')
    three_row = three.locator('.toggle-row')
    two_row = two.locator('.toggle-row')
    for row in (three_row, two_row):
        assert row.bounding_box()['height'] <= 34
    for row in (three_row, two_row):
        assert row.locator('.toggle-step-btn').count() == 1
        children = row.evaluate('r => Array.from(r.children).map(c => c.className.split(" ")[0])')
        assert children[:3] == ['toggle-step-btn', 'toggle-cycle-btn', 'toggle-hdr-left']
        assert row.locator('.toggle-step-btn').get_attribute('aria-label') == 'Previous value'
        assert row.locator('.toggle-cycle-btn').get_attribute('aria-label') == 'Next value'
        assert row.locator('.toggle-step-btn').bounding_box()['width'] >= 28
        for button in (row.locator('.toggle-step-btn'), row.locator('.toggle-cycle-btn')):
            background = 'el => getComputedStyle(el).backgroundColor'
            idle = button.evaluate(background)
            button.hover()
            assert button.evaluate(background) != idle
            page.mouse.move(0, 0)

    value = three_row.locator('.toggle-value')

    def expect_value(expected):
        text = value.text_content()
        assert f'input01={expected}' in text
        assert value.get_attribute('data-tip') == text

    expect_value('0')
    three_row.locator('.toggle-step-btn').click()
    expect_value('2')
    three_row.locator('.toggle-cycle-btn').click()
    expect_value('0')
    three_row.locator('.toggle-cycle-btn').click()
    expect_value('1')

    three_row.locator('.toggle-more-btn').click()
    menu = page.locator('.mesh-context-menu')
    assert menu.is_visible()
    for name in ('Edit toggle', 'Delete toggle', 'Record toggle mesh visibility'):
        assert menu.get_by_role('menuitem', name=name).is_visible()
    page.keyboard.press('Escape')
    assert menu.is_hidden()

    three_row.locator('.toggle-more-btn').click()
    page.get_by_role('menuitem', name='Record toggle mesh visibility').click()
    page.locator('.toggle-row.recording').wait_for()
    assert three_row.evaluate('row => row.classList.contains("recording")')
    assert three.locator('.toggle-more-btn').is_hidden()
    assert three.locator('.toggle-step-btn').is_hidden()
    assert two.locator('.toggle-more-btn').is_disabled()
    three.locator('.toggle-record-cancel').click()
    assert page.locator('.toggle-row.recording').count() == 0
    assert three.locator('.toggle-more-btn').is_visible()
    assert three.locator('.toggle-step-btn').is_visible()
    assert two.locator('.toggle-more-btn').is_enabled()

    assert bridge_calls(page, 'record') == []
    assert bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')


def test_component_and_ini_eyes_follow_child_visibility_without_staging(viewer):
    single = model_payload(1)
    multiple = model_payload(4)
    for index, mesh in enumerate(multiple['meshes'].values()):
        source = 'source-01.ini' if index < 3 else 'source-02.ini'
        component = 'component-00' if index < 2 else f'component-{index:02d}'
        mesh.update(source=source, component=component)
        mesh['identity'].update(source=source, component=component)
        mesh['sources'][0]['ini'] = source
    grouped = model_payload(2)
    for index, mesh in enumerate(grouped['meshes'].values()):
        mesh['source'] = 'folder-01'
        mesh['identity']['source'] = f'folder-01/source-{index:02d}.ini'
        mesh['sources'][0]['ini'] = mesh['identity']['source']
    page = viewer({'fixture-01': single, 'fixture-02': multiple, 'fixture-03': grouped})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    assert page.locator('.component-visibility-btn .ui-icon').count() == 1
    assert page.locator('.group-hdr input[type="checkbox"]').count() == 0
    assert page.locator('.source-visibility-btn').count() == 0
    open_model(page, 'fixture-02')
    wait_loaded(page, 4)
    rows = page.locator('.draw-item')
    components = page.locator('.component-visibility-btn')
    sources = page.locator('.source-visibility-btn')
    assert components.count() == 3
    assert sources.count() == 2
    assert sources.locator('.ui-icon').count() == 2
    rows.nth(0).click()
    rows.nth(0).locator('.mesh-state-btn').click()
    assert components.nth(0).get_attribute('aria-pressed') == 'mixed'
    assert sources.nth(0).get_attribute('aria-pressed') == 'mixed'
    components.nth(0).click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    components.nth(0).click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [False, False, True, True]
    assert components.nth(0).get_attribute('aria-pressed') == 'false'
    assert sources.nth(0).get_attribute('aria-pressed') == 'mixed'
    sources.nth(0).click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    sources.nth(0).focus()
    sources.nth(0).press('Space')
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [False, False, False, True]
    assert sources.nth(0).get_attribute('aria-pressed') == 'false'
    assert 'state-hidden' in sources.nth(0).get_attribute('class')
    assert components.nth(1).get_attribute('aria-pressed') == 'false'
    assert sources.nth(1).get_attribute('aria-pressed') == 'true'
    assert page.locator('.draw-item.selected').count() == 1
    assert page.locator('.mesh-src-items.collapsed, .group-items.collapsed').count() == 0
    page.locator('.mesh-src-hdr .group-toggle').first.click()
    sources.nth(0).click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    assert page.locator('.mesh-src-items.collapsed').count() == 1
    sources.nth(0).click()
    page.evaluate("""async () => {
      const {resetMeshState} = await import('./js/mesh/visibility.js');
      resetMeshState();
    }""")
    assert components.nth(0).get_attribute('aria-pressed') == 'true'
    assert sources.nth(0).get_attribute('aria-pressed') == 'true'
    assert 'state-manual' not in sources.nth(0).get_attribute('class')
    assert bridge_calls(page, 'record') == []
    assert bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-02"]')
    open_model(page, 'fixture-03')
    wait_loaded(page, 2)
    assert sources.count() == 1
    sources.click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => !mesh.visible)')


def test_keyboard_and_inspector_visibility_record_like_meshes_eye(viewer):
    payload = controlled_payload(2)
    payload['meshes']['mesh-01']['conditions'] = []
    payload['meshes']['mesh-01']['sources'][0]['line'] = 2
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page, 2)
    requests = []
    for action in ('keyboard', 'inspector', 'panel'):
        if page.locator('#controls-panel').is_hidden():
            page.locator('#controls-tab').click()
        page.locator('#toggle-list .toggle-more-btn').first.click()
        page.get_by_role('menuitem', name='Record toggle mesh visibility').click()
        page.locator('.toggle-row.recording').wait_for()
        page.locator('.draw-item').nth(1).click()
        point = project_mesh_points(page, [[0.25, 0.25, 0]])[0]
        page.mouse.click(*point, button='right')
        assert page.locator('.mesh-context-menu:visible').count() == 0
        if action == 'keyboard':
            page.evaluate('document.activeElement.blur()')
            page.keyboard.press('h')
        elif action == 'inspector':
            if page.locator('#inspector-panel').is_hidden():
                page.locator('#inspector-tab').click()
            page.locator('.inspector-visibility-btn').click()
        else:
            page.locator('.draw-item').nth(1).locator('.mesh-state-btn').click()
        assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, False]
        if page.locator('#controls-panel').is_hidden():
            page.locator('#controls-tab').click()
        page.locator('.toggle-cycle-btn').click()
        assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [False, True]
        assert len(bridge_calls(page, 'record')) == len(requests)
        page.locator('.toggle-record-save').click()
        page.wait_for_function('count => window.__bridge.calls.filter(call => call.name === "record").length > count',
                               arg=len(requests))
        page.wait_for_function('!document.querySelector(".toggle-row.recording")')
        requests.append(bridge_calls(page, 'record')[-1])
    assert all(request == requests[0] for request in requests)
    assert requests[0][:4] == ['fixture-01', 'source-01.ini', 'KeyFixture', {'0': [1], '1': [2]}]
    assert [target['line'] for target in requests[0][4]] == [1, 2]
    assert bridge_calls(page, 'export') == []
    assert page.evaluate('window.__bridge.pending["fixture-01"]')


def test_opaque_display_labels_render_as_text_in_panel_and_inspector(viewer):
    payload = model_payload()
    label = '<b data-fixture="marker-01">fixture-01</b>'
    payload['metadata']['mesh_names'] = {payload['meshes']['mesh-00']['identity']['key']: label}
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    assert label in page.locator('.draw-item').inner_text()
    page.locator('#inspector-tab').click()
    page.locator('.draw-item').click()
    assert label in page.locator('#inspector-content').inner_text()
    assert page.locator('[data-fixture="marker-01"]').count() == 0
    assert bridge_calls(page, 'names') == []


def test_panel_preference_survives_page_reload_without_loading_or_editing_source(viewer):
    page = viewer({'fixture-01': model_payload()})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.locator('#inspector-tab').click()
    page.reload()
    page.wait_for_function('window.modViewer !== undefined')
    assert bridge_calls(page, 'load') == []
    assert bridge_calls(page, 'export') == []
    open_model(page, 'fixture-01')
    wait_loaded(page)
    assert page.locator('#inspector-panel').is_visible()
    assert page.locator('#controls-panel').is_hidden()


def test_dock_resize_and_bottom_clearance_preserve_layout_preferences(viewer):
    page = viewer({'fixture-01': model_payload()}, preferences={'leftDockWidth': 360})
    open_model(page, 'fixture-01')
    wait_loaded(page)

    def width(selector):
        return page.locator(selector).bounding_box()['width']

    def saved(key):
        return [args[0][key] for args in bridge_calls(page, 'preferencesSave') if key in args[0]]

    def wait_saved(key, value):
        page.wait_for_function(
            '([key, value]) => window.__bridge.calls.some(c => c.name === "preferencesSave" '
            '&& c.args[0] && c.args[0][key] === value)',
            arg=[key, value],
        )

    page.wait_for_function(
        "Math.abs(document.getElementById('left-dock').getBoundingClientRect().width - 360) <= 1")

    handle = page.locator('#left-dock-resizer').bounding_box()
    dock_left = page.locator('#left-dock').bounding_box()['x']
    x = handle['x'] + handle['width'] / 2
    y = handle['y'] + handle['height'] / 2
    grab_offset = x - dock_left
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 4):
        page.mouse.move(x + 20 * step, y)
    assert saved('leftDockWidth') == []
    page.mouse.up()
    left_width = width('#left-dock')
    assert abs(left_width - (grab_offset + 60)) <= 1
    wait_saved('leftDockWidth', saved('leftDockWidth')[-1])
    assert len(saved('leftDockWidth')) == 1
    assert abs(saved('leftDockWidth')[0] - left_width) <= 1

    if page.locator('#controls-panel').is_hidden():
        page.locator('#controls-tab').click()
    page.locator('#controls-panel').wait_for()
    right_before = width('#right-dock')
    page.locator('#right-dock-resizer').focus()
    page.keyboard.press('ArrowLeft')
    wait_saved('rightDockWidth', round(right_before + 16))
    assert abs(width('#right-dock') - (right_before + 16)) <= 1
    assert len(saved('rightDockWidth')) == 1

    page.locator('#left-dock-resizer').dblclick()
    page.wait_for_function(
        "Math.abs(document.getElementById('left-dock').getBoundingClientRect().width - 338) <= 1")
    wait_saved('leftDockWidth', 338)
    assert saved('leftDockWidth')[-1] == 338

    page.set_viewport_size({'width': 900, 'height': 600})
    page.wait_for_timeout(100)
    rects = page.evaluate("""() => {
      const box = id => document.getElementById(id).getBoundingClientRect();
      const container = box('left-panel-container');
      const tool = box('tool-panel');
      return {
        containerLeft: container.left, containerRight: container.right, containerBottom: container.bottom,
        toolLeft: tool.left, toolRight: tool.right, toolTop: tool.top,
      };
    }""")
    assert rects['containerLeft'] < rects['toolRight'] and rects['containerRight'] > rects['toolLeft']
    assert rects['containerBottom'] <= rects['toolTop'] + 1
    assert len(bridge_calls(page, 'load')) == 1

    assert bridge_calls(page, 'export') == []


def test_docks_and_toolbar_auto_hide_until_hovered(viewer):
    page = viewer({'fixture-01': model_payload()}, autohide=True)
    open_model(page, 'fixture-01')
    wait_loaded(page)

    def shown(panel_id, expected):
        page.wait_for_function(
            '([id, shown]) => (getComputedStyle(document.getElementById(id)).opacity === "1") === shown',
            arg=[panel_id, expected],
        )
        interactive = page.evaluate(
            "id => getComputedStyle(document.getElementById(id)).pointerEvents !== 'none'", panel_id)
        assert interactive is expected

    def away():
        page.mouse.move(640, 300)

    away()
    for panel_id in ('left-dock', 'right-dock', 'tool-panel', 'environment-panel'):
        shown(panel_id, False)
    # The old collapse arrows and focus mode are gone; their shortcuts do nothing.
    assert page.locator('#left-dock-collapse, #right-dock-collapse, #focus-mode-btn, #focus-exit-btn').count() == 0
    page.keyboard.press('BracketLeft')
    page.keyboard.press('Backslash')
    shown('left-dock', False)

    # Clicking the viewport after keyboard use must not box the canvas in a focus ring.
    page.keyboard.press('Tab')
    page.mouse.click(300, 300)
    assert page.evaluate("getComputedStyle(document.querySelector('#canvas-container canvas')).boxShadow") == 'none'
    # The side zones span the full height between header and footer, so a short panel is easy to reach.
    for side in ('left', 'right'):
        zone = page.locator(f'#{side}-dock-hotzone').bounding_box()
        assert abs(zone['y'] + zone['height'] - page.locator('#footer').bounding_box()['y']) <= 1
        assert zone['y'] == page.locator('#toolbar').bounding_box()['height']
    # Anywhere in the area the dock occupies when shown reveals it, not just its edge.
    page.mouse.move(150, 400)
    shown('left-dock', True)
    shown('right-dock', False)
    page.locator('#mod-library-tab').click()
    page.locator('#mod-library-tab').click()
    assert page.locator('#mod-library-tab').get_attribute('aria-selected') == 'true'
    assert page.locator('#mod-folder-panel').is_visible()
    away()
    shown('left-dock', False)

    # The navigation gizmo keeps its place beside the dock's footprint, hidden or shown.
    gizmo_clear = '''() => document.getElementById('view-gizmo').getBoundingClientRect().right
      <= document.getElementById('right-dock').offsetLeft'''
    gizmo_before = page.locator('#view-gizmo').bounding_box()
    assert page.evaluate(gizmo_clear)
    page.mouse.move(1100, 150)
    shown('right-dock', True)
    # Empty space below a short panel is still inside the zone: no hide/show flicker.
    page.mouse.move(1100, 800)
    page.wait_for_timeout(900)
    shown('right-dock', True)
    page.mouse.move(1100, 150)
    page.wait_for_timeout(400)
    assert page.evaluate(gizmo_clear)
    assert page.locator('#view-gizmo').bounding_box() == gizmo_before
    page.locator('#inspector-tab').click()
    page.locator('#inspector-tab').click()
    assert page.locator('#inspector-tab').get_attribute('aria-selected') == 'true'
    assert page.locator('#inspector-panel').is_visible()
    away()
    shown('right-dock', False)

    # The environment tabs hang from the top edge, below the header, and auto-hide the same way.
    zone = page.locator('#environment-panel-hotzone').bounding_box()
    assert zone['y'] == page.locator('#toolbar').bounding_box()['height']
    page.mouse.move(zone['x'] + zone['width'] / 2, zone['y'] + zone['height'] / 2)
    shown('environment-panel', True)
    page.locator('#environment-tab-studio').click()
    assert page.locator('#environment-tab-studio').get_attribute('aria-selected') == 'true'
    page.wait_for_timeout(600)
    shown('environment-panel', True)
    away()
    shown('environment-panel', False)

    # Animation playback shows and hides together with the toolbar.
    page.evaluate("document.getElementById('animation-playback').hidden = false")
    shown('animation-playback', False)
    zone = page.locator('#tool-panel-hotzone').bounding_box()
    page.mouse.move(zone['x'] + zone['width'] / 2, zone['y'] + zone['height'] / 2)
    shown('tool-panel', True)
    shown('animation-playback', True)
    away()
    shown('tool-panel', False)
    shown('animation-playback', False)
    playback = page.locator('#animation-playback').bounding_box()
    page.mouse.move(playback['x'] + playback['width'] / 2, playback['y'] + playback['height'] / 2)
    shown('tool-panel', True)
    shown('animation-playback', True)
    page.locator('#lighting-btn').click()
    popover = page.locator('#lighting-popover')
    assert popover.is_visible()
    popover.hover()
    page.wait_for_timeout(900)
    shown('tool-panel', True)
    page.keyboard.press('Escape')
    assert popover.is_hidden()
    away()
    shown('tool-panel', False)
    shown('animation-playback', False)


def test_fullscreen_auto_hides_header_and_footer_and_drops_dock_handles(viewer):
    page = viewer({'fixture-01': model_payload()}, autohide=True)
    open_model(page, 'fixture-01')
    wait_loaded(page)

    def shown(panel_id, expected):
        page.wait_for_function(
            '([id, shown]) => (getComputedStyle(document.getElementById(id)).opacity === "1") === shown',
            arg=[panel_id, expected],
        )

    def canvas_box():
        return page.evaluate(
            "(() => { const box = document.getElementById('canvas-container').getBoundingClientRect();"
            " return [box.top, box.bottom]; })()")

    def handle_display(zone_id):
        return page.evaluate(
            "id => getComputedStyle(document.getElementById(id), '::after').display", zone_id)

    page.mouse.move(640, 300)
    assert canvas_box() == [54, 872]
    assert handle_display('left-dock-hotzone') != 'none'
    assert page.locator('#toolbar-hotzone').is_hidden()

    # The button sits right of Settings; F11 does the same and both go through the native window.
    button = page.locator('#fullscreen-btn')
    assert button.bounding_box()['x'] > page.locator('#settings-btn').bounding_box()['x']
    button.click()
    page.wait_for_function("document.documentElement.classList.contains('app-fullscreen')")
    assert bridge_calls(page, 'fullscreen') == [[True]]
    assert button.get_attribute('aria-pressed') == 'true'
    assert button.get_attribute('data-tip') == button.get_attribute('aria-label') == 'Exit fullscreen (F11)'
    page.mouse.move(640, 300)
    shown('toolbar', False)
    shown('footer', False)
    assert canvas_box() == [0, 900]
    for zone_id in ('left-dock-hotzone', 'right-dock-hotzone', 'tool-panel-hotzone', 'environment-panel-hotzone'):
        assert handle_display(zone_id) == 'none'

    # The header is linked with the environment tabs and the footer with the toolbar: touching
    # either of a pair shows both, and the other panels stay out of it.
    for zone_id, pair, others in [
        ('environment-panel-hotzone', ['toolbar', 'environment-panel'], ['footer', 'tool-panel', 'left-dock']),
        ('tool-panel-hotzone', ['footer', 'tool-panel'], ['toolbar', 'environment-panel', 'right-dock']),
    ]:
        zone = page.locator(f'#{zone_id}').bounding_box()
        page.mouse.move(zone['x'] + zone['width'] / 2, zone['y'] + zone['height'] / 2)
        for panel_id in pair:
            shown(panel_id, True)
        for panel_id in others:
            shown(panel_id, False)
        page.mouse.move(640, 300)
        for panel_id in pair:
            shown(panel_id, False)
    # Linked panels never overlap their bar (layout boxes, unaffected by the hide transform).
    layout = page.evaluate("""() => Object.fromEntries(['toolbar', 'environment-panel', 'tool-panel', 'footer'].map(id => {
      const element = document.getElementById(id);
      return [id, {top: element.offsetTop, bottom: element.offsetTop + element.offsetHeight}];
    }))""")
    assert layout['environment-panel']['top'] >= layout['toolbar']['bottom']
    assert layout['tool-panel']['bottom'] <= layout['footer']['top']

    # The screen edges reveal the bars, which then keep the pointer until it leaves.
    page.mouse.move(640, 2)
    shown('toolbar', True)
    page.mouse.move(640, 30)
    page.wait_for_timeout(600)
    shown('toolbar', True)
    page.mouse.move(640, 300)
    shown('toolbar', False)
    page.mouse.move(640, 897)
    shown('footer', True)
    page.mouse.move(640, 300)
    shown('footer', False)

    # A revealed header exits fullscreen through the same button, and F11 returns.
    page.mouse.move(640, 2)
    shown('toolbar', True)
    button.click()
    page.wait_for_function("!document.documentElement.classList.contains('app-fullscreen')")
    assert bridge_calls(page, 'fullscreen')[-1] == [False]
    assert button.get_attribute('data-tip') == button.get_attribute('aria-label') == 'Fullscreen (F11)'
    shown('toolbar', True)
    shown('footer', True)
    assert page.locator('#toolbar-hotzone').is_hidden()
    assert canvas_box() == [54, 872]
    assert handle_display('left-dock-hotzone') != 'none'
    page.keyboard.press('F11')
    page.wait_for_function("document.documentElement.classList.contains('app-fullscreen')")
    assert bridge_calls(page, 'fullscreen')[-1] == [True]


def test_hide_panels_toggle_docks_panels_by_default_and_persists(viewer):
    page = viewer({'fixture-01': model_payload()})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    button = page.locator('#panel-autohide-btn')
    docked_ids = ('left-dock', 'right-dock', 'tool-panel', 'environment-panel')

    def opacities():
        return page.evaluate(
            '(ids) => ids.map(id => getComputedStyle(document.getElementById(id)).opacity)', list(docked_ids))

    def wait_opacity(expected):
        page.wait_for_function(
            '([ids, expected]) => ids.every(id =>'
            ' (getComputedStyle(document.getElementById(id)).opacity === "1") === expected)',
            arg=[list(docked_ids), expected],
        )

    # Off by default: the panels stay docked open, with no hot zones, wherever the pointer is.
    assert button.get_attribute('aria-pressed') == 'false'
    page.evaluate(
        "for (const id of ['animation-tools', 'animation-toggle-btn']) document.getElementById(id).hidden = false")
    assert page.locator('#animation-toggle-btn').bounding_box()['x'] > button.bounding_box()['x']
    page.evaluate(
        "for (const id of ['animation-tools', 'animation-toggle-btn']) document.getElementById(id).hidden = true")
    page.mouse.move(640, 300)
    page.wait_for_timeout(600)
    assert opacities() == ['1'] * 4
    assert page.locator('#left-dock-hotzone').is_hidden()
    assert bridge_calls(page, 'preferencesSave') == []

    # Enabling it auto-hides them (the saved preference follows) and disabling docks them again.
    button.click()
    assert button.get_attribute('aria-pressed') == 'true'
    page.mouse.move(640, 300)
    wait_opacity(False)
    assert bridge_calls(page, 'preferencesSave') == [[{'panelAutoHide': True}]]
    page.mouse.move(1100, 150)
    page.wait_for_function("getComputedStyle(document.getElementById('right-dock')).opacity === '1'")
    page.mouse.move(640, 300)
    wait_opacity(False)
    zone = page.locator('#tool-panel-hotzone').bounding_box()
    page.mouse.move(zone['x'] + zone['width'] / 2, zone['y'] + zone['height'] / 2)
    page.wait_for_function("getComputedStyle(document.getElementById('tool-panel')).opacity === '1'")
    button.click()
    assert button.get_attribute('aria-pressed') == 'false'
    page.mouse.move(640, 300)
    wait_opacity(True)
    page.wait_for_function('window.__bridge.calls.filter(call => call.name === "preferencesSave").length === 2')
    assert bridge_calls(page, 'preferencesSave')[-1] == [{'panelAutoHide': False}]

    # Fullscreen is not affected by the toggle: docked panels auto-hide there regardless.
    page.locator('#fullscreen-btn').click()
    page.wait_for_function("document.documentElement.classList.contains('app-fullscreen')")
    page.mouse.move(640, 300)
    wait_opacity(False)
    page.keyboard.press('F11')
    page.wait_for_function("!document.documentElement.classList.contains('app-fullscreen')")
    wait_opacity(True)
    assert button.get_attribute('aria-pressed') == 'false'

    # A saved preference restores the state on the next start.
    restored = viewer({'fixture-01': model_payload()}, preferences={'panelAutoHide': True})
    restored.wait_for_function(
        "document.getElementById('panel-autohide-btn').getAttribute('aria-pressed') === 'true'")
    restored.mouse.move(640, 300)
    restored.wait_for_function("getComputedStyle(document.getElementById('left-dock')).opacity === '0'")


def test_shared_tooltips_and_character_lighting_reset(viewer):
    page = viewer({})
    bubble = page.locator('.ui-tooltip')
    page.locator('#settings-btn').click()
    tip = page.locator('#settings-ambient-motion-description')
    tip.hover()
    bubble.wait_for(state='visible')
    assert bubble.inner_text() == tip.get_attribute('data-tip')
    page.locator('#settings-done').click()
    assert page.get_by_role('link', name='GitHub Repository').count() == 1
    lighting = page.get_by_role('button', name='Character lighting')
    lighting.hover()
    bubble.wait_for(state='visible')
    assert bubble.inner_text() == 'Character lighting'
    assert lighting.get_attribute('title') is None
    lighting.click()
    reset = page.locator('#lighting-reset')
    assert reset.evaluate("el => el.classList.contains('ui-button')")
    assert reset.is_disabled()
    slider = page.locator('#lighting-controls input[type="range"]').first
    original = slider.input_value()
    slider.fill('0' if original != '0' else '1')
    assert reset.is_enabled()
    reset.click()
    assert slider.input_value() == original
    assert reset.is_disabled()


def test_ambient_motion_setting_saves_and_restores_on_the_environment(viewer):
    page = viewer({'fixture-01': model_payload()})
    state = ("async () => (await import('./js/scene/scene.js'))"
             ".getEnvironmentDebugState().ambientMotion.enabled")
    page.locator('#settings-btn').click()
    switch = page.locator('#settings-ambient-motion')
    assert not switch.is_checked()
    assert page.evaluate(state) is False
    # Descriptions are "?" tips only (as Default animation's), and clicking one flips no switch.
    assert page.evaluate("""() => {
      const dialog = document.getElementById('settings-dialog');
      const tips = [...dialog.querySelectorAll('.help-tip')];
      return {
        tips: tips.map(tip => tip.id),
        described: tips.every(tip => tip.dataset.tip && !tip.title && tip.getAttribute('aria-label') === tip.dataset.tip),
        // Status and error lines are not descriptions.
        text: [...dialog.querySelectorAll('.modal-field-hint:not([role])')].filter(hint => hint.checkVisibility())
          .map(hint => hint.textContent),
      };
    }""") == {
        'tips': ['settings-ambient-motion-description', 'settings-auto-restore-description',
                 'settings-auto-load-description', 'settings-game-folders-description'],
        'described': True,
        'text': ['Changes are saved automatically.'],
    }
    page.locator('#settings-ambient-motion-description').click()
    assert not switch.is_checked()
    assert bridge_calls(page, 'preferencesSave') == []
    switch.check()
    page.wait_for_function('window.__bridge.calls.some(call => call.name === "preferencesSave")')
    assert bridge_calls(page, 'preferencesSave') == [[{'ambientMotion': True}]]
    assert page.evaluate(state) is True

    restored = viewer({'fixture-01': model_payload()}, preferences={'ambientMotion': True})
    restored.wait_for_function("document.getElementById('settings-ambient-motion').checked")
    assert restored.evaluate(state) is True


def test_library_folder_context_menus_open_native_folders_without_loading(viewer):
    page = viewer({}, native={
        'folders': {'folders': [{'name': 'Library', 'path': 'root-01', 'exists': True}]},
        'assets': {'folders': [{'type': 'GIMI', 'path': 'root-02', 'exists': True}]},
        'modChildren': {'folders': [{'name': 'Child', 'path': 'root-01/child'},
                                   {'name': 'Archive', 'path': 'root-01/archive.zip', 'kind': 'archive'}]},
        'assetChildren': {'folders': [{'name': 'Category', 'path': 'root-02/category'},
                                     {'name': 'Asset', 'path': 'root-02/asset', 'asset': True}]},
    })
    for tab, prefix, root, children, method in [
        ('mod-library', 'mod-folder', 'root-01', ['root-01/child'], 'modFolderOpen'),
        ('assets', 'asset-folder', 'root-02', ['root-02/category', 'root-02/asset'], 'assetFolderOpen'),
    ]:
        page.locator(f'[data-left-tab="{tab}"]').click()
        root_row = page.locator(f'.{prefix}-row[data-{prefix}-path="{root}"]')
        root_row.click(button='right')
        menu = page.locator(f'.{prefix}-action-menu:not([hidden])')
        assert menu.locator(f'.{prefix}-open').inner_text() == 'Open Folder'
        assert menu.locator(f'.{prefix}-edit').count() == 1
        assert menu.locator(f'.{prefix}-remove').count() == 1
        menu.locator(f'.{prefix}-open').click()
        root_row.locator(f'.{prefix}-expand').click()
        for child in children:
            row = page.locator(f'.{prefix}-row[data-{prefix}-path="{child}"]')
            row.click(button='right')
            menu = page.locator(f'.{prefix}-action-menu:not([hidden])')
            expected = (['Update asset', 'Extract Rig/Animation', 'Open Folder']
                        if prefix == 'asset-folder' and child == 'root-02/asset'
                        else ['Open Folder'])
            assert menu.locator('button').all_text_contents() == expected
            menu.locator(f'.{prefix}-open').click()
        assert bridge_calls(page, method) == [[root], *[[child] for child in children]]
        root_row.click(button='right')
        page.keyboard.press('Escape')
        assert page.locator(f'.{prefix}-action-menu:not([hidden])').count() == 0
    archive_row = page.locator('.mod-folder-row[data-mod-folder-path="root-01/archive.zip"]')
    assert archive_row.locator('.mod-folder-open').count() == 0
    for name in ['load', 'asset', 'export', 'discard', 'names', 'textures']:
        assert bridge_calls(page, name) == []
    page.evaluate('window.__bridge.results.assetFolderOpen = {error:"fixture failure"}')
    page.locator('.asset-folder-row[data-asset-folder-path="root-02/category"]').click(button='right')
    page.locator('.asset-folder-action-menu:not([hidden]) .asset-folder-open').click()
    page.wait_for_function('document.getElementById("asset-folder-error").textContent === "fixture failure"')


def test_environment_and_tools_restore_and_save_without_orientation_or_source_edits(viewer):
    settings = {
        'environment': 'sunset', 'wireframe': True, 'outlines': True,
        'ambientFill': 40, 'bloom': True, 'glossy': 50,
        'diffuseWrap': 0, 'studioShading': 0, 'grid': False, 'smoothShading': False,
        'textureMode': 'diffuse', 'environmentLight': True,
        'keyLightIntensity': 0.75, 'navigationGizmo': False,
    }
    page = viewer({'fixture-01': model_payload()}, preferences=settings)
    page.wait_for_function('window.modViewer.getEnvironmentPreset().id === "sunset"')
    sunset = page.locator('#environment-tab-sunset')
    assert sunset.inner_text() == 'Sunset' and sunset.get_attribute('aria-selected') == 'true'
    assert bridge_calls(page, 'preferencesSave') == []
    for control in ['wire', 'outline']:
        assert page.locator(f'#{control}-btn').get_attribute('aria-pressed') == 'true'
    for control in ['grid', 'shading', 'trackball']:
        assert page.locator(f'#{control}-btn').get_attribute('aria-pressed') == 'false'
    assert page.locator('#lighting-ambientFill').input_value() == '40'
    assert page.locator('#light-slider').input_value() == '100'
    assert page.locator('#light-slider').is_disabled()
    assert page.locator('#environment-light').is_checked()
    assert page.locator('#glossy-slider').input_value() == '50'
    assert 'diffuse-only' in page.locator('#texture-btn').get_attribute('class')
    assert page.locator('#bloom-btn').is_disabled()
    assert page.evaluate('window.modViewer.getBloomEnabled()') is True
    sunset.click()
    assert bridge_calls(page, 'preferencesSave') == []

    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.locator('#texture-btn').click()
    page.locator('#texture-popover button').nth(2).click()
    assert page.evaluate("""() => {
      const material = window.modViewer.activeMeshes[0].material;
      return material.wireframe && material.flatShading && material.roughness === 0.6;
    }""")
    assert bridge_calls(page, 'preferencesSave') == []
    # Make emission capability observable without requesting a source texture.
    page.evaluate("""() => {
      const mesh = window.modViewer.activeMeshes[0];
      mesh.material.userData.gameMaterial.profile = {
        ...mesh.material.userData.gameMaterial.profile, emission_source:'emission_map_rgb'};
      mesh.userData.emissionMapKey = 'emission_map::texture-01';
      window.dispatchEvent(new Event('mod-viewer-mesh-state-changed'));
    }""")
    assert page.locator('#bloom-btn').get_attribute('aria-pressed') == 'true'
    for control in ['wire', 'outline', 'bloom', 'grid', 'shading', 'trackball']:
        page.locator(f'#{control}-btn').click()
    page.locator('#environment-tab-default').click()
    page.locator('#texture-btn').click()
    page.locator('#texture-popover button').first.click()
    page.locator('#light-btn').click()
    page.locator('#environment-light').uncheck()
    assert page.locator('#light-slider').is_enabled()
    assert page.locator('#light-slider').input_value() == '50'
    page.locator('#light-btn').click()
    page.locator('#lighting-btn').click()
    lighting = page.get_by_role('dialog', name='Character lighting', exact=True)
    sliders = lighting.locator('input')
    values = 'els => els.map(e => e.valueAsNumber)'
    assert sliders.evaluate_all(values) == [40, 100, 0, 100, 0, 100, 0, 62, 100, 100, 100, 100]
    lighting.get_by_label('Shadow tint', exact=True).fill('150')
    assert lighting.locator('output').nth(3).inner_text() == '150%'
    lighting.get_by_label('Warmth', exact=True).fill('100')
    lighting.get_by_role('button', name='Reset').click()
    assert sliders.evaluate_all(values) == [100, 100, 0, 100, 28, 100, 65, 62, 100, 100, 100, 100]
    assert lighting.get_by_role('button', name='Reset').is_disabled()
    lighting.get_by_label('Ambient fill', exact=True).fill('0')
    lighting.get_by_label('Warmth', exact=True).fill('65')
    page.locator('#lighting-btn').click()
    page.evaluate("""() => {
      for(const id of ['light-slider','glossy-slider']) {
        const slider=document.getElementById(id); slider.value='0';
        slider.dispatchEvent(new Event('input',{bubbles:true}));
        slider.dispatchEvent(new Event('change',{bubbles:true}));
      }
    }""")
    page.wait_for_function("""() => Object.keys(Object.assign({}, ...window.__bridge.calls
      .filter(call => call.name === 'preferencesSave').map(call => call.args[0]))).length === 16""")
    patches = bridge_calls(page, 'preferencesSave')
    saved = {name: value for args in patches for name, value in args[0].items()}
    expected = {
        'environment': 'default', 'wireframe': False, 'outlines': False,
        'ambientFill': 0, 'warmth': 65, 'shadowTint': 100, 'bloom': False, 'glossy': 0,
        'diffuseWrap': 28, 'studioShading': 65, 'grid': True, 'smoothShading': True,
        'textureMode': 'all', 'keyLightIntensity': 0, 'environmentLight': False, 'navigationGizmo': True,
    }
    assert saved == expected
    page.locator('#camera-flip-btn').click()
    page.locator('#camera-flip-horizontal-btn').click()
    page.locator('#camera-reset-view-btn').click()
    assert bridge_calls(page, 'preferencesSave') == patches
    assert bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')
    page.reload()
    page.wait_for_function('window.modViewer !== undefined && document.getElementById("light-slider").value === "0"')
    assert page.locator('#environment-tab-default').get_attribute('aria-selected') == 'true'
    assert page.locator('#environment-tab-sunset').get_attribute('aria-selected') == 'false'
    assert page.locator('#grid-btn').get_attribute('aria-pressed') == 'true'
    assert page.locator('#wire-btn').get_attribute('aria-pressed') == 'false'
    assert page.locator('#lighting-ambientFill').input_value() == '0'
    assert page.locator('#lighting-warmth').input_value() == '65'
    assert page.locator('#light-slider').input_value() == '0'
    assert page.locator('#light-slider').is_enabled()
    assert not page.locator('#environment-light').is_checked()
    assert page.locator('#glossy-slider').input_value() == '0'
    assert bridge_calls(page, 'preferencesSave') == []
    assert bridge_calls(page, 'load') == []


def test_toolbar_groups_environment_tabs_and_weight_rig_sections(viewer):
    page = viewer({'fixture-01': model_payload()})
    open_model(page, 'fixture-01')
    wait_loaded(page)

    groups = page.locator('#tool-buttons .tool-group')
    assert groups.count() == 2
    assert page.locator('#tool-buttons #environment-panel, #environment-btn').count() == 0

    # The presets are text tabs in their own top panel, below the header and above the toolbar.
    tabs = page.locator('#environment-panel [role="tab"]')
    assert tabs.all_inner_texts() == ['Default', 'Studio', 'Indoor', 'Outdoor', 'Sunset', 'Night']
    assert page.locator('#environment-panel').get_attribute('role') == 'tablist'
    panel_box = page.locator('#environment-panel').bounding_box()
    assert panel_box['y'] >= page.locator('#toolbar').bounding_box()['height']
    assert panel_box['y'] < page.locator('#tool-panel').bounding_box()['y']
    tabs.nth(1).click()
    assert tabs.nth(1).get_attribute('aria-selected') == 'true'
    assert tabs.nth(0).get_attribute('aria-selected') == 'false'
    page.wait_for_function('window.modViewer.getEnvironmentPreset().id === "studio"')
    # Arrows move focus without selecting; Enter selects.
    page.keyboard.press('ArrowRight')
    assert tabs.nth(2).evaluate('element => element === document.activeElement')
    assert tabs.nth(1).get_attribute('aria-selected') == 'true'
    page.keyboard.press('Enter')
    page.wait_for_function('window.modViewer.getEnvironmentPreset().id === "indoor"')
    assert tabs.nth(2).get_attribute('aria-selected') == 'true'

    page.locator('#lighting-btn').click()
    popover = page.locator('#lighting-popover')
    assert popover.is_visible()
    original_size = page.viewport_size
    page.set_viewport_size({'width': 800, 'height': 360})
    page.wait_for_function("""() => {
      const panel = document.getElementById('lighting-popover');
      const rect = panel.getBoundingClientRect();
      return rect.left >= 0 && rect.right <= innerWidth && rect.top >= 0 && rect.bottom <= innerHeight
        && panel.scrollWidth <= panel.clientWidth;
    }""")
    popover.get_by_label('Self-shadow strength').scroll_into_view_if_needed()
    page.set_viewport_size(original_size)
    page.keyboard.press('Escape')
    assert page.locator('#lighting-popover').is_hidden()

    label = page.locator('.open-disabled-toggle')
    assert label.is_visible()
    checkbox = page.get_by_role('checkbox', name='Open disabled mod')
    clear = page.get_by_role('button', name='Clear mod')
    assert clear.evaluate('button => button.nextElementSibling.id') == 'open-mod-control'
    assert clear.bounding_box()['x'] < page.locator('#open-btn').bounding_box()['x']
    assert page.locator('#export-control').bounding_box()['x'] < label.bounding_box()['x']
    assert page.locator('#mod-path').bounding_box()['width'] == 210
    assert page.locator('#toolbar button:visible').evaluate_all(
        'buttons => buttons.every(button => button.querySelector("svg") && button.getAttribute("aria-label"))')
    before = checkbox.is_checked()
    label.click()
    assert checkbox.is_checked() != before
    label.click()
    assert checkbox.is_checked() == before

    if page.locator('#weight-rig-panel').is_hidden():
        page.locator('#weight-rig-tab').click()
    toggles = page.locator('.weight-rig-section-toggle')
    toggles.nth(0).wait_for()
    assert toggles.count() == 3
    sections = page.locator('.weight-rig-section')
    section = sections.nth(0)
    # Every section starts collapsed and unloaded.
    for index in range(3):
        assert 'collapsed' in sections.nth(index).get_attribute('class')
        assert toggles.nth(index).get_attribute('aria-expanded') == 'false'
    assert section.locator('.weight-rig-advanced').is_hidden()
    assert bridge_calls(page, 'weights') == []
    toggles.nth(0).click()
    assert 'collapsed' not in section.get_attribute('class')
    assert toggles.nth(0).get_attribute('aria-expanded') == 'true'
    toggles.nth(0).click()
    assert 'collapsed' in section.get_attribute('class')
    assert toggles.nth(0).get_attribute('aria-expanded') == 'false'
    toggles.nth(0).click()

    # Expansion is per model: a reload starts collapsed again.
    page.reload()
    page.wait_for_function('window.modViewer !== undefined')
    open_model(page, 'fixture-01')
    wait_loaded(page)
    if page.locator('#weight-rig-panel').is_hidden():
        page.locator('#weight-rig-tab').click()
    toggles = page.locator('.weight-rig-section-toggle')
    toggles.nth(0).wait_for()
    section = page.locator('.weight-rig-section').nth(0)
    assert 'collapsed' in section.get_attribute('class')
    toggles.nth(0).click()
    assert 'collapsed' not in section.get_attribute('class')
    assert bridge_calls(page, 'export') == []


def test_glossy_slider_updates_materials_and_restores_level_for_new_meshes(viewer):
    page = viewer({'fixture-01': model_payload(2), 'fixture-02': model_payload()})
    open_model(page, 'fixture-01')
    wait_loaded(page, 2)
    assert page.locator('#glossy-slider').input_value() == '0'
    page.locator('#glossy-btn').click()
    assert page.locator('#glossy-popover').is_visible()
    assert page.locator('#glossy-btn').get_attribute('aria-pressed') is None
    for level, roughness in [(0, 1), (50, 0.6), (100, 0.2)]:
        previous = page.evaluate('window.modViewer.getRenderCount()')
        page.locator('#glossy-slider').evaluate('''(slider,level) => {
          slider.value = String(level);
          slider.dispatchEvent(new Event('input',{bubbles:true}));
        }''', level)
        page.wait_for_function('previous => window.modViewer.getRenderCount() > previous', arg=previous)
        assert page.locator('#glossy-value').text_content() == f'{level}%'
        assert page.evaluate('''roughness => window.modViewer.activeMeshes.every(mesh =>
          Math.abs(mesh.material.roughness - roughness) < 1e-12)''', roughness)
        assert bridge_calls(page, 'preferencesSave') == []
    page.locator('#glossy-slider').dispatch_event('change')
    page.wait_for_function('window.__bridge.calls.some(call => call.name === "preferencesSave")')
    assert bridge_calls(page, 'preferencesSave') == [[{'glossy': 100}]]
    page.keyboard.press('Escape')
    assert page.locator('#glossy-popover').is_hidden()
    open_model(page, 'fixture-02')
    wait_loaded(page)
    assert abs(page.evaluate('window.modViewer.activeMeshes[0].material.roughness') - 0.2) < 1e-12
    page.reload()
    page.wait_for_function('document.getElementById("glossy-slider").value === "100"')
    open_model(page, 'fixture-01')
    wait_loaded(page, 2)
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => Math.abs(mesh.material.roughness - 0.2) < 1e-12)')
    page.locator('#glossy-slider').evaluate('''slider => {
      slider.value = '0';
      slider.dispatchEvent(new Event('input',{bubbles:true}));
      slider.dispatchEvent(new Event('change',{bubbles:true}));
    }''')
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.material.roughness === 1)')
    page.wait_for_function('window.__bridge.calls.some(call => call.name === "preferencesSave")')
    assert bridge_calls(page, 'preferencesSave') == [[{'glossy': 0}]]


def test_loose_part_apply_requires_confirmation_and_stages_complete_partition(viewer):
    payload = model_payload()
    mesh = payload['meshes']['mesh-00']
    mesh['pos'] = append_stream(payload, 'f', [0,0,0,1,0,0,0,1,0, 4,0,0,5,0,0,4,1,0])
    mesh['idx'] = append_stream(payload, 'I', [0,1,2,3,4,5])
    mesh['drawindexed'] = [6,0,0]
    mesh['identity'] = {'key': 'identity-01', 'component': 'component-00'}
    page = viewer({'fixture-01': payload})
    widen_for_viewport_clicks(page)
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.locator('#inspector-tab').click()
    page.locator('.draw-item').click(button='right')
    page.locator('.mesh-context-menu [data-i18n="mesh.separateLooseParts"]').click()
    page.locator('#dialog-backdrop.show').wait_for()
    page.locator('#dialog-ok').click()
    page.wait_for_function('document.querySelectorAll(".draw-item").length === 2')
    rows = page.locator('.draw-item')
    rows.nth(0).click(button='right')
    merge = page.locator('[data-i18n="mesh.mergeLooseParts"]')
    assert merge.is_disabled()
    assert merge.get_attribute('data-tip') == 'Select at least 2 parts from the same mesh'
    page.keyboard.press('Escape')
    rows.nth(0).click()
    rows.nth(1).click(modifiers=['Shift'])
    rows.nth(0).click(button='right')
    assert merge.is_enabled()
    assert merge.get_attribute('data-tip') == ''
    page.keyboard.press('Escape')
    # Check the same component menu as its edit availability changes.
    page.evaluate('window.__editComponent = window.modViewer.activeMeshes[0].userData.componentDescriptor')
    for field, value, reason in [
        ('meshEditWritable', False, 'Mesh changes cannot be written'),
        ('meshEditApplying', True, 'Mesh changes are being applied'),
    ]:
        page.evaluate('''([field, value]) => {
          window.__editComponent[field] = value;
          window.__editComponent.syncEditState();
        }''', [field, value])
        tools = page.evaluate('''window.__editComponent.getMeshEditTools().actions
          .filter(action => ['apply', 'cancel'].includes(action.id))
          .map(action => ({id: action.id, disabled: action.disabled, reason: action.reason}))''')
        page.locator('.group-name').first.click(button='right')
        for state, key in zip(tools, ('applyMeshChanges', 'cancelMeshChanges')):
            action = page.locator(f'[data-i18n="mesh.{key}"]')
            assert action.is_disabled() == state['disabled'] is True
            assert action.get_attribute('data-tip') == reason
            header = page.locator(f'[data-mesh-header-action="{state["id"]}"]').first
            assert header.is_disabled() == state['disabled']
            assert header.get_attribute('data-tip').endswith(reason)
        page.keyboard.press('Escape')
        page.evaluate('([field, value]) => {window.__editComponent[field] = value;}', [field, not value])
    page.locator('.group-name').first.click(button='right')
    for key in ('applyMeshChanges', 'cancelMeshChanges'):
        action = page.locator(f'[data-i18n="mesh.{key}"]')
        assert action.is_enabled()
        assert action.get_attribute('data-tip') == ''
    page.keyboard.press('Escape')
    page.keyboard.press('h')
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.looseParts.every(part => !part.visible)')
    assert page.locator('.draw-item.selected').count() == 2
    rows.nth(0).locator('.mesh-state-btn').click()
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.looseParts.every(part => part.visible && part.userData.manuallyToggled)')
    assert page.locator('.inspector-visibility-btn').get_attribute('aria-pressed') == 'true'
    assert all(rows.nth(index).locator('.mesh-state-btn').get_attribute('aria-pressed') == 'true' for index in (0, 1))
    point = project_mesh_points(page, [[0.25, 0.25, 0]])[0]
    page.mouse.click(*point, button='right')
    assert page.locator('[data-i18n="mesh.mergeLooseParts"]').is_visible()
    assert page.locator('.mesh-create-toggle-action').is_hidden()
    assert bridge_calls(page, 'meshApply') == []
    assert page.locator('#export-btn').is_disabled()
    page.locator('.group-name').first.click(button='right')
    page.locator('.mesh-context-menu [data-i18n="mesh.applyMeshChanges"]').click()
    page.locator('#dialog-backdrop.show').wait_for()
    page.locator('#dialog-cancel').click()
    assert bridge_calls(page, 'meshApply') == []
    page.locator('.group-name').first.click(button='right')
    page.locator('.mesh-context-menu [data-i18n="mesh.applyMeshChanges"]').click()
    page.locator('#dialog-backdrop.show').wait_for()
    page.locator('#dialog-ok').click()
    page.wait_for_function('window.__bridge.calls.some(call => call.name === "meshApply") && window.__bridge.calls.filter(call => call.name === "load").length === 2')
    wait_loaded(page)
    request = bridge_calls(page, 'meshApply')[0]
    assert request[0] == 'fixture-01'
    assert request[1]['component'] == 'component-00'
    assert request[1]['mesh']['key'] == 'identity-01'
    assert request[1]['mesh']['parts'] == [[0], [1]]
    assert request[1]['mesh']['sources'] == mesh['sources']
    assert bridge_calls(page, 'export') == []
    assert page.evaluate('window.__bridge.pending["fixture-01"]')


def test_present_cycles_aligned_multi_variable_state_and_blocks_unsynchronized_data(viewer):
    payload = model_payload()
    item = {'count': 2, 'synchronized': True, 'names': ['state-01', 'state-02'],
            'vars': [{'var': 'input01', 'values': ['0', '1']},
                     {'var': 'input02', 'values': ['1', '0']}],
            'capture_vars': [], 'missing_inis': []}
    payload['controls']['present'] = {'target_inis': ['source-01.ini', 'source-02.ini'], 'item': item}
    payload['state']['defaults'] = {'input01': '0', 'input02': '1'}
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.locator('#present-list .toggle-cycle-btn').click()
    result = page.evaluate("import('./js/editing/control-state.js').then(module => module.getControlState())")
    assert result == {'input01': '1', 'input02': '0'}
    assert page.locator('#present-list .toggle-value').inner_text() == 'state-02'
    page.evaluate("""async () => {
      const {buildPresentPanel} = await import('./js/panels/present-panel.js');
      const item = window.__bridge.controls['fixture-01'].present.item;
      item.synchronized = false; item.sync_error = 'fixture failure';
      buildPresentPanel({item, target_inis: ['source-01.ini', 'source-02.ini']}, {modPath: 'fixture-01'});
    }""")
    assert page.locator('#present-list .toggle-cycle-btn').is_disabled()
    assert page.locator('.present-sync-error').inner_text() == 'fixture failure'
    assert page.evaluate("import('./js/editing/control-state.js').then(module => module.getControlState())") == result
    assert bridge_calls(page, 'export') == []


def test_viewport_context_menu_shares_selection_and_create_toggle(viewer):
    payload = model_payload(3)
    for index, mesh in enumerate(payload['meshes'].values()):
        x = index * 2
        mesh['pos'] = append_stream(payload, 'f', [x,0,0, x+1,0,0, x,1,0])
        source = mesh['sources'][0]
        source.update(line=10 + index, occurrence={
            'section': source['section'], 'ordinal': index, 'path': []})
    page = viewer({'fixture-01': payload})
    widen_for_viewport_clicks(page)
    open_model(page, 'fixture-01')
    wait_loaded(page, 3)
    page.locator('#inspector-tab').click()
    rows = page.locator('.draw-item')
    rows.nth(0).click(button='right')
    menu = page.locator('.mesh-context-menu')
    panel_actions = menu.locator('button:visible').evaluate_all(
        'buttons => buttons.map(button => [button.dataset.i18n, button.disabled])')
    page.keyboard.press('Escape')
    points = project_mesh_points(page, [[0.25, 0.25, 0], [4.25, 0.25, 0]])
    page.mouse.click(*points[0], button='right')
    assert menu.is_visible()
    assert menu.locator('button:visible').evaluate_all(
        'buttons => buttons.map(button => [button.dataset.i18n, button.disabled])') == panel_actions
    assert menu.count() == 1
    page.keyboard.press('Escape')
    rows.nth(0).click()
    rows.nth(1).click(modifiers=['Control'])
    inspector = page.locator('#inspector-content').inner_text()
    page.evaluate("""async () => {
      const {getSelectedMeshes} = await import('./js/scene/selection.js');
      window.__selection = getSelectedMeshes();
    }""")
    page.mouse.click(*points[0], button='right')
    assert page.locator('.draw-item.selected').count() == 2
    assert page.evaluate("""async () => {
      const {getSelectedMeshes} = await import('./js/scene/selection.js');
      return getSelectedMeshes().every((mesh, i) => mesh === window.__selection[i]);
    }""")
    assert page.locator('#inspector-content').is_visible()
    assert page.locator('#inspector-content').inner_text() == inspector
    assert menu.locator('.mesh-create-toggle-action').is_visible()
    menu.locator('.mesh-create-toggle-action').click()
    page.wait_for_function('!document.getElementById("tm-save").disabled')
    assert page.locator('#tm-name').input_value() == 'mesh-00'
    assert page.locator('#tm-var').input_value() == 'mesh_00'
    page.locator('#tm-cancel').click()
    page.mouse.click(*points[1], button='right')
    assert page.locator('.draw-item.selected').count() == 1
    assert 'selected' in rows.nth(2).get_attribute('class')
    assert page.evaluate("""async () => {
      const {getSelectedMeshes} = await import('./js/scene/selection.js');
      return getSelectedMeshes()[0] === window.modViewer.activeMeshes[2];
    }""")
    page.keyboard.press('Escape')
    rect = page.locator('#canvas-container canvas').first.bounding_box()
    page.mouse.click(rect['x'] + 20, rect['y'] + rect['height'] - 20, button='right')
    assert menu.is_hidden()
    assert page.locator('.draw-item.selected').count() == 1
    assert bridge_calls(page, 'toggleAdd') == []
    assert bridge_calls(page, 'meshApply') == []


def test_face_selection_cancel_and_apply_preserve_complete_authored_partition(viewer):
    payload = model_payload()
    mesh = payload['meshes']['mesh-00']
    mesh.update(pos=append_stream(payload, 'f', [0,0,0, 1,0,0, 1,1,0, 0,1,0]),
                idx=append_stream(payload, 'I', [0,1,2, 0,2,3]), drawindexed=[6,0,0],
                identity={'key': 'identity-01', 'component': 'component-00'})
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    point = project_mesh_points(page, [[0.7, 0.3, 0]])[0]
    for action in ['cancelSelection', 'applySelection']:
        page.locator('.draw-item').first.click(button='right')
        page.locator('[data-i18n="mesh.separateBySelection"]').click()
        header_apply = page.locator('.draw-item [data-mesh-header-action="applySelection"]')
        header_cancel = page.locator('.draw-item [data-mesh-header-action="cancelSelection"]')
        assert header_apply.is_visible() and header_apply.is_disabled()
        assert header_cancel.is_visible() and header_cancel.is_enabled()
        assert header_apply.get_attribute('aria-label') == 'Apply Selection'
        assert page.locator('.draw-item .mesh-header-edit-actions:visible').count() == 1
        page.mouse.click(*point, button='right')
        apply = page.locator('[data-i18n="mesh.applySelection"]')
        assert apply.is_disabled()
        assert apply.get_attribute('data-tip') == 'Select one or more faces first'
        page.keyboard.press('Escape')
        # Escape closes the context menu and ends face selection; start again.
        page.locator('.draw-item').first.click(button='right')
        page.locator('[data-i18n="mesh.separateBySelection"]').click()
        page.mouse.click(*point)
        page.evaluate("""async () => {
          const {camera, controls} = await import('./js/scene/scene.js');
          window.__view = () => ({position: camera.position.toArray(), target: controls.target.toArray()});
        }""")
        view = page.evaluate('window.__view()')
        page.keyboard.press('f')
        assert page.evaluate('window.__view()') == view
        page.keyboard.press('h')
        assert page.evaluate('window.modViewer.activeMeshes[0].visible')
        page.mouse.click(*point, button='right')
        assert page.locator('[data-i18n="mesh.applySelection"]').is_visible()
        assert apply.is_enabled()
        assert apply.get_attribute('data-tip') == ''
        assert page.locator('[data-i18n="mesh.cancelSelection"]').is_visible()
        assert header_apply.is_enabled()
        page.locator(f'.draw-item [data-mesh-header-action="{action}"]').click()
        assert page.locator('.draw-item .mesh-header-edit-actions:visible').count() == 0
        assert bridge_calls(page, 'meshApply') == []
        if action == 'cancelSelection':
            assert page.locator('.draw-item').count() == 1
            assert page.evaluate('!window.__bridge.pending["fixture-01"]')
    assert page.locator('.draw-item').count() == 2
    page.locator('.group-hdr [data-mesh-header-action="apply"]').click()
    page.locator('#dialog-backdrop.show').wait_for()
    page.locator('#dialog-ok').click()
    page.wait_for_function('window.__bridge.calls.some(call => call.name === "meshApply")')
    wait_loaded(page)
    request = bridge_calls(page, 'meshApply')[0][1]['mesh']
    assert sorted(request['parts']) == [[0], [1]]
    assert request['sources'] == mesh['sources']
    assert page.evaluate('window.__bridge.pending["fixture-01"]')
    assert bridge_calls(page, 'export') == []


def test_face_selection_modes_combine_clicks_and_rectangles_only_while_editing(viewer):
    payload = model_payload()
    mesh = payload['meshes']['mesh-00']
    mesh.update(pos=append_stream(payload, 'f', [
        0,0,0, 1,0,0, 0,1,0, 2,0,0, 3,0,0, 2,1,0, 4,0,0, 5,0,0, 4,1,0]),
        idx=append_stream(payload, 'I', [0,1,2,3,4,5,6,7,8]), drawindexed=[9,0,0])
    page = viewer({'fixture-01': payload})
    widen_for_viewport_clicks(page)
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.locator('#inspector-tab').click()
    rows = page.locator('.draw-item')
    rows.first.click()
    mode = page.locator('#mesh-selection-modes')
    buttons = mode.locator('[data-face-selection-mode]')
    def active_mode():
        return mode.locator('[aria-pressed="true"]').get_attribute('data-face-selection-mode')
    assert mode.is_hidden()
    rows.first.click(button='right')
    page.locator('[data-i18n="mesh.separateBySelection"]').click()
    assert active_mode() == 'set'
    assert mode.get_attribute('aria-label') == 'Mode'
    assert buttons.evaluate_all('buttons => buttons.map(button => button.getAttribute("aria-label"))') == [
        'Set', 'Extend', 'Subtract', 'Difference', 'Intersect']
    assert buttons.locator('use').evaluate_all('icons => icons.map(icon => icon.getAttribute("href"))') == [
        '#icon-selection-set', '#icon-selection-extend', '#icon-selection-subtract',
        '#icon-selection-difference', '#icon-selection-intersect']
    assert all(buttons.nth(index).inner_text() == '' for index in range(5))
    assert buttons.first.get_attribute('data-tip') == 'Mode: Set'
    assert page.locator('.inspector-selection-mode').count() == 0
    page.locator('#controls-tab').click()
    assert page.locator('#inspector-panel').is_hidden()
    assert mode.is_visible()
    point = project_mesh_points(page, [[2.25, 0.25, 0]])[0]
    corners = project_mesh_points(page, [[-0.1,-0.1,0], [3.1,1.1,0]])
    left, right = sorted(point[0] for point in corners)
    top, bottom = sorted(point[1] for point in corners)
    selected = 'async () => (await import("./js/scene/selection.js")).getSelectedFaceTriangles().sort()'
    for value, click_result, box_result in [
        ('set', [1], [0, 1]),
        ('extend', [0, 1, 2], [0, 1, 2]),
        ('subtract', [0, 2], [2]),
        ('difference', [0, 1, 2], [1, 2]),
        ('intersect', [], [0]),
    ]:
        for gesture, expected in [('click', click_result), ('box', box_result)]:
            page.evaluate("""async () => {
              const {setSelectedFaceTriangles} = await import('./js/scene/selection.js');
              setSelectedFaceTriangles([0, 2]);
            }""")
            mode.locator(f'[data-face-selection-mode="{value}"]').click()
            if gesture == 'click':
                page.mouse.click(*point)
            else:
                page.keyboard.down('Control')
                page.mouse.move(left, top)
                page.mouse.down()
                page.mouse.move(right, bottom, steps=5)
                page.mouse.up()
                page.keyboard.up('Control')
            assert page.evaluate(selected) == expected, (value, gesture)
            assert page.locator('.draw-item.selected').count() == 1
    undo = page.locator('.group-hdr [data-mesh-edit-action="undo"]')
    redo = page.locator('.group-hdr [data-mesh-edit-action="redo"]')
    undo.click()
    assert page.evaluate(selected) == [0, 2]
    assert active_mode() == 'intersect'
    redo.click()
    assert page.evaluate(selected) == [0]
    assert active_mode() == 'intersect'
    page.evaluate("""() => {
      const mesh = window.modViewer.activeMeshes[0];
      mesh.userData.componentDescriptor.meshEditApplying = true;
    }""")
    page.evaluate("""() => {
      const mesh = window.modViewer.activeMeshes[0];
      mesh.userData.componentDescriptor.getMeshEditTools(mesh).setMode('extend');
    }""")
    assert active_mode() == 'intersect'
    page.evaluate('window.modViewer.activeMeshes[0].userData.componentDescriptor.meshEditApplying = false')
    page.evaluate("document.body.classList.add('feature-edit-mesh-off')")
    assert mode.is_hidden()
    assert page.locator('.draw-item .mesh-header-edit-actions:visible').count() == 0
    page.evaluate("""() => {
      const mesh = window.modViewer.activeMeshes[0];
      mesh.userData.componentDescriptor.getMeshEditTools(mesh).setMode('extend');
    }""")
    assert active_mode() == 'intersect'
    page.evaluate("document.body.classList.remove('feature-edit-mesh-off')")
    for locale in ('ja', 'zh-CN', 'ko', 'es', 'ru', 'en'):
        page.evaluate("""async locale => {
          const {setLocale} = await import('./js/i18n/index.js');
          setLocale(locale);
        }""", locale)
        expected = page.evaluate("""async () => {
          const {t} = await import('./js/i18n/index.js');
          return ['set','extend','subtract','difference','intersect'].map(value => t(`mesh.selectionMode.${value}`));
        }""")
        assert buttons.evaluate_all('buttons => buttons.map(button => button.getAttribute("aria-label"))') == expected
        expected_actions = page.evaluate('''async () => {
          const {t} = await import('./js/i18n/index.js');
          return ['applySelection','cancelSelection'].map(action => t(`mesh.${action}`));
        }''')
        assert page.locator('.draw-item .mesh-header-edit-actions:visible button').evaluate_all(
            'buttons => buttons.map(button => button.getAttribute("aria-label"))') == expected_actions
        assert active_mode() == 'intersect'
    for width in (1280, 960, 800):
        page.set_viewport_size({'width': width, 'height': 900})
        assert mode.evaluate("""toolbar => {
          const bounds = toolbar.getBoundingClientRect();
          const tabs = document.getElementById('left-dock-header').getBoundingClientRect();
          return bounds.left > tabs.right && bounds.right <= innerWidth
            && Math.abs(bounds.top - tabs.top) < 1;
        }""")
    assert page.locator('#meshes-tab').get_attribute('aria-selected') == 'true'
    page.locator('#inspector-tab').click()
    page.locator('.inspector-heading [data-mesh-edit-action="applySelection"]').click()
    assert mode.is_hidden()
    assert rows.count() == 2
    rows.first.click(button='right')
    page.locator('[data-i18n="mesh.separateBySelection"]').click()
    assert active_mode() == 'set'
    mode.locator('[data-face-selection-mode="extend"]').click()
    assert rows.first.locator('[data-mesh-header-action="cancelSelection"]').is_enabled()
    assert rows.nth(1).locator('.mesh-header-edit-actions').is_hidden()
    component_actions = page.locator('.group-hdr [data-mesh-header-action]')
    assert component_actions.count() == 2
    assert all(component_actions.nth(index).is_disabled() for index in range(2))
    rows.first.locator('[data-mesh-header-action="cancelSelection"]').click()
    assert mode.is_hidden()
    assert page.locator('.draw-item .mesh-header-edit-actions:visible').count() == 0
    page.locator('.group-hdr [data-mesh-header-action="cancel"]').click()
    page.locator('#dialog-ok').click()
    assert rows.count() == 1
    assert page.locator('.group-hdr .mesh-header-edit-actions').is_hidden()
    assert bridge_calls(page, 'meshApply') == bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')


def test_face_select_all_respects_nonzero_draw_range(viewer):
    payload = model_payload()
    mesh = payload['meshes']['mesh-00']
    mesh.update(pos=append_stream(payload, 'f', [
        0,0,0, 1,0,0, 0,1,0, 2,0,0, 3,0,0, 2,1,0, 4,0,0, 5,0,0, 4,1,0]),
        idx=append_stream(payload, 'I', [0,1,2,3,4,5,6,7,8]), drawindexed=[9,0,0])
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.evaluate('window.modViewer.activeMeshes[0].geometry.setDrawRange(3, 3)')
    page.locator('#inspector-tab').click()
    page.locator('.draw-item').click(button='right')
    page.locator('[data-i18n="mesh.separateBySelection"]').click()
    page.keyboard.press('Control+a')
    selection = """async () => {
      const {getFaceSelection, getSelectedFaceTriangles} = await import('./js/scene/selection.js');
      return {triangles: getSelectedFaceTriangles(),
        overlay: [...getFaceSelection().overlay.geometry.index.array]};
    }"""
    assert page.evaluate(selection) == {'triangles': [1], 'overlay': [3, 4, 5]}
    page.locator('.inspector-heading [data-mesh-edit-action="invert"]').click()
    assert page.evaluate(selection) == {'triangles': [], 'overlay': []}
    page.keyboard.press('Control+a')
    assert page.evaluate(selection) == {'triangles': [1], 'overlay': [3, 4, 5]}
    assert page.locator('.draw-item.selected').count() == 1
    page.keyboard.press('Escape')
    assert bridge_calls(page, 'meshApply') == bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')


def test_inspector_mesh_tools_preview_history_and_staging(viewer):
    payload = model_payload(3)
    mesh = payload['meshes']['mesh-00']
    mesh.update(pos=append_stream(payload, 'f', [
        0,0,0, 1,0,0, 1,1,0, 0,1,0,
        4,0,0, 5,0,0, 4,1,0, 8,0,0, 9,0,0, 8,1,0]),
        idx=append_stream(payload, 'I', [0,1,2,0,2,3,4,5,6,7,8,9]),
        drawindexed=[12,0,0], identity={'key': 'identity-01', 'component': 'component-00'})
    for index in (1, 2):
        x = 10 + index * 2
        payload['meshes'][f'mesh-{index:02d}']['pos'] = append_stream(
            payload, 'f', [x,0,0,x+1,0,0,x,1,0])
    page = viewer({'fixture-01': payload})
    widen_for_viewport_clicks(page)
    open_model(page, 'fixture-01')
    wait_loaded(page, 3)
    page.locator('#inspector-tab').click()
    rows = page.locator('.draw-item')
    rows.nth(0).click()
    section = page.locator('.inspector-mesh-edit-section')
    def action(name):
        if name in ('undo', 'redo'):
            return page.locator('.group-hdr').first.locator(f'[data-mesh-edit-action="{name}"]')
        if name == 'isolate':
            rows.nth(0).click(button='right')
            return page.locator('.mesh-isolate-action')
        return page.locator('.inspector-heading').locator(f'[data-mesh-edit-action="{name}"]')
    page.evaluate("""() => {
      window.__sourceGeometry = window.modViewer.activeMeshes[0].geometry;
      window.__sourcePosition = window.__sourceGeometry.attributes.position;
      window.__sourceIndex = window.__sourceGeometry.index;
    }""")
    assert action('undo').is_disabled()
    action('separate').click()
    page.locator('#dialog-ok').click()
    assert rows.count() == 5
    assert 'Parts: 3' in section.inner_text()
    assert 'Preview edits' in section.inner_text()
    assert page.locator('.inspector-heading [data-mesh-edit-action="apply"], .inspector-heading [data-mesh-edit-action="cancel"]').count() == 0
    assert section.locator('[data-mesh-edit-action="undo"], [data-mesh-edit-action="redo"]').count() == 0
    assert section.locator('button').count() == 0
    assert page.locator('.inspector-heading [data-mesh-edit-action="isolate"]').count() == 0
    action('isolate').click()
    assert page.evaluate('window.modViewer.activeMeshes[0].visible')
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.looseParts.map(part => part.visible)') == [True, False, False]
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.looseParts.every(part => part.userData.manualVisible)')
    assert page.evaluate('''async () => {
      const {modelPickTargets} = await import('./js/scene/model-picking.js');
      const source = window.modViewer.activeMeshes[0];
      const targets = modelPickTargets(window.modViewer.activeMeshes);
      return targets.length === 1 && targets[0] === source.userData.looseParts[0];
    }''')
    page.locator('#exit-isolation-btn').click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.looseParts.every(part => part.visible)')
    action('isolate').click()
    action('isolate').click()
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.looseParts.map(part => part.visible)') == [True, False, False]
    page.locator('#mesh-list').focus()
    page.keyboard.press('Control+a')
    assert page.locator('.draw-item.selected').count() == 5
    page.mouse.move(2, 2)
    page.locator('#canvas-container > canvas').focus()
    page.keyboard.press('Control+a')
    assert page.locator('.draw-item.selected').count() == 1
    assert rows.nth(0).evaluate('row => row.classList.contains("selected")')
    rows.nth(1).click()
    rows.nth(1).click(button='right')
    page.locator('.mesh-isolate-action').click()
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.looseParts.map(part => part.visible)') == [False, True, False]
    page.locator('#reset-state-btn').click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    assert page.evaluate('window.modViewer.activeMeshes[0].userData.looseParts.every(part => part.visible)')
    assert all(rows.nth(index).locator('.mesh-state-btn').get_attribute('aria-pressed') == 'true' for index in range(5))
    action('undo').click()
    assert rows.count() == 3
    action('redo').click()
    assert rows.count() == 5
    rows.nth(0).click()
    rows.nth(1).click(modifiers=['Shift'])
    action('isolate').click()
    action('merge').click()
    assert page.locator('#exit-isolation-btn').is_hidden()
    assert rows.count() == 4
    action('undo').click()
    assert rows.count() == 5
    action('redo').click()
    assert rows.count() == 4
    action('undo').click()
    action('undo').click()
    assert rows.count() == 3
    action('separate').click()
    page.locator('#dialog-ok').click()
    page.locator('.group-hdr .group-name').first.click()
    action('cancel').click()
    page.locator('#dialog-ok').click()
    assert rows.count() == 3
    assert action('undo').is_disabled()
    action('separateSelection').click()
    selected = 'async () => (await import("./js/scene/selection.js")).getSelectedFaceTriangles()'
    page.keyboard.press('Control+a')
    assert page.evaluate(selected) == [0, 1, 2, 3]
    assert 'Faces: 4' in section.inner_text()
    assert action('applySelection').is_disabled()
    assert page.locator('.draw-item.selected').count() == 1
    page.keyboard.press('Control+a')
    action('undo').click()
    assert page.evaluate(selected) == []
    action('redo').click()
    assert page.evaluate(selected) == [0, 1, 2, 3]
    action('undo').click()
    point = project_mesh_points(page, [[0.7, 0.3, 0]])[0]
    page.mouse.click(*point)
    assert 'Faces: 1' in section.inner_text()
    action('connected').click()
    assert 'Faces: 2' in section.inner_text()
    action('invert').click()
    assert page.evaluate(selected) == [2, 3]
    action('undo').click()
    assert page.evaluate(selected) == [0, 1]
    action('redo').click()
    assert page.evaluate(selected) == [2, 3]
    page.evaluate('''() => {
      const editor = document.createElement('input');
      editor.id = 'fixture-editor';
      document.body.append(editor);
      editor.focus();
    }''')
    page.keyboard.press('Control+a')
    assert page.evaluate(selected) == [2, 3]
    page.evaluate('document.getElementById("fixture-editor").remove()')
    page.evaluate("document.body.classList.add('feature-edit-mesh-off')")
    page.keyboard.press('Control+a')
    assert page.evaluate(selected) == [2, 3]
    page.evaluate("document.body.classList.remove('feature-edit-mesh-off')")
    section.locator('input[type="checkbox"]').check()
    assert section.locator('input[type="checkbox"]').is_checked()
    action('applySelection').click()
    assert rows.count() == 4
    action('undo').click()
    assert rows.count() == 3
    assert page.evaluate(selected) == [2, 3]
    action('redo').click()
    assert rows.count() == 4
    rows.nth(1).click()
    action('separateSelection').click()
    page.locator('#mesh-list').focus()
    page.keyboard.press('Control+a')
    assert page.evaluate(selected) == [2, 3]
    assert page.locator('.draw-item.selected').count() == 1
    assert action('applySelection').is_disabled()
    action('cancelSelection').click()
    assert page.evaluate("""window.modViewer.activeMeshes[0].geometry === window.__sourceGeometry
      && window.__sourceGeometry.attributes.position === window.__sourcePosition
      && window.__sourceGeometry.index === window.__sourceIndex""")
    assert bridge_calls(page, 'meshApply') == []
    assert page.locator('#export-btn').is_disabled()
    page.locator('.group-hdr .group-name').first.click()
    action('apply').click()
    page.locator('#dialog-ok').click()
    page.wait_for_function('window.__bridge.calls.some(call => call.name === "meshApply")')
    wait_loaded(page, 3)
    section.wait_for()
    assert 'Changes staged' in section.inner_text()
    assert action('undo').is_disabled()
    assert sorted(bridge_calls(page, 'meshApply')[0][1]['mesh']['parts']) == [[0, 1], [2, 3]]
    assert bridge_calls(page, 'export') == []
    assert page.evaluate('window.__bridge.pending["fixture-01"]')


def test_inspector_header_icons_and_isolation_menus_share_selection(viewer):
    payload = controlled_payload(4)
    for name in ('mesh-01', 'mesh-02', 'mesh-03'):
        payload['meshes'][name]['conditions'] = []
    label = 'generated mesh label ' * 5
    for index, mesh in enumerate(payload['meshes'].values()):
        x = index * 2
        mesh['pos'] = append_stream(payload, 'f', [x,0,0,x+1,0,0,x,1,0])
    payload['metadata']['mesh_names'][payload['meshes']['mesh-00']['identity']['key']] = label.strip()
    page = viewer({'fixture-01': payload})
    widen_for_viewport_clicks(page)
    open_model(page, 'fixture-01')
    wait_loaded(page, 4)
    page.locator('#inspector-tab').click()
    rows = page.locator('.draw-item')
    rows.nth(3).locator('.mesh-state-btn').click()
    rows.nth(0).click()
    heading = page.locator('.inspector-heading')
    assert heading.locator('h3').get_attribute('data-tip') == label.strip()
    assert heading.locator('[data-mesh-edit-action="isolate"]').count() == 0
    assert page.locator('.inspector-mesh-edit-section button').count() == 0
    rows.nth(1).click(modifiers=['Control'])
    page.evaluate("""() => {
      document.body.classList.add('feature-edit-mesh-off');
    }""")
    first = project_mesh_points(page, [[0.25,0.25,0]])[0]
    page.mouse.click(*first, button='right')
    isolate = page.locator('.mesh-isolate-action')
    assert isolate.inner_text() == 'Isolate Selected'
    isolate.click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, True, False, False]
    assert page.locator('.draw-item.selected').count() == 2
    rows.nth(1).click(button='right')
    assert isolate.inner_text() == 'Isolate Selected'
    isolate.click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [True, True, False, False]
    rows.nth(2).click()
    rows.nth(2).click(button='right')
    assert isolate.inner_text() == 'Isolate Selected'
    isolate.click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [False, False, True, False]
    page.wait_for_function('''async () => {
      const {getCharacterShadowDebugState} = await import('./js/scene/scene.js');
      const {computeModelBounds} = await import('./js/scene/model-bounds.js');
      const expected = computeModelBounds([window.modViewer.activeMeshes[2]]);
      const actual = getCharacterShadowDebugState().casterBounds;
      return actual && ['min','max'].every(key => expected[key].toArray()
        .every((value,index) => Math.abs(value-actual[key][index]) < 1e-6));
    }''')
    assert [rows.nth(index).locator('.mesh-state-btn').get_attribute('aria-pressed')
            for index in range(4)] == ['true', 'true', 'true', 'false']
    assert page.locator('.group-hdr .mesh-state-btn').evaluate_all(
        "buttons => buttons.map(button => button.getAttribute('aria-pressed'))") == ['true', 'true', 'true', 'false']
    assert page.locator('.inspector-visibility-btn').get_attribute('aria-pressed') == 'true'
    page.locator('#controls-tab').click()
    page.locator('.toggle-cycle-btn').click()
    page.locator('#exit-isolation-btn').click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [False, True, True, False]
    assert page.locator('#exit-isolation-btn').is_hidden()
    rows.nth(2).click(button='right')
    isolate.click()
    page.locator('.group-hdr .mesh-state-btn').nth(1).click()
    page.locator('#exit-isolation-btn').click()
    assert page.evaluate('window.modViewer.activeMeshes.map(mesh => mesh.visible)') == [False, False, True, False]
    rows.nth(2).click(button='right')
    isolate.click()
    page.locator('#reset-state-btn').click()
    assert page.evaluate('window.modViewer.activeMeshes.every(mesh => mesh.visible)')
    page.locator('#inspector-tab').click()
    page.evaluate("document.body.classList.remove('feature-edit-mesh-off')")
    rows.nth(0).click()
    heading.locator('[data-mesh-edit-action="separateSelection"]').click()
    icons = heading.locator('.inspector-edit-btn')
    assert icons.evaluate_all('buttons => buttons.map(button => button.dataset.meshEditAction)') == [
        'applySelection', 'cancelSelection', 'connected', 'invert']
    assert icons.locator('use').evaluate_all('icons => icons.map(icon => icon.getAttribute("href"))') == [
        '#icon-check', '#icon-close', '#icon-faces-connected', '#icon-selection-invert']
    for index in range(icons.count()):
        button = icons.nth(index)
        assert button.inner_text() == ''
        assert button.get_attribute('aria-label')
        assert button.get_attribute('data-tip').startswith(button.get_attribute('aria-label'))
    assert 'Select one or more faces first' in icons.first.get_attribute('data-tip')
    for width in (1280, 960):
        page.set_viewport_size({'width': width, 'height': 900})
        bounds = heading.locator('button').evaluate_all("""buttons => buttons.map(button => {
          const rect = button.getBoundingClientRect();
          return {left:rect.left, right:rect.right, centerY:rect.top + rect.height / 2};
        })""")
        eye = bounds[-1]
        assert all(item['right'] <= eye['left'] and abs(item['centerY'] - eye['centerY']) < 0.5
                   for item in bounds[:-1])
        outer = heading.bounding_box()
        assert bounds[0]['left'] >= outer['x']
        assert eye['right'] <= outer['x'] + outer['width'] + 0.5
    heading.locator('[data-mesh-edit-action="cancelSelection"]').click()
    assert heading.locator('.inspector-edit-btn').count() == 2
    assert bridge_calls(page, 'meshApply') == bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')
    rows.nth(2).click(button='right')
    isolate.click()
    open_model(page, 'fixture-01')
    wait_loaded(page, 4)
    assert page.locator('#exit-isolation-btn').is_hidden()


def test_uv_inspector_tracks_textures_faces_and_parts_without_edit_gate(viewer):
    payload = textured_payload(3)
    mesh = payload['meshes']['mesh-00']
    mesh.update(pos=append_stream(payload, 'f', [0,0,0,1,0,0,0,1,0,2,0,0,3,0,0,2,1,0]),
                uv=append_stream(payload, 'f', [0,0,0.4,0,0,0.4,0.6,0.6,1,0.6,1,1]),
                idx=append_stream(payload, 'I', [0,1,2,3,4,5]), drawindexed=[6,0,0])
    del payload['meshes']['mesh-01']['uv']
    payload['meshes']['mesh-02']['uv'] = append_stream(payload, 'f', [-1,0,2,0,0,2])
    payload['meshes']['mesh-02']['tex_key'] = 'diffuse::texture-02.png'
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page, 3)
    page.locator('#inspector-tab').click()
    rows = page.locator('.draw-item')
    rows.first.click()
    uv = page.locator('.inspector-uv-section')
    assert uv.get_attribute('open') is None
    assert uv.evaluate('section => section.parentElement.lastElementChild === section')
    assert uv.locator('canvas').first.evaluate('canvas => canvas.width') == 300
    page.evaluate("document.body.classList.add('feature-edit-mesh-off')")
    uv.locator('summary').click()
    page.wait_for_function("document.querySelector('.inspector-uv-texture').dataset.previewReady === 'true'")
    pixel = """() => {
      const canvas = document.querySelector('.inspector-uv-texture');
      return [...canvas.getContext('2d').getImageData(canvas.width/2,canvas.height/2,1,1).data];
    }"""
    assert page.evaluate(pixel)[:3] == [240, 24, 24]
    page.locator('[data-texture-value="diffuse::texture-02.png"]').click()
    page.wait_for_function(f"({pixel})()[2] === 240")
    assert page.evaluate(pixel)[:3] == [24, 24, 240]
    page.locator('[data-texture-choice="none"]').click()
    assert 'No diffuse texture' in uv.inner_text()
    page.locator('[data-texture-choice="automatic"]').click()
    page.wait_for_function(f"({pixel})()[0] === 240")
    page.evaluate("document.body.classList.remove('feature-edit-mesh-off')")
    page.locator('[data-mesh-edit-action="separateSelection"]').click()
    highlighted = """() => {
      const canvas = document.querySelector('.inspector-uv-highlight');
      return canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height).data.some((v,i) => i%4===3 && v>0);
    }"""
    assert not page.evaluate(highlighted)
    unchanged = page.locator('.inspector-uv-texture').evaluate('canvas => canvas.toDataURL()')
    outlines = page.locator('.inspector-uv-outlines').evaluate('canvas => canvas.toDataURL()')
    point = project_mesh_points(page, [[2.2,0.2,0]])[0]
    page.mouse.click(*point)
    assert page.evaluate('async () => (await import("./js/scene/selection.js")).getSelectedFaceTriangles()') == [1]
    assert page.evaluate(highlighted)
    assert page.locator('.inspector-uv-texture').evaluate('canvas => canvas.toDataURL()') == unchanged
    assert page.locator('.inspector-uv-outlines').evaluate('canvas => canvas.toDataURL()') == outlines
    page.evaluate('''() => {
      window.uvCanvas = document.querySelector('.inspector-uv-outlines');
      const component = window.modViewer.activeMeshes[0].userData.componentDescriptor;
      window.dispatchEvent(new CustomEvent('mod-viewer-inspector-refresh', {detail:{component,reason:'pool'}}));
    }''')
    assert page.evaluate("window.uvCanvas === document.querySelector('.inspector-uv-outlines')")
    uv.locator('.inspector-uv-expand').click()
    overlay = page.locator('#canvas-container > .uv-viewport')
    assert overlay.is_visible()
    assert uv.is_visible()
    assert page.evaluate("window.uvCanvas === document.querySelector('.uv-viewport .inspector-uv-outlines')")
    assert page.evaluate('''() => {
      const bounds = document.querySelector('.uv-viewport').getBoundingClientRect();
      const viewport = document.getElementById('canvas-container').getBoundingClientRect();
      const rightDock = document.querySelector('#right-dock.ui-visible')?.getBoundingClientRect();
      const image = document.querySelector('.uv-viewport .inspector-uv-stage').getBoundingClientRect();
      return bounds.left >= viewport.left && bounds.right <= viewport.right
        && bounds.top >= viewport.top && bounds.bottom <= viewport.bottom
        && (!rightDock || bounds.right <= rightDock.left)
        && bounds.width - image.width <= 28 && bounds.height - image.height <= 80;
    }''')
    assert page.evaluate(highlighted)
    page.keyboard.press('Escape')
    assert overlay.is_visible()
    assert page.evaluate('async () => (await import("./js/scene/selection.js")).getSelectedFaceTriangles()') == []
    assert not page.evaluate(highlighted)
    page.evaluate('''async () => {
      const {confirmDialog} = await import('./js/ui/dialogs.js');
      window.uvDialogResult = null;
      void confirmDialog('Confirm fixture action').then(result=>window.uvDialogResult=result);
    }''')
    page.locator('#dialog-backdrop.show').wait_for()
    page.keyboard.press('Escape')
    assert page.locator('#dialog-backdrop').is_hidden()
    assert page.evaluate('uvDialogResult === false')
    assert overlay.is_visible()
    page.evaluate('''async () => {
      const {openTextureModal} = await import('./js/ui/texture-modal.js');
      openTextureModal('Component fixture', [], 'fixture-01', ()=>{});
    }''')
    page.locator('#texture-modal-backdrop.show').wait_for()
    page.keyboard.press('Escape')
    assert page.locator('#texture-modal-backdrop').is_hidden()
    assert overlay.is_visible()
    uv.locator('summary').click()
    assert overlay.is_visible()
    assert uv.locator('.inspector-uv-expand').get_attribute('aria-pressed') == 'true'
    assert uv.locator('.inspector-uv-expand').get_attribute('aria-label') == 'Close expanded UV view'
    uv.locator('.inspector-uv-expand').click()
    assert overlay.count() == 0
    assert uv.get_attribute('open') is not None
    assert uv.locator('.inspector-uv-expand').get_attribute('aria-pressed') == 'false'
    assert uv.locator('.inspector-uv-expand').get_attribute('aria-label') == 'Expand UV view'
    assert uv.locator('.inspector-uv-expand').evaluate('button => button === document.activeElement')
    assert uv.locator('.inspector-uv-inline').is_visible()
    assert page.evaluate("window.uvCanvas === document.querySelector('.inspector-uv-inline .inspector-uv-outlines')")
    uv.locator('.inspector-uv-expand').click()
    assert overlay.is_visible()
    assert page.evaluate("window.uvCanvas === document.querySelector('.inspector-uv-outlines')")
    page.locator('.uv-viewport-close').click()
    assert overlay.count() == 0
    page.locator('[data-mesh-edit-action="separateSelection"]').click()
    page.mouse.click(*point)
    page.locator('[data-mesh-edit-action="applySelection"]').click()
    assert rows.count() == 4
    assert not page.evaluate(highlighted)
    assert page.evaluate('''async () => {
      const {forEachUVTriangle} = await import('./js/panels/uv-view.js');
      const source = window.modViewer.activeMeshes[0], part = source.userData.looseParts[1];
      const triangles = []; forEachUVTriangle(part, (uv,a,b,c,id) => triangles.push(id));
      return triangles.length === 1 && triangles[0] === 1
        && part.geometry.getAttribute('uv') === source.geometry.getAttribute('uv');
    }''')
    assert page.locator('.inspector-uv-outlines').evaluate('canvas => canvas.toDataURL()') != outlines
    uv.locator('.inspector-uv-expand').click()
    page.evaluate("window.uvZoom = document.querySelector('.uv-viewport')")
    rows.nth(2).click()
    assert page.evaluate("window.uvZoom === document.querySelector('.uv-viewport')")
    assert 'No UV data' in uv.inner_text()
    assert 'No UV data' in overlay.inner_text()
    assert overlay.locator('.inspector-uv-stage').is_hidden()
    rows.nth(3).click()
    assert page.evaluate("window.uvZoom === document.querySelector('.uv-viewport')")
    assert page.evaluate("window.uvCanvas === document.querySelector('.uv-viewport .inspector-uv-outlines')")
    page.wait_for_function("document.querySelector('.inspector-uv-texture').dataset.previewReady === 'true'")
    assert page.locator('.inspector-uv-texture').evaluate('''canvas =>
      [...canvas.getContext('2d').getImageData(canvas.width/2,canvas.height*0.75,1,1).data]
    ''')[:3] == [24, 24, 240]
    assert 'outside the 0–1' in uv.inner_text()
    assert page.locator('.inspector-uv-outlines').evaluate('canvas => canvas.width > canvas.height')
    page.locator('.group-hdr .group-name').last.click()
    assert overlay.is_visible()
    rows.nth(3).click()
    assert overlay.is_visible()
    page.locator('.uv-viewport-close').click()
    assert overlay.count() == 0
    old = page.locator('.inspector-uv-outlines').element_handle()
    uv.locator('summary').click()
    retained_width = old.evaluate('canvas => canvas.width')
    uv.locator('summary').click()
    assert old.evaluate('canvas => canvas.width') == retained_width
    uv.locator('summary').click()
    rows.nth(2).click()
    assert uv.locator('.inspector-uv-expand').is_disabled()
    rows.nth(3).click()
    assert uv.locator('.inspector-uv-expand').is_enabled()
    uv.locator('.inspector-uv-expand').click()
    assert overlay.is_visible()
    page.evaluate('async () => (await import("./js/panels/inspector-panel.js")).clearInspector()')
    assert overlay.count() == 0
    assert old.evaluate('canvas => canvas.width') == 1
    assert bridge_calls(page, 'meshApply') == bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')


def test_component_history_icons_and_shortcuts_respect_editing_context(viewer):
    payload = model_payload(2)
    mesh = payload['meshes']['mesh-00']
    component = 'component-' + 'generated-' * 8
    mesh.update(pos=append_stream(payload, 'f', [0,0,0,1,0,0,0,1,0,4,0,0,5,0,0,4,1,0]),
                idx=append_stream(payload, 'I', [0,1,2,3,4,5]), drawindexed=[6,0,0],
                component=component, identity={'key': 'identity-01', 'component': component})
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page, 2)
    page.locator('#inspector-tab').click()
    rows = page.locator('.draw-item')
    rows.nth(0).click()
    page.locator('[data-mesh-edit-action="separate"]').click()
    page.locator('#dialog-ok').click()
    header = page.locator('.group-hdr').first
    undo = header.locator('[data-mesh-edit-action="undo"]')
    redo = header.locator('[data-mesh-edit-action="redo"]')
    apply = header.locator('[data-mesh-header-action="apply"]')
    cancel = header.locator('[data-mesh-header-action="cancel"]')
    assert apply.is_enabled() and cancel.is_enabled()
    assert apply.get_attribute('aria-label') == 'Apply Mesh Changes'
    assert cancel.get_attribute('aria-label') == 'Cancel Mesh Changes'
    assert undo.get_attribute('aria-keyshortcuts') == 'Control+Z'
    assert undo.get_attribute('aria-label') == 'Undo'
    assert redo.get_attribute('data-tip') == 'Redo (Ctrl+Y)'
    assert undo.locator('use').get_attribute('href') == '#icon-undo'
    assert redo.locator('use').get_attribute('href') == '#icon-redo'
    assert page.locator('.group-hdr').nth(1).locator('.mesh-history-actions').is_hidden()
    assert header.locator('.mesh-edit-badge').evaluate("""badge => {
      const reference = document.createElement('span');
      badge.append(reference);
      const matches = token => {
        reference.style.color = 'var(--' + token + ')';
        return getComputedStyle(badge).color === getComputedStyle(reference).color;
      };
      const initial = badge.dataset.state;
      badge.dataset.state = 'pending';
      const pending = matches('text-muted') && getComputedStyle(badge).borderTopWidth === '1px';
      badge.dataset.state = 'applied';
      const applied = matches('accent-soft') && getComputedStyle(badge).borderTopStyle === 'solid';
      badge.dataset.state = initial;
      reference.remove();
      return pending && applied;
    }""")
    for width in (1280, 960):
        page.set_viewport_size({'width': width, 'height': 900})
        bounds = [item.bounding_box() for item in (header.locator('.mesh-edit-badge'), apply, cancel, undo, redo)]
        assert all(left['x'] + left['width'] <= right['x'] for left, right in zip(bounds, bounds[1:]))
        outer = header.bounding_box()
        assert bounds[-1]['x'] + bounds[-1]['width'] <= outer['x'] + outer['width'] + 0.5
    page.keyboard.press('Control+z')
    assert rows.count() == 2
    assert header.locator('.mesh-edit-badge').is_hidden()
    assert apply.is_hidden() and cancel.is_hidden()
    assert redo.is_visible() and redo.is_enabled()
    page.keyboard.press('Control+y')
    assert rows.count() == 3
    undo.click()
    assert rows.count() == 2
    redo.click()
    assert rows.count() == 3
    assert page.locator('.group-hdr.selected').count() == 0
    assert page.locator('.draw-item.selected').count() == 1
    for tag in ('input', 'textarea', 'div'):
        page.evaluate("""tag => {
          const editor = document.createElement(tag);
          editor.id = 'fixture-editor';
          if (tag === 'div') editor.contentEditable = 'true';
          document.body.appendChild(editor); editor.focus();
        }""", tag)
        page.keyboard.type('x')
        page.keyboard.press('Control+z')
        assert rows.count() == 3
        assert page.locator('#fixture-editor').evaluate('node => node.value ?? node.textContent') == ''
        page.evaluate('document.getElementById("fixture-editor").remove()')
    page.locator('.group-hdr .group-name').first.click()
    cancel.click()
    page.keyboard.press('Control+z')
    assert rows.count() == 3
    page.locator('#dialog-cancel').click()
    page.evaluate("document.body.classList.add('feature-edit-mesh-off')")
    assert undo.is_hidden() and redo.is_hidden()
    assert apply.is_hidden() and cancel.is_hidden()
    page.keyboard.press('Control+z')
    assert rows.count() == 3
    page.evaluate("document.body.classList.remove('feature-edit-mesh-off')")
    for field, value, restored in [('meshEditApplying', True, False), ('meshEditWritable', False, True)]:
        page.evaluate("""([field, value]) => {
          const component = window.modViewer.activeMeshes[0].userData.componentDescriptor;
          component[field] = value; component.syncEditState();
        }""", [field, value])
        assert undo.is_disabled()
        assert apply.is_disabled() and cancel.is_disabled()
        page.keyboard.press('Control+z')
        assert rows.count() == 3
        page.evaluate("""([field, value]) => {
          const component = window.modViewer.activeMeshes[0].userData.componentDescriptor;
          component[field] = value; component.syncEditState();
        }""", [field, restored])
    for interaction in ('transform', 'picking'):
        page.evaluate("""async interaction => {
          const rig = await import('./js/scene/rig-overlay-state.js');
          window.__setRigInteraction = interaction === 'transform'
            ? rig.setRigTransformInteractionActive : rig.setRigJointPickingActive;
          window.__setRigInteraction(true);
        }""", interaction)
        page.keyboard.press('Control+z')
        assert rows.count() == 3
        page.evaluate('window.__setRigInteraction(false)')
    for key in ('Control+Shift+z', 'Control+Alt+z', 'Meta+z'):
        page.keyboard.press(key)
        assert rows.count() == 3
    page.evaluate("""() => {
      window.__blockUndo = event => {if (event.key === 'z') event.preventDefault();};
      document.addEventListener('keydown', window.__blockUndo, true);
    }""")
    page.keyboard.press('Control+z')
    assert rows.count() == 3
    page.evaluate("document.removeEventListener('keydown', window.__blockUndo, true)")
    page.keyboard.press('Control+z')
    assert rows.count() == 2
    page.keyboard.press('Control+y')
    assert rows.count() == 3
    page.keyboard.press('Control+z')
    rows.nth(1).click()
    page.locator('[data-mesh-edit-action="separateSelection"]').click()
    assert redo.is_disabled()
    page.keyboard.press('Control+y')
    assert rows.count() == 2
    page.keyboard.press('Escape')
    assert bridge_calls(page, 'meshApply') == bridge_calls(page, 'export') == []
    assert page.evaluate('!window.__bridge.pending["fixture-01"]')


def test_edit_mesh_feature_off_preserves_visibility_actions(viewer):
    payload = model_payload()
    payload['meshes']['mesh-00']['sources'][0]['occurrence'] = {
        'section': 'TextureOverrideFixture', 'ordinal': 0, 'path': []}
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page)
    page.locator('#inspector-tab').click()
    page.locator('.draw-item').click()
    section = page.locator('.inspector-mesh-edit-section')
    assert section.is_visible()
    header_actions = page.locator('.inspector-mesh-edit-actions')
    assert header_actions.is_visible()
    page.locator('.draw-item').click(button='right')
    menu = page.locator('.mesh-context-menu')
    assert menu.locator('[data-i18n="mesh.separateLooseParts"]').is_visible()
    page.evaluate("""() => {
      document.body.classList.add('feature-edit-mesh-off');
    }""")
    assert section.is_hidden()
    assert header_actions.is_hidden()
    assert menu.locator('.mesh-isolate-action').is_visible()
    page.evaluate("""() => {
      const mesh = window.modViewer.activeMeshes[0];
      mesh.userData.componentDescriptor.getMeshEditTools(mesh).run('separateSelection');
    }""")
    assert page.evaluate('async () => !(await import("./js/scene/selection.js")).getFaceSelection()')
    page.evaluate("""() => {
      document.body.classList.remove('feature-edit-mesh-off');
      window.modViewer.activeMeshes[0].userData.componentDescriptor.meshEditWritable = false;
      window.dispatchEvent(new CustomEvent('mod-viewer-mesh-edit-tools-changed'));
    }""")
    assert header_actions.locator('[data-mesh-edit-action="separate"]').is_disabled()
    assert header_actions.locator('[data-mesh-edit-action="separateSelection"]').is_disabled()
    page.evaluate("document.body.classList.add('feature-edit-mesh-off')")
    point = project_mesh_points(page, [[0.25, 0.25, 0]])[0]
    page.mouse.click(*point, button='right')
    assert menu.is_visible()
    assert menu.locator('.mesh-create-toggle-action').is_visible()
    actions = menu.locator('.mesh-edit-context-action')
    assert actions.count() > 0
    assert all(actions.nth(index).is_hidden() for index in range(actions.count()))
    page.evaluate("document.body.classList.add('feature-modify-toggle-off')")
    page.mouse.click(*point, button='right')
    assert menu.is_visible()
    assert menu.locator('button:visible').evaluate_all(
        'buttons => buttons.map(button => button.dataset.i18n)') == ['mesh.rename', 'mesh.isolateSelected']
    assert bridge_calls(page, 'meshApply') == []


def test_mesh_create_toggle_reuses_modal_selection_and_semantic_refresh(viewer):
    payload = model_payload(2)
    for index, mesh in enumerate(payload['meshes'].values()):
        source = mesh['sources'][0]
        source.update(line=10 + index, occurrence={
            'section': source['section'], 'ordinal': index, 'path': []})
    payload['meshes']['mesh-01']['display_name'] = 'Component01-1'
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page, 2)
    rows = page.locator('.draw-item')
    action = page.locator('.mesh-create-toggle-action')
    rows.nth(0).click(button='right')
    action.click()
    page.locator('#tm-save').wait_for(state='visible')
    page.wait_for_function('!document.getElementById("tm-save").disabled')
    assert rows.nth(0).locator('.mesh-name').inner_text() == '3, 0, 0'
    assert page.locator('#tm-name').input_value() == 'mesh-00'
    assert page.locator('#tm-var').input_value() == 'mesh_00'
    assert page.locator('#tm-key').input_value() == "no_ctrl no_Shift no_alt '"
    assert page.locator('#tm-back').input_value() == ''
    assert page.locator('#tm-back').is_enabled()
    assert page.locator('#tm-key').is_enabled()
    for field, value in [('ini', 'source-01.ini'), ('values', '0,1'), ('default', '0')]:
        assert page.locator(f'#tm-{field}').input_value() == value
        assert page.locator(f'#tm-{field}').is_disabled()
    page.locator('#tm-cancel').click()

    rows.nth(1).click(modifiers=['Control'])
    rows.nth(1).click(button='right')
    assert page.locator('.draw-item.selected').count() == 2
    action.click()
    page.wait_for_function('!document.getElementById("tm-save").disabled')
    assert page.locator('#tm-name').input_value() == 'Component01-1'
    assert page.locator('#tm-var').input_value() == 'Component01_1'
    page.locator('#tm-save').click()
    page.wait_for_function('window.__bridge.calls.some(call => call.name === "semanticState")')
    request = bridge_calls(page, 'toggleAdd')[0]
    assert request[:7] == ['fixture-01', 'source-01.ini', 'Component01-1',
                          "no_ctrl no_Shift no_alt '", 'Component01_1', ['0', '1'],
                          {'default': '0', 'record_targets': [
                              {'ini': source['ini'], 'line': source['line'],
                               'section': source['section'], 'occurrence': source['occurrence'],
                               'drawindexed': mesh['drawindexed']}
                              for mesh in payload['meshes'].values() for source in mesh['sources']]}]
    assert bridge_calls(page, 'record') == []
    assert len(bridge_calls(page, 'load')) == 1
    assert len(bridge_calls(page, 'semanticState')) == 1
    assert bridge_calls(page, 'export') == []

    if page.locator('#controls-panel').is_hidden():
        page.locator('#controls-tab').click()
    page.locator('#toggle-add-btn').click()
    page.wait_for_function('!document.getElementById("tm-save").disabled')
    for field in ('ini', 'values', 'default'):
        assert page.locator(f'#tm-{field}').is_enabled()
    for field in ('name', 'var', 'key', 'values', 'default'):
        assert page.locator(f'#tm-{field}').input_value() == ''
    assert len(bridge_calls(page, 'toggleKey')) == 2
    page.locator('#tm-cancel').click()
    page.evaluate('window.__bridge.results.toggleKey = {key: ""}')
    rows.nth(0).click(button='right')
    action.click()
    page.wait_for_function('!document.getElementById("tm-save").disabled')
    assert 'No automatic key binding available' in page.locator('#tm-error').inner_text()
    assert page.locator('#tm-key').input_value() == ''
    page.locator('#tm-key').fill('F9')
    page.locator('#tm-cancel').click()


def test_mesh_create_toggle_refuses_incomplete_or_transient_selection(viewer):
    payload = controlled_payload(2)
    for index, mesh in enumerate(payload['meshes'].values()):
        source = mesh['sources'][0]
        source.update(line=10 + index, occurrence={
            'section': source['section'], 'ordinal': index, 'path': []})
    page = viewer({'fixture-01': payload})
    open_model(page, 'fixture-01')
    wait_loaded(page, 2)
    rows = page.locator('.draw-item')
    rows.nth(0).click()
    rows.nth(1).click(modifiers=['Control'])
    page.evaluate('window.__sourceSnapshot = window.modViewer.activeMeshes.map(mesh => structuredClone(mesh.userData.sources))')
    for state in ('mixed', 'merged', 'unapplied', 'loose', 'assetFill', 'missing', 'commandPath', 'clean'):
        page.evaluate("""state => {
          const [first, second] = window.modViewer.activeMeshes;
          for (const [index, mesh] of [first, second].entries()) {
            mesh.userData.sources = structuredClone(window.__sourceSnapshot[index]);
            mesh.userData.componentDescriptor.meshEditState = 'clean';
            mesh.userData.assetFill = false;
            delete mesh.userData.loosePartParent;
          }
          if (state === 'mixed') second.userData.sources[0].ini = 'source-02.ini';
          if (state === 'merged') first.userData.sources.push({...first.userData.sources[0], ini: 'source-02.ini'});
          if (state === 'unapplied') second.userData.componentDescriptor.meshEditState = 'edited';
          if (state === 'assetFill') second.userData.assetFill = true;
          if (state === 'loose') second.userData.loosePartParent = first;
          if (state === 'missing') second.userData.sources = [];
          if (state === 'commandPath') second.userData.sources[0].occurrence.path = [['CommandListFixture', 0]];
        }""", state)
        rows.nth(0).click(button='right')
        assert page.locator('.draw-item.selected').count() == 2
        assert page.locator('.mesh-create-toggle-action').is_visible() == (state == 'clean')
    page.locator('[data-i18n="mesh.separateBySelection"]').click()
    rows.nth(0).click(button='right')
    assert page.locator('.mesh-create-toggle-action').is_hidden()
    page.locator('[data-i18n="mesh.cancelSelection"]').click()
    if page.locator('#controls-panel').is_hidden():
        page.locator('#controls-tab').click()
    page.locator('#toggle-list .toggle-more-btn').first.click()
    page.get_by_role('menuitem', name='Record toggle mesh visibility').click()
    page.locator('.toggle-row.recording').wait_for()
    rows.nth(0).click(button='right')
    assert page.locator('.mesh-context-menu').is_hidden()
    page.locator('.toggle-record-cancel').click()
    assert bridge_calls(page, 'toggleAdd') == []
    assert bridge_calls(page, 'record') == []
