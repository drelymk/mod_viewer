// One logical PRESENT cycle, authored atomically across every eligible INI.

import { getToggleValue, refreshAll, setToggleValue } from '../mesh/visibility.js';
import { alertDialog, confirmDialog, inputConfirmDialog } from '../ui/dialogs.js';
import { openPresentModal, presentSnapshots } from '../editing/present-modal.js';
import { registerViewSync } from '../scene/view-sync.js';
import { createIcon } from '../ui/ui-icons.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';

const $ = (id) => document.getElementById(id);
const MAX_PRESENTS = 10;
let current = { modPath: null, present: null, onChange: null };
let presentViewState = { modPath: null, selectedPosition: 0 };
let syncCurrentValue = () => {};

function presentName(item, index) {
  return item?.names?.[index] || t('present.defaultName', { number: index + 1 });
}

function clampPosition(item, position) {
  if (!item?.count) return 0;
  return Math.min(Math.max(Number(position) || 0, 0), item.count - 1);
}

async function removeKey() {
  const confirmed = await confirmDialog(t('present.deleteKeyConfirm'));
  if (!confirmed) return;
  const result = await window.pywebview.api.delete_present(current.modPath);
  if (result.error) return alertDialog(t('present.deleteError', { detail: result.error }));
  if (current.onChange)
    await current.onChange({
      type: 'delete-key',
      selectedPosition: null,
      applySelection: false,
    });
}

function closeKeyMenu() {
  const menu = $('present-key-menu');
  const action = $('present-action-btn');
  if (!menu || !action) return;
  menu.hidden = true;
  action.setAttribute('aria-expanded', 'false');
}

function openKeyMenu() {
  const menu = $('present-key-menu');
  const action = $('present-action-btn');
  if (!menu || !action) return;
  menu.hidden = !menu.hidden;
  action.setAttribute('aria-expanded', String(!menu.hidden));
}

$('present-action-btn').addEventListener('click', (event) => {
  event.stopPropagation();
  openKeyMenu();
});
$('present-key-add').addEventListener('click', () => {
  closeKeyMenu();
  if (!(current.present?.target_inis || []).length) return;
  openPresentModal({ mode: 'add', modPath: current.modPath, present: current.present, onSaved: current.onChange });
});
$('present-key-edit').addEventListener('click', () => {
  closeKeyMenu();
  const item = current.present?.item;
  if (!item) return;
  const incomplete = (item.missing_inis || []).length > 0;
  openPresentModal({
    mode: incomplete ? 'complete' : 'edit',
    modPath: current.modPath,
    present: current.present,
    item,
    onSaved: current.onChange,
  });
});
$('present-key-remove').addEventListener('click', () => {
  closeKeyMenu();
  if (current.present?.item) void removeKey();
});
document.addEventListener('click', (event) => {
  if (!event.target.closest('.present-key-actions')) closeKeyMenu();
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') closeKeyMenu();
});

async function capture(item, position, name, allowDuplicate = false) {
  const result = await window.pywebview.api.capture_present(
    current.modPath,
    presentSnapshots(current.present),
    name,
    position,
    allowDuplicate,
  );
  if (result.warning) {
    const labels = (result.duplicate_positions || []).map((index) => presentName(item, index)).join(', ');
    const confirmed = await confirmDialog(
      t('present.duplicateConfirm', {
        labels: labels || t('present.another'),
      }),
    );
    return confirmed ? capture(item, position, name, true) : null;
  }
  if (result.error) {
    await alertDialog(
      t('present.editError', {
        action: position === null ? t('present.createAction') : t('present.editAction'),
        detail: result.error,
      }),
    );
    return null;
  }
  return result;
}

function buildItem(item, { applySelection = false } = {}) {
  let position = clampPosition(item, presentViewState.selectedPosition);
  const synchronized = !item.sync_error && item.count > 0;
  if (synchronized && applySelection) {
    for (const variable of item.vars) {
      setToggleValue(variable.var, variable.values[position]);
    }
  }
  presentViewState.selectedPosition = position;

  const wrap = document.createElement('div');
  wrap.className = 'toggle-item';
  const header = document.createElement('div');
  header.className = 'toggle-hdr';
  const fields = document.createElement('div');
  fields.className = 'present-fields';
  for (const [label, value] of [
    [t('present.keyLabel', { value: item.key }), item.key],
    [t('present.backLabel', { value: item.back }), item.back],
  ]) {
    if (!value) continue;
    const badge = document.createElement('span');
    badge.className = 'toggle-key';
    badge.textContent = label;
    fields.appendChild(badge);
  }
  header.append(fields);

  const row = document.createElement('div');
  row.className = 'toggle-row';
  const cycle = document.createElement('button');
  cycle.className = 'toggle-cycle-btn';
  cycle.appendChild(createIcon('cycle'));
  cycle.dataset.tip = t('present.cycle');
  cycle.setAttribute('aria-label', t('present.cycleAria'));
  cycle.disabled = !synchronized;
  const name = document.createElement('span');
  name.className = 'toggle-value';
  const showName = () => {
    name.textContent = synchronized ? presentName(item, position) : t('present.unavailable');
  };
  const sync = () => {
    if (synchronized) {
      const matches = (candidate) =>
        item.vars.every((variable) => variable.values[candidate] === getToggleValue(variable.var));
      if (!matches(position)) {
        const next = Array.from({ length: item.count }, (_, index) => index).find(matches);
        if (next !== undefined) position = next;
      }
      presentViewState.selectedPosition = position;
    }
    showName();
  };
  showName();
  cycle.onclick = () => {
    position = (position + 1) % item.count;
    presentViewState.selectedPosition = position;
    for (const variable of item.vars) {
      setToggleValue(variable.var, variable.values[position]);
    }
    refreshAll();
  };
  row.append(cycle, name);

  if (!synchronized) {
    const error = document.createElement('div');
    error.className = 'present-sync-error';
    error.textContent = item.sync_error || t('present.noPositions');
    wrap.append(header, row, error);
    return { wrap, sync };
  }

  const actions = document.createElement('div');
  actions.className = 'present-buttons present-author-actions';
  const add = document.createElement('button');
  add.textContent = t('present.new');
  add.disabled = item.count >= MAX_PRESENTS || !(item.capture_vars || []).length;
  add.dataset.tip =
    item.count >= MAX_PRESENTS
      ? t('present.limit', { count: MAX_PRESENTS })
      : add.disabled
        ? t('present.noCapture')
        : '';
  add.addEventListener('click', async () => {
    const defaultName = presentName({ names: [] }, item.count);
    const chosen = await inputConfirmDialog(t('present.namePrompt'), defaultName);
    if (chosen === null) return;
    if (!chosen) return alertDialog(t('present.nameRequired'));
    if (!(await capture(item, null, chosen))) return;
    if (current.onChange)
      await current.onChange({
        type: 'new-position',
        selectedPosition: item.count,
        applySelection: true,
      });
  });
  const replace = document.createElement('button');
  replace.textContent = t('present.update');
  replace.disabled = !(item.capture_vars || []).length;
  replace.dataset.tip = replace.disabled ? t('present.noCapture') : t('present.replace');
  replace.addEventListener('click', async () => {
    const chosen = await inputConfirmDialog(
      t('present.replacePrompt', { name: presentName(item, position) }),
      presentName(item, position),
    );
    if (chosen === null) return;
    if (!chosen) return alertDialog(t('present.nameRequired'));
    if (!(await capture(item, position, chosen))) return;
    if (current.onChange)
      await current.onChange({
        type: 'update-position',
        selectedPosition: position,
        applySelection: false,
      });
  });
  const remove = document.createElement('button');
  remove.textContent = t('present.delete');
  remove.disabled = item.count <= 1;
  remove.dataset.tip = remove.disabled ? t('present.only') : '';
  remove.addEventListener('click', async () => {
    const label = presentName(item, position);
    if (!(await confirmDialog(t('present.deletePosition', { name: label })))) return;
    const result = await window.pywebview.api.delete_present_position(current.modPath, position);
    if (result.error) return alertDialog(t('present.deleteError', { detail: result.error }));
    if (current.onChange)
      await current.onChange({
        type: 'delete-position',
        selectedPosition: Math.min(position, item.count - 2),
        applySelection: true,
      });
  });
  actions.append(add, replace, remove);
  wrap.append(header, row, actions);
  return { wrap, sync };
}

export function buildPresentPanel(present, context = {}) {
  const modPath = context.modPath || null;
  if (presentViewState.modPath !== modPath) {
    presentViewState = { modPath, selectedPosition: 0 };
  }
  if (Object.hasOwn(context, 'selectedPosition')) {
    presentViewState.selectedPosition = context.selectedPosition === null ? 0 : Number(context.selectedPosition) || 0;
  }
  current = {
    modPath,
    present: present || {},
    onChange: context.onChange || null,
    applySelection: context.applySelection === true,
  };
  const panel = $('present-panel');
  const list = $('present-list');
  const action = $('present-action-btn');
  list.innerHTML = '';
  syncCurrentValue = () => {};
  registerViewSync('present-panel', () => syncCurrentValue());
  if (!current.modPath) {
    panel.style.display = 'none';
    return;
  }
  panel.style.display = 'block';
  const item = current.present.item;
  const incomplete = !!item && (item.missing_inis || []).length > 0;
  const canAdd = !item && (current.present.target_inis || []).length > 0;
  const addKey = $('present-key-add');
  const editKey = $('present-key-edit');
  const removeKeyButton = $('present-key-remove');
  action.replaceChildren(createIcon('more'));
  action.dataset.tip = t('present.moreActions');
  action.setAttribute('aria-label', action.dataset.tip);
  action.disabled = false;
  addKey.hidden = !!item;
  addKey.disabled = !canAdd;
  editKey.hidden = !item;
  editKey.disabled = !item;
  editKey.textContent = incomplete ? t('present.complete') : t('modal.editPresentKey');
  removeKeyButton.hidden = !item;
  removeKeyButton.disabled = !item;

  if (!item) {
    const empty = document.createElement('div');
    empty.className = 'toggle-empty';
    empty.textContent = canAdd ? t('present.noPresents') : t('present.noToggle');
    list.appendChild(empty);
    return;
  }

  presentViewState.selectedPosition = clampPosition(item, presentViewState.selectedPosition);
  const built = buildItem(item, { applySelection: current.applySelection });
  syncCurrentValue = built.sync;
  list.appendChild(built.wrap);
  if (current.applySelection) refreshAll();
  else syncCurrentValue();
}

window.addEventListener(LANGUAGE_CHANGED, () => {
  if (!current.modPath || !current.present) return;
  buildPresentPanel(current.present, {
    modPath: current.modPath,
    onChange: current.onChange,
    selectedPosition: presentViewState.selectedPosition,
    applySelection: false,
  });
});
