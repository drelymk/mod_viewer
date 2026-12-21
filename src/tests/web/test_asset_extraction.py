"""Asset menus and the shared extraction dialog use native-picked dump paths."""

import pytest

def test_asset_add_update_dialog_lifecycle(module_page):
    result = module_page.evaluate('''async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
      const style = document.createElement('link');
      style.rel = 'stylesheet'; style.href = './css/app.css';
      await new Promise((resolve, reject) => {style.onload = resolve; style.onerror = reject; document.head.append(style);});
      const {setGameProfiles} = await import('./js/app/game-profiles.js');
      setGameProfiles({games:[{id:'zzz',label:'Zenless Zone Zero',assetType:'ZZMI',addAssetFields:['dump_folder'],folderFields:[]}]});
      const root = {path:'library',type:'ZZMI',index:{status:'ready'}};
      const asset = {path:'library/Asset_001',name:'Asset_001',asset:true};
      const calls = [], switches = [];
      let indexed = false, finish, fail = false, partial = false;
      window.pywebview = {api:{
        get_asset_folders:async () => ({folders:[root]}),
        list_asset_subfolders:async () => ({folders:indexed ? [asset] : []}),
        select_asset_dump_folder:async () => 'capture',
        extract_asset:async (...args) => {
          calls.push(args);
          await new Promise(resolve => {finish = resolve;});
          if (indexed && !args[3] && args[1] === asset.name) return {error:'An asset or file with that name already exists.'};
          if (fail) return {error:'synthetic failure'};
          indexed = true;
          return {folders:[root],path:asset.path,warnings:[],
            extraction:{components:2,parts:3,partial,skipped:partial ? 1 : 0,unproven_candidates:2}};
        }
      }};
      const {initAssetFolderPanel} = await import('./js/panels/asset-folder-panel.js');
      initAssetFolderPanel({
        getCurrentSource:() => ({kind:'asset',path:asset.path}),
        switchAsset:async (path,entry) => {switches.push([path,entry]);return true;}
      });
      const settle = () => new Promise(resolve => setTimeout(resolve,0));
      await settle();
      const list = document.getElementById('asset-folder-list');
      const menuAction = (row, label) => {
        row.dispatchEvent(new MouseEvent('contextmenu', {bubbles:true,cancelable:true}));
        const button = [...document.querySelectorAll('.asset-folder-action-menu button')]
          .find(button => button.textContent === label && !button.parentElement.hidden);
        if (!button) throw Error('Missing menu action: ' + label);
        button.click();
      };
      const $ = id => document.getElementById('asset-extract-' + id);
      menuAction(list.querySelector('.asset-folder-row'), 'Add asset');
      const addOpened = $('backdrop').classList.contains('show');
      const noIntro = !document.getElementById('asset-extract-hint');
      const dumpHint = $('dump').getAttribute('aria-describedby') === $('dump-hint').id && $('dump-hint').textContent.includes('FrameAnalysis');
      const matchingStyle = getComputedStyle($('backdrop').querySelector('.modal')).width ===
        getComputedStyle(document.querySelector('#asset-folder-modal-backdrop .modal')).width &&
        getComputedStyle($('ok')).backgroundColor === getComputedStyle(document.getElementById('afm-save')).backgroundColor &&
        getComputedStyle($('cancel')).backgroundColor === getComputedStyle(document.getElementById('afm-cancel')).backgroundColor;
      $('name').value = 'Asset_001';
      $('form').dispatchEvent(new Event('submit', {cancelable:true}));
      await settle();
      const required = $('error').textContent.length > 0 && calls.length === 0;
      $('browse').click(); await settle();
      $('form').dispatchEvent(new Event('submit', {cancelable:true})); await settle();
      $('cancel').click(); document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}));
      $('form').dispatchEvent(new Event('submit', {cancelable:true}));
      const busy = $('ok').disabled && $('cancel').disabled && $('backdrop').classList.contains('show') && calls.length === 1;
      finish(); await settle();
      const added = !$('backdrop').classList.contains('show');
      const notice = document.getElementById('asset-folder-notice');
      const saved = notice.hidden && !notice.textContent;
      menuAction(list.querySelector('.asset-folder-row'), 'Add asset');
      $('name').value = 'Asset_001';
      $('browse').click(); await settle();
      $('ok').click(); await settle();
      finish(); await settle();
      const duplicate = $('backdrop').classList.contains('show') && !$('ok').disabled &&
        $('name').value === 'Asset_001' && $('dump').value === 'capture' &&
        $('error').textContent === 'An asset or file with that name already exists.' &&
        getComputedStyle($('error')).display !== 'none' && $('error').getBoundingClientRect().height > 0;
      $('cancel').click();
      list.querySelector('.asset-folder-expand').click(); await settle();
      const child = () => list.querySelector('[data-asset-folder-path="library/Asset_001"]');
      menuAction(child(), 'Update asset');
      const prefilled = $('name').value;
      $('browse').click(); await settle();
      fail = true;
      $('form').dispatchEvent(new Event('submit', {cancelable:true})); await settle();
      finish(); await settle();
      const failed = $('error').textContent === 'synthetic failure' && getComputedStyle($('error')).display !== 'none' && $('backdrop').classList.contains('show') && !$('ok').disabled;
      fail = false;
      partial = true;
      $('form').dispatchEvent(new Event('submit', {cancelable:true})); await settle();
      finish(); await settle();
      const partialSaved = !notice.hidden && getComputedStyle(notice).display !== 'none' &&
        notice.textContent.includes('1 resource groups skipped') && !$('backdrop').classList.contains('show');
      partial = false;
      menuAction(child(), 'Update asset');
      $('browse').click(); await settle();
      $('form').dispatchEvent(new Event('submit', {cancelable:true})); await settle();
      finish(); await settle();
      const warningCleared = notice.hidden && !notice.textContent;
      const noError = !document.getElementById('asset-folder-error').classList.contains('show');
      return {addOpened,noIntro,dumpHint,matchingStyle,duplicate,required,busy,added,saved,partialSaved,warningCleared,noError,prefilled,failed,calls,switches,
        closed:!$('backdrop').classList.contains('show'), assetRefreshed:!!child()};
    }''')
    assert all(result[key] for key in (
        'addOpened', 'noIntro', 'dumpHint', 'matchingStyle', 'duplicate', 'required', 'busy', 'added', 'saved', 'partialSaved', 'noError',
        'warningCleared', 'failed', 'closed', 'assetRefreshed'))
    assert result['prefilled'] == 'Asset_001'
    assert result['switches'] == [['library/Asset_001', {'asset': True}]] * 2
    assert result['calls'] == [
        ['library', 'Asset_001', 'capture', None],
        ['library', 'Asset_001', 'capture', None],
        ['library', 'Asset_001', 'capture', 'library/Asset_001'],
        ['library', 'Asset_001', 'capture', 'library/Asset_001'],
        ['library', 'Asset_001', 'capture', 'library/Asset_001']]


def test_dialog_fields_come_only_from_the_asset_type_profile(module_page):
    result = module_page.evaluate('''async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
      const {setGameProfiles} = await import('./js/app/game-profiles.js');
      const view = {uprightRotation: false, initialRotationYDeg: 0};
      setGameProfiles({games: [
        {id: 'dumpgame', label: 'Dump', assetType: 'DUMPMI', addAssetFields: ['dump_folder'], folderFields: [], view},
        {id: 'sourcegame', label: 'Source', assetType: 'SRCMI', addAssetFields: ['character'],
         folderFields: ['game_folder', 'aes_key', 'mappings'], view},
        {id: 'bare', label: 'Bare', assetType: 'BAREMI', view},
      ]});
      const roots = ['DUMPMI', 'SRCMI', 'BAREMI'].map(type => ({path: 'library/' + type, type, index: {status: 'ready'}}));
      window.pywebview = {api: {
        get_asset_folders: async () => ({folders: roots}),
        list_asset_subfolders: async () => ({folders: []}),
        list_game_characters: async () => ({characters: [{id: 'Hero'}], selected: 'Hero'}),
        get_game_source: async () => ({}),
      }};
      const {initAssetFolderPanel} = await import('./js/panels/asset-folder-panel.js');
      initAssetFolderPanel({getCurrentSource: () => null, switchAsset: async () => true});
      const settle = () => new Promise(resolve => setTimeout(resolve, 0));
      await settle();
      const $ = id => document.getElementById(id);
      const rows = [...document.querySelectorAll('#asset-folder-list .asset-folder-row')];
      const addAsset = {};
      for (const row of rows) {
        row.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true}));
        [...document.querySelectorAll('.asset-folder-action-menu button')]
          .find(button => button.textContent === 'Add asset' && !button.parentElement.hidden).click();
        await settle();
        addAsset[row.dataset.assetFolderPath] = ['asset-extract-dump-row', 'asset-extract-character-row'].map(id => getComputedStyle($(id)).display === 'none');
        $('asset-extract-cancel').click();
      }
      $('asset-folder-add').click();
      const folder = {};
      for (const type of ['DUMPMI', 'SRCMI', 'BAREMI']) {
        $('afm-type').value = type;
        $('afm-type').dispatchEvent(new Event('change'));
        await settle();
        folder[type] = ['afm-game-source', ...['folder', 'key', 'mappings'].map(name => 'afm-game-' + name + '-row')].map(id => getComputedStyle($(id)).display === 'none');
      }
      return {addAsset, folder};
    }''')
    assert result['addAsset'] == {
        'library/DUMPMI': [False, True], 'library/SRCMI': [True, False], 'library/BAREMI': [True, True]}
    assert result['folder'] == {
        'DUMPMI': [True, True, True, True], 'SRCMI': [False, False, False, False], 'BAREMI': [True, True, True, True]}


@pytest.mark.parametrize("manifest", [False, True])
def test_add_asset_folder_dialog_shows_a_failed_add(module_page, manifest):
    result = module_page.evaluate('''async (manifest) => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
      const style = document.createElement('link');
      style.rel = 'stylesheet'; style.href = './css/app.css';
      await new Promise((resolve, reject) => {style.onload = resolve; style.onerror = reject; document.head.append(style);});
      const {setGameProfiles} = await import('./js/app/game-profiles.js');
      setGameProfiles({games: [{id: 'src', label: 'Source', assetType: 'SRCMI', addAssetFields: ['character'],
        folderFields: ['game_folder', manifest ? 'key_manifest' : 'aes_key'],
        view: {uprightRotation: false, initialRotationYDeg: 0}}]});
      let submitted = null, prefill;
      window.pywebview = {api: {
        get_asset_folders: async () => ({folders: []}),
        list_asset_subfolders: async () => ({folders: []}),
        get_game_source: () => new Promise(resolve => { prefill = resolve; }),
        select_asset_folder: async () => 'library',
        select_game_source_folder: async () => ({token: 'grant', path: 'game', kind: 'SRCMI'}),
        select_game_key_manifest: async () => ({token: 'manifest-grant', path: 'selected-archive.json'}),
        add_asset_folder: async (_type, _path, source) => {
          submitted = source;
          return {error: 'synthetic failure'};
        },
      }};
      const {initAssetFolderPanel} = await import('./js/panels/asset-folder-panel.js');
      initAssetFolderPanel({getCurrentSource: () => null, switchAsset: async () => true});
      const $ = id => document.getElementById(id);
      const settle = () => new Promise(resolve => setTimeout(resolve, 0));
      await settle();
      $('asset-folder-add').click();
      await settle();
      $('afm-browse').click();
      $('afm-game-browse').click();
      await settle();
      if (manifest) $('afm-game-key-manifest-browse').click();
      else {
        $('afm-game-key').value = '0x' + '11'.repeat(32);
        $('afm-game-key').dispatchEvent(new Event('input'));
      }
      await settle();
      prefill({folder: {token: 'old', path: 'previous'}, key: 'old', keyManifest: manifest ? {token: 'old'} : null});
      await settle();
      $('afm-form').requestSubmit();
      await settle();
      const error = $('afm-error');
      return [submitted?.folder, submitted?.key, error.textContent, getComputedStyle(error).display,
              $('asset-folder-modal-backdrop').classList.contains('show'),
              $('afm-game-key-row').hidden, submitted?.key === null,
              submitted?.keyManifest ?? null, $('afm-game-key-manifest').value];
    }''', manifest)
    assert result == ['grant', None if manifest else '0x' + '11' * 32, 'synthetic failure', 'block', True, manifest, manifest,
                      'manifest-grant' if manifest else None, 'selected-archive.json' if manifest else '']


def test_game_settings_browses_for_a_replacement_key_manifest(module_page):
    result = module_page.evaluate('''async () => {
      const html = await (await fetch('./index.html')).text();
      document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
      const {setGameProfiles} = await import('./js/app/game-profiles.js');
      setGameProfiles({games: [{id: 'src', label: 'Source', assetType: 'SRCMI',
        settingsFields: ['key_manifest'], view: {uprightRotation: false, initialRotationYDeg: 0}}]});
      let submitted = null;
      window.pywebview = {api: {
        get_game_source: async () => ({keyManifest: {token: 'previous', path: 'previous.json'}}),
        select_game_key_manifest: async () => ({token: 'replacement', path: 'selected-archive.json'}),
        set_game_settings: async (kind, settings) => {
          submitted = [kind, settings];
          return {value: {}};
        },
      }};
      const {initGameSettingsDialog} = await import('./js/panels/game-settings-dialog.js');
      const dialog = initGameSettingsDialog();
      const $ = id => document.getElementById('game-settings-' + id);
      const settle = () => new Promise(resolve => setTimeout(resolve, 0));
      dialog.open('SRCMI', '');
      await settle();
      const field = $('key-manifest');
      const initial = [field.value, field.readOnly, $('key-row').hidden];
      $('key-manifest-browse').click();
      await settle();
      $('save').click();
      await settle();
      return {initial, selected: field.value, submitted, closed: !$('backdrop').classList.contains('show')};
    }''')
    assert result == {
        "initial": ["previous.json", True, True],
        "selected": "selected-archive.json",
        "submitted": ["SRCMI", {"keyManifestToken": "replacement"}],
        "closed": True,
    }
