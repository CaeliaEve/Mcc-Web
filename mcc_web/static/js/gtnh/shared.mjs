export const PAGE_SIZE = 60;
export const COORDS = ['dim', 'x', 'y', 'z'];
export const SVG_NS = 'http://www.w3.org/2000/svg';
export const MIN_ZOOM = 0.35;
export const MAX_ZOOM = 2.5;
export const PRESET_API = '/api/quest-choice-presets';
export const INVENTORY_GROUPS = [
  ['armor', 5, 4], ['offhand', 45, 1], ['main', 9, 27], ['hotbar', 36, 9],
];

export function newQuestBinding(id = null) {
  return { id, name: null, policy: null, record: false, only: false, pending: false };
}

export const views = {};
export const items = new WeakMap();
export const actionData = new WeakMap();
export const questRepeatBadges = new WeakMap();

export const gtnhState = {
  app: null,
  inventory: null,
  quests2d: null,
  vending: null,
  editor: null,
  tooltipOwner: null,
  active: null,
  activeId: null,
  tab: 'terminal',
  badges: { inv: 0, quests: 0, vendingOpen: false },
  presetList: [],
  presetListRequest: null,
  presetListNotice: null,
  presetSession: 0,
  questBinding: newQuestBinding(),
};

export const gtnhHooks = {
  renderInventory: null,
  renderContainer: null,
  renderQuests: null,
  renderQuests2D: null,
  renderVending: null,
  loadMissingTargets: null,
  questEntries: null,
  syncPresetSnapshot: null,
  renderPresetBars: null,
  refreshQuestSnapshots: null,
  questDropMessage: null,
};

export const array = (value) => Array.isArray(value) ? value : [];
export const occupied = (item) => Boolean(item && !item.empty);
export const shown = (value) => value ?? '—';
export const cancelled = (error) => error?.aborted || error?.name === 'AbortError';
export const t = (key, params) => (
  gtnhState.app?.t
    ? gtnhState.app.t(key, params)
    : (typeof window !== 'undefined' && window.MccI18n ? window.MccI18n.t(key, params) : key)
);
export const getLang = () => (
  gtnhState.app?.getLang
    ? gtnhState.app.getLang()
    : (typeof window !== 'undefined' && window.MccI18n?.getLang?.() || 'en')
);
export const currencyLabel = (type, fallback) => (
  gtnhState.app?.currencyLabel ? gtnhState.app.currencyLabel(type, fallback) : (fallback || type)
);
export const categoryLabel = (category) => (
  gtnhState.app?.categoryLabel ? gtnhState.app.categoryLabel(category) : category
);

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = String(text);
  return node;
}

export function svg(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}

export function mcText(tag, raw, className) {
  const node = el(tag, className);
  // The bridge formats Minecraft colors and escapes the source text.
  node.innerHTML = gtnhState.app.renderMcText(String(raw ?? ''));
  return node;
}

export function visible(node, show) {
  node.hidden = !show;
  node.style.display = show ? '' : 'none';
}

export function badge(node, text, tone = '') {
  const className = `mc-badge${tone ? ` is-${tone}` : ''}`;
  if (node.className !== className) node.className = className;
  if (node.textContent !== text) node.textContent = text;
  return node;
}

export function button(label, action, className = 'mc-btn', writable = false) {
  const node = el('button', className, label);
  node.type = 'button';
  node.dataset.action = action;
  if (writable) node.dataset.write = '';
  return node;
}

export function option(value, text) {
  const node = el('option', '', text);
  node.value = value;
  return node;
}

export function setBlocked(node, blocked) {
  node.toggleAttribute('data-blocked', Boolean(blocked));
}

export function updateButtons(view) {
  const busy = view.pending || (view.apiKey === 'quests' && gtnhState.questBinding.pending);
  for (const node of view.root.querySelectorAll('[data-write]')) {
    node.disabled = Boolean(busy || node.hasAttribute('data-blocked'));
  }
}

export function hideTooltip() {
  if (gtnhState.tooltipOwner) gtnhState.app.hideTooltip();
  gtnhState.tooltipOwner = null;
}

export function showTooltip(owner, position) {
  const item = items.get(owner);
  if (!item) return;
  gtnhState.tooltipOwner = owner;
  gtnhState.app.showTooltip(position, {
    title: nameOf(item), mod: item.mod_id, id: item.registry, lines: array(item.tooltip),
  });
}

export function replace(node, ...children) {
  if (gtnhState.tooltipOwner && node.contains(gtnhState.tooltipOwner)) hideTooltip();
  node.replaceChildren(...children);
}

export function nameOf(item) {
  if (gtnhState.app?.itemName) return gtnhState.app.itemName(item);
  return item?.name || item?.registry || item?.item_id || t('common.item');
}

export function plainName(item) {
  return String(nameOf(item)).replace(/§[0-9a-fk-or]/gi, '');
}

export function icon(item) {
  const box = el('span', 'mc-item-visual');
  const initials = Array.from(plainName(item).trim().toUpperCase()).slice(0, 2).join('');
  const fallback = el('span', 'mc-item-fallback', initials || '??');
  box.append(fallback);
  if (item.has_icon && item.icon_key) {
    const image = el('img', 'mc-item-icon');
    image.draggable = false;
    image.loading = 'lazy';
    image.alt = '';
    image.width = 32;
    image.height = 32;
    image.style.imageRendering = 'pixelated';
    visible(fallback, false);
    image.addEventListener('error', () => {
      image.remove();
      visible(fallback, true);
    }, { once: true });
    image.src = `/api/catalog/icon/${encodeURIComponent(item.icon_key)}`;
    box.prepend(image);
  }
  return box;
}

export function itemVisual(item, glyph) {
  return occupied(item) ? icon(item) : el('span', 'mc-item-visual mc-item-fallback', glyph);
}

export function chip(item, choice = false) {
  const node = choice
    ? button('', 'choice', 'mc-item-chip mc-choice-btn', true)
    : el('span', 'mc-item-chip');
  if (!choice) node.tabIndex = 0;
  items.set(node, item);
  node.append(icon(item), mcText('span', nameOf(item), 'mc-item-name'));
  if (item.count != null) node.append(el('span', 'mc-item-count', `×${item.count}`));
  return node;
}

export function attachItemTooltips(root) {
  const isTouch = () => Boolean(gtnhState.app?.isCoarsePointer?.());
  root.addEventListener('mouseenter', (event) => {
    if (!isTouch() && items.has(event.target)) showTooltip(event.target, event);
  }, true);
  root.addEventListener('mousemove', (event) => {
    if (isTouch()) return;
    const owner = event.target.closest?.('.mc-slot, .mc-item-chip, .mc-q2d-node');
    if (!items.has(owner)) return;
    if (owner === gtnhState.tooltipOwner) gtnhState.app.moveTooltip(event);
    else showTooltip(owner, event);
  });
  root.addEventListener('mouseleave', (event) => {
    if (event.target === gtnhState.tooltipOwner) hideTooltip();
  }, true);
  root.addEventListener('focus', (event) => {
    if (!isTouch() && items.has(event.target)) showTooltip(event.target, event.target);
  }, true);
  root.addEventListener('blur', (event) => {
    if (event.target === gtnhState.tooltipOwner) hideTooltip();
  }, true);
}

export function byteLabel(bytes) {
  const size = Math.max(0, Number(bytes) || 0);
  if (size >= 1024 ** 2) return `${(size / 1024 ** 2).toFixed(2)} MB`;
  if (size >= 1024) return `${Math.round(size / 1024)} KB`;
  return `${size} B`;
}

export function syncProgressSummary(label, sync) {
  const bytes = Number(sync?.received_bytes) || 0;
  const total = Number(sync?.total_bytes) || 0;
  const pct = total > 0 ? Math.max(0, Math.min(100, Math.round(100 * bytes / total))) : null;
  const badgeText = pct === null
    ? (bytes > 0 ? t('gtnh.syncing_bytes', { bytes: byteLabel(bytes) }) : t('gtnh.syncing_ellipsis'))
    : t('gtnh.syncing_pct', { pct, bytes: byteLabel(bytes) });
  const fullText = pct === null
    ? `${label} ${byteLabel(bytes)}`
    : `${label} ${byteLabel(bytes)} / ${byteLabel(total)} (${pct}%)`;
  return { pct, badgeText, fullText };
}

export function renderProgress(view, label, sync, show) {
  const part = view.parts.progress;
  if (!show) {
    clearTimeout(view.progressTimer);
    view.progressTimer = null;
    view.progressShown = false;
    visible(part, false);
    return false;
  }
  if (!view.progressShown) {
    visible(part, false);
    if (view.progressTimer == null) {
      view.progressTimer = setTimeout(() => {
        view.progressTimer = null;
        view.progressShown = true;
        if (gtnhState.tab === view.key && usable(view)) render(view, false);
      }, 200);
    }
    return false;
  }
  visible(part, true);
  if (!part.firstElementChild) {
    const wrap = el('div', 'mc-xp-wrap');
    const text = el('div', 'mc-xp-label');
    const bar = el('div', 'mc-xp-bar');
    bar.setAttribute('role', 'progressbar');
    const fill = el('div', 'mc-xp-fill');
    bar.append(fill);
    wrap.append(text, bar);
    part.append(wrap);
  }
  const wrap = part.firstElementChild;
  const [text, bar] = wrap.children;
  const { pct, fullText } = syncProgressSummary(label, sync);
  text.textContent = fullText;
  bar.setAttribute('aria-label', label);
  bar.setAttribute('aria-valuetext', fullText);
  if (pct === null) bar.removeAttribute('aria-valuenow');
  else bar.setAttribute('aria-valuenow', String(pct));
  wrap.classList.toggle('is-indeterminate', pct === null);
  bar.firstElementChild.style.width = pct === null ? '' : `${pct}%`;
  return true;
}

export function lastPageOf(total) {
  return Math.max(0, Math.ceil(total / PAGE_SIZE) - 1);
}

export function pageOf(view, entries) {
  view.page = Math.min(view.page, lastPageOf(entries.length));
  const start = view.page * PAGE_SIZE;
  const end = Math.min(start + PAGE_SIZE, entries.length);
  renderPage(view, start, end, entries.length);
  return entries.slice(start, end);
}

export function renderPage(view, start, end, total) {
  const page = view.parts.page;
  page.textContent = `${total ? start + 1 : 0}–${end} / ${total}`;
  visible(page, total > PAGE_SIZE);
  visible(view.root.querySelector('[data-action="previous"]'), start > 0);
  visible(view.root.querySelector('[data-action="more"]'), end < total);
}

export function turnPage(view, direction) {
  const page = Math.max(0, view.page + direction);
  if (view.key === 'quests') {
    const total = view.data?.matched_quests ?? array(view.data?.quests).length;
    const next = Math.min(page, lastPageOf(total));
    if (next === view.page) return;
    view.page = next;
    void load(view);
  } else {
    view.page = page;
    render(view);
  }
  view.parts.list.scrollIntoView({ block: 'nearest' });
}

export const questViews = () => [views.quests, views['quests-2d']].filter(Boolean);
export const questWritePending = () => questViews().some((view) => view.pending);

export function mount(key, shell, actions, { apiKey = key } = {}) {
  const { app } = gtnhState;
  const root = document.getElementById(`view-${key}`);
  if (!root) return null;
  const gate = el('div', 'mc-subpanel');
  const gateText = el('p');
  const modeButton = button(t('inst.switch_gtnh_btn'), 'mode', 'mc-btn mc-btn-primary');
  gate.append(gateText, modeButton);
  const body = el('div');
  body.innerHTML = shell;
  const notice = el('p', 'mc-view-notice');
  notice.setAttribute('role', 'status');
  body.prepend(notice);
  root.replaceChildren(gate, body);
  app.applyDom?.(root);

  const view = {
    key, apiKey, root, gate, gateText, modeButton, body, notice, data: null, live: {},
    dataSyncedAtSec: 0, liveSyncedAtSec: 0,
    generation: 0, seq: 0, revision: 0, controller: null, filterTimer: null, wsTimer: null,
    loadingTimer: null, loadingShown: false, progressTimer: null, progressShown: false,
    dirty: true, pending: null, error: '', page: 0,
    chapter: '', category: '', selected: null, dragFrom: null, slots: new Map(),
    coordDirty: new Set(), wallet: null, cards: new Map(), quantities: new Map(),
    invSubTab: 'backpack', container: null, containerPending: false,
    vmSubTab: 'catalog', coordsOpen: false, showAllCoins: false,
    parts: Object.fromEntries(Array.from(body.querySelectorAll('[data-part]'),
      (node) => [node.dataset.part, node])),
  };
  views[key] = view;

  root.addEventListener('click', (event) => {
    const control = event.target.closest('button[data-action]');
    if (!control || control.disabled || !root.contains(control)) return;
    const action = control.dataset.action;
    if (action === 'mode') {
      app.switchMode('gtnh_interactive').catch((error) => {
        if (!cancelled(error) && error?.status !== 401) app.showToast('error', error.message);
      });
    } else if (usable(view)) {
      actions[action]?.(view, actionData.get(control), control);
    }
  });
  attachItemTooltips(root);

  if (view.parts.search) {
    view.parts.search.addEventListener('input', () => changeFilter(view, 220));
    view.parts.only.addEventListener('change', () => changeFilter(view));
  }
  return view;
}

export function usable(_view) {
  const { active, activeId } = gtnhState;
  return activeId !== null && active?.mode === 'gtnh_interactive';
}

export function renderGate(view) {
  const { activeId } = gtnhState;
  const ready = usable(view);
  visible(view.gate, !ready);
  visible(view.body, ready);
  visible(view.modeButton, !ready && activeId !== null);
  view.modeButton.textContent = t('inst.switch_gtnh_btn');
  view.gateText.textContent = activeId === null
    ? t('gtnh.no_instance')
    : t('gtnh.mode_required');
}

export function snapshot(view) {
  return { ...view.data, ...view.live };
}

export function syncBadges(view) {
  const { badges, inventory, tab } = gtnhState;
  const data = snapshot(view);
  if (view.key === 'inventory' && Number.isFinite(data.free_slots)) badges.inv = data.free_slots;
  if (view.apiKey === 'quests' && Number.isFinite(data.claimable_count)) badges.quests = data.claimable_count;
  if (view.key === 'vending' && typeof data.session_open === 'boolean') {
    badges.vendingOpen = data.session_open;
    if (inventory && tab === 'inventory') gtnhHooks.renderContainer?.(inventory);
  }
}

export function publishBadges() {
  gtnhState.app.updateTabBadges({ ...gtnhState.badges });
}

export function clearVisualTimers(view) {
  clearTimeout(view.loadingTimer);
  clearTimeout(view.progressTimer);
  view.loadingTimer = view.progressTimer = null;
  view.loadingShown = false;
  view.progressShown = false;
}

export function renderNotice(view) {
  const loading = Boolean(!view.error && !view.data && view.controller);
  if (!loading) {
    clearTimeout(view.loadingTimer);
    view.loadingTimer = null;
    view.loadingShown = false;
  } else if (!view.loadingShown && view.loadingTimer == null) {
    view.loadingTimer = setTimeout(() => {
      view.loadingTimer = null;
      if (!view.error && !view.data && view.controller && gtnhState.tab === view.key) {
        view.loadingShown = true;
        renderNotice(view);
      }
    }, 200);
  }
  const message = view.error || (loading && view.loadingShown ? t('gtnh.loading') : '');
  view.notice.textContent = message;
  view.notice.classList.toggle('is-loading', Boolean(!view.error && message));
  view.notice.classList.toggle('is-error', Boolean(view.error));
  visible(view.notice, Boolean(message));
}

export function render(view, full = true) {
  renderGate(view);
  if (gtnhState.tab !== view.key || !usable(view)) return;
  const data = snapshot(view);
  renderNotice(view);
  if (view.key === 'inventory') {
    gtnhHooks.renderInventory?.(view, data);
    gtnhHooks.renderContainer?.(view);
  }
  if (view.key === 'quests') gtnhHooks.renderQuests?.(view, data, full);
  if (view.key === 'quests-2d') gtnhHooks.renderQuests2D?.(view, data);
  if (view.key === 'vending') gtnhHooks.renderVending?.(view, data, full);
  updateButtons(view);
}

export function endpoint(view, suffix = '') {
  const { activeId } = gtnhState;
  return `/api/instances/${encodeURIComponent(activeId)}/${view.apiKey}${suffix}`;
}

export function query(view) {
  if (view.key === 'inventory') return '';
  if (view.key === 'quests-2d') return `?${new URLSearchParams({ chapter: view.chapter })}`;
  const params = new URLSearchParams({ search: view.parts.search.value.trim() });
  if (view.key === 'quests') {
    params.set('chapter', view.chapter);
    params.set('only_claimable', String(view.parts.only.checked));
    params.set('offset', String(view.page * PAGE_SIZE));
    params.set('limit', String(PAGE_SIZE));
  } else {
    params.set('category', view.category);
    params.set('only_available', String(view.parts.only.checked));
  }
  return `?${params}`;
}

export function invalidate(view) {
  view.seq += 1;
  view.controller?.abort();
  view.controller = null;
  clearTimeout(view.wsTimer);
  clearTimeout(view.filterTimer);
  view.wsTimer = view.filterTimer = null;
}

export async function load(view) {
  const { app, tab } = gtnhState;
  if (!view || tab !== view.key || !usable(view)) return;
  invalidate(view);
  const seq = view.seq;
  const epoch = view.generation;
  const revision = view.revision;
  const controller = new AbortController();
  const current = () => view.generation === epoch && view.seq === seq && usable(view);
  view.controller = controller;
  view.error = '';
  view.dirty = false;
  renderNotice(view);
  try {
    const get = (path) => app.apiFetch(path, { signal: controller.signal });
    // An unmatched chapter returns the chapter list without the whole quest library.
    const suffix = view.key === 'quests-2d' && !view.chapter ? '?chapter=-' : query(view);
    let data = await get(endpoint(view) + suffix);
    if (!current()) return;
    while (view.key === 'quests' && data.matched_quests != null && view.page > lastPageOf(data.matched_quests)) {
      // A claim or sync can remove the last page while it is open.
      view.page = lastPageOf(data.matched_quests);
      data = await get(endpoint(view) + query(view));
      if (!current()) return;
    }
    if (view.key === 'quests-2d') {
      const chapters = array(data.chapters);
      if (!chapters.some((chapter) => String(chapter.id) === view.chapter)) {
        const first = chapters.find((chapter) => gtnhHooks.questEntries(chapter).length) ?? chapters[0];
        view.chapter = first ? String(first.id) : '';
        if (first) data = await get(endpoint(view) + query(view));
        if (!current()) return;
      }
      view.loadedChapter = view.chapter;
    }
    const fetchedAt = Date.now() / 1000;
    view.data = data;
    view.dataSyncedAtSec = fetchedAt;
    if (view.apiKey === 'quests') gtnhHooks.syncPresetSnapshot?.(view, data);
    if (view.revision === revision) {
      view.live = {};
      view.liveSyncedAtSec = fetchedAt;
    }
    syncBadges(view);
    publishBadges();
    const targets = view.key === 'vending' ? gtnhHooks.loadMissingTargets?.(view, data, get, current) : null;
    render(view);
    if (targets) await targets;
  } catch (error) {
    if (current() && !cancelled(error)) {
      view.error = String(error?.data?.message || error?.message || t('gtnh.load_failed'));
      view.dirty = true;
    }
  } finally {
    if (current()) {
      view.controller = null;
      renderNotice(view);
      if (view.dirty && !view.error) scheduleRefresh(view);
    }
  }
}

export function changeFilter(view, delay = 0) {
  invalidate(view);
  view.page = 0;
  view.dirty = true;
  if (gtnhState.tab !== view.key) return;
  if (delay) view.filterTimer = setTimeout(() => load(view), delay);
  else void load(view);
}

export function scheduleRefresh(view) {
  if (!view || !usable(view)) return;
  view.dirty = true;
  if (gtnhState.tab !== view.key || view.wsTimer != null || view.filterTimer != null || view.controller) return;
  view.wsTimer = setTimeout(() => load(view), 120);
}

export function refreshWrite(view, options, inventoryRevision) {
  if (view.key !== 'inventory' || view.revision === inventoryRevision) scheduleRefresh(view);
  if (view.apiKey === 'quests') {
    scheduleRefresh(views[view.key === 'quests' ? 'quests-2d' : 'quests']);
  }
  if (options.inventory && views.inventory?.revision === inventoryRevision) scheduleRefresh(views.inventory);
}

export async function write(view, suffix, body, message, options = {}) {
  const { app, active, questBinding } = gtnhState;
  if (!usable(view) || view.pending || (view.apiKey === 'quests' && questBinding.pending)) return;
  const epoch = view.generation;
  const inventoryRevision = views.inventory?.revision;
  const id = active?.id;
  const url = endpoint(view, suffix);
  const pending = { suffix };
  const current = () => view.generation === epoch && usable(view);
  const post = (payload) => app.apiMutateWithPin(url, payload, id);
  view.pending = pending;
  if (view.apiKey === 'quests') gtnhHooks.renderPresetBars?.();
  else updateButtons(view);
  try {
    let result;
    try {
      result = await post(body);
    } catch (error) {
      if (!current() || cancelled(error)) return;
      if (!options.claim || body.drop_after_claim || error?.status !== 409 || error.data?.code !== 'inventory_full') throw error;
      const needed = error.data.needed ?? error.data.needed_slots ?? options.estimated ?? t('common.unknown');
      const free = error.data.free ?? error.data.free_slots ?? snapshot(view).free_slots ?? t('common.unknown');
      const confirmed = await app.confirmDialog({
        title: t('quest.overflow_title'),
        message: t('quest.overflow_msg', { free, needed }),
        confirmText: t('quest.overflow_confirm'),
        danger: true,
      });
      if (!confirmed || !current()) return;
      result = await post({ ...body, force: true });
    }
    if (!current()) return;
    options.after?.(result);
    const emptyClaim = options.claim && Array.isArray(result.claimed_ids) && result.claimed_ids.length === 0;
    app.showToast(emptyClaim ? 'info' : 'success', typeof message === 'function' ? message(result) : message);
    refreshWrite(view, options, inventoryRevision);
  } catch (error) {
    if (!current() || cancelled(error)) return;
    if (options.claim && error?.status === 409 && error.data?.code === 'preset_conflict') {
      app.showToast('warning', t('qpreset.toast_conflict'));
      gtnhHooks.refreshQuestSnapshots?.();
    } else if (options.claim && error?.status === 400 && error.data?.code === 'no_preset') {
      app.showToast('warning', t('qpreset.toast_no_preset'));
      gtnhHooks.refreshQuestSnapshots?.();
    } else if (options.claim && error?.status === 409 && error.data?.code === 'choice_required') {
      app.showToast('warning', t('quest.choice_required_toast'));
    } else if (body.drop_after_claim && error?.data?.code === 'inventory_full') {
      const partial = array(error.data.claimed_ids).length;
      app.showToast('warning', t('quest.inv_full_drop_toast', {
        partial: partial ? `${gtnhHooks.questDropMessage?.(error.data) ?? ''} ` : '',
      }));
      if (partial) refreshWrite(view, options, inventoryRevision);
    } else {
      app.showToast('error', String(error?.data?.message || error?.message || t('gtnh.action_failed')));
    }
  } finally {
    if (view.pending === pending) {
      view.pending = null;
      if (view.key === 'inventory') render(view);
      else {
        options.settled?.();
        if (view.apiKey === 'quests') gtnhHooks.renderPresetBars?.();
        else updateButtons(view);
      }
    }
  }
}
