// Custom confirm/alert dialogs.

import { LANGUAGE_CHANGED, t } from '../i18n/index.js';

const $ = (id) => document.getElementById(id);

let resolveActive = null;
let activeHasInput = false;
let activeRange = null;
let activeChoice = null;
let previousFocus = null;
let inertSiblings = [];
const pendingDialogs = [];

// data-i18n stays in step so a language switch retranslates the buttons too.
function setLabel(id, key) {
  $(id).dataset.i18n = key;
  $(id).textContent = t(key);
}

function syncActiveLabels() {
  if (!$('dialog-backdrop').classList.contains('show')) return;
  const okKey = activeRange ? activeRange.okKey || 'common.ok' : activeHasInput ? 'common.yes' : 'dialog.ok';
  setLabel('dialog-ok', activeChoice?.okKey || okKey);
  setLabel('dialog-cancel', activeChoice?.cancelKey || 'dialog.cancel');
  if (activeChoice) setLabel('dialog-extra', activeChoice.extraKey);
  if (activeRange?.checkboxKey) setLabel('dialog-range-option-label', activeRange.checkboxKey);
}

function close(result) {
  $('dialog-backdrop').classList.remove('show');
  $('dialog-backdrop').classList.remove('has-choice');
  $('dialog-input').style.display = 'none';
  $('dialog-range-field').style.display = 'none';
  $('dialog-range-option').style.display = 'none';
  $('dialog-extra').style.display = 'none';
  for (const [element, wasInert] of inertSiblings) element.inert = wasInert;
  inertSiblings = [];
  if (previousFocus?.isConnected) previousFocus.focus();
  previousFocus = null;
  const resolve = resolveActive;
  resolveActive = null;
  activeHasInput = false;
  activeRange = null;
  activeChoice = null;
  // Start the next queued dialog before resolving the previous one. Its
  // continuation may itself open another dialog.
  pendingDialogs.shift()?.();
  if (resolve) resolve(result);
}

function open(message, { cancelable, inputValue, range, choice } = {}) {
  if (resolveActive) {
    return new Promise((resolve) => {
      pendingDialogs.push(() => open(message, { cancelable, inputValue, range, choice }).then(resolve));
    });
  }
  return new Promise((resolve) => {
    resolveActive = resolve;
    previousFocus = document.activeElement;
    const backdrop = $('dialog-backdrop');
    inertSiblings = [...document.body.children]
      .filter((element) => element !== backdrop && element instanceof HTMLElement)
      .map((element) => [element, element.inert]);
    for (const [element] of inertSiblings) element.inert = true;
    $('dialog-message').textContent = message;
    $('dialog-cancel').style.display = cancelable ? '' : 'none';
    const input = $('dialog-input');
    const hasInput = inputValue !== undefined;
    activeHasInput = hasInput;
    activeRange = range || null;
    activeChoice = choice || null;
    $('dialog-backdrop').classList.toggle('has-choice', Boolean(activeChoice));
    $('dialog-extra').style.display = activeChoice ? '' : 'none';
    input.style.display = hasInput ? 'block' : 'none';
    input.value = hasInput ? inputValue : '';
    const rangeField = $('dialog-range-field');
    const rangeInput = $('dialog-range-input');
    rangeField.style.display = activeRange ? 'flex' : 'none';
    if (activeRange) {
      const option = $('dialog-range-option');
      const checkbox = $('dialog-range-checkbox');
      option.style.display = activeRange.checkboxKey ? 'flex' : 'none';
      checkbox.checked = false;
      if (activeRange.checkboxKey) setLabel('dialog-range-option-label', activeRange.checkboxKey);
      rangeInput.disabled = Boolean(activeRange.checkboxKey);
      $('dialog-range-label').textContent = activeRange.label;
      $('dialog-range-hint').textContent = activeRange.rangeText || '';
      rangeInput.min = String(activeRange.min);
      rangeInput.max = String(activeRange.max);
      rangeInput.step = String(activeRange.step);
      rangeInput.value = String(activeRange.value);
    } else {
      rangeInput.value = '';
    }
    $('dialog-backdrop').classList.add('show');
    syncActiveLabels();
    (activeRange?.checkboxKey
      ? $('dialog-range-checkbox')
      : activeRange
        ? rangeInput
        : hasInput
          ? input
          : $('dialog-ok')
    ).focus();
    if (hasInput) input.select();
  });
}

function confirmActive() {
  if (!activeRange) {
    close(true);
    return;
  }
  const input = $('dialog-range-input');
  if (activeRange.checkboxKey && !$('dialog-range-checkbox').checked) {
    close({ value: 0, checked: false });
    return;
  }
  const raw = input.value.trim();
  if (!raw || !input.checkValidity()) {
    input.focus();
    return;
  }
  close(activeRange.checkboxKey ? { value: Number(raw), checked: true } : Number(raw));
}

/** Drop-in replacement for window.alert() — resolves once dismissed. */
export function alertDialog(message) {
  return open(message, { cancelable: false }).then(() => {});
}

/** Drop-in replacement for window.confirm() — resolves true/false. */
export function confirmDialog(message) {
  return open(message, { cancelable: true });
}

/**
 * Three-way choice (primary / secondary / dismiss). Resolves 'ok', 'extra' or
 * null; Escape and a backdrop click dismiss.
 */
export function choiceDialog(message, { okKey, extraKey, cancelKey }) {
  return open(message, { cancelable: true, choice: { okKey, extraKey, cancelKey } }).then((result) =>
    result === true ? 'ok' : result === 'extra' ? 'extra' : null,
  );
}

/** Confirm with an editable name; resolves the trimmed name or null. */
export function inputConfirmDialog(message, value) {
  return open(message, { cancelable: true, inputValue: value }).then((confirmed) =>
    confirmed ? $('dialog-input').value.trim() : null,
  );
}

/** Confirm with a bounded numeric range; resolves the number or null. */
export function rangeInputDialog(
  message,
  { label, rangeText = '', value = 0, min = 0, max = 1, step = 1, okKey = 'common.ok', checkboxKey = null } = {},
) {
  return open(message, {
    cancelable: true,
    range: { label, rangeText, value, min, max, step, okKey, checkboxKey },
  }).then((result) =>
    typeof result === 'number' || (checkboxKey && result && typeof result === 'object') ? result : null,
  );
}

$('dialog-ok').addEventListener('click', confirmActive);
$('dialog-cancel').addEventListener('click', () => close(false));
$('dialog-extra').addEventListener('click', () => close('extra'));
$('dialog-range-checkbox').addEventListener('change', () => {
  $('dialog-range-input').disabled = !$('dialog-range-checkbox').checked;
});
$('dialog-range-input').addEventListener('keydown', (event) => {
  if (event.key !== 'Enter') return;
  event.preventDefault();
  confirmActive();
});
$('dialog-backdrop').addEventListener('click', (evt) => {
  if (evt.target.id === 'dialog-backdrop') close(false);
});
document.addEventListener(
  'keydown',
  (evt) => {
    const backdrop = $('dialog-backdrop');
    if (!backdrop.classList.contains('show')) return;
    if (evt.key === 'Escape') {
      evt.preventDefault();
      evt.stopPropagation();
      close(false);
    } else if (evt.key === 'Tab') {
      const controls = [...backdrop.querySelectorAll('button, input, select, textarea, [tabindex]')].filter(
        (element) => !element.disabled && element.tabIndex >= 0 && element.getClientRects().length,
      );
      const index = controls.indexOf(document.activeElement);
      if (controls.length && (index < 0 || (evt.shiftKey ? index === 0 : index === controls.length - 1))) {
        evt.preventDefault();
        controls[evt.shiftKey ? controls.length - 1 : 0].focus();
      }
    }
  },
  true,
);

window.addEventListener(LANGUAGE_CHANGED, syncActiveLabels);
