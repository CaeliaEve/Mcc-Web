import { $, asObject, numberFrom, showToast, t, text } from '../core/dom.mjs';
import { displayTimestamp } from '../core/format.mjs';
import { apiFetch, apiMutateWithPin, appState, instanceUrl, instances } from '../core/api.mjs';

export const afkStates = new Map();
export const afkMeta = {
  request: 0,
  loading: false,
  ready: false,
};

export const afkFields = {
  auto_relog: [
    ['afk-relog-enabled', 'enabled'],
    ['afk-relog-ignore-kick', 'ignore_kick'],
    ['afk-relog-delay', 'delay', 'delay_seconds', 'relog_delay'],
    ['afk-relog-retries', 'retries', 'max_retries', 'max_attempts'],
  ],
  anti_afk: [
    ['afk-anti-enabled', 'enabled'],
    ['afk-anti-delay', 'delay', 'interval', 'delay_seconds', 'interval_seconds'],
    ['afk-anti-cmd', 'command', 'cmd'],
  ],
  block_keeper: [
    ['afk-keeper-enabled', 'enabled'],
    ['afk-keeper-interval', 'interval_seconds', 'interval', 'delay'],
    ['afk-keeper-x', 'x'],
    ['afk-keeper-y', 'y'],
    ['afk-keeper-z', 'z'],
    ['afk-keeper-dir', 'direction', 'dir', 'face'],
    ['afk-keeper-autoclose', 'auto_close_delay', 'auto_close', 'autoclose', 'auto_close_seconds'],
    ['afk-keeper-timeout', 'interaction_timeout', 'timeout', 'gui_timeout', 'timeout_seconds'],
  ],
  low_health_guard: [
    ['afk-guard-enabled', 'enabled'],
    ['afk-guard-threshold', 'threshold_hp'],
    ['afk-guard-action', 'action'],
    ['afk-guard-autorespawn', 'auto_respawn'],
    ['afk-guard-low-tps', 'low_tps_threshold'],
  ],
};

export function getAfkConfig(id = appState.activeId) {
  return afkStates.get(id) || null;
}

export function resetAfkFormState() {
  afkMeta.loading = false;
  afkMeta.ready = false;
}

export function mergeAfk(id, payload, guiAtRequest = afkStates.get(id)?.device_gui ?? null) {
  const old = afkStates.get(id) || {};
  if (!asObject(payload)) return old;
  const updated = { ...old };
  const sources = [
    payload, payload.afk, payload.stats, payload.status, payload.afk?.config,
    payload.config?.afk ?? payload.config, payload.settings,
  ];
  for (const source of sources) {
    if (!asObject(source)) continue;
    for (const [key, value] of Object.entries(source)) {
      if (key === 'last_gui_status' && (old.device_gui ?? null) !== guiAtRequest) continue;
      updated[key] = Object.hasOwn(afkFields, key) && asObject(value)
        ? { ...updated[key], ...value } : value;
    }
  }
  afkStates.set(id, updated);
  return updated;
}

export function populateAfk(config) {
  for (const [section, fields] of Object.entries(afkFields)) {
    const values = config[section] || {};
    for (const [id, ...keys] of fields) {
      const field = $(id);
      const key = keys.find((name) => Object.hasOwn(values, name));
      const value = key ? values[key] : id === 'afk-relog-enabled' ? config.watchdog_enabled : undefined;
      if (field.type === 'checkbox') field.checked = Boolean(value);
      else if (field.tagName === 'SELECT') field.value = value ?? (field.dataset?.valueType === 'string' ? 'disconnect' : '0');
      else field.value = value ?? '';
    }
  }
}

export function readAfk(id) {
  const known = afkStates.get(id) || {};
  const config = {};
  for (const [section, fields] of Object.entries(afkFields)) {
    const values = known[section] || {};
    config[section] = {};
    for (const [fieldId, ...keys] of fields) {
      const field = $(fieldId);
      const key = keys.find((name) => Object.hasOwn(values, name)) || keys[0];
      const value = field.type === 'checkbox' ? field.checked
        : (field.type === 'text' || (field.tagName === 'SELECT' && field.dataset?.valueType === 'string'))
          ? field.value : numberFrom(fieldId);
      if (value !== undefined) config[section][key] = value;
    }
  }
  config.watchdog_enabled = config.auto_relog.enabled;
  return config;
}

export function renderGui(value) {
  const gui = value?.gui ?? value?.response ?? value;
  const title = gui?.window_title ?? gui?.gui_title ?? gui?.window?.title ?? gui?.title ?? gui?.name;
  const state = gui?.status ?? gui?.state;
  const opened = gui === true || (typeof gui?.opened === 'boolean' ? gui.opened : undefined)
    || gui?.gui_open === true || gui?.gui_opened === true
    || ['opened', 'open', 'success'].includes(state) || Boolean(title);
  const failed = gui === false || gui?.ok === false || gui?.success === false
    || gui?.opened === false || gui?.gui_open === false || gui?.timeout === true
    || ['timeout', 'error', 'failed', 'closed', 'no_gui'].includes(state);
  const message = typeof gui === 'string' ? gui
    : gui?.message ?? gui?.error ?? (opened ? (title ? t('afk.gui_opened_named', { title }) : t('afk.gui_opened_plain'))
      : failed ? t('afk.gui_no_response') : gui?.ok === true ? t('afk.gui_sent') : t('afk.gui_waiting'));
  const node = $('afk-keeper-gui-status');
  node.classList.toggle('mc-badge-online', opened && !failed);
  node.classList.toggle('mc-badge-offline', failed);
  node.textContent = message;
  return { message, kind: failed ? 'warning' : opened ? 'success' : 'info' };
}

export function renderAfkStatus() {
  const config = afkStates.get(appState.activeId) || {};
  const anti = config.anti_afk;
  const keeper = config.block_keeper;
  const count = config.afk_sent_count ?? config.sent_count ?? config.anti_afk_sent_count ?? anti?.sent_count ?? 0;
  const enabled = (value) => value == null ? '—' : value ? t('bool.enabled') : t('bool.disabled');
  text('afk-sent-count', count);
  text('tab-badge-afk', count);
  text('afk-last-sent', displayTimestamp(
    config.last_afk_time ?? config.last_sent ?? config.last_sent_at ?? anti?.last_sent ?? anti?.last_sent_at,
  ));
  text('sidebar-relog-status', enabled(config.auto_relog?.enabled ?? config.watchdog_enabled));
  text('sidebar-afk-status', enabled(anti?.enabled ?? config.anti_afk_enabled));
  text('sidebar-keeper-status', enabled(keeper?.enabled ?? config.block_keeper_enabled));
  renderGui(config.last_gui_status ?? config.device_gui ?? config.gui ?? config.gui_status ?? keeper?.gui ?? keeper?.gui_status);
}

export function renderAfkControls() {
  $('btn-save-afk').disabled = !afkMeta.ready || afkMeta.loading;
  $('btn-reload-afk').disabled = appState.activeId == null || afkMeta.loading;
  $('btn-block-interact-now').disabled = !afkMeta.ready || afkMeta.loading;
}

export async function loadAfkConfig(id) {
  if (id !== appState.activeId) return;
  const request = ++afkMeta.request;
  const version = appState.sessionVersion;
  const guiAtRequest = afkStates.get(id)?.device_gui ?? null;
  const current = () => version === appState.sessionVersion && request === afkMeta.request && id === appState.activeId;
  afkMeta.loading = true;
  renderAfkControls();
  try {
    const response = await apiFetch(instanceUrl(id, '/afk'));
    if (!current()) return;
    populateAfk(mergeAfk(id, response, guiAtRequest));
    afkMeta.ready = true;
    renderAfkStatus();
  } finally {
    if (current()) {
      afkMeta.loading = false;
      renderAfkControls();
    }
  }
}

export async function saveAfk() {
  const id = appState.activeId;
  if (id == null || !afkMeta.ready || afkMeta.loading) return;
  const version = appState.sessionVersion;
  const request = afkMeta.request;
  const guiAtRequest = afkStates.get(id)?.device_gui ?? null;
  const config = readAfk(id);
  const result = await apiMutateWithPin(instanceUrl(id, '/afk'), config, id);
  if (version !== appState.sessionVersion || !instances.has(id)) return;
  const saved = mergeAfk(id, result, guiAtRequest);
  if (id === appState.activeId && request === afkMeta.request) {
    populateAfk(saved);
    renderAfkStatus();
  }
  showToast('success', t('afk.saved'));
}

export async function interactWithBlock() {
  const id = appState.activeId;
  if (id == null || !afkMeta.ready || afkMeta.loading) return;
  const version = appState.sessionVersion;
  const guiAtRequest = afkStates.get(id)?.device_gui;
  const body = {};
  for (const [key, suffix] of [['x', 'x'], ['y', 'y'], ['z', 'z'], ['direction', 'dir'], ['timeout', 'timeout']]) {
    const field = $(`afk-keeper-${suffix}`);
    if (!field.reportValidity()) return;
    const value = numberFrom(field.id);
    if (value === undefined && ['x', 'y', 'z'].includes(key)) {
      showToast('warning', t('afk.coord_required', { axis: key.toUpperCase() }));
      field.focus();
      return;
    }
    if (value !== undefined) body[key] = value;
  }
  const result = await apiMutateWithPin(instanceUrl(id, '/block/interact'), body, id);
  if (version === appState.sessionVersion && instances.has(id) && afkStates.get(id)?.device_gui === guiAtRequest) {
    receiveDeviceGui(id, result, false);
  }
}

export function receiveDeviceGui(id, data, toast = true) {
  mergeAfk(id, { device_gui: data, last_gui_status: data });
  if (id === appState.activeId) {
    const { kind, message } = renderGui(data);
    if (toast) showToast(kind, message, t('afk.block_toast_title'));
  }
}
