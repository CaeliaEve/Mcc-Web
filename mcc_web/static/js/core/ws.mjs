import { $, asObject } from './dom.mjs';
import { appState, instances, notifyViews, reportError, sessionRejected } from './api.mjs';

export const lastLogSeqByInstance = new Map();

let socket = null;
let reconnectTimer = null;
let reconnectDelay = 1000;

const wsHandlers = {
  loadInstances: null,
  selectInstance: null,
  refreshDeletedInstance: null,
  receiveStatus: null,
  clearConsole: null,
  appendLogs: null,
  recordInstanceLogs: null,
  getCachedLogs: null,
  deleteCachedLogs: null,
  mergeAfk: null,
  renderAfkStatus: null,
  receiveDeviceGui: null,
  receiveAuthPrompt: null,
  receiveTelemetry: null,
  receiveFtbStats: null,
  receiveFleetDigest: null,
};

export function configureWsHandlers(handlers) {
  Object.assign(wsHandlers, handlers);
}

export function getSocket() {
  return socket;
}

const clearConsole = () => wsHandlers.clearConsole?.();
const appendLogs = (entries) => wsHandlers.appendLogs?.(entries);
const loadInstances = (preferredId) => wsHandlers.loadInstances?.(preferredId) ?? Promise.resolve(false);
const selectInstance = (id) => wsHandlers.selectInstance?.(id);
const refreshDeletedInstance = (id, fallback) => wsHandlers.refreshDeletedInstance?.(id, fallback) ?? Promise.resolve(false);
const receiveStatus = (id, update, autoOpen) => wsHandlers.receiveStatus?.(id, update, autoOpen);
const recordInstanceLogs = (id, entries) => wsHandlers.recordInstanceLogs?.(id, entries) ?? [];
const mergeAfk = (id, contents) => wsHandlers.mergeAfk?.(id, contents);
const renderAfkStatus = () => wsHandlers.renderAfkStatus?.();
const receiveDeviceGui = (id, contents) => wsHandlers.receiveDeviceGui?.(id, contents);
const receiveAuthPrompt = (id, contents) => wsHandlers.receiveAuthPrompt?.(id, contents);
const receiveTelemetry = (id, contents, partial) => wsHandlers.receiveTelemetry?.(id, contents, partial);
const receiveFtbStats = (id, contents, partial) => wsHandlers.receiveFtbStats?.(id, contents, partial);

export function sendSubscribeView(tab = appState.activeTab) {
  if (!socket || socket.readyState !== WebSocket.OPEN || appState.activeId == null) return;
  socket.send(JSON.stringify({
    action: 'subscribe_view',
    instance: appState.activeId,
    tab: String(tab || 'terminal'),
  }));
}

export function sendSwitch(ws) {
  const activeId = appState.activeId;
  if (activeId == null) return;
  const cached = wsHandlers.getCachedLogs?.(activeId);
  const sinceSeq = cached?.length ? (lastLogSeqByInstance.get(activeId) || 0) : 0;
  clearConsole();
  if (cached?.length) appendLogs(cached);
  const payload = { action: 'switch_instance', target_instance: activeId, instance: activeId };
  if (appState.activeTab && appState.activeTab !== 'terminal') payload.tab = appState.activeTab;
  if (sinceSeq > 0) payload.since_seq = sinceSeq;
  ws.send(JSON.stringify(payload));
}

export function scheduleReconnect(openedAt) {
  if (!appState.authenticated || reconnectTimer != null) return;
  if (openedAt && Date.now() - openedAt >= 10000) reconnectDelay = 1000;
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null;
    connectSocket();
  }, reconnectDelay);
  reconnectDelay = Math.min(8000, reconnectDelay * 2);
}

export function connectSocket() {
  if (!appState.authenticated || appState.activeId == null || socket || reconnectTimer != null || appState.passwordChange) return;
  const initialId = appState.activeId;
  const cached = wsHandlers.getCachedLogs?.(initialId);
  const sinceSeq = cached?.length ? (lastLogSeqByInstance.get(initialId) || 0) : 0;
  const url = new URL('/ws', window.location.href);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  url.searchParams.set('instance', initialId);
  url.searchParams.set('lazy', '1');
  url.searchParams.set('tab', appState.activeTab || 'terminal');
  if (sinceSeq > 0) url.searchParams.set('since_seq', String(sinceSeq));
  const ws = new WebSocket(url);
  socket = ws;
  let openedAt = 0;
  ws.addEventListener('open', () => {
    if (socket !== ws) return;
    openedAt = Date.now();
    if (appState.activeId !== initialId) sendSwitch(ws);
    else if (!sinceSeq) clearConsole();
    else if (!$('console-box').childElementCount && cached?.length) appendLogs(cached);
  });
  ws.addEventListener('message', (event) => {
    if (socket !== ws) return;
    let message;
    try {
      message = JSON.parse(event.data);
    } catch (_) {
      return;
    }
    handleWsMessage(message);
  });
  ws.addEventListener('close', (event) => {
    if (socket !== ws) return;
    socket = null;
    if (event.code === 4401 || event.code === 4001) {
      sessionRejected();
      return;
    }
    if (event.code === 4404) {
      if (instances.has('default')) selectInstance('default');
      loadInstances('default').catch((error) => {
        reportError(error);
        scheduleReconnect(openedAt);
      });
      return;
    }
    scheduleReconnect(openedAt);
  });
}

export function closeSocket() {
  if (reconnectTimer != null) window.clearTimeout(reconnectTimer);
  reconnectTimer = null;
  reconnectDelay = 1000;
  const ws = socket;
  socket = null;
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) ws.close();
}

export function handleWsMessage(message) {
  if (!asObject(message)) return;
  const { type: eventType, event, data, payload, instance_id: instanceId, instance, ...fields } = message;
  const type = eventType ?? event;
  const contents = data ?? payload ?? fields;
  if (type === 'fleet_digest') {
    const items = Array.isArray(message.items) ? message.items : (Array.isArray(contents) ? contents : []);
    wsHandlers.receiveFleetDigest?.(items);
    return;
  }
  if (type === 'instance_created') {
    loadInstances().catch(reportError);
    return;
  }
  const activeId = appState.activeId;
  const rawId = instanceId ?? fields.inst_id ?? (typeof instance === 'string' ? instance : instance?.id)
    ?? contents?.instance_id ?? (typeof contents?.instance === 'string' ? contents.instance : contents?.instance?.id)
    ?? (type === 'instance_deleted' ? contents?.id : null) ?? activeId;
  if (rawId == null) return;
  const id = String(rawId);
  if (type === 'instance_deleted') {
    refreshDeletedInstance(id, message.fallback || contents?.fallback || 'default').catch(reportError);
    return;
  }
  if (!instances.has(id)) return;
  switch (type) {
    case 'status':
    case 'instance_updated':
      receiveStatus(id, asObject(contents?.instance) ? { ...contents, ...contents.instance }
        : asObject(instance) ? { ...instance, ...contents } : contents);
      break;
    case 'log_sync': {
      const latestSeq = Number(message.latest_seq ?? contents?.latest_seq);
      const truncated = Boolean(message.truncated ?? contents?.truncated);
      const prevSeq = lastLogSeqByInstance.get(id) || 0;
      if (truncated) {
        wsHandlers.deleteCachedLogs?.(id);
        lastLogSeqByInstance.set(id, 0);
        if (id === activeId) clearConsole();
      } else if (Number.isInteger(latestSeq) && latestSeq >= 0 && latestSeq < prevSeq) {
        wsHandlers.deleteCachedLogs?.(id);
        lastLogSeqByInstance.set(id, 0);
        if (id === activeId) {
          clearConsole();
          if (socket?.readyState === WebSocket.OPEN) sendSwitch(socket);
        }
      }
      break;
    }
    case 'log': {
      const entries = contents?.entries ?? contents?.logs ?? contents?.entry ?? contents?.log ?? contents;
      const accepted = recordInstanceLogs(id, Array.isArray(entries) ? entries : [entries]);
      if (id === activeId && accepted.length) appendLogs(accepted);
      break;
    }
    case 'afk':
      mergeAfk(id, contents);
      if (id === activeId) renderAfkStatus();
      break;
    case 'device_gui':
      receiveDeviceGui(id, contents);
      break;
    case 'mode_changed': {
      const mode = typeof contents === 'string' ? contents : contents?.mode ?? contents?.new_mode;
      if (mode === 'afk' || mode === 'gtnh_interactive') receiveStatus(id, { mode });
      break;
    }
    case 'auth_prompt':
      receiveAuthPrompt(id, contents);
      break;
    case 'telemetry':
      receiveTelemetry(id, contents, false);
      break;
    case 'ftb_stats':
      receiveFtbStats(id, contents, false);
      break;
    case 'inventory':
    case 'inventory_summary':
    case 'container':
    case 'quests':
    case 'vending':
      notifyViews('handleWsEvent', type, id, contents);
      break;
    default:
      break;
  }
}
