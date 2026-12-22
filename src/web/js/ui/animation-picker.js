// Searchable popover picker shared by the playback dock's clip and face
// dropdowns: one trigger button, one popover, one keyboard and mouse model.

import { t } from '../i18n/index.js';

const SVG = 'http://www.w3.org/2000/svg';
const PAGE = 8;

export function svgIcon(href, className = '') {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('class', `ui-icon ${className}`.trim());
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(SVG, 'use');
  use.setAttribute('href', href);
  svg.appendChild(use);
  return svg;
}

export function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function element(tag, className, attributes = {}) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

// source(query, filter) -> { rows, selected, filters? }
//   rows: { group: true, label, count } | { id, kind, icon, name, meta, tip, mark, value }
//   filters: { show, items: [{ id, count, hidden }] } for pickers with filter chips.
// config.filters lists the chips as { id, label }; config.labels holds i18n keys
// for the listbox, search field, empty state and trigger label.
export function createAnimationPicker({ id, trigger, anchor, labels, filters = [], source, onChoose }) {
  const popover = element('div', 'ui-popover animation-picker', {
    id: `${id}-picker`,
  });
  popover.hidden = true;
  const searchBox = element('div', 'animation-search');
  const search = element('input', '', {
    id: `${id}-search`,
    type: 'search',
    autocomplete: 'off',
    spellcheck: 'false',
    role: 'combobox',
    'aria-autocomplete': 'list',
    'aria-expanded': 'true',
    'aria-controls': `${id}-options`,
  });
  searchBox.append(svgIcon('#icon-search'), search);
  const filterRow = element('div', 'animation-filters', { role: 'group' });
  const chips = filters.map(({ id: chipId }) => {
    const chip = element('button', 'animation-filter', {
      type: 'button',
      'data-filter': chipId,
    });
    chip.append(element('span'), element('span', 'animation-filter-count'));
    return chip;
  });
  filterRow.append(...chips);
  const list = element('ul', 'animation-options', {
    id: `${id}-options`,
    role: 'listbox',
  });
  const empty = element('div', 'animation-options-empty');
  empty.id = `${id}-options-empty`;
  empty.hidden = true;
  popover.append(searchBox, filterRow, list, empty);
  document.body.append(popover);

  const triggerIcon = svgIcon('#icon-rest-pose', 'animation-kind-icon');
  const triggerName = element('span', 'animation-picker-name');
  const triggerMeta = element('span', 'animation-picker-meta');
  trigger.classList.add('animation-picker-trigger');
  trigger.setAttribute('aria-haspopup', 'listbox');
  trigger.setAttribute('aria-expanded', 'false');
  trigger.setAttribute('aria-controls', popover.id);
  trigger.replaceChildren(
    triggerIcon,
    triggerName,
    triggerMeta,
    svgIcon('#icon-chevron-up', 'animation-picker-chevron'),
  );

  let filter = 'all';
  let options = [];
  let active = -1;

  const isOpen = () => !popover.hidden;

  function refreshLabels() {
    const text = (key) => t(labels[key]);
    search.placeholder = text('search');
    search.setAttribute('aria-label', text('search'));
    list.setAttribute('aria-label', text('list'));
    setText(empty, text('empty'));
    if (labels.type) filterRow.setAttribute('aria-label', text('type'));
    chips.forEach((chip, index) => setText(chip.firstElementChild, t(filters[index].label)));
  }

  function place() {
    const rect = anchor.getBoundingClientRect();
    const gutter = 8;
    const width = Math.min(Math.max(rect.width, 360), window.innerWidth - 2 * gutter);
    const left = Math.min(Math.max(gutter, rect.left + (rect.width - width) / 2), window.innerWidth - width - gutter);
    popover.style.width = `${width}px`;
    popover.style.left = `${left}px`;
    popover.style.bottom = `${window.innerHeight - rect.top + 6}px`;
    popover.style.maxHeight = `${Math.max(180, Math.min(460, rect.top - 72))}px`;
  }

  function highlight(index, block = 'nearest') {
    active = options.length ? Math.max(0, Math.min(options.length - 1, index)) : -1;
    let current = null;
    for (const node of list.children) {
      const on = node.dataset.index !== undefined && Number(node.dataset.index) === active;
      node.classList.toggle('active', on);
      if (on) current = node;
    }
    if (!current) {
      search.removeAttribute('aria-activedescendant');
      return;
    }
    search.setAttribute('aria-activedescendant', current.id);
    if (block) current.scrollIntoView({ block });
  }

  function optionNode(row, index, selected) {
    const node = element('li', 'animation-option', {
      id: `${id}-option-${index}`,
      role: 'option',
    });
    node.setAttribute('aria-selected', String(row.id === selected));
    node.dataset.index = String(index);
    node.dataset.value = row.id;
    node.dataset.kind = row.kind;
    const name = element('span', 'animation-option-name');
    name.textContent = row.name;
    name.dataset.tip = row.name;
    node.append(svgIcon(row.icon), name);
    if (row.mark) {
      node.append(svgIcon(row.mark, 'animation-by-name-mark'));
      node.dataset.tip = row.tip;
    }
    const meta = element('span', 'animation-option-meta');
    meta.textContent = row.meta || '';
    node.append(meta);
    return node;
  }

  function groupNode(row) {
    const node = element('li', 'animation-option-group', {
      role: 'presentation',
    });
    const title = element('span');
    title.textContent = row.label;
    const count = element('span');
    count.textContent = String(row.count);
    node.append(title, count);
    return node;
  }

  // focus: 'selected' reveals the current entry, 'first' follows a new query.
  function render(focus = 'selected') {
    const result = source(search.value.trim(), filter);
    const info = result.filters;
    filterRow.hidden = !info?.show;
    chips.forEach((chip, index) => {
      const item = info?.items.find((entry) => entry.id === filters[index].id);
      chip.hidden = !item || item.hidden;
      chip.setAttribute('aria-pressed', String(filters[index].id === filter));
      setText(chip.lastElementChild, String(item?.count ?? ''));
    });
    options = [];
    const nodes = result.rows.map((row) => {
      if (row.group) return groupNode(row);
      options.push(row);
      return optionNode(row, options.length - 1, result.selected);
    });
    list.replaceChildren(...nodes);
    empty.hidden = options.length > 0;
    const chosen = options.findIndex((row) => row.id === result.selected);
    if (focus === 'selected') highlight(chosen < 0 ? 0 : chosen, 'center');
    else highlight(0);
  }

  function open() {
    if (isOpen() || trigger.disabled || trigger.closest('[hidden]')) return;
    refreshLabels();
    popover.hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
    place();
    render('selected');
    search.focus();
    search.select();
  }

  function close({ focus = false } = {}) {
    if (!isOpen()) return;
    popover.hidden = true;
    trigger.setAttribute('aria-expanded', 'false');
    search.removeAttribute('aria-activedescendant');
    if (focus) trigger.focus();
  }

  function choose(index) {
    const row = options[index];
    if (!row) return;
    // A picked query is done; reopening shows the whole list around the choice.
    search.value = '';
    close({ focus: true });
    onChoose(row);
  }

  trigger.addEventListener('click', () => (isOpen() ? close() : open()));
  trigger.addEventListener('keydown', (event) => {
    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
    event.preventDefault();
    open();
  });
  search.addEventListener('input', () => render('first'));
  search.addEventListener('keydown', (event) => {
    const moves = { ArrowDown: 1, ArrowUp: -1, PageDown: PAGE, PageUp: -PAGE };
    if (event.key in moves) {
      event.preventDefault();
      highlight(active + moves[event.key]);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      choose(active);
    } else if (event.key === 'Escape') {
      // The first Escape clears a query; the next one closes the picker.
      event.preventDefault();
      event.stopPropagation();
      if (search.value) {
        search.value = '';
        render('selected');
      } else close({ focus: true });
    }
  });
  // Keep focus in the search field while clicking options and filters.
  popover.addEventListener('mousedown', (event) => {
    if (event.target !== search) event.preventDefault();
  });
  popover.addEventListener('focusout', (event) => {
    if (!popover.contains(event.relatedTarget) && event.relatedTarget !== trigger) close();
  });
  list.addEventListener('mousemove', (event) => {
    const node = event.target.closest('.animation-option');
    if (node && Number(node.dataset.index) !== active) highlight(Number(node.dataset.index), null);
  });
  list.addEventListener('click', (event) => {
    const node = event.target.closest('.animation-option');
    if (node) choose(Number(node.dataset.index));
  });
  chips.forEach((chip, index) =>
    chip.addEventListener('click', () => {
      filter = filters[index].id;
      render('selected');
      search.focus();
    }),
  );
  new ResizeObserver(() => isOpen() && place()).observe(anchor);
  window.addEventListener('resize', () => isOpen() && place());

  return {
    get isOpen() {
      return isOpen();
    },
    get filter() {
      return filter;
    },
    set filter(value) {
      filter = value;
    },
    open,
    close,
    render,
    // Mirrors the current choice on the trigger button.
    setTrigger({ kind, icon, name, meta = '', label }) {
      trigger.dataset.kind = kind;
      triggerIcon.firstElementChild.setAttribute('href', icon);
      setText(triggerName, name);
      setText(triggerMeta, meta);
      trigger.dataset.tip = name;
      trigger.setAttribute('aria-label', `${label}: ${name}`);
    },
  };
}
