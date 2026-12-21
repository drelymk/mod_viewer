// In-game menu controls with staged removal of their authored INI menu.

import { refreshAll, setToggleValue, getToggleValue } from '../mesh/visibility.js';
import { registerViewSync, syncView } from '../scene/view-sync.js';
import { buildSourceSection, groupKeysBySource, usesSourceSections } from '../ui/panel-utils.js';
import { createIcon } from '../ui/ui-icons.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';
import { compareValues } from '../editing/conditions.js';
import { renderDDSPreview } from '../textures/dds-preview.js';

/** Pause after the last slider movement before a shape change is applied. */
const SHAPE_SLIDER_SETTLE_MS = 150;

/** Variable names carry a "source::" prefix in multi-ini folders. */
function displayName(variable) {
  return variable.split('::').pop();
}

/** True if one of a slot's mutual-exclusion rules should fire, given the
 * value its variable holds right now. */
function guardHolds(when) {
  if (!when) return true;
  const cur = getToggleValue(when.var);
  if (cur === undefined) return false;
  return compareValues(cur, when.op, when.value);
}

let imageObserver = null;
let imageGeneration = 0;

function loadMenuImage(image) {
  const url = image.dataset.menuSrc;
  delete image.dataset.menuSrc;
  if (!url || !image.isConnected) return;
  if (image.tagName === 'CANVAS') {
    const generation = imageGeneration;
    void renderDDSPreview(image, url, () => image.isConnected && generation === imageGeneration).catch(() => {
      if (image.isConnected && generation === imageGeneration) image.dispatchEvent(new Event('error'));
    });
  } else image.src = url;
}

function createMenuImage(url, name) {
  const nativeDDS = /\.dds(?:[?#]|$)/i.test(url);
  const image = document.createElement(nativeDDS ? 'canvas' : 'img');
  if (nativeDDS) {
    image.setAttribute('role', 'img');
    image.setAttribute('aria-label', name);
  } else {
    image.alt = name;
    image.loading = 'lazy';
    image.decoding = 'async';
  }
  return image;
}

function queueMenuImage(image, url) {
  image.dataset.menuSrc = url;
  if (!imageObserver) {
    queueMicrotask(() => loadMenuImage(image));
    return;
  }
  imageObserver.observe(image);
}

function buildMenuItem(info) {
  const cycles = info.cycles || [info];
  const valueLabel = () => cycles.map((cycle) => getToggleValue(cycle.var)).join(', ');
  const item = document.createElement('div');
  item.className = 'menu-item';

  const btn = document.createElement('button');
  btn.className = 'toggle-cycle-btn';
  btn.appendChild(createIcon('cycle'));
  const syncLabel = () => {
    btn.dataset.tip = t('menu.cycle', {
      variable: displayName(info.var),
      slot: info.slot,
    });
    btn.setAttribute('aria-label', btn.dataset.tip);
  };
  syncLabel();
  if (info.image) {
    btn.classList.add('menu-image-btn');
    const img = createMenuImage(info.image, info.name);
    img.addEventListener('error', () => btn.replaceChildren(createIcon('cycle')));
    queueMenuImage(img, info.image);
    btn.replaceChildren(img);
  }

  const nameSpan = document.createElement('span');
  nameSpan.className = 'menu-name';
  nameSpan.textContent = info.name;

  const valSpan = document.createElement('span');
  valSpan.className = 'menu-value';
  valSpan.textContent = valueLabel();

  btn.addEventListener('click', () => {
    for (const cycle of cycles) {
      const idx = cycle.values.indexOf(getToggleValue(cycle.var));
      setToggleValue(cycle.var, cycle.values[(idx + 1) % cycle.values.length]);
    }
    // The game applies these right after the click, in source order, so a
    // later rule sees what an earlier one wrote.
    for (const e of info.effects || []) {
      if (guardHolds(e.when)) setToggleValue(e.var, e.value);
    }
    refreshAll();
  });

  item.append(btn, nameSpan, valSpan);
  return {
    item,
    sync: () => {
      syncLabel();
      valSpan.textContent = valueLabel();
    },
  };
}

function buildShapeSlider(info) {
  const item = document.createElement('div');
  item.className = 'menu-item menu-slider-item';
  const nameSpan = document.createElement('span');
  nameSpan.className = 'menu-name';
  nameSpan.textContent = info.name;
  if (info.image) {
    const img = createMenuImage(info.image, info.name);
    img.className = 'menu-slider-image';
    img.addEventListener('error', () => img.remove());
    queueMenuImage(img, info.image);
    item.appendChild(img);
  }
  const input = document.createElement('input');
  input.type = 'range';
  input.className = 'menu-slider';
  input.min = info.min;
  input.max = info.max;
  input.step = info.step;
  input.value = getToggleValue(info.var) ?? info.default;
  const valSpan = document.createElement('span');
  valSpan.className = 'menu-value';
  valSpan.textContent = Number(input.value).toFixed(2);
  // A shape change rebuilds the deformed mesh, so applying every step of a drag
  // stalls the UI. Show the value at once, apply it once the slider settles,
  // and apply immediately when the drag is released.
  let settleTimer = null;
  const applyValue = () => {
    if (settleTimer === null) return;
    clearTimeout(settleTimer);
    settleTimer = null;
    if (!item.isConnected) return;
    setToggleValue(info.var, input.value);
    refreshAll();
  };
  input.addEventListener('input', () => {
    valSpan.textContent = Number(input.value).toFixed(2);
    clearTimeout(settleTimer);
    settleTimer = setTimeout(applyValue, SHAPE_SLIDER_SETTLE_MS);
  });
  input.addEventListener('change', applyValue);
  item.append(nameSpan, input, valSpan);
  return {
    item,
    sync: () => {
      // Keep the user's in-flight value instead of resetting it to the applied one.
      if (settleTimer !== null) return;
      const value = getToggleValue(info.var);
      if (value === undefined) return;
      input.value = value;
      valSpan.textContent = Number(input.value).toFixed(2);
    },
  };
}

// Cycling one slot can change another slot's variable via a mutual-exclusion
// rule, so every displayed value is re-read after any click.
let syncers = [];
export function refreshMenuValues() {
  syncView('menu-panel');
}

window.addEventListener(LANGUAGE_CHANGED, refreshMenuValues);

/**
 * Build the panel from the structured controls.menu model. Hidden entirely when the
 * mod has no clickable menu, which is the common case.
 */
export function buildMenuPanel(menu, ctx = {}) {
  const deleteGeneration = imageGeneration + 1;
  const deleteButton = document.getElementById('menu-delete-btn');
  if (deleteButton) {
    deleteButton.hidden =
      !ctx.modPath || ctx.readOnly || !Object.values(menu || {}).some((info) => info.kind !== 'shape_slider');
    deleteButton.disabled = false;
    deleteButton.onclick = async (event) => {
      event.stopPropagation();
      if (deleteButton.disabled) return;
      deleteButton.disabled = true;
      const { alertDialog, confirmDialog } = await import('../ui/dialogs.js');
      try {
        if (deleteGeneration !== imageGeneration) return;
        if (!(await confirmDialog(t('menu.deleteConfirm'))) || deleteGeneration !== imageGeneration) return;
        const result = await window.pywebview.api.delete_menu_toggles(ctx.modPath);
        if (deleteGeneration !== imageGeneration) return;
        if (result.error) return await alertDialog(t('menu.deleteError', { detail: result.error }));
        if (deleteGeneration === imageGeneration) await ctx.onChange?.({ type: 'delete' });
      } catch (error) {
        await alertDialog(t('menu.deleteError', { detail: error.message || String(error) }));
      } finally {
        if (deleteGeneration === imageGeneration) deleteButton.disabled = false;
      }
    };
  }
  const list = document.getElementById('menu-list');
  const panel = document.getElementById('menu-panel');
  imageObserver?.disconnect();
  imageGeneration += 1;
  imageObserver =
    typeof IntersectionObserver === 'function'
      ? new IntersectionObserver(
          (entries, observer) => {
            for (const entry of entries) {
              if (!entry.isIntersecting) continue;
              loadMenuImage(entry.target);
              observer.unobserve(entry.target);
            }
          },
          { rootMargin: '80px' },
        )
      : null;
  list.innerHTML = '';
  syncers = [];
  registerViewSync('menu-panel', () => {
    syncers.forEach((sync) => sync());
  });

  const keys = Object.keys(menu || {});
  if (!keys.length) {
    panel.style.display = 'none';
    return;
  }
  panel.style.display = 'block';

  // Register every menu variable before the first refresh. Derived [Present]
  // rules often depend on several sibling controls; refreshing while the list
  // is only half-built makes uninitialized clauses fail open and can latch the
  // wrong branch outputs (notably WWMI qipao combinations).
  for (const key of keys) {
    const info = menu[key];
    for (const cycle of info.cycles || [info]) {
      if (getToggleValue(cycle.var) === undefined) {
        setToggleValue(cycle.var, String(cycle.default));
      }
    }
  }

  const bySource = groupKeysBySource(menu, keys);
  const sources = Object.keys(bySource);
  const multiSource = usesSourceSections(bySource);

  for (const src of sources) {
    const container = multiSource && src ? buildSourceSection(src, list) : list;
    for (const key of bySource[src]) {
      const { item, sync } = menu[key].kind === 'shape_slider' ? buildShapeSlider(menu[key]) : buildMenuItem(menu[key]);
      syncers.push(sync);
      container.appendChild(item);
    }
  }
}
