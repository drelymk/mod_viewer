// Optional auto-hide for the left dock, right dock, the top environment tabs and the bottom toolbar group
// (toolbar plus animation playback), controlled by the "Hide panels" toggle; fullscreen always auto-hides.
// Docked (the default), every panel stays open. Auto-hiding, each group pops out while the pointer is over
// the area it occupies when shown and tucks away shortly after the pointer leaves. In fullscreen the
// header and footer join in, revealed by a thin strip on their screen edge, each paired with the panel
// next to it: the header with the environment tabs, the footer with the toolbar. A pair shows and hides
// together. Only the toggle is persisted; panel visibility is transient UI state, never part of mod
// state or layout.

import { FULLSCREEN_CHANGED, isFullscreen } from './fullscreen.js';

const HIDE_DELAY_MS = 350;
const REVEALED = 'dock-revealed';

const $ = (id) => document.getElementById(id);

// The "Hide panels" toggle (saved as the `panelAutoHide` viewer preference). Off, the panels stay docked
// open; on, they auto-hide. Fullscreen always auto-hides, whatever the toggle says.
export const PANEL_AUTOHIDE_CHANGED = 'mod-viewer-panel-autohide-change';
let panelAutoHide = false;
const autoHiding = () => panelAutoHide || isFullscreen();

function syncToggleButton() {
  const button = $('panel-autohide-btn');
  if (!button) return;
  button.classList.toggle('active', panelAutoHide);
  button.setAttribute('aria-pressed', String(panelAutoHide));
}

/** Apply the toggle; returns the state that took effect. */
export function setPanelAutoHide(enabled) {
  const value = enabled === true;
  if (value !== panelAutoHide) {
    panelAutoHide = value;
    syncToggleButton();
    window.dispatchEvent(new Event(PANEL_AUTOHIDE_CHANGED));
  }
  return panelAutoHide;
}

// Menus and popovers live outside their panel, so the pointer entering one must not hide the panel.
const contextMenuOpen = () => !!document.querySelector('.mesh-context-menu:not([hidden])');
const toolPopoverOpen = () =>
  !!document.querySelector(
    '.tool-popover:not([hidden]), #animation-picker:not([hidden]), #tool-panel [aria-expanded="true"]',
  );

const headerMenuOpen = () => !!document.querySelector('#toolbar [aria-expanded="true"]');

// `pair` links groups in fullscreen: touching one shows them all and they hide once none is held.
// `bar` groups are the fullscreen header/footer: their zone is just the edge strip.
// `edge` stretches the area to that screen edge (docks: full height between header and footer);
// `centered` marks panels positioned with left: 50% and translateX(-50%).
const GROUPS = [
  { members: ['left-dock'], hotzone: 'left-dock-hotzone', edge: 'left', pinned: contextMenuOpen },
  { members: ['right-dock'], hotzone: 'right-dock-hotzone', edge: 'right', pinned: contextMenuOpen },
  {
    members: ['tool-panel', 'animation-playback'],
    hotzone: 'tool-panel-hotzone',
    edge: 'bottom',
    centered: true,
    pair: 'bottom',
    pinned: toolPopoverOpen,
  },
  {
    members: ['environment-panel'],
    hotzone: 'environment-panel-hotzone',
    edge: 'top',
    centered: true,
    pair: 'top',
    pinned: () => false,
  },
  { members: ['toolbar'], hotzone: 'toolbar-hotzone', bar: true, pair: 'top', pinned: headerMenuOpen },
  { members: ['footer'], hotzone: 'footer-hotzone', bar: true, pair: 'bottom', pinned: () => false },
];

const isDisplayed = (element) => element.offsetWidth > 0 && element.offsetHeight > 0;

/** Layout box of a panel, unaffected by its auto-hide transform. */
function layoutBox(element, centered) {
  const left = centered ? (window.innerWidth - element.offsetWidth) / 2 : element.offsetLeft;
  return {
    left,
    top: element.offsetTop,
    right: left + element.offsetWidth,
    bottom: element.offsetTop + element.offsetHeight,
  };
}

function bindGroup({ members, hotzone, edge, centered = false, bar = false, pair = '', pinned }, groups) {
  const panels = members.map($);
  const zone = $(hotzone);
  let timer = 0;
  let pressed = false;

  // Keyboard focus and held buttons (sliders, drags that leave the panel) also keep it open.
  const ownHolding = () =>
    pressed ||
    zone.matches(':hover') ||
    panels.some((panel) => panel.matches(':hover') || !!panel.querySelector(':focus-visible')) ||
    pinned();
  // In fullscreen a pair of groups shows together and stays while either is held.
  const linked = () => (isFullscreen() && pair ? groups.filter((peer) => peer.pair === pair) : [group]);
  const holding = () => linked().some((peer) => peer.ownHolding());
  const isRevealed = () => panels[0].classList.contains(REVEALED);
  const cancel = () => {
    clearTimeout(timer);
    timer = 0;
  };
  const setRevealed = (value) => {
    for (const panel of panels) panel.classList.toggle(REVEALED, value);
    zone.classList.toggle('engaged', value);
  };
  const show = () => {
    cancel();
    setRevealed(true);
  };
  const reveal = () => {
    for (const peer of linked()) peer.show();
  };
  const settle = () => {
    // Docked panels never hide (the bars only exist as groups in fullscreen, where autoHiding holds).
    if (!isRevealed() || holding() || !autoHiding()) {
      cancel();
      return;
    }
    // A pending hide keeps its deadline: repeated refreshes must not postpone it.
    timer ||= setTimeout(() => {
      timer = 0;
      if (holding()) return;
      for (const peer of linked()) peer.hide();
    }, HIDE_DELAY_MS);
  };
  // Hovering while a button is held (viewport orbit, box select) must not pop a panel up.
  const revealOnHover = (event) => {
    if (!event.buttons) reveal();
  };

  zone.addEventListener('pointerenter', revealOnHover);
  zone.addEventListener('pointerleave', settle);
  for (const panel of panels) {
    panel.addEventListener('pointerenter', revealOnHover);
    panel.addEventListener('pointerleave', settle);
    panel.addEventListener('pointerdown', () => {
      pressed = true;
    });
    panel.addEventListener('focusin', reveal);
    panel.addEventListener('focusout', settle);
  }
  const release = () => {
    if (!pressed) return;
    pressed = false;
    settle();
  };
  window.addEventListener('pointerup', release, true);
  window.addEventListener('pointercancel', release, true);

  /** Cover the area the displayed panels take when shown (hot zones are absent while none is displayed). */
  const syncZone = () => {
    if (bar) {
      const unavailable = !isFullscreen();
      if (zone.hidden !== unavailable) zone.hidden = unavailable;
      // Leaving fullscreen must not carry a revealed bar into the next time.
      if (unavailable && isRevealed()) {
        cancel();
        setRevealed(false);
      }
      return;
    }
    if (!autoHiding()) {
      // Docked: keep the panel open and drop the hot zone and its handle.
      if (!isRevealed()) {
        cancel();
        setRevealed(true);
      }
      if (!zone.hidden) zone.hidden = true;
      return;
    }
    const boxes = panels.filter(isDisplayed).map((panel) => layoutBox(panel, centered));
    const unavailable = boxes.length === 0;
    // Assign only on change: every attribute write queues a mutation that would re-run this.
    if (zone.hidden !== unavailable) zone.hidden = unavailable;
    if (unavailable) return;
    const area = {
      left: Math.min(...boxes.map((box) => box.left)),
      top: Math.min(...boxes.map((box) => box.top)),
      right: Math.max(...boxes.map((box) => box.right)),
      bottom: Math.max(...boxes.map((box) => box.bottom)),
    };
    const rootStyle = getComputedStyle(document.documentElement);
    // The space the footer takes from the layout (none while it auto-hides in fullscreen).
    const footerHeight = parseFloat(rootStyle.getPropertyValue('--footer-height')) || 0;
    if (edge === 'bottom') area.bottom = window.innerHeight - footerHeight;
    else if (edge === 'top') area.top = parseFloat(rootStyle.getPropertyValue('--toolbar-height')) || 0;
    else {
      // A dock's zone spans the whole space between header and footer, so a short panel is as easy to reach.
      area.top = parseFloat(rootStyle.getPropertyValue('--toolbar-height')) || 0;
      area.bottom = window.innerHeight - footerHeight;
      if (edge === 'left') area.left = 0;
      else area.right = window.innerWidth;
    }
    const { style } = zone;
    style.left = `${area.left}px`;
    style.top = `${area.top}px`;
    style.width = `${area.right - area.left}px`;
    style.height = `${area.bottom - area.top}px`;
  };

  const hide = () => {
    cancel();
    setRevealed(false);
  };
  const group = { pair, panels, settle, syncZone, ownHolding, show, hide };
  groups.push(group);
  return group;
}

export function initDockAutoHide({ onChange = () => {} } = {}) {
  const groups = [];
  $('panel-autohide-btn')?.addEventListener('click', () => {
    onChange('panelAutoHide', setPanelAutoHide(!panelAutoHide));
  });
  syncToggleButton();
  for (const spec of GROUPS) bindGroup(spec, groups);
  let frame = 0;
  const refresh = () => {
    frame = 0;
    for (const group of groups) {
      group.syncZone();
      group.settle();
    }
  };
  const schedule = () => {
    if (!frame) frame = requestAnimationFrame(refresh);
  };
  // Menu/popover visibility changes through these attributes; a panel shown, hidden or
  // resized (including display: none) reaches the ResizeObserver.
  new MutationObserver(schedule).observe(document.body, {
    subtree: true,
    attributes: true,
    attributeFilter: ['hidden', 'aria-expanded'],
  });
  const resize = new ResizeObserver(schedule);
  for (const { panels } of groups) for (const panel of panels) resize.observe(panel);
  window.addEventListener('resize', schedule);
  window.addEventListener(FULLSCREEN_CHANGED, schedule);
  window.addEventListener(PANEL_AUTOHIDE_CHANGED, schedule);
  refresh();
}
