// Startup prompt for a newer release. Python finds it and acts on the choice;
// the page only shows the localized dialog and never supplies a URL or version.

import { bridgeReady } from './bridge.js';
import { t } from '../i18n/index.js';
import { choiceDialog } from '../ui/dialogs.js';

export async function checkForUpdate() {
  try {
    const api = await bridgeReady();
    const update = await api.check_for_update?.();
    if (!update) return;
    const choice = await choiceDialog(t('update.message', { tag: update.tag, current: update.current }), {
      okKey: 'update.open',
      extraKey: 'update.skip',
      cancelKey: 'update.later',
    });
    if (choice === 'ok') await api.open_update_page();
    else if (choice === 'extra') await api.skip_update_version();
  } catch (error) {
    console.debug('Update check failed:', error);
  }
}
