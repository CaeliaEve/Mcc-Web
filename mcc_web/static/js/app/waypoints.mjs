import {
  $, alertBadge, asObject, click, confirmDialog, create, getLang, numberFrom,
  on, setDrawer, showToast, t, text, visible,
} from '../core/dom.mjs';
import { copyClipboardText, errorMessage } from '../core/format.mjs';
import { apiFetch, apiMutateWithPin, appState, getActiveInstance, instanceUrl, mutateWithPin, reportError } from '../core/api.mjs';

const wpCategories = [
  ['', 'all'],
  ['death', 'death'],
  ['vein', 'vein'],
  ['machine', 'machine'],
  ['vending', 'vending'],
  ['custom', 'custom'],
];

const wpCategoryTones = {
  death: 'redstone',
  vein: 'gold',
  machine: 'emerald',
  vending: 'emerald',
  custom: 'muted',
};

let waypointsModal = null;
const waypointsHooks = { getKnownSeed: null };

export function configureWaypointsHooks(hooks) {
  Object.assign(waypointsHooks, hooks);
}

export function isWaypointsOpen() {
  return Boolean(waypointsModal);
}

export function syncWaypointsSeed(seed) {
  if (waypointsModal && seed != null && waypointsModal.knownSeed !== seed) {
    waypointsModal.knownSeed = seed;
    renderWaypoints();
  }
}

export function openWaypoints() {
  if (!appState.authenticated || waypointsModal) return;
  if (appState.activeId == null) {
    showToast('info', t('inst.select_first'));
    return;
  }
  setDrawer(false);
  waypointsModal = {
    focus: document.activeElement,
    category: '',
    busy: false,
    items: [],
    knownSeed: waypointsHooks.getKnownSeed?.(appState.activeId) ?? null,
    currentPos: null,
    status: null,
  };
  $('waypoints-form').reset();
  text('waypoints-form-error', '');
  renderWaypoints();
  visible('waypoints-modal', true);
  $('btn-close-waypoints').focus();
  return loadWaypoints();
}

export function closeWaypoints() {
  if (!waypointsModal) return;
  const { focus } = waypointsModal;
  visible('waypoints-modal', false);
  $('waypoints-form').reset();
  text('waypoints-form-error', '');
  text('waypoints-status', '');
  $('waypoints-list').replaceChildren();
  waypointsModal = null;
  if (appState.authenticated) focus?.focus();
}

function setWaypointsStatus(key, kind, rawText) {
  if (!waypointsModal) return;
  waypointsModal.status = (key || rawText) ? { key, kind, text: rawText } : null;
  const st = waypointsModal.status;
  text('waypoints-status', st ? (st.text ?? t(st.key)) : '');
  $('waypoints-status').classList.toggle('is-error', st?.kind === 'error');
  $('waypoints-status').classList.toggle('is-success', st?.kind === 'success');
}

export async function loadWaypoints() {
  const state = waypointsModal;
  const id = appState.activeId;
  if (!state || id == null) return;
  state.busy = true;
  setWaypointsStatus('wp.loading');
  const suffix = state.category ? `/waypoints?category=${encodeURIComponent(state.category)}` : '/waypoints';
  try {
    const data = await apiFetch(instanceUrl(id, suffix));
    if (waypointsModal !== state || appState.activeId !== id) return;
    state.items = Array.isArray(data?.waypoints) ? data.waypoints : [];
    state.knownSeed = data?.known_seed ?? waypointsHooks.getKnownSeed?.(id) ?? null;
    state.currentPos = asObject(data?.current_pos) ? data.current_pos : null;
    setWaypointsStatus(null);
    renderWaypoints();
  } catch (error) {
    if (waypointsModal === state && appState.activeId === id) {
      setWaypointsStatus(null, 'error', error?.data?.error || errorMessage(error) || t('wp.load_failed'));
    }
  } finally {
    if (waypointsModal === state) state.busy = false;
  }
}

export function renderWaypoints() {
  if (!waypointsModal) return;
  const inst = getActiveInstance();
  text('waypoints-instance-badge', inst ? `${inst.name} (${inst.id})` : (appState.activeId || '—'));
  const seedStr = waypointsModal.knownSeed != null ? String(waypointsModal.knownSeed).trim() : '';
  const hasSeed = Boolean(seedStr);
  text('waypoints-seed-value', hasSeed ? seedStr : t('wp.seed_uncaptured'));
  visible('btn-copy-seed', hasSeed);

  const pos = waypointsModal.currentPos;
  text('waypoints-pos-hint', pos
    ? t('wp.pos_current', { dim: pos.dim ?? 0, x: pos.x, y: pos.y, z: pos.z })
    : t('wp.pos_offline'));

  for (const [cat, suffix] of wpCategories) {
    const btn = $(`btn-wp-cat-${suffix}`);
    const selected = waypointsModal.category === cat;
    btn.classList.toggle('is-active', selected);
    btn.setAttribute('aria-pressed', String(selected));
  }

  const ordered = [...waypointsModal.items].reverse();
  const rows = ordered.map((wp) => {
    const row = create('li', 'mc-wp-row');
    const head = create('div', 'mc-wp-row-head');
    const catKey = `wp.cat_${wp.category}`;
    const catLabel = t(catKey) === catKey ? wp.category : t(catKey);
    head.append(
      alertBadge(catLabel, wpCategoryTones[wp.category] || 'muted'),
      create('strong', 'mc-wp-label', wp.label),
      create('code', 'mc-wp-coords', `DIM ${wp.dim} (${wp.x}, ${wp.y}, ${wp.z})`),
    );
    const meta = create('div', 'mc-wp-row-meta');
    if (wp.created_at) {
      const date = new Date(wp.created_at);
      meta.append(create('time', 'mc-wp-time', Number.isNaN(date.getTime()) ? wp.created_at : date.toLocaleString(getLang())));
    }
    if (wp.note) meta.append(create('span', 'mc-wp-note', wp.note));

    const actions = create('div', 'mc-wp-row-actions');
    const copyBtn = create('button', 'mc-btn mc-btn-sm', t('wp.copy_coords'));
    copyBtn.type = 'button';
    copyBtn.addEventListener('click', async () => {
      const formatted = `${wp.x}, ${wp.y}, ${wp.z}`;
      const summary = `DIM ${wp.dim} (${formatted})`;
      const ok = await copyClipboardText(formatted);
      showToast(ok ? 'success' : 'info', t(ok ? 'wp.coords_copied' : 'wp.copy_failed', { coords: summary }));
    });
    const delBtn = create('button', 'mc-btn mc-btn-sm mc-btn-danger', t('common.delete'));
    delBtn.type = 'button';
    delBtn.addEventListener('click', () => { deleteWaypoint(wp).catch(reportError); });
    actions.append(copyBtn, delBtn);
    row.append(head, meta, actions);
    return row;
  });
  $('waypoints-list').replaceChildren(...rows);
  visible('waypoints-empty', !rows.length && !waypointsModal.busy);
}

export async function copyWorldSeed() {
  const seedStr = waypointsModal?.knownSeed != null ? String(waypointsModal.knownSeed).trim() : '';
  if (!seedStr) return;
  const ok = await copyClipboardText(seedStr);
  showToast(ok ? 'success' : 'info', ok ? t('wp.seed_copied') : t('wp.copy_failed', { coords: seedStr }));
}

export async function saveWaypoint() {
  const state = waypointsModal;
  const id = appState.activeId;
  if (!state || state.busy || id == null) return;
  text('waypoints-form-error', '');
  const label = $('wp-input-label').value.trim();
  if (!label || label.length > 120) {
    text('waypoints-form-error', t('wp.err_label'));
    $('wp-input-label').focus();
    return;
  }
  const category = $('wp-input-category').value || 'custom';
  const note = $('wp-input-note').value.trim();
  const dim = numberFrom('wp-input-dim');
  const x = numberFrom('wp-input-x');
  const y = numberFrom('wp-input-y');
  const z = numberFrom('wp-input-z');
  const coordsProvided = [x, y, z].filter((v) => v !== undefined).length;
  if (coordsProvided > 0 && coordsProvided < 3) {
    text('waypoints-form-error', t('wp.err_partial_coords'));
    return;
  }
  const body = { label, category, note };
  if (dim !== undefined) body.dim = Math.trunc(dim);
  if (coordsProvided === 3) {
    body.x = Math.trunc(x);
    body.y = Math.trunc(y);
    body.z = Math.trunc(z);
  }
  state.busy = true;
  $('btn-save-waypoint').disabled = true;
  try {
    await apiMutateWithPin(instanceUrl(id, '/waypoints'), body, id);
    if (waypointsModal !== state || appState.activeId !== id) return;
    $('waypoints-form').reset();
    $('wp-input-category').value = state.category || 'custom';
    showToast('success', t('wp.saved'));
    await loadWaypoints();
  } catch (error) {
    if (waypointsModal === state && error?.name !== 'AbortError' && error?.status !== 401) {
      const msg = error?.data?.code === 'offline'
        ? t('wp.err_offline_coords')
        : (error?.data?.error || errorMessage(error));
      text('waypoints-form-error', msg);
    }
  } finally {
    if (waypointsModal === state) {
      state.busy = false;
      $('btn-save-waypoint').disabled = false;
    }
  }
}

export async function deleteWaypoint(wp) {
  const state = waypointsModal;
  const id = appState.activeId;
  if (!state || state.busy || id == null) return;
  const confirmed = await confirmDialog({
    title: t('wp.delete_title'),
    message: t('wp.delete_confirm', { label: wp.label }),
    confirmText: t('common.delete'),
    danger: true,
  });
  if (!confirmed || waypointsModal !== state || appState.activeId !== id) return;
  state.busy = true;
  try {
    await mutateWithPin('DELETE', instanceUrl(id, `/waypoints/${encodeURIComponent(wp.id)}`), {}, id);
    if (waypointsModal !== state || appState.activeId !== id) return;
    showToast('success', t('wp.deleted'));
    await loadWaypoints();
  } finally {
    if (waypointsModal === state) state.busy = false;
  }
}

export function bindWaypointsControls() {
  click(['btn-open-waypoints', 'drawer-btn-waypoints'], openWaypoints);
  click(['btn-close-waypoints'], closeWaypoints);
  click(['btn-waypoints-refresh'], () => loadWaypoints());
  click(['btn-copy-seed'], () => { copyWorldSeed().catch(reportError); });
  on('waypoints-modal', 'click', (event) => {
    if (event.target === $('waypoints-modal')) closeWaypoints();
  });
  on('waypoints-filter-tabs', 'click', (event) => {
    const button = event.target.closest('button[data-wp-cat]');
    if (!button || !waypointsModal) return;
    const next = button.dataset.wpCat ?? '';
    if (waypointsModal.category === next) return;
    waypointsModal.category = next;
    renderWaypoints();
    loadWaypoints();
  });
  on('waypoints-form', 'input', () => text('waypoints-form-error', ''));
  on('waypoints-form', 'submit', (event) => {
    event.preventDefault();
    saveWaypoint().catch(reportError);
  });
}
