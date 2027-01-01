// Resizable docks and bottom clearance. Dock visibility lives in dock-autohide.js.

import { FULLSCREEN_CHANGED } from './fullscreen.js';
import { LANGUAGE_CHANGED } from '../i18n/index.js';

const DOCK_WIDTHS = Object.freeze({
  left: { min: 270, max: 690, fallback: 338, preference: 'leftDockWidth', dock: 'left-dock' },
  right: { min: 260, max: 640, fallback: 316, preference: 'rightDockWidth', dock: 'right-dock' },
});
const KEY_STEP = 16;
const CLEARANCE_OVERLAYS = ['tool-panel', 'animation-playback'];

let layoutFrame = 0;
let widthChangeHandler = () => {};

const $ = (id) => document.getElementById(id);

/** Mirrors the CSS max-width cap so drags and aria values match the rendered width. */
function maxWidth(side) {
  const spec = DOCK_WIDTHS[side];
  return Math.min(spec.max, Math.max(spec.min, Math.floor(window.innerWidth / 2 - (side === 'left' ? 36 : 24))));
}

function clampWidth(side, value) {
  return Math.min(maxWidth(side), Math.max(DOCK_WIDTHS[side].min, Math.round(value)));
}

function currentWidth(side) {
  // offsetWidth is the layout width, unaffected by the auto-hide transform.
  return $(DOCK_WIDTHS[side].dock).offsetWidth || DOCK_WIDTHS[side].fallback;
}

function syncResizerAria(side) {
  const resizer = $(`${side}-dock-resizer`);
  resizer.setAttribute('aria-valuemin', String(DOCK_WIDTHS[side].min));
  resizer.setAttribute('aria-valuemax', String(maxWidth(side)));
  resizer.setAttribute('aria-valuenow', String(currentWidth(side)));
}

function scheduleLayout() {
  if (layoutFrame) return;
  layoutFrame = requestAnimationFrame(() => {
    layoutFrame = 0;
    updateClearance();
  });
}

/** Stop each dock above the bottom overlays it horizontally overlaps. */
function updateClearance() {
  // The toolbar slides while it auto-hides; its layout top (offsetTop) keeps clearance state-independent.
  const overlays = CLEARANCE_OVERLAYS.map((id) => {
    const element = $(id);
    const rect = element.getBoundingClientRect();
    return { left: rect.left, right: rect.right, top: element.offsetTop, shown: rect.width > 0 && rect.height > 0 };
  }).filter((overlay) => overlay.shown);
  const rootStyle = getComputedStyle(document.documentElement);
  const footerHeight = parseFloat(rootStyle.getPropertyValue('--footer-height')) || 0;
  const dockGap = parseFloat(rootStyle.getPropertyValue('--dock-gap')) || 0;
  const leftDock = $('left-dock');
  const rightDock = $('right-dock');
  // The environment strip stays centered and scrolls within the space clear of both docks.
  const sideClearance =
    Math.max(
      leftDock.offsetWidth ? leftDock.offsetLeft + leftDock.offsetWidth : 0,
      rightDock.offsetWidth ? window.innerWidth - rightDock.offsetLeft : 0,
    ) + 8;
  document.documentElement.style.setProperty('--environment-side-clearance', `${sideClearance}px`);
  const environment = $('environment-panel');
  const style = getComputedStyle(environment);
  const tabs = [...environment.children];
  const stripWidth =
    tabs.reduce((total, tab) => total + tab.offsetWidth, 0) +
    Math.max(0, tabs.length - 1) * (parseFloat(style.columnGap) || 0) +
    (parseFloat(style.paddingLeft) || 0) +
    (parseFloat(style.paddingRight) || 0) +
    2;
  document.documentElement.classList.toggle(
    'environment-above-docks',
    window.innerWidth - 2 * sideClearance < Math.max(180, stripWidth),
  );
  const baseBottom = window.innerHeight - footerHeight - dockGap + 4;
  for (const side of ['left', 'right']) {
    // Layout box (offset*), not getBoundingClientRect: a tucked-away dock is transformed off its place.
    const dock = $(DOCK_WIDTHS[side].dock);
    const dockLeft = dock.offsetLeft;
    const dockRight = dockLeft + dock.offsetWidth;
    let clearance = 0;
    if (dock.offsetWidth > 0) {
      for (const overlay of overlays) {
        if (overlay.left < dockRight && overlay.right > dockLeft) {
          clearance = Math.max(clearance, baseBottom - (overlay.top - 8));
        }
      }
    }
    document.documentElement.style.setProperty(`--${side}-dock-clearance`, `${Math.ceil(clearance)}px`);
  }
}

/** Apply a saved or dragged width; the CSS max-width still caps it to the window. */
export function setDockWidth(side, value) {
  const spec = DOCK_WIDTHS[side];
  const width = Math.round(Math.min(spec.max, Math.max(spec.min, value)));
  document.documentElement.style.setProperty(`--${side}-dock-width`, `${width}px`);
  syncResizerAria(side);
  scheduleLayout();
  return width;
}

function bindResizer(side) {
  const spec = DOCK_WIDTHS[side];
  const resizer = $(`${side}-dock-resizer`);
  const commit = (width) => {
    setDockWidth(side, width);
    widthChangeHandler(spec.preference, width);
  };
  let dragWidth = null;

  resizer.addEventListener('pointerdown', (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    resizer.setPointerCapture(event.pointerId);
    resizer.classList.add('dragging');
    document.body.classList.add('dock-resizing');
    dragWidth = currentWidth(side);
  });
  resizer.addEventListener('pointermove', (event) => {
    if (dragWidth === null) return;
    const dock = $(spec.dock);
    dragWidth = clampWidth(
      side,
      side === 'left' ? event.clientX - dock.offsetLeft : dock.offsetLeft + dock.offsetWidth - event.clientX,
    );
    setDockWidth(side, dragWidth);
  });
  // Fires for pointerup and pointercancel while captured; persist once per drag.
  resizer.addEventListener('lostpointercapture', () => {
    if (dragWidth === null) return;
    resizer.classList.remove('dragging');
    document.body.classList.remove('dock-resizing');
    commit(dragWidth);
    dragWidth = null;
  });
  resizer.addEventListener('dblclick', () => commit(spec.fallback));
  resizer.addEventListener('keydown', (event) => {
    let target;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      const grows = (event.key === 'ArrowRight') === (side === 'left');
      target = currentWidth(side) + (grows ? KEY_STEP : -KEY_STEP);
    } else if (event.key === 'Home') {
      target = spec.min;
    } else if (event.key === 'End') {
      target = maxWidth(side);
    } else {
      return;
    }
    event.preventDefault();
    commit(clampWidth(side, target));
  });
}

export function initDockLayout({ onWidthChange }) {
  widthChangeHandler = onWidthChange;
  bindResizer('left');
  bindResizer('right');
  window.addEventListener('resize', () => {
    syncResizerAria('left');
    syncResizerAria('right');
    scheduleLayout();
  });
  // The footer's layout space changes with fullscreen, which moves the clearance baseline.
  window.addEventListener(FULLSCREEN_CHANGED, scheduleLayout);
  window.addEventListener(LANGUAGE_CHANGED, scheduleLayout);
  // Observing also delivers an initial callback, which computes the first clearance.
  const observer = new ResizeObserver(scheduleLayout);
  for (const id of [...CLEARANCE_OVERLAYS, 'left-dock', 'right-dock', 'environment-panel']) observer.observe($(id));
  syncResizerAria('left');
  syncResizerAria('right');
}
