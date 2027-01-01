import math
import pytest
import struct

from .payloads import append_stream, model_payload, weighted_payload
from .support import ALL_AUTO_LOAD, bridge_calls, expand_weight_rig_sections, open_model, wait_loaded


def wait_activation_settled(page, rig='!feature.getModelRigState().loading'):
    """Wait until Weight/Rig activation finished and the Rig satisfies `rig`."""
    page.evaluate('''async () => {
      window.__weightFeatureModule=await import('./js/weight-rig/weight-rig-feature.js');
    }''')
    page.wait_for_function(f'''() => {{
      const feature=window.__weightFeatureModule.getLoadedWeightRigFeature();
      return feature && !feature.isWeightRigActivating() && {rig};
    }}''')


@pytest.mark.parametrize('stage', ['texture', 'fill', 'weights'])
def test_auto_weight_rig_cancels_deferred_work_on_model_switch(viewer, stage):
    payload, weights = weighted_payload()
    payload['asset_resolution'] = {'configured_roots': 1}
    if stage == 'texture':
        payload['textures'] = {'diffuse::texture01.png': '/fixture-pending.png'}
        payload['meshes']['mesh-00']['tex_key'] = 'diffuse::texture01.png'
    page = viewer({'model01': payload, 'model02': model_payload(), 'fixture-weights': weights},
                  preferences={**ALL_AUTO_LOAD, 'autoRestoreMissingAssetParts': True},
                  native={'fill': {'status': 'nothing_missing'}})
    requests = []
    page.route('**/fixture-pending.png', lambda route: requests.append(route))
    page.evaluate('''stage => {
      window.__bridge.blocked[stage]=true;
      const original=window.pywebview.api.get_model_skinning_preview;
      window.pywebview.api.get_model_skinning_preview=async (...args)=>{
        const result=await original(...args);window.__weightRequestFinished=true;return result;
      };
    }''', stage)
    open_model(page, 'model01')
    wait_loaded(page)
    if stage == 'texture':
        page.wait_for_function("performance.getEntriesByType('resource').length > 0")
        assert requests
    else:
        page.wait_for_function("stage=>window.__bridge.calls.some(call=>call.name===stage)", arg=stage)
    # The skin decode is prefetched with the load; only installing it waits for this stage.
    page.wait_for_function("window.__bridge.calls.some(call=>call.name==='weights')")
    assert bridge_calls(page, 'weights') == [['model01']]
    open_model(page, 'model02')
    wait_loaded(page)
    if stage == 'texture':
        requests[0].abort()
    else:
        page.evaluate('stage=>window.__bridge.release(stage)', stage)
    if stage == 'weights':
        page.wait_for_function('window.__weightRequestFinished')
    wait_activation_settled(page)
    assert page.evaluate('''async () => {
      const {getLoadedWeightRigFeature}=await import('./js/weight-rig/weight-rig-feature.js');
      const feature=getLoadedWeightRigFeature();
      return !feature.getModelRigState().loaded && !feature.getRigAnimationState().clips.length &&
        feature.getModelWeightState().sources.length===0;
    }''')
    assert bridge_calls(page, 'weights') == [['model01']]
    assert page.locator('#animation-playback').is_hidden()


@pytest.mark.parametrize('kind', ['mod', 'asset'])
def test_auto_weight_rig_load_order_and_viewport_playback_lifecycle(viewer, kind):
    payload, weights = weighted_payload()
    payload['asset_resolution'] = {'configured_roots': 1}
    if kind == 'asset':
        payload['metadata'].update(source_kind='asset', asset=dict(rig_session='session01', path='Asset01'))
    bones = [dict(name='Root', parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1]),
             dict(name='Joint01', parent=0, translation=[1, 0, 0], rotation=[0, 0, 0, 1])]
    sequence = dict(id='sequence01', name='Sequence01', cyclic=True, restart=0,
                    steps=[dict(clip=clip, start=0, leave=.5, fade=0) for clip in ['clip01', 'clip02']])
    weights['game_rigs'] = {'rig01': dict(id='rig01', version=2, bones=bones, animation_session='session01',
        animations=[dict(id=clip, name=clip, duration=1) for clip in ['clip01', 'clip02']]
        + [dict(id='shared01', name='Set01 / Shared01', duration=1, shared=True)],
        animation_sequences=[sequence])}
    weights['meshes']['mesh-00'].update(game_rig_id='rig01', game_bone_map={'0': 0, '1': 1})
    page = viewer({'model01': payload, 'model02': model_payload(), 'fixture-weights': weights},
                  preferences={**ALL_AUTO_LOAD, 'autoRestoreMissingAssetParts': True},
                  native={'fill': {'status': 'nothing_missing'}})
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.evaluate('''() => {
      const weights=window.pywebview.api.get_model_skinning_preview;
      const preview=async (...args)=>{
        const value=await weights(...args);
        if(window.__noClips)value.game_rigs.rig01.animations=[];
        return value;
      };
      window.pywebview.api.get_model_skinning_preview=preview;
      window.pywebview.api.get_asset_skinning_preview=preview;
      const values=new Float32Array([
        0,0,0,0,0,0,1, 1,0,0,0,0,0,1,
        1,0,0,0,0,0,1, 1,0,0,0,0,0,1,
      ]);
      const url=URL.createObjectURL(new Blob([values]));
      const load=async (token,id)=>({status:'ok',clip:{skeleton_id:'rig01',frame_count:2,
        bone_count:2,duration:1,data:{url,length:values.byteLength}}});
      window.pywebview.api.get_model_animation=load;
      window.pywebview.api.get_asset_animation=load;
      window.__bridge.blocked.fill=true;
      window.__bridge.blocked.weights=true;
    }''')
    if kind == 'mod':
        open_model(page, 'model01')
        wait_loaded(page)
        page.wait_for_function("window.__bridge.calls.some(call=>call.name==='fill')")
        # Prefetched with the load (still blocked) and taken once fill settles: never asked twice.
        assert bridge_calls(page, 'weights') == [['model01']]
        assert bridge_calls(page, 'diagnostics') == []
        page.evaluate("window.__bridge.release('fill')")
    else:
        assert page.evaluate("window.modViewer.switchAsset('model01',{asset:true})")
        wait_loaded(page)
        assert bridge_calls(page, 'fill') == []
    page.wait_for_function("window.__bridge.calls.some(call=>call.name==='weights')")
    if kind == 'mod':
        assert bridge_calls(page, 'diagnostics') == []
    assert page.locator('#weight-rig-panel').is_hidden()
    # The mod's request may precede the feature (it is prefetched); wait for the feature itself.
    assert not page.evaluate('''async () => {
      const {getLoadedWeightRigFeature}=await import('./js/weight-rig/weight-rig-feature.js');
      for (let i = 0; i < 500 && !getLoadedWeightRigFeature(); i++) await new Promise(r => setTimeout(r, 10));
      return getLoadedWeightRigFeature().getRigAnimationState().playing;
    }''')
    page.evaluate("window.__bridge.release('weights')")
    page.wait_for_function("document.querySelector('#animation-clip .animation-picker-name').textContent==='clip01'")
    page.wait_for_function("!document.querySelector('#animation-play-pause').disabled")
    if kind == 'mod':
        page.wait_for_function("window.__bridge.calls.some(call=>call.name==='diagnostics')")
    assert page.locator('#animation-playback').is_visible()
    assert page.locator('#animation-frame').is_visible()
    # Rigs without props never offer the Show props toggle.
    assert page.locator('#animation-props').is_hidden()
    page.evaluate('''async () => {
      const {getLoadedWeightRigFeature}=await import('./js/weight-rig/weight-rig-feature.js');
      window.__autoRig=getLoadedWeightRigFeature();
    }''')
    # Enabled Auto load options expand their sections; the panel stays hidden.
    assert page.locator('.weight-rig-section-toggle[aria-expanded="true"]').count() == 3
    # The default clip starts once the shared weights decode; the Rig finishing
    # its build afterwards rebinds that clip instead of stopping it.
    page.wait_for_function('window.__autoRig.getModelRigState().loaded && !window.__autoRig.isWeightRigActivating()')
    assert page.evaluate("window.__autoRig.getRigAnimationState().selected === 'clip01'")
    assert page.evaluate('window.__autoRig.getRigAnimationState().playing')
    playing = "id => window.__autoRig.getRigAnimationState().selected===id && window.__autoRig.getRigAnimationState().playing"
    revision = page.evaluate('window.__autoRig.getModelRigState().structureRevision')
    # Toolbar popovers stay anchored to their button and overlay the dock.
    page.locator('#light-btn').click()
    assert page.evaluate('''() => {
      const popover = document.getElementById('light-popover').getBoundingClientRect();
      const dock = document.getElementById('animation-playback').getBoundingClientRect();
      const button = document.getElementById('light-btn').getBoundingClientRect();
      const top = document.elementFromPoint(popover.left + popover.width / 2, popover.bottom - 2);
      return popover.bottom <= button.top && popover.bottom > dock.top && !!top?.closest('#light-popover');
    }''')
    page.keyboard.press('Escape')
    for control, clip in [('next', 'clip02'), ('next', 'clip01'), ('previous', 'clip02')]:
        page.locator(f'#animation-{control}').click()
        page.wait_for_function(playing, arg=clip)
    page.locator('#animation-play-pause').click()
    assert page.evaluate('!window.__autoRig.getRigAnimationState().playing')
    page.locator('#animation-frame').evaluate("node=>{node.value='0.5';node.dispatchEvent(new Event('input'));}")
    assert page.evaluate('window.__autoRig.getRigAnimationState().time') == .5
    # The picker lists Rest, then clips, sequences and shared clips in labelled groups;
    # the query matches every term and Enter picks the highlighted match.
    picker = page.locator('#animation-picker')
    names = "[...document.querySelectorAll('#animation-options .animation-option-name')].map(node=>node.textContent)"
    page.locator('#animation-clip').click()
    assert picker.is_visible()
    assert page.evaluate(names) == ['Rest pose', 'clip01', 'clip02', 'Sequence01', 'Set01 / Shared01']
    groups = "[...document.querySelectorAll('#animation-options .animation-option-group span:first-child')]"
    assert page.evaluate(groups + ".map(node=>node.textContent)") == ['Clips', 'Sequences', 'Shared']
    assert page.locator('.animation-option[aria-selected="true"]').get_attribute('data-value') == 'clip02'
    page.keyboard.type('CLIP 1')
    assert page.evaluate(names) == ['clip01']
    page.keyboard.press('Enter')
    page.wait_for_function(playing, arg='clip01')
    assert picker.is_hidden()
    assert page.evaluate("document.activeElement.id") == 'animation-clip'
    assert page.evaluate('window.__autoRig.getModelRigState().structureRevision') == revision
    # Shared clips have their own filter, and Next stays within them.
    page.locator('#animation-clip').click()
    page.locator('.animation-filter[data-filter="shared"]').click()
    assert page.evaluate(names) == ['Set01 / Shared01']
    page.locator('.animation-option[data-value="shared01"]').click()
    page.wait_for_function(playing, arg='shared01')
    page.locator('#animation-next').click()
    page.wait_for_function(playing, arg='shared01')
    # Sequences replace the scrubber with a step bar; Next stays within sequences.
    page.locator('#animation-clip').click()
    page.locator('.animation-filter[data-filter="sequences"]').click()
    assert page.evaluate(names) == ['Sequence01']
    page.locator('.animation-option[data-value="sequence01"]').click()
    page.wait_for_function(playing, arg='sequence01')
    page.wait_for_function("window.__autoRig.getRigAnimationState().stepCount===2")
    assert page.locator('#animation-steps .animation-step').count() == 2
    assert page.locator('#animation-frame').is_enabled() and page.locator('#animation-frame').is_visible()
    page.locator('#animation-play-pause').click()
    page.locator('#animation-frame').evaluate("node=>{node.value='0.75';node.dispatchEvent(new Event('input'));}")
    state = page.evaluate('window.__autoRig.getRigAnimationState()')
    assert (state['step'], state['sequenceTime'], state['sequenceDuration']) == (1, pytest.approx(.75), 1)
    assert page.locator('#animation-frame-counter').text_content() == 'Step 2 / 2 · 0.75 / 1.00 s'
    page.locator('#animation-play-pause').click()
    page.locator('#animation-next').click()
    page.wait_for_function(playing, arg='sequence01')
    page.locator('#animation-clip').click()
    page.locator('.animation-filter[data-filter="all"]').click()
    page.locator('.animation-option[data-value=""]').click()
    assert page.evaluate('!window.__autoRig.getRigAnimationState().selected')
    assert page.locator('#animation-clip .animation-picker-name').text_content() == 'Rest pose'
    # Play, Space and Stop resume or leave the last choice instead of the first clip.
    page.locator('#animation-play-pause').click()
    page.wait_for_function(playing, arg='sequence01')
    page.locator('#animation-stop').click()
    assert page.evaluate('!window.__autoRig.getRigAnimationState().selected')
    assert page.locator('#animation-stop').is_disabled()
    page.evaluate('document.activeElement.blur()')
    page.keyboard.press(' ')
    page.wait_for_function(playing, arg='sequence01')
    page.keyboard.press(' ')
    assert page.evaluate('!window.__autoRig.getRigAnimationState().playing')
    # Collapsing the dock keeps play/pause beside the toolbar toggle.
    toggle = page.locator('#animation-toggle-btn')
    toggle.click()
    assert page.locator('#animation-playback').is_hidden()
    assert toggle.get_attribute('aria-pressed') == 'false'
    assert page.locator('#animation-tools #animation-play-pause').is_visible()
    page.locator('#animation-play-pause').click()
    page.wait_for_function(playing, arg='sequence01')
    toggle.click()
    assert page.locator('#animation-transport #animation-play-pause').is_visible()
    open_model(page, 'model02')
    wait_loaded(page)
    page.wait_for_function('!window.__autoRig.isWeightRigActivating()')
    assert page.locator('#animation-playback').is_hidden()
    assert page.locator('#animation-tools').is_hidden()
    assert page.evaluate('!window.__autoRig.getRigAnimationState().playing')
    page.locator('#settings-btn').click()
    checkboxes = [page.locator(f'#settings-auto-load-{name}') for name in ('weight', 'rig', 'animation')]
    assert all(checkbox.is_checked() for checkbox in checkboxes)
    for checkbox in checkboxes:
        checkbox.uncheck()
    page.locator('#settings-done').click()
    previous_loads = len(bridge_calls(page, 'weights'))
    open_model(page, 'model01')
    wait_loaded(page)
    assert len(bridge_calls(page, 'weights')) == previous_loads
    page.evaluate('window.__noClips=true')
    page.locator('#settings-btn').click()
    for checkbox in checkboxes:
        checkbox.check()
    page.locator('#settings-done').click()
    assert page.evaluate('window.modViewer.reloadCurrentMod()')
    page.wait_for_function('window.__autoRig.getModelRigState().loaded && !window.__autoRig.isWeightRigActivating()')
    assert page.locator('#animation-playback').is_hidden()
    assert bridge_calls(page, 'export') == []
    assert errors == []


def test_exclusive_animation_uses_mod_transport_and_releases_asset_playback(viewer):
    payload, weights = weighted_payload(include_ineligible=True)
    payload['animations'] = {}
    payload['state']['defaults'] = {'input00': '0', 'input01': '0'}
    for index, mesh in enumerate(payload['meshes'].values()):
        clock = f'clock-{index:02d}'
        payload['animations'][clock] = {
            'frame_start': 0, 'frame_end': 1, 'fps': 30,
            'conditions': [[{'var': f'input{index:02d}', 'value': '1'}]],
        }
        mesh['animation_id'] = clock
        mesh['animation_geometry'] = {
            'frames': 2, 'frame_start': 0, 'position_frame_bytes': 36,
            'positions': append_stream(payload, 'f', [0, 0, 0, 1, 0, 0, 0, 1, 0,
                                                       0, 0, .5, 1, 0, .5, 0, 1, .5]),
        }
    bones = [dict(name='Root', parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1]),
             dict(name='Joint01', parent=0, translation=[1, 0, 0], rotation=[0, 0, 0, 1])]
    weights['game_rigs'] = {'rig01': dict(id='rig01', version=2, bones=bones, animation_session='session01',
        animations=[dict(id='clip01', name='clip01', duration=1)])}
    weights['meshes']['mesh-00'].update(game_rig_id='rig01', game_bone_map={'0': 0, '1': 1})
    page = viewer({'model01': payload, 'model02': model_payload(), 'fixture-weights': weights},
                  preferences={'autoLoadAnimation': True})
    page.evaluate('''async () => {
      const runtime=await import('./js/mesh/animation-runtime.js');
      const {setToggleValue, refreshAll}=await import('./js/mesh/visibility.js');
      const {getLoadedWeightRigFeature}=await import('./js/weight-rig/weight-rig-feature.js');
      window.__modPlayback=runtime.getAnimationPlaybackState;
      window.__rigPlayback=()=>getLoadedWeightRigFeature()?.getRigAnimationState();
      window.__activateModClock=index=>{setToggleValue(`input0${index}`, '1'); refreshAll();};
      const values=new Float32Array([0,0,0,0,0,0,1, 1,0,0,0,0,0,1, 1,0,0,0,0,0,1, 1,0,0,0,0,0,1]);
      const url=URL.createObjectURL(new Blob([values]));
      window.pywebview.api.get_model_animation=async ()=>({status:'ok',clip:{skeleton_id:'rig01',frame_count:2,
        bone_count:2,duration:1,data:{url,length:values.byteLength}}});
    }''')
    open_model(page, 'model01')
    wait_loaded(page, 2)
    page.wait_for_function("window.__rigPlayback()?.playing && window.modViewer.activeMeshes[0].userData.animationSuspended")
    trigger = page.locator('#animation-clip')
    play = page.locator('#animation-play-pause')
    slider = page.locator('#animation-frame')
    trigger.click()
    assert page.locator('.animation-option-name').all_text_contents() == ['Rest pose', 'Exclusive animation', 'clip01']
    page.locator('.animation-option[data-kind="exclusive"]').click()
    assert 'Exclusive animation' in trigger.text_content()
    assert page.evaluate('!window.__rigPlayback().selected && !window.modViewer.activeMeshes[0].userData.animationSuspended')
    assert play.is_hidden() and slider.is_hidden()
    page.evaluate('window.__activateModClock(0)')
    slider.wait_for()
    slider.evaluate("node=>{node.value='1';node.dispatchEvent(new Event('input'));}")
    assert page.evaluate('window.__modPlayback().paused && window.__modPlayback().frame === 1')
    assert page.evaluate('window.modViewer.activeMeshes[0].geometry.attributes.position.array[2]') == .5
    page.locator('#animation-stop').click()
    assert page.evaluate('window.__modPlayback().paused && window.__modPlayback().frame === 0')
    page.evaluate('window.__activateModClock(1)')
    page.locator('#animation-tools #animation-play-pause').wait_for()
    assert slider.is_hidden() and trigger.is_visible()
    play.click()
    assert page.evaluate('!window.__modPlayback().paused && !window.__rigPlayback().selected')
    trigger.click()
    assert page.locator('.animation-option[aria-selected="true"]').text_content() == 'Exclusive animation'
    page.locator('.animation-option[data-value="clip01"]').click()
    page.wait_for_function("window.__rigPlayback().playing && window.modViewer.activeMeshes[0].userData.animationSuspended")
    assert slider.is_visible() and slider.get_attribute('step') == '0.001'
    trigger.click()
    page.locator('.animation-option[data-kind="exclusive"]').click()
    open_model(page, 'model02')
    wait_loaded(page)
    assert trigger.is_hidden() and play.is_hidden()


def test_partial_auto_load_expands_only_enabled_sections_and_publishes_clips_on_demand(viewer):
    payload, weights = weighted_payload()
    bones = [dict(name='Root', parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1]),
             dict(name='Joint01', parent=0, translation=[1, 0, 0], rotation=[0, 0, 0, 1])]
    weights['game_rigs'] = {'rig01': dict(id='rig01', version=2, bones=bones, animation_session='session01',
        animations=[dict(id=clip, name=clip, duration=1) for clip in ['clip01', 'clip02']])}
    weights['meshes']['mesh-00'].update(game_rig_id='rig01', game_bone_map={'0': 0, '1': 1})
    page = viewer({'model01': payload, 'model02': model_payload(), 'fixture-weights': weights},
                  preferences={'autoLoadRig': True})
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    open_model(page, 'model01')
    wait_loaded(page)
    wait_activation_settled(page, rig='feature.getModelRigState().loaded')
    states = "[...document.querySelectorAll('.weight-rig-section-toggle')].map(node => node.getAttribute('aria-expanded'))"
    assert page.evaluate(states) == ['false', 'true', 'false']
    # The library stays unpublished (and the dock hidden) until Animation is expanded.
    assert page.evaluate('window.__weightFeatureModule.getLoadedWeightRigFeature().getRigAnimationState().clips.length') == 0
    assert page.locator('#animation-playback').is_hidden()
    page.locator('#weight-rig-tab').click()
    page.locator('.weight-rig-section-toggle').nth(2).click()
    page.wait_for_function("window.__weightFeatureModule.getLoadedWeightRigFeature().getRigAnimationState().clips.length === 2")
    assert page.locator('.rig-animation-select').is_enabled()
    assert page.evaluate(states) == ['false', 'true', 'true']
    # A replaced model drops the manual expansion; only the enabled Auto load option reopens its section.
    open_model(page, 'model02')
    wait_loaded(page)
    page.wait_for_function(f"({states}).join() === 'false,true,false'")
    assert errors == []


def test_asset_playback_keeps_proven_attachments_and_skips_unproven_ones(viewer):
    payload, weights = weighted_payload()
    extra = model_payload(3)
    for key in ('mesh-01', 'mesh-02'):
        mesh = extra['meshes'][key]
        for field in ('pos', 'uv', 'idx'):
            data = extra['_fixture_blob'][mesh[field]['offset']:mesh[field]['offset'] + mesh[field]['length']]
            mesh[field] = {'offset': len(payload['_fixture_blob']), 'length': len(data)}
            payload['_fixture_blob'] += data
        # Weightless Asset parts: only a returned proven attachment entry may bind them.
        payload['meshes'][key] = {**mesh, 'rig_attachment_available': True}
    payload['metadata'].update(source_kind='asset', asset=dict(rig_session='session01', path='Asset01'))
    bones = [dict(name='Root', parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1]),
             dict(name='Joint01', parent=0, translation=[1, 0, 0], rotation=[0, 0, 0, 1])]
    weights['game_rigs'] = {'rig01': dict(id='rig01', version=2, bones=bones, animation_session='session01',
        animations=[dict(id='clip01', name='clip01', duration=1)])}
    weights['meshes']['mesh-00'].update(game_rig_id='rig01', game_bone_map={'0': 0, '1': 1})
    offset = len(weights['_fixture_blob'])
    # Native weights adopted for a weightless capture: four influences per vertex.
    weights['_fixture_blob'] += struct.pack('<12I12f', *[1, 0, 0, 0] * 3, *[.75, .25, 0, 0] * 3)
    weights['meshes']['mesh-01'] = {
        'status': 'ok', 'vertex_count': 3, 'influence_count': 4, 'bone_ids': [0, 1], 'encoding': 'gimi_f32_u32_4',
        'weight_stats': {'0': {'bone_id': 0, 'affected_vertex_count': 3, 'total_weight': .75},
                         '1': {'bone_id': 1, 'affected_vertex_count': 3, 'total_weight': 2.25}},
        'source': {'key': 'part-01.txt|attachment', 'file': 'part-01.txt', 'bone_id_offset': 0},
        'data': {'indices': {'offset': offset, 'length': 48, 'type': 'u32'},
                 'weights': {'offset': offset + 48, 'length': 48, 'type': 'f32'}},
        'game_rig_id': 'rig01', 'game_bone_map': {'0': 0, '1': 1}}
    page = viewer({'model01': payload, 'fixture-weights': weights}, preferences=ALL_AUTO_LOAD)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.evaluate('''() => {
      window.pywebview.api.get_asset_skinning_preview=window.pywebview.api.get_model_skinning_preview;
      const values=new Float32Array([0,0,0,0,0,0,1, 1,0,0,0,0,0,1, 0,0,0,0,0,0,1, 1,0,0,0,0,0,1]);
      const url=URL.createObjectURL(new Blob([values]));
      window.pywebview.api.get_asset_animation=async ()=>({status:'ok',clip:{skeleton_id:'rig01',frame_count:2,
        bone_count:2,duration:1,data:{url,length:values.byteLength}}});
    }''')
    assert page.evaluate("window.modViewer.switchAsset('model01',{asset:true})")
    wait_loaded(page, 3)
    page.evaluate('''async () => {
      window.__attachmentFeature=await import('./js/weight-rig/weight-rig-feature.js');
    }''')
    page.wait_for_function('window.__attachmentFeature.getLoadedWeightRigFeature()?.getRigAnimationState().playing')
    page.evaluate('window.__attachmentRig=window.__attachmentFeature.getLoadedWeightRigFeature()')
    report = page.evaluate('''async () => {
      const {weightRigSkinningRuntime:skin}=await import('./js/weight-rig/weight-rig-core.js');
      const meshes=window.modViewer.activeMeshes;
      return {visible:meshes.map(mesh=>mesh.visible),
        loaded:meshes.map(mesh=>!!skin.getSkinningState(mesh)?.loaded),
        errors:meshes.map(mesh=>skin.getSkinningState(mesh)?.error || null),
        weightError:window.__attachmentRig.getModelWeightState().error || null};
    }''')
    # The proven attachment plays with the skinned part; the unproven one is filtered, not an error.
    assert report == {'visible': [True, True, False], 'loaded': [True, True, False],
                      'errors': [None, None, None], 'weightError': None}, report
    assert errors == []


def test_affine_clip_preserves_reference_scale_and_normal_inverse_transpose(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {sampleAnimation} = await import('./js/weight-rig/rig-animation.js');
      const {sampleMorphWeights} = await import('./js/weight-rig/animation-morphs.js');
      const {isGameRigSkeleton,buildGameRigReconciliation} = await import('./js/weight-rig/game-rig.js');
      const {applyWeightedNormalDeformationInto} = await import('./js/weight-rig/weight-deformation.js');
      const rig = {id:'rig01',version:2,bones:[{name:'Root',parent:-1,
        translation:[0,0,0],rotation:[0,0,0,1],scale:[1,2,1]}]};
      const clip = {version:2,layout:'frame-major-tqs-f32le',duration:1,
        frame_count:2,bone_count:1,morphs:{names:['Shape01'],weights:new Float32Array(1)}};
      const values = new Float32Array([0,0,0,0,0,0,1,1,2,1, 0,0,0,0,0,0,1,3,4,1, 0,1]);
      const transform = sampleAnimation(rig,clip,values,.5).get(0);
      const normalMatrix = new T.Matrix3().getNormalMatrix(transform);
      const normals = new Float32Array(3);
      applyWeightedNormalDeformationInto(normals,new Float32Array([1,1,0]),
        new Uint32Array([0]),new Float32Array([1]),1,new Map([[0,normalMatrix]]));
      const mirrored = {...rig,bones:[{...rig.bones[0],scale:[-1,2,1]}]};
      const reconciled = buildGameRigReconciliation([{sourceKey:'Blend01',boneIds:[0],
        gameRig:{...mirrored,boneMap:{0:0}}}]);
      return {accepted:isGameRigSkeleton(rig),legacyRejected:!isGameRigSkeleton({...rig,version:1}),
        mirroredFrame:reconciled.authoredRestFrames.get(0).toArray(),
        position:new T.Vector3(1,1,0).applyMatrix4(transform).toArray(),normal:Array.from(normals),
        rest:new T.Vector3(1,1,0).applyMatrix4(sampleAnimation(rig,clip,values,0).get(0)).toArray(),
        morph:Array.from(sampleMorphWeights(clip,values,.5).weights)};
    }''')
    assert result['accepted'] and result['legacyRejected']
    assert result['position'] == pytest.approx([2, 1.5, 0])
    assert result['normal'] == pytest.approx([.6, .8, 0])
    assert result['rest'] == pytest.approx([1, 1, 0])
    assert result['morph'] == pytest.approx([.5])
    assert result['mirroredFrame'] == pytest.approx([0, 0, 0, 1])


def test_additive_face_blends_over_body_and_clears(module_page):
    result = module_page.evaluate('''async () => {
      const {createRigAnimation}=await import('./js/weight-rig/rig-animation.js');
      const rig={id:'rig',bones:[-1,0,1].map(parent=>({parent,translation:[0,0,0],rotation:[0,0,0,1]})),
        animations:[{id:'body'}],facial_layers:[{id:'local'},{id:'mesh'}]};
      const q=Math.SQRT1_2, rest=[0,0,0,0,0,0,1,1,1,1];
      const body=[3,...rest.slice(1),...rest,...rest], layer=[...rest,0,2,0,0,0,q,q,1,1,1,...rest];
      let pose, morph;
      const player=createRigAnimation({getRig:()=>rig,prepare(){},suspendPhysics(){},notify(){},
        applyPose:(p,d)=>{pose=p;morph=d?.morphs;},
        loadClip:async (_,id)=>{
          const row=id==='body'?body:layer;
          const data=values=>({url:URL.createObjectURL(new Blob([values])),length:values.byteLength});
          const clip={id,version:2,layout:'frame-major-tqs-f32le',duration:1,bone_count:3,skeleton_id:'rig',frame_count:2};
          if(id!=='body')Object.assign(clip,{additive:id,keyed_bones:[1],
            morphs:{names:['Shape'],components:[],data:data(new Uint8Array(0))}});
          clip.data=data(new Float32Array([...row,...row,...(id==='body'?[]:[0,1])]));
          return {status:'ok',clip};
        }});
      await player.select('body');
      player.setPlaying(false);
      player.setFacialWeight(.5);
      const results=[];
      for(const id of ['local','mesh','']){
        await player.selectFacial(id);
        player.seek(.5);
        results.push([pose.get(0).elements[12],pose.get(1).elements[13],pose.get(2).elements[0],morph?.weights[0]||0]);
      }
      player.stop();
      return [...results,pose,player.snapshot().facialId];
    }''')
    assert result[0] == pytest.approx([3, 1, math.sqrt(.5), .25])
    assert result[1] == pytest.approx([3, 1, 1, .25])
    assert result[2:] == [[3, 0, 1, 0], None, ""]


def test_animation_interpolation_playback_and_stale_selection_lifecycle(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {sampleAnimation,createRigAnimation} = await import('./js/weight-rig/rig-animation.js');
      const rig = {id:'rig01',bones:[
        {name:'Root',parent:-1,translation:[0,0,0],rotation:[0,0,0,1]},
        {name:'Joint01',parent:0,translation:[1,0,0],rotation:[0,0,0,1]},
      ],animations:['clip01','clip02','clip03'].map(id=>({id,name:id,duration:1})),animation_session:'session01'};
      const clip = {skeleton_id:rig.id,frame_count:2,bone_count:2,duration:1};
      const values = new Float32Array([
        0,0,0,0,0,0,1, 1,0,0,0,0,0,1,
        2,0,0,0,0,1,0, 1,0,0,0,0,0,1,
      ]);
      const sample = sampleAnimation(rig,clip,values,.5);
      const point = new T.Vector3(2,0,0).applyMatrix4(sample.get(1)).toArray();
      const endpoint = new T.Vector3(2,0,0).applyMatrix4(sampleAnimation(rig,clip,values,1).get(1)).toArray();
      const url = URL.createObjectURL(new Blob([values]));
      let resolve;
      let latest = 'unset';
      let suspended = false;
      let prepared = 0;
      let filtered = false;
      let failPrepare = false;
      let scheduled = null;
      window.requestAnimationFrame = callback => {scheduled=callback;return 1;};
      window.cancelAnimationFrame = () => {scheduled=null;};
      Object.defineProperty(performance,'now',{value:()=>0});
      const runtime = createRigAnimation({getRig:()=>rig,
        loadClip:()=>new Promise(r=>{resolve=r;}),applyPose:p=>{latest=p;if(!p)filtered=false;},
        suspendPhysics:v=>{suspended=v;},prepare:()=>{
          prepared++;filtered=true;if(failPrepare)throw new Error('Fixture preparation failed');
        },notify:()=>{},waitForPose:()=>poseGate||Promise.resolve()});
      let poseGate=null;
      const response={status:'ok',clip:{...clip,data:{url,length:values.byteLength}}};
      const first = runtime.select('clip01');
      runtime.stop(); resolve(response); await first;
      const stale = !runtime.snapshot().selected && latest===null && !suspended && prepared===0;
      // The clock starts only once the first pose is on screen.
      let releasePose;poseGate=new Promise(r=>{releasePose=r;});
      const second = runtime.select('clip01');resolve(response);
      for (let tries=0;tries<200&&!(latest instanceof Map);tries++) await new Promise(r=>setTimeout(r,5));
      const awaitingPose=latest instanceof Map&&!runtime.snapshot().playing&&scheduled===null;
      poseGate=null;releasePose();await second;
      const started=awaitingPose&&runtime.snapshot().playing&&suspended&&prepared===1;
      scheduled(16.6);
      const firstFrame=runtime.snapshot().time;
      scheduled(33.4);
      const secondFrame=runtime.snapshot().time;
      runtime.setPlaying(false);runtime.seek(.5);
      const paused=runtime.snapshot();
      const posed=latest instanceof Map;
      const heldPose=latest;
      const switching=runtime.select('clip02'), resolveSecond=resolve;
      // A clip still downloading prepares itself when it arrives, so rebinding waits for it.
      runtime.rebind();
      const held=latest===heldPose&&suspended&&prepared===1&&scheduled===null&&runtime.snapshot().loading;
      const newest=runtime.select('clip03'), resolveNewest=resolve;
      resolveSecond(response);await switching;
      const superseded=latest===heldPose&&prepared===1&&runtime.snapshot().selected==='clip03';
      resolveNewest(response);await newest;
      const replaced=runtime.snapshot().playing&&runtime.snapshot().time===0&&latest!==heldPose&&prepared===2;
      // A rig installed mid-playback re-prepares the shown clip and keeps it playing.
      suspended=false;runtime.rebind();
      const rebound=prepared===3&&suspended&&latest instanceof Map&&runtime.snapshot().playing&&
        runtime.snapshot().selected==='clip03';
      const brokenSwitch=runtime.select('clip02');resolve({status:'error',error:'Fixture unavailable'});await brokenSwitch;
      const failedSwitch=latest===null&&!suspended&&!filtered&&!runtime.snapshot().loading&&!!runtime.snapshot().error;
      const retry=runtime.select('clip03');resolve(response);await retry;
      const cancelledSwitch=runtime.select('clip02');runtime.stop();resolve(response);await cancelledSwitch;
      const stopped=latest===null&&!suspended&&!runtime.snapshot().selected;
      failPrepare=true;
      const failed=runtime.select('clip01');resolve(response);await failed;
      const recovered=latest===null&&!suspended&&!filtered&&!runtime.snapshot().playing&&!!runtime.snapshot().error;
      runtime.stop();
      failPrepare=false;
      const wrong=runtime.select('clip01');
      resolve({...response,clip:{...response.clip,skeleton_id:'rig02'}});await wrong;
      const {setLocale,t}=await import('./js/i18n/index.js');setLocale('ja');
      const translatedError=runtime.snapshot().errorKey==='animation.rigMismatch'&&
        t(runtime.snapshot().errorKey)!==runtime.snapshot().error;
      runtime.stop();
      URL.revokeObjectURL(url);
      return {point,endpoint,stale,started,firstFrame,secondFrame,paused,posed,held,superseded,replaced,rebound,failedSwitch,stopped,recovered,translatedError};
    }''')
    assert result['point'] == pytest.approx([1, 2, 0], abs=1e-6)
    assert result['endpoint'] == pytest.approx([0, 0, 0], abs=1e-6)
    assert result['stale'] and result['started'] and result['posed'] and result['stopped'] and result['recovered']
    assert result['held'] and result['superseded'] and result['replaced'] and result['failedSwitch']
    assert result['rebound']
    assert result['translatedError']
    assert result['firstFrame'] == pytest.approx(.0166)
    assert result['secondFrame'] == pytest.approx(.0334)
    assert not result['paused']['playing'] and result['paused']['time'] == .5


@pytest.mark.parametrize('cached', [True, False])
def test_sequence_playback_crossfades_steps_and_caches_its_clips(module_page, cached):
    result = module_page.evaluate('''async (cached) => {
      const T = await import('three');
      const {createRigAnimation,fillRigClipSelect} = await import('./js/weight-rig/rig-animation.js');
      const sequence = {id:'seq-01',name:'Group01: StateA – StateB',cyclic:true,restart:.3,steps:[
        {clip:'clip01',start:0,leave:.5,fade:.2},{clip:'clip02',start:.1,leave:.8,fade:.2}]};
      const rig = {id:'rig01',bones:[
        {name:'Root',parent:-1,translation:[0,0,0],rotation:[0,0,0,1]},
        {name:'Joint01',parent:0,translation:[1,0,0],rotation:[0,0,0,1]},
      ],animations:['clip01','clip02'].map(id=>({id,name:id,duration:1})),animation_session:'session01',
        animation_sequences:[sequence]};
      // Each clip holds its root at a fixed x and one constant facial weight.
      const frame = x => [x,0,0,0,0,0,1, 1,0,0,0,0,0,1];
      const urls = [];
      const blob = data => { const url = URL.createObjectURL(new Blob([data])); urls.push(url); return url; };
      const data = {clip01:new Float32Array([...frame(0),...frame(0),.25,.25]),
                    clip02:new Float32Array([...frame(2),...frame(2),.75,.75])};
      const targets = blob(new Uint8Array(4));
      const respond = id => ({status:'ok',clip:{id,skeleton_id:rig.id,frame_count:2,bone_count:2,duration:1,
        data:{url:blob(data[id]),length:data[id].byteLength},
        morphs:{names:['Shape01'],components:[],data:{url:targets,length:4}}}});
      const pending = [];
      const sources = new Set();
      let latest = 'unset', latestMorphs = null, scheduled = null;
      window.requestAnimationFrame = callback => {scheduled=callback;return 1;};
      window.cancelAnimationFrame = () => {scheduled=null;};
      Object.defineProperty(performance,'now',{value:()=>0,configurable:true});
      const until = async test => { for (let i = 0; i < 400 && !test(); i++) await new Promise(r=>setTimeout(r,5)); };
      const runtime = createRigAnimation({getRig:()=>rig,
        loadClip:(token,id)=>new Promise(resolve=>pending.push({id,resolve})),
        applyPose:(pose,{morphs=null}={})=>{latest=pose;latestMorphs=morphs;if(morphs)sources.add(morphs);},
        suspendPhysics:()=>{},prepare:()=>{},notify:()=>{},
        // Without cache room, later steps load one handoff ahead.
        ...(cached ? {} : {sequenceCacheBytes:0})});
      const rootX = () => new T.Vector3().applyMatrix4(latest.get(0)).x;
      const resolveNext = async () => { await until(()=>pending.some(entry=>!entry.done));
        const item = pending.find(entry => !entry.done); item.done = true; item.resolve(respond(item.id)); return item.id; };
      const selecting = runtime.select('seq-01');
      const loaded = [await resolveNext(), await resolveNext()];
      await selecting;
      const started = runtime.snapshot();
      const startedX = rootX();
      scheduled(500);
      const fadeStart = {x:rootX(),morph:latestMorphs.weights[0],snapshot:runtime.snapshot()};
      scheduled(600);
      const midpoint = {x:rootX(),morph:latestMorphs.weights[0]};
      const loadsDuringFade = pending.length;
      scheduled(700);
      const settled = {x:rootX(),loads:pending.map(entry=>entry.id)};
      if (!cached) await resolveNext();
      await new Promise(r=>setTimeout(r,50));
      scheduled(1300);
      const wrapped = runtime.snapshot();
      const morphSources = sources.size;
      // Seeking runs along the whole sequence timeline and swaps in that step's clip.
      const drain = async () => { for (let i = 0; i < 4; i++) { await new Promise(r=>setTimeout(r,20));
        const item = pending.find(entry=>!entry.done); if (!item) return;
        item.done = true; item.resolve(respond(item.id)); } };
      const seeks = [];
      for (const position of [.95, .2]) {
        runtime.seek(position);
        await drain();
        const state = runtime.snapshot();
        seeks.push({step:state.step,time:state.time,position:state.sequenceTime,
          length:state.sequenceDuration,x:rootX()});
      }
      const reselect = runtime.select('seq-01');
      runtime.stop();
      await until(()=>pending.some(entry=>!entry.done));
      await resolveNext();
      await reselect;
      const stale = runtime.snapshot();
      const select = document.createElement('select');
      const order = fillRigClipSelect(select, rig.animations, rig.animation_sequences).map(item=>item.id);
      const group = select.querySelector('optgroup');
      urls.forEach(url=>URL.revokeObjectURL(url));
      return {loaded,started:{step:started.step,count:started.stepCount,time:started.time,playing:started.playing,
        sequences:started.sequences.length},startedX,fadeStart:{x:fadeStart.x,morph:fadeStart.morph,
        step:fadeStart.snapshot.step,time:fadeStart.snapshot.time},midpoint,loadsDuringFade,settled,seeks,
        wrapped:{step:wrapped.step,time:wrapped.time},morphSources,stale:{selected:stale.selected,latest:latest,step:stale.step,
        count:stale.stepCount},order,group:group?.label,grouped:[...(group?.children||[])].map(option=>option.value)};
    }''', cached)
    assert result['loaded'] == ['clip01', 'clip02']
    assert result['started'] == {'step': 0, 'count': 2, 'time': 0, 'playing': True, 'sequences': 1}
    assert result['startedX'] == pytest.approx(0, abs=1e-6)
    # Leaving step 0 at 0.5 s starts the incoming step at its offset with the outgoing pose.
    assert result['fadeStart']['step'] == 1 and result['fadeStart']['time'] == pytest.approx(.1)
    assert result['fadeStart']['x'] == pytest.approx(0, abs=1e-6) and result['fadeStart']['morph'] == pytest.approx(.25)
    # Halfway through the fade the pose is blended. Cached steps share one merged facial
    # source whose weights crossfade; otherwise weights switch to the incoming clip.
    assert result['midpoint']['x'] == pytest.approx(1, abs=1e-5)
    assert result['midpoint']['morph'] == pytest.approx(.5 if cached else .75)
    assert result['morphSources'] == (1 if cached else 2)
    # Cached step clips are never downloaded again; without cache room the next step
    # loads only once the fade has released the outgoing clip.
    assert result['loadsDuringFade'] == 2
    assert result['settled'] == {'x': pytest.approx(2, abs=1e-6),
                                 'loads': ['clip01', 'clip02'] + ([] if cached else ['clip01'])}
    # The cyclic sequence wraps to its restart time without waiting for a download when cached;
    # the 0.1 s this frame ran past the 0.8 s leave already plays the restarted step.
    assert result['wrapped'] == {'step': 0, 'time': pytest.approx(.4)}
    # Step spans of 0.5 s and 0.7 s make a 1.2 s timeline; uncached step clips download first.
    assert result['seeks'] == [
        {'step': 1, 'time': pytest.approx(.55), 'position': pytest.approx(.95), 'length': pytest.approx(1.2),
         'x': pytest.approx(2, abs=1e-6)},
        {'step': 0, 'time': pytest.approx(.2), 'position': pytest.approx(.2), 'length': pytest.approx(1.2),
         'x': pytest.approx(0, abs=1e-6)},
    ]
    assert result['stale'] == {'selected': None, 'latest': None, 'step': None, 'count': 0}
    assert result['order'] == ['clip01', 'clip02', 'seq-01']
    assert result['group'] == 'Sequences' and result['grouped'] == ['seq-01']


def test_root_motion_starts_at_origin_and_carries_across_sequence_steps(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {createRigAnimation} = await import('./js/weight-rig/rig-animation.js');
      const sequence = {id:'seq-01',name:'Group01: StateA – StateB',cyclic:true,restart:0,steps:[
        {clip:'clip01',start:0,leave:.5,fade:0},{clip:'clip02',start:0,leave:.5,fade:0}]};
      // Each clip places the body absolutely; its Animator-space root-motion track
      // (MotionT.xyz, MotionQ.xyzw per frame) follows the bone transforms.
      const rig = {id:'rig01',bones:['Top','Body'].map((name,index)=>(
        {name,parent:index-1,translation:[0,0,0],rotation:[0,0,0,1]})),
        animations:['clip01','clip02'].map(id=>({id,name:id,duration:1})),animation_session:'session01',
        animation_sequences:[sequence]};
      const turn = [0,0,Math.SQRT1_2,Math.SQRT1_2];
      const pose = x => [0,0,0,0,0,0,1, x,0,0,0,0,0,1];
      const motion = (x, rotation=[0,0,0,1]) => [x,0,0,...rotation];
      // Like game clips, the first one also sits away from the origin when it starts.
      const data = {clip01:new Float32Array([...pose(3),...pose(4),...motion(3),...motion(4)]),
                    clip02:new Float32Array([...pose(5),...pose(6),...motion(5,turn),...motion(6,turn)])};
      const urls = [];
      const respond = id => { const url = URL.createObjectURL(new Blob([data[id]])); urls.push(url);
        return {status:'ok',clip:{id,skeleton_id:rig.id,frame_count:2,bone_count:2,duration:1,
          root_motion:{bone:0},data:{url,length:data[id].byteLength}}}; };
      let latest = null, scheduled = null;
      window.requestAnimationFrame = callback => {scheduled=callback;return 1;};
      window.cancelAnimationFrame = () => {scheduled=null;};
      Object.defineProperty(performance,'now',{value:()=>0,configurable:true});
      const runtime = createRigAnimation({getRig:()=>rig,loadClip:async(_token,id)=>respond(id),
        applyPose:pose=>{latest=pose;},suspendPhysics:()=>{},prepare:()=>{},notify:()=>{}});
      const body = () => new T.Vector3().applyMatrix4(latest.get(1)).toArray().map(v=>Math.round(v*1e5)/1e5);
      await runtime.select('seq-01');
      const started = body();
      // This frame crosses the 0.5 s leave by 20 ms; that remainder plays the entering step.
      scheduled(520);
      const entered = {step:runtime.snapshot().step,time:runtime.snapshot().time,body:body()};
      scheduled(750);
      const travelled = body();
      scheduled(1000);
      const wrapped = {step:runtime.snapshot().step,body:body()};
      runtime.seek(.75);
      await new Promise(r=>setTimeout(r,20));
      const seeked = {step:runtime.snapshot().step,body:body()};
      await runtime.select('clip02');
      const single = [body()];
      scheduled(500);
      single.push(body());
      runtime.stop();
      urls.forEach(url=>URL.revokeObjectURL(url));
      return {started,entered,travelled,wrapped,seeked,single};
    }''')
    # The first step's root motion starts at the origin instead of its authored placement.
    assert result['started'] == [0, 0, 0]
    # The second clip starts its root motion 5 units away and turned 90 degrees; the
    # body continues from where the first step left it instead of jumping there.
    assert result['entered'] == {'step': 1, 'time': pytest.approx(.02), 'body': [.5, -.02, 0]}
    # Its forward travel follows the carried heading: the motion's turn is undone too.
    assert result['travelled'] == [.5, -.25, 0]
    # A cyclic sequence returns to the origin when it wraps to its first step.
    assert result['wrapped'] == {'step': 0, 'body': [0, 0, 0]}
    # Seeking replays the travel that the earlier resident steps carry.
    assert result['seeked'] == {'step': 1, 'body': [.5, -.25, 0]}
    # A single clip also starts at the origin facing forward, then travels from there.
    assert result['single'] == [[0, 0, 0], [0, -.5, 0]]

def test_merged_clip_morphs_keep_each_clips_deltas_and_reject_conflicts(module_page):
    result = module_page.evaluate('''async () => {
      const {bindAnimationMorphs,mergeClipMorphs,sampleMergedMorphWeights} =
        await import('./js/weight-rig/animation-morphs.js');
      // Sparse rows: vertex id, position delta xyz, normal delta xyz.
      const rows = list => { const view = new DataView(new ArrayBuffer(list.length * 28));
        list.forEach((row, index) => row.forEach((value, axis) => axis ? view.setFloat32(index*28+axis*4, value, true)
          : view.setUint32(index*28, value, true))); return view.buffer; };
      const join = (...buffers) => { const out = new Uint8Array(buffers.reduce((n, b) => n + b.byteLength, 0));
        let offset = 0; for (const b of buffers) { out.set(new Uint8Array(b), offset); offset += b.byteLength; }
        return out.buffer; };
      const shared = rows([[0,1,0,0,0,0,0]]), first = rows([[1,0,2,0,0,0,0]]), second = rows([[1,0,0,3,0,0,0]]);
      const component = targets => ({vertex_sha256:'v'.repeat(64),index_sha256:'i'.repeat(64),targets});
      const clip = (names, buffer, targets) => ({morphs:{names,components:[component(targets)],buffer,
        weights:new Float32Array(names.length)}});
      const a = clip(['Shape01','Shape02'], join(shared, first),
        [{name:'Shape01',offset:0,count:1},{name:'Shape02',offset:28,count:1}]);
      const b = clip(['Shape03','Shape01'], join(second, shared),
        [{name:'Shape03',offset:0,count:1},{name:'Shape01',offset:28,count:1}]);
      const merged = mergeClipMorphs([a, b, a]);
      const state = {gameMorphBinding:{vertex_sha256:'v'.repeat(64),index_sha256:'i'.repeat(64),vertices:[0,1]},
        indices:new Uint32Array(2),influenceCount:1};
      const bound = bindAnimationMorphs(state, merged);
      // Each clip's values land on its own names in the union, scaled by its factor.
      const frame = (weights) => ({clip:{duration:1,frame_count:1,bone_count:0,morphs:null},values:Float32Array.from(weights)});
      const left = {...frame([.2,.4]), clip:{...frame([]).clip, morphs:a.morphs}};
      const right = {...frame([.6,.8]), clip:{...frame([]).clip, morphs:b.morphs}};
      sampleMergedMorphWeights(merged, [[left.clip,left.values,0,.5],[right.clip,right.values,0,.5]]);
      const conflict = mergeClipMorphs([a, clip(['Shape01'], rows([[0,9,0,0,0,0,0]]), [{name:'Shape01',offset:0,count:1}])]);
      const truncated = mergeClipMorphs([clip(['Shape01'], new ArrayBuffer(10), [{name:'Shape01',offset:0,count:1}])]);
      return {names:merged.names,targets:merged.components[0].targets.map(t=>t.name),bytes:merged.buffer.byteLength,
        entries:[...bound.entries],ranges:[...bound.ranges],weights:[...merged.weights],conflict,truncated};
    }''')
    assert result['names'] == ['Shape01', 'Shape02', 'Shape03']
    assert result['targets'] == ['Shape01', 'Shape02', 'Shape03'] and result['bytes'] == 3 * 28
    # Vertex 0 keeps the shared delta once; vertex 1 keeps both clips' own deltas.
    assert result['ranges'] == [0, 1, 1, 3]
    assert result['entries'] == pytest.approx([0, 1, 0, 0, 0, 0, 0, 1, 0, 2, 0, 0, 0, 0, 2, 0, 0, 3, 0, 0, 0])
    assert result['weights'] == pytest.approx([.1 + .4, .2, .3])
    assert result['conflict'] is None and result['truncated'] is None


@pytest.mark.parametrize('case,expected', [
    ('partial', [0]), ('same_skeleton', [0, 1]), ('detached_skeleton', [0, 1]), ('invalid_palette', [0]),
    ('unmapped_bone', [0, 1]),
    ('different_skeleton', [0]), ('competing_libraries', None),
    ('invalid_skeleton', None), ('no_library', None),
])
def test_animation_mesh_binding_uses_only_verified_palettes(module_page, case, expected):
    result = module_page.evaluate('''async (variant) => {
      const {buildAnimationMeshBinding} = await import('./js/weight-rig/rig-animation-meshes.js');
      const {buildGameRigReconciliation} = await import('./js/weight-rig/game-rig.js');
      const bones=[{name:'Root',parent:-1,translation:[0,0,0],rotation:[0,0,0,1]}];
      const rig={id:'rig01',bones,animations:[{id:'clip01'}],boneMap:{7:0}};
      const meshes=[{},{}];
      const first={loaded:true,skinningSourceKey:'stream-01.buf',boneIds:[7],gameRig:rig};
      const second={loaded:true,skinningSourceKey:'stream-01.buf',boneIds:[7],gameRig:null};
      if(variant==='same_skeleton')second.gameRig={...rig};
      if(variant==='detached_skeleton')second.gameRig={...rig,bones:bones.map(b=>({...b}))};
      if(variant==='invalid_palette')second.gameRig={...rig,boneMap:{7:9}};
      if(variant==='unmapped_bone')second.gameRig={...rig},second.boneIds=[7,8];
      if(variant==='different_skeleton')second.gameRig={...rig,id:'rig02',animations:[]};
      if(variant==='competing_libraries')second.gameRig={...rig,id:'rig02'};
      if(variant==='invalid_skeleton')rig.bones=[{...bones[0],parent:0}];
      if(variant==='no_library')rig.animations=[];
      const states=new Map([[meshes[0],first],[meshes[1],second]]);
      let serializations=0;bones.toJSON=()=>{serializations++;return bones;};
      const binding=buildAnimationMeshBinding(meshes,states);
      return {included:binding?[...binding.meshes.keys()].map(mesh=>meshes.indexOf(mesh)):null,
        serializations,
        mapped:binding?.meshes.has(meshes[1])?[...binding.meshes.get(meshes[1])]:null,
        manualRig:variant==='partial'?buildGameRigReconciliation([first,second]):null};
    }''', case)
    assert result['included'] == expected
    # A used ID the proven palette lacks gets no transform, so its weight stays at rest.
    assert result['mapped'] == ([[7, 0]] if expected and 1 in expected else None)
    assert result['manualRig'] is None
    assert result['serializations'] == (1 if case == 'detached_skeleton' else 0)


def test_animation_mesh_preparation_is_lazy_and_frame_maps_are_reused(module_page):
    result = module_page.evaluate('''async () => {
      const {Matrix4}=await import('three');
      const {createAnimationMeshSession}=await import('./js/weight-rig/rig-animation-meshes.js');
      const meshes=[true,false].map(visible=>({visible,userData:{},geometry:{attributes:{position:{count:3}}}}));
      const states=new Map(meshes.map(mesh=>[mesh,{}]));
      const prepared=[],applied=[];
      const session=createAnimationMeshSession({states,setVisibility:()=>{},invalidateShadow:()=>{},requestRender:()=>{},
        skinningRuntime:{ensureRigMeshPrepared:(mesh)=>{prepared.push(mesh);return true;},
          applyDeformation:mesh=>{applied.push(mesh);return true;},finalizeDeformationGeometry:()=>{}}});
      const binding={meshes:new Map(meshes.map(mesh=>[mesh,new Map([[7,0]])]))};
      session.prepare(binding,{deform:true});
      const before=prepared.length;
      session.apply(new Map([[0,new Matrix4().makeTranslation(1,0,0)]]));
      const first=states.get(meshes[0]),maps=[first.poseTransforms,first.poseRotations],rotation=first.poseRotations.get(7);
      session.apply(new Map([[0,new Matrix4().makeTranslation(2,0,0)]]));
      const live={prepared:prepared.length,applied:applied.length,
        reused:first.poseTransforms===maps[0]&&first.poseRotations===maps[1]&&first.poseRotations.get(7)===rotation};
      session.apply(new Map([[0,new Matrix4()]]),{finalize:true});
      const finalized=prepared.length;
      session.stop();
      const cleared=[...states.values()].every(state=>!state.poseTransforms&&!state.poseActiveVertices.length);
      meshes[1].userData.assetFill=true;
      prepared.length=0;applied.length=0;
      session.prepare(binding,{deform:false});
      session.apply(new Map([[0,new Matrix4()]]),{finalize:true});
      const fillOnly=prepared.length===1&&prepared[0]===meshes[1]&&applied.length===1;
      session.stop();
      return {before,live,finalized,cleared,fillOnly};
    }''')
    assert result == {'before': 0, 'live': {'prepared': 1, 'applied': 2, 'reused': True}, 'finalized': 2, 'cleared': True, 'fillOnly': True}


def test_playback_hides_characters_whose_skeleton_the_clip_never_moves(module_page):
    result = module_page.evaluate('''async () => {
      const {animationCharacters,createAnimationMeshSession}=await import('./js/weight-rig/rig-animation-meshes.js');
      // 0 mesh-space > 1 trunk > two characters (2: bones 3,4 / 5: bones 6,7) and a shared FX bone 8.
      const parents=[-1,0,1,2,3,1,5,6,1];
      const bones=parents.map(parent=>({parent}));
      const meshes=['a','b','c','trunk'].map(name=>({name,visible:true,userData:{}}));
      const [a,b,c,trunk]=meshes;
      const binding={rig:{bones},meshes:new Map([
        [a,new Map([[0,3],[1,4]])],[b,new Map([[0,6]])],[c,new Map([[0,7]])],[trunk,new Map([[0,1]])]])};
      const groups=animationCharacters(binding);
      const names=owner=>[...groups.characters.get(owner)].map(mesh=>mesh.name);
      const owners=Object.fromEntries([3,4,6,7,1,8].map(bone=>[bone,groups.ownerOf(bone)]));
      // A mesh skinned across both characters, or a single character, has no characters to tell apart.
      const straddling={rig:{bones},meshes:new Map([[a,new Map([[0,3],[1,6]])],[b,new Map([[0,7]])]])};
      const single={rig:{bones},meshes:new Map([[a,new Map([[0,3]])],[b,new Map([[0,4]])]])};
      const shown=[];
      const session=createAnimationMeshSession({states:new Map(),skinningRuntime:{},
        setVisibility:set=>shown.push(set&&[...set].map(mesh=>mesh.name).sort().join('')),invalidateShadow:()=>{},requestRender:()=>{}});
      session.prepare(binding);
      const move=keyed=>{session.apply(new Map(),{keyed});return shown.at(-1);};
      const only=move([[3,4]]);               // only the first character moves
      const both=move([[3,4],[6]]);           // a crossfade between clips moving each
      const none=move([[0,1]]);               // trunk-only clip: nothing to tell apart
      const unknown=move([undefined]);        // a clip without keyed bones hides nothing
      move([[6]]);session.setHideStill(false);const off=shown.at(-1);
      session.setHideStill(true);const on=shown.at(-1);
      session.stop();
      return {count:groups.characters.size,first:names(groups.ownerOf(3)),second:names(groups.ownerOf(6)),owners,
        straddling:animationCharacters(straddling),single:animationCharacters(single),only,both,none,unknown,off,on,
        stopped:shown.at(-1)};
    }''')
    assert result['count'] == 2 and result['first'] == ['a'] and result['second'] == ['b', 'c']
    # Bones under a character belong to it; trunk bones and the unskinned FX bone belong to none.
    assert result['owners'] == {'3': 2, '4': 2, '6': 5, '7': 5, '1': None, '8': 8}
    assert result['straddling'] is None and result['single'] is None
    # Meshes skinned only to the trunk stay visible whatever moves.
    assert result['only'] == 'atrunk' and result['both'] == 'abctrunk' and result['none'] == 'abctrunk'
    assert result['unknown'] == 'abctrunk' and result['off'] == 'abctrunk' and result['on'] == 'bctrunk'
    assert result['stopped'] is None


@pytest.mark.parametrize('kind', ['asset', 'mod'])
@pytest.mark.parametrize('partial', [False, True])
def test_animation_panel_and_weight_rig_model_lifecycle(viewer, tmp_path, kind, partial):
    import hashlib
    import json
    import numpy as np
    from app.assets.animations import AnimationSessions
    from app.assets.game_extract.unity_morphs import export_glb
    from tests.support.animations import compute_mod, load_mod

    payload, weights = weighted_payload()
    if partial:
        _, weights = weighted_payload(include_third_member=True)
        payload = model_payload(4)
        for key in weights['meshes']:
            payload['meshes'][key]['skinning_available'] = True
        # The first two meshes share a Blend source, but only the first has a proven palette.
        weights['meshes']['mesh-02']['source'].update(key='stream-02.buf|offset=0', file='stream-02.buf')
    bones = [dict(name='Root', parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1]),
             dict(name='Joint01', parent=0, translation=[1, 0, 0], rotation=[0, 0, 0, 1])]
    weights['game_rigs'] = {'rig01': dict(id='rig01', version=2, bones=bones, animation_session='session01',
        animations=[dict(id='clip01', name='Clip 01', duration=1)])}
    weights['meshes']['mesh-00'].update(game_rig_id='rig01', game_bone_map={'0': 0, '1': 1})
    weights['meshes']['mesh-00']['game_morph_binding'] = dict(vertex_sha256='a' * 64, index_sha256='b' * 64,
                                                               vertices=[2, 0, 1])
    if partial:
        weights['game_rigs']['rig02'] = dict(id='rig02', bones=bones, animations=[])
        weights['meshes']['mesh-02'].update(game_rig_id='rig02', game_bone_map={'4': 0, '5': 1})
    if kind == 'asset':
        payload['metadata'].update(source_kind='asset', asset=dict(rig_session='asset-session', path='Asset01'))
    data = struct.pack('<28f', *([0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 0, 0, 1]
                              + [2, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 0, 0, 1]))
    data = b''.join(struct.pack('<10f', *row, 1, 1, 1) for row in struct.iter_unpack('<7f', data))
    data += struct.pack('<2f', 0, 1)
    library = tmp_path / 'Asset01/Animation'
    library.mkdir(parents=True)
    facial = dict(components=[dict(part=dict(positions=np.array([[0,0,0],[1,0,0],[0,1,0]]),
        normals=None, uv=None, indices=np.array([[0,1,2]]), source_vertices=[0,1,2], source_vertex_count=3,
        vertex_sha256='a' * 64, index_sha256='b' * 64), targets={'Shape01': {2: [0,0,2,0,0,0]}})])
    morph = export_glb(facial, dict(names=['Shape01'], weights=np.array([[0],[1]])), 2, 1, library)
    metadata = dict(format='mod-viewer-animation', version=2, layout='frame-major-tqs-f32le', coordinate_space='asset',
        skeleton_id='rig01', frame_count=2, bone_count=2, duration=1, data_file='clip01.bin',
        sha256=hashlib.sha256(data).hexdigest(), morphs=morph)
    (library / 'clip01.bin').write_bytes(data)
    (library / 'clip01.json').write_text(json.dumps(metadata))
    (library / 'manifest.json').write_text(json.dumps(dict(format='mod-viewer-animations', version=1,
        skeleton_id='rig01', clips=[dict(id='clip01', name='Clip 01', file='clip01.json', duration=1)])))
    sessions = AnimationSessions()
    token = sessions.catalog(str(tmp_path), 'Asset01', dict(id='rig01', bones=bones), lambda: True)['animation_session']
    ini = compute_mod(tmp_path / 'mod')
    parsed, built = load_mod(ini, ini.parent)
    replacement = model_payload()
    replacement['meshes'] = built.meshes
    replacement['_fixture_blob'] = bytes(built.geometry.data)
    replacement['state']['defaults'] = parsed.defaults
    fill_payload = model_payload()
    fill_mesh = fill_payload['meshes'].pop('mesh-00')
    fill_mesh.update(asset_fill=True, skinning_available=False, animation_skinning_available=True)
    fill_payload['meshes'] = {'asset-fill::part01': fill_mesh}
    fill_payload['metadata'].update(source_kind='asset-fill', asset=dict(rig_session='fill-token'))
    page = viewer({'model01': payload, 'model02': replacement, 'fixture-weights': weights, 'fixture-fill': fill_payload})
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    def load_clip(_source):
        return sessions.load(token, 'clip01')
    page.expose_binding('__animationClip', load_clip)
    page.evaluate('''() => {
      window.pywebview.api.get_asset_skinning_preview = async token => {
        const preview=await window.__fixtureLoad('fixture-weights');
        if(token==='fill-token') {
          preview.meshes={'asset-fill::part01':preview.meshes['mesh-00']};
          for(const rig of Object.values(preview.game_rigs))rig.animation_source='asset';
        }
        return preview;
      };
      const clip = () => window.__failAnimationClip ? {status:'error',error:'Fixture unavailable'} : window.__animationClip();
      window.pywebview.api.get_asset_animation = clip;
      window.pywebview.api.get_model_animation = clip;
    }''')
    open_model(page, 'model01')
    wait_loaded(page, 4 if partial else 1)
    assert bridge_calls(page, 'weights') == []
    page.evaluate('''() => {
      window.__rigAutoStages=[];
      window.addEventListener('mod-viewer-model-rig-changed',event=>{
        if(event.detail.loading)window.__rigAutoStages.push({
          clips:document.querySelectorAll('.rig-animation-select option').length,
          blocked:document.querySelector('.rig-animation-select').disabled,
        });
      });
    }''')
    restore_during_weights = kind == 'mod' and not partial
    if restore_during_weights:
        page.evaluate("window.__bridge.blocked.weights=true")
    page.locator('#weight-rig-tab').click()
    # Sections load independently: clips first, then the Rig the clips must not wait for.
    expand_weight_rig_sections(page, order=(2,))
    if restore_during_weights:
        page.wait_for_function("window.__bridge.calls.some(call=>call.name==='weights')")
        page.evaluate('''async () => {
          const {loadMissingAssetParts}=await import('./js/app/asset-fill.js');
          await loadMissingAssetParts();
          window.__bridge.release('weights');
        }''')
    page.wait_for_function("document.querySelectorAll('.rig-animation-select option').length === 2")
    page.wait_for_function("!document.querySelector('.rig-animation-select').disabled")
    expand_weight_rig_sections(page)
    wait_activation_settled(page, rig='feature.getModelRigState().loaded')
    assert page.locator('.rig-load').count() == 0
    # Clips need only the shared weights, so they stay selectable while the Rig builds.
    assert page.evaluate('window.__rigAutoStages') == [{'clips': 2, 'blocked': False}]
    assert page.evaluate('''async () => {
      const {weightRigApi:f,weightRigSkinningRuntime:skin} = await import('./js/weight-rig/weight-rig-core.js');
      window.__animationApi = f;
      window.__animationBaseline = [...window.modViewer.activeMeshes[0].geometry.attributes.position.array];
      window.__autoRigRevision=f.getModelRigState().structureRevision;
      window.__autoRigGraphs=window.modViewer.activeMeshes.map(mesh=>skin.getSkinningState(mesh)?.influenceGraph);
      return f.getModelRigState().loaded && !f.getModelRigState().loading;
    }''')
    assert page.locator('.rig-save-preset').is_disabled() == (kind == 'asset')
    if restore_during_weights:
        restored_playback = page.evaluate('''async () => {
          const {removeMissingAssetParts}=await import('./js/app/asset-fill.js');
          const {weightRigSkinningRuntime:skin}=await import('./js/weight-rig/weight-rig-core.js');
          const f=window.__animationApi, fill=window.modViewer.activeMeshes.find(mesh=>mesh.userData.assetFill);
          await f.selectRigAnimation('clip01');f.setRigAnimationPlaying(false);f.seekRigAnimation(.5);
          const report={loaded:skin.getSkinningState(fill)?.loaded,visible:fill.visible};
          f.stopRigAnimation();await removeMissingAssetParts();return report;
        }''')
        assert restored_playback == {'loaded': True, 'visible': True}
    if partial:
        page.evaluate('''async () => {
          const {setManualMeshVisibility} = await import('./js/mesh/mesh-state.js');
          const {separateSelectedTriangles} = await import('./js/mesh/loose-parts.js');
          setManualMeshVisibility(window.modViewer.activeMeshes[3],false);
          const source=window.modViewer.activeMeshes[2];
          source.geometry.setIndex([0,1,2,0,1,2]);
          separateSelectedTriangles(source,[0]);
          window.__unsupportedBaselines=window.modViewer.activeMeshes.slice(1)
            .map(mesh=>[...mesh.geometry.attributes.position.array]);
        }''')
    page.locator('.rig-animation-select').select_option('clip01')
    page.wait_for_function('window.__animationApi.getRigAnimationState().playing')
    page.wait_for_function('''async () => {
      const {weightRigSkinningRuntime:skin}=await import('./js/weight-rig/weight-rig-core.js');
      return !!skin.getSkinningState(window.modViewer.activeMeshes[0])?.animationGpu;
    }''')
    assert page.evaluate('''async () => {
      const mesh=window.modViewer.activeMeshes[0],raw=mesh.geometry.attributes.position.array;
      const snapshot=raw.slice();
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      return raw.every((value,index)=>Object.is(value,snapshot[index]));
    }''')
    if partial:
        assert page.evaluate('window.modViewer.activeMeshes.map(mesh=>mesh.visible)') == [True, False, False, False]
        assert page.evaluate('window.modViewer.activeMeshes[2].userData.looseParts.every(part=>!part.visible)')
        assert page.evaluate('''async () => {
          const {setManualMeshVisibility,setMeshIsolation} = await import('./js/mesh/mesh-state.js');
          const meshes=window.modViewer.activeMeshes;
          setManualMeshVisibility(meshes[1],true);
          setManualMeshVisibility(meshes[1],false);
          setMeshIsolation([meshes[0],meshes[2]]);
          return meshes.map(mesh=>mesh.visible);
        }''') == [True, False, False, False]
    hidden_report = page.evaluate('''async () => {
      const f=window.__animationApi, mesh=window.modViewer.activeMeshes[0];
      mesh.visible=false;
      const before=[...mesh.geometry.attributes.position.array], start=f.getRigAnimationState().time;
      await new Promise((resolve)=>setTimeout(resolve,250));
      return {advanced:f.getRigAnimationState().time!==start,
        frozen:[...mesh.geometry.attributes.position.array].every((v,i)=>Object.is(v,before[i]))};
    }''')
    assert hidden_report == {'advanced': True, 'frozen': True}, hidden_report
    page.locator('.rig-animation-play').click()
    page.locator('.rig-animation-time').evaluate("node => {node.value='0.5';node.dispatchEvent(new Event('input'));}")
    seek_report = page.evaluate('''() => {
      const f=window.__animationApi;
      const mesh=window.modViewer.activeMeshes[0];
      const values=mesh.geometry.attributes.position.array;
      mesh.visible=true;
      return {playing:f.getRigAnimationState().playing,time:f.getRigAnimationState().time,
        values:[...values],baseline:window.__animationBaseline,
        minimum:window.modViewer.activeMeshes[0].geometry.boundingBox.min.x};
    }''')
    assert not seek_report['playing'] and seek_report['time'] == .5, seek_report
    if partial:
        assert page.evaluate('window.modViewer.activeMeshes.map(mesh=>mesh.visible)') == [True, False, False, False]
        assert page.evaluate('''window.modViewer.activeMeshes.slice(1).every((mesh,index)=>
          [...mesh.geometry.attributes.position.array].every((v,i)=>Object.is(v,window.__unsupportedBaselines[index][i])))''')
    assert seek_report['minimum'] == pytest.approx(1), seek_report
    assert seek_report['values'] == pytest.approx([v + (1 if i % 3 == 0 else 0) + (1 if i == 2 else 0)
        for i,v in enumerate(seek_report['baseline'])], abs=1e-5), seek_report
    if kind == 'mod' and not partial:
        assert page.evaluate('''async () => {
          const f=window.__animationApi, mesh=window.modViewer.activeMeshes[0];
          const before=[...mesh.geometry.attributes.position.array];
          const original=window.pywebview.api.get_model_animation;
          let release;
          window.pywebview.api.get_model_animation=(...args)=>new Promise(resolve=>{release=()=>resolve(original(...args));});
          const switching=f.selectRigAnimation('clip01');
          await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
          const held=f.getRigAnimationState().loading&&!f.getRigAnimationState().playing&&
            before.every((value,index)=>Object.is(value,mesh.geometry.attributes.position.array[index]));
          release();await switching;f.setRigAnimationPlaying(false);f.seekRigAnimation(.5);
          window.pywebview.api.get_model_animation=original;
          return held;
        }''')
    assert page.evaluate('''async () => {
      const {weightRigSkinningRuntime:skin}=await import('./js/weight-rig/weight-rig-core.js');
      const rig=window.__animationApi.getModelRigState();
      return rig.loaded && rig.structureRevision===window.__autoRigRevision &&
        window.modViewer.activeMeshes.every((mesh,index)=>
          skin.getSkinningState(mesh)?.influenceGraph===window.__autoRigGraphs[index]);
    }''')
    page.locator('.rig-animation-stop').click()
    assert page.evaluate('''() => window.modViewer.activeMeshes[0].geometry.attributes.position.array
      .every((v,i)=>Object.is(v,window.__animationBaseline[i]))''')
    if partial:
        assert page.evaluate('window.modViewer.activeMeshes.map(mesh=>mesh.visible)') == [True, False, True, False]
        assert page.evaluate('window.modViewer.activeMeshes[2].userData.looseParts.every(part=>part.visible)')
        assert page.evaluate('''async () => {
          const {clearMeshIsolation,isMeshIsolationActive} = await import('./js/mesh/mesh-state.js');
          const active=isMeshIsolationActive();clearMeshIsolation();return active;
        }''')
        page.evaluate('window.__failAnimationClip=true')
        page.locator('.rig-animation-select').select_option('clip01')
        page.wait_for_function('window.__animationApi.getRigAnimationState().error')
        assert page.evaluate('window.modViewer.activeMeshes.map(mesh=>mesh.visible)') == [True, False, True, False]
        page.evaluate('window.__failAnimationClip=false')
        page.locator('.rig-animation-stop').click()
    assert page.evaluate('window.__animationApi.getModelRigState().loaded')
    assert page.locator('.rig-save-preset').is_disabled() == (kind == 'asset')
    if not partial:
        assert page.locator('.rig-bone-select option').all_text_contents()[1:] == ['Root', 'Joint01']
    if kind == 'mod' and not partial:
        fill_report = page.evaluate('''async () => {
          const {loadMissingAssetParts,removeMissingAssetParts}=await import('./js/app/asset-fill.js');
          const {weightRigSkinningRuntime:skin}=await import('./js/weight-rig/weight-rig-core.js');
          const f=window.__animationApi, revision=f.getModelRigState().structureRevision;
          const sourceCount=f.getModelWeightState().sources.length;
          // Base weights stay installed across a fill; only the fill rig offers clips.
          const baseRig=skin.getSkinningState(window.modViewer.activeMeshes[0]).gameRig;
          const baseClips=baseRig.animations;
          baseRig.animations=[];
          let assetClipLoads=0;
          const assetClip=window.pywebview.api.get_asset_animation;
          window.pywebview.api.get_asset_animation=(...args)=>{assetClipLoads++;return assetClip(...args);};
          await loadMissingAssetParts();
          const fill=window.modViewer.activeMeshes.find(mesh=>mesh.userData.assetFill);
          const baseline=[...fill.geometry.attributes.position.array];
          await f.selectRigAnimation('clip01');f.setRigAnimationPlaying(false);f.seekRigAnimation(.5);
          const moved=[...fill.geometry.attributes.position.array];
          const during={bound:!!skin.getSkinningState(fill)?.gameRig,visible:fill.visible,
            readOnly:!fill.userData.skinningAvailable,
            stableRig:f.getModelRigState().structureRevision===revision,
            stableSources:f.getModelWeightState().sources.length===sourceCount};
          f.stopRigAnimation();
          const restored=baseline.every((value,index)=>Object.is(value,fill.geometry.attributes.position.array[index]));
          await removeMissingAssetParts();
          baseRig.animations=baseClips;
          return {baseline,moved,restored,...during,assetClipLoads,removed:!window.modViewer.activeMeshes.includes(fill)};
        }''')
        assert all(fill_report[key] for key in ['bound', 'visible', 'readOnly', 'stableRig', 'stableSources', 'restored', 'removed']), fill_report
        assert fill_report['assetClipLoads'] == 1
        assert fill_report['moved'] == pytest.approx([v + (1 if i % 3 == 0 else 0) + (1 if i == 2 else 0)
            for i, v in enumerate(fill_report['baseline'])])
    page.evaluate('''() => {
      const f=window.__animationApi,source=f.getModelWeightState().sources[0];
      f.setBoneSelected(source.key,1,true);
    }''')
    page.locator('.rig-animation-select').select_option('clip01')
    page.wait_for_function('window.__animationApi.getRigAnimationState().playing')
    page.evaluate('window.__animationApi.setRigJointRotation(1,[0,0,0,1])')
    assert page.evaluate('!window.__animationApi.getRigAnimationState().selected')
    if partial:
        assert page.evaluate('window.modViewer.activeMeshes.map(mesh=>mesh.visible)') == [True, False, True, False]
    page.locator('.rig-animation-select').select_option('clip01')
    page.wait_for_function('window.__animationApi.getRigAnimationState().playing')
    open_model(page, 'model02')
    wait_loaded(page)
    page.wait_for_function('window.modViewer.activeMeshes[0].userData.animationState?.gpu != null')
    assert page.evaluate('''async () => {
      const raw=window.modViewer.activeMeshes[0].geometry.attributes.position.array,snapshot=raw.slice();
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      return raw.every((value,index)=>Object.is(value,snapshot[index]));
    }''')
    assert page.locator('#renderer-error').is_hidden()
    assert errors == []
    assert page.evaluate('''() => {
      const state = window.__animationApi.getRigAnimationState();
      return !state.playing && !state.loading && !state.selected && state.clips.length===0 &&
        window.modViewer.activeMeshes.every(mesh=>mesh.visible);
    }''')
    page.evaluate('''() => {
      const wait=()=>new Promise(resolve=>{window.__pendingWeightsResolve=resolve;});
      window.pywebview.api.get_asset_skinning_preview=wait;
      window.pywebview.api.get_model_skinning_preview=wait;
    }''')
    open_model(page, 'model01')
    wait_loaded(page, 4 if partial else 1)
    page.evaluate('''() => {window.__pendingLibrary=window.__animationApi.loadRigAnimationLibrary();}''')
    page.wait_for_function('!!window.__pendingWeightsResolve')
    open_model(page, 'model02')
    wait_loaded(page)
    assert page.evaluate('''async () => {
      window.__pendingWeightsResolve({status:'ok',meshes:{}});
      const result=await window.__pendingLibrary;
      const rig=window.__animationApi.getModelRigState();
      return result.stale && !rig.loading && !rig.loaded && !window.__animationApi.getRigAnimationState().clips.length;
    }''')
    sessions.clear()


def test_morph_compaction_interpolation_cpu_skinning_and_release(module_page):
    result = module_page.evaluate('''async () => {
      const T=await import('three');
      const {bindAnimationMorphs,sampleMorphWeights}=await import('./js/weight-rig/animation-morphs.js');
      const {createSkinningRuntime}=await import('./js/weight-rig/skinning-runtime.js');
      const {createWeightRuntimeState}=await import('./js/weight-rig/weight-runtime.js');
      const runtime=createWeightRuntimeState(),skin=createSkinningRuntime({...runtime,requestRender:()=>{}});
      const geometry=new T.BufferGeometry();
      geometry.setAttribute('position',new T.Float32BufferAttribute([1,0,0,0,1,0,1,1,0],3));
      geometry.setAttribute('normal',new T.Float32BufferAttribute([0,0,1,0,0,1,0,0,1],3));
      const mesh=new T.Mesh(geometry,new T.MeshBasicMaterial()),state=runtime.stateFor(mesh);
      const baseline=geometry.attributes.position.array.slice();
      Object.assign(state,{loaded:true,baselinePositions:baseline,baselineNormals:geometry.attributes.normal.array.slice(),
        indices:new Uint32Array([7,7,7]),weights:new Float32Array([1,1,1]),influenceCount:1,
        gameMorphBinding:{vertex_sha256:'vb01',index_sha256:'ib01',vertices:[2,0,2]}});
      const buffer=new ArrayBuffer(28),view=new DataView(buffer);
      view.setUint32(0,2,true);view.setFloat32(4,2,true);view.setFloat32(20,1,true);
      const morphs={names:['Shape01'],weights:new Float32Array(1),buffer,
        components:[{vertex_sha256:'vb01',index_sha256:'ib01',vertex_count:3,
          targets:[{name:'Shape01',offset:0,count:1}]}]};
      const wrong=bindAnimationMorphs({...state,gameMorphBinding:{...state.gameMorphBinding,vertex_sha256:'other'}},morphs);
      const mod=bindAnimationMorphs({...state,gameMorphBinding:null},morphs);
      state.animationMorph=bindAnimationMorphs(state,morphs);
      const clip={frame_count:2,bone_count:1,duration:1,morphs},values=new Float32Array(16);
      values[15]=1;sampleMorphWeights(clip,values,.5);
      const rotation=new T.Quaternion().setFromAxisAngle(new T.Vector3(0,0,1),Math.PI/2);
      state.poseTransforms=new Map([[7,new T.Matrix4().makeRotationFromQuaternion(rotation)]]);
      state.poseRotations=new Map([[7,rotation]]);state.poseActiveVertices=new Uint32Array([0,1,2]);
      skin.applyDeformation(mesh,state,{invalidateShadow:false});
      const positions=[...geometry.attributes.position.array],normals=[...geometry.attributes.normal.array];
      state.animationMorph=null;state.poseTransforms=null;state.poseRotations=null;state.poseActiveVertices=new Uint32Array();
      skin.applyDeformation(mesh,state,{invalidateShadow:false});skin.finalizeDeformationGeometry(mesh,state);
      const restored=[...geometry.attributes.position.array];skin.disposeMesh(mesh);geometry.dispose();mesh.material.dispose();
      const weight=morphs.weights[0];
      // Backend-named blink channels are lifted by the blink weight but never lowered.
      morphs.blink=[0,9,-1];
      const low=sampleMorphWeights(clip,values,.5,.25).weights[0],high=sampleMorphWeights(clip,values,.5,.8).weights[0];
      return {positions,normals,restored,weight,low,high,wrong:wrong===null,mod:mod===null};
    }''')
    assert result['positions'] == pytest.approx([0,2,0,-1,0,0,-1,2,0], abs=1e-6)
    assert result['normals'] == pytest.approx([-.5 / 1.25 ** .5,0,1 / 1.25 ** .5,0,0,1,
                                             -.5 / 1.25 ** .5,0,1 / 1.25 ** .5], abs=1e-6)
    assert result['restored'] == [1,0,0,0,1,0,1,1,0]
    assert result['weight'] == .5 and result['wrong'] and result['mod']
    assert result['low'] == .5 and result['high'] == pytest.approx(.8)


def test_gpu_animation_bounds_enclose_posed_vertices_until_finalize(module_page):
    result = module_page.evaluate('''async () => {
      const T=await import('three');
      const {createSkinningRuntime}=await import('./js/weight-rig/skinning-runtime.js');
      const {createWeightRuntimeState}=await import('./js/weight-rig/weight-runtime.js');
      const runtime=createWeightRuntimeState(),skin=createSkinningRuntime({...runtime,requestRender:()=>{}});
      const geometry=new T.BufferGeometry();
      geometry.setAttribute('position',new T.Float32BufferAttribute([0,0,0,1,0,0,0,1,0],3));
      geometry.setAttribute('normal',new T.Float32BufferAttribute([0,0,1,0,0,1,0,0,1],3));
      geometry.computeBoundingBox();geometry.computeBoundingSphere();
      const mesh=new T.Mesh(geometry,new T.MeshBasicMaterial()),state=runtime.stateFor(mesh);
      Object.assign(state,{loaded:true,baselinePositions:geometry.attributes.position.array.slice(),
        baselineNormals:geometry.attributes.normal.array.slice(),influenceCount:2,
        indices:new Uint32Array([1,0,1,0,1,2]),weights:new Float32Array([1,0,1,0,.5,.5])});
      const forward=new T.Matrix4().makeTranslation(0,0,5);
      state.poseTransforms=new Map([[1,forward]]);state.poseRotations=new Map([[1,new T.Quaternion()]]);
      state.poseActiveVertices=new Uint32Array([0,1,2]);
      skin.applyDeformation(mesh,state,{invalidateShadow:false,gpu:true});
      const positions=[...geometry.attributes.position.array];
      const posed=geometry.boundingBox.clone(),culled=mesh.frustumCulled;
      const sphere=geometry.boundingSphere.clone();
      skin.finalizeDeformationGeometry(mesh,state);
      const exact=geometry.boundingBox.clone(),restored=mesh.frustumCulled;
      const contains=positions.every((value,index)=>{
        const axis=index%3;return value>=posed.min.getComponent(axis)&&value<=posed.max.getComponent(axis);});
      const points=[0,1,2].map(i=>new T.Vector3().fromArray(positions,i*3));
      skin.disposeMesh(mesh);geometry.dispose();mesh.material.dispose();
      return {positions,contains,posedMax:posed.max.toArray(),posedMin:posed.min.toArray(),culled,restored,
        sphereHolds:points.every(point=>sphere.containsPoint(point)),exact:[...exact.min.toArray(),...exact.max.toArray()]};
    }''')
    assert result['positions'] == pytest.approx([0, 0, 5, 1, 0, 5, 0, 1, 2.5], abs=1e-6)
    assert result['contains'] and result['sphereHolds']
    assert result['posedMax'][2] >= 5 and result['posedMax'][0] < 1.5
    assert result['culled'] is False and result['restored'] is True
    assert result['exact'] == pytest.approx([0, 0, 2.5, 1, 1, 5], abs=1e-6)


def test_idle_blink_schedule_and_clips_without_facial_curves(module_page):
    result = module_page.evaluate('''async () => {
      const {idleBlinkWeight}=await import('./js/weight-rig/idle-blink.js');
      const {createRigAnimation}=await import('./js/weight-rig/rig-animation.js');
      const samples=Array.from({length:3000},(_,i)=>idleBlinkWeight(i/100));
      const blinks=samples.filter((value,i)=>value>0.99&&samples[i-1]<=0.99).length;
      const repeat=samples.every((value,i)=>value===idleBlinkWeight(i/100));
      const rig={id:'rig01',bones:[
        {name:'Root',parent:-1,translation:[0,0,0],rotation:[0,0,0,1]},
        {name:'Joint01',parent:0,translation:[1,0,0],rotation:[0,0,0,1]}],
        animations:['plain','facial','broken','scaled','unscaled'].map(id=>({id,name:id,duration:1})),animation_session:'session01'};
      const values=new Float32Array(28);
      const bones=URL.createObjectURL(new Blob([values]));
      const shapes=URL.createObjectURL(new Blob([new Uint8Array(28)]));
      const facial=URL.createObjectURL(new Blob([new Float32Array(30)]));
      const idle={names:['E_Close'],components:[{vertex_sha256:'b'.repeat(64),index_sha256:'c'.repeat(64),
        vertex_count:3,targets:[{name:'E_Close',offset:0,count:1}]}],data:{url:shapes,length:28}};
      const base={skeleton_id:rig.id,frame_count:2,bone_count:2,duration:1,data:{url:bones,length:values.byteLength}};
      const clips={
        plain:{...base,idle_morphs:idle},
        facial:{...base,data:{url:facial,length:120},morphs:{names:['Smile'],components:idle.components,data:{url:shapes,length:28}},idle_morphs:idle},
        broken:{...base,idle_morphs:{...idle,data:{url:shapes,length:27}}},
        // A crossfade from a captured default pose: the closed shape rises as the default falls.
        scaled:{...base,idle_morphs:{...idle,names:['E_Close','E_Default'],scales:[1,-1]}},
        unscaled:{...base,idle_morphs:{...idle,names:['E_Close','E_Default'],scales:[1]}},
      };
      let scheduled=null,applied=null;
      window.requestAnimationFrame=callback=>{scheduled=callback;return 1;};
      window.cancelAnimationFrame=()=>{scheduled=null;};
      Object.defineProperty(performance,'now',{value:()=>0,configurable:true});
      const runtime=createRigAnimation({getRig:()=>rig,loadClip:async (_,id)=>({status:'ok',clip:{id,...clips[id]}}),
        applyPose:(transforms,{morphs}={})=>{applied={transforms,morphs};},suspendPhysics:()=>{},prepare:()=>{},notify:()=>{}});
      const play=async id=>{await runtime.select(id);return applied.morphs;};
      const first=await play('plain');
      const seeded=first&&first.weights[0]===0&&first.names[0]==='E_Close'&&first.buffer.byteLength===28;
      let peak=0,frames=0,stable=true;
      for(let now=16.7;now<=6000;now+=16.7){
        scheduled(now);
        stable=stable&&applied.morphs===first;peak=Math.max(peak,applied.morphs.weights[0]);
        if(applied.morphs.weights[0]>0)frames++;
      }
      runtime.setPlaying(false);
      const pausedOpen=applied.morphs.weights[0]===0;
      const own=await play('facial');
      const brokenMorphs=await play('broken');
      const scaled=await play('scaled');
      let crossfade=true,closed=0;
      for(let now=16.7;now<=6000;now+=16.7){
        scheduled(now);
        const [close,open]=applied.morphs.weights;
        crossfade=crossfade&&Math.abs(close+open)<1e-6;closed=Math.max(closed,close);
      }
      const unscaled=await play('unscaled');
      runtime.stop();
      [bones,shapes,facial].forEach(url=>URL.revokeObjectURL(url));
      return {blinks,repeat,low:Math.min(...samples),high:Math.max(...samples),seeded,peak,frames,stable,pausedOpen,
        ownNames:own.names,ownIdle:own===first,brokenMorphs,scaledNames:scaled.names,crossfade,closed,unscaled};
    }''')
    assert result['repeat'] and result['low'] == 0 and result['high'] == pytest.approx(1)
    assert 8 <= result['blinks'] <= 10
    assert result['seeded'] and result['stable'] and result['pausedOpen']
    assert result['peak'] == pytest.approx(1) and 5 <= result['frames'] <= 40
    assert result['ownNames'] == ['Smile'] and not result['ownIdle']
    assert result['brokenMorphs'] is None
    assert result['scaledNames'] == ['E_Close', 'E_Default'] and result['crossfade']
    assert result['closed'] == pytest.approx(1)
    # Mismatched scales drop the blink rather than playing a partial one.
    assert result['unscaled'] is None


def test_secondary_motion_simulates_only_listed_secondary_bones(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {sampleLocalPose} = await import('./js/weight-rig/rig-animation.js');
      const {createSecondaryMotion,secondaryBoneMask} = await import('./js/weight-rig/secondary-motion.js');
      const bone = (name,parent,translation=[0,0,0]) => ({name,parent,translation,rotation:[0,0,0,1],scale:[1,1,1]});
      const rig = {id:'rig01',bones:[
        bone('Root',-1),bone('Rig/Chain_A_01',0),bone('Rig/Chain_A_02',1,[-.1,0,0]),
        bone('Rig/Strand_B_01',0),bone('Rig/Spine',0),
        bone('Rig/Helper_01',0),bone('Rig/Chain_C_01',0),
      ]};
      const count = rig.bones.length;
      // The root slides along +Y while the unlisted Strand bone turns. The clip
      // lists Chain_A and Chain_C (and an out-of-range index) as secondary bones;
      // the unlisted Strand, Spine and Helper keep their authored pose.
      const frame = (y,angle) => rig.bones.flatMap((item,index) => [
        item.translation[0], index === 0 ? y : item.translation[1], item.translation[2],
        0, 0, index === 3 ? Math.sin(angle / 2) : 0, index === 3 ? Math.cos(angle / 2) : 1,
        1, 1, 1,
      ]);
      const clip = {skeleton_id:'rig01',layout:'frame-major-tqs-f32le',version:2,duration:1,frame_count:2,bone_count:count,
        secondary_bones:[1,2,6,6,99]};
      const values = new Float32Array([...frame(0,0), ...frame(4,1)]);
      const mask = secondaryBoneMask(rig, clip);
      const bare = {...clip};
      delete bare.secondary_bones;
      const unlisted = secondaryBoneMask(rig, bare);
      const motion = createSecondaryMotion();
      const locals = new Float64Array(count * 10);
      const pose = (time, elapsed) => motion.apply(rig, sampleLocalPose(rig, clip, values, time, locals), mask, elapsed);
      const rotation = (index) => Array.from(locals.slice(index * 10 + 3, index * 10 + 7));
      const identity = new T.Quaternion();
      pose(0, 0);
      const rest = {skirt:rotation(1), tip:rotation(2)};
      let peak = 0;
      for (let step = 1; step <= 30; step++) {
        pose(step / 60, 1 / 60);
        for (const index of [1, 2]) peak = Math.max(peak, new T.Quaternion(...rotation(index)).angleTo(identity));
      }
      const moved = {hair:rotation(3), spine:rotation(4)};
      sampleLocalPose(rig, clip, values, 30 / 60, locals);
      const authoredHair = Array.from(locals.slice(33, 37));
      motion.reset();
      pose(30 / 60, 0);
      const reseeded = {skirt:rotation(1), tip:rotation(2)};
      // A stalled frame clamps its step instead of exploding.
      pose(30 / 60, 1000);
      const clamped = Array.from(locals).every(Number.isFinite);
      return {mask:Array.from(mask), unlisted, rest, peak, moved, authoredHair, reseeded, clamped};
    }''')
    assert result['mask'] == [0, 1, 1, 0, 0, 0, 1]
    assert result['unlisted'] is None
    assert result['rest']['skirt'] == pytest.approx([0, 0, 0, 1])
    # The chain lags the sliding body, within the 35 degree per-joint bend limit.
    assert 0.02 < result['peak'] <= math.radians(35) + 1e-6
    # Bones the clip does not list keep their authored pose.
    assert result['moved']['hair'] == pytest.approx(result['authoredHair'])
    assert result['moved']['spine'] == pytest.approx([0, 0, 0, 1])
    assert result['reseeded']['skirt'] == pytest.approx([0, 0, 0, 1], abs=1e-9)
    assert result['reseeded']['tip'] == pytest.approx([0, 0, 0, 1], abs=1e-9)
    assert result['clamped']


def test_collision_controls_require_unique_anatomical_hierarchy(module_page):
    result = module_page.evaluate('''async () => {
      const {Vector3} = await import('three');
      const {collisionControls} = await import('./js/weight-rig/secondary-motion.js');
      const rows = [
        ['pelvis',-1,0,0,0],['spine_03',0,0,1,0],['neck_01',1,0,1.4,0],['head',2,0,1.6,0],
        ...['l','r'].flatMap((s,k) => {
          const x = k ? .2 : -.2, base = 4+k*6;
          return [['upperarm_'+s,1,x,1.2,0],['lowerarm_'+s,base,x*2,1,0],['hand_'+s,base+1,x*3,.8,0],
            ['thigh_'+s,0,x*.5,0,0],['calf_'+s,base+3,x*.5,-.8,0],['foot_'+s,base+4,x*.5,-1.6,0]];
        }),
      ];
      const rig = {bones:rows.map(([name,parent]) => ({name,parent}))};
      const positions = rows.map(r => new Vector3(...r.slice(2)));
      const valid = collisionControls(rig,positions);
      const duplicate = collisionControls({bones:[...rig.bones,{name:'head',parent:2}]},positions);
      const broken = {bones:rig.bones.map(b => ({...b}))};
      broken.bones[3].parent = 0;
      return {valid:Object.keys(valid).length, duplicate:Object.keys(duplicate).length,
        broken:Object.keys(collisionControls(broken,positions)).length};
    }''')
    assert result == dict(valid=16, duplicate=0, broken=0)


def test_secondary_motion_uses_body_colliders_only_with_controls(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {sampleLocalPose} = await import('./js/weight-rig/rig-animation.js');
      const {createSecondaryMotion,secondaryBoneMask} = await import('./js/weight-rig/secondary-motion.js');
      const bone = (name,parent,translation) => ({name,parent,translation,rotation:[0,0,0,1],scale:[1,1,1]});
      // A Z-up humanoid with a skirt in front of the legs.
      const rig = {id:'rig02',bones:[
        bone('Root',-1,[0,0,0]),bone('Rig/Pelvis',0,[0,0,1]),bone('Rig/Spine',1,[0,0,.1]),bone('Rig/Head',2,[0,0,.6]),
        bone('Rig/L_Thigh',1,[.1,0,0]),bone('Rig/L_Calf',4,[0,0,-.45]),bone('Rig/L_Foot',5,[0,0,-.45]),
        bone('Rig/R_Thigh',1,[-.1,0,0]),bone('Rig/R_Calf',7,[0,0,-.45]),bone('Rig/R_Foot',8,[0,0,-.45]),
        bone('Rig/Chain_A_01',2,[.1,-.12,-.05]),bone('Rig/Chain_A_02',10,[0,0,-.15]),
      ],humanoid_controls:{pelvis:1,head:3,leftHip:4,leftKnee:5,leftFoot:6,rightHip:7,rightKnee:8,rightFoot:9}};
      const count = rig.bones.length;
      const turn = (axis,angle) => new T.Quaternion().setFromAxisAngle(new T.Vector3(...axis),angle).toArray();
      // A two-frame clip; each argument maps bone index to its local quaternion.
      const clip = (first, last) => {
        const frame = (rotations) => rig.bones.flatMap((item,index) => [...item.translation, ...(rotations[index] || [0,0,0,1]), 1,1,1]);
        return {clip:{skeleton_id:'rig02',layout:'frame-major-tqs-f32le',version:2,duration:1,frame_count:2,bone_count:count,
                  secondary_bones:[10,11]},
                values:new Float32Array([...frame(first), ...frame(last)])};
      };
      const worlds = (locals) => {
        const out = [];
        rig.bones.forEach((item,index) => {
          const m = new T.Matrix4().compose(new T.Vector3().fromArray(locals,index*10),
            new T.Quaternion().fromArray(locals,index*10+3),new T.Vector3(1,1,1));
          out.push(item.parent >= 0 ? m.premultiply(out[item.parent]) : m);
        });
        return out;
      };
      // Skirt points: the first link's tail (the chain-end bone's head, its
      // only particle) and the far end of that rigidly following end bone.
      const particles = (locals) => {
        const w = worlds(locals);
        return [new T.Vector3().setFromMatrixPosition(w[11]), new T.Vector3(0,0,-.15).applyMatrix4(w[11])];
      };
      // Start at the clip's first frame, then play its last frame for 2 s.
      const run = ({clip,values}, currentRig = rig) => {
        const mask = secondaryBoneMask(currentRig, clip);
        const motion = createSecondaryMotion();
        const locals = new Float64Array(count * 10);
        motion.apply(currentRig, sampleLocalPose(currentRig, clip, values, 0, locals), mask, 0);
        const animated = particles(sampleLocalPose(currentRig, clip, values, 1, locals));
        for (let step = 1; step <= 120; step++) motion.apply(currentRig, sampleLocalPose(currentRig, clip, values, 1, locals), mask, 1 / 60);
        return {mask:Array.from(mask), animated, simulated:particles(locals), locals:Array.from(locals)};
      };
      const pitched = {1:turn([1,0,0],Math.PI / 2)};
      // A pose held from the start never moves on its own: the chain's
      // authored hang there is its rest, whatever its orientation.
      const held = run(clip(pitched, pitched));
      // The body pitches forward and then holds its authored pose.
      const leaning = run(clip({}, pitched));
      // The left thigh kicking forward into the skirt.
      const kick = {4:turn([1,0,0],-Math.PI / 3)};
      const kicked = run(clip({}, kick));
      const initialOverlap = run(clip(kick, kick));
      const noControls = run(clip({}, {4:turn([1,0,0],-Math.PI / 3)}), {...rig, humanoid_controls:null});
      const error = (result) => Math.max(...result.animated.map((point,index) => point.distanceTo(result.simulated[index])));
      return {
        mask:leaning.mask,
        still:Math.max(...held.animated.map((point, index) => point.distanceTo(held.simulated[index]))),
        initialError:error(initialOverlap), leaningError:error(leaning), kickedError:error(kicked), noControlsError:error(noControls),
        finite:[...held.locals, ...leaning.locals, ...kicked.locals].every(Number.isFinite),
      };
    }''')
    assert result['mask'] == [0] * 10 + [1, 1]
    assert result['still'] < 1e-3
    # A held pose has no inferred gravity. The moving leg capsule can push the skirt.
    assert result['initialError'] < 1e-6
    assert result['noControlsError'] < 1e-3
    assert result['kickedError'] > result['noControlsError'] + 0.01
    assert result['finite']


def test_hair_keeps_arm_contact_when_the_clip_starts_in_overlap(module_page):
    result = module_page.evaluate('''async () => {
      const {Quaternion, Vector3} = await import('three');
      const {createSecondaryMotion} = await import('./js/weight-rig/secondary-motion.js');
      const bone = (parent,x,y,name='') => ({parent,name,translation:[x,y,0],rotation:[0,0,0,1]});
      const rig = {bones:[bone(-1,0,0),bone(0,0,1.6),bone(0,-.1,0),bone(0,.1,0),
        bone(0,.4,1),bone(4,.2,0),bone(1,.2,-.3,'hair'),bone(6,0,-.3)],
        humanoid_controls:{head:1,leftFoot:2,rightFoot:3,leftShoulder:4,leftElbow:5}};
      const base = rig.bones.flatMap(b => [...b.translation,...b.rotation,1,1,1]);
      const mask = Uint8Array.from(rig.bones,(_,i) => Number(i>=6));
      const motion = createSecondaryMotion();
      const hold = x => {
        let pose;
        for (let frame=0;frame<120;frame++) {
          pose = Float64Array.from(base);
          pose[40] = x;
          motion.apply(rig,pose,mask,1/60);
        }
        return .2 + new Vector3(0,-.3,0).applyQuaternion(new Quaternion().fromArray(pose,63)).x;
      };
      return [hold(.25),hold(.4),hold(.25)];
    }''')
    first, released, returned = result
    assert first < 0.19
    assert released == pytest.approx(0.2, abs=1e-4)
    assert returned == pytest.approx(first, abs=1e-4)


def test_game_chains_follow_their_own_settings_limits_tips_and_world_damping(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {sampleLocalPose} = await import('./js/weight-rig/rig-animation.js');
      const {createSecondaryMotion,SECONDARY_MOTION_SETTINGS,secondaryBoneChains,secondaryBoneMask} = await import('./js/weight-rig/secondary-motion.js');
      const bone = (name,parent,translation) => ({name,parent,translation,rotation:[0,0,0,1],scale:[1,1,1]});
      // A chain hanging from the pelvis: Chain_A_01 aims at _02, _02 at _03, and
      // _03 (the chain's leaf) only turns when its game settings give it a tip.
      const rig = {id:'rig03',bones:[
        bone('Root',-1,[0,0,0]),bone('Rig/Pelvis',0,[0,0,100]),
        bone('Rig/Chain_A_01',1,[0,0,-10]),bone('Rig/Chain_A_02',2,[0,0,-15]),bone('Rig/Chain_A_03',3,[0,0,-15]),
      ]};
      const count = rig.bones.length;
      // A clip moving the pelvis (inside the frame) or the root (the frame itself) 20 units along Y
      // (slower than the teleport limit of a rig without humanoid controls).
      const clip = (moved, chains) => {
        const frame = (y) => rig.bones.flatMap((item,index) => [
          item.translation[0], item.translation[1] + (index === moved ? y : 0), item.translation[2], 0,0,0,1, 1,1,1]);
        return {clip:{skeleton_id:'rig03',layout:'frame-major-tqs-f32le',version:2,duration:1,frame_count:2,bone_count:count,
                      secondary_bones:[2,3,4], ...(chains ? {secondary_chains:chains} : {})},
                values:new Float32Array([...frame(0), ...frame(moved < 0 ? 0 : 20)])};
      };
      const settings = (overrides = {}) => ({damping:.3, stiffness:.05, world_damping_location:.95, world_damping_rotation:.5,
        limit_angle:90, frame_rate:60, gravity:[0,0,0], ...overrides});
      const chains = (overrides, tip = true) => [settings(overrides), settings(overrides),
        {...settings(overrides), ...(tip ? {tip:{offset:[0,0,-15], damping:.3, stiffness:.05, limit_angle:90}} : {})}];
      const identity = new T.Quaternion();
      // Play the clip for 1 s at 60 Hz; the peak turn of each chain bone.
      const run = ({clip, values}, settings) => {
        const motion = createSecondaryMotion(settings);
        const locals = new Float64Array(count * 10);
        const mask = secondaryBoneMask(rig, clip);
        const peaks = [0, 0, 0];
        for (let step = 0; step <= 60; step++) {
          motion.apply(rig, sampleLocalPose(rig, clip, values, step / 60, locals), mask, step ? 1 / 60 : 0, secondaryBoneChains(rig, clip));
          [2,3,4].forEach((index, slot) => {
            peaks[slot] = Math.max(peaks[slot], new T.Quaternion().fromArray(locals, index * 10 + 3).angleTo(identity));
          });
        }
        return {peaks, finite:Array.from(locals).every(Number.isFinite)};
      };
      const spring = run(clip(1, null), {...SECONDARY_MOTION_SETTINGS, stiffness:1.5, dragForce:.035});
      const game = run(clip(1, chains()));
      const limited = run(clip(1, chains({limit_angle:2})));
      const tipless = run(clip(1, chains({}, false)));
      const held = run(clip(-1, chains()));
      const carried = run(clip(0, chains({world_damping_location:1})));
      const dragged = run(clip(0, chains({world_damping_location:0})));
      const bare = secondaryBoneChains(rig, clip(1, null).clip);
      return {spring, game, limited, tipless, held, carried, dragged, bare};
    }''')
    deg = math.radians
    # The game's chains trail the moving pelvis more than the reference spring.
    assert result['game']['peaks'][0] > 2 * result['spring']['peaks'][0]
    # Their limit angle bounds each bone's turn from its pose (the first bone's parent is not simulated).
    assert result['limited']['peaks'][0] <= deg(2) + 1e-6 < result['game']['peaks'][0]
    # A chain leaf turns only toward its game tip.
    assert result['game']['peaks'][2] > deg(1) and result['tipless']['peaks'][2] < 1e-9
    # A held pose never moves, and the frame's own travel is felt by 1 - world damping.
    assert max(result['held']['peaks']) < 1e-9 and max(result['carried']['peaks']) < 1e-9
    assert result['dragged']['peaks'][0] > deg(5)
    assert result['bare'] is None
    assert all(result[key]['finite'] for key in ('spring', 'game', 'limited', 'tipless', 'held', 'carried', 'dragged'))


def test_pixiv_springs_share_a_fixed_clock_and_preserve_animated_bases(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {VRMSpringBoneManager} = await import('./lib/pixiv-springbone/three-vrm-springbone-3.7.0.module.min.js');
      const {createSecondaryMotion,secondaryBoneMask} = await import('./js/weight-rig/secondary-motion.js');
      const bone = (parent, translation) => ({parent,translation,rotation:[0,0,0,1],scale:[1,1,1]});
      const rig = {bones:[bone(-1,[0,0,0]),bone(0,[.1,0,0]),bone(1,[0,-.2,0]),
        bone(0,[-.1,0,0]),bone(3,[0,-.2,0]),bone(0,[0,1,0])]};
      const mask = secondaryBoneMask(rig,{secondary_bones:[1,2,3,4]});
      const original = VRMSpringBoneManager.prototype.update;
      let calls = 0;
      VRMSpringBoneManager.prototype.update = function(dt) { calls++; return original.call(this,dt); };
      const run = (fps) => {
        const motion = createSecondaryMotion();
        const pose = new Float64Array(rig.bones.length*10);
        const sample = (t) => {
          rig.bones.forEach((b,i) => {
            pose.set(b.translation,i*10);
            if (i === 0) pose[0] = .15*t;
            const q = new T.Quaternion().setFromAxisAngle(new T.Vector3(0,0,1),i === 5 ? t : .1*t);
            q.toArray(pose,i*10+3);
            pose.set([1,1,1],i*10+7);
          });
        };
        sample(0);
        motion.apply(rig,pose,mask,0);
        for (let frame=1; frame<=fps; frame++) {
          sample(frame/fps);
          motion.apply(rig,pose,mask,1/fps);
        }
        const result = Array.from(pose);
        sample(1);
        const base = Array.from(pose);
        motion.reset();
        motion.apply(rig,pose,mask,0);
        return {result,base,reset:Array.from(pose)};
      };
      try { return {slow:run(30),fast:run(120),calls}; }
      finally { VRMSpringBoneManager.prototype.update = original; }
    }''')
    assert result['calls'] == 240
    assert result['slow']['result'] == pytest.approx(result['fast']['result'], abs=1e-5)
    assert result['fast']['reset'] == pytest.approx(result['fast']['base'])
    assert result['fast']['result'][53:57] == pytest.approx(result['fast']['base'][53:57])
    assert result['fast']['result'][13:17] != pytest.approx(result['fast']['base'][13:17], abs=1e-4)
    assert result['fast']['result'][33:37] != pytest.approx(result['fast']['base'][33:37], abs=1e-4)


def test_generic_secondary_regions_have_tighter_bend_limits(module_page):
    result = module_page.evaluate('''async () => {
      const {Quaternion} = await import('three');
      const {createSecondaryMotion,secondaryBoneMask} = await import('./js/weight-rig/secondary-motion.js');
      const bone = (name,parent,translation) => ({name,parent,translation,rotation:[0,0,0,1],scale:[1,1,1]});
      const rig = {bones:[bone('root',-1,[0,0,0]),
        ...['dyn_ribbon_01','dyn_pipeback_01','dyn_body_thigh01','dyn_other'].map(n => bone(n,0,[0,0,0]))]};
      const mask = secondaryBoneMask(rig,{secondary_bones:[1,2,3,4]});
      const motion = createSecondaryMotion(), pose = new Float64Array(50), q = new Quaternion(), identity = new Quaternion();
      const peaks = [0,0,0,0];
      for (let frame=0;frame<=120;frame++) {
        rig.bones.forEach((b,i) => {
          pose.set(b.translation,i*10); pose.set(b.rotation,i*10+3); pose.set(b.scale,i*10+7);
        });
        pose[0] = .2*Math.sin(frame*2*Math.PI/60);
        motion.apply(rig,pose,mask,frame?1/60:0);
        peaks.forEach((_,i) => peaks[i] = Math.max(peaks[i],q.fromArray(pose,(i+1)*10+3).angleTo(identity)));
      }
      return peaks.map(v => v*180/Math.PI);
    }''')
    assert 0 < result[0] <= 1.5 + 1e-5
    assert 0 < result[1] <= 2.5 + 1e-5
    assert 0 < result[2] <= 4 + 1e-5
    assert result[3] > 4


def test_generic_secondary_chains_use_shared_spring_settings(module_page):
    result = module_page.evaluate('''async () => {
      const {Quaternion} = await import('three');
      const {createSecondaryMotion,SECONDARY_MOTION_SETTINGS,secondaryBoneMask} =
        await import('./js/weight-rig/secondary-motion.js');
      const bone = (parent,translation) => ({parent,translation,rotation:[0,0,0,1],scale:[1,1,1]});
      const rig = {bones:[bone(-1,[0,0,0]),bone(0,[0,0,0]),bone(1,[0,-.2,0])]};
      const clip = {secondary_bones:[1,2]};
      const mask = secondaryBoneMask(rig,clip);
      const run = (settings) => {
        const motion = createSecondaryMotion(settings), pose = new Float64Array(30), q = new Quaternion();
        const samples = [];
        for (let frame=0;frame<=180;frame++) {
          rig.bones.forEach((b,i) => {
            pose.set(b.translation,i*10); pose.set(b.rotation,i*10+3); pose.set(b.scale,i*10+7);
          });
          pose[0] = .05*Math.sin(frame/60*2*Math.PI);
          motion.apply(rig,pose,mask,frame?1/60:0);
          q.fromArray(pose,13);
          samples.push(q.toArray());
        }
        return samples;
      };
      const tuned = {...SECONDARY_MOTION_SETTINGS,stiffness:0.3,dragForce:0.12};
      const hairSamples = run(), tunedSamples = run(tuned);
      const genericSamples = run({...tuned,stiffness:1.5,dragForce:0.035});
      const difference = (a,b) => Math.max(...a.flatMap((q,i) => q.map((v,j) => Math.abs(v-b[i][j]))));
      return {matches:difference(hairSamples,tunedSamples),different:difference(hairSamples,genericSamples),
        motion:Math.max(...hairSamples.map(q => new Quaternion().fromArray(q).angleTo(new Quaternion())))};
    }''')
    assert result['motion'] > 0.001
    assert result['matches'] < 1e-9
    assert result['different'] > 0.001


def test_generic_springs_scale_with_the_skeleton_and_damp_long_chains(module_page):
    result = module_page.evaluate('''async () => {
      const {Quaternion} = await import('three');
      const {createSecondaryMotion} = await import('./js/weight-rig/secondary-motion.js');
      function run(scale) {
        const bone = (parent, y) => ({parent, translation:[0,y*scale,0],rotation:[0,0,0,1]});
        const rig = {bones:[bone(-1,0), bone(0,.2), bone(0,0),
          ...Array.from({length:14},(_,i) => bone(i+2,-.03))]};
        const mask = new Uint8Array(rig.bones.length).fill(1,1);
        const motion = createSecondaryMotion();
        const pose = new Float64Array(mask.length*10);
        const previous = rig.bones.map(() => new Quaternion());
        const travel = rig.bones.map(() => 0);
        const q = new Quaternion();
        for (let frame=0;frame<=480;frame++) {
          rig.bones.forEach((b,i) => pose.set([...b.translation,...b.rotation,1,1,1],i*10));
          pose[0] = scale*.01*(1-Math.cos(frame*Math.PI/120));
          motion.apply(rig,pose,mask,1/120);
          previous.forEach((last,i) => {
            q.fromArray(pose,i*10+3);
            travel[i] += last.angleTo(q);
            last.copy(q);
          });
        }
        return travel;
      }
      return [run(1),run(100)];
    }''')
    small, large = result
    assert small[1] > 0.01
    assert large == pytest.approx(small, abs=1e-5)
    # Local corrections should decay down the chain, even with no region names.
    assert 0 < small[-2] < small[2]


def test_held_chains_do_not_sway_without_anchor_motion(module_page):
    result = module_page.evaluate('''async () => {
      const {createSecondaryMotion,secondaryBoneMask} =
        await import('./js/weight-rig/secondary-motion.js');
      const bone = (parent,translation) => ({parent,translation,rotation:[0,0,0,1],scale:[1,1,1]});
      const rig = {bones:[bone(-1,[0,0,0]),bone(0,[.1,0,0]),bone(1,[0,-.2,0]),
        bone(0,[-.1,0,0]),bone(3,[0,-.2,0])]};
      const clip = {secondary_bones:[1,2,3,4]};
      const mask = secondaryBoneMask(rig,clip);
      const motion = createSecondaryMotion(), pose = new Float64Array(rig.bones.length*10);
      const sample = () => rig.bones.forEach((b,i) => {
        pose.set(b.translation,i*10); pose.set(b.rotation,i*10+3); pose.set(b.scale,i*10+7);
      });
      sample(); const base = Array.from(pose);
      motion.apply(rig,pose,mask,0);
      let deviation = 0;
      for (let i=0;i<240;i++) {
        sample(); motion.apply(rig,pose,mask,1/60);
        deviation = Math.max(deviation,...pose.map((value,index) => Math.abs(value-base[index])));
      }
      return deviation;
    }''')
    assert result == pytest.approx(0, abs=1e-8)


def test_game_props_load_once_skin_by_rig_deltas_and_exist_only_while_a_clip_is_applied(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {createAnimationProps} = await import('./js/weight-rig/rig-animation-props.js');
      // One triangle skinned fully to rig bone 2; layout prop-v1 (records, joints, weights, indices).
      const vertices = 3, buffer = new ArrayBuffer(vertices * 56 + 12);
      new Float32Array(buffer, 0, 24).set([0,0,1, 0,0,1, 0,0,  1,0,1, 0,0,1, 1,0,  0,1,1, 0,0,1, 0,1]);
      new Uint16Array(buffer, 96, 12).set([2,0,0,0, 2,0,0,0, 2,0,0,0]);
      new Float32Array(buffer, 120, 12).set([1,0,0,0, 1,0,0,0, 1,0,0,0]);
      new Uint32Array(buffer, 168, 3).set([0,1,2]);
      const url = URL.createObjectURL(new Blob([buffer]));
      let loads = 0, released = 0, readyMeshes = 0, ready;
      const readyGate = new Promise(r => { ready = r; });
      const scene = new T.Scene();
      const props = createAnimationProps({
        // Built props stay out of the scene until they are ready to draw.
        whenReady: meshes => { readyMeshes = meshes.length; return readyGate; },
        loadProps: async token => { loads++; return {status:'ok', props:[{id:'prop-01', name:'Prop01',
          layout:'prop-v1', vertex_count:3, index_count:3, data:{url, length:buffer.byteLength},
          textures:{diffuse:'/texture/prop01.dds'}}]}; },
        getScene: () => scene, requestRender: () => {},
        // A textured prop gets the injected game material; disposal releases its textures.
        materialFor: (descriptor, reference, session) => ({material: new T.MeshBasicMaterial(),
          bind: mesh => { mesh.userData.bound = [descriptor.textures.diffuse, reference === props.reference, session]; },
          dispose: () => { released++; }}),
      });
      const rig = {id:'rig01', bones:[{},{},{}], animation_session:'session01', animation_props:[{id:'prop-01', name:'Prop01'}]};
      const reference = new T.Object3D();
      reference.position.set(5, 0, 0);
      reference.updateMatrixWorld();
      props.reference = reference;
      props.prepare(rig, reference);
      props.prepare(rig, reference);
      await new Promise(r => setTimeout(r, 50));
      const delta = new T.Matrix4().makeTranslation(0, 0, 2);
      props.apply(new Map([[0, new T.Matrix4()], [1, new T.Matrix4()], [2, delta]]));
      const heldUntilReady = readyMeshes === 1 && scene.children.length === 0;
      props.hide();
      ready();
      await new Promise(r => setTimeout(r, 0));
      const hiddenAtRest = scene.children.length;
      props.apply(new Map([[0, new T.Matrix4()], [1, new T.Matrix4()], [2, delta]]));
      const mesh = scene.children[0];
      scene.updateMatrixWorld();
      // CPU reference of the GPU skin: identity bind, bone matrix = the clip's asset-space delta.
      const skinned = mesh.applyBoneTransform(0, new T.Vector3().fromBufferAttribute(mesh.geometry.attributes.position, 0));
      const world = skinned.clone().applyMatrix4(mesh.matrixWorld);
      props.hide();
      const afterStop = scene.children.length;
      props.dispose();
      URL.revokeObjectURL(url);
      return {loads, heldUntilReady, hiddenAtRest, shown: mesh.isSkinnedMesh, bones: mesh.skeleton.bones.length,
              skinned: skinned.toArray(), world: world.toArray(), afterStop, bound: mesh.userData.bound,
              basic: mesh.material.isMeshBasicMaterial, released};
    }''')
    assert result['loads'] == 1 and result['hiddenAtRest'] == 0 and result['afterStop'] == 0
    assert result['heldUntilReady'] and result['shown'] and result['bones'] == 1
    assert result['basic'] and result['bound'] == ['/texture/prop01.dds', True, 'session01'] and result['released'] == 1
    assert result['skinned'] == [0, 0, 3]
    # The prop follows the body mesh's model transform.
    assert result['world'] == [5, 0, 3]


def test_props_survive_an_equal_rig_rebuild_and_a_failing_prop_never_throws_into_playback(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {createAnimationProps} = await import('./js/weight-rig/rig-animation-props.js');
      const buffer = new ArrayBuffer(3 * 56 + 12);
      new Float32Array(buffer, 0, 24).set([0,0,1, 0,0,1, 0,0,  1,0,1, 0,0,1, 1,0,  0,1,1, 0,0,1, 0,1]);
      new Uint16Array(buffer, 96, 12).set([1,0,0,0, 1,0,0,0, 1,0,0,0]);
      new Float32Array(buffer, 120, 12).set([1,0,0,0, 1,0,0,0, 1,0,0,0]);
      new Uint32Array(buffer, 168, 3).set([0,1,2]);
      const url = URL.createObjectURL(new Blob([buffer]));
      const descriptor = id => ({id, name:id, layout:'prop-v1', vertex_count:3, index_count:3,
        data:{url, length:buffer.byteLength}, textures:{}});
      let loads = 0;
      const scene = new T.Scene();
      const props = createAnimationProps({
        loadProps: async () => { loads++; return {status:'ok', props:[descriptor('prop-01'), descriptor('prop-02')]}; },
        getScene: () => scene, requestRender: () => {}});
      const rig = () => ({id:'rig01', bones:[{},{}], animation_session:'session01', animation_props:[{}, {}]});
      props.prepare(rig(), null);
      await new Promise(r => setTimeout(r, 50));
      // An equal rig object of the same session keeps the loaded props.
      props.prepare(rig(), null);
      await new Promise(r => setTimeout(r, 50));
      props.apply(new Map([[0, new T.Matrix4()], [1, new T.Matrix4()]]));
      const shown = scene.children.length;
      // A prop that cannot pose is dropped instead of throwing into the playback frame.
      let threw = false;
      try { props.apply({get: () => { throw new Error('bad transform'); }}); } catch { threw = true; }
      const afterFailure = scene.children.length;
      props.dispose();
      URL.revokeObjectURL(url);
      return {loads, shown, threw, afterFailure};
    }''')
    assert result == {'loads': 1, 'shown': 2, 'threw': False, 'afterFailure': 0}


def test_rigid_props_with_clip_windows_show_only_inside_them(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {createAnimationProps} = await import('./js/weight-rig/rig-animation-props.js');
      // One triangle skinned fully to rig bone 2; layout prop-v1 (records, joints, weights, indices).
      const buffer = new ArrayBuffer(3 * 56 + 12);
      new Float32Array(buffer, 0, 24).set([0,0,1, 0,0,1, 0,0,  1,0,1, 0,0,1, 1,0,  0,1,1, 0,0,1, 0,1]);
      new Uint16Array(buffer, 96, 12).set([2,0,0,0, 2,0,0,0, 2,0,0,0]);
      new Float32Array(buffer, 120, 12).set([1,0,0,0, 1,0,0,0, 1,0,0,0]);
      new Uint32Array(buffer, 168, 3).set([0,1,2]);
      const url = URL.createObjectURL(new Blob([buffer]));
      const descriptor = (name, visible) => ({id: name, name, layout:'prop-v1', vertex_count:3, index_count:3,
        data:{url, length:buffer.byteLength}, visible});
      const scene = new T.Scene();
      const props = createAnimationProps({
        // The second prop's window is inverted, so the loader must drop it.
        loadProps: async token => ({status:'ok', props:[descriptor('valid', {clip01:[[0.5, 1]]}),
          descriptor('invalid', {clip01:[[1, 0.5]]})]}),
        getScene: () => scene, requestRender: () => {},
      });
      const rig = {id:'rig01', bones:[{},{},{}], animation_session:'session01',
        animation_props:[{id:'valid', name:'valid'}, {id:'invalid', name:'invalid'}]};
      props.prepare(rig, null);
      await new Promise(r => setTimeout(r, 50));
      const transforms = new Map([[0, new T.Matrix4()], [1, new T.Matrix4()], [2, new T.Matrix4()]]);
      const names = () => scene.children.map(child => child.name);
      props.apply(transforms, {clip:'clip01', time:0.25});
      const hiddenInsideNoWindow = names();
      props.apply(transforms, {clip:'clip01', time:0.75});
      const shownInsideWindow = names();
      props.apply(transforms, {clip:'clip02', time:0.75});
      const hiddenOtherClip = names();
      props.apply(transforms);
      const hiddenWithoutPlayback = names();
      props.hide();
      const hiddenAfterHide = names();
      props.dispose();
      URL.revokeObjectURL(url);
      return {hiddenInsideNoWindow, shownInsideWindow, hiddenOtherClip, hiddenWithoutPlayback, hiddenAfterHide};
    }''')
    assert result == dict(hiddenInsideNoWindow=[], shownInsideWindow=['valid'], hiddenOtherClip=[],
                          hiddenWithoutPlayback=[], hiddenAfterHide=[])


def test_animated_props_follow_their_clip_tracks_and_abandoned_loads_release_what_they_built(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {createAnimationProps} = await import('./js/weight-rig/rig-animation-props.js');
      // One triangle skinned fully to prop bone 1 (of 2); layout prop-v1.
      const geometry = new ArrayBuffer(3 * 56 + 12);
      new Float32Array(geometry, 0, 24).set([0,0,1, 0,0,1, 0,0,  1,0,1, 0,0,1, 1,0,  0,1,1, 0,0,1, 0,1]);
      new Uint16Array(geometry, 96, 12).set([1,0,0,0, 1,0,0,0, 1,0,0,0]);
      new Float32Array(geometry, 120, 12).set([1,0,0,0, 1,0,0,0, 1,0,0,0]);
      new Uint32Array(geometry, 168, 3).set([0,1,2]);
      // prop-track-v1 for clip01: 2 frames x 2 bones; bone 1 moves 1 unit along x by the end.
      const track = new Float32Array([0,0,0, 0,0,0,1,  0,0,0, 0,0,0,1,   0,0,0, 0,0,0,1,  1,0,0, 0,0,0,1]);
      const url = blob => URL.createObjectURL(new Blob([blob]));
      const geometryUrl = url(geometry), trackUrl = url(track.buffer), slowUrl = url(geometry);
      const descriptor = (id, dataUrl) => ({id, name:id, layout:'prop-v1', vertex_count:3, index_count:3,
        data:{url:dataUrl, length:geometry.byteLength}, textures:{diffuse:'/texture/' + id + '.dds'},
        socket:2, bone_count:2, tracks:{layout:'prop-track-v1', url:trackUrl, length:track.byteLength,
          clips:{clip01:{offset:0, frame_count:2, duration:1, start:0, end:1},
                 clip03:{offset:0, frame_count:2, duration:1, start:1, end:3}}}});
      let created = 0, released = 0;
      const materialFor = () => { created++; return {material:new T.MeshBasicMaterial(), bind:() => {},
                                                     dispose:() => { released++; }}; };
      const scene = new T.Scene();
      const responses = {session01:[descriptor('prop-01', geometryUrl)],
                         session02:[descriptor('prop-02', geometryUrl), descriptor('prop-03', slowUrl)]};
      const props = createAnimationProps({loadProps: async token => ({status:'ok', props:responses[token]}),
                                          getScene: () => scene, requestRender: () => {}, materialFor});
      const tick = () => new Promise(r => setTimeout(r, 50));
      props.prepare({bones:[{},{},{}], animation_session:'session01', animation_props:[{}]}, null);
      await tick();
      const socket = new T.Matrix4().makeTranslation(0, 0, 2);
      const transforms = new Map([[0, new T.Matrix4()], [1, new T.Matrix4()], [2, socket]]);
      const shown = (clip, time) => {
        props.apply(transforms, {clip, time});
        const mesh = scene.children[0];
        if (!mesh) return null;
        return mesh.applyBoneTransform(0, new T.Vector3().fromBufferAttribute(mesh.geometry.attributes.position, 0)).toArray();
      };
      // Socket delta on top of the halfway track pose; other clips and past the track's end hide it.
      const states = [shown('clip01', .5), shown('clip02', .5), shown('clip01', 1.5), shown('clip01', 1)];
      // A windowed track starts its animation at the window's start and holds its last frame until the end.
      const windowed = [shown('clip03', .5), shown('clip03', 1.5), shown('clip03', 2.5), shown('clip03', 3.5)];
      props.apply(transforms);
      const withoutPlayback = scene.children.length;
      // A socketless prop stays at the character mesh's origin, ignoring every bone.
      const looseScene = new T.Scene();
      const loose = createAnimationProps({loadProps: async () => ({status:'ok', props:[{...descriptor('prop-04', geometryUrl), socket:null}]}),
                                          getScene: () => looseScene, requestRender: () => {}});
      loose.prepare({bones:[{},{},{}], animation_session:'session03', animation_props:[{}]}, null);
      await tick();
      loose.apply(transforms, {clip:'clip01', time:.5});
      const looseMesh = looseScene.children[0];
      const socketless = looseMesh.applyBoneTransform(0, new T.Vector3().fromBufferAttribute(looseMesh.geometry.attributes.position, 0)).toArray();
      loose.dispose();
      // A second rig's load is abandoned while its second prop still downloads.
      const originalFetch = window.fetch;
      let open;
      const gate = new Promise(r => { open = r; });
      window.fetch = (target, options) => target === slowUrl ? gate.then(() => originalFetch(target, options))
                                                            : originalFetch(target, options);
      const before = {created, released};
      props.prepare({bones:[{},{},{}], animation_session:'session02', animation_props:[{}]}, null);
      await tick();
      props.dispose();
      open();
      await tick();
      window.fetch = originalFetch;
      [geometryUrl, trackUrl, slowUrl].forEach(u => URL.revokeObjectURL(u));
      return {states, windowed, socketless, withoutPlayback, before, created, released, children: scene.children.length};
    }''')
    assert result['states'] == [[.5, 0, 3], None, None, [1, 0, 3]]
    assert result['windowed'] == [None, [.5, 0, 3], [1, 0, 3], None]
    assert result['socketless'] == [.5, 0, 1]
    assert result['withoutPlayback'] == 0
    # The first rig's prop is released when the second rig replaces it; the abandoned
    # load releases the prop it had already built.
    assert result['before'] == {'created': 1, 'released': 0}
    assert result['created'] == 2 and result['released'] == 2 and result['children'] == 0


def test_name_paired_sequences_are_marked_and_the_show_props_toggle_hides_every_prop(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {BY_NAME_MARK, fillRigClipSelect} = await import('./js/weight-rig/rig-animation.js');
      const {createAnimationProps} = await import('./js/weight-rig/rig-animation-props.js');
      // Name-paired sequences carry a flag; the picker marks them with an icon and a hint.
      const select = document.createElement('select');
      fillRigClipSelect(select, [{id:'clip01', name:'Clip01', duration:1}],
        [{id:'seq01', name:'Authored01'}, {id:'seq02', name:'Named01', by_name:true}]);
      const options = [...select.querySelectorAll('optgroup option')].map(option => [option.textContent, !!option.dataset.tip]);
      // One triangle skinned to prop bone 1; a prop-track-v2 affine track scales it in from nothing.
      const geometry = new ArrayBuffer(3 * 56 + 12);
      new Float32Array(geometry, 0, 24).set([1,0,0, 0,0,1, 0,0,  0,1,0, 0,0,1, 1,0,  0,0,1, 0,0,1, 0,1]);
      new Uint16Array(geometry, 96, 12).set([1,0,0,0, 1,0,0,0, 1,0,0,0]);
      new Float32Array(geometry, 120, 12).set([1,0,0,0, 1,0,0,0, 1,0,0,0]);
      new Uint32Array(geometry, 168, 3).set([0,1,2]);
      const identity = [1,0,0,0, 0,1,0,0, 0,0,1,0];
      const track = new Float32Array([...identity, 0,0,0,0, 0,0,0,0, 0,0,0,2,  ...identity, ...identity]);
      const url = blob => URL.createObjectURL(new Blob([blob]));
      const descriptor = {id:'prop-01', name:'Object01', layout:'prop-v1', vertex_count:3, index_count:3,
        data:{url:url(geometry), length:geometry.byteLength}, textures:{}, socket:null, bone_count:2,
        tracks:{layout:'prop-track-v2', url:url(track.buffer), length:track.byteLength,
                clips:{clip01:{offset:0, frame_count:2, duration:1, start:0, end:1}}}};
      const scene = new T.Scene();
      const props = createAnimationProps({loadProps: async () => ({status:'ok', props:[descriptor]}),
                                          getScene: () => scene, requestRender: () => {}});
      props.prepare({bones:[{}], animation_session:'session01', animation_props:[{id:'prop-01'}]}, null);
      await new Promise(r => setTimeout(r, 50));
      const transforms = new Map([[0, new T.Matrix4()]]);
      const vertex = time => {
        props.apply(transforms, {clip:'clip01', time});
        const mesh = scene.children[0];
        if (!mesh) return null;
        return mesh.applyBoneTransform(0, new T.Vector3().fromBufferAttribute(mesh.geometry.attributes.position, 0))
          .toArray().map(value => Math.round(value * 1000) / 1000);
      };
      // Props show by default; the toggle hides and restores them all.
      const initially = props.showProps;
      const shown = [vertex(0), vertex(.5), vertex(1)];
      props.setShowProps(false);
      const hidden = vertex(.5);
      props.setShowProps(true);
      const shownAgain = vertex(.5);
      props.dispose();
      return {mark: BY_NAME_MARK, options, initially, shown, hidden, shownAgain};
    }''')
    assert result['options'] == [['Authored01', False], [result['mark'] + ' Named01', True]]
    # Shown by default; the affine track scales the object in from its origin offset.
    assert result['initially'] is True and result['hidden'] is None
    assert result['shown'] == [[0, 0, 2], [0.5, 0, 1], [1, 0, 0]] and result['shownAgain'] == [0.5, 0, 1]


def test_viewport_dock_marks_name_paired_sequences_and_toggles_every_prop(viewer):
    payload, weights = weighted_payload()
    bones = [dict(name='Root', parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1]),
             dict(name='Joint01', parent=0, translation=[1, 0, 0], rotation=[0, 0, 0, 1])]
    sequences = [dict(id=f'sequence0{number}', name=f'Sequence0{number}', cyclic=False, restart=0,
                      steps=[dict(clip=clip, start=0, leave=.5, fade=0) for clip in ['clip01', 'clip02']],
                      **({'by_name': True} if number == 2 else {})) for number in (1, 2)]
    weights['game_rigs'] = {'rig01': dict(id='rig01', version=2, bones=bones, animation_session='session01',
        animations=[dict(id=clip, name=clip, duration=1) for clip in ['clip01', 'clip02']],
        facial_layers=[dict(id='face01', name='Expression01', duration=1, group='Group01')],
        animation_sequences=sequences, animation_props=[dict(id='prop-01', name='Object01')])}
    weights['meshes']['mesh-00'].update(game_rig_id='rig01', game_bone_map={'0': 0, '1': 1})
    page = viewer({'model01': payload, 'fixture-weights': weights}, preferences=ALL_AUTO_LOAD,
                  native={'fill': {'status': 'nothing_missing'}})
    page.evaluate('''() => {
      const values=new Float32Array([0,0,0,0,0,0,1, 1,0,0,0,0,0,1, 1,0,0,0,0,0,1, 1,0,0,0,0,0,1]);
      const url=URL.createObjectURL(new Blob([values]));
      const layer=new Float32Array([0,0,0,0,0,0,1,1,1,1, 0,1,0,0,0,0,1,1,1,1]);
      const samples=new Float32Array([...layer,...layer]);
      const layerUrl=URL.createObjectURL(new Blob([samples]));
      window.pywebview.api.get_model_animation=async (_,id)=>id==='face01'?
        {status:'ok',clip:{id,skeleton_id:'rig01',frame_count:2,bone_count:2,duration:1,additive:'local',
          keyed_bones:[1],version:2,layout:'frame-major-tqs-f32le',data:{url:layerUrl,length:samples.byteLength}}}:
        ({status:'ok',clip:{skeleton_id:'rig01',frame_count:2,
        bone_count:2,duration:1,data:{url,length:values.byteLength}}});
      window.pywebview.api.get_model_animation_props=async ()=>({status:'ok',props:[]});
    }''')
    open_model(page, 'model01')
    wait_loaded(page)
    page.wait_for_function("document.querySelector('#animation-clip .animation-picker-name').textContent==='clip01'")
    settings = page.locator('#animation-settings-toggle')
    settings.click()
    assert page.locator('#animation-settings').is_visible()
    face = page.locator('#animation-expression')
    assert face.is_visible()
    face.click()
    assert page.locator('#animation-face-picker').is_visible()
    page.locator('#animation-face-options .animation-option[data-value="face01"]').click()
    page.wait_for_function("!document.querySelector('#animation-intensity').disabled")
    assert face.locator('.animation-picker-name').text_content() == 'Expression01'
    face.click()
    page.locator('#animation-face-options .animation-option[data-value=""]').click()
    assert page.locator('#animation-intensity').is_disabled()
    assert face.locator('.animation-picker-name').text_content() == 'No expression'
    toggle = page.locator('#animation-props')
    shown = '''async () => {
      const {getLoadedWeightRigFeature}=await import('./js/weight-rig/weight-rig-feature.js');
      return getLoadedWeightRigFeature().getRigPropsShown();
    }'''
    # The rig has props: the dock offers the Show props toggle, on by default.
    assert toggle.is_visible() and toggle.is_checked()
    assert page.evaluate(shown) is True
    toggle.click()
    assert not toggle.is_checked() and page.evaluate(shown) is False
    toggle.click()
    assert toggle.is_checked() and page.evaluate(shown) is True
    # Only the name-paired sequence carries the link mark and its hint.
    settings.click()
    page.locator('#animation-clip').click()
    marked = page.evaluate('''() => [...document.querySelectorAll('#animation-options .animation-option')]
      .map(node => [node.dataset.value, !!node.querySelector('.animation-by-name-mark'), !!node.dataset.tip])''')
    assert [item for item in marked if item[1] or item[2]] == [['sequence02', True, True]]


def test_props_load_per_clip_reuse_held_props_and_isolate_a_failed_download(module_page):
    result = module_page.evaluate('''async () => {
      const T = await import('three');
      const {createAnimationProps} = await import('./js/weight-rig/rig-animation-props.js');
      // One triangle skinned to rig bone 0; layout prop-v1.
      const geometry = new ArrayBuffer(3 * 56 + 12);
      new Float32Array(geometry, 0, 24).set([0,0,1, 0,0,1, 0,0,  1,0,1, 0,0,1, 1,0,  0,1,1, 0,0,1, 0,1]);
      new Uint16Array(geometry, 96, 12).set([0,0,0,0, 0,0,0,0, 0,0,0,0]);
      new Float32Array(geometry, 120, 12).set([1,0,0,0, 1,0,0,0, 1,0,0,0]);
      new Uint32Array(geometry, 168, 3).set([0,1,2]);
      const geometryUrl = URL.createObjectURL(new Blob([geometry]));
      const descriptor = (id, extra = {}) => ({id, name:id, layout:'prop-v1', vertex_count:3, index_count:3,
        data:{url:geometryUrl, length:geometry.byteLength}, textures:{}, ...extra});
      const calls = [];
      let failing = true;
      const answers = {
        clipA: [descriptor('prop-01', {visible:{clipA:[[0, 1]]}})],
        // The held prop arrives without geometry, only with the new clip's windows.
        clipB: [{id:'prop-01', name:'prop-01', layout:'prop-v1', vertex_count:3, index_count:3, visible:{clipB:[[0, 2]]}}],
        clipC: [descriptor('prop-02', {visible:{clipC:[[0, 5]]}}),
                descriptor('prop-03', {visible:{clipC:[[0, 5]]}, data:{url:'/geometry/refused', length:geometry.byteLength}})],
      };
      const scene = new T.Scene();
      const props = createAnimationProps({
        loadProps: async (token, clips, held) => {
          calls.push([token, clips && [...clips], [...held]]);
          const key = clips?.[0];
          if (key === 'clipC' && !failing) return {status:'ok', props:[descriptor('prop-03', {visible:{clipC:[[0, 5]]}})]};
          return {status:'ok', props:answers[key] || []};
        },
        getScene: () => scene, requestRender: () => {},
      });
      const rig = {id:'rig01', bones:[{}], animation_session:'session01', animation_props:[{}, {}, {}]};
      const tick = () => new Promise(r => setTimeout(r, 60));
      const transforms = new Map([[0, new T.Matrix4()]]);
      const shown = (clip, time) => {
        props.apply(transforms, {clip, time});
        return scene.children.map(mesh => mesh.name).sort();
      };
      props.prepare(rig, null, ['clipA']);
      props.prepare(rig, null, ['clipA']);
      await tick();
      const first = shown('clipA', .5);
      const mesh = scene.children[0];
      // A later clip reuses the held prop (same mesh object) and only adds its windows.
      props.prepare({...rig}, null, ['clipB']);
      await tick();
      const second = [shown('clipB', 1.5), scene.children[0] === mesh, shown('clipA', 1.5)];
      // One refused download drops only that prop; the clip is requested again afterwards.
      props.prepare(rig, null, ['clipC']);
      await tick();
      const third = shown('clipC', 1);
      failing = false;
      props.prepare(rig, null, ['clipC']);
      await tick();
      const retried = shown('clipC', 1);
      props.prepare(rig, null, ['clipC', 'clipA']);
      await tick();
      props.dispose();
      URL.revokeObjectURL(geometryUrl);
      return {calls, first, second, third, retried};
    }''')
    assert result['calls'] == [
        ['session01', ['clipA'], []],
        ['session01', ['clipB'], ['prop-01']],
        ['session01', ['clipC'], ['prop-01']],
        ['session01', ['clipC'], ['prop-01', 'prop-02']],
    ]
    assert result['first'] == ['prop-01']
    assert result['second'] == [['prop-01'], True, []]
    assert result['third'] == ['prop-02']
    assert result['retried'] == ['prop-02', 'prop-03']

def test_secondary_motion_live_strength_and_disable(module_page):
    result = module_page.evaluate('''async () => {
      const {Quaternion,Vector3} = await import('three');
      const {createSecondaryMotion,secondaryBoneMask} = await import('./js/weight-rig/secondary-motion.js');
      const bone = (parent, translation) => ({parent,translation,rotation:[0,0,0,1],scale:[1,1,1]});
      const rig = {bones:[bone(-1,[0,0,0]),bone(0,[.1,0,0]),bone(1,[0,-.2,0])]};
      const mask = secondaryBoneMask(rig,{secondary_bones:[1,2]});
      const makePose = (t) => {
        const pose = new Float64Array(30);
        rig.bones.forEach((b,i) => {
          pose.set(b.translation,i*10);
          if (!i) pose[0] = .2*t;
          new Quaternion().setFromAxisAngle(new Vector3(0,0,1), .1*t).toArray(pose,i*10+3);
          pose.set(b.scale,i*10+7);
        });
        return pose;
      };
      const run = (strength) => {
        const motion = createSecondaryMotion();
        motion.apply(rig,makePose(0),mask,0,null,strength);
        let pose;
        for (let frame=1;frame<=30;frame++) {
          pose = makePose(frame/30);
          motion.apply(rig,pose,mask,1/30,null,strength);
        }
        return {motion,pose};
      };
      const full = run(1);
      const half = run(.5);
      const double = run(2);
      const base = makePose(1);
      const baseQ = new Quaternion().fromArray(base,13);
      const offset = baseQ.clone().invert().multiply(new Quaternion().fromArray(full.pose,13));
      const doubled = baseQ.clone().multiply(offset).multiply(offset).normalize();
      const doubleAngleError = doubled.angleTo(new Quaternion().fromArray(double.pose,13));
      const expected = new Quaternion().fromArray(base,13)
        .slerp(new Quaternion().fromArray(full.pose,13),.5).toArray();
      const actual = Array.from(half.pose.slice(13,17));
      const disabled = Array.from(half.motion.apply(rig,makePose(1),mask,1/30,null,0));
      const resumed = Array.from(half.motion.apply(rig,makePose(1),mask,0,null,1));
      return {expected,actual,disabled,resumed,doubleAngleError,base:Array.from(base)};
    }''')
    assert result['doubleAngleError'] < 1e-6
    assert result['actual'] == pytest.approx(result['expected'], abs=1e-7)
    assert result['disabled'] == pytest.approx(result['base'])
    assert result['resumed'] == pytest.approx(result['base'])
