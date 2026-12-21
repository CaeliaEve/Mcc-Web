import {
  $, alertBadge, announce, asObject, confirmDialog, create, numberFrom,
  setDrawer, showToast, t, text, visible,
} from '../core/dom.mjs';
import { errorMessage, formatUptime, renderMcFormattedLine } from '../core/format.mjs';
import {
  abort, apiFetch, apiMutateWithPin, appState, canWrite, getActiveInstance, gtnhTabs,
  instanceUrl, instances, isAdmin, modeLabel, mutateWithPin, notifyViews, pins,
  playerName, renderPinBadge, reportError, run, serviceAddress, statusOf,
  tabs, updateTabBadges,
} from '../core/api.mjs';
import { connectSocket, getSocket, lastLogSeqByInstance, sendSubscribeView, sendSwitch } from '../core/ws.mjs';
import { authPrompts, maybeOpenMsAuthModal, receiveAuthPrompt, renderAuthPrompt } from './auth.mjs';
import { appendLogs, clearConsole, logEntriesByInstance, resetTerminalInputDraft, scrollConsole } from './terminal.mjs';
import { afkMeta, afkStates, loadAfkConfig, renderAfkControls, renderAfkStatus, resetAfkFormState } from './afk.mjs';
import { loadTelemetry, receiveTelemetry, renderTelemetry, setAstroPopover, setNearbyPopover, setPlayersPopover, telemetryStates } from './telemetry.mjs';
import { getAlertsState, renderAlertChannels, renderAlertInstances } from './alerts.mjs';
import { closeWaypoints, isWaypointsOpen, loadWaypoints } from './waypoints.mjs';
import { closePacketTap, isPacketTapOpen, loadPacketTap } from './packet_tap.mjs';
import {
  closeFtbModal, ftbStates, isFtbModalOpen, receiveFtbStats,
  renderFtbIndicators, resetFtbModalForInstance,
} from './ftb.mjs';
import { renderMobileNav } from './mobile.mjs';

export const pingStates = new Map();
export const avatarLoadStates = new Map();

let rosterRequest = 0;
let addInstanceFocus = null;
let addAutostartTouched = false;
let editInstanceFocus = null;
let editingInstanceId = null;

export function getEditingInstanceId() {
  return editingInstanceId;
}

export function markAddAutostartTouched() {
  addAutostartTouched = true;
}

export function mergeInstance(id, record, previous) {
  const values = {
    ...(asObject(record.config) ? record.config : {}),
    ...record,
    ...(asObject(record.status) ? record.status : {}),
  };
  const host = values.server_host ?? values.host ?? values.server?.host;
  const port = values.server_port ?? values.port ?? values.server?.port;
  const player = values.player ?? values.player_name ?? values.username;
  const dim = values.dim ?? values.dimension;
  const copy = { ...previous, ...values, id };
  copy.name = values.name ?? previous?.name ?? id;
  copy.state = values.state ?? (typeof values.status === 'string' ? values.status : previous?.state);
  copy.mode = values.mode ?? previous?.mode ?? 'afk';
  if (host != null) copy.server_host = host;
  if (port != null) copy.server_port = port;
  if (player != null) copy.player = player;
  if (dim != null) copy.dim = dim;
  for (const key of ['config', 'status', 'password', 'account_password', 'pin', 'token']) delete copy[key];
  return copy;
}

export function avatar(name) {
  let hash = 0;
  for (const character of String(name)) hash = (Math.imul(hash, 31) + character.codePointAt(0)) >>> 0;
  const hue = hash % 360;
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  const attributes = {
    viewBox: '0 0 8 8', width: '24', height: '24', class: 'mc-roster-avatar mc-pixel-art',
    'shape-rendering': 'crispEdges', 'aria-hidden': 'true',
  };
  for (const [key, value] of Object.entries(attributes)) svg.setAttribute(key, value);
  const shapes = [
    ['M0 0h8v8H0z', '#b98262'],
    ['M0 0h8v3H7v1H6V3H2v1H1V3H0z', `hsl(${hue} 40% 30%)`],
    ['M0 0h8v1H0zM2 1h2v1H2z', `hsl(${hue} 42% 42%)`],
    ['M1 4h2v1H1zM5 4h2v1H5z', '#f1e8da'],
    ['M2 4h1v1H2zM5 4h1v1H5z', '#4c416f'],
    ['M3 5h2v1H3zM2 6h1v2H2zM5 6h1v2H5zM3 7h2v1H3z', '#79503f'],
  ];
  for (const [d, fill] of shapes) {
    const pixel = document.createElementNS(ns, 'path');
    pixel.setAttribute('d', d);
    pixel.setAttribute('fill', fill);
    svg.append(pixel);
  }
  return svg;
}

function hashStringHex(value) {
  let hash = 2166136261;
  for (const ch of String(value || '')) {
    hash ^= ch.codePointAt(0);
    hash = Math.imul(hash, 16777619) >>> 0;
  }
  return hash.toString(16).padStart(8, '0');
}

export function instanceAvatarUrl(instance) {
  if (!instance || instance.id == null) return null;
  const accountType = String(instance.account_type ?? instance.auth_type ?? '').toLowerCase();
  if (accountType !== 'microsoft' && accountType !== 'yggdrasil') return null;
  const key = `${accountType}|${instance.player_uuid || ''}|${playerName(instance)}|${instance.auth_server_url || ''}`;
  return `${instanceUrl(instance.id, '/avatar')}?v=${hashStringHex(key)}`;
}

export function instanceAvatar(instance) {
  const wrap = create('span', 'mc-avatar');
  wrap.setAttribute('aria-hidden', 'true');
  const src = instanceAvatarUrl(instance);
  if (!src || avatarLoadStates.get(src) === 'fail') {
    wrap.append(avatar(instance?.name || instance?.id || 'Player'));
    return wrap;
  }
  const loaded = avatarLoadStates.get(src) === 'ok';
  const fallback = loaded ? null : avatar(instance?.name || instance?.id || 'Player');
  if (fallback) wrap.append(fallback);

  const img = create('img', `mc-roster-avatar mc-pixel-art${loaded ? '' : ' is-loading'}`);
  img.src = src;
  img.width = 28;
  img.height = 28;
  img.alt = '';
  img.decoding = 'async';
  img.addEventListener('load', () => {
    avatarLoadStates.set(src, 'ok');
    img.classList.remove('is-loading');
    fallback?.remove();
  }, { once: true });
  img.addEventListener('error', () => {
    avatarLoadStates.set(src, 'fail');
    img.remove();
    if (!wrap.childElementCount) {
      wrap.append(avatar(instance?.name || instance?.id || 'Player'));
    }
  }, { once: true });
  wrap.append(img);
  return wrap;
}

export function rosterCard(instance) {
  const card = create('div', 'mc-roster-card mc-roster-item');
  const selected = instance.id === appState.activeId;
  card.classList.toggle('is-active', selected);
  const [state, label] = statusOf(instance);
  const select = create('button', 'mc-roster-select');
  select.type = 'button';
  select.setAttribute('aria-pressed', String(selected));
  const lamp = create('span', `mc-lamp is-${state}`);
  lamp.title = label;
  lamp.setAttribute('aria-label', label);
  const info = create('span', 'mc-roster-info');
  info.append(create('strong', 'mc-roster-name', instance.name),
    create('span', 'mc-roster-meta', `${playerName(instance)} · ${serviceAddress(instance)}`));
  select.append(instanceAvatar(instance), lamp, info,
    create('span', `mc-badge mc-badge-${instance.mode === 'gtnh_interactive' ? 'gtnh' : 'afk'}`, modeLabel(instance.mode)));
  if (instance.has_pin) select.append(create('span', 'mc-badge mc-badge-pin', 'PIN'));
  select.addEventListener('click', () => {
    setDrawer(false);
    selectInstance(instance.id);
  });
  card.append(select);
  if (isAdmin()) {
    const actions = create('div', 'mc-roster-actions');
    const editBtn = create('button', 'mc-btn mc-btn-sm mc-roster-edit', t('sidebar.edit'));
    editBtn.type = 'button';
    editBtn.setAttribute('aria-label', t('inst.edit_aria', { name: instance.name }));
    editBtn.addEventListener('click', () => openEditInstance(instance));
    actions.append(editBtn);
    if (instance.id !== 'default') {
      const button = create('button', 'mc-btn mc-btn-sm mc-btn-danger mc-roster-delete', t('sidebar.delete'));
      button.type = 'button';
      button.setAttribute('aria-label', t('inst.delete_aria', { name: instance.name }));
      button.addEventListener('click', run(() => deleteInstance(instance)));
      actions.append(button);
    }
    card.append(actions);
  }
  return card;
}

export function renderRoster() {
  const snapshot = [...instances.values()];
  for (const id of ['instance-roster-list', 'drawer-bot-roster']) {
    $(id).replaceChildren(...snapshot.map(rosterCard));
  }
  const onlineCount = snapshot.filter((instance) => statusOf(instance)[0] === 'online').length;
  text('roster-online-summary', t('sidebar.online_count', { count: onlineCount }));
}

export function renderActive() {
  const instance = getActiveInstance();
  const [state, stateLabel] = statusOf(instance);
  const lamp = $('top-status-lamp');
  for (const value of ['online', 'starting', 'offline']) lamp.classList.toggle(`is-${value}`, state === value);
  for (const id of ['top-status-badge', 'status-badge']) {
    for (const value of ['online', 'starting', 'offline']) $(id).classList.toggle(`mc-badge-${value}`, state === value);
    text(id, stateLabel);
  }
  const player = playerName(instance);
  const server = serviceAddress(instance);
  const dim = instance?.dim ?? 0;
  const dimension = /^dim\b/i.test(String(dim)) ? dim : `DIM ${dim}`;
  const mode = instance ? modeLabel(instance.mode) : '—';
  text('top-active-player', player);
  text('active-bot-player', player);
  text('top-active-server', server);
  text('active-bot-server', server);
  text('top-active-dim', dimension);
  text('active-bot-dim', dimension);
  const authType = instance?.account_type ?? instance?.auth_type;
  text('active-bot-auth', ({
    yggdrasil: t('auth_type.yggdrasil'),
    microsoft: t('auth_type.microsoft'),
    offline: t('auth_type.offline'),
  })[authType] || authType || '—');
  text('active-bot-mode', mode);
  if (instance) {
    const drawerLamp = create('span', `mc-lamp is-${state}`);
    drawerLamp.setAttribute('aria-hidden', 'true');
    $('drawer-active-summary').replaceChildren(drawerLamp,
      document.createTextNode(` ${instance.name} · ${player} · ${stateLabel} · ${mode} · ${server} · ${dimension} · `),
      create('span', '', formatUptime(instance.uptime_seconds)));
  } else {
    text('drawer-active-summary', '—');
  }
  renderUptime();
  renderFtbIndicators();
  renderPinBadge();
  const busy = state !== 'offline';
  const writable = canWrite();
  for (const id of ['btn-start', 'drawer-btn-start']) $(id).disabled = !instance || busy || !writable;
  for (const id of ['btn-stop', 'drawer-btn-stop']) $(id).disabled = !instance || !busy || instance.state === 'stopping' || !writable;
  const pingBusy = Boolean(instance && pingStates.get(instance.id)?.busy);
  for (const id of ['btn-top-ping', 'btn-ping-instance', 'drawer-btn-ping']) {
    $(id).disabled = !instance || pingBusy;
  }
  renderInstancePing();
  for (const [suffix, value] of [['afk', 'afk'], ['gtnh', 'gtnh_interactive']]) {
    for (const prefix of ['btn', 'drawer-btn']) {
      const button = $(`${prefix}-mode-${suffix}`);
      const selected = instance?.mode === value;
      button.disabled = !instance || !writable;
      button.classList.toggle('is-active', selected);
      button.setAttribute('aria-pressed', String(selected));
    }
  }
  for (const tab of gtnhTabs) {
    const locked = instance?.mode === 'afk';
    $(`tab-${tab}`).classList.toggle('is-locked', locked);
    $(`tab-${tab}`).title = locked ? t('tab.locked_gtnh_click') : '';
  }
  for (const id of ['btn-send', 'cmd-input']) {
    $(id).disabled = !instance || !writable;
  }
  renderAfkControls();
}

export function renderUptime() {
  const value = formatUptime(getActiveInstance()?.uptime_seconds);
  text('uptime-value', value);
  if (appState.activeId != null && $('drawer-active-summary').lastElementChild) {
    $('drawer-active-summary').lastElementChild.textContent = value;
  }
}

export function tickUptime() {
  for (const instance of instances.values()) {
    if (instance.state === 'running' || instance.in_game === 'online' || instance.in_game === true) {
      instance.uptime_seconds = (Number(instance.uptime_seconds) || 0) + 1;
    }
  }
  renderUptime();
}

export function forgetInstance(id) {
  instances.delete(id);
  pins.delete(id);
  afkStates.delete(id);
  telemetryStates.delete(id);
  ftbStates.delete(id);
  pingStates.delete(id);
  const prefix = `${instanceUrl(id, '/avatar')}?`;
  for (const key of avatarLoadStates.keys()) {
    if (key.startsWith(prefix)) avatarLoadStates.delete(key);
  }
  authPrompts.delete(id);
  lastLogSeqByInstance.delete(id);
  logEntriesByInstance.delete(id);
}

export async function loadInstances(preferredId) {
  const request = ++rosterRequest;
  const version = appState.sessionVersion;
  const response = await apiFetch('/api/instances');
  if (request !== rosterRequest || version !== appState.sessionVersion) return false;
  const list = response?.instances ?? response;
  const records = Array.isArray(list)
    ? list.map((record) => [record?.id ?? record?.instance_id, record])
    : Object.entries(asObject(list) ? list : {});
  const next = new Map();
  for (const [key, record] of records) {
    if (key == null || !asObject(record)) continue;
    const id = String(key);
    const merged = mergeInstance(id, record, instances.get(id));
    next.set(id, merged);
    if (Object.hasOwn(record, 'pending_auth') || Object.hasOwn(record.status || {}, 'pending_auth')) {
      receiveAuthPrompt(id, record.pending_auth ?? record.status?.pending_auth, false);
    }
    if (asObject(record.telemetry ?? record.status?.telemetry)) {
      receiveTelemetry(id, record.telemetry ?? record.status?.telemetry, true);
    }
    if (asObject(record.ftb_stats ?? record.status?.ftb_stats)) {
      receiveFtbStats(id, record.ftb_stats ?? record.status?.ftb_stats, true);
    }
  }
  for (const id of instances.keys()) {
    if (!next.has(id)) forgetInstance(id);
  }
  instances.clear();
  for (const [id, instance] of next) instances.set(id, instance);
  const alerts = getAlertsState();
  if (alerts?.ready) renderAlertChannels();
  if (alerts?.form) renderAlertInstances();
  const target = [preferredId, appState.activeId, 'default'].find((id) => instances.has(id))
    ?? instances.keys().next().value ?? null;
  selectInstance(target);
  connectSocket();
  return true;
}

export function selectInstance(id) {
  if (id != null && !instances.has(id)) return;
  const changed = id !== appState.activeId;
  appState.activeId = id;
  if (changed) {
    setPlayersPopover(false);
    setNearbyPopover(false);
    setAstroPopover(false);
    clearConsole();
    const socket = getSocket();
    const cachedLogs = id != null ? logEntriesByInstance.get(id) : null;
    if (cachedLogs?.length && socket?.readyState !== WebSocket.OPEN) appendLogs(cachedLogs);
    $('cmd-input').value = '';
    resetTerminalInputDraft();
    $('afk-config-form').reset();
    resetAfkFormState();
    visible('ms-auth-modal', false);
    updateTabBadges({ inv: 0, quests: 0, vendingOpen: false });
    if (socket?.readyState === WebSocket.OPEN) sendSwitch(socket);
    if (id != null) {
      loadAfkConfig(id).catch(reportError);
      loadTelemetry(id).catch(() => {});
    }
  }
  renderRoster();
  renderActive();
  renderAfkStatus();
  renderTelemetry();
  renderAuthPrompt();
  renderMobileNav();
  if (changed) {
    if (isWaypointsOpen()) {
      if (id == null) closeWaypoints();
      else loadWaypoints();
    }
    if (isPacketTapOpen()) {
      if (id == null) closePacketTap();
      else loadPacketTap();
    }
    if (isFtbModalOpen()) {
      if (id == null) closeFtbModal();
      else resetFtbModalForInstance();
    }
  }
  if (gtnhTabs.has(appState.activeTab) && getActiveInstance()?.mode !== 'gtnh_interactive') activateTab('terminal');
  notifyViews('onInstanceChanged', getActiveInstance());
}

export async function deleteInstance(instance) {
  setDrawer(false);
  const version = appState.sessionVersion;
  const confirmed = await confirmDialog({
    title: t('inst.delete_title'),
    message: t('inst.delete_confirm', { name: instance.name }),
    confirmText: t('common.delete'),
    danger: true,
  });
  if (!confirmed || version !== appState.sessionVersion || !instances.has(instance.id)) return;
  await mutateWithPin('DELETE', instanceUrl(instance.id), {}, instance.id);
  if (version !== appState.sessionVersion) return;
  if (instance.id === appState.activeId) {
    await refreshDeletedInstance(instance.id);
  } else {
    await loadInstances();
    if (version === appState.sessionVersion) showToast('success', t('inst.deleted', { name: instance.name }));
  }
}

export function refreshDeletedInstance(id, fallback = 'default') {
  const removed = instances.get(id);
  const wasActive = id === appState.activeId;
  forgetInstance(id);
  if (wasActive) {
    selectInstance(instances.has(fallback) ? fallback : null);
    const name = removed?.name || id;
    showToast('warning', appState.activeId == null ? t('inst.deleted_switching', { name }) : t('inst.deleted_active', { name }));
  } else if (removed) {
    renderRoster();
  }
  return loadInstances(wasActive && appState.activeId == null ? fallback : undefined);
}

export async function changeLifecycle(action, instance = getActiveInstance()) {
  if (!instance) return;
  const version = appState.sessionVersion;
  const result = await apiMutateWithPin(instanceUrl(instance.id, `/${action}`), {}, instance.id);
  if (version !== appState.sessionVersion) return;
  const autoOpenAuth = action === 'start' && instance.id === appState.activeId;
  const status = result?.instance ?? result?.status ?? result;
  if (asObject(status) && (status.state != null || status.in_game != null)) {
    receiveStatus(instance.id, status, autoOpenAuth);
  }
  const actionLabel = t(action === 'start' ? 'inst.action_start' : 'inst.action_stop');
  if (result?.success === false) {
    showToast('warning', t('inst.lifecycle_failed', { action: actionLabel, name: instance.name }));
    return;
  }
  await loadInstances();
  if (autoOpenAuth && version === appState.sessionVersion) maybeOpenMsAuthModal(instance.id);
  if (version === appState.sessionVersion) showToast('success', t('inst.lifecycle_sent', { action: actionLabel, name: instance.name }));
}

export function receiveStatus(id, update, autoOpenAuth = false) {
  const before = instances.get(id);
  if (!before || !asObject(update)) return;
  const after = mergeInstance(id, update, before);
  if (['offline', 'stopped', 'stopping', 'exited', 'failed'].includes(after.state)
      && !Object.hasOwn(update, 'in_game') && !Object.hasOwn(update.status || {}, 'in_game')) {
    after.in_game = 'offline';
  }
  instances.set(id, after);
  if (Object.hasOwn(update, 'pending_auth') || Object.hasOwn(update.status || {}, 'pending_auth')) {
    receiveAuthPrompt(id, update.pending_auth ?? update.status?.pending_auth, autoOpenAuth);
  }
  const telemetrySummary = update.telemetry ?? update.status?.telemetry;
  if (asObject(telemetrySummary)) {
    receiveTelemetry(id, telemetrySummary, true);
  }
  const ftbSummary = update.ftb_stats ?? update.status?.ftb_stats;
  if (asObject(ftbSummary)) {
    receiveFtbStats(id, ftbSummary, true);
  }
  const priorState = statusOf(before)[0];
  const state = statusOf(after)[0];
  if (state === 'offline' && priorState !== 'offline') {
    telemetryStates.delete(id);
  }
  const rosterFields = ['name', 'player', 'player_uuid', 'login', 'server_host', 'server_port', 'account_type', 'auth_server_url', 'mode', 'has_pin'];
  if (priorState !== state || rosterFields.some((key) => before[key] !== after[key])) renderRoster();
  if (id !== appState.activeId) return;
  renderActive();
  renderTelemetry();
  if (after.mode !== 'gtnh_interactive' && gtnhTabs.has(appState.activeTab)) activateTab('terminal');
  if (priorState !== state && state !== 'starting') {
    announce(state === 'online' ? t('voice.online', { name: after.name }) : t('voice.offline', { name: after.name }));
  }
  notifyViews('onInstanceChanged', after);
}

export async function switchMode(mode) {
  if (mode !== 'afk' && mode !== 'gtnh_interactive') throw new Error(t('inst.unknown_mode'));
  const instance = getActiveInstance();
  if (!instance || instance.mode === mode) return null;
  const version = appState.sessionVersion;
  const id = instance.id;
  const result = await apiMutateWithPin(instanceUrl(id, '/mode'), { mode }, id);
  if (version !== appState.sessionVersion || !instances.has(id)) throw abort();
  const update = asObject(result?.instance) ? result.instance : {};
  receiveStatus(id, { ...update, mode: result?.mode ?? update.mode ?? mode });
  if (result?.hot_switched === true) {
    showToast('advancement', mode === 'gtnh_interactive'
      ? t('inst.hot_switched_gtnh')
      : t('inst.hot_switched_afk'));
  } else {
    showToast('success', t('inst.mode_switched', { mode: mode === 'gtnh_interactive' ? t('mode.gtnh') : t('mode.afk') }));
  }
  return result;
}

export function receiveFleetDigest(items) {
  if (!Array.isArray(items) || !items.length) return;
  let rosterDirty = false;
  let activeDirty = false;
  for (const item of items) {
    if (!asObject(item) || item.id == null) continue;
    const id = String(item.id);
    const before = instances.get(id);
    if (!before) continue;
    const prevStatus = statusOf(before)[0];
    const after = mergeInstance(id, item, before);
    instances.set(id, after);
    if (
      prevStatus !== statusOf(after)[0]
      || before.state !== after.state
      || before.name !== after.name
      || before.player !== after.player
      || before.mode !== after.mode
      || before.has_pin !== after.has_pin
    ) {
      rosterDirty = true;
    }
    const telemetryPatch = {};
    for (const key of ['health', 'max_health', 'is_dead', 'estimated_tps', 'online_count', 'nearby_player_count', 'astronomy']) {
      if (Object.hasOwn(item, key)) telemetryPatch[key] = item[key];
    }
    if (Object.keys(telemetryPatch).length) {
      receiveTelemetry(id, telemetryPatch, true);
    }
    if (asObject(item.ftb_stats)) {
      receiveFtbStats(id, item.ftb_stats, true);
    }
    if (id === appState.activeId) activeDirty = true;
  }
  if (rosterDirty) renderRoster();
  if (activeDirty) renderActive();
}

export function activateTab(tab) {
  const changed = appState.activeTab !== tab;
  appState.activeTab = tab;
  for (const name of tabs) {
    const selected = name === tab;
    const button = $(`tab-${name}`);
    visible(`view-${name}`, selected);
    button.classList.toggle('is-active', selected);
    button.setAttribute('aria-selected', String(selected));
    button.tabIndex = selected ? 0 : -1;
  }
  if (tab === 'terminal') scrollConsole();
  if (changed) {
    sendSubscribeView(tab);
    notifyViews('onTabChanged', tab);
  }
  renderMobileNav();
}

export async function setTab(tab) {
  if (!tabs.includes(tab)) return false;
  const id = appState.activeId;
  if (gtnhTabs.has(tab)) {
    if (id == null) {
      showToast('info', t('inst.select_first'));
      return false;
    }
    if (getActiveInstance().mode === 'afk') {
      const confirmed = await confirmDialog({
        title: t('inst.switch_gtnh_title'),
        message: t('inst.switch_gtnh_msg'),
        confirmText: t('inst.switch_gtnh_confirm'),
      });
      if (!confirmed || appState.activeId !== id) return false;
      await switchMode('gtnh_interactive');
      if (appState.activeId !== id || getActiveInstance()?.mode !== 'gtnh_interactive') return false;
    }
  }
  activateTab(tab);
  if (tab === 'afk' && id != null && !afkMeta.loading) await loadAfkConfig(id);
  return true;
}

export function accountCopy(accountType) {
  if (accountType === 'yggdrasil') {
    return {
      label: t('inst.login_ygg_label'),
      placeholder: t('inst.login_ygg_placeholder'),
      hint: t('inst.login_ygg_hint'),
    };
  }
  if (accountType === 'offline') {
    return {
      label: t('inst.login_offline_label'),
      placeholder: t('inst.login_offline_placeholder'),
      hint: t('inst.login_offline_hint'),
    };
  }
  return {
    label: t('inst.login_ms_label'),
    placeholder: t('inst.login_ms_placeholder'),
    hint: t('inst.login_ms_hint'),
  };
}

export function updateAddFields() {
  for (const group of $('add-instance-form').querySelectorAll('[data-add-choice]')) {
    const value = $(group.dataset.addChoice).value;
    for (const button of group.querySelectorAll('button')) {
      button.setAttribute('aria-pressed', String(button.value === value));
    }
  }

  const accountType = $('add-inst-account-type').value;
  const copy = accountCopy(accountType);
  const login = $('add-inst-login');
  text('add-inst-login-label', copy.label);
  login.placeholder = copy.placeholder;
  login.required = accountType !== 'microsoft';
  text('add-inst-auth-hint', copy.hint);

  const isYggdrasil = accountType === 'yggdrasil';
  for (const id of ['add-inst-password', 'add-inst-auth-url']) {
    const field = $(id);
    field.required = isYggdrasil;
    field.disabled = !isYggdrasil;
    const wrapper = field.closest('.mc-field');
    wrapper.hidden = !isYggdrasil;
    wrapper.classList.toggle('hidden', !isYggdrasil);
  }
  if (!addAutostartTouched) $('add-inst-autostart').checked = accountType === 'microsoft';
  const showVending = $('add-inst-mode').value === 'gtnh_interactive';
  visible('group-add-inst-vending-coords', showVending);
  $('group-add-inst-vending-coords').disabled = !showVending;
}

async function refreshProxyPoolOptions(prefix, selected = '') {
  const wrap = $(`${prefix}-inst-proxy-wrap`);
  const select = $(`${prefix}-inst-proxy-alias`);
  if (!wrap || !select) return;
  try {
    const info = await apiFetch('/api/network/egress');
    appState.proxyPool = Array.isArray(info?.proxy_pool) ? info.proxy_pool : [];
  } catch (_) {
    // Keep last known pool options if egress probe fails.
  }
  const pool = Array.isArray(appState.proxyPool) ? appState.proxyPool : [];
  const opts = [create('option', '', t('inst.proxy_default'))];
  opts[0].value = '';
  for (const item of pool) {
    const label = item.host ? `${item.alias} (${item.scheme}://${item.host})` : item.alias;
    const opt = create('option', '', label);
    opt.value = item.alias;
    opts.push(opt);
  }
  if (selected && !pool.some((p) => p.alias === selected)) {
    const fallback = create('option', '', `${selected} (?)`);
    fallback.value = selected;
    opts.push(fallback);
  }
  select.replaceChildren(...opts);
  select.value = selected || '';
  visible(`${prefix}-inst-proxy-wrap`, pool.length > 0 || Boolean(selected));
}

export function setAddInstance(open) {
  if (open) {
    setDrawer(false);
    addInstanceFocus = document.activeElement;
    void refreshProxyPoolOptions('add', '');
  }
  addAutostartTouched = false;
  $('add-instance-form').reset();
  $('add-inst-ping-result').replaceChildren();
  visible('add-inst-ping-result', false);
  updateAddFields();
  text('add-instance-error', '');
  visible('add-instance-modal', open);
  if (open) $('add-inst-name').focus();
  else {
    if (appState.authenticated) addInstanceFocus?.focus();
    addInstanceFocus = null;
  }
}

export function cancelAddInstance() {
  if (!$('btn-submit-add-instance').disabled) setAddInstance(false);
}

export async function addInstance() {
  const version = appState.sessionVersion;
  const form = $('add-instance-form');
  const fields = new FormData(form);
  const name = String(fields.get('name')).trim();
  const host = String(fields.get('host')).trim();
  if (!name || !host) {
    text('add-instance-error', t('inst.err_name_host'));
    return;
  }
  const body = {
    name,
    server_host: host,
    server_port: numberFrom('add-inst-port') ?? 25565,
    account_type: fields.get('account_type'),
    login: String(fields.get('login') ?? '').trim(),
    mode: fields.get('mode'),
    proxy_alias: String(fields.get('proxy_alias') ?? '').trim(),
  };
  if (body.account_type !== 'microsoft' && !body.login) {
    const label = accountCopy(body.account_type).label;
    text('add-instance-error', t('inst.err_login', { label }));
    $('add-inst-login').focus();
    return;
  }
  const pin = fields.get('pin');
  if (pin) body.pin = pin;
  if (body.account_type === 'yggdrasil') {
    const authUrl = String(fields.get('auth_url') ?? '').trim();
    if (!/^https?:\/\//i.test(authUrl)) {
      text('add-instance-error', t('inst.err_auth_url'));
      $('add-inst-auth-url').focus();
      return;
    }
    body.password = fields.get('account_password') ?? '';
    body.auth_server_url = authUrl;
  }
  if (body.mode === 'gtnh_interactive') {
    const vx = numberFrom('add-inst-vm-x');
    const vy = numberFrom('add-inst-vm-y');
    const vz = numberFrom('add-inst-vm-z');
    const vdim = numberFrom('add-inst-vm-dim') ?? 0;
    const provided = [vx, vy, vz].filter((v) => v !== undefined).length;
    if (provided > 0 && provided < 3) {
      text('add-instance-error', t('inst.err_vending_partial'));
      return;
    }
    if (provided === 3) {
      body.vending_coords = { dim: Math.trunc(vdim), x: Math.trunc(vx), y: Math.trunc(vy), z: Math.trunc(vz) };
    }
  }
  const autostart = fields.has('autostart');
  const actions = [$('btn-submit-add-instance'), $('btn-cancel-add-instance'), $('btn-close-add-instance')];
  for (const button of actions) button.disabled = true;
  text('add-instance-error', '');
  try {
    const response = await apiFetch('/api/instances', { method: 'POST', body });
    if (version !== appState.sessionVersion) return;
    const created = response?.instance ?? response;
    const rawId = created?.id ?? created?.instance_id;
    if (rawId == null) throw new Error(t('inst.err_missing_created'));
    const id = String(rawId);
    instances.set(id, mergeInstance(id, created, instances.get(id)));
    if (pin) pins.set(id, pin);
    setAddInstance(false);
    selectInstance(id);
    try {
      if (autostart) {
        await changeLifecycle('start', instances.get(id));
      } else {
        loadInstances(id).catch(reportError);
      }
      if (version === appState.sessionVersion) showToast('success', t('inst.created', { name }));
    } catch (error) {
      reportError(error);
    }
  } catch (error) {
    if (error?.status !== 401) text('add-instance-error', errorMessage(error));
  } finally {
    for (const button of actions) button.disabled = false;
  }
}

export function updateEditFields() {
  const form = $('edit-instance-form');
  for (const group of form.querySelectorAll('[data-edit-choice]')) {
    const value = $(group.dataset.editChoice).value;
    for (const button of group.querySelectorAll('button')) {
      button.setAttribute('aria-pressed', String(button.value === value));
    }
  }
  const accountType = $('edit-inst-account-type').value;
  const copy = accountCopy(accountType);
  const login = $('edit-inst-login');
  text('edit-inst-login-label', copy.label);
  login.placeholder = copy.placeholder;
  login.required = accountType !== 'microsoft';
  text('edit-inst-auth-hint', copy.hint);

  const original = instances.get(editingInstanceId);
  const originalAuth = original?.account_type || original?.auth_type || 'microsoft';
  const isYggdrasil = accountType === 'yggdrasil';
  const password = $('edit-inst-password');
  const authUrl = $('edit-inst-auth-url');
  password.required = isYggdrasil && originalAuth !== 'yggdrasil';
  password.disabled = !isYggdrasil;
  authUrl.required = isYggdrasil;
  authUrl.disabled = !isYggdrasil;
  for (const field of [password, authUrl]) {
    const wrapper = field.closest('.mc-field');
    wrapper.hidden = !isYggdrasil;
    wrapper.classList.toggle('hidden', !isYggdrasil);
  }

  const clearPin = $('edit-inst-clear-pin').checked;
  const newPin = $('edit-inst-new-pin');
  newPin.disabled = clearPin;
  if (clearPin) newPin.value = '';
}

export function openEditInstance(instance) {
  if (!instance) return;
  setDrawer(false);
  editingInstanceId = instance.id;
  editInstanceFocus = document.activeElement;
  $('edit-instance-form').reset();
  $('edit-inst-ping-result').replaceChildren();
  visible('edit-inst-ping-result', false);
  text('edit-instance-title', t('inst.edit_title_named', { name: instance.name }));
  $('edit-inst-name').value = instance.name ?? '';
  $('edit-inst-host').value = instance.server_host ?? '';
  $('edit-inst-port').value = instance.server_port ?? 25565;
  $('edit-inst-account-type').value = instance.account_type || instance.auth_type || 'microsoft';
  $('edit-inst-login').value = instance.login ?? '';
  $('edit-inst-auth-url').value = instance.auth_server_url ?? '';
  $('edit-inst-password').value = '';
  $('edit-inst-new-pin').value = '';
  $('edit-inst-clear-pin').checked = false;
  visible('edit-inst-clear-pin-wrap', Boolean(instance.has_pin));
  $('edit-inst-reset-vending').checked = true;
  const isRunning = statusOf(instance)[0] !== 'offline';
  visible('edit-inst-reconnect-wrap', isRunning);
  $('edit-inst-reconnect').checked = isRunning;
  updateEditFields();
  void refreshProxyPoolOptions('edit', instance.proxy_alias || '');
  text('edit-instance-error', '');
  visible('edit-instance-modal', true);
  $('edit-inst-name').focus();
}

export function closeEditInstance() {
  editingInstanceId = null;
  visible('edit-instance-modal', false);
  $('edit-instance-form').reset();
  $('edit-inst-ping-result').replaceChildren();
  visible('edit-inst-ping-result', false);
  text('edit-instance-error', '');
  if (appState.authenticated) editInstanceFocus?.focus();
  editInstanceFocus = null;
}

export function cancelEditInstance() {
  if (!$('btn-submit-edit-instance').disabled) closeEditInstance();
}

export async function saveEditInstance() {
  const id = editingInstanceId;
  const original = instances.get(id);
  if (!id || !original) {
    closeEditInstance();
    return;
  }
  const version = appState.sessionVersion;
  const form = $('edit-instance-form');
  const fields = new FormData(form);
  const name = String(fields.get('name') ?? '').trim();
  const host = String(fields.get('host') ?? '').trim();
  if (!name || !host) {
    text('edit-instance-error', t('inst.err_name_host'));
    return;
  }
  const accountType = String(fields.get('account_type') || 'microsoft');
  const login = String(fields.get('login') ?? '').trim();
  if (accountType !== 'microsoft' && !login) {
    const label = accountCopy(accountType).label;
    text('edit-instance-error', t('inst.err_login', { label }));
    $('edit-inst-login').focus();
    return;
  }
  const body = {
    name,
    server_host: host,
    server_port: numberFrom('edit-inst-port') ?? 25565,
    account_type: accountType,
    login,
    proxy_alias: String(fields.get('proxy_alias') ?? '').trim(),
    reset_vending_on_server_change: $('edit-inst-reset-vending').checked,
    reconnect: $('edit-inst-reconnect').checked,
  };
  if (accountType === 'yggdrasil') {
    const authUrl = String(fields.get('auth_url') ?? '').trim();
    if (!/^https?:\/\//i.test(authUrl)) {
      text('edit-instance-error', t('inst.err_auth_url'));
      $('edit-inst-auth-url').focus();
      return;
    }
    body.auth_server_url = authUrl;
    const password = String(fields.get('account_password') ?? '');
    const originalAuth = original.account_type || original.auth_type || 'microsoft';
    if (!password && originalAuth !== 'yggdrasil') {
      text('edit-instance-error', t('inst.err_password'));
      $('edit-inst-password').focus();
      return;
    }
    if (password) body.password = password;
  } else {
    body.auth_server_url = '';
  }
  const clearPin = Boolean(original.has_pin) && $('edit-inst-clear-pin').checked;
  const newPin = clearPin ? '' : String(fields.get('new_pin') ?? '').trim();
  if (clearPin) {
    body.clear_pin = true;
  } else if (newPin) {
    if (newPin.length < 4 || newPin.length > 16) {
      text('edit-instance-error', t('inst.err_pin'));
      $('edit-inst-new-pin').focus();
      return;
    }
    body.new_pin = newPin;
  }

  const actions = [$('btn-submit-edit-instance'), $('btn-cancel-edit-instance'), $('btn-close-edit-instance')];
  for (const button of actions) button.disabled = true;
  text('edit-instance-error', '');
  try {
    const result = await mutateWithPin('PATCH', instanceUrl(id), body, id);
    if (version !== appState.sessionVersion) return;
    if (clearPin) pins.delete(id);
    else if (newPin) pins.set(id, newPin);
    const updated = result?.instance ?? result;
    if (asObject(updated)) {
      receiveStatus(id, updated);
    }
    closeEditInstance();
    renderPinBadge();
    if (result?.reconnected) {
      showToast('success', t('inst.updated_reconnected', { name }));
    } else if (result?.restart_required) {
      showToast('info', t('inst.updated_restart', { name }));
    } else {
      showToast('success', t('inst.updated', { name }));
    }
    loadInstances().catch(reportError);
  } catch (error) {
    if (error?.name !== 'AbortError' && error?.status !== 401) {
      text('edit-instance-error', errorMessage(error));
    }
  } finally {
    for (const button of actions) button.disabled = false;
  }
}

export function buildPingBadges(data, errorText, busy) {
  if (busy) return [alertBadge(t('ping.testing'), 'gold')];
  if (errorText) {
    return [
      alertBadge(t('ping.unreachable'), 'redstone'),
      create('span', 'mc-ping-err-text', errorText),
    ];
  }
  if (!asObject(data)) return [];
  const badges = [alertBadge(t('ping.online'), 'emerald')];
  if (typeof data.latency_ms === 'number' && Number.isFinite(data.latency_ms)) {
    const rtt = Math.max(0, Math.round(data.latency_ms));
    const tone = rtt <= 100 ? 'emerald' : rtt <= 250 ? 'gold' : 'redstone';
    badges.push(alertBadge(t('ping.rtt', { ms: rtt }), tone));
  } else {
    badges.push(alertBadge(t('ping.rtt_na'), 'muted'));
  }
  const online = Number(data.players?.online) || 0;
  const max = Number(data.players?.max) || 0;
  badges.push(alertBadge(t('ping.players', { online, max }), online > 0 ? 'emerald' : 'muted'));
  if (data.version?.name) {
    badges.push(alertBadge(t('ping.version', { version: data.version.name }), 'muted'));
  }
  const modCount = Number(data.modinfo?.mod_count) || 0;
  const modType = String(data.modinfo?.mod_type || '').trim();
  if (modCount > 0 || modType) {
    badges.push(alertBadge(
      modType ? t('ping.mods', { type: modType, count: modCount }) : t('ping.mods_count', { count: modCount }),
      'muted',
    ));
  }
  if (asObject(data.mod_diff)) {
    const added = Object.keys(data.mod_diff.added || {}).length;
    const removed = Object.keys(data.mod_diff.removed || {}).length;
    const changed = Object.keys(data.mod_diff.changed || {}).length;
    if (!added && !removed && !changed) {
      badges.push(alertBadge(t('ping.mod_diff_exact'), 'emerald'));
    } else {
      badges.push(alertBadge(
        t('ping.mod_diff', { added, removed, changed }),
        removed || changed ? 'gold' : 'emerald',
      ));
    }
  }
  if (data.used_srv) {
    const target = `${data.resolved_host || data.host}:${data.resolved_port || data.port}`;
    const srv = alertBadge(t('ping.srv'), 'gold');
    srv.title = t('ping.srv_resolved', { target });
    badges.push(srv);
  }
  return badges;
}

export function renderInstancePing() {
  const state = appState.activeId != null ? pingStates.get(appState.activeId) : null;
  const show = Boolean(state?.visible);
  visible('inst-ping-card', show);
  if (!show) {
    $('inst-ping-badges').replaceChildren();
    $('inst-ping-motd').replaceChildren();
    visible('inst-ping-motd', false);
    text('inst-ping-players', '');
    visible('inst-ping-players', false);
    return;
  }
  $('inst-ping-badges').replaceChildren(...buildPingBadges(state.data, state.error, state.busy));
  const motdRaw = state.data?.motd_raw || state.data?.motd || '';
  const hasMotd = Boolean(!state.busy && !state.error && String(motdRaw).trim());
  visible('inst-ping-motd', hasMotd);
  if (hasMotd) $('inst-ping-motd').replaceChildren(renderMcFormattedLine(motdRaw, state.data?.motd));
  else $('inst-ping-motd').replaceChildren();
  const sample = Array.isArray(state.data?.players?.sample) ? state.data.players.sample.filter(Boolean) : [];
  const hasSample = Boolean(!state.busy && !state.error && sample.length);
  visible('inst-ping-players', hasSample);
  text('inst-ping-players', hasSample ? t('ping.sample', { names: sample.slice(0, 12).join(', ') }) : '');
}

export function dismissInstancePing() {
  if (appState.activeId == null) return;
  const state = pingStates.get(appState.activeId);
  if (!state) return;
  state.visible = false;
  renderInstancePing();
}

export async function pingActiveInstance() {
  const instance = getActiveInstance();
  if (!instance) return;
  setDrawer(false);
  const id = instance.id;
  if (pingStates.get(id)?.busy) return;
  const version = appState.sessionVersion;
  pingStates.set(id, { visible: true, busy: true, data: null, error: null });
  renderActive();
  try {
    const data = await apiFetch(instanceUrl(id, '/ping'));
    if (version !== appState.sessionVersion || !instances.has(id)) return;
    pingStates.set(id, { visible: true, busy: false, data, error: null });
  } catch (error) {
    if (version !== appState.sessionVersion || !instances.has(id)) return;
    pingStates.set(id, { visible: true, busy: false, data: null, error: errorMessage(error) });
  } finally {
    if (id === appState.activeId) renderActive();
  }
}

export async function testModalServer(prefix) {
  const hostInput = $(`${prefix}-inst-host`);
  const portId = `${prefix}-inst-port`;
  const button = $(`btn-test-${prefix}-server`);
  const outId = `${prefix}-inst-ping-result`;
  const out = $(outId);
  if (button.disabled) return;
  const host = hostInput.value.trim();
  if (!host) {
    out.replaceChildren(...buildPingBadges(null, t('ping.host_required'), false));
    visible(outId, true);
    hostInput.focus();
    return;
  }
  const port = numberFrom(portId) ?? 25565;
  const version = appState.sessionVersion;
  button.disabled = true;
  out.replaceChildren(...buildPingBadges(null, null, true));
  visible(outId, true);
  try {
    const pingBody = { host, port };
    const alias = $(`${prefix}-inst-proxy-alias`)?.value?.trim();
    if (alias) pingBody.proxy_alias = alias;
    const data = await apiFetch('/api/ping', { method: 'POST', body: pingBody });
    if (version !== appState.sessionVersion) return;
    out.replaceChildren(...buildPingBadges(data, null, false));
  } catch (error) {
    if (version !== appState.sessionVersion) return;
    out.replaceChildren(...buildPingBadges(null, errorMessage(error), false));
  } finally {
    button.disabled = false;
  }
}
