import { $, text, visible, showToast, t } from './dom.mjs';
import { errorMessage } from './format.mjs';

export const tabs = ['terminal', 'afk', 'inventory', 'quests', 'quests-2d', 'vending'];
export const gtnhTabs = new Set(tabs.slice(2));
export const instances = new Map();
export const pins = new Map();
export const pinQueue = [];

export const appState = {
  activeId: null,
  activeTab: 'terminal',
  views: null,
  authenticated: false,
  role: 'admin',
  username: 'admin',
  totpEnabled: false,
  multiUser: false,
  proxyPool: [],
  sessionVersion: 0,
  passwordChange: null,
  pinDialog: null,
};

export const isAdmin = () => appState.role === 'admin';
export const canWrite = () => appState.role === 'admin' || appState.role === 'operator';

const apiHooks = {
  onSessionRejected: null,
  onPinBadgeChanged: null,
};

export function configureApiHooks(hooks) {
  Object.assign(apiHooks, hooks);
}

export const getActiveInstance = () => instances.get(appState.activeId) || null;
export const instanceUrl = (id, suffix = '') => `/api/instances/${encodeURIComponent(id)}${suffix}`;
export const abort = () => new DOMException(t('common.aborted'), 'AbortError');

export function statusOf(instance) {
  if (!instance) return ['offline', t('status.offline')];
  const { in_game: inGame, state } = instance;
  if (inGame === 'online' || inGame === true || state === 'online') return ['online', t('status.online')];
  if (state === 'probing_slp') return ['starting', t('status.probing_slp')];
  if (state === 'authenticating') return ['starting', t('status.authenticating')];
  if (state === 'reconnecting') return ['starting', t('status.reconnecting')];
  if (['starting', 'connecting'].includes(state)) return ['starting', t('status.starting')];
  if (state === 'running') return inGame == null ? ['online', t('status.online')] : ['starting', t('status.running')];
  if (state === 'stopping') return ['starting', t('status.stopping')];
  return ['offline', t('status.offline')];
}

export function serviceAddress(instance) {
  const host = instance?.server_host;
  const port = instance?.server_port;
  if (!host) return typeof instance?.server === 'string' ? instance.server : '—';
  if (!port) return host;
  return `${String(host).includes(':') && !String(host).startsWith('[') ? `[${host}]` : host}:${port}`;
}

export function playerName(instance) {
  return instance?.player || instance?.login || '—';
}

export function modeLabel(mode) {
  return mode === 'gtnh_interactive' ? t('mode.badge_gtnh') : t('mode.badge_afk');
}

export function reportError(error) {
  if (error?.name !== 'AbortError' && error?.status !== 401) showToast('error', errorMessage(error));
}

export function run(task) {
  return (...args) => Promise.resolve().then(() => task(...args)).catch(reportError);
}

export class ApiError extends Error {
  constructor(response, data) {
    const detail = data?.detail;
    const reason = [data?.message, data?.error?.message, detail?.message, data?.error, detail, data]
      .find((value) => typeof value === 'string' && value.trim());
    super(reason || t('common.http_error', { status: response.status }));
    this.name = 'ApiError';
    this.status = response.status;
    this.data = data;
    this.response = response;
  }
}

export function sessionRejected() {
  // The server can revoke the old session before the password response sets the new cookie.
  if (appState.passwordChange) appState.passwordChange.sessionRejected = true;
  else apiHooks.onSessionRejected?.();
}

export async function apiFetch(url, options = {}) {
  const version = appState.sessionVersion;
  const { headers: suppliedHeaders, body, loginOnUnauthorized = true, ...rest } = options;
  const headers = new Headers(suppliedHeaders);
  headers.set('Accept', 'application/json');
  const json = Array.isArray(body) || Object.prototype.toString.call(body) === '[object Object]';
  if (json) headers.set('Content-Type', 'application/json');
  const response = await fetch(url, {
    ...rest, credentials: 'same-origin', headers, body: json ? JSON.stringify(body) : body,
  });
  if (response.status === 401 && loginOnUnauthorized && version === appState.sessionVersion) sessionRejected();
  const content = await response.text();
  let data = null;
  if (content) {
    try {
      data = JSON.parse(content);
    } catch (_) {
      data = content;
    }
  }
  if (!response.ok) throw new ApiError(response, data);
  return data;
}

export function pinRejected(error) {
  if (error?.status !== 403) return false;
  const data = error.data;
  return data?.pin_required === true || [
    data, data?.code, data?.error, data?.error?.code, data?.detail, data?.detail?.code, data?.message,
  ].some((code) => typeof code === 'string' && /^(pin_required|invalid_pin|pin_invalid)$/i.test(code.trim()));
}

export function getCachedPin(id) {
  return pins.get(id) ?? '';
}

export function renderPinBadge() {
  const instance = getActiveInstance();
  const locked = Boolean(instance?.has_pin);
  const unlocked = locked && pins.has(instance.id);
  visible('active-bot-lock-badge', locked);
  visible('cmd-pin-badge', locked);
  text('cmd-pin-badge', unlocked ? t('terminal.pin_unlocked') : t('terminal.pin_locked'));
  $('cmd-pin-badge').setAttribute('aria-label', unlocked ? t('terminal.pin_clear_aria') : t('terminal.pin_unlock_aria'));
  apiHooks.onPinBadgeChanged?.();
}

export function isPinDialogOpen() {
  return Boolean(appState.pinDialog);
}

export function openNextPin() {
  if (appState.pinDialog || !pinQueue.length) return;
  const dialog = pinQueue.shift();
  appState.pinDialog = dialog;
  dialog.previousFocus = document.activeElement;
  text('pin-unlock-title', t('pin.title_named', { name: instances.get(dialog.id)?.name || dialog.id }));
  text('pin-unlock-error', dialog.message);
  $('pin-unlock-input').value = '';
  visible('pin-unlock-modal', true);
  $('pin-unlock-input').focus();
}

export function requestPin(id, message = '') {
  const pending = [appState.pinDialog, ...pinQueue].find((request) => request?.id === id);
  if (pending) return pending.promise;
  const request = { id, message };
  request.promise = new Promise((resolve) => { request.resolve = resolve; });
  pinQueue.push(request);
  openNextPin();
  return request.promise;
}

export function finishPin(pin) {
  if (!appState.pinDialog) return;
  const request = appState.pinDialog;
  appState.pinDialog = null;
  if (pin != null) pins.set(request.id, pin);
  $('pin-unlock-input').value = '';
  visible('pin-unlock-modal', false);
  renderPinBadge();
  request.resolve(pin);
  if (pinQueue.length) openNextPin();
  else request.previousFocus?.focus();
}

export function cancelPins() {
  for (const request of pinQueue.splice(0)) request.resolve(null);
  finishPin(null);
}

export function submitPin() {
  const pin = $('pin-unlock-input').value;
  if (pin.trim()) finishPin(pin);
  else text('pin-unlock-error', t('pin.required'));
}

export async function mutateWithPin(method, url, body, id) {
  const version = appState.sessionVersion;
  const sentPin = getCachedPin(id);
  const send = (pin) => apiFetch(url, { method, body: { ...body, pin } });
  try {
    return await send(sentPin);
  } catch (error) {
    if (!pinRejected(error) || version !== appState.sessionVersion) throw error;
    if (getCachedPin(id) === sentPin) pins.delete(id);
    renderPinBadge();
    const pin = getCachedPin(id) || await requestPin(id, sentPin ? t('pin.incorrect') : '');
    if (pin == null || version !== appState.sessionVersion) throw abort();
    try {
      return await send(pin);
    } catch (retryError) {
      if (pinRejected(retryError) && getCachedPin(id) === pin) {
        pins.delete(id);
        renderPinBadge();
      }
      throw retryError;
    }
  }
}

export function apiMutateWithPin(url, body, instanceId = appState.activeId) {
  return mutateWithPin('POST', url, body, String(instanceId));
}

export function notifyViews(method, ...args) {
  const target = appState.views || (typeof window !== 'undefined' ? window.GtnhViews : null);
  try {
    const result = target?.[method]?.(...args);
    if (result?.then) Promise.resolve(result).catch(reportError);
  } catch (error) {
    reportError(error);
  }
}

export function registerViews(value) {
  appState.views = value;
  if (appState.authenticated) {
    notifyViews('onInstanceChanged', getActiveInstance());
    notifyViews('onTabChanged', appState.activeTab);
  }
}

export function updateTabBadges({ inv, quests, vendingOpen } = {}) {
  if (inv !== undefined) text('tab-badge-inv', inv ?? 0);
  if (quests !== undefined) {
    text('tab-badge-quests', quests ?? 0);
    text('tab-badge-quests-2d', quests ?? 0);
  }
  if (vendingOpen !== undefined) visible('tab-dot-vending', Boolean(vendingOpen));
}
