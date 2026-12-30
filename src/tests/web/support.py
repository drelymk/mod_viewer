"""Reusable browser harness for frontend integration tests."""

import copy
import io
import json
import re
from urllib.request import ProxyHandler, build_opener

import pytest
from PIL import Image

from app.settings import paths as paths
from app.runtime import server as server

from . import EDGE_ARGS


def unavailable(config, message):
    if config.getoption("--require-browser") or config.getoption("--require-webgpu"):
        pytest.fail(message, pytrace=False)
    pytest.skip(message)


def record_context(request, context):
    if request.config.getoption("--browser-artifacts"):
        context.tracing.start(screenshots=True, snapshots=True)
        request.node.browser_contexts = getattr(request.node, "browser_contexts", [])
        request.node.browser_contexts.append(context)


def require_adapter(page):
    if not page.evaluate("async () => !!navigator.gpu && !!await navigator.gpu.requestAdapter({featureLevel:'core'})"):
        pytest.skip("viewer tests require a compatible WebGPU adapter")


@pytest.fixture(scope="session")
def frontend_url(pytestconfig):
    if not paths.has_vendored_three():
        unavailable(pytestconfig, "frontend smoke tests require the vendored Three.js assets")
    return server.start()


@pytest.fixture(scope="session")
def edge_browser(pytestconfig):
    try:
        import playwright.sync_api as playwright
    except ImportError:
        playwright = None
    if playwright is None:
        unavailable(pytestconfig, "frontend smoke tests require Playwright")
    with playwright.sync_playwright() as runtime:
        try:
            # Tests use the local server directly. Ambient proxy discovery can
            # otherwise delay the first request in every isolated context.
            browser = runtime.chromium.launch(
                channel="msedge", headless=True,
                args=EDGE_ARGS)
        except playwright.Error:
            browser = None
        if browser is None:
            unavailable(pytestconfig, "frontend smoke tests require a compatible browser runtime")
        yield browser
        browser.close()


@pytest.fixture(scope="session")
def module_document(frontend_url):
    """Reuse the served import map without duplicating vendor URL rules."""
    with build_opener(ProxyHandler({})).open(frontend_url, timeout=5) as response:
        html = response.read().decode("utf-8")
    import_map = re.search(
        r'<script type="importmap"[^>]*>.*?</script>', html, re.DOTALL)
    assert import_map, "The frontend must provide its vendored module import map"
    return f"<!doctype html><html><head>{import_map[0]}</head><body></body></html>"


@pytest.fixture(scope="module")
def module_context(edge_browser):
    """Reuse browser setup while keeping module pages independently isolated."""
    context = edge_browser.new_context(bypass_csp=True)
    try:
        yield context
    finally:
        context.close()


@pytest.fixture
def module_page(module_context, frontend_url, module_document, request):
    """Isolate module contracts without starting the viewer or its GPU scene."""
    record_context(request, module_context)
    page = module_context.new_page()
    request.addfinalizer(page.close)
    # Import subjects explicitly on the real server's origin, with no app
    # entrypoint, editor scripts, UI stylesheet, or renderer startup.
    url = frontend_url.rstrip("/") + "/__module_test__.html"
    page.route(url, lambda route: route.fulfill(
        status=200, content_type="text/html", body=module_document))
    page.goto(url)
    if request.config.getoption("--require-webgpu"):
        require_adapter(page)
    return page


@pytest.fixture
def viewer(edge_browser, frontend_url, request):
    """Isolated viewer pages with an observable native bridge double."""
    contexts = []

    def create(responses, pending=None, startup=None, native=None, preferences=None, autohide=False):
        context = edge_browser.new_context(bypass_csp=True, viewport={"width": 1280, "height": 900})
        contexts.append(context)
        record_context(request, context)
        state = json.dumps({
            "pending": pending or {}, "startup": startup,
            "controls": {path: value.get('controls', {}) for path, value in responses.items()},
            "results": native or {},
        })
        context.add_init_script("""
          window.__bridge = __STATE__;
          const state = window.__bridge;
          state.calls = [];
          state.errors = {};
          state.blocked = {};
          state.waiters = {};
          state.iniText = '[SectionFixture]\\nvalue = 0\\n';
          state.release = name => {
            state.blocked[name] = false;
            (state.waiters[name] || []).splice(0).forEach(resolve => resolve());
          };
          const load = async path => {
            const payload = await window.__fixtureLoad(path);
            if (state.controls[path]) payload.controls = structuredClone(state.controls[path]);
            return payload;
          };
          const semantics = async path => {
            const payload = await window.__fixtureLoad(path, false);
            return {meshes: payload.meshes, controls: state.controls[path] || payload.controls,
              state: payload.state, material_profiles: payload.metadata?.material_profiles || {}};
          };
          const stage = path => {state.pending[path] = true; return {ok: true, result: {}};};
          const call = (name, result) => async (...args) => {
            state.calls.push({name, args});
            if (state.errors[name]) throw new Error('fixture failure');
            const value = structuredClone(await (Object.hasOwn(state.results, name)
              ? state.results[name] : typeof result === 'function' ? result(...args) : result));
            if (state.blocked[name]) await new Promise(resolve => (state.waiters[name] ||= []).push(resolve));
            return value;
          };
          window.pywebview = {api: {
            get_viewer_preferences: call('preferencesRead', () => window.__fixturePreferences()),
            get_game_profiles: call('gameProfiles', {games: [
              {id: 'genshin', label: 'Genshin Impact', assetType: 'GIMI', addAssetFields: ['dump_folder'], folderFields: [], view: {uprightRotation: false, initialRotationYDeg: 0}},
              {id: 'zzz', label: 'Zenless Zone Zero', assetType: 'ZZMI', addAssetFields: ['dump_folder'], folderFields: [], view: {uprightRotation: true, initialRotationYDeg: 0}},
              {id: 'wuwa', label: 'Wuthering Waves', assetType: 'WWMI', addAssetFields: ['dump_folder'], folderFields: [], view: {uprightRotation: true, initialRotationYDeg: 180}},
              {id: 'hsr', label: 'Honkai: Star Rail', assetType: null, view: {uprightRotation: false, initialRotationYDeg: 0}},
            ]}),
            set_viewer_preferences: call('preferencesSave', changes => window.__fixturePreferences(changes)),
            select_folder: call('pick', () => {
              const path = state.nextPath || null;
              state.nextPath = null;
              return path;
            }),
            consume_startup_request: call('startup', () => {const request = state.startup; state.startup = null; return request;}),
            set_fullscreen: call('fullscreen', enabled => ({value: !!enabled})),
            check_for_update: call('updateCheck', null),
            open_update_page: call('updateOpen', true),
            skip_update_version: call('updateSkip', true),
            load_mod: call('load', load),
            import_mod: call('import', load),
            select_archive_mod: call('archivePick', () => {
              const path = state.nextPath || null; state.nextPath = null; return path;
            }),
            load_asset: call('asset', path => window.__fixtureLoad(path)),
            export_asset_textures: call('assetTextures', {saved: 1}),
            has_pending_changes: call('pending', path => !!state.pending[path]),
            discard_changes: call('discard', path => {state.pending[path] = false;}),
            clear_model_preview: call('clearPreview', () => {}),
            export_changes: call('export', path => {
              if (state.exportFailure) return {saved: [], failed: [{ini: 'source-01.ini', error: 'fixture failure'}]};
              state.pending[path] = false;
              return {saved: ['source-01.ini'], failed: []};
            }),
            get_mod_folders: call('folders', {folders: []}),
            get_asset_folders: call('assets', {folders: []}),
            list_subfolders: call('modChildren', {folders: []}),
            list_asset_subfolders: call('assetChildren', {folders: []}),
            open_mod_folder: call('modFolderOpen', {ok: true}),
            open_asset_folder: call('assetFolderOpen', {ok: true}),
            get_diagnostics: call('diagnostics', {summary: {issues: 0, errors: 0}, files: {}, issues: []}),
            list_ini_files: call('iniList', [{value: 'source-01.ini', label: 'source-01.ini'}]),
            get_ini_text: call('iniRead', (path, ini) => ({ini, text: state.iniText, dirty: !!state.pending[path]})),
            update_ini_text: call('iniUpdate', (path, ini, text) => {
              state.iniText = text; stage(path); return {pending: true};
            }),
            remove_ini: call('iniRemove', {saved: true}),
            list_toggle_source_inis: call('toggleSources', [{value: 'source-01.ini', label: 'source-01.ini'}]),
            next_toggle_key: call('toggleKey', {key: "no_ctrl no_Shift no_alt '"}),
            get_toggle_details: call('toggleDetails', () => ({name: 'control-01', key: 'K', back: '', vars: {input01: ['0', '1']}})),
            add_toggle: call('toggleAdd', (path, ini, name, key, variable, values) => {
              state.controls[path].toggles.KeyFixture = {name, ini, section: 'KeyFixture', wired: true,
                vars: [{var: variable, default: values[0], values}]}; return stage(path);
            }),
            edit_toggle: call('toggleEdit', (path, ini, section, changes) => {
              state.controls[path].toggles[section].name = changes.new_name; return stage(path);
            }),
            delete_toggle: call('toggleDelete', (path, ini, section) => {
              delete state.controls[path].toggles[section]; return stage(path);
            }),
            delete_menu_toggles: call('menuDelete', (path) => {
              state.controls[path].menu = Object.fromEntries(Object.entries(state.controls[path].menu || {})
                .filter(([, info]) => info.kind === 'shape_slider'));
              return stage(path);
            }),
            get_record_positions: call('recordPositions', {positions: 2, vars: ['input01']}),
            record_toggle: call('record', stage),
            get_control_state: call('controls', semantics),
            get_mesh_semantics: call('semantics', semantics),
            get_semantic_state: call('semanticState', semantics),
            load_missing_asset_parts: call('fill', async () => ({status: 'loaded', fill_id: 'fill-01',
              payload: await window.__fixtureLoad('fixture-fill')})),
            remove_missing_asset_parts: call('fillRemove', {status: 'removed', removed: true}),
            save_texture_color: call('textureSave', {status: 'error', error_code: 'fixture_rejected'}),
            apply_component_mesh_changes: call('meshApply', stage),
            save_mesh_names: call('names', {}),
            save_mesh_textures: call('textures', {}),
            save_mesh_color_adjustment: call('color', {}),
            get_model_skinning_preview: call('weights', () => window.__fixtureLoad('fixture-weights')),
          }};
        """.replace('__STATE__', state))
        def load_fixture(_source, path, publish=True):
            payload = copy.deepcopy(responses[path])
            blob = payload.pop('_fixture_blob', None)
            if blob is not None and publish:
                descriptor = {
                    'url': server.publish_geometry(blob, replace=False),
                    'length': len(blob) + payload.pop('_fixture_length_delta', 0),
                }
                payload['data' if path == 'fixture-weights' else 'geometry'] = descriptor
            if payload.pop('_fixture_missing_geometry', False):
                payload['geometry']['url'] = '/geometry/fixture-missing'
            return payload

        # Panels are docked open by default; tests of the auto-hide itself pass autohide=True,
        # which turns on the saved "Hide panels" preference.
        saved_preferences = {**({'panelAutoHide': True} if autohide else {}), **(preferences or {})}

        def preference_fixture(_source, changes=None):
            if changes is not None:
                saved_preferences.update(changes)
            return {"value": dict(saved_preferences)}

        context.expose_binding('__fixturePreferences', preference_fixture)
        context.expose_binding('__fixtureLoad', load_fixture)
        page = context.new_page()
        page.goto(frontend_url)
        require_adapter(page)
        page.wait_for_function('window.modViewer !== undefined')
        if autohide:
            page.wait_for_function("document.getElementById('panel-autohide-btn').getAttribute('aria-pressed') === 'true'")
        return page

    yield create
    for context in reversed(contexts):
        context.close()


def widen_for_viewport_clicks(page):
    """Docks float over a full-canvas view; widen it so wide meshes clear both docks."""
    page.set_viewport_size({"width": 1600, "height": 900})


def open_model(page, path):
    page.evaluate('path => {window.__bridge.nextPath = path;}', path)
    page.locator('#open-btn').click()


def wait_loaded(page, count=1):
    page.wait_for_function('count => window.modViewer.activeMeshes.length === count && !document.querySelector("#loading").classList.contains("show") && !document.querySelector("#open-btn").disabled', arg=count)
    page.locator('.draw-item').first.wait_for()


ALL_AUTO_LOAD = {'autoLoadWeight': True, 'autoLoadRig': True, 'autoLoadAnimation': True}


def expand_weight_rig_sections(page, order=(2, 1, 0)):
    """Expand every collapsed Weight/Rig section (Weight, Rig, Animation indexes), as a user does.

    Animation goes first by default: its clips need only the shared weights, so
    they are ready before the slower Rig branch starts.
    """
    toggles = page.locator('.weight-rig-section-toggle')
    toggles.first.wait_for()
    for index in order:
        if toggles.nth(index).get_attribute('aria-expanded') == 'false':
            toggles.nth(index).click()


def bridge_calls(page, name):
    return page.evaluate("name => window.__bridge.calls.filter(call => call.name === name).map(call => call.args)", name)


def mesh_pixel(page):
    """Sample the generated triangle away from edges and UI overlays."""
    return mesh_pixels(page, [[0.25, 0.25, 0]])[0]


def project_mesh_points(page, points):
    return page.evaluate("""async points => {
      const THREE = await import('three/webgpu');
      const {camera, renderer} = await import('./js/scene/scene.js');
      const mesh = window.modViewer.activeMeshes[0];
      const rect = renderer.domElement.getBoundingClientRect();
      return points.map(values => {
        const p = new THREE.Vector3(...values).applyMatrix4(mesh.matrixWorld).project(camera);
        return [Math.round(rect.left + (p.x + 1) * rect.width / 2),
                Math.round(rect.top + (1 - p.y) * rect.height / 2)];
      });
    }""", points)


def mesh_pixels(page, points):
    previous = page.evaluate('window.modViewer.getRenderCount()')
    page.evaluate("""async () => {
      const {requestRender} = await import('./js/scene/render-scheduler.js');
      requestRender();
    }""")
    page.wait_for_function('count => window.modViewer.getRenderCount() > count', arg=previous)
    projected = project_mesh_points(page, points)
    with Image.open(io.BytesIO(page.screenshot())) as image:
        rgb = image.convert('RGB')
        return [rgb.getpixel(tuple(point)) for point in projected]


def wait_texture(page, index=0, role='diffuse'):
    page.evaluate("""async () => {
      const {getGameMaterialTexture} = await import('./js/mesh/material-profile.js');
      window.__getTexture = getGameMaterialTexture;
    }""")
    page.wait_for_function("""({index, role}) =>
      !!window.__getTexture(window.modViewer.activeMeshes[index]?.material, role)?.image
    """, arg={'index': index, 'role': role})


def set_geometry_blob(page, geometry):
    page.evaluate("""async bytes => {
      const {setGeometryBlob} = await import('./js/textures/decode.js');
      setGeometryBlob(new Uint8Array(bytes).buffer);
    }""", list(geometry.data))


def prepare_compute_clock(page):
    page.evaluate("""async () => {
      const THREE = await import('three/webgpu');
      window.__animation = await import('./js/mesh/animation-runtime.js');
      window.__controls = await import('./js/editing/control-state.js');
      const {setGeometryBlob} = await import('./js/textures/decode.js');
      let blob = new Uint8Array();
      const pending = new Map();
      let serial = 0;
      window.requestAnimationFrame = callback => {pending.set(++serial, callback); return serial;};
      window.cancelAnimationFrame = id => pending.delete(id);
      window.__frame = now => {
        const id = Math.min(...pending.keys()), callback = pending.get(id);
        if (!callback) throw new Error('No animation frame scheduled');
        pending.delete(id); callback(now);
      };
      window.__pendingFrames = () => pending.size;
      window.__appendGeometry = array => {
        const bytes = new Uint8Array(array.buffer, array.byteOffset, array.byteLength);
        const offset = blob.length, next = new Uint8Array(offset + bytes.length);
        next.set(blob); next.set(bytes, offset); blob = next;
        setGeometryBlob(blob.buffer);
        return {offset, length: bytes.length};
      };
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute([0,0,0, 1,0,0, 0,1,0], 3));
      geometry.setAttribute('normal', new THREE.Float32BufferAttribute([0,0,2, 0,0,2, 0,0,2], 3));
      geometry.setIndex([0,1,2]);
      window.__mesh = new THREE.Mesh(geometry);
      window.__mesh.userData.basePositions = new Float32Array(geometry.attributes.position.array);
      window.__position = geometry.attributes.position;
      window.__normal = geometry.attributes.normal;
      window.__literal = value => ({kind: 'literal', value});
      window.__variable = variable => ({kind: 'variable', variable});
      window.__enabled = variable => [{kind: 'compare', op: '==',
        left: window.__variable(variable), right: window.__literal(1)}];
      window.__advance = (variable, speed, conditions) => ({op: 'set', variable, conditions,
        expression: {kind: 'binary', op: '+', left: window.__variable(variable),
          right: {kind: 'binary', op: '*', left: window.__literal(speed), right: {kind: 'dt'}}}});
    }""")
