import {
  $, alertBadge, asObject, click, create, isVisible, on, setDrawer,
  showToast, t, text, visible,
} from '../core/dom.mjs';
import { errorMessage, formatByteSize } from '../core/format.mjs';
import { apiFetch, apiMutateWithPin, appState, getActiveInstance, instanceUrl, reportError } from '../core/api.mjs';

let packetTap = null;
const packetTapHooks = { onCloseOps: null };

export function configurePacketTapHooks(hooks) {
  Object.assign(packetTapHooks, hooks);
}

export function isPacketTapOpen() {
  return Boolean(packetTap);
}

export function openPacketTap() {
  if (!appState.authenticated) return;
  if (appState.activeId == null) {
    showToast('info', t('inst.select_first'));
    return;
  }
  setDrawer(false);
  if (isVisible('ops-modal')) packetTapHooks.onCloseOps?.();
  if (packetTap) return loadPacketTap();
  packetTap = {
    focus: document.activeElement,
    dir: 'all',
    busy: false,
    stats: null,
    entries: [],
    status: null,
  };
  $('ptap-filter-channel').value = '';
  $('ptap-include-skipped').checked = true;
  renderPacketTap();
  visible('packet-tap-modal', true);
  $('btn-close-packet-tap').focus();
  return loadPacketTap();
}

export function closePacketTap() {
  if (!packetTap) return;
  const { focus } = packetTap;
  visible('packet-tap-modal', false);
  $('ptap-entries-body').replaceChildren();
  $('ptap-channels-bar').replaceChildren();
  text('ptap-status', '');
  packetTap = null;
  if (appState.authenticated) focus?.focus();
}

function setPacketTapStatus(key, kind, rawText) {
  if (!packetTap) return;
  packetTap.status = (key || rawText) ? { key, kind, text: rawText } : null;
  const st = packetTap.status;
  text('ptap-status', st ? (st.text ?? t(st.key)) : '');
  $('ptap-status').classList.toggle('is-error', st?.kind === 'error');
  $('ptap-status').classList.toggle('is-success', st?.kind === 'success');
}

export async function loadPacketTap() {
  const state = packetTap;
  const id = appState.activeId;
  if (!state || id == null) return;
  state.busy = true;
  setPacketTapStatus('ptap.loading');
  const params = new URLSearchParams({
    limit: '100',
    dir: state.dir,
    include_skipped: String($('ptap-include-skipped').checked),
  });
  const channel = $('ptap-filter-channel').value.trim();
  if (channel) params.set('channel', channel);
  try {
    const data = await apiFetch(instanceUrl(id, `/packet-tap?${params}`));
    if (packetTap !== state || appState.activeId !== id) return;
    state.stats = asObject(data?.stats) ? data.stats : null;
    state.entries = Array.isArray(data?.entries) ? data.entries : [];
    setPacketTapStatus(null);
    renderPacketTap();
  } catch (error) {
    if (packetTap === state && appState.activeId === id) {
      setPacketTapStatus(null, 'error', error?.data?.error || errorMessage(error) || t('ptap.load_failed'));
    }
  } finally {
    if (packetTap === state) state.busy = false;
  }
}

export async function clearPacketTap() {
  const state = packetTap;
  const id = appState.activeId;
  if (!state || state.busy || id == null) return;
  state.busy = true;
  $('btn-ptap-clear').disabled = true;
  try {
    await apiMutateWithPin(instanceUrl(id, '/packet-tap/clear'), {}, id);
    if (packetTap !== state || appState.activeId !== id) return;
    showToast('success', t('ptap.cleared'));
    await loadPacketTap();
  } finally {
    if (packetTap === state) {
      state.busy = false;
      $('btn-ptap-clear').disabled = false;
    }
  }
}

export function renderPacketTap() {
  if (!packetTap) return;
  const inst = getActiveInstance();
  text('ptap-instance-badge', inst ? `${inst.name} (${inst.id})` : (appState.activeId || '—'));

  for (const dir of ['all', 's2c', 'c2s']) {
    const btn = $(`btn-ptap-dir-${dir}`);
    const selected = packetTap.dir === dir;
    btn.classList.toggle('is-active', selected);
    btn.setAttribute('aria-pressed', String(selected));
  }

  const stats = packetTap.stats || {};
  const rxPkts = Number(stats.total_rx) || 0;
  const txPkts = Number(stats.total_tx) || 0;
  const skippedPkts = Number(stats.skipped_rx) || 0;
  const rxBytes = Number(stats.bytes_rx) || 0;
  const txBytes = Number(stats.bytes_tx) || 0;
  const skippedBytes = Number(stats.bytes_skipped) || 0;
  const pct = rxBytes > 0 ? Math.round((100 * skippedBytes) / rxBytes) : 0;
  text('ptap-stat-rx', t('ptap.stat_rx', { packets: rxPkts, bytes: formatByteSize(rxBytes) }));
  text('ptap-stat-tx', t('ptap.stat_tx', { packets: txPkts, bytes: formatByteSize(txBytes) }));
  text('ptap-stat-skipped', t('ptap.stat_skipped', { packets: skippedPkts, bytes: formatByteSize(skippedBytes), pct }));
  text('ptap-stat-buffer', t('ptap.stat_buffer', { buffered: stats.buffered ?? 0, capacity: stats.capacity ?? 256 }));

  const chanObj = asObject(stats.channel_counts) ? stats.channel_counts : {};
  const topChans = Object.entries(chanObj)
    .sort((a, b) => (Number(b[1]) - Number(a[1])) || a[0].localeCompare(b[0]))
    .slice(0, 8);
  const activeChannel = $('ptap-filter-channel').value.trim();
  if (topChans.length) {
    const chips = [create('span', 'mc-ptap-chan-title', t('ptap.top_channels'))];
    for (const [chan, count] of topChans) {
      const chip = create('button', `mc-btn mc-btn-sm mc-ptap-chan-chip${activeChannel === chan ? ' is-active' : ''}`, `${chan} ×${count}`);
      chip.type = 'button';
      chip.addEventListener('click', () => {
        $('ptap-filter-channel').value = $('ptap-filter-channel').value.trim() === chan ? '' : chan;
        loadPacketTap();
      });
      chips.push(chip);
    }
    $('ptap-channels-bar').replaceChildren(...chips);
  } else {
    $('ptap-channels-bar').replaceChildren(create('span', 'mc-form-note', t('ptap.no_channels')));
  }

  const ordered = [...packetTap.entries].reverse();
  const rows = ordered.map((entry) => {
    const tr = create('tr', entry.skipped ? 'is-skipped' : '');
    const tdSeq = create('td', 'mc-ptap-cell-mono', String(entry.seq ?? '—'));
    const tdDir = create('td');
    tdDir.append(alertBadge(entry.dir === 'c2s' ? 'C2S' : 'S2C', entry.dir === 'c2s' ? 'gold' : 'emerald'));
    const tdPkt = create('td', 'mc-ptap-cell-mono');
    tdPkt.append(create('code', null, entry.packet_hex || '0x00'));
    const tdSize = create('td', 'mc-ptap-cell-mono', formatByteSize(entry.size));
    const tdState = create('td');
    tdState.append(alertBadge(
      t(entry.skipped ? 'ptap.state_skipped' : 'ptap.state_kept'),
      entry.skipped ? 'muted' : 'emerald',
    ));
    const tdChan = create('td', 'mc-ptap-cell-mono');
    if (entry.channel) tdChan.append(create('code', null, entry.channel));
    else tdChan.textContent = '—';
    const tdDisc = create('td', 'mc-ptap-cell-mono');
    if (entry.discriminator != null) {
      tdDisc.append(create('code', null, `0x${Number(entry.discriminator).toString(16).toUpperCase().padStart(2, '0')}`));
    } else {
      tdDisc.textContent = '—';
    }
    tr.append(tdSeq, tdDir, tdPkt, tdSize, tdState, tdChan, tdDisc);
    return tr;
  });
  $('ptap-entries-body').replaceChildren(...rows);
  visible('ptap-empty', !rows.length && !packetTap.busy);
}

export function bindPacketTapControls() {
  click(['btn-open-packet-tap', 'drawer-btn-packet-tap', 'btn-ops-open-packet-tap'], openPacketTap);
  click(['btn-close-packet-tap'], closePacketTap);
  click(['btn-ptap-refresh'], () => loadPacketTap());
  click(['btn-ptap-clear'], () => { clearPacketTap().catch(reportError); });
  on('packet-tap-modal', 'click', (event) => {
    if (event.target === $('packet-tap-modal')) closePacketTap();
  });
  on('ptap-dir-group', 'click', (event) => {
    const button = event.target.closest('button[value]');
    if (!button || !packetTap || packetTap.dir === button.value) return;
    packetTap.dir = button.value;
    renderPacketTap();
    loadPacketTap();
  });
  on('ptap-include-skipped', 'change', () => loadPacketTap());
  on('ptap-filter-channel', 'change', () => loadPacketTap());
  on('ptap-filter-channel', 'keydown', (event) => {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      loadPacketTap();
    }
  });
}
