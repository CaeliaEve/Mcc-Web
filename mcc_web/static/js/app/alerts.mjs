import {
  $, alertBadge, asObject, click, confirmDialog, create, getLang, numberFrom,
  on, setDrawer, t, text, visible,
} from '../core/dom.mjs';
import { apiFetch, appState, instances } from '../core/api.mjs';

const alertsTabs = ['channels', 'history'];
const alertChannelsUrl = '/api/notifications/channels';

const alertErrorKeys = new Map([
  ['Channel not found', 'alerts.channel_missing'],
  ['At most 20 notification channels are supported', 'alerts.channel_limit'],
  ['Channel name must be 1–64 characters', 'alerts.name_invalid'],
  ['Invalid Telegram bot token', 'alerts.token_invalid'],
  ['Invalid Telegram chat ID', 'alerts.chat_invalid'],
  ['thread_id must be a positive integer or null', 'alerts.thread_invalid'],
  ['webhook_url is required', 'alerts.webhook_required'],
  ['Expected an HTTP(S) URL with a valid host and port', 'alerts.webhook_invalid'],
  ['Invalid Discord webhook URL', 'alerts.discord_invalid'],
  ['Custom webhooks require HTTPS', 'alerts.webhook_https'],
  ['Webhook URLs cannot contain a username or password', 'alerts.webhook_credentials'],
  ['Webhook host must resolve only to public IP addresses', 'alerts.webhook_public'],
  ['Webhook host could not be resolved', 'alerts.webhook_unresolved'],
  ['Use at most 32 keywords of at most 120 characters each', 'alerts.keyword_limits'],
  ['Invalid chat keyword regex', 'alerts.regex_invalid'],
  ['moon_lead_minutes must be an integer from 1 to 60', 'alerts.moon_lead_invalid'],
  ['Notification delivery timed out', 'alerts.delivery_timeout'],
  ['Notification manager is shutting down', 'alerts.delivery_shutdown'],
]);

let alerts = null;

export function getAlertsState() {
  return alerts;
}

export function openAlerts() {
  if (!appState.authenticated || alerts) return;
  setDrawer(false);
  alerts = {
    focus: document.activeElement, tab: 'channels', busy: false, ready: false,
    network: null, egress: null, channels: [], history: [], eventTypes: [], form: null, status: null,
  };
  setAlertsSubTab('channels');
  visible('alerts-modal', true);
  $('btn-close-alerts').focus();
  return loadAlerts();
}

export function closeAlerts() {
  if (!alerts) return;
  const { focus } = alerts;
  visible('alerts-modal', false);
  closeAlertForm(false);
  alerts = null;
  renderAlertsNetwork();
  renderAlertChannels();
  renderAlertHistory();
  renderAlertsStatus();
  if (appState.authenticated) focus?.focus();
}

export function setAlertsSubTab(tab) {
  if (!alerts || !alertsTabs.includes(tab)) return;
  alerts.tab = tab;
  for (const name of alertsTabs) {
    const selected = name === tab;
    const button = $(`btn-alerts-tab-${name}`);
    button.classList.toggle('is-active', selected);
    button.setAttribute('aria-selected', String(selected));
    button.tabIndex = selected ? 0 : -1;
    visible(`alerts-panel-${name}`, selected);
  }
}

export function renderAlertsStatus() {
  const status = alerts?.status;
  text('alerts-status', status ? t(status.key) : '');
  $('alerts-status').classList.toggle('is-error', status?.kind === 'error');
  $('alerts-status').classList.toggle('is-success', status?.kind === 'success');
}

function setAlertsStatus(key, kind) {
  alerts.status = key ? { key, kind } : null;
  renderAlertsStatus();
}

function updateAlertsControls() {
  const { busy, ready } = alerts;
  $('btn-new-alert-channel').setAttribute('aria-disabled', String(busy || !ready));
  for (const id of ['btn-refresh-alerts', 'btn-refresh-alert-history', 'btn-save-alert-channel', 'btn-cancel-alert-form']) {
    $(id).setAttribute('aria-disabled', String(busy));
  }
  for (const control of $('alerts-channel-list').querySelectorAll('[data-alert-action]')) {
    control.setAttribute('aria-disabled', String(busy));
  }
  $('alerts-form-fields').disabled = busy;
}

async function requestAlerts(url, options, progress, onSuccess, onError) {
  const state = alerts;
  if (!state || state.busy) return;
  state.busy = true;
  updateAlertsControls();
  setAlertsStatus(progress);
  try {
    const result = await apiFetch(url, options);
    if (alerts === state) await onSuccess(result);
  } catch (error) {
    if (alerts === state) onError(alertErrorKeys.get(error?.data?.error));
  } finally {
    if (alerts === state) {
      state.busy = false;
      updateAlertsControls();
    }
  }
}

export function loadAlerts() {
  return requestAlerts('/api/notifications', {}, 'alerts.loading', async (data) => {
    let egress = null;
    try {
      egress = await apiFetch('/api/network/egress');
    } catch (_) {
      egress = null;
    }
    if (!alerts) return;
    alerts.network = data.network;
    alerts.egress = egress;
    alerts.channels = data.channels;
    alerts.history = data.history;
    alerts.eventTypes = data.event_types;
    alerts.ready = true;
    setAlertsStatus(null);
    renderAlertsNetwork();
    renderAlertChannels();
    renderAlertHistory();
  }, () => setAlertsStatus('alerts.load_failed', 'error'));
}

function alertLabel(group, value) {
  const key = `alerts.${group}.${value}`;
  const label = t(key);
  return label === key ? (value || t('common.unknown')) : label;
}

export function renderAlertsNetwork() {
  const network = alerts?.network;
  const egress = alerts?.egress;
  const mc = asObject(egress?.mc) ? egress.mc : egress;
  const badges = [];
  if (network) {
    badges.push(network.proxy_configured
      ? alertBadge(t('alerts.proxy'), 'gold') : alertBadge(t('alerts.direct')));
    if (network.telegram_relay_configured) badges.push(alertBadge(t('alerts.telegram_relay'), 'emerald'));
    if (network.discord_relay_configured) badges.push(alertBadge(t('alerts.discord_relay'), 'emerald'));
  }
  if (asObject(mc)) {
    if (!mc.proxy_configured) {
      badges.push(alertBadge(t('alerts.mc_direct'), 'muted'));
    } else if (mc.proxy_scheme === 'invalid' || !mc.proxy_host) {
      badges.push(alertBadge(t('alerts.mc_proxy_invalid'), 'redstone'));
    } else {
      badges.push(alertBadge(
        t('alerts.mc_proxy_active', { target: `${mc.proxy_scheme}://${mc.proxy_host}` }),
        'gold',
      ));
    }
    badges.push(mc.srv_enabled !== false
      ? alertBadge(t('alerts.srv_on'), 'emerald')
      : alertBadge(t('alerts.srv_off'), 'muted'));
  }
  $('alerts-network-badges').replaceChildren(...badges);
}

function alertOption(value, label, checked) {
  const wrapper = create('label', 'mc-field mc-alert-option');
  const input = create('input', 'mc-checkbox');
  input.type = 'checkbox';
  input.value = value;
  input.checked = checked;
  if (value === 'nearby_player') input.id = 'alert-ev-nearby-player';
  else if (value === 'moon_phase') input.id = 'alert-ev-moon-phase';
  wrapper.append(input, create('span', null, label));
  return wrapper;
}

function restoreAlertChannelFocus(previous) {
  const replacement = previous?.isConnected ? previous
    : [...$('alerts-channel-list').querySelectorAll('[data-alert-action]')].find((control) => (
      control.dataset.alertAction === previous?.dataset.alertAction
      && control.dataset.alertChannel === previous?.dataset.alertChannel
    ));
  (replacement || $('btn-new-alert-channel')).focus();
}

export function renderAlertChannels() {
  const channels = alerts?.channels ?? [];
  const list = $('alerts-channel-list');
  const active = list.contains(document.activeElement) ? document.activeElement : null;
  const separator = getLang() === 'zh-CN' ? '、' : ', ';
  const cards = channels.map((channel) => {
    const card = create('li', 'mc-alert-card');
    const head = create('div', 'mc-alert-card-head');
    head.append(alertBadge(alertLabel('type', channel.type)), create('strong', null, channel.name));
    if (channel.type === 'telegram' && channel.remote_control) {
      head.append(alertBadge(t('alerts.remote_badge'), 'gold'));
    }
    const meta = create('div', 'mc-alert-card-meta');
    const scope = channel.instances.length
      ? channel.instances.map((id) => instances.get(id)?.name ?? id).join(separator)
      : t('alerts.all_instances');
    const events = channel.events.map((event) => alertLabel('event', event)).join(separator);
    meta.append(create('code', null, channel.masked_target || '—'),
      create('span', null, t('alerts.scope_summary', { scope })),
      create('span', null, t('alerts.events_summary', { events: events || t('alerts.no_events') })));

    const actions = create('div', 'mc-alert-card-actions');
    function markAction(control, action, label) {
      control.dataset.alertAction = action;
      control.dataset.alertChannel = channel.id;
      control.setAttribute('aria-disabled', String(alerts.busy));
      control.setAttribute('aria-label', label);
    }
    const enabled = alertOption(channel.id, t('alerts.enabled'), channel.enabled);
    const toggle = enabled.firstElementChild;
    markAction(toggle, 'enabled', t('alerts.enabled_for_channel', { name: channel.name }));
    toggle.addEventListener('change', () => {
      const checked = toggle.checked;
      toggle.checked = channel.enabled;
      toggleAlertChannelEnabled(channel, checked);
    });
    actions.append(enabled);
    for (const [action, key, handler] of [
      ['test', 'alerts.test', testAlertChannel],
      ['edit', 'sidebar.edit', openAlertForm],
      ['delete', 'common.delete', deleteAlertChannel],
    ]) {
      const label = t(key);
      const button = create('button', `mc-btn mc-btn-sm${action === 'delete' ? ' mc-btn-danger' : ''}`, label);
      button.type = 'button';
      markAction(button, action, t('alerts.action_for_channel', { action: label, name: channel.name }));
      button.addEventListener('click', () => handler(channel));
      actions.append(button);
    }
    card.append(head, meta, actions);
    return card;
  });
  list.replaceChildren(...cards);
  text('alerts-channel-count', String(channels.length));
  visible('alerts-channel-empty', Boolean(alerts?.ready && !channels.length));
  if (alerts && active) restoreAlertChannelFocus(active);
}

function alertDeliveryError(error) {
  const key = alertErrorKeys.get(error);
  if (key) return t(key);
  // The server redacts secrets; also mask any URL or token in returned diagnostics.
  return String(error).replace(/\[REDACTED\]|https?:\/\/[^\s<>"']+|\b\d+:[\w-]{20,}/gi, t('alerts.redacted'));
}

export function renderAlertHistory() {
  const history = (alerts?.history ?? []).slice(0, 20);
  const rows = history.map((entry) => {
    const row = create('li', 'mc-alert-history-row');
    const date = new Date(entry.timestamp);
    const time = create('time', null, Number.isNaN(date.getTime()) ? '—' : date.toLocaleString(getLang()));
    time.dateTime = entry.timestamp;
    const channel = create('div', 'mc-alert-history-channel');
    channel.append(create('strong', null, entry.channel_name), alertBadge(alertLabel('type', entry.channel_type)));
    const context = create('div', 'mc-alert-history-context');
    context.append(create('span', null, alertLabel('event', entry.event)),
      create('span', null, entry.instance_name || entry.instance_id || t('alerts.no_instance')));
    const status = t(entry.ok ? 'alerts.history_ok' : 'alerts.history_failed');
    row.append(time, channel, context, alertBadge(
      entry.status_code == null ? status : `${status} · HTTP ${entry.status_code}`, entry.ok ? 'emerald' : 'redstone'));
    if (entry.error) row.append(create('p', 'mc-alert-history-error mc-form-error', alertDeliveryError(entry.error)));
    return row;
  });
  $('alerts-history-list').replaceChildren(...rows);
  text('alerts-history-count', String(history.length));
  visible('alerts-history-empty', Boolean(alerts?.ready && !history.length));
}

function checkedAlertValues(id) {
  return [...$(id).querySelectorAll('input:checked')].map((input) => input.value);
}

function updateAlertInstanceScope() {
  const limited = !$('alert-ch-all-instances').checked;
  visible('alert-ch-instances-list', limited);
  visible('alert-ch-instances-empty', limited && !$('alert-ch-instances-list').childElementCount);
}

export function renderAlertInstances(selected = checkedAlertValues('alert-ch-instances-list')) {
  const choices = new Map([...instances.values()].map(({ id, name }) => [id, name]));
  for (const id of selected) {
    if (!choices.has(id)) choices.set(id, id);
  }
  $('alert-ch-instances-list').replaceChildren(...[...choices].map(([id, name]) => (
    alertOption(id, name, selected.includes(id))
  )));
  updateAlertInstanceScope();
}

export function openAlertForm(channel) {
  if (!alerts?.ready || alerts.busy || alerts.form) return;
  alerts.form = { channel, focus: document.activeElement, error: null };
  $('alerts-channel-form').reset();
  if (channel) {
    $('alert-ch-type').value = channel.type;
    $('alert-ch-name').value = channel.name;
    $('alert-ch-lang').value = channel.lang;
    $('alert-ch-cooldown').value = channel.cooldown_seconds;
    $('alert-ch-enabled').checked = channel.enabled;
    $('alert-ch-chat-id').value = channel.chat_id ?? '';
    $('alert-ch-thread-id').value = channel.thread_id ?? '';
    $('alert-ch-remote-control').checked = Boolean(channel.remote_control);
    $('alert-ch-allowed-chats').value = Array.isArray(channel.allowed_chat_ids) ? channel.allowed_chat_ids.join('\n') : '';
    $('alert-ch-keywords').value = channel.keywords.join('\n');
    if ($('alert-ch-moon-lead')) $('alert-ch-moon-lead').value = channel.moon_lead_minutes ?? 10;
  } else {
    $('alert-ch-remote-control').checked = false;
    $('alert-ch-allowed-chats').value = '';
    if ($('alert-ch-moon-lead')) $('alert-ch-moon-lead').value = 10;
  }
  const eventTypes = [...(alerts.eventTypes || [])];
  if (!eventTypes.includes('nearby_player')) eventTypes.push('nearby_player');
  if (!eventTypes.includes('moon_phase')) eventTypes.push('moon_phase');
  const selectedEvents = channel?.events ?? eventTypes.filter((event) => !['online', 'nearby_player', 'moon_phase'].includes(event));
  $('alert-ch-events').replaceChildren(...eventTypes.map((event) => (
    alertOption(event, alertLabel('event', event), selectedEvents.includes(event))
  )));
  const scope = channel?.instances ?? [];
  $('alert-ch-all-instances').checked = !scope.length;
  renderAlertInstances(scope);
  updateAlertFormFields();
  setAlertsStatus(null);
  visible('alerts-channel-overview', false);
  visible('alerts-channel-form', true);
  $('alert-ch-name').focus();
}

export function closeAlertForm(restoreFocus = true) {
  const form = alerts?.form;
  if (!form) return;
  alerts.form = null;
  visible('alerts-channel-form', false);
  visible('alerts-channel-overview', true);
  $('alerts-channel-form').reset();
  $('alert-ch-events').replaceChildren();
  $('alert-ch-instances-list').replaceChildren();
  text('alerts-form-error', '');
  if (restoreFocus && alerts.tab === 'channels') restoreAlertChannelFocus(form.focus);
}

export function updateAlertFormFields() {
  if (!alerts?.form) return;
  const { channel, error } = alerts.form;
  const type = $('alert-ch-type').value;
  const telegram = type === 'telegram';
  const keepSecret = channel?.type === type && channel.has_secret;
  for (const button of $('alerts-channel-form').querySelectorAll('[data-alert-type-choice] > button')) {
    button.setAttribute('aria-pressed', String(button.value === type));
  }
  text('alerts-form-title', channel ? t('alerts.edit_title', { name: channel.name }) : t('alerts.new_title'));
  text('alerts-form-error', error ? t(error) : '');
  visible('alert-ch-webhook-wrap', !telegram);
  visible('alert-ch-telegram-wrap', telegram);
  $('alert-ch-webhook').disabled = telegram;
  $('alert-ch-webhook').required = !telegram && !keepSecret;
  $('alert-ch-bot-token').disabled = $('alert-ch-chat-id').disabled = $('alert-ch-thread-id').disabled = !telegram;
  $('alert-ch-bot-token').required = telegram && !keepSecret;
  $('alert-ch-chat-id').required = telegram;
  $('alert-ch-remote-control').disabled = !telegram;
  const remoteOn = telegram && $('alert-ch-remote-control').checked;
  visible('alert-ch-allowed-chats-wrap', remoteOn);
  $('alert-ch-allowed-chats').disabled = !remoteOn;
  $('alert-ch-allowed-chats').required = remoteOn;
  text('alert-ch-webhook-hint', t(!telegram && keepSecret ? 'alerts.webhook_keep' : 'alerts.webhook_hint'));
  text('alert-ch-telegram-hint', telegram && keepSecret
    ? t('alerts.telegram_keep', { token: channel.masked_secret || '***' }) : t('alerts.telegram_hint'));
  for (const input of $('alert-ch-events').querySelectorAll('input')) {
    input.nextElementSibling.textContent = alertLabel('event', input.value);
  }
  const selectedEvents = checkedAlertValues('alert-ch-events');
  visible('alert-ch-keywords-wrap', selectedEvents.includes('chat_keyword'));
  visible('alert-ch-moon-lead-wrap', selectedEvents.includes('moon_phase'));
  updateAlertInstanceScope();
}

function setAlertFormError(key, field) {
  if (!alerts?.form) return;
  alerts.form.error = key;
  text('alerts-form-error', key ? t(key) : '');
  if (field) $(field).focus();
}

function splitAlertKeywords(value) {
  const keywords = [];
  for (let line of value.split(/[\r\n]+/)) {
    while ((line = line.replace(/^[\s,，]+/, ''))) {
      // A slash-delimited pattern can contain commas, escapes, and character classes.
      const pattern = line.match(/^\/(?:\\.|\[(?:\\.|[^\\\]])*\]|[^\\[])*?\/(?=\s*(?:[,，]|$))/);
      const entry = pattern?.[0] ?? line.split(/[,，]/, 1)[0];
      keywords.push(entry.trim());
      line = line.slice(entry.length);
    }
  }
  return keywords;
}

function alertChannelUrl(id) {
  return `${alertChannelsUrl}/${encodeURIComponent(id)}`;
}

function updateAlertChannel(channel) {
  const index = alerts.channels.findIndex((item) => item.id === channel.id);
  if (index === -1) alerts.channels.push(channel);
  else alerts.channels[index] = channel;
  renderAlertChannels();
}

export function saveAlertChannel() {
  if (!alerts?.form || alerts.busy) return;
  const { channel } = alerts.form;
  const type = $('alert-ch-type').value;
  const name = $('alert-ch-name').value.trim();
  const cooldown = numberFrom('alert-ch-cooldown');
  if (!name || name.length > 64) return setAlertFormError('alerts.name_invalid', 'alert-ch-name');
  if (!Number.isInteger(cooldown) || cooldown < 0 || cooldown > 3600) {
    return setAlertFormError('alerts.cooldown_invalid', 'alert-ch-cooldown');
  }
  const all = $('alert-ch-all-instances').checked;
  const scope = all ? [] : checkedAlertValues('alert-ch-instances-list');
  if (!all && !scope.length) return setAlertFormError('alerts.scope_required', 'alert-ch-all-instances');
  const selectedEvents = checkedAlertValues('alert-ch-events');
  const moonLeadRaw = $('alert-ch-moon-lead') ? numberFrom('alert-ch-moon-lead') : 10;
  const moonLead = moonLeadRaw ?? 10;
  if (selectedEvents.includes('moon_phase') && (!Number.isInteger(moonLead) || moonLead < 1 || moonLead > 60)) {
    return setAlertFormError('alerts.moon_lead_invalid', 'alert-ch-moon-lead');
  }
  const body = {
    type, name, cooldown_seconds: cooldown, instances: scope,
    lang: $('alert-ch-lang').value, enabled: $('alert-ch-enabled').checked,
    events: selectedEvents,
    keywords: splitAlertKeywords($('alert-ch-keywords').value),
    moon_lead_minutes: Number.isInteger(moonLead) && moonLead >= 1 && moonLead <= 60 ? moonLead : 10,
  };
  if (type === 'telegram') {
    const token = $('alert-ch-bot-token').value.trim();
    if (token) body.bot_token = token;
    else if ($('alert-ch-bot-token').required) return setAlertFormError('alerts.token_required', 'alert-ch-bot-token');
    const chatId = $('alert-ch-chat-id').value.trim();
    if (!chatId) return setAlertFormError('alerts.chat_invalid', 'alert-ch-chat-id');
    const thread = numberFrom('alert-ch-thread-id');
    if ($('alert-ch-thread-id').validity?.badInput || (thread !== undefined && (!Number.isSafeInteger(thread) || thread < 1))) {
      return setAlertFormError('alerts.thread_invalid', 'alert-ch-thread-id');
    }
    body.chat_id = chatId;
    body.thread_id = thread ?? null;
    const remoteControl = $('alert-ch-remote-control').checked;
    const rawAllowed = $('alert-ch-allowed-chats').value.split(/[\s,，]+/).map((entry) => entry.trim()).filter(Boolean);
    if (remoteControl && !rawAllowed.length) {
      return setAlertFormError('alerts.allowed_chats_required', 'alert-ch-allowed-chats');
    }
    if (rawAllowed.some((entry) => !/^-?\d+$/.test(entry))) {
      return setAlertFormError('alerts.allowed_chats_invalid', 'alert-ch-allowed-chats');
    }
    body.remote_control = remoteControl;
    body.allowed_chat_ids = rawAllowed;
  } else {
    const url = $('alert-ch-webhook').value.trim();
    if (url) body.webhook_url = url;
    else if ($('alert-ch-webhook').required) return setAlertFormError('alerts.webhook_required', 'alert-ch-webhook');
  }
  const url = channel ? alertChannelUrl(channel.id) : alertChannelsUrl;
  setAlertFormError(null);
  return requestAlerts(url, { method: channel ? 'PATCH' : 'POST', body }, 'alerts.saving', (result) => {
    updateAlertChannel(result.channel);
    closeAlertForm();
    setAlertsStatus('alerts.saved', 'success');
  }, (key) => {
    setAlertsStatus(null);
    setAlertFormError(key || 'alerts.save_failed');
  });
}

export function toggleAlertChannelEnabled(channel, enabled) {
  return requestAlerts(alertChannelUrl(channel.id), { method: 'PATCH', body: { enabled } }, 'alerts.saving', (result) => {
    updateAlertChannel(result.channel);
    setAlertsStatus('alerts.saved', 'success');
  }, (key) => setAlertsStatus(key || 'alerts.update_failed', 'error'));
}

export function testAlertChannel(channel) {
  return requestAlerts(`${alertChannelUrl(channel.id)}/test`, { method: 'POST' }, 'alerts.sending_test', (result) => {
    alerts.history = result.history;
    renderAlertHistory();
    setAlertsStatus(result.ok ? 'alerts.test_sent' : 'alerts.test_failed', result.ok ? 'success' : 'error');
  }, (key) => setAlertsStatus(key || 'alerts.test_request_failed', 'error'));
}

export async function deleteAlertChannel(channel) {
  const state = alerts;
  if (!state || state.busy) return;
  const confirmed = await confirmDialog({
    title: t('alerts.delete_title'), message: t('alerts.delete_confirm', { name: channel.name }),
    confirmText: t('common.delete'), danger: true,
  });
  if (!confirmed || alerts !== state) return;
  return requestAlerts(alertChannelUrl(channel.id), { method: 'DELETE' }, 'alerts.deleting', () => {
    alerts.channels = alerts.channels.filter(({ id }) => id !== channel.id);
    renderAlertChannels();
    setAlertsStatus('alerts.deleted', 'success');
  }, (key) => setAlertsStatus(key || 'alerts.delete_failed', 'error'));
}

export function trapAlertsFocus(event) {
  if (!alerts || event.key !== 'Tab') return;
  const controls = [...event.currentTarget.querySelectorAll('button:enabled, input:enabled, select:enabled, textarea:enabled, [tabindex="0"]')]
    .filter((node) => node.tabIndex >= 0 && !node.closest('[hidden]'));
  const first = controls[0];
  const last = controls.at(-1);
  if (event.shiftKey ? event.target !== first : event.target !== last) return;
  event.preventDefault();
  (event.shiftKey ? last : first).focus();
}

export function bindAlertsControls() {
  click(['btn-open-alerts', 'drawer-btn-alerts'], openAlerts);
  click(['btn-close-alerts'], closeAlerts);
  click(['btn-refresh-alerts', 'btn-refresh-alert-history'], loadAlerts);
  click(['btn-new-alert-channel'], () => openAlertForm());
  click(['btn-cancel-alert-form'], () => { if (!alerts?.busy) closeAlertForm(); });
  for (const tab of alertsTabs) click([`btn-alerts-tab-${tab}`], () => setAlertsSubTab(tab));
  on('alerts-tabs', 'keydown', (event) => {
    if (!alerts || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 'channels' : event.key === 'End' ? 'history'
      : alerts.tab === 'channels' ? 'history' : 'channels';
    setAlertsSubTab(next);
    $(`btn-alerts-tab-${next}`).focus();
  });
  on('alerts-modal', 'click', (event) => {
    if (event.target === $('alerts-modal')) closeAlerts();
  });
  on('alerts-modal', 'keydown', trapAlertsFocus);
  on('confirm-modal', 'keydown', trapAlertsFocus);
  on('alerts-channel-form', 'click', (event) => {
    const button = event.target.closest('[data-alert-type-choice] > button');
    const field = $('alert-ch-type');
    if (!button || field.value === button.value) return;
    field.value = button.value;
    $('alert-ch-webhook').value = '';
    $('alert-ch-bot-token').value = '';
    setAlertFormError(null);
    updateAlertFormFields();
  });
  on('alerts-channel-form', 'input', () => setAlertFormError(null));
  on('alerts-channel-form', 'submit', (event) => { event.preventDefault(); saveAlertChannel(); });
  on('alert-ch-events', 'change', updateAlertFormFields);
  on('alert-ch-remote-control', 'change', updateAlertFormFields);
  on('alert-ch-all-instances', 'change', updateAlertInstanceScope);
}
