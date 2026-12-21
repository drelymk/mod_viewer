// Each dialog load owns its grants. Late picker and prefill responses must not replace newer choices.
import { bridgeReady } from '../app/bridge.js';

export function bindGameSource(inputs, showError) {
  let current;
  const pickers = [
    ['mappings', inputs.mappings, inputs.mappingsBrowse, 'select_game_mappings'],
    ['keyManifest', inputs.keyManifest, inputs.keyManifestBrowse, 'select_game_key_manifest'],
  ];
  if (inputs.browse) pickers.push(['folder', inputs.path, inputs.browse, 'select_game_source_folder']);

  for (const [name, input, button, method] of pickers) {
    button.addEventListener('click', async () => {
      const source = current;
      try {
        const grant = await (await bridgeReady())[method](source.kind);
        if (source !== current || !grant) return;
        if (grant.error) return showError(grant.error);
        source[name] = grant;
        input.value = grant.path;
      } catch (error) {
        if (source === current) showError(error.message);
      }
    });
  }

  async function prefill(source) {
    try {
      const saved = await (await bridgeReady()).get_game_source(source.kind);
      if (source !== current || !saved) return;
      if (saved.error) return showError(saved.error);
      if (!source.keyEdited) inputs.key.value = saved.key || '';
      for (const [name, input] of pickers) {
        source[name] ||= saved[name];
        input.value = source[name]?.path || '';
      }
    } catch (error) {
      if (source === current) showError(error.message);
    }
  }

  inputs.key.addEventListener('input', () => {
    current.keyEdited = true;
  });
  return (kind, fields) => {
    current = { kind };
    inputs.key.value = '';
    for (const [, input] of pickers) input.value = '';
    if (fields.has('game_folder') || fields.has('aes_key') || fields.has('mappings') || fields.has('key_manifest')) {
      void prefill(current);
    }
    return current;
  };
}
