// Right-dock navigation. The selected tab persists; the dock's visibility is
// hover-driven (ui/dock-autohide.js) and never part of this state.
import { LANGUAGE_CHANGED } from '../i18n/index.js';

const STORAGE_KEY = 'mod-viewer.right-dock-tab';
const VALID_TABS = Object.freeze(['controls', 'inspector', 'weight-rig']);

let selectedTab = 'controls';
let dockEnabled = false;
let ready = false;
let lastNotifiedTab = null;

function validTab(tab) {
  return VALID_TABS.includes(tab);
}

function elements() {
  return {
    tabs: Object.fromEntries(VALID_TABS.map((tab) => [tab, document.getElementById(`${tab}-tab`)])),
    panes: Object.fromEntries(VALID_TABS.map((tab) => [tab, document.getElementById(`${tab}-panel`)])),
    dock: document.getElementById('right-dock'),
  };
}

function notifyTabChange(activeTab) {
  if (activeTab === lastNotifiedTab) return;
  lastNotifiedTab = activeTab;
  window.dispatchEvent(
    new CustomEvent('mod-viewer-right-dock-tab-changed', {
      detail: { tab: activeTab, open: !!activeTab },
    }),
  );
}

function renderRightDock() {
  const { tabs, panes, dock } = elements();
  const activeTab = dockEnabled ? selectedTab : null;
  VALID_TABS.forEach((tab) => {
    const active = activeTab === tab;
    tabs[tab]?.classList.toggle('active', active);
    tabs[tab]?.setAttribute('aria-selected', String(active));
    tabs[tab]?.setAttribute('aria-expanded', String(active));
    if (panes[tab]) panes[tab].hidden = !active;
  });
  dock?.classList.toggle('ui-visible', dockEnabled);
  document.body?.classList.toggle('right-dock-visible', !!activeTab);
  notifyTabChange(activeTab);
}

export function setRightDockTab(tab, { persist = true } = {}) {
  if (!validTab(tab)) return false;
  selectedTab = tab;
  if (persist) {
    try {
      localStorage.setItem(STORAGE_KEY, tab);
    } catch {
      /* private mode */
    }
  }
  renderRightDock();
  return true;
}

export function getRightDockTab() {
  return selectedTab;
}

export function setRightDockEnabled(enabled) {
  dockEnabled = !!enabled;
  renderRightDock();
}

export function initRightDock() {
  const { tabs } = elements();
  if (!tabs.controls || !tabs.inspector || !tabs['weight-rig']) return;
  VALID_TABS.forEach((tab) => tabs[tab].addEventListener('click', () => setRightDockTab(tab)));
  if (!ready) {
    try {
      const stored = localStorage.getItem(STORAGE_KEY);
      const migrated = stored === 'weight' || stored === 'rig' ? 'weight-rig' : stored;
      if (validTab(migrated)) {
        selectedTab = migrated;
        if (migrated !== stored) localStorage.setItem(STORAGE_KEY, migrated);
      }
    } catch {
      /* private mode */
    }
    window.addEventListener(LANGUAGE_CHANGED, renderRightDock);
    ready = true;
  }
  renderRightDock();
}
