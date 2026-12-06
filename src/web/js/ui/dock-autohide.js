// Auto-hide for the left dock, right dock and the bottom toolbar group (toolbar plus animation
// playback). Each group pops out while the pointer is over the area it occupies when shown and
// tucks away shortly after the pointer leaves. Visibility is transient UI state: never persisted,
// never part of mod state or layout.

const HIDE_DELAY_MS = 350;
const REVEALED = 'dock-revealed';

const $ = (id) => document.getElementById(id);

// Menus and popovers live outside their panel, so the pointer entering one must not hide the panel.
const contextMenuOpen = () => !!document.querySelector('.mesh-context-menu:not([hidden])');
const toolPopoverOpen = () =>
  !!document.querySelector(
    '.tool-popover:not([hidden]), #animation-picker:not([hidden]), #tool-panel [aria-expanded="true"]',
  );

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
    pinned: toolPopoverOpen,
  },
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

function bindGroup({ members, hotzone, edge, centered = false, pinned }) {
  const panels = members.map($);
  const zone = $(hotzone);
  let timer = 0;
  let pressed = false;

  // Keyboard focus and held buttons (sliders, drags that leave the panel) also keep it open.
  const holding = () =>
    pressed ||
    zone.matches(':hover') ||
    panels.some((panel) => panel.matches(':hover') || !!panel.querySelector(':focus-visible')) ||
    pinned();
  const isRevealed = () => panels[0].classList.contains(REVEALED);
  const cancel = () => {
    clearTimeout(timer);
    timer = 0;
  };
  const setRevealed = (value) => {
    for (const panel of panels) panel.classList.toggle(REVEALED, value);
    zone.classList.toggle('engaged', value);
  };
  const reveal = () => {
    cancel();
    setRevealed(true);
  };
  const settle = () => {
    if (!isRevealed() || holding()) {
      cancel();
      return;
    }
    // A pending hide keeps its deadline: repeated refreshes must not postpone it.
    timer ||= setTimeout(() => {
      timer = 0;
      if (!holding()) setRevealed(false);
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
    const footerHeight = $('footer')?.offsetHeight || 0;
    if (edge === 'bottom') area.bottom = window.innerHeight - footerHeight;
    else {
      // A dock's zone spans the whole space between header and footer, so a short panel is as easy to reach.
      area.top = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--toolbar-height')) || 0;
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

  return { panels, settle, syncZone };
}

export function initDockAutoHide() {
  const groups = GROUPS.map(bindGroup);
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
  // Menu/popover visibility changes through these attributes; dock availability through the panel's class.
  new MutationObserver(schedule).observe(document.body, {
    subtree: true,
    attributes: true,
    attributeFilter: ['hidden', 'aria-expanded'],
  });
  const availability = new MutationObserver(schedule);
  const resize = new ResizeObserver(schedule);
  for (const { panels } of groups) {
    for (const panel of panels) {
      availability.observe(panel, { attributes: true, attributeFilter: ['class'] });
      resize.observe(panel);
    }
  }
  window.addEventListener('resize', schedule);
  refresh();
}
