def test_asset_rig_extraction_menu_and_dialog_lifecycle(module_page):
    result = module_page.evaluate('''async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html,'text/html').body.innerHTML;
      const style = document.createElement('link');style.rel='stylesheet';style.href='./css/app.css';
      await new Promise((resolve,reject)=>{style.onload=resolve;style.onerror=reject;document.head.append(style);});
      const {applyTranslations}=await import('./js/i18n/index.js');applyTranslations(document);
      const root={path:'library',type:'WWMI',index:{status:'ready'}};
      const asset={path:'library/Character01',name:'Character01',asset:true,asset_type:'WWMI'};
      const unsupported={path:'library/Character02',name:'Character02',asset:true,asset_type:'GIMI'};
      const calls=[],switches=[];let response={status:'running',phase:'rig',current:1,total:2};
      let pick={token:'game01',path:'game-folder'},pickResolve=null;
      window.pywebview={api:{
        get_game_profiles:async()=>({games:[{id:'genshin',label:'Genshin Impact',assetType:'GIMI'},{id:'zzz',label:'Zenless Zone Zero',assetType:'ZZMI'},{id:'wuwa',label:'Wuthering Waves',assetType:'WWMI'},{id:'hsr',label:'Honkai: Star Rail',assetType:null}]}),
        get_game_extraction_support:async()=>({GIMI:{extraction:false,index:false},ZZMI:{extraction:false,index:false},WWMI:{extraction:true,index:true}}),
        get_asset_folders:async()=>({folders:[root]}),list_asset_subfolders:async()=>({folders:[asset,unsupported]}),
        select_game_folder:async()=>pickResolve?await new Promise(r=>{pickResolve=r;}):pick,
        start_asset_rig_extraction:async(...args)=>{calls.push(args);return {job_id:'job01',status:'running'};},
        get_asset_rig_extraction:async()=>response,
        cancel_asset_rig_extraction:async()=>{response={status:'cancelled',error:'cancelled'};return {cancelled:true};},
      }};
      const {setGameProfiles}=await import('./js/app/game-profiles.js');
      setGameProfiles({games:[{id:'genshin',label:'Genshin Impact',assetType:'GIMI'},{id:'zzz',label:'Zenless Zone Zero',assetType:'ZZMI'},{id:'wuwa',label:'Wuthering Waves',assetType:'WWMI'}]});
      const {initAssetFolderPanel}=await import('./js/panels/asset-folder-panel.js');
      initAssetFolderPanel({getCurrentSource:()=>({kind:'asset',path:asset.path}),
        switchAsset:async(...args)=>{switches.push(args);return true;}});
      const settle=()=>new Promise(r=>setTimeout(r,0));
      const wait=async condition=>{for(let n=0;n<100&&!condition();n++)await new Promise(r=>setTimeout(r,10));if(!condition())throw Error('UI state did not settle');};
      await settle();
      const list=document.getElementById('asset-folder-list');
      const menu=row=>{row.dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true}));
        return [...document.querySelectorAll('.asset-folder-action-menu:not([hidden]) button')];};
      const rootHasNoAction=!menu(list.querySelector('.asset-folder-row')).some(b=>b.textContent==='Extract Rig/Animation');
      list.querySelector('.asset-folder-expand').click();await settle();
      const row=path=>list.querySelector(`[data-asset-folder-path="${path}"]`);
      const unsupportedAction=menu(row(unsupported.path)).find(b=>b.textContent==='Extract Rig/Animation');
      unsupportedAction.click();await settle();
      const {setLocale,t}=await import('./js/i18n/index.js');
      setLocale('ja');
      const unsupportedShown=document.getElementById('rig-extract-ok').disabled&&
        document.getElementById('rig-extract-availability').textContent===t('gameExtract.unavailable')&&
        document.getElementById('rig-extract-asset').value===unsupported.path;
      document.getElementById('rig-extract-cancel').click();setLocale('en');
      const open=()=>menu(row(asset.path)).find(b=>b.textContent==='Extract Rig/Animation').click();
      const $=name=>document.getElementById('rig-extract-'+name);
      open();await settle();
      const opened=$('backdrop').classList.contains('show')&&$('query').value==='Character01'&&$('asset').value===asset.path;
      const readOnly=$('asset').readOnly&&$('game').readOnly;
      const hint=$('hint').textContent.includes('installation')&&$('hint').textContent.includes('individual archive');
      const matchingStyle=getComputedStyle($('backdrop').querySelector('.modal')).width===
        getComputedStyle(document.querySelector('#asset-extract-backdrop .modal')).width&&
        getComputedStyle($('ok')).backgroundColor===getComputedStyle(document.getElementById('asset-extract-ok')).backgroundColor;
      $('form').dispatchEvent(new Event('submit',{cancelable:true}));await settle();
      const required=calls.length===0&&!!$('error').textContent;
      $('browse').click();await settle();
      $('form').dispatchEvent(new Event('submit',{cancelable:true}));await settle();
      $('form').dispatchEvent(new Event('submit',{cancelable:true}));
      document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
      const busy=$('ok').disabled&&$('query').disabled&&$('backdrop').classList.contains('show')&&calls.length===1;
      response={status:'error',phase:'rig',current:0,total:1,error:'synthetic failure'};
      await wait(()=>!$('ok').disabled);
      const failed=$('backdrop').classList.contains('show')&&$('error').textContent==='synthetic failure'&&$('game').value==='game-folder'&&!$('progress').textContent;
      response={status:'running',phase:'convert'};
      $('ok').click();await settle();
      response={status:'running',phase:'install'};await wait(()=>$('cancel').disabled);
      document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
      const installing=$('backdrop').classList.contains('show')&&$('cancel').disabled;
      response={status:'running',phase:'convert'};await wait(()=>!$('cancel').disabled);$('cancel').click();
      await wait(()=>!$('ok').disabled);
      const cancelled=$('error').textContent==='cancelled'&&switches.length===0;
      response={status:'complete',phase:'complete',result:{bones:2,clips:3,secondary:1,skipped:0}};
      $('ok').click();await settle();
      const saved=!$('backdrop').classList.contains('show')&&switches.length===1&&
        document.getElementById('asset-folder-notice').textContent.includes('2 bones and 3 animation clips');
      open();pick=null;$('browse').click();await settle();
      const pickerCancel=$('game').value==='';
      pickResolve=true;$('browse').click();await settle();document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
      pickResolve({token:'stale',path:'stale-path'});await settle();
      const stalePicker=!$('backdrop').classList.contains('show')&&$('game').value==='';
      return {rootHasNoAction,unsupportedShown,opened,readOnly,hint,matchingStyle,required,busy,failed,installing,cancelled,saved,pickerCancel,stalePicker,calls,switches};
    }''')
    assert all(result[key] for key in (
        'rootHasNoAction', 'unsupportedShown', 'opened', 'readOnly', 'hint', 'matchingStyle',
        'required', 'busy', 'failed', 'installing', 'cancelled', 'saved', 'pickerCancel', 'stalePicker')), result
    assert result['calls'] == [['library/Character01', 'game01', 'Character01']] * 3
    assert result['switches'] == [['library/Character01', {'asset': True}]]


def test_settings_game_folders_save_and_prefill_extraction(module_page):
    result = module_page.evaluate('''async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html,'text/html').body.innerHTML;
      let folders = {WWMI:'wwmi-game'};const picks=[],clears=[];
      window.pywebview={api:{
        get_game_profiles:async()=>({games:[{id:'genshin',label:'Genshin Impact',assetType:'GIMI'},{id:'zzz',label:'Zenless Zone Zero',assetType:'ZZMI'},{id:'wuwa',label:'Wuthering Waves',assetType:'WWMI'},{id:'hsr',label:'Honkai: Star Rail',assetType:null}]}),
        get_game_extraction_support:async()=>({GIMI:{extraction:false,index:false},ZZMI:{extraction:false,index:false},WWMI:{extraction:true,index:true}}),
        get_viewer_preferences:async()=>({value:{}}),
        get_game_folders:async()=>({value:{...folders}}),
        select_game_directory:async kind=>{picks.push(kind);folders={...folders,[kind]:kind+'-new'};return {value:{...folders}};},
        clear_game_directory:async kind=>{clears.push(kind);delete folders[kind];return {value:{...folders}};},
        get_saved_game_folder:async()=>({token:'saved01',path:'wwmi-game'}),
      }};
      const {initSettingsDialog}=await import('./js/ui/settings.js');
      initSettingsDialog();
      const settle=()=>new Promise(r=>setTimeout(r,20));await settle();
      const row=kind=>document.querySelector(`.settings-game-row[data-game-kind="${kind}"]`);
      const kinds=[...document.querySelectorAll('.settings-game-row')].map(r=>r.dataset.gameKind);
      const initial=[row('WWMI').querySelector('input').value,row('GIMI').querySelector('input').value,
        row('WWMI').querySelector('.settings-game-clear').hidden,row('GIMI').querySelector('.settings-game-clear').hidden];
      row('GIMI').querySelector('.settings-game-select').click();await settle();
      const selected=row('GIMI').querySelector('input').value;
      const {setLocale,t}=await import('./js/i18n/index.js');
      setLocale('ja');
      const unsupported=row('GIMI').querySelector('.settings-game-index');
      const uniformControls=!unsupported.hidden&&unsupported.disabled&&
        document.querySelector('.settings-game-index-status[data-game-kind="GIMI"]').textContent===t('gameExtract.unavailable')&&
        row('GIMI').querySelector('input').getAttribute('aria-label')===t('settings.gameDirectoryFor',{game:'GIMI'});
      setLocale('en');
      row('WWMI').querySelector('.settings-game-clear').click();await settle();
      const cleared=row('WWMI').querySelector('input').value;
      const {initRigExtractionDialog}=await import('./js/panels/rig-extraction-dialog.js');
      const dialog=initRigExtractionDialog({onSaved(){}});
      dialog.open({path:'library/Character01',name:'Character01',asset_type:'WWMI'});await settle();
      return {kinds,initial,selected,cleared,picks,clears,uniformControls,prefilled:document.getElementById('rig-extract-game').value};
    }''')
    assert result['kinds'] == ['GIMI', 'ZZMI', 'WWMI']
    assert result['initial'] == ['wwmi-game', '', False, True]
    assert result['selected'] == 'GIMI-new' and result['cleared'] == ''
    assert result['picks'] == ['GIMI'] and result['clears'] == ['WWMI']
    assert result['uniformControls']
    assert result['prefilled'] == 'wwmi-game'


def test_settings_index_prompt_after_selecting_game_and_reused_by_index_button(module_page):
    result = module_page.evaluate("""async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html,'text/html').body.innerHTML;
      const {applyTranslations}=await import('./js/i18n/index.js');applyTranslations(document);
      let folders={},state={state:'missing',meshes:0},job={status:'running',phase:'index',current:1,total:4};
      const starts=[],cancels=[];let startResolve=null;
      window.pywebview={api:{
        get_game_profiles:async()=>({games:[{id:'genshin',label:'Genshin Impact',assetType:'GIMI'},{id:'zzz',label:'Zenless Zone Zero',assetType:'ZZMI'},{id:'wuwa',label:'Wuthering Waves',assetType:'WWMI'},{id:'hsr',label:'Honkai: Star Rail',assetType:null}]}),
        get_game_extraction_support:async()=>({GIMI:{extraction:false,index:false},ZZMI:{extraction:false,index:false},WWMI:{extraction:true,index:true}}),
        get_viewer_preferences:async()=>({value:{}}),
        get_game_folders:async()=>({value:{...folders}}),
        select_game_directory:async kind=>{folders={...folders,[kind]:kind+'-new'};return {value:{...folders}};},
        clear_game_directory:async kind=>{delete folders[kind];return {value:{...folders}};},
        get_game_index_status:async()=>state,
        start_game_index:async kind=>{starts.push(kind);if(starts.length===1)return new Promise(r=>{startResolve=r;});return {job_id:'idx01',status:'running'};},
        get_game_index_job:async()=>job,
        cancel_game_index:async()=>{cancels.push(1);job={status:'cancelled',error:'cancelled'};return {cancelled:true};},
      }};
      const {initSettingsDialog}=await import('./js/ui/settings.js');
      initSettingsDialog();
      const settle=()=>new Promise(r=>setTimeout(r,30));
      const wait=async condition=>{for(let n=0;n<200&&!condition();n++)await new Promise(r=>setTimeout(r,10));if(!condition())throw Error('UI state did not settle');};
      await settle();
      const row=kind=>document.querySelector(`.settings-game-row[data-game-kind="${kind}"]`);
      const backdrop=document.getElementById('game-index-backdrop');
      const button=row('WWMI').querySelector('.settings-game-index');
      const hiddenWithoutPath=button.hidden;
      row('GIMI').querySelector('.settings-game-select').click();await settle();
      const noPromptForOtherGames=!backdrop.classList.contains('show');
      row('WWMI').querySelector('.settings-game-select').click();await wait(()=>backdrop.classList.contains('show'));
      const status=document.querySelector('.settings-game-index-status[data-game-kind="WWMI"]');
      const prompted=!button.hidden&&status.textContent==='Not indexed';
      document.getElementById('game-index-cancel').click();await settle();
      const dismissed=!backdrop.classList.contains('show')&&starts.length===0;
      button.click();await settle();
      state={state:'ready',meshes:7};job={status:'complete',phase:'complete'};
      document.getElementById('game-index-ok').click();
      await wait(()=>!!startResolve);
      document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
      const protectedDuringStart=backdrop.classList.contains('show')&&document.getElementById('game-index-cancel').disabled;
      startResolve({job_id:'idx01',status:'running'});
      await wait(()=>!backdrop.classList.contains('show'));await settle();
      const indexed=starts.length===1&&status.textContent==='Indexed · 7 meshes';
      job={status:'running',phase:'index',current:1,total:4};
      button.click();await settle();
      document.getElementById('game-index-ok').click();
      await wait(()=>document.getElementById('game-index-progress').textContent.includes('(1/4)'));
      const {setLocale,t}=await import('./js/i18n/index.js');setLocale('ja');
      const liveTranslation=document.getElementById('game-index-progress').textContent===t('gameIndex.running')+' (1/4)';
      setLocale('en');
      document.getElementById('game-index-cancel').click();
      await wait(()=>!backdrop.classList.contains('show'));
      return {hiddenWithoutPath,noPromptForOtherGames,prompted,dismissed,indexed,protectedDuringStart,liveTranslation,routed:starts.every(kind=>kind==='WWMI'),cancelled:cancels.length===1};
    }""")
    assert all(result.values()), result


def test_settings_shows_index_controls_and_counts_by_capability(module_page):
    result = module_page.evaluate('''async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html,'text/html').body.innerHTML;
      const checks=[];
      window.pywebview={api:{
        get_game_profiles:async()=>({games:[{id:'catalog',label:'Catalog Game',assetType:'CAT'},{id:'direct',label:'Direct Game',assetType:'XMI'},{id:'zzz',label:'Zenless Zone Zero',assetType:'ZZMI'}]}),
        get_game_extraction_support:async()=>({CAT:{extraction:true,index:true},XMI:{extraction:true,index:false},ZZMI:{extraction:false,index:false}}),
        get_viewer_preferences:async()=>({value:{}}),
        get_game_folders:async()=>({value:{CAT:'catalog-game',XMI:'direct-game',ZZMI:'other-game'}}),
        get_game_index_status:async kind=>{checks.push(kind);return {state:'ready',characters:checks.length+2,meshes:8};},
      }};
      const {initSettingsDialog}=await import('./js/ui/settings.js');
      initSettingsDialog();
      const row=kind=>document.querySelector(`.settings-game-row[data-game-kind="${kind}"]`);
      const status=kind=>document.querySelector(`.settings-game-index-status[data-game-kind="${kind}"]`).textContent;
      const frame=()=>new Promise(requestAnimationFrame);
      for(let n=0;n<100&&!row('CAT');n++) await frame();
      const startup=checks.length;
      document.getElementById('settings-btn').click();
      await frame();
      const first=status('CAT');
      document.getElementById('settings-close').click();
      document.getElementById('settings-btn').click();
      await frame();
      const {setLocale,t}=await import('./js/i18n/index.js');
      setLocale('ja');
      const translated=status('XMI')===t('gameExtract.noIndexNeeded');
      setLocale('en');
      const button=row('CAT').querySelector('.settings-game-index');
      return {startup,checks,first,catalog:status('CAT'),enabled:!button.hidden&&!button.disabled,translated,direct:status('XMI'),directButtonHidden:row('XMI').querySelector('.settings-game-index').hidden,
        unsupported:status('ZZMI'),unsupportedButtonShown:!row('ZZMI').querySelector('.settings-game-index').hidden};
    }''')
    assert result == {
        'startup': 0, 'checks': ['CAT', 'CAT'], 'first': '3 characters',
        'catalog': '4 characters', 'enabled': True, 'translated': True, 'direct': 'No index',
        'directButtonHidden': True,
        'unsupported': 'Rig/animation extraction is not available for this game yet.',
        'unsupportedButtonShown': True}


def test_settings_open_during_startup_and_clear_during_index_check(module_page):
    result = module_page.evaluate("""async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html,'text/html').body.innerHTML;
      const checks=[];
      let finish;
      window.pywebview={api:{
        get_game_profiles:async()=>({games:[{id:'catalog',label:'Catalog',assetType:'CAT'}]}),
        get_game_extraction_support:async()=>({CAT:{extraction:true,index:true}}),
        get_viewer_preferences:async()=>({value:{}}),
        get_game_folders:async()=>({value:{CAT:'catalog-game'}}),
        clear_game_directory:async()=>({value:{}}),
        get_game_index_status:kind=>new Promise(resolve=>{checks.push(kind);finish=resolve;}),
      }};
      const {initSettingsDialog}=await import('./js/ui/settings.js');
      initSettingsDialog();
      const open=()=>document.getElementById('settings-btn').click();
      const frame=()=>new Promise(requestAnimationFrame);
      open();
      for(let n=0;n<100&&!finish;n++) await frame();
      document.getElementById('settings-close').click();
      open();
      document.querySelector('.settings-game-clear').click();
      await frame();
      finish({state:'ready',characters:3});
      await frame();
      return {checks,hidden:document.querySelector('.settings-game-index').hidden};
    }""")
    assert result == {'checks': ['CAT'], 'hidden': True}


def test_settings_game_default_animation_dialog_saves_and_cancels(module_page):
    result = module_page.evaluate('''async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html,'text/html').body.innerHTML;
      let defaults = {GIMI:'Idle'};const saves=[];
      window.pywebview={api:{
        get_game_profiles:async()=>({games:[{id:'genshin',label:'Genshin Impact',assetType:'GIMI',settingsFields:['default_animation']},{id:'zzz',label:'Zenless Zone Zero',assetType:'ZZMI'},{id:'wuwa',label:'Wuthering Waves',assetType:'WWMI'},{id:'hsr',label:'Honkai: Star Rail',assetType:null}]}),
        get_game_extraction_support:async()=>({GIMI:{extraction:false,index:false},ZZMI:{extraction:false,index:false},WWMI:{extraction:false,index:false}}),
        get_viewer_preferences:async()=>({value:{}}),
        get_game_folders:async()=>({value:{}}),
        get_game_default_animations:async()=>({value:{...defaults}}),
        set_game_settings:async(kind,values)=>{
          saves.push([kind,values.defaultAnimation]);defaults={...defaults,[kind]:values.defaultAnimation.trim()};
          return {value:{...defaults}};
        },
      }};
      const {initSettingsDialog}=await import('./js/ui/settings.js');
      initSettingsDialog();
      const settle=()=>new Promise(r=>setTimeout(r,20));await settle();
      const row=document.querySelector('.settings-game-row[data-game-kind="GIMI"]');
      const backdrop=document.getElementById('game-settings-backdrop');
      const input=document.getElementById('game-settings-default-animation');
      const config=row.querySelector('.settings-game-config');
      const configVisible=!config.hidden;
      const indexHidden=row.querySelector('.settings-game-index').hidden;
      config.click();await settle();
      const visible=id=>getComputedStyle(document.getElementById('game-settings-'+id+'-row')).display!=='none';
      const opened={shown:backdrop.classList.contains('show'),prefilled:input.value,
        rows:['default-animation','key','mappings'].map(visible),
        tip:document.querySelector('#game-settings-default-animation-row .help-tip').dataset.tip.includes('priority order'),
        noHint:!document.querySelector('[data-i18n="gameSettings.defaultAnimationHint"]:not(.help-tip)'),
        title:document.getElementById('game-settings-title').textContent};
      input.value='Run';
      document.getElementById('game-settings-save').click();await settle();
      const afterSave={saves:saves.map(entry=>[...entry]),closed:!backdrop.classList.contains('show')};
      config.click();await settle();
      input.value='Other';
      document.getElementById('game-settings-cancel').click();await settle();
      return {configVisible,indexHidden,opened,afterSave,
        cancelSaves:saves.length,cancelClosed:!backdrop.classList.contains('show')};
    }''')
    assert result['configVisible'] and result['indexHidden']
    assert result['opened'] == {
        'shown': True, 'prefilled': 'Idle', 'title': 'GIMI settings', 'rows': [True, False, False],
        'tip': True, 'noHint': True}
    assert result['afterSave']['saves'] == [['GIMI', 'Run']] and result['afterSave']['closed']
    assert result['cancelSaves'] == 1 and result['cancelClosed']


def test_settings_game_dialog_shows_source_settings_only_for_profiles_that_list_them(module_page):
    result = module_page.evaluate('''async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html,'text/html').body.innerHTML;
      const saves=[];
      window.pywebview={api:{
        get_game_profiles:async()=>({games:[
          {id:'genshin',label:'Genshin Impact',assetType:'GIMI',settingsFields:['default_animation']},
          {id:'source',label:'Source',assetType:'SRCMI',settingsFields:['aes_key','mappings']}]}),
        get_game_extraction_support:async()=>({}),
        get_viewer_preferences:async()=>({value:{}}),
        get_game_folders:async()=>({value:{}}),
        get_game_default_animations:async()=>({value:{}}),
        get_game_source:async()=>({key:'0xabc',mappings:{token:'saved-token',path:'saved.usmap'},folder:null}),
        select_game_mappings:async()=>({token:'picked-token',path:'picked.usmap',kind:'SRCMI'}),
        set_game_settings:async(kind,values)=>{saves.push([kind,values]);return {value:{}};},
      }};
      const {initSettingsDialog}=await import('./js/ui/settings.js');
      initSettingsDialog();
      const settle=()=>new Promise(r=>setTimeout(r,20));await settle();
      const $=id=>document.getElementById('game-settings-'+id);
      const visible=id=>getComputedStyle($(id+'-row')).display!=='none';
      const rows=()=>['default-animation','key','mappings'].map(visible);
      document.querySelector('.settings-game-row[data-game-kind="GIMI"] .settings-game-config').click();await settle();
      const plain=rows();
      $('cancel').click();await settle();
      document.querySelector('.settings-game-row[data-game-kind="SRCMI"] .settings-game-config').click();await settle();
      const source={rows:rows(),key:$('key').value,mappings:$('mappings').value};
      $('mappings-browse').click();await settle();
      $('key').value='0xdef';
      $('save').click();await settle();
      return {plain,source,picked:$('mappings').value,saves,closed:!$('backdrop').classList.contains('show')};
    }''')
    assert result['plain'] == [True, False, False]
    assert result['source'] == {'rows': [False, True, True], 'key': '0xabc', 'mappings': 'saved.usmap'}
    assert result['picked'] == 'picked.usmap' and result['closed']
    assert result['saves'] == [['SRCMI', {'aesKey': '0xdef', 'mappingsToken': 'picked-token'}]]
