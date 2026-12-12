(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const tabs = ['terminal', 'afk', 'inventory', 'quests', 'quests-2d', 'vending'];
  const gtnhTabs = new Set(tabs.slice(2));
  const alertsTabs = ['channels', 'history'];
  const opsTabs = ['backup', 'audit'];
  const alertChannelsUrl = '/api/notifications/channels';
  const instances = new Map();
  const pins = new Map();
  const afkStates = new Map();
  const telemetryStates = new Map();
  const pingStates = new Map();
  const authPrompts = new Map();
  const lastLogSeqByInstance = new Map();
  const logEntriesByInstance = new Map();
  const commandHistory = [];
  const pinQueue = [];
  let activeId = null;
  let activeTab = 'terminal';
  let views = null;
  let authenticated = false;
  let sessionVersion = 0;
  let rosterRequest = 0;
  let afkRequest = 0;
  let afkLoading = false;
  let afkReady = false;
  let socket = null;
  let reconnectTimer = null;
  let reconnectDelay = 1000;
  let authFocus = null;
  let passwordFocus = null;
  let addInstanceFocus = null;
  let addAutostartTouched = false;
  let editInstanceFocus = null;
  let editingInstanceId = null;
  let passwordChange = null;
  let pinDialog = null;
  let pendingConfirm = null;
  let alerts = null;
  let ops = null;
  let waypointsModal = null;
  let packetTap = null;
  let playersPopoverOpen = false;
  let nearbyPopoverOpen = false;
  let respawnBusy = false;
  let autoScroll = true;
  let voiceEnabled = false;
  let historyIndex = 0;
  let historyDraft = '';

  const FALLBACK_TEXT = {
    'inst.err_auth_url': 'Enter a Yggdrasil API URL starting with http:// or https://.',
    'inst.login_ms_label': 'Account Note (optional)',
    'inst.login_ms_placeholder': 'Optional; resolved automatically after sign-in',
    'inst.login_ms_hint': 'A Microsoft device code prompt will appear on start—no password required here.',
    'inst.login_ygg_label': 'Login Email / Username',
    'inst.login_ygg_placeholder': 'e.g. player@example.com',
    'inst.login_ygg_hint': 'Enter your skin site Authlib-Injector / Yggdrasil API URL.',
    'inst.login_offline_label': 'In-Game Username',
    'inst.login_offline_placeholder': 'e.g. Steve',
    'inst.login_offline_hint': 'Only for offline-mode servers with online verification disabled.',
  };

  function getLang() {
    return window.MccI18n?.getLang?.() || 'en';
  }

  function t(key, params) {
    if (window.MccI18n?.t) return window.MccI18n.t(key, params);
    let out = FALLBACK_TEXT[key] ?? key;
    if (params && typeof params === 'object') {
      out = out.replace(/\{(\w+)\}/g, (_, k) => (params[k] === undefined || params[k] === null ? '' : String(params[k])));
    }
    return out;
  }

  function itemName(item) {
    if (window.MccI18n?.itemName) return window.MccI18n.itemName(item);
    if (!item || typeof item !== 'object') return '';
    return String(item.name_en || item.name || item.name_zh || item.registry || (item.item_id != null ? `Item #${item.item_id}` : t('common.item')));
  }

  function currencyLabel(type, fallback) {
    return window.MccI18n?.currencyLabel ? window.MccI18n.currencyLabel(type, fallback) : (fallback || type);
  }

  function categoryLabel(category) {
    return window.MccI18n?.categoryLabel ? window.MccI18n.categoryLabel(category) : category;
  }

  function applyDom(root) {
    window.MccI18n?.applyDom?.(root);
  }

  const asObject = (value) => value && typeof value === 'object' && !Array.isArray(value);
  const text = (id, value) => { $(id).textContent = value ?? ''; };
  const visible = (id, show) => {
    const node = $(id);
    node.hidden = !show;
    node.classList.toggle('hidden', !show);
  };
  const isVisible = (id) => !$(id).hidden && !$(id).classList.contains('hidden');
  const create = (tag, className, label) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (label != null) node.textContent = label;
    return node;
  };
  const on = (id, event, handler) => $(id).addEventListener(event, handler);
  const click = (ids, handler) => ids.forEach((id) => on(id, 'click', handler));
  const getActiveInstance = () => instances.get(activeId) || null;
  const instanceUrl = (id, suffix = '') => `/api/instances/${encodeURIComponent(id)}${suffix}`;
  const abort = () => new DOMException(t('common.aborted'), 'AbortError');

  function escapeHtml(value) {
    const entities = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(value ?? '').replace(/[&<>"']/g, (character) => entities[character]);
  }

  const mcStyles = { k: 'mc-fmt-k', l: 'mc-fmt-l', o: 'mc-fmt-o', n: 'mc-fmt-n', m: 'mc-fmt-m' };
  const CHAT_URL_RE = /(https?:\/\/[^\s<>"'`]+)/gi;
  const URL_TRAIL_RE = /[.,;:!?)}\]]+$/;

  function renderMcFormattedLine(rawText, plainText, { linkify = false } = {}) {
    const source = String(rawText || (plainText ?? ''));
    const fragment = document.createDocumentFragment();
    const codes = /§([0-9a-fklmnor])/gi;
    // Colors reset Minecraft's active text modifiers.
    let color = '';
    const modifiers = new Set();
    const appendPlain = (part, className) => {
      if (!part) return;
      fragment.append(create('span', className, part));
    };
    const append = (part) => {
      if (!part) return;
      const classes = color ? [`mc-c-${color}`] : [];
      classes.push(...modifiers);
      const className = classes.join(' ');
      if (!linkify || !/https?:\/\//i.test(part)) {
        appendPlain(part, className);
        return;
      }
      CHAT_URL_RE.lastIndex = 0;
      let cursor = 0;
      let urlMatch;
      while ((urlMatch = CHAT_URL_RE.exec(part)) !== null) {
        appendPlain(part.slice(cursor, urlMatch.index), className);
        const rawUrl = urlMatch[0];
        const trail = rawUrl.match(URL_TRAIL_RE)?.[0] ?? '';
        const cleanUrl = trail ? rawUrl.slice(0, -trail.length) : rawUrl;
        if (cleanUrl && /^https?:\/\/[^/\s]+/i.test(cleanUrl)) {
          const link = create('a', className ? `mc-chat-link ${className}` : 'mc-chat-link', cleanUrl);
          link.href = cleanUrl;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          fragment.append(link);
          appendPlain(trail, className);
        } else {
          appendPlain(rawUrl, className);
        }
        cursor = CHAT_URL_RE.lastIndex;
      }
      appendPlain(part.slice(cursor), className);
    };
    let last = 0;
    let match;
    while ((match = codes.exec(source)) !== null) {
      const code = match[1].toLowerCase();
      append(source.slice(last, match.index));
      if (mcStyles[code]) {
        modifiers.add(mcStyles[code]);
      } else {
        modifiers.clear();
        color = code === 'r' ? '' : code;
      }
      last = codes.lastIndex;
    }
    if (!last) {
      if (/\b(?:Disconnected\s*:|Error\b)/i.test(source)) color = 'c';
      else if (/\bFML\b/i.test(source)) color = '6';
      else if (source.includes('[Web控制台]') || source.includes('[Web Console]')) color = 'b';
      else if (/\bSwitched to\b/i.test(source)) color = 'a';
    }
    append(source.slice(last));
    return fragment;
  }

  function renderMcText(raw) {
    const wrapper = create('div');
    wrapper.append(renderMcFormattedLine(raw));
    return wrapper.innerHTML;
  }

  function showToast(kind, message, title) {
    const icons = { success: '◆', error: '!', warning: '!', info: '✦', advancement: '◆' };
    const titles = {
      success: t('toast.success'),
      error: t('toast.error'),
      warning: t('toast.warning'),
      info: t('toast.info'),
      advancement: t('toast.advancement'),
    };
    const flavor = Object.hasOwn(icons, kind) ? kind : 'info';
    const toast = create('div', `mc-toast is-${flavor}`);
    const icon = create('span', 'mc-toast-icon', icons[flavor]);
    icon.setAttribute('aria-hidden', 'true');
    const content = create('div', 'mc-toast-content');
    content.append(create('strong', 'mc-toast-title', title ?? titles[flavor]),
      create('div', 'mc-toast-message', message));
    toast.append(icon, content);
    $('toast-stack').append(toast);
    window.setTimeout(() => toast.remove(), 4000);
  }

  function errorMessage(error) {
    return error?.message || t('common.request_failed');
  }

  function reportError(error) {
    if (error?.name !== 'AbortError' && error?.status !== 401) showToast('error', errorMessage(error));
  }

  function run(task) {
    return (...args) => Promise.resolve().then(() => task(...args)).catch(reportError);
  }

  class ApiError extends Error {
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

  async function apiFetch(url, options = {}) {
    const version = sessionVersion;
    const { headers: suppliedHeaders, body, loginOnUnauthorized = true, ...rest } = options;
    const headers = new Headers(suppliedHeaders);
    headers.set('Accept', 'application/json');
    const json = Array.isArray(body) || Object.prototype.toString.call(body) === '[object Object]';
    if (json) headers.set('Content-Type', 'application/json');
    const response = await fetch(url, {
      ...rest, credentials: 'same-origin', headers, body: json ? JSON.stringify(body) : body
    });
    if (response.status === 401 && loginOnUnauthorized && version === sessionVersion) sessionRejected();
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

  function setAuthenticated(signedIn, result) {
    authenticated = signedIn;
    $('btn-change-password').disabled = !signedIn;
    $('drawer-btn-change-password').disabled = !signedIn;
    $('btn-open-alerts').disabled = !signedIn;
    $('drawer-btn-alerts').disabled = !signedIn;
    $('btn-open-ops').disabled = !signedIn;
    $('drawer-btn-ops').disabled = !signedIn;
    $('btn-open-waypoints').disabled = !signedIn;
    $('drawer-btn-waypoints').disabled = !signedIn;
    $('btn-open-packet-tap').disabled = !signedIn;
    $('drawer-btn-packet-tap').disabled = !signedIn;
    visible('password-warning-banner', signedIn && result?.must_change_password === true);
  }

  async function checkSession() {
    const version = sessionVersion;
    const result = await apiFetch('/api/auth/check');
    if (version !== sessionVersion) return false;
    setAuthenticated(result?.authenticated === true, result);
    return authenticated;
  }

  function renewSession(result) {
    sessionVersion += 1;
    setAuthenticated(true, result);
    closeSocket();
    connectSocket();
    if (afkLoading && activeId != null) loadAfkConfig(activeId).catch(reportError);
  }

  function sessionRejected() {
    // The server can revoke the old session before the password response sets the new cookie.
    if (passwordChange) passwordChange.sessionRejected = true;
    else requireLogin();
  }

  function openAuth() {
    if (!isVisible('auth-modal') || !authenticated) authFocus = authenticated ? document.activeElement : null;
    text('auth-error', '');
    visible('btn-close-auth', authenticated);
    visible('auth-modal', true);
    $('password-input').focus();
  }

  function closeAuth() {
    visible('auth-modal', false);
    $('auth-form').reset();
    text('auth-error', '');
    authFocus?.focus();
    authFocus = null;
  }

  function cancelAuth() {
    if (authenticated && !$('btn-login').disabled) closeAuth();
  }

  let aboutFocus = null;
  let contributorsLoaded = false;
  let contributorsLoading = false;
  const GITHUB_REPO = 'CaeliaEve/Mcc-Web';
  const DEFAULT_CONTRIBUTORS = [
    {
      login: 'CaeliaEve',
      html_url: 'https://github.com/CaeliaEve',
      avatar_url: 'https://github.com/CaeliaEve.png?size=64'
    }
  ];

  function isSafeHttpsUrl(value) {
    try {
      const parsed = new URL(String(value || ''));
      return parsed.protocol === 'https:';
    } catch (_) {
      return false;
    }
  }

  function renderContributors(list) {
    const container = $('about-contributors-list');
    if (!container) return;
    const entries = Array.isArray(list) && list.length ? list : DEFAULT_CONTRIBUTORS;
    const fragment = document.createDocumentFragment();
    for (const item of entries) {
      const login = String(item?.login || '').trim();
      if (!login) continue;
      const chip = document.createElement('a');
      chip.className = 'mc-contributor-chip';
      chip.href = isSafeHttpsUrl(item.html_url)
        ? item.html_url
        : `https://github.com/${encodeURIComponent(login)}`;
      chip.target = '_blank';
      chip.rel = 'noopener noreferrer';

      const avatar = document.createElement('span');
      avatar.className = 'mc-contributor-avatar';
      const fallbackInitial = login.slice(0, 1).toUpperCase();
      if (isSafeHttpsUrl(item.avatar_url)) {
        const img = document.createElement('img');
        img.src = item.avatar_url;
        img.alt = '';
        img.loading = 'lazy';
        img.decoding = 'async';
        img.referrerPolicy = 'no-referrer';
        img.addEventListener('error', () => {
          img.remove();
          avatar.textContent = fallbackInitial;
        });
        avatar.appendChild(img);
      } else {
        avatar.textContent = fallbackInitial;
      }

      const name = document.createElement('span');
      name.className = 'mc-contributor-name';
      name.textContent = login;

      chip.append(avatar, name);
      fragment.appendChild(chip);
    }
    container.replaceChildren(fragment);
  }

  async function loadContributors() {
    if (contributorsLoaded || contributorsLoading) return;
    contributorsLoading = true;
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = controller ? window.setTimeout(() => controller.abort(), 4000) : null;
    try {
      const response = await fetch(
        `https://api.github.com/repos/${GITHUB_REPO}/contributors?per_page=12`,
        {
          headers: { Accept: 'application/vnd.github+json' },
          signal: controller ? controller.signal : undefined
        }
      );
      if (!response.ok) return;
      const raw = await response.json();
      if (!Array.isArray(raw)) return;
      const people = raw
        .filter((entry) => entry && entry.login && entry.type !== 'Bot' && !String(entry.login).endsWith('[bot]'))
        .map((entry) => ({
          login: String(entry.login),
          html_url: entry.html_url,
          avatar_url: entry.avatar_url
        }));
      if (people.length) {
        contributorsLoaded = true;
        renderContributors(people);
      }
    } catch (_) {
      // Offline or rate-limited: keep the built-in contributor list quietly.
    } finally {
      contributorsLoading = false;
      if (timer != null) window.clearTimeout(timer);
    }
  }

  function openAbout() {
    setDrawer(false);
    aboutFocus = document.activeElement;
    if (!contributorsLoaded) renderContributors(DEFAULT_CONTRIBUTORS);
    visible('about-modal', true);
    $('btn-close-about')?.focus();
    loadContributors();
  }

  function closeAbout() {
    visible('about-modal', false);
    aboutFocus?.focus();
    aboutFocus = null;
  }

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
    ['Notification delivery timed out', 'alerts.delivery_timeout'],
    ['Notification manager is shutting down', 'alerts.delivery_shutdown'],
  ]);

  function openAlerts() {
    if (!authenticated || alerts) return;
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

  function closeAlerts() {
    if (!alerts) return;
    const { focus } = alerts;
    visible('alerts-modal', false);
    closeAlertForm(false);
    alerts = null;
    renderAlertsNetwork();
    renderAlertChannels();
    renderAlertHistory();
    renderAlertsStatus();
    if (authenticated) focus?.focus();
  }

  function setAlertsSubTab(tab) {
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

  function renderAlertsStatus() {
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

  function loadAlerts() {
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

  function alertBadge(label, tone = 'muted') {
    return create('span', `mc-badge is-${tone}`, label);
  }

  function alertLabel(group, value) {
    const key = `alerts.${group}.${value}`;
    const label = t(key);
    return label === key ? (value || t('common.unknown')) : label;
  }

  function renderAlertsNetwork() {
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

  function renderAlertChannels() {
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

  function renderAlertHistory() {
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

  function renderAlertInstances(selected = checkedAlertValues('alert-ch-instances-list')) {
    const choices = new Map([...instances.values()].map(({ id, name }) => [id, name]));
    for (const id of selected) {
      if (!choices.has(id)) choices.set(id, id);
    }
    $('alert-ch-instances-list').replaceChildren(...[...choices].map(([id, name]) => (
      alertOption(id, name, selected.includes(id))
    )));
    updateAlertInstanceScope();
  }

  function openAlertForm(channel) {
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
    } else {
      $('alert-ch-remote-control').checked = false;
      $('alert-ch-allowed-chats').value = '';
    }
    const eventTypes = [...(alerts.eventTypes || [])];
    if (!eventTypes.includes('nearby_player')) eventTypes.push('nearby_player');
    const selectedEvents = channel?.events ?? eventTypes.filter((event) => event !== 'online' && event !== 'nearby_player');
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

  function closeAlertForm(restoreFocus = true) {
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

  function updateAlertFormFields() {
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
    visible('alert-ch-keywords-wrap', checkedAlertValues('alert-ch-events').includes('chat_keyword'));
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

  function saveAlertChannel() {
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
    const body = {
      type, name, cooldown_seconds: cooldown, instances: scope,
      lang: $('alert-ch-lang').value, enabled: $('alert-ch-enabled').checked,
      events: checkedAlertValues('alert-ch-events'),
      keywords: splitAlertKeywords($('alert-ch-keywords').value),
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

  function toggleAlertChannelEnabled(channel, enabled) {
    return requestAlerts(alertChannelUrl(channel.id), { method: 'PATCH', body: { enabled } }, 'alerts.saving', (result) => {
      updateAlertChannel(result.channel);
      setAlertsStatus('alerts.saved', 'success');
    }, (key) => setAlertsStatus(key || 'alerts.update_failed', 'error'));
  }

  function testAlertChannel(channel) {
    return requestAlerts(`${alertChannelUrl(channel.id)}/test`, { method: 'POST' }, 'alerts.sending_test', (result) => {
      alerts.history = result.history;
      renderAlertHistory();
      setAlertsStatus(result.ok ? 'alerts.test_sent' : 'alerts.test_failed', result.ok ? 'success' : 'error');
    }, (key) => setAlertsStatus(key || 'alerts.test_request_failed', 'error'));
  }

  async function deleteAlertChannel(channel) {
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

  function trapAlertsFocus(event) {
    if (!alerts || event.key !== 'Tab') return;
    const controls = [...event.currentTarget.querySelectorAll('button:enabled, input:enabled, select:enabled, textarea:enabled, [tabindex="0"]')]
      .filter((node) => node.tabIndex >= 0 && !node.closest('[hidden]'));
    const first = controls[0];
    const last = controls.at(-1);
    if (event.shiftKey ? event.target !== first : event.target !== last) return;
    event.preventDefault();
    (event.shiftKey ? last : first).focus();
  }

  function openPassword() {
    if (!authenticated) return;
    setDrawer(false);
    passwordFocus = document.activeElement;
    text('password-error', '');
    visible('password-modal', true);
    $('current-password').focus();
  }

  function closePassword() {
    visible('password-modal', false);
    $('password-form').reset();
    text('password-error', '');
    if (authenticated && passwordFocus) {
      passwordFocus.focus();
      if (document.activeElement !== passwordFocus) $('btn-change-password').focus();
    }
    passwordFocus = null;
  }

  function cancelPassword() {
    if (!$('btn-save-password').disabled) closePassword();
  }

  function requireLogin() {
    setAuthenticated(false);
    sessionVersion += 1;
    closeSocket();
    closePassword();
    pins.clear();
    cancelPins();
    finishConfirm(false);
    closeAlerts();
    closeOps();
    closeWaypoints();
    closePacketTap();
    setPlayersPopover(false);
    setNearbyPopover(false);
    setAddInstance(false);
    closeEditInstance();
    visible('ms-auth-modal', false);
    hideTooltip();
    setDrawer(false);
    instances.clear();
    afkStates.clear();
    telemetryStates.clear();
    pingStates.clear();
    authPrompts.clear();
    lastLogSeqByInstance.clear();
    logEntriesByInstance.clear();
    commandHistory.length = 0;
    historyIndex = 0;
    historyDraft = '';
    $('cmd-input').value = '';
    $('password-input').value = '';
    $('toast-stack').replaceChildren();
    $('afk-config-form').reset();
    activeId = null;
    afkLoading = afkReady = false;
    clearConsole();
    updateTabBadges({ inv: 0, quests: 0, vendingOpen: false });
    activateTab('terminal');
    renderRoster();
    renderActive();
    renderAfkStatus();
    renderTelemetry();
    renderAuthPrompt();
    notifyViews('onInstanceChanged', null);
    openAuth();
  }

  function pinRejected(error) {
    if (error?.status !== 403) return false;
    const data = error.data;
    return data?.pin_required === true || [
      data, data?.code, data?.error, data?.error?.code, data?.detail, data?.detail?.code, data?.message
    ].some((code) => typeof code === 'string' && /^(pin_required|invalid_pin|pin_invalid)$/i.test(code.trim()));
  }

  function getCachedPin(id) {
    return pins.get(id) ?? '';
  }

  async function mutateWithPin(method, url, body, id) {
    const version = sessionVersion;
    const sentPin = getCachedPin(id);
    const send = (pin) => apiFetch(url, { method, body: { ...body, pin } });
    try {
      return await send(sentPin);
    } catch (error) {
      if (!pinRejected(error) || version !== sessionVersion) throw error;
      if (getCachedPin(id) === sentPin) pins.delete(id);
      renderPinBadge();
      const pin = getCachedPin(id) || await requestPin(id, sentPin ? t('pin.incorrect') : '');
      if (pin == null || version !== sessionVersion) throw abort();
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

  function apiMutateWithPin(url, body, instanceId = activeId) {
    return mutateWithPin('POST', url, body, String(instanceId));
  }

  function requestPin(id, message = '') {
    const pending = [pinDialog, ...pinQueue].find((request) => request?.id === id);
    if (pending) return pending.promise;
    const request = { id, message };
    request.promise = new Promise((resolve) => { request.resolve = resolve; });
    pinQueue.push(request);
    openNextPin();
    return request.promise;
  }

  function openNextPin() {
    if (pinDialog || !pinQueue.length) return;
    pinDialog = pinQueue.shift();
    pinDialog.previousFocus = document.activeElement;
    text('pin-unlock-title', t('pin.title_named', { name: instances.get(pinDialog.id)?.name || pinDialog.id }));
    text('pin-unlock-error', pinDialog.message);
    $('pin-unlock-input').value = '';
    visible('pin-unlock-modal', true);
    $('pin-unlock-input').focus();
  }

  function finishPin(pin) {
    if (!pinDialog) return;
    const request = pinDialog;
    pinDialog = null;
    if (pin != null) pins.set(request.id, pin);
    $('pin-unlock-input').value = '';
    visible('pin-unlock-modal', false);
    renderPinBadge();
    request.resolve(pin);
    if (pinQueue.length) openNextPin();
    else request.previousFocus?.focus();
  }

  function cancelPins() {
    for (const request of pinQueue.splice(0)) request.resolve(null);
    finishPin(null);
  }

  function submitPin() {
    const pin = $('pin-unlock-input').value;
    if (pin.trim()) finishPin(pin);
    else text('pin-unlock-error', t('pin.required'));
  }

  function confirmDialog({ title = t('confirm.title'), message = '', confirmText = t('common.confirm'), danger = false } = {}) {
    finishConfirm(false);
    const previousFocus = document.activeElement;
    text('confirm-title', title);
    text('confirm-message', message);
    text('btn-ok-confirm', confirmText);
    $('btn-ok-confirm').classList.toggle('mc-btn-danger', danger);
    $('btn-ok-confirm').classList.toggle('mc-btn-primary', !danger);
    visible('confirm-modal', true);
    const promise = new Promise((resolve) => { pendingConfirm = { resolve, previousFocus }; });
    $(danger ? 'btn-cancel-confirm' : 'btn-ok-confirm').focus();
    return promise;
  }

  function finishConfirm(result) {
    if (!pendingConfirm) return;
    const { resolve, previousFocus } = pendingConfirm;
    pendingConfirm = null;
    visible('confirm-modal', false);
    previousFocus?.focus();
    resolve(result);
  }

  function setTheme(theme, announce = false) {
    document.documentElement.dataset.theme = theme;
    const label = theme === 'classic' ? t('theme.to_dark') : t('theme.to_classic');
    text('btn-theme-toggle', label);
    text('drawer-btn-theme', label);
    if (announce) {
      try {
        window.localStorage.setItem('gtnh_mc_theme', theme);
      } catch (_) {
        // The theme still works when browser storage is unavailable.
      }
      showToast('info', theme === 'classic' ? t('theme.toast_classic') : t('theme.toast_dark'));
    }
  }

  function announce(message) {
    if (!voiceEnabled || !window.speechSynthesis || !window.SpeechSynthesisUtterance) return;
    const speech = new window.SpeechSynthesisUtterance(message);
    speech.lang = getLang() === 'zh-CN' ? 'zh-CN' : 'en-US';
    window.speechSynthesis.speak(speech);
  }

  function notifyViews(method, ...args) {
    const target = views || window.GtnhViews;
    try {
      const result = target?.[method]?.(...args);
      if (result?.then) Promise.resolve(result).catch(reportError);
    } catch (error) {
      reportError(error);
    }
  }

  function registerViews(value) {
    views = value;
    if (authenticated) {
      notifyViews('onInstanceChanged', getActiveInstance());
      notifyViews('onTabChanged', activeTab);
    }
  }

  function updateTabBadges({ inv, quests, vendingOpen } = {}) {
    if (inv !== undefined) text('tab-badge-inv', inv ?? 0);
    if (quests !== undefined) {
      text('tab-badge-quests', quests ?? 0);
      text('tab-badge-quests-2d', quests ?? 0);
    }
    if (vendingOpen !== undefined) visible('tab-dot-vending', Boolean(vendingOpen));
  }

  function mergeInstance(id, record, previous) {
    const values = {
      ...(asObject(record.config) ? record.config : {}),
      ...record,
      ...(asObject(record.status) ? record.status : {})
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

  function statusOf(instance) {
    if (!instance) return ['offline', t('status.offline')];
    const { in_game: inGame, state } = instance;
    if (inGame === 'online' || inGame === true || state === 'online') return ['online', t('status.online')];
    if (['starting', 'connecting', 'reconnecting'].includes(state)) return ['starting', t('status.starting')];
    if (state === 'running') return inGame == null ? ['online', t('status.online')] : ['starting', t('status.running')];
    if (state === 'stopping') return ['starting', t('status.stopping')];
    return ['offline', t('status.offline')];
  }

  function serviceAddress(instance) {
    const host = instance?.server_host;
    const port = instance?.server_port;
    if (!host) return typeof instance?.server === 'string' ? instance.server : '—';
    if (!port) return host;
    return `${String(host).includes(':') && !String(host).startsWith('[') ? `[${host}]` : host}:${port}`;
  }

  function playerName(instance) {
    return instance?.player || instance?.login || '—';
  }

  function modeLabel(mode) {
    return mode === 'gtnh_interactive' ? t('mode.badge_gtnh') : t('mode.badge_afk');
  }

  function avatar(name) {
    let hash = 0;
    for (const character of String(name)) hash = (Math.imul(hash, 31) + character.codePointAt(0)) >>> 0;
    const hue = hash % 360;
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    const attributes = { viewBox: '0 0 8 8', width: '24', height: '24', class: 'mc-roster-avatar mc-pixel-art',
      'shape-rendering': 'crispEdges', 'aria-hidden': 'true' };
    for (const [key, value] of Object.entries(attributes)) svg.setAttribute(key, value);
    const shapes = [
      ['M0 0h8v8H0z', '#b98262'],
      ['M0 0h8v3H7v1H6V3H2v1H1V3H0z', `hsl(${hue} 40% 30%)`],
      ['M0 0h8v1H0zM2 1h2v1H2z', `hsl(${hue} 42% 42%)`],
      ['M1 4h2v1H1zM5 4h2v1H5z', '#f1e8da'],
      ['M2 4h1v1H2zM5 4h1v1H5z', '#4c416f'],
      ['M3 5h2v1H3zM2 6h1v2H2zM5 6h1v2H5zM3 7h2v1H3z', '#79503f']
    ];
    for (const [d, fill] of shapes) {
      const pixel = document.createElementNS(ns, 'path');
      pixel.setAttribute('d', d);
      pixel.setAttribute('fill', fill);
      svg.append(pixel);
    }
    return svg;
  }

  function rosterCard(instance) {
    const card = create('div', 'mc-roster-card mc-roster-item');
    const selected = instance.id === activeId;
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
    select.append(avatar(instance.name), lamp, info,
      create('span', `mc-badge mc-badge-${instance.mode === 'gtnh_interactive' ? 'gtnh' : 'afk'}`, modeLabel(instance.mode)));
    if (instance.has_pin) select.append(create('span', 'mc-badge mc-badge-pin', 'PIN'));
    select.addEventListener('click', () => {
      setDrawer(false);
      selectInstance(instance.id);
    });
    card.append(select);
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
    return card;
  }

  function renderRoster() {
    const snapshot = [...instances.values()];
    for (const id of ['instance-roster-list', 'drawer-bot-roster']) {
      $(id).replaceChildren(...snapshot.map(rosterCard));
    }
    const onlineCount = snapshot.filter((instance) => statusOf(instance)[0] === 'online').length;
    text('roster-online-summary', t('sidebar.online_count', { count: onlineCount }));
  }

  function renderPinBadge() {
    const instance = getActiveInstance();
    const locked = Boolean(instance?.has_pin);
    const unlocked = locked && pins.has(instance.id);
    visible('active-bot-lock-badge', locked);
    visible('cmd-pin-badge', locked);
    text('cmd-pin-badge', unlocked ? t('terminal.pin_unlocked') : t('terminal.pin_locked'));
    $('cmd-pin-badge').setAttribute('aria-label', unlocked ? t('terminal.pin_clear_aria') : t('terminal.pin_unlock_aria'));
  }

  function formatUptime(seconds) {
    if (seconds == null || !Number.isFinite(Number(seconds))) return '—';
    const total = Math.max(0, Math.floor(Number(seconds)));
    const time = [Math.floor(total / 3600) % 24, Math.floor(total / 60) % 60, total % 60]
      .map((unit) => String(unit).padStart(2, '0')).join(':');
    const days = Math.floor(total / 86400);
    return days ? t('uptime.days', { days, time }) : time;
  }

  function renderActive() {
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
    renderPinBadge();
    const busy = state !== 'offline';
    for (const id of ['btn-start', 'drawer-btn-start']) $(id).disabled = !instance || busy;
    for (const id of ['btn-stop', 'drawer-btn-stop']) $(id).disabled = !instance || !busy || instance.state === 'stopping';
    const pingBusy = Boolean(instance && pingStates.get(instance.id)?.busy);
    for (const id of ['btn-top-ping', 'btn-ping-instance', 'drawer-btn-ping']) {
      $(id).disabled = !instance || pingBusy;
    }
    renderInstancePing();
    for (const [suffix, value] of [['afk', 'afk'], ['gtnh', 'gtnh_interactive']]) {
      for (const prefix of ['btn', 'drawer-btn']) {
        const button = $(`${prefix}-mode-${suffix}`);
        const selected = instance?.mode === value;
        button.disabled = !instance;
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
      $(id).disabled = !instance;
    }
    renderAfkControls();
  }

  function renderUptime() {
    const value = formatUptime(getActiveInstance()?.uptime_seconds);
    text('uptime-value', value);
    if (activeId != null) $('drawer-active-summary').lastElementChild.textContent = value;
  }

  function tickUptime() {
    for (const instance of instances.values()) {
      if (instance.state === 'running' || instance.in_game === 'online' || instance.in_game === true) {
        instance.uptime_seconds = (Number(instance.uptime_seconds) || 0) + 1;
      }
    }
    renderUptime();
  }

  function forgetInstance(id) {
    instances.delete(id);
    pins.delete(id);
    afkStates.delete(id);
    telemetryStates.delete(id);
    pingStates.delete(id);
    authPrompts.delete(id);
    lastLogSeqByInstance.delete(id);
    logEntriesByInstance.delete(id);
  }

  async function loadInstances(preferredId) {
    const request = ++rosterRequest;
    const version = sessionVersion;
    const response = await apiFetch('/api/instances');
    if (request !== rosterRequest || version !== sessionVersion) return false;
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
    }
    for (const id of instances.keys()) {
      if (!next.has(id)) forgetInstance(id);
    }
    instances.clear();
    for (const [id, instance] of next) instances.set(id, instance);
    if (alerts?.ready) renderAlertChannels();
    if (alerts?.form) renderAlertInstances();
    const target = [preferredId, activeId, 'default'].find((id) => instances.has(id))
      ?? instances.keys().next().value ?? null;
    selectInstance(target);
    connectSocket();
    return true;
  }

  function selectInstance(id) {
    if (id != null && !instances.has(id)) return;
    const changed = id !== activeId;
    activeId = id;
    if (changed) {
      setPlayersPopover(false);
      setNearbyPopover(false);
      clearConsole();
      const cachedLogs = id != null ? logEntriesByInstance.get(id) : null;
      if (cachedLogs?.length && socket?.readyState !== WebSocket.OPEN) appendLogs(cachedLogs);
      $('cmd-input').value = '';
      historyIndex = commandHistory.length;
      historyDraft = '';
      $('afk-config-form').reset();
      afkReady = afkLoading = false;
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
    if (changed) {
      if (waypointsModal) {
        if (id == null) closeWaypoints();
        else loadWaypoints();
      }
      if (packetTap) {
        if (id == null) closePacketTap();
        else loadPacketTap();
      }
    }
    if (gtnhTabs.has(activeTab) && getActiveInstance()?.mode !== 'gtnh_interactive') activateTab('terminal');
    notifyViews('onInstanceChanged', getActiveInstance());
  }

  async function deleteInstance(instance) {
    setDrawer(false);
    const version = sessionVersion;
    const confirmed = await confirmDialog({
      title: t('inst.delete_title'),
      message: t('inst.delete_confirm', { name: instance.name }),
      confirmText: t('common.delete'),
      danger: true
    });
    if (!confirmed || version !== sessionVersion || !instances.has(instance.id)) return;
    await mutateWithPin('DELETE', instanceUrl(instance.id), {}, instance.id);
    if (version !== sessionVersion) return;
    if (instance.id === activeId) {
      await refreshDeletedInstance(instance.id);
    } else {
      await loadInstances();
      if (version === sessionVersion) showToast('success', t('inst.deleted', { name: instance.name }));
    }
  }

  function refreshDeletedInstance(id, fallback = 'default') {
    const removed = instances.get(id);
    const wasActive = id === activeId;
    forgetInstance(id);
    if (wasActive) {
      selectInstance(instances.has(fallback) ? fallback : null);
      const name = removed?.name || id;
      showToast('warning', activeId == null ? t('inst.deleted_switching', { name }) : t('inst.deleted_active', { name }));
    } else if (removed) {
      renderRoster();
    }
    return loadInstances(wasActive && activeId == null ? fallback : undefined);
  }

  async function changeLifecycle(action, instance = getActiveInstance()) {
    if (!instance) return;
    const version = sessionVersion;
    const result = await apiMutateWithPin(instanceUrl(instance.id, `/${action}`), {}, instance.id);
    if (version !== sessionVersion) return;
    const autoOpenAuth = action === 'start' && instance.id === activeId;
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
    if (autoOpenAuth && version === sessionVersion) maybeOpenMsAuthModal(instance.id);
    if (version === sessionVersion) showToast('success', t('inst.lifecycle_sent', { action: actionLabel, name: instance.name }));
  }

  function receiveStatus(id, update, autoOpenAuth = false) {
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
    const priorState = statusOf(before)[0];
    const state = statusOf(after)[0];
    if (state === 'offline' && priorState !== 'offline') {
      telemetryStates.delete(id);
    }
    const rosterFields = ['name', 'player', 'login', 'server_host', 'server_port', 'account_type', 'auth_server_url', 'mode', 'has_pin'];
    if (priorState !== state || rosterFields.some((key) => before[key] !== after[key])) renderRoster();
    if (id !== activeId) return;
    renderActive();
    renderTelemetry();
    if (after.mode !== 'gtnh_interactive' && gtnhTabs.has(activeTab)) activateTab('terminal');
    if (priorState !== state && state !== 'starting') {
      announce(state === 'online' ? t('voice.online', { name: after.name }) : t('voice.offline', { name: after.name }));
    }
    notifyViews('onInstanceChanged', after);
  }

  async function switchMode(mode) {
    if (mode !== 'afk' && mode !== 'gtnh_interactive') throw new Error(t('inst.unknown_mode'));
    const instance = getActiveInstance();
    if (!instance || instance.mode === mode) return null;
    const version = sessionVersion;
    const id = instance.id;
    const result = await apiMutateWithPin(instanceUrl(id, '/mode'), { mode }, id);
    if (version !== sessionVersion || !instances.has(id)) throw abort();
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

  function activateTab(tab) {
    const changed = activeTab !== tab;
    activeTab = tab;
    for (const name of tabs) {
      const selected = name === tab;
      const button = $(`tab-${name}`);
      visible(`view-${name}`, selected);
      button.classList.toggle('is-active', selected);
      button.setAttribute('aria-selected', String(selected));
      button.tabIndex = selected ? 0 : -1;
    }
    if (tab === 'terminal') scrollConsole();
    if (changed) notifyViews('onTabChanged', tab);
  }

  async function setTab(tab) {
    if (!tabs.includes(tab)) return false;
    const id = activeId;
    if (gtnhTabs.has(tab)) {
      if (id == null) {
        showToast('info', t('inst.select_first'));
        return false;
      }
      if (getActiveInstance().mode === 'afk') {
        const confirmed = await confirmDialog({
          title: t('inst.switch_gtnh_title'),
          message: t('inst.switch_gtnh_msg'),
          confirmText: t('inst.switch_gtnh_confirm')
        });
        if (!confirmed || activeId !== id) return false;
        await switchMode('gtnh_interactive');
        if (activeId !== id || getActiveInstance()?.mode !== 'gtnh_interactive') return false;
      }
    }
    activateTab(tab);
    if (tab === 'afk' && id != null && !afkLoading) await loadAfkConfig(id);
    return true;
  }

  function scrollConsole() {
    const box = $('console-box');
    if (autoScroll) box.scrollTop = box.scrollHeight;
  }

  function clearConsole() {
    $('console-box').replaceChildren();
    text('console-line-count', '0');
  }

  function clearActiveConsole() {
    if (activeId != null) logEntriesByInstance.delete(activeId);
    clearConsole();
  }

  function recordInstanceLogs(id, entries) {
    let prevSeq = lastLogSeqByInstance.get(id) || 0;
    const accepted = [];
    let cache = logEntriesByInstance.get(id);
    if (!cache) {
      cache = [];
      logEntriesByInstance.set(id, cache);
    }
    for (const entry of entries) {
      if (entry == null) continue;
      const seq = asObject(entry) ? Number(entry.seq) : NaN;
      if (Number.isInteger(seq) && seq > 0) {
        if (seq <= prevSeq) continue;
        prevSeq = seq;
      }
      accepted.push(entry);
      cache.push(entry);
    }
    if (prevSeq > 0) lastLogSeqByInstance.set(id, prevSeq);
    if (cache.length > 400) cache.splice(0, cache.length - 400);
    return accepted;
  }

  function appendLogs(entries) {
    const box = $('console-box');
    const fragment = document.createDocumentFragment();
    for (const entry of entries.slice(-400)) {
      if (entry == null) continue;
      const plain = asObject(entry) ? entry.text ?? entry.message ?? '' : entry;
      const line = create('div', 'mc-log-line');
      if (entry.time != null) line.append(create('span', 'mc-log-time', entry.time));
      line.append(renderMcFormattedLine(entry.raw || entry.text, plain, { linkify: true }));
      fragment.append(line);
    }
    box.append(fragment);
    while (box.childElementCount > 400) box.firstElementChild.remove();
    text('console-line-count', box.childElementCount);
    scrollConsole();
  }

  async function sendCommand(value, fromInput = false) {
    const instance = getActiveInstance();
    const command = value.trim();
    if (!instance || !command) return;
    const version = sessionVersion;
    const result = await apiMutateWithPin(instanceUrl(instance.id, '/command'), { command }, instance.id);
    if (version !== sessionVersion) return;
    if (result?.success === false) {
      showToast('warning', result.error ?? result.message ?? t('terminal.send_failed'));
      return;
    }
    if (commandHistory.at(-1) !== command) commandHistory.push(command);
    if (commandHistory.length > 50) commandHistory.shift();
    historyIndex = commandHistory.length;
    historyDraft = '';
    const input = $('cmd-input');
    if (fromInput && instance.id === activeId && input.value === value) input.value = '';
  }

  function commandKey(event) {
    if (event.isComposing) return;
    const input = event.currentTarget;
    if (event.key === 'Enter') {
      event.preventDefault();
      if (!event.repeat) sendCommand(input.value, true).catch(reportError);
    } else if (commandHistory.length && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      event.preventDefault();
      if (event.key === 'ArrowUp') {
        if (historyIndex === commandHistory.length) historyDraft = input.value;
        historyIndex = Math.max(0, historyIndex - 1);
      } else {
        historyIndex = Math.min(commandHistory.length, historyIndex + 1);
      }
      input.value = commandHistory[historyIndex] ?? historyDraft;
      input.setSelectionRange(input.value.length, input.value.length);
    }
  }

  const afkFields = {
    auto_relog: [
      ['afk-relog-enabled', 'enabled'],
      ['afk-relog-ignore-kick', 'ignore_kick'],
      ['afk-relog-delay', 'delay', 'delay_seconds', 'relog_delay'],
      ['afk-relog-retries', 'retries', 'max_retries', 'max_attempts']
    ],
    anti_afk: [
      ['afk-anti-enabled', 'enabled'],
      ['afk-anti-delay', 'delay', 'interval', 'delay_seconds', 'interval_seconds'],
      ['afk-anti-cmd', 'command', 'cmd']
    ],
    block_keeper: [
      ['afk-keeper-enabled', 'enabled'],
      ['afk-keeper-interval', 'interval_seconds', 'interval', 'delay'],
      ['afk-keeper-x', 'x'],
      ['afk-keeper-y', 'y'],
      ['afk-keeper-z', 'z'],
      ['afk-keeper-dir', 'direction', 'dir', 'face'],
      ['afk-keeper-autoclose', 'auto_close_delay', 'auto_close', 'autoclose', 'auto_close_seconds'],
      ['afk-keeper-timeout', 'interaction_timeout', 'timeout', 'gui_timeout', 'timeout_seconds']
    ],
    low_health_guard: [
      ['afk-guard-enabled', 'enabled'],
      ['afk-guard-threshold', 'threshold_hp'],
      ['afk-guard-action', 'action'],
      ['afk-guard-autorespawn', 'auto_respawn'],
      ['afk-guard-low-tps', 'low_tps_threshold']
    ]
  };

  function mergeAfk(id, payload, guiAtRequest = afkStates.get(id)?.device_gui ?? null) {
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

  function populateAfk(config) {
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

  function numberFrom(id) {
    const field = $(id);
    const value = field.type === 'number' ? field.valueAsNumber : Number(field.value);
    return field.value !== '' && Number.isFinite(value) ? value : undefined;
  }

  function readAfk(id) {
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

  function displayTimestamp(value) {
    if (!value) return '—';
    const number = Number(value);
    const date = new Date(Number.isFinite(number) ? (number < 1e12 ? number * 1000 : number) : value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
  }

  function renderGui(value) {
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

  function renderAfkStatus() {
    const config = afkStates.get(activeId) || {};
    const anti = config.anti_afk;
    const keeper = config.block_keeper;
    const count = config.afk_sent_count ?? config.sent_count ?? config.anti_afk_sent_count ?? anti?.sent_count ?? 0;
    const enabled = (value) => value == null ? '—' : value ? t('bool.enabled') : t('bool.disabled');
    text('afk-sent-count', count);
    text('tab-badge-afk', count);
    text('afk-last-sent', displayTimestamp(
      config.last_afk_time ?? config.last_sent ?? config.last_sent_at ?? anti?.last_sent ?? anti?.last_sent_at
    ));
    text('sidebar-relog-status', enabled(config.auto_relog?.enabled ?? config.watchdog_enabled));
    text('sidebar-afk-status', enabled(anti?.enabled ?? config.anti_afk_enabled));
    text('sidebar-keeper-status', enabled(keeper?.enabled ?? config.block_keeper_enabled));
    renderGui(config.last_gui_status ?? config.device_gui ?? config.gui ?? config.gui_status ?? keeper?.gui ?? keeper?.gui_status);
  }

  function renderAfkControls() {
    $('btn-save-afk').disabled = !afkReady || afkLoading;
    $('btn-reload-afk').disabled = activeId == null || afkLoading;
    $('btn-block-interact-now').disabled = !afkReady || afkLoading;
  }

  async function loadAfkConfig(id) {
    if (id !== activeId) return;
    const request = ++afkRequest;
    const version = sessionVersion;
    const guiAtRequest = afkStates.get(id)?.device_gui ?? null;
    const current = () => version === sessionVersion && request === afkRequest && id === activeId;
    afkLoading = true;
    renderAfkControls();
    try {
      const response = await apiFetch(instanceUrl(id, '/afk'));
      if (!current()) return;
      populateAfk(mergeAfk(id, response, guiAtRequest));
      afkReady = true;
      renderAfkStatus();
    } finally {
      if (current()) {
        afkLoading = false;
        renderAfkControls();
      }
    }
  }

  async function saveAfk() {
    const id = activeId;
    if (id == null || !afkReady || afkLoading) return;
    const version = sessionVersion;
    const request = afkRequest;
    const guiAtRequest = afkStates.get(id)?.device_gui ?? null;
    const config = readAfk(id);
    const result = await apiMutateWithPin(instanceUrl(id, '/afk'), config, id);
    if (version !== sessionVersion || !instances.has(id)) return;
    const saved = mergeAfk(id, result, guiAtRequest);
    if (id === activeId && request === afkRequest) {
      populateAfk(saved);
      renderAfkStatus();
    }
    showToast('success', t('afk.saved'));
  }

  async function interactWithBlock() {
    const id = activeId;
    if (id == null || !afkReady || afkLoading) return;
    const version = sessionVersion;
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
    if (version === sessionVersion && instances.has(id) && afkStates.get(id)?.device_gui === guiAtRequest) {
      receiveDeviceGui(id, result, false);
    }
  }

  function receiveDeviceGui(id, data, toast = true) {
    mergeAfk(id, { device_gui: data, last_gui_status: data });
    if (id === activeId) {
      const { kind, message } = renderGui(data);
      if (toast) showToast(kind, message, t('afk.block_toast_title'));
    }
  }

  function sendSwitch(ws) {
    if (activeId == null) return;
    const cached = logEntriesByInstance.get(activeId);
    const sinceSeq = cached?.length ? (lastLogSeqByInstance.get(activeId) || 0) : 0;
    clearConsole();
    if (cached?.length) appendLogs(cached);
    const payload = { action: 'switch_instance', target_instance: activeId, instance: activeId };
    if (sinceSeq > 0) payload.since_seq = sinceSeq;
    ws.send(JSON.stringify(payload));
  }

  function scheduleReconnect(openedAt) {
    if (!authenticated || reconnectTimer != null) return;
    if (openedAt && Date.now() - openedAt >= 10000) reconnectDelay = 1000;
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null;
      connectSocket();
    }, reconnectDelay);
    reconnectDelay = Math.min(8000, reconnectDelay * 2);
  }

  function connectSocket() {
    if (!authenticated || activeId == null || socket || reconnectTimer != null || passwordChange) return;
    const initialId = activeId;
    const cached = logEntriesByInstance.get(initialId);
    const sinceSeq = cached?.length ? (lastLogSeqByInstance.get(initialId) || 0) : 0;
    const url = new URL('/ws', window.location.href);
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    url.searchParams.set('instance', initialId);
    if (sinceSeq > 0) url.searchParams.set('since_seq', String(sinceSeq));
    const ws = new WebSocket(url);
    socket = ws;
    let openedAt = 0;
    ws.addEventListener('open', () => {
      if (socket !== ws) return;
      openedAt = Date.now();
      if (activeId !== initialId) sendSwitch(ws);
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

  function closeSocket() {
    if (reconnectTimer != null) window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
    reconnectDelay = 1000;
    const ws = socket;
    socket = null;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) ws.close();
  }

  function handleWsMessage(message) {
    if (!asObject(message)) return;
    const { type: eventType, event, data, payload, instance_id: instanceId, instance, ...fields } = message;
    const type = eventType ?? event;
    const contents = data ?? payload ?? fields;
    if (type === 'instance_created') {
      loadInstances().catch(reportError);
      return;
    }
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
          logEntriesByInstance.delete(id);
          lastLogSeqByInstance.set(id, 0);
          if (id === activeId) clearConsole();
        } else if (Number.isInteger(latestSeq) && latestSeq >= 0 && latestSeq < prevSeq) {
          logEntriesByInstance.delete(id);
          lastLogSeqByInstance.set(id, 0);
          if (id === activeId) {
            clearConsole();
            if (socket?.readyState === WebSocket.OPEN) sendSwitch(socket);
          }
        }
        break;
      }
      case 'log':
        {
          const entries = contents?.entries ?? contents?.logs ?? contents?.entry ?? contents?.log ?? contents;
          const accepted = recordInstanceLogs(id, Array.isArray(entries) ? entries : [entries]);
          if (id === activeId && accepted.length) appendLogs(accepted);
        }
        break;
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
      case 'inventory':
      case 'container':
      case 'quests':
      case 'vending':
        notifyViews('handleWsEvent', type, id, contents);
        break;
      default:
        break;
    }
  }

  const defaultVerificationUrl = 'https://www.microsoft.com/link';

  function verificationUrl(value) {
    try {
      const url = new URL(value);
      const trusted = ['microsoft.com', 'microsoftonline.com', 'live.com', 'aka.ms']
        .some((host) => url.hostname === host || url.hostname.endsWith(`.${host}`));
      if (url.protocol === 'https:' && trusted && !url.username && !url.password) return url.href;
    } catch (_) {
      // Use the Microsoft device login page if the URL is missing or invalid.
    }
    return defaultVerificationUrl;
  }

  function verificationLink(url, code) {
    const base = verificationUrl(url);
    if (!code) return base;
    try {
      const parsed = new URL(base);
      if ((parsed.hostname === 'www.microsoft.com' || parsed.hostname === 'microsoft.com')
          && /^\/link\/?$/i.test(parsed.pathname) && !parsed.searchParams.has('otc')) {
        parsed.searchParams.set('otc', code);
        return parsed.href;
      }
    } catch (_) {
      // Fall back to base verification URL.
    }
    return base;
  }

  function maybeOpenMsAuthModal(id) {
    const prompt = authPrompts.get(id);
    if (!prompt || prompt.kind !== 'device_code' || prompt.opened || prompt.dismissed) return false;
    if (id !== activeId || isVisible('auth-modal') || isVisible('password-modal')) return false;
    prompt.opened = true;
    renderAuthPrompt();
    visible('ms-auth-modal', true);
    $('ms-auth-link')?.focus?.();
    return true;
  }

  function receiveAuthPrompt(id, data, autoOpen = true) {
    const prompt = data?.prompt ?? data?.auth_prompt ?? data;
    const previous = authPrompts.get(id);
    if (!prompt || prompt?.active === false || prompt?.visible === false || prompt?.completed === true
        || ['complete', 'completed', 'success', 'expired', 'cancelled', 'closed'].includes(prompt?.status)) {
      authPrompts.delete(id);
    } else if (prompt.type === 'auth_error') {
      const message = String(prompt.message ?? t('auth.err_generic'));
      const fullMessage = t('auth.err_prefix', { message });
      authPrompts.set(id, {
        kind: 'error',
        code: '',
        url: defaultVerificationUrl,
        href: defaultVerificationUrl,
        message: fullMessage,
        dismissed: previous?.kind === 'error' && previous.message === fullMessage && previous.dismissed,
        opened: false
      });
    } else {
      const code = prompt?.user_code ?? prompt?.code ?? prompt?.device_code;
      if (!code) {
        authPrompts.delete(id);
      } else {
        const codeStr = String(code);
        const url = verificationUrl(prompt.verification_uri ?? prompt.verification_url ?? prompt.url);
        const isNewCode = previous?.kind !== 'device_code' || previous?.code !== codeStr;
        authPrompts.set(id, {
          kind: 'device_code',
          code: codeStr,
          url,
          href: verificationLink(url, codeStr),
          message: prompt.message ?? t('ms.banner_prompt', { url, code: codeStr }),
          dismissed: !isNewCode && previous.dismissed,
          opened: !isNewCode && Boolean(previous?.opened)
        });
        if (autoOpen && maybeOpenMsAuthModal(id)) return;
      }
    }
    if (id === activeId) renderAuthPrompt();
  }

  function renderAuthPrompt() {
    const prompt = authPrompts.get(activeId);
    const banner = $('auth-action-banner');
    const isDeviceCode = prompt?.kind === 'device_code';
    const isError = prompt?.kind === 'error';
    visible('auth-action-banner', Boolean(prompt && !prompt.dismissed));
    banner.classList.toggle('is-error', isError);
    visible('btn-open-ms-auth', isDeviceCode);
    text('auth-banner-text', prompt?.message ?? '');
    text('ms-auth-code', isDeviceCode ? prompt.code : '—');
    text('ms-auth-status', isDeviceCode ? prompt.message : '');
    $('ms-auth-link').href = isDeviceCode ? (prompt.href ?? prompt.url ?? defaultVerificationUrl) : defaultVerificationUrl;
    if (!isDeviceCode) visible('ms-auth-modal', false);
  }

  async function copyDeviceCode() {
    const prompt = authPrompts.get(activeId);
    if (!prompt) return;
    try {
      await navigator.clipboard.writeText(prompt.code);
      if (authPrompts.get(activeId) === prompt) text('ms-auth-status', t('ms.copied'));
    } catch (_) {
      if (authPrompts.get(activeId) !== prompt) return;
      const range = document.createRange();
      range.selectNodeContents($('ms-auth-code'));
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      text('ms-auth-status', t('ms.copy_manual'));
    }
  }

  async function login() {
    const password = $('password-input');
    const submit = $('btn-login');
    if (submit.disabled) return;
    submit.disabled = $('btn-close-auth').disabled = true;
    text('auth-error', '');
    try {
      const result = await apiFetch('/api/auth', {
        method: 'POST', body: { password: password.value }, loginOnUnauthorized: false,
      });
      closeAuth();
      renewSession(result);
      await loadInstances();
    } catch (error) {
      if (isVisible('auth-modal')) {
        text('auth-error', errorMessage(error));
        password.focus();
      } else {
        reportError(error);
      }
    } finally {
      password.value = '';
      submit.disabled = $('btn-close-auth').disabled = false;
    }
  }

  async function changePassword() {
    const submit = $('btn-save-password');
    if (!authenticated || submit.disabled) return;
    const current = $('current-password');
    const next = $('new-password');
    const confirm = $('confirm-new-password');
    const newPassword = next.value;
    const length = Array.from(newPassword).length;
    if (length < 8 || length > 128) {
      text('password-error', t('pw.err_length'));
      next.focus();
      return;
    }
    if (newPassword !== confirm.value) {
      text('password-error', t('pw.err_mismatch'));
      confirm.focus();
      return;
    }
    const version = sessionVersion;
    const attempt = { sessionRejected: false };
    passwordChange = attempt;
    submit.disabled = $('btn-close-password').disabled = true;
    text('password-error', '');
    try {
      const result = await apiFetch('/api/auth/password', {
        method: 'POST', body: { current_password: current.value, new_password: newPassword },
        loginOnUnauthorized: false,
      });
      if (version !== sessionVersion) return;
      passwordChange = null;
      renewSession(result);
      closePassword();
      showToast('success', t('pw.saved'));
    } catch (error) {
      passwordChange = null;
      if (version !== sessionVersion) return;
      // A 401 here can also mean the current password was mistyped.
      if (error?.status === 401 || attempt.sessionRejected) await checkSession().catch(reportError);
      if (version !== sessionVersion || !authenticated) return;
      connectSocket();
      text('password-error', errorMessage(error));
      current.value = '';
      current.focus();
    } finally {
      passwordChange = null;
      submit.disabled = $('btn-close-password').disabled = false;
    }
  }

  async function logout() {
    const version = sessionVersion;
    await apiFetch('/api/auth/logout', { method: 'POST' });
    if (version === sessionVersion) requireLogin();
  }

  function setDrawer(open) {
    const wasOpen = isVisible('mobile-drawer');
    visible('mobile-drawer', open);
    visible('drawer-backdrop', open);
    $('btn-mobile-drawer').setAttribute('aria-expanded', String(open));
    if (open) $('btn-close-drawer').focus();
    else if (wasOpen) $('btn-mobile-drawer').focus();
  }

  function accountCopy(accountType) {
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

  function updateAddFields() {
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

  function setAddInstance(open) {
    if (open) {
      setDrawer(false);
      addInstanceFocus = document.activeElement;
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
      if (authenticated) addInstanceFocus?.focus();
      addInstanceFocus = null;
    }
  }

  function cancelAddInstance() {
    if (!$('btn-submit-add-instance').disabled) setAddInstance(false);
  }

  async function addInstance() {
    const version = sessionVersion;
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
      mode: fields.get('mode')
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
      if (version !== sessionVersion) return;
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
        if (version === sessionVersion) showToast('success', t('inst.created', { name }));
      } catch (error) {
        reportError(error);
      }
    } catch (error) {
      if (error?.status !== 401) text('add-instance-error', errorMessage(error));
    } finally {
      for (const button of actions) button.disabled = false;
    }
  }

  function updateEditFields() {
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

  function openEditInstance(instance) {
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
    text('edit-instance-error', '');
    visible('edit-instance-modal', true);
    $('edit-inst-name').focus();
  }

  function closeEditInstance() {
    editingInstanceId = null;
    visible('edit-instance-modal', false);
    $('edit-instance-form').reset();
    $('edit-inst-ping-result').replaceChildren();
    visible('edit-inst-ping-result', false);
    text('edit-instance-error', '');
    if (authenticated) editInstanceFocus?.focus();
    editInstanceFocus = null;
  }

  function cancelEditInstance() {
    if (!$('btn-submit-edit-instance').disabled) closeEditInstance();
  }

  async function saveEditInstance() {
    const id = editingInstanceId;
    const original = instances.get(id);
    if (!id || !original) {
      closeEditInstance();
      return;
    }
    const version = sessionVersion;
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
      if (version !== sessionVersion) return;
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

  const tooltipTags = new Set(['b', 'br', 'code', 'div', 'em', 'i', 'p', 'small', 'span', 'strong', 'u']);
  const tooltipDiscard = new Set(['embed', 'iframe', 'math', 'object', 'script', 'style', 'svg', 'template']);
  const tooltipClasses = (classes) => String(classes ?? '').split(/\s+/)
    .filter((name) => /^(?:mc-|gtnh-|tooltip-|rarity-)[a-z\d_-]+$/i.test(name)).join(' ');
  let tooltipAnchor = null;

  function appendTooltipHtml(target, markup) {
    // Parse in a document without a browsing context, and only copy text, safe tags and style classes.
    const inert = document.implementation.createHTMLDocument('');
    const range = inert.createRange();
    range.selectNodeContents(inert.body);
    const parsed = range.createContextualFragment(String(markup));
    const copy = (parent, children) => {
      for (const child of children) {
        if (child.nodeType === 3) {
          parent.append(document.createTextNode(child.nodeValue));
        } else if (child.nodeType === 1 && !tooltipDiscard.has(child.localName)) {
          const tag = child.localName;
          const node = tooltipTags.has(tag) ? create(tag, tooltipClasses(child.getAttribute('class'))) : parent;
          copy(node, child.childNodes);
          if (node !== parent) parent.append(node);
        }
      }
    };
    copy(target, parsed.childNodes);
  }

  function showTooltip(anchor, spec) {
    const tooltip = $('mc-tooltip');
    tooltip.replaceChildren();
    if (typeof spec === 'string') {
      appendTooltipHtml(tooltip, spec);
    } else if (asObject(spec)) {
      if (spec.html != null) appendTooltipHtml(tooltip, spec.html);
      else {
        const title = spec.title ?? spec.name;
        if (title != null || spec.titleHtml != null) {
          const label = create('strong', 'mc-tooltip-title');
          if (spec.titleHtml != null) appendTooltipHtml(label, spec.titleHtml);
          else label.append(renderMcFormattedLine(title));
          tooltip.append(label);
        }
        const body = spec.lines ?? spec.body ?? spec.text ?? [];
        for (const entry of Array.isArray(body) ? body : [body]) {
          const line = create('div', `mc-tooltip-line ${tooltipClasses(entry?.className)}`.trim());
          if (entry?.html != null) appendTooltipHtml(line, entry.html);
          else line.append(renderMcFormattedLine(entry?.text ?? entry));
          tooltip.append(line);
        }
      }
      for (const [className, value] of [['mc-tooltip-mod', spec.mod], ['mc-tooltip-id', spec.id]]) {
        if (value == null || value === '') continue;
        const metadata = create('div', className);
        metadata.append(renderMcFormattedLine(value));
        tooltip.append(metadata);
      }
    }
    if (!tooltip.hasChildNodes()) {
      hideTooltip();
      return;
    }
    tooltipAnchor = anchor;
    visible('mc-tooltip', true);
    moveTooltip(anchor);
  }

  function moveTooltip(anchor = tooltipAnchor) {
    if (!isVisible('mc-tooltip')) return;
    const tooltip = $('mc-tooltip');
    const element = anchor?.getBoundingClientRect ? anchor : anchor?.currentTarget;
    const rect = element?.getBoundingClientRect?.();
    const x = Number.isFinite(anchor?.clientX) ? anchor.clientX : rect?.left ?? 0;
    const y = Number.isFinite(anchor?.clientY) ? anchor.clientY : rect?.bottom ?? 0;
    const gap = 12;
    const edge = 8;
    tooltipAnchor = rect && !Number.isFinite(anchor?.clientX) ? element : { clientX: x, clientY: y };
    tooltip.style.position = 'fixed';
    tooltip.style.pointerEvents = 'none';
    tooltip.style.maxWidth = `min(26rem, calc(100vw - ${2 * edge}px))`;
    tooltip.style.maxHeight = `calc(100vh - ${2 * edge}px)`;
    tooltip.style.overflow = 'auto';
    tooltip.style.overflowWrap = 'anywhere';
    const bounds = tooltip.getBoundingClientRect();
    const left = x + gap + bounds.width > window.innerWidth - edge ? x - gap - bounds.width : x + gap;
    const top = y + gap + bounds.height > window.innerHeight - edge ? y - gap - bounds.height : y + gap;
    tooltip.style.left = `${Math.max(edge, Math.min(left, window.innerWidth - bounds.width - edge))}px`;
    tooltip.style.top = `${Math.max(edge, Math.min(top, window.innerHeight - bounds.height - edge))}px`;
  }

  function hideTooltip() {
    visible('mc-tooltip', false);
    tooltipAnchor = null;
  }

  function refreshLocalizedUi() {
    setTheme(document.documentElement.dataset.theme === 'classic' ? 'classic' : 'dark', false);
    text('btn-toggle-voice', voiceEnabled ? t('voice.on') : t('voice.off'));
    text('btn-autoscroll', autoScroll ? t('terminal.autoscroll_on') : t('terminal.autoscroll_off'));
    renderRoster();
    renderActive();
    renderAfkStatus();
    renderTelemetry();
    renderAuthPrompt();
    if (isVisible('add-instance-modal')) updateAddFields();
    if (isVisible('edit-instance-modal')) {
      const target = instances.get(editingInstanceId);
      if (target) text('edit-instance-title', t('inst.edit_title_named', { name: target.name }));
      updateEditFields();
    }
    if (isVisible('alerts-modal')) {
      applyDom($('alerts-modal'));
      renderAlertsNetwork();
      renderAlertChannels();
      renderAlertHistory();
      renderAlertsStatus();
      updateAlertFormFields();
    }
    if (isVisible('ops-modal')) {
      applyDom($('ops-modal'));
      renderOpsStatus();
      renderOpsAuditInstanceOptions();
      renderAuditLog();
    }
    if (isVisible('waypoints-modal')) {
      applyDom($('waypoints-modal'));
      renderWaypoints();
    }
    if (isVisible('packet-tap-modal')) {
      applyDom($('packet-tap-modal'));
      renderPacketTap();
    }
    notifyViews('onLangChanged', getLang());
  }

  function receiveTelemetry(id, data, partial = false) {
    if (!asObject(data)) return;
    const prev = telemetryStates.get(id) || {};
    const nextNearbyCount = Number(data.nearby_player_count);
    const keepNearby = partial
      ? (nextNearbyCount === 0 ? [] : (data.nearby_players ?? prev.nearby_players))
      : data.nearby_players;
    const merged = partial
      ? { ...prev, ...data, online_players: data.online_players ?? prev.online_players, nearby_players: keepNearby }
      : { ...prev, ...data };
    telemetryStates.set(id, merged);
    if (id === activeId) renderTelemetry();
    if (id === activeId && waypointsModal && data.known_seed != null && waypointsModal.knownSeed !== data.known_seed) {
      waypointsModal.knownSeed = data.known_seed;
      renderWaypoints();
    }
  }

  async function loadTelemetry(id) {
    if (id == null || !authenticated) return;
    const version = sessionVersion;
    const data = await apiFetch(instanceUrl(id, '/telemetry'));
    if (version !== sessionVersion || !instances.has(id)) return;
    receiveTelemetry(id, data, false);
  }

  function renderTelemetry() {
    const instance = getActiveInstance();
    const data = telemetryStates.get(activeId) || {};
    const hasHealth = typeof data.health === 'number' && Number.isFinite(data.health);
    const maxHp = typeof data.max_health === 'number' && data.max_health > 0 ? data.max_health : 20;
    const hpPct = hasHealth ? Math.max(0, Math.min(100, (100 * data.health) / maxHp)) : 0;
    const hpFill = $('telemetry-hp-fill');
    hpFill.style.width = `${hpPct}%`;
    hpFill.classList.toggle('is-low', hasHealth && data.health <= 6);
    text('telemetry-hp-val', data.is_dead ? t('telemetry.dead')
      : hasHealth ? `${data.health.toFixed(1)}/${Math.round(maxHp)}` : '—');

    const hasFood = typeof data.food === 'number' && Number.isFinite(data.food);
    const foodPct = hasFood ? Math.max(0, Math.min(100, (100 * data.food) / 20)) : 0;
    $('telemetry-food-fill').style.width = `${foodPct}%`;
    text('telemetry-food-val', hasFood ? `${Math.round(data.food)}/20` : '—');

    const xpBadge = $('telemetry-xp-badge');
    const hasXp = typeof data.xp_level === 'number' && Number.isFinite(data.xp_level);
    xpBadge.textContent = hasXp ? t('telemetry.xp_val', { level: data.xp_level }) : 'Lv —';
    xpBadge.className = `mc-badge is-${hasXp ? 'emerald' : 'muted'}`;

    const tpsBadge = $('telemetry-tps-badge');
    const hasTps = typeof data.estimated_tps === 'number' && Number.isFinite(data.estimated_tps);
    if (hasTps) {
      const tone = data.estimated_tps >= 18 ? 'emerald' : data.estimated_tps >= 14 ? 'gold' : 'redstone';
      tpsBadge.textContent = t('telemetry.tps_val', { tps: data.estimated_tps.toFixed(1) });
      tpsBadge.className = `mc-badge is-${tone}`;
    } else {
      tpsBadge.textContent = t('telemetry.tps_unknown');
      tpsBadge.className = 'mc-badge is-muted';
    }

    const playersObj = asObject(data.online_players) ? data.online_players : {};
    const entries = Object.entries(playersObj).sort((a, b) => a[0].localeCompare(b[0]));
    const count = Number.isFinite(Number(data.online_count)) ? Number(data.online_count) : entries.length;
    text('telemetry-players-count', String(count));
    const selfPing = $('telemetry-self-ping');
    const hasSelfPing = typeof data.self_ping === 'number' && Number.isFinite(data.self_ping);
    visible('telemetry-self-ping', hasSelfPing);
    if (hasSelfPing) selfPing.textContent = t('telemetry.self_ping', { ping: Math.round(data.self_ping) });

    const rows = entries.map(([name, ping]) => {
      const row = create('li', 'mc-player-row');
      row.append(
        create('span', 'mc-player-name', name),
        create('span', `mc-badge is-${ping <= 100 ? 'emerald' : ping <= 250 ? 'gold' : 'redstone'}`,
          t('telemetry.ping_ms', { ping: Math.round(Number(ping) || 0) })),
      );
      return row;
    });
    $('telemetry-players-list').replaceChildren(...rows);
    visible('telemetry-players-empty', !rows.length);

    const nearbyList = Array.isArray(data.nearby_players) ? data.nearby_players : [];
    const nearbyCount = Number.isFinite(Number(data.nearby_player_count))
      ? Math.max(0, Number(data.nearby_player_count))
      : nearbyList.length;
    text('telemetry-nearby-count', String(nearbyCount));
    const isOnline = statusOf(instance)[0] === 'online';
    const nearbyBtn = $('btn-telemetry-nearby');
    nearbyBtn.classList.toggle('mc-btn-gold', nearbyCount > 0);
    nearbyBtn.classList.toggle('is-nearby-online', isOnline && nearbyCount === 0);

    const nearbyRows = nearbyList.map((player) => {
      const row = create('li', 'mc-player-row mc-nearby-row');
      const dist = typeof player?.distance === 'number' && Number.isFinite(player.distance) ? player.distance : null;
      const tone = dist == null ? 'muted' : dist <= 16 ? 'redstone' : dist <= 48 ? 'gold' : 'emerald';
      const distLabel = dist == null
        ? t('telemetry.nearby_dist_unknown')
        : t('telemetry.nearby_dist', { dist: dist.toFixed(1) });
      const px = Number.isFinite(Number(player?.x)) ? Math.floor(Number(player.x)) : '—';
      const py = Number.isFinite(Number(player?.y)) ? Math.floor(Number(player.y)) : '—';
      const pz = Number.isFinite(Number(player?.z)) ? Math.floor(Number(player.z)) : '—';
      const meta = create('div', 'mc-nearby-meta');
      meta.append(
        create('strong', 'mc-player-name', String(player?.name || player?.uuid || '?')),
        create('code', 'mc-nearby-coords', `(${px}, ${py}, ${pz})`),
      );
      row.append(meta, create('span', `mc-badge is-${tone}`, distLabel));
      return row;
    });
    $('telemetry-nearby-list').replaceChildren(...nearbyRows);
    visible('telemetry-nearby-empty', !nearbyRows.length);

    const dead = Boolean(instance && data.is_dead === true);
    visible('btn-telemetry-respawn', dead);
    $('btn-telemetry-respawn').disabled = respawnBusy || !dead;
  }

  function setPlayersPopover(open) {
    playersPopoverOpen = Boolean(open);
    if (playersPopoverOpen && nearbyPopoverOpen) setNearbyPopover(false);
    visible('telemetry-players-popover', playersPopoverOpen);
    $('btn-telemetry-players').setAttribute('aria-expanded', String(playersPopoverOpen));
    if (playersPopoverOpen && activeId != null) {
      loadTelemetry(activeId).catch(() => {});
    }
  }

  function setNearbyPopover(open) {
    nearbyPopoverOpen = Boolean(open);
    if (nearbyPopoverOpen && playersPopoverOpen) setPlayersPopover(false);
    visible('telemetry-nearby-popover', nearbyPopoverOpen);
    $('btn-telemetry-nearby').setAttribute('aria-expanded', String(nearbyPopoverOpen));
    if (nearbyPopoverOpen && activeId != null) {
      loadTelemetry(activeId).catch(() => {});
    }
  }

  function buildPingBadges(data, errorText, busy) {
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

  function renderInstancePing() {
    const state = activeId != null ? pingStates.get(activeId) : null;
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

  function dismissInstancePing() {
    if (activeId == null) return;
    const state = pingStates.get(activeId);
    if (!state) return;
    state.visible = false;
    renderInstancePing();
  }

  async function pingActiveInstance() {
    const instance = getActiveInstance();
    if (!instance) return;
    setDrawer(false);
    const id = instance.id;
    if (pingStates.get(id)?.busy) return;
    const version = sessionVersion;
    pingStates.set(id, { visible: true, busy: true, data: null, error: null });
    renderActive();
    try {
      const data = await apiFetch(instanceUrl(id, '/ping'));
      if (version !== sessionVersion || !instances.has(id)) return;
      pingStates.set(id, { visible: true, busy: false, data, error: null });
    } catch (error) {
      if (version !== sessionVersion || !instances.has(id)) return;
      pingStates.set(id, { visible: true, busy: false, data: null, error: errorMessage(error) });
    } finally {
      if (id === activeId) renderActive();
    }
  }

  async function testModalServer(prefix) {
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
    const version = sessionVersion;
    button.disabled = true;
    out.replaceChildren(...buildPingBadges(null, null, true));
    visible(outId, true);
    try {
      const data = await apiFetch('/api/ping', { method: 'POST', body: { host, port } });
      if (version !== sessionVersion) return;
      out.replaceChildren(...buildPingBadges(data, null, false));
    } catch (error) {
      if (version !== sessionVersion) return;
      out.replaceChildren(...buildPingBadges(null, errorMessage(error), false));
    } finally {
      button.disabled = false;
    }
  }

  async function triggerRespawn() {
    const id = activeId;
    if (id == null || respawnBusy) return;
    const version = sessionVersion;
    respawnBusy = true;
    renderTelemetry();
    try {
      await apiMutateWithPin(instanceUrl(id, '/respawn'), {}, id);
      if (version === sessionVersion) {
        showToast('success', t('telemetry.respawn_sent'));
        loadTelemetry(id).catch(() => {});
      }
    } finally {
      respawnBusy = false;
      renderTelemetry();
    }
  }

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

  async function copyClipboardText(value) {
    try {
      await navigator.clipboard.writeText(String(value));
      return true;
    } catch (_) {
      return false;
    }
  }

  function openWaypoints() {
    if (!authenticated || waypointsModal) return;
    if (activeId == null) {
      showToast('info', t('inst.select_first'));
      return;
    }
    setDrawer(false);
    waypointsModal = {
      focus: document.activeElement,
      category: '',
      busy: false,
      items: [],
      knownSeed: telemetryStates.get(activeId)?.known_seed ?? null,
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

  function closeWaypoints() {
    if (!waypointsModal) return;
    const { focus } = waypointsModal;
    visible('waypoints-modal', false);
    $('waypoints-form').reset();
    text('waypoints-form-error', '');
    text('waypoints-status', '');
    $('waypoints-list').replaceChildren();
    waypointsModal = null;
    if (authenticated) focus?.focus();
  }

  function setWaypointsStatus(key, kind, rawText) {
    if (!waypointsModal) return;
    waypointsModal.status = (key || rawText) ? { key, kind, text: rawText } : null;
    const st = waypointsModal.status;
    text('waypoints-status', st ? (st.text ?? t(st.key)) : '');
    $('waypoints-status').classList.toggle('is-error', st?.kind === 'error');
    $('waypoints-status').classList.toggle('is-success', st?.kind === 'success');
  }

  async function loadWaypoints() {
    const state = waypointsModal;
    const id = activeId;
    if (!state || id == null) return;
    state.busy = true;
    setWaypointsStatus('wp.loading');
    const suffix = state.category ? `/waypoints?category=${encodeURIComponent(state.category)}` : '/waypoints';
    try {
      const data = await apiFetch(instanceUrl(id, suffix));
      if (waypointsModal !== state || activeId !== id) return;
      state.items = Array.isArray(data?.waypoints) ? data.waypoints : [];
      state.knownSeed = data?.known_seed ?? telemetryStates.get(id)?.known_seed ?? null;
      state.currentPos = asObject(data?.current_pos) ? data.current_pos : null;
      setWaypointsStatus(null);
      renderWaypoints();
    } catch (error) {
      if (waypointsModal === state && activeId === id) {
        setWaypointsStatus(null, 'error', error?.data?.error || errorMessage(error) || t('wp.load_failed'));
      }
    } finally {
      if (waypointsModal === state) state.busy = false;
    }
  }

  function renderWaypoints() {
    if (!waypointsModal) return;
    const inst = getActiveInstance();
    text('waypoints-instance-badge', inst ? `${inst.name} (${inst.id})` : (activeId || '—'));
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

  async function copyWorldSeed() {
    const seedStr = waypointsModal?.knownSeed != null ? String(waypointsModal.knownSeed).trim() : '';
    if (!seedStr) return;
    const ok = await copyClipboardText(seedStr);
    showToast(ok ? 'success' : 'info', ok ? t('wp.seed_copied') : t('wp.copy_failed', { coords: seedStr }));
  }

  async function saveWaypoint() {
    const state = waypointsModal;
    const id = activeId;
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
      if (waypointsModal !== state || activeId !== id) return;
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

  async function deleteWaypoint(wp) {
    const state = waypointsModal;
    const id = activeId;
    if (!state || state.busy || id == null) return;
    const confirmed = await confirmDialog({
      title: t('wp.delete_title'),
      message: t('wp.delete_confirm', { label: wp.label }),
      confirmText: t('common.delete'),
      danger: true,
    });
    if (!confirmed || waypointsModal !== state || activeId !== id) return;
    state.busy = true;
    try {
      await mutateWithPin('DELETE', instanceUrl(id, `/waypoints/${encodeURIComponent(wp.id)}`), {}, id);
      if (waypointsModal !== state || activeId !== id) return;
      showToast('success', t('wp.deleted'));
      await loadWaypoints();
    } finally {
      if (waypointsModal === state) state.busy = false;
    }
  }

  function bindWaypointsControls() {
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

  function formatByteSize(bytes) {
    const n = Math.max(0, Number(bytes) || 0);
    if (n < 1024) return `${Math.round(n)} B`;
    if (n < 1048576) return `${(n / 1024).toFixed(1)} KiB`;
    return `${(n / 1048576).toFixed(2)} MiB`;
  }

  function openPacketTap() {
    if (!authenticated) return;
    if (activeId == null) {
      showToast('info', t('inst.select_first'));
      return;
    }
    setDrawer(false);
    if (isVisible('ops-modal')) closeOps();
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

  function closePacketTap() {
    if (!packetTap) return;
    const { focus } = packetTap;
    visible('packet-tap-modal', false);
    $('ptap-entries-body').replaceChildren();
    $('ptap-channels-bar').replaceChildren();
    text('ptap-status', '');
    packetTap = null;
    if (authenticated) focus?.focus();
  }

  function setPacketTapStatus(key, kind, rawText) {
    if (!packetTap) return;
    packetTap.status = (key || rawText) ? { key, kind, text: rawText } : null;
    const st = packetTap.status;
    text('ptap-status', st ? (st.text ?? t(st.key)) : '');
    $('ptap-status').classList.toggle('is-error', st?.kind === 'error');
    $('ptap-status').classList.toggle('is-success', st?.kind === 'success');
  }

  async function loadPacketTap() {
    const state = packetTap;
    const id = activeId;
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
      if (packetTap !== state || activeId !== id) return;
      state.stats = asObject(data?.stats) ? data.stats : null;
      state.entries = Array.isArray(data?.entries) ? data.entries : [];
      setPacketTapStatus(null);
      renderPacketTap();
    } catch (error) {
      if (packetTap === state && activeId === id) {
        setPacketTapStatus(null, 'error', error?.data?.error || errorMessage(error) || t('ptap.load_failed'));
      }
    } finally {
      if (packetTap === state) state.busy = false;
    }
  }

  async function clearPacketTap() {
    const state = packetTap;
    const id = activeId;
    if (!state || state.busy || id == null) return;
    state.busy = true;
    $('btn-ptap-clear').disabled = true;
    try {
      await apiMutateWithPin(instanceUrl(id, '/packet-tap/clear'), {}, id);
      if (packetTap !== state || activeId !== id) return;
      showToast('success', t('ptap.cleared'));
      await loadPacketTap();
    } finally {
      if (packetTap === state) {
        state.busy = false;
        $('btn-ptap-clear').disabled = false;
      }
    }
  }

  function renderPacketTap() {
    if (!packetTap) return;
    const inst = getActiveInstance();
    text('ptap-instance-badge', inst ? `${inst.name} (${inst.id})` : (activeId || '—'));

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

  function bindPacketTapControls() {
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

  function openOps() {
    if (!authenticated || ops) return;
    setDrawer(false);
    ops = {
      focus: document.activeElement, tab: 'backup', busy: false, entries: [], status: null,
    };
    $('ops-import-form').reset();
    $('ops-export-secrets').checked = false;
    $('ops-export-passphrase').value = '';
    text('ops-import-error', '');
    updateOpsExportFields();
    renderOpsAuditInstanceOptions();
    setOpsSubTab('backup');
    visible('ops-modal', true);
    $('btn-close-ops').focus();
    return loadAuditLog();
  }

  function closeOps() {
    if (!ops) return;
    const { focus } = ops;
    visible('ops-modal', false);
    $('ops-import-form').reset();
    $('ops-export-passphrase').value = '';
    text('ops-import-error', '');
    ops = null;
    renderOpsStatus();
    renderAuditLog();
    if (authenticated) focus?.focus();
  }

  function setOpsSubTab(tab) {
    if (!ops || !opsTabs.includes(tab)) return;
    ops.tab = tab;
    for (const name of opsTabs) {
      const selected = name === tab;
      const button = $(`btn-ops-tab-${name}`);
      button.classList.toggle('is-active', selected);
      button.setAttribute('aria-selected', String(selected));
      button.tabIndex = selected ? 0 : -1;
      visible(`ops-panel-${name}`, selected);
    }
    if (tab === 'audit') loadAuditLog();
  }

  function renderOpsStatus() {
    const status = ops?.status;
    text('ops-status', status ? (status.text ?? t(status.key, status.params)) : '');
    $('ops-status').classList.toggle('is-error', status?.kind === 'error');
    $('ops-status').classList.toggle('is-success', status?.kind === 'success');
  }

  function setOpsStatus(key, kind, params, rawText) {
    if (!ops) return;
    ops.status = (key || rawText) ? { key, kind, params, text: rawText } : null;
    renderOpsStatus();
  }

  function updateOpsExportFields() {
    const includeSecrets = $('ops-export-secrets').checked;
    visible('ops-export-passphrase-wrap', includeSecrets);
    $('ops-export-passphrase').disabled = !includeSecrets;
    $('ops-export-passphrase').required = includeSecrets;
    if (!includeSecrets) $('ops-export-passphrase').value = '';
  }

  function renderOpsAuditInstanceOptions() {
    const select = $('ops-audit-instance');
    const current = select.value;
    const options = [create('option', '', t('ops.audit_all_instances'))];
    options[0].value = '';
    for (const [id, inst] of instances) {
      const opt = create('option', '', `${inst.name} (${id})`);
      opt.value = id;
      options.push(opt);
    }
    select.replaceChildren(...options);
    if ([...instances.keys()].includes(current)) select.value = current;
  }

  async function exportBackup() {
    if (!ops || ops.busy) return;
    const includeSecrets = $('ops-export-secrets').checked;
    const passphrase = $('ops-export-passphrase').value;
    if (includeSecrets && passphrase.length < 8) {
      setOpsStatus('ops.passphrase_short', 'error');
      $('ops-export-passphrase').focus();
      return;
    }
    const state = ops;
    state.busy = true;
    $('btn-ops-export').disabled = true;
    setOpsStatus('ops.exporting');
    try {
      const payload = { include_secrets: includeSecrets };
      if (includeSecrets) payload.passphrase = passphrase;
      const bundle = await apiFetch('/api/backup/export', { method: 'POST', body: payload });
      if (ops !== state) return;
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
      link.href = url;
      link.download = `mcc-web-backup-${stamp}.json`;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      $('ops-export-passphrase').value = '';
      setOpsStatus('ops.exported', 'success');
      showToast('success', t('ops.exported'));
      loadAuditLog();
    } catch (error) {
      if (ops === state) setOpsStatus(null, 'error', null, error?.data?.error || errorMessage(error));
    } finally {
      if (ops === state) {
        state.busy = false;
        $('btn-ops-export').disabled = false;
      }
    }
  }

  async function importBackup() {
    if (!ops || ops.busy) return;
    text('ops-import-error', '');
    const file = $('ops-import-file').files?.[0];
    let rawText = $('ops-import-text').value.trim();
    if (file) {
      try {
        rawText = await file.text();
      } catch (_) {
        text('ops-import-error', t('ops.import_invalid'));
        return;
      }
    }
    let bundle;
    try {
      bundle = JSON.parse(rawText);
    } catch (_) {
      text('ops-import-error', t('ops.import_invalid'));
      return;
    }
    if (!asObject(bundle)) {
      text('ops-import-error', t('ops.import_invalid'));
      return;
    }
    const merge = $('ops-import-merge').checked;
    const passphrase = $('ops-import-passphrase').value;
    const state = ops;
    state.busy = true;
    $('btn-ops-import').disabled = true;
    setOpsStatus('ops.importing');
    try {
      const body = { bundle, merge };
      if (passphrase) body.passphrase = passphrase;
      const result = await apiFetch('/api/backup/import', { method: 'POST', body });
      if (ops !== state) return;
      const restored = result?.restored || {};
      const params = {
        instances: Array.isArray(restored.instances) ? restored.instances.length : (restored.instances ?? 0),
        presets: restored.quest_choice_presets ?? 0,
        channels: restored.notification_channels ?? 0,
      };
      $('ops-import-form').reset();
      setOpsStatus('ops.imported', 'success', params);
      showToast('success', t('ops.imported', params));
      await loadInstances().catch(reportError);
      renderOpsAuditInstanceOptions();
      loadAuditLog();
    } catch (error) {
      if (ops === state) {
        const msg = error?.data?.error || errorMessage(error);
        text('ops-import-error', msg);
        setOpsStatus('ops.import_failed', 'error');
      }
    } finally {
      if (ops === state) {
        state.busy = false;
        $('btn-ops-import').disabled = false;
      }
    }
  }

  async function loadAuditLog() {
    const state = ops;
    if (!state) return;
    const params = new URLSearchParams({ limit: '100' });
    const action = $('ops-audit-action').value;
    const instance = $('ops-audit-instance').value;
    if (action) params.set('action', action);
    if (instance) params.set('instance', instance);
    try {
      const data = await apiFetch(`/api/audit?${params}`);
      if (ops !== state) return;
      state.entries = Array.isArray(data?.entries) ? data.entries : [];
      renderAuditLog();
    } catch (error) {
      if (ops === state && state.tab === 'audit') {
        setOpsStatus('ops.audit_load_failed', 'error');
      }
    }
  }

  function renderAuditLog() {
    const entries = ops?.entries ?? [];
    const rows = entries.map((entry) => {
      const row = create('li', `mc-audit-row ${entry.ok ? 'is-ok' : 'is-fail'}`);
      const meta = create('div', 'mc-audit-meta');
      const date = new Date(entry.ts);
      const timeNode = create('time', null, Number.isNaN(date.getTime()) ? String(entry.ts || '—') : date.toLocaleString(getLang()));
      if (entry.ts) timeNode.dateTime = entry.ts;
      meta.append(
        timeNode,
        alertBadge(String(entry.actor || 'web'), String(entry.actor || '').startsWith('telegram') ? 'gold' : 'muted'),
        alertBadge(String(entry.action || 'unknown'), 'muted'),
      );
      if (entry.instance) meta.append(alertBadge(instances.get(entry.instance)?.name || entry.instance, 'muted'));
      const statusBadge = alertBadge(t(entry.ok ? 'ops.audit_ok' : 'ops.audit_failed'), entry.ok ? 'emerald' : 'redstone');
      const summary = create('div', 'mc-audit-summary', entry.summary || entry.action || '');
      row.append(meta, statusBadge, summary);
      return row;
    });
    $('ops-audit-list').replaceChildren(...rows);
    text('ops-audit-count', String(entries.length));
    visible('ops-audit-empty', Boolean(ops && !entries.length));
  }

  function bindOpsControls() {
    click(['btn-open-ops', 'drawer-btn-ops'], openOps);
    click(['btn-close-ops'], closeOps);
    for (const tab of opsTabs) click([`btn-ops-tab-${tab}`], () => setOpsSubTab(tab));
    on('ops-tabs', 'keydown', (event) => {
      if (!ops || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'Home' ? 'backup' : event.key === 'End' ? 'audit'
        : ops.tab === 'backup' ? 'audit' : 'backup';
      setOpsSubTab(next);
      $(`btn-ops-tab-${next}`).focus();
    });
    on('ops-modal', 'click', (event) => {
      if (event.target === $('ops-modal')) closeOps();
    });
    on('ops-export-secrets', 'change', updateOpsExportFields);
    click(['btn-ops-export'], () => exportBackup().catch(reportError));
    on('ops-import-file', 'change', () => { $('ops-import-text').value = ''; text('ops-import-error', ''); });
    on('ops-import-text', 'input', () => { $('ops-import-file').value = ''; text('ops-import-error', ''); });
    on('ops-import-form', 'submit', (event) => { event.preventDefault(); importBackup().catch(reportError); });
    on('ops-audit-action', 'change', () => loadAuditLog());
    on('ops-audit-instance', 'change', () => loadAuditLog());
    click(['btn-ops-audit-refresh'], () => loadAuditLog());
  }

  function bindAlertsControls() {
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

  function bindControls() {
    click(['btn-lang-toggle', 'drawer-btn-lang'], () => {
      const next = window.MccI18n?.toggleLang?.();
      if (next) showToast('info', t(next === 'en' ? 'lang.toast_en' : 'lang.toast_zh'));
    });
    window.MccI18n?.onChange?.(() => refreshLocalizedUi());
    click(['btn-theme-toggle', 'drawer-btn-theme'], () =>
      setTheme(document.documentElement.dataset.theme === 'classic' ? 'dark' : 'classic', true));
    click(['btn-toggle-voice'], () => {
      if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
        showToast('info', t('voice.unsupported'));
        return;
      }
      voiceEnabled = !voiceEnabled;
      text('btn-toggle-voice', voiceEnabled ? t('voice.on') : t('voice.off'));
      $('btn-toggle-voice').setAttribute('aria-pressed', String(voiceEnabled));
      if (!voiceEnabled) window.speechSynthesis.cancel();
      else announce(t('voice.enabled'));
    });
    click(['btn-mobile-drawer'], () => setDrawer(true));
    click(['btn-close-drawer', 'drawer-backdrop'], () => setDrawer(false));
    click(['btn-relogin', 'drawer-btn-auth'], () => { setDrawer(false); openAuth(); });
    click(['btn-close-auth'], cancelAuth);
    click(['btn-change-password', 'drawer-btn-change-password', 'btn-warning-change-password'], openPassword);
    click(['btn-close-password'], cancelPassword);
    click(['btn-brand-about', 'btn-open-about', 'drawer-btn-about'], openAbout);
    click(['btn-close-about'], closeAbout);
    on('about-modal', 'click', (event) => {
      if (event.target === $('about-modal')) closeAbout();
    });
    bindAlertsControls();
    bindOpsControls();
    bindWaypointsControls();
    bindPacketTapControls();
    click(['btn-top-ping', 'btn-ping-instance', 'drawer-btn-ping'], run(pingActiveInstance));
    click(['btn-close-inst-ping'], dismissInstancePing);
    click(['btn-test-add-server'], run(() => testModalServer('add')));
    click(['btn-test-edit-server'], run(() => testModalServer('edit')));
    click(['btn-telemetry-players'], () => setPlayersPopover(!playersPopoverOpen));
    click(['btn-close-players-popover'], () => setPlayersPopover(false));
    click(['btn-telemetry-nearby'], () => setNearbyPopover(!nearbyPopoverOpen));
    click(['btn-close-nearby-popover'], () => setNearbyPopover(false));
    click(['btn-telemetry-respawn'], run(triggerRespawn));
    document.addEventListener('click', (event) => {
      if (playersPopoverOpen && !event.target.closest?.('#telemetry-players-popover, #btn-telemetry-players')) {
        setPlayersPopover(false);
      }
      if (nearbyPopoverOpen && !event.target.closest?.('#telemetry-nearby-popover, #btn-telemetry-nearby')) {
        setNearbyPopover(false);
      }
    });
    click(['btn-logout', 'drawer-btn-logout'], run(logout));
    on('auth-form', 'submit', (event) => { event.preventDefault(); login(); });
    on('password-form', 'submit', (event) => { event.preventDefault(); changePassword(); });
    click(['btn-add-instance', 'drawer-btn-add-instance'], () => setAddInstance(true));
    click(['btn-close-add-instance', 'btn-cancel-add-instance'], cancelAddInstance);
    on('add-inst-account-type', 'change', updateAddFields);
    on('add-inst-mode', 'change', updateAddFields);
    on('add-inst-autostart', 'change', () => { addAutostartTouched = true; });
    on('add-instance-form', 'click', (event) => {
      const button = event.target.closest('[data-add-choice] > button');
      if (!button) return;
      $(button.parentElement.dataset.addChoice).value = button.value;
      updateAddFields();
      text('add-instance-error', '');
    });
    on('add-instance-form', 'input', () => text('add-instance-error', ''));
    on('add-inst-auth-url', 'invalid', () => text('add-instance-error', t('inst.err_auth_url')));
    on('add-instance-modal', 'keydown', (event) => {
      if (event.key !== 'Tab') return;
      const controls = [...$('add-instance-modal').querySelectorAll('button:enabled, input:enabled')]
        .filter((node) => !node.closest('[hidden]'));
      const first = controls[0];
      const last = controls.at(-1);
      if (event.shiftKey ? event.target !== first : event.target !== last) return;
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    });
    on('add-instance-form', 'submit', (event) => { event.preventDefault(); addInstance().catch(reportError); });
    click(['btn-close-edit-instance', 'btn-cancel-edit-instance'], cancelEditInstance);
    on('edit-instance-modal', 'click', (event) => {
      if (event.target === $('edit-instance-modal')) cancelEditInstance();
    });
    on('edit-inst-account-type', 'change', updateEditFields);
    on('edit-inst-clear-pin', 'change', updateEditFields);
    on('edit-instance-form', 'click', (event) => {
      const button = event.target.closest('[data-edit-choice] > button');
      if (!button) return;
      $(button.parentElement.dataset.editChoice).value = button.value;
      updateEditFields();
      text('edit-instance-error', '');
    });
    on('edit-instance-form', 'input', () => text('edit-instance-error', ''));
    on('edit-inst-auth-url', 'invalid', () => text('edit-instance-error', t('inst.err_auth_url')));
    on('edit-instance-form', 'submit', (event) => { event.preventDefault(); saveEditInstance().catch(reportError); });
    click(['btn-start', 'drawer-btn-start'], run(() => changeLifecycle('start')));
    click(['btn-stop', 'drawer-btn-stop'], run(() => changeLifecycle('stop')));
    click(['btn-mode-afk', 'drawer-btn-mode-afk'], run(() => { setDrawer(false); return switchMode('afk'); }));
    click(['btn-mode-gtnh', 'drawer-btn-mode-gtnh'], run(() => { setDrawer(false); return switchMode('gtnh_interactive'); }));
    click(['btn-cancel-confirm'], () => finishConfirm(false));
    click(['btn-ok-confirm'], () => finishConfirm(true));
    click(['btn-cancel-pin-unlock'], () => finishPin(null));
    click(['btn-confirm-pin-unlock'], submitPin);
    on('pin-unlock-input', 'keydown', (event) => {
      if (event.key === 'Enter' && !event.isComposing) {
        event.preventDefault();
        submitPin();
      }
    });
    click(['btn-open-ms-auth'], () => {
      const prompt = authPrompts.get(activeId);
      if (!prompt || prompt.kind !== 'device_code') return;
      visible('ms-auth-modal', true);
      $('btn-copy-ms-code').focus();
    });
    click(['btn-close-ms-auth'], () => visible('ms-auth-modal', false));
    click(['btn-copy-ms-code'], run(copyDeviceCode));
    click(['btn-dismiss-auth-banner'], () => {
      const prompt = authPrompts.get(activeId);
      if (prompt) prompt.dismissed = true;
      renderAuthPrompt();
    });
    click(['btn-jump-afk'], run(() => setTab('afk')));
    for (const tab of tabs) click([`tab-${tab}`], run(() => setTab(tab)));
    on('workspace-tabs', 'keydown', (event) => {
      const index = tabs.indexOf(event.target.dataset.tab);
      if (index < 0 || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
        : (index + tabs.length + (event.key === 'ArrowRight' ? 1 : -1)) % tabs.length;
      $(`tab-${tabs[next]}`).focus();
    });
    click(['btn-clear'], clearActiveConsole);
    click(['btn-autoscroll'], () => {
      autoScroll = !autoScroll;
      text('btn-autoscroll', autoScroll ? t('terminal.autoscroll_on') : t('terminal.autoscroll_off'));
      $('btn-autoscroll').setAttribute('aria-pressed', String(autoScroll));
      scrollConsole();
    });
    on('cmd-input', 'keydown', commandKey);
    click(['btn-send'], run(() => sendCommand($('cmd-input').value, true)));
    for (const button of $('quick-hotbar').querySelectorAll('.quick-cmd')) {
      button.addEventListener('click', run(() => sendCommand(button.dataset.cmd)));
    }
    click(['cmd-pin-badge'], () => {
      const id = activeId;
      if (!getActiveInstance()?.has_pin) return;
      if (pins.delete(id)) renderPinBadge();
      else requestPin(id);
    });
    on('afk-config-form', 'submit', (event) => { event.preventDefault(); saveAfk().catch(reportError); });
    click(['btn-reload-afk'], run(() => activeId == null ? undefined : loadAfkConfig(activeId)));
    click(['btn-block-interact-now'], run(interactWithBlock));
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        if (pinDialog) finishPin(null);
        else if (pendingConfirm) finishConfirm(false);
        else if (isVisible('password-modal')) cancelPassword();
        else if (views?.handleEscape?.()) { event.preventDefault(); return; }
        else if (isVisible('alerts-modal')) {
          if (alerts?.form && alerts.tab === 'channels' && !alerts.busy) closeAlertForm();
          else closeAlerts();
        }
        else if (isVisible('ops-modal')) closeOps();
        else if (isVisible('packet-tap-modal')) closePacketTap();
        else if (isVisible('waypoints-modal')) closeWaypoints();
        else if (isVisible('about-modal')) closeAbout();
        else if (playersPopoverOpen) setPlayersPopover(false);
        else if (nearbyPopoverOpen) setNearbyPopover(false);
        else if (isVisible('ms-auth-modal')) visible('ms-auth-modal', false);
        else if (isVisible('edit-instance-modal')) cancelEditInstance();
        else if (isVisible('add-instance-modal')) cancelAddInstance();
        else if (isVisible('mobile-drawer')) setDrawer(false);
        else if (authenticated && isVisible('auth-modal')) cancelAuth();
        else return;
        event.preventDefault();
      } else if (event.ctrlKey && !event.altKey && event.key.toLowerCase() === 'l') {
        event.preventDefault();
        clearConsole();
      }
    });
    window.addEventListener('resize', () => moveTooltip());
  }

  function init() {
    applyDom();
    let theme = 'dark';
    try {
      if (window.localStorage.getItem('gtnh_mc_theme') === 'classic') theme = 'classic';
    } catch (_) {
      // Dark is the default if storage is unavailable.
    }
    setTheme(theme);
    setDrawer(false);
    text('btn-toggle-voice', t('voice.off'));
    text('btn-autoscroll', t('terminal.autoscroll_on'));
    $('btn-toggle-voice').setAttribute('aria-pressed', 'false');
    $('btn-autoscroll').setAttribute('aria-pressed', 'true');
    activateTab('terminal');
    renderActive();
    renderTelemetry();
    bindControls();
    if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
      navigator.serviceWorker.register('/static/sw.js').catch(() => {});
    }
    window.setInterval(tickUptime, 1000);
    checkSession().then((valid) => valid && loadInstances()).catch(reportError);
  }

  window.GtnhApp = {
    escapeHtml, renderMcText, apiFetch, apiMutateWithPin, getActiveInstance,
    getActiveTab: () => activeTab,
    getAfkConfig: (id = activeId) => afkStates.get(id) || null,
    setTab, switchMode, showToast, confirmDialog, showTooltip, moveTooltip, hideTooltip,
    updateTabBadges, registerViews,
    t, getLang, itemName, currencyLabel, categoryLabel, applyDom,
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
