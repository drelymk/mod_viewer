// Shared lazy tree rendering for the Mod Library and Assets registries.

import { createIcon } from '../ui/ui-icons.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';

function canonicalPath(path) {
  return String(path || '')
    .replace(/\\/g, '/')
    .replace(/\/+$/, '')
    .toLowerCase();
}

function setTextError(element, message) {
  if (!element) return;
  element.textContent = message || '';
  element.classList.toggle('show', !!message);
}

export function createFolderRegistryPanel({
  listElement,
  emptyElement,
  errorElement,
  listChildren,
  onRootSelected,
  onChildSelected,
  onOpenFolder,
  onEdit,
  onDelete,
  contextActions,
  renderLabel,
  renderRootExtras,
  renderRootMeta,
  rootBusySelectors = [],
  classPrefix = 'folder',
  revealActivePath = false,
}) {
  const childCache = new Map();
  const pendingExpansions = new WeakMap();
  let roots = [];
  let activePath = null;
  let activeMenu = null;
  let revealRevision = 0;

  const className = (suffix) => `${classPrefix}-${suffix} folder-${suffix}`;
  const selector = (suffix) => `.${classPrefix}-${suffix}`;
  const pathAttribute = `data-${classPrefix}-path`;

  function closeMenus(except = null) {
    if (activeMenu && activeMenu.menu !== except) {
      activeMenu.menu.hidden = true;
      activeMenu.more.setAttribute('aria-expanded', 'false');
      activeMenu.owner.appendChild(activeMenu.menu);
      activeMenu = null;
    }
    listElement.querySelectorAll(selector('action-menu')).forEach((menu) => {
      if (menu !== except) {
        menu.hidden = true;
        menu.parentElement?.querySelector(`:scope > ${selector('more')}`)?.setAttribute('aria-expanded', 'false');
      }
    });
  }

  document.addEventListener('click', (event) => {
    if (!event.target.closest(selector('actions'))) closeMenus();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') closeMenus();
  });
  listElement.addEventListener('scroll', () => closeMenus(), true);
  window.addEventListener('resize', () => closeMenus());

  function setActivePath(path) {
    activePath = canonicalPath(path);
    highlightActivePath();
    const revision = ++revealRevision;
    if (revealActivePath) return revealActive(revision);
  }

  function highlightActivePath() {
    listElement.querySelectorAll(`[${pathAttribute}]`).forEach((row) => {
      const rowPath = canonicalPath(row.getAttribute(pathAttribute));
      row.classList.toggle('active', rowPath === activePath);
      row.classList.toggle(
        'active-descendant',
        !!activePath && rowPath !== activePath && activePath.startsWith(`${rowPath}/`),
      );
    });
  }

  function renderChildren(node, children) {
    const childList = node.querySelector(`:scope > ${selector('children')}`);
    childList.innerHTML = '';
    node
      .querySelector(`:scope > ${selector('row')} ${selector('expand')}`)
      .classList.toggle('leaf', children.length === 0 && !node.classList.contains('expanded'));
    children.forEach((child) => childList.appendChild(createNode(child, false)));
    highlightActivePath();
  }

  async function expandNode(node, path, arrow, ensureExpanded = false) {
    const childList = node.querySelector(`:scope > ${selector('children')}`);
    const key = canonicalPath(path);
    if (node.classList.contains('expanded') && ensureExpanded && childCache.has(key)) return;
    if (node.classList.contains('expanded') && !ensureExpanded) {
      node.classList.remove('expanded');
      arrow.classList.remove('expanded');
      childList.hidden = true;
      arrow.classList.toggle('leaf', childCache.get(canonicalPath(path))?.length === 0);
      arrow.setAttribute('aria-expanded', 'false');
      arrow.setAttribute('aria-label', t('folder.expand', { name: arrow.dataset.folderName }));
      return;
    }

    node.classList.add('expanded');
    arrow.classList.add('expanded');
    childList.hidden = false;
    arrow.setAttribute('aria-expanded', 'true');
    arrow.setAttribute('aria-label', t('folder.collapse', { name: arrow.dataset.folderName }));
    if (pendingExpansions.has(node)) return pendingExpansions.get(node);
    if (childCache.has(key)) {
      renderChildren(node, childCache.get(key));
      return;
    }

    childList.innerHTML = '';
    const loading = document.createElement('div');
    loading.className = className('child-error');
    loading.textContent = t('folder.loading');
    childList.appendChild(loading);
    const pending = populateChildren(node, path, childList, key);
    pendingExpansions.set(node, pending);
    await pending;
    pendingExpansions.delete(node);
  }

  async function populateChildren(node, path, childList, key) {
    try {
      const response = await listChildren(path);
      if (!listElement.contains(node)) return;
      if (response?.error) throw new Error(response.error);
      const children = Array.isArray(response) ? response : response?.folders || [];
      childCache.set(key, children);
      renderChildren(node, children);
    } catch (caught) {
      childList.innerHTML = '';
      const message = document.createElement('div');
      message.className = className('child-error');
      message.textContent = caught.message || String(caught);
      childList.appendChild(message);
    }
  }

  async function revealActive(revision) {
    const matchingNode = (nodes, parentPath = '') =>
      [...nodes]
        .map((node) => {
          const row = node.querySelector(`:scope > ${selector('row')}`);
          return { node, path: canonicalPath(row?.getAttribute(pathAttribute)) };
        })
        .filter(
          ({ path }) => path.length > parentPath.length && (path === activePath || activePath.startsWith(`${path}/`)),
        )
        .sort((left, right) => right.path.length - left.path.length)[0]?.node;

    if (!activePath) return;
    let node = matchingNode(listElement.children);
    while (node && revision === revealRevision && listElement.contains(node)) {
      const row = node.querySelector(`:scope > ${selector('row')}`);
      const path = row.getAttribute(pathAttribute);
      if (canonicalPath(path) === activePath) {
        row.scrollIntoView({ block: 'nearest' });
        return;
      }
      const arrow = row.querySelector(selector('expand'));
      if (arrow.disabled) return;
      await expandNode(node, path, arrow, true);
      if (revision !== revealRevision || !listElement.contains(node) || !node.classList.contains('expanded')) return;
      node = matchingNode(node.querySelector(`:scope > ${selector('children')}`).children, canonicalPath(path));
    }
  }

  function appendLabel(select, entry, isRoot) {
    const label = renderLabel?.(entry, isRoot);
    if (label instanceof Node) select.appendChild(label);
    else select.textContent = label ?? entry.name ?? entry.path;
  }

  function createNode(entry, isRoot) {
    const node = document.createElement('div');
    node.className = className('node');
    const row = document.createElement('div');
    row.className = className('row');
    row.setAttribute(pathAttribute, entry.path);
    if (entry.exists === false) row.classList.add('missing');
    if (isRoot && entry.enabled === false) row.classList.add(`${classPrefix}-disabled`);

    const arrow = document.createElement('button');
    arrow.type = 'button';
    arrow.className = className('expand');
    arrow.textContent = '›';
    arrow.dataset.folderName = entry.name || entry.path;
    arrow.setAttribute(
      'aria-label',
      t('folder.assetTreeExpand', {
        name: arrow.dataset.folderName,
      }),
    );
    arrow.setAttribute('aria-expanded', 'false');
    const expandable = entry.expandable !== false && entry.kind !== 'archive';
    arrow.classList.toggle('leaf', !expandable);
    arrow.disabled = !expandable;
    if (expandable) {
      arrow.addEventListener('click', (event) => {
        event.stopPropagation();
        void expandNode(node, entry.path, arrow);
      });
    }

    const select = document.createElement('button');
    select.type = 'button';
    select.className = className('select');
    appendLabel(select, entry, isRoot);
    select.dataset.tip = entry.path;
    select.addEventListener('click', (event) => {
      event.stopPropagation();
      const callback = isRoot ? onRootSelected : onChildSelected;
      callback?.(entry.path, entry);
    });
    row.append(arrow, select);
    if (isRoot) {
      const extras = renderRootExtras?.(entry);
      if (extras instanceof Node) row.appendChild(extras);
    }

    const canOpenFolder = onOpenFolder && entry.kind !== 'archive';
    const extraActions = contextActions?.(entry, isRoot) || [];
    if ((isRoot && (onEdit || onDelete)) || canOpenFolder || extraActions.length) {
      const actions = document.createElement('span');
      actions.className = className('actions');
      const more = document.createElement('button');
      more.type = 'button';
      more.className = className('more');
      more.appendChild(createIcon('more'));
      more.dataset.tip = t('folder.moreActions');
      more.setAttribute(
        'aria-label',
        t('folder.moreActionsFor', {
          name: entry.name || entry.path,
        }),
      );
      more.setAttribute('aria-haspopup', 'menu');
      more.setAttribute('aria-expanded', 'false');
      const menu = document.createElement('span');
      menu.className = className('action-menu');
      menu.setAttribute('role', 'menu');
      menu.hidden = true;
      extraActions.forEach(({ label, action }) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.setAttribute('role', 'menuitem');
        button.textContent = label;
        button.disabled = entry.exists === false;
        button.addEventListener('click', (event) => {
          event.stopPropagation();
          closeMenus();
          action();
        });
        menu.appendChild(button);
      });
      if (canOpenFolder) {
        const open = document.createElement('button');
        open.type = 'button';
        open.className = className('open');
        open.setAttribute('role', 'menuitem');
        open.textContent = t('folder.open');
        open.disabled = entry.exists === false;
        open.addEventListener('click', async (event) => {
          event.stopPropagation();
          closeMenus();
          open.disabled = true;
          try {
            const response = await onOpenFolder(entry);
            setTextError(errorElement, response?.error);
          } catch (caught) {
            setTextError(errorElement, caught.message || String(caught));
          } finally {
            open.disabled = entry.exists === false;
          }
        });
        menu.appendChild(open);
      }
      if (isRoot && onEdit) {
        const edit = document.createElement('button');
        edit.type = 'button';
        edit.className = className('edit');
        edit.setAttribute('role', 'menuitem');
        edit.textContent = t('folder.edit');
        edit.addEventListener('click', (event) => {
          event.stopPropagation();
          closeMenus();
          onEdit(entry);
        });
        menu.appendChild(edit);
      }
      if (isRoot && onDelete) {
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = className('remove');
        remove.setAttribute('role', 'menuitem');
        remove.textContent = t('folder.remove');
        remove.addEventListener('click', (event) => {
          event.stopPropagation();
          closeMenus();
          onDelete(entry);
        });
        menu.appendChild(remove);
      }
      const showMenu = (x, y) => {
        closeMenus(menu);
        activeMenu = { menu, more, owner: actions };
        // Keep fixed menus outside the dock's blur and scrolling containers.
        document.body.appendChild(menu);
        menu.hidden = false;
        menu.style.position = 'fixed';
        menu.style.right = 'auto';
        const bounds = menu.getBoundingClientRect();
        const gutter = 8;
        menu.style.left = `${Math.max(gutter, Math.min(x, window.innerWidth - bounds.width - gutter))}px`;
        menu.style.top = `${Math.max(gutter, Math.min(y, window.innerHeight - bounds.height - gutter))}px`;
        more.setAttribute('aria-expanded', 'true');
      };
      more.addEventListener('click', (event) => {
        event.stopPropagation();
        if (!menu.hidden) {
          closeMenus();
          return;
        }
        const bounds = more.getBoundingClientRect();
        showMenu(bounds.right, bounds.bottom + 5);
      });
      row.addEventListener('contextmenu', (event) => {
        event.preventDefault();
        event.stopPropagation();
        if (more.disabled) return;
        const bounds = row.getBoundingClientRect();
        showMenu(event.clientX || bounds.left, event.clientY || bounds.bottom);
      });
      actions.append(more, menu);
      row.appendChild(actions);
    }

    const children = document.createElement('div');
    children.className = className('children');
    children.hidden = true;
    const meta = isRoot ? renderRootMeta?.(entry) : null;
    if (meta instanceof Node) {
      meta.classList.add(`${classPrefix}-meta`);
      node.append(row, meta, children);
    } else node.append(row, children);
    if (entry.exists === false && isRoot) {
      const missing = document.createElement('div');
      missing.className = className('missing');
      missing.append(createIcon('diagnostics'), document.createTextNode(t('folder.notFound')));
      node.appendChild(missing);
    }
    return node;
  }

  function setRootBusy(path, busy) {
    if (busy) closeMenus();
    const key = canonicalPath(path);
    const node = [...listElement.children].find((candidate) => {
      const row = candidate.querySelector(`:scope > ${selector('row')}`);
      return row && canonicalPath(row.getAttribute(pathAttribute)) === key;
    });
    if (!node) return false;
    node.classList.toggle(`${classPrefix}-busy`, busy);
    rootBusySelectors.forEach((suffix) => {
      node.querySelectorAll(selector(suffix)).forEach((button) => {
        button.disabled = busy;
      });
    });
    return true;
  }

  function expandedNodePaths() {
    return [...listElement.querySelectorAll(selector('node'))]
      .filter((node) => node.classList.contains('expanded'))
      .map((node) => node.querySelector(`:scope > ${selector('row')}`)?.getAttribute(pathAttribute))
      .filter(Boolean);
  }

  function findNode(path) {
    const key = canonicalPath(path);
    return [...listElement.querySelectorAll(selector('node'))].find((node) => {
      const row = node.querySelector(`:scope > ${selector('row')}`);
      return row && canonicalPath(row.getAttribute(pathAttribute)) === key;
    });
  }

  function restoreExpanded(paths) {
    const ordered = [...new Set(paths.map(canonicalPath))].sort(
      (left, right) => left.split('/').length - right.split('/').length,
    );
    ordered.forEach((path) => {
      const node = findNode(path);
      const row = node?.querySelector(`:scope > ${selector('row')}`);
      const arrow = row?.querySelector(selector('expand'));
      if (!node || !arrow || arrow.disabled) return;
      void expandNode(node, row.getAttribute(pathAttribute), arrow, true);
    });
  }

  function render(entries, { expandedPaths = [] } = {}) {
    closeMenus();
    roots = entries || [];
    listElement.innerHTML = '';
    listElement.hidden = roots.length === 0;
    roots.forEach((entry) => listElement.appendChild(createNode(entry, true)));
    restoreExpanded(expandedPaths);
    if (emptyElement) emptyElement.hidden = roots.length !== 0;
    setActivePath(activePath);
  }

  function updateRoot(entry, { refreshChildren = false } = {}) {
    closeMenus();
    const key = canonicalPath(entry?.path);
    const index = roots.findIndex((root) => canonicalPath(root.path) === key);
    if (!key || index < 0) return false;
    const currentNode = [...listElement.children].find((node) => {
      const row = node.querySelector(`:scope > ${selector('row')}`);
      return row && canonicalPath(row.getAttribute(pathAttribute)) === key;
    });
    if (!currentNode) return false;

    const currentChildren = currentNode.querySelector(`:scope > ${selector('children')}`);
    const expanded = currentNode.classList.contains('expanded');
    const replacement = createNode(entry, true);
    const replacementArrow = replacement.querySelector(`:scope > ${selector('row')} ${selector('expand')}`);
    const replacementChildren = replacement.querySelector(`:scope > ${selector('children')}`);
    if (refreshChildren) {
      for (const cachedPath of childCache.keys()) {
        if (cachedPath === key || cachedPath.startsWith(`${key}/`)) childCache.delete(cachedPath);
      }
    } else if (currentChildren && replacementChildren) {
      replacementChildren.replaceWith(currentChildren);
    }
    const preservedChildren = refreshChildren ? replacementChildren : currentChildren || replacementChildren;
    if (expanded) {
      replacement.classList.add('expanded');
      preservedChildren.hidden = false;
      replacementArrow.classList.remove('leaf');
      replacementArrow.classList.add('expanded');
      replacementArrow.setAttribute('aria-expanded', 'true');
      replacementArrow.setAttribute(
        'aria-label',
        t('folder.collapse', {
          name: replacementArrow.dataset.folderName,
        }),
      );
    }
    currentNode.replaceWith(replacement);
    roots[index] = entry;
    if (refreshChildren && expanded) void expandNode(replacement, entry.path, replacementArrow, true);
    setActivePath(activePath);
    return true;
  }

  function applyResponse(response) {
    if (response?.error) {
      childCache.clear();
      render([]);
      setTextError(errorElement, response.error);
      return false;
    }
    childCache.clear();
    setTextError(errorElement, '');
    render(response?.folders || []);
    return true;
  }

  window.addEventListener(LANGUAGE_CHANGED, () => {
    const expandedPaths = expandedNodePaths();
    render(roots, { expandedPaths });
  });

  return {
    render,
    applyResponse,
    updateRoot,
    setRootBusy,
    setActivePath,
    clearCache: () => childCache.clear(),
    getRoots: () => roots.slice(),
  };
}
