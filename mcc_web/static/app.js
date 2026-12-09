(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const tabs = ['terminal', 'afk', 'inventory', 'quests', 'quests-2d', 'vending'];
  const gtnhTabs = new Set(tabs.slice(2));
  const instances = new Map();
  const pins = new Map();
  const afkStates = new Map();
  const authPrompts = new Map();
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
  let passwordChange = null;
  let pinDialog = null;
  let pendingConfirm = null;
  let autoScroll = true;
  let voiceEnabled = false;
  let historyIndex = 0;
  let historyDraft = '';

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
  const abort = () => new DOMException('操作已取消', 'AbortError');

  function escapeHtml(value) {
    const entities = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(value ?? '').replace(/[&<>"']/g, (character) => entities[character]);
  }

  const mcStyles = { l: 'mc-fmt-l', o: 'mc-fmt-o', n: 'mc-fmt-n', m: 'mc-fmt-m' };

  function renderMcFormattedLine(rawText, plainText) {
    const source = String(rawText || (plainText ?? ''));
    const fragment = document.createDocumentFragment();
    const codes = /§([0-9a-fklmnor])/gi;
    // Colors reset Minecraft's active text modifiers.
    let color = '';
    const modifiers = new Set();
    const append = (part) => {
      if (!part) return;
      const classes = color ? [`mc-c-${color}`] : [];
      classes.push(...modifiers);
      fragment.append(create('span', classes.join(' '), part));
    };
    let last = 0;
    let match;
    while ((match = codes.exec(source)) !== null) {
      const code = match[1].toLowerCase();
      append(source.slice(last, match.index));
      if (mcStyles[code]) {
        modifiers.add(mcStyles[code]);
      } else if (code !== 'k') {
        modifiers.clear();
        color = code === 'r' ? '' : code;
      }
      last = codes.lastIndex;
    }
    if (!last) {
      if (/\b(?:Disconnected\s*:|Error\b)/i.test(source)) color = 'c';
      else if (/\bFML\b/i.test(source)) color = '6';
      else if (source.includes('[Web控制台]')) color = 'b';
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
    const titles = { success: '操作成功', error: '操作失败', warning: '注意', info: '提示', advancement: '达成进度！' };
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
    return error?.message || '请求失败，请稍后重试。';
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
      super(reason || `请求失败 (HTTP ${response.status})`);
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
      role: '作者 / 维护者',
      html_url: 'https://github.com/CaeliaEve',
      avatar_url: 'https://github.com/CaeliaEve.png?size=64',
      contributions: null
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
      const card = document.createElement('a');
      card.className = 'mc-contributor-card';
      card.href = isSafeHttpsUrl(item.html_url)
        ? item.html_url
        : `https://github.com/${encodeURIComponent(login)}`;
      card.target = '_blank';
      card.rel = 'noopener noreferrer';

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

      const info = document.createElement('span');
      info.className = 'mc-contributor-info';
      const name = document.createElement('span');
      name.className = 'mc-contributor-name';
      name.textContent = login;
      const meta = document.createElement('span');
      meta.className = 'mc-contributor-meta';
      meta.textContent = typeof item.contributions === 'number'
        ? `${item.contributions} 次提交`
        : (item.role || '开源贡献者');
      info.append(name, meta);

      card.append(avatar, info);
      fragment.appendChild(card);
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
          avatar_url: entry.avatar_url,
          contributions: Number.isFinite(entry.contributions) ? entry.contributions : null
        }));
      if (people.length) {
        contributorsLoaded = true;
        renderContributors(people);
        text('about-contributors-hint', `共 ${people.length} 位贡献者（同步自 GitHub）`);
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
    setAddInstance(false);
    visible('ms-auth-modal', false);
    hideTooltip();
    setDrawer(false);
    instances.clear();
    afkStates.clear();
    authPrompts.clear();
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
      const pin = getCachedPin(id) || await requestPin(id, sentPin ? 'PIN 不正确，请重新输入。' : '');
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
    text('pin-unlock-title', `解锁实例：${instances.get(pinDialog.id)?.name || pinDialog.id}`);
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
    else text('pin-unlock-error', '请输入实例 PIN。');
  }

  function confirmDialog({ title = '确认操作', message = '', confirmText = '确认', danger = false } = {}) {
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
    const label = theme === 'classic' ? '当前: 原版 · 切暗夜' : '当前: 暗夜 · 切原版';
    text('btn-theme-toggle', label);
    text('drawer-btn-theme', label);
    if (announce) {
      try {
        window.localStorage.setItem('gtnh_mc_theme', theme);
      } catch (_) {
        // The theme still works when browser storage is unavailable.
      }
      showToast('info', theme === 'classic' ? '已切换至原版主题' : '已切换至暗夜主题');
    }
  }

  function announce(message) {
    if (!voiceEnabled || !window.speechSynthesis || !window.SpeechSynthesisUtterance) return;
    const speech = new window.SpeechSynthesisUtterance(message);
    speech.lang = 'zh-CN';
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
    if (!instance) return ['offline', '离线'];
    const { in_game: inGame, state } = instance;
    if (inGame === 'online' || inGame === true || state === 'online') return ['online', '在线'];
    if (['starting', 'connecting', 'reconnecting'].includes(state)) return ['starting', '连接中'];
    if (state === 'running') return inGame == null ? ['online', '在线'] : ['starting', '运行中'];
    if (state === 'stopping') return ['starting', '停止中'];
    return ['offline', '离线'];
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
    return mode === 'gtnh_interactive' ? 'GTNH' : 'AFK';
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
    if (instance.id !== 'default') {
      const button = create('button', 'mc-btn mc-btn-sm mc-btn-danger mc-roster-delete', '删除');
      button.type = 'button';
      button.setAttribute('aria-label', `删除 ${instance.name}`);
      button.addEventListener('click', run(() => deleteInstance(instance)));
      card.append(button);
    }
    return card;
  }

  function renderRoster() {
    const snapshot = [...instances.values()];
    for (const id of ['instance-roster-list', 'drawer-bot-roster']) {
      $(id).replaceChildren(...snapshot.map(rosterCard));
    }
    text('roster-online-summary', `${snapshot.filter((instance) => statusOf(instance)[0] === 'online').length} 在线`);
  }

  function renderPinBadge() {
    const instance = getActiveInstance();
    const locked = Boolean(instance?.has_pin);
    const unlocked = locked && pins.has(instance.id);
    visible('active-bot-lock-badge', locked);
    visible('cmd-pin-badge', locked);
    text('cmd-pin-badge', unlocked ? '[已解锁]' : '[需PIN]');
    $('cmd-pin-badge').setAttribute('aria-label', unlocked ? '清除已缓存的命令 PIN' : '解锁命令 PIN');
  }

  function formatUptime(seconds) {
    if (seconds == null || !Number.isFinite(Number(seconds))) return '—';
    const total = Math.max(0, Math.floor(Number(seconds)));
    const time = [Math.floor(total / 3600) % 24, Math.floor(total / 60) % 60, total % 60]
      .map((unit) => String(unit).padStart(2, '0')).join(':');
    const days = Math.floor(total / 86400);
    return days ? `${days} 天 ${time}` : time;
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
    text('active-bot-auth', ({ yggdrasil: 'Yggdrasil', microsoft: 'Microsoft', offline: '离线' })[authType] || authType || '—');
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
      $(`tab-${tab}`).title = locked ? '点击切换至 GTNH 交互模式并打开' : '';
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
    authPrompts.delete(id);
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
    }
    for (const id of instances.keys()) {
      if (!next.has(id)) forgetInstance(id);
    }
    instances.clear();
    for (const [id, instance] of next) instances.set(id, instance);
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
      clearConsole();
      $('cmd-input').value = '';
      historyIndex = commandHistory.length;
      historyDraft = '';
      $('afk-config-form').reset();
      afkReady = afkLoading = false;
      visible('ms-auth-modal', false);
      updateTabBadges({ inv: 0, quests: 0, vendingOpen: false });
      if (socket?.readyState === WebSocket.OPEN) sendSwitch(socket);
      if (id != null) loadAfkConfig(id).catch(reportError);
    }
    renderRoster();
    renderActive();
    renderAfkStatus();
    renderAuthPrompt();
    if (gtnhTabs.has(activeTab) && getActiveInstance()?.mode !== 'gtnh_interactive') activateTab('terminal');
    notifyViews('onInstanceChanged', getActiveInstance());
  }

  async function deleteInstance(instance) {
    setDrawer(false);
    const version = sessionVersion;
    const confirmed = await confirmDialog({
      title: '删除实例',
      message: `确定删除「${instance.name}」吗？`,
      confirmText: '删除',
      danger: true
    });
    if (!confirmed || version !== sessionVersion || !instances.has(instance.id)) return;
    await mutateWithPin('DELETE', instanceUrl(instance.id), {}, instance.id);
    if (version !== sessionVersion) return;
    if (instance.id === activeId) {
      await refreshDeletedInstance(instance.id);
    } else {
      await loadInstances();
      if (version === sessionVersion) showToast('success', `已删除「${instance.name}」`);
    }
  }

  function refreshDeletedInstance(id, fallback = 'default') {
    const removed = instances.get(id);
    const wasActive = id === activeId;
    forgetInstance(id);
    if (wasActive) {
      selectInstance(instances.has(fallback) ? fallback : null);
      showToast('warning', `当前实例「${removed?.name || id}」已删除，${activeId == null ? '正在' : '已'}切换实例。`);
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
    const status = result?.instance ?? result?.status ?? result;
    if (asObject(status) && (status.state != null || status.in_game != null)) {
      receiveStatus(instance.id, status);
    }
    if (result?.success === false) {
      showToast('warning', `无法${action === 'start' ? '启动' : '停止'}「${instance.name}」`);
      return;
    }
    await loadInstances();
    if (version === sessionVersion) showToast('success', `已请求${action === 'start' ? '启动' : '停止'}「${instance.name}」`);
  }

  function receiveStatus(id, update) {
    const before = instances.get(id);
    if (!before || !asObject(update)) return;
    const after = mergeInstance(id, update, before);
    if (['offline', 'stopped', 'stopping', 'exited', 'failed'].includes(after.state)
        && !Object.hasOwn(update, 'in_game') && !Object.hasOwn(update.status || {}, 'in_game')) {
      after.in_game = 'offline';
    }
    instances.set(id, after);
    if (Object.hasOwn(update, 'pending_auth') || Object.hasOwn(update.status || {}, 'pending_auth')) {
      receiveAuthPrompt(id, update.pending_auth ?? update.status?.pending_auth, false);
    }
    const priorState = statusOf(before)[0];
    const state = statusOf(after)[0];
    const rosterFields = ['name', 'player', 'login', 'server_host', 'server_port', 'mode', 'has_pin'];
    if (priorState !== state || rosterFields.some((key) => before[key] !== after[key])) renderRoster();
    if (id !== activeId) return;
    renderActive();
    if (after.mode !== 'gtnh_interactive' && gtnhTabs.has(activeTab)) activateTab('terminal');
    if (priorState !== state && state !== 'starting') announce(`${after.name} ${statusOf(after)[1]}`);
    notifyViews('onInstanceChanged', after);
  }

  async function switchMode(mode) {
    if (mode !== 'afk' && mode !== 'gtnh_interactive') throw new Error('未知运行模式。');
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
        ? '已不断线热切至 GTNH 交互模式，正在同步任务书与售货机...'
        : '已不断线热切至纯净挂机模式，重型缓存已释放');
    } else {
      showToast('success', `已切换至${mode === 'gtnh_interactive' ? ' GTNH 交互模式' : '纯净挂机模式'}`);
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
        showToast('info', '请先选择一个实例。');
        return false;
      }
      if (getActiveInstance().mode === 'afk') {
        const confirmed = await confirmDialog({
          title: '切换至 GTNH 交互模式',
          message: '当前实例处于纯净挂机模式，是否不断线热切至 GTNH 交互模式并打开该工作区？',
          confirmText: '热切并打开'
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

  function appendLogs(entries) {
    const box = $('console-box');
    const fragment = document.createDocumentFragment();
    for (const entry of entries.slice(-400)) {
      if (entry == null) continue;
      const plain = asObject(entry) ? entry.text ?? entry.message ?? '' : entry;
      const line = create('div', 'mc-log-line');
      if (entry.time != null) line.append(create('span', 'mc-log-time', entry.time));
      line.append(renderMcFormattedLine(entry.raw || entry.text, plain));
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
      showToast('warning', result.error ?? result.message ?? '命令未发送，请确认角色在线后重试。');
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
        else if (field.tagName === 'SELECT') field.value = value ?? '0';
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
          : field.type === 'text' ? field.value : numberFrom(fieldId);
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
      : gui?.message ?? gui?.error ?? (opened ? (title ? `界面已打开：${title}` : '界面已打开')
        : failed ? '未收到界面响应' : gui?.ok === true ? '交互请求已发送' : '等待交互');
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
    const enabled = (value) => value == null ? '—' : value ? '启用' : '关闭';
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
    showToast('success', '挂机守护设置已保存并实时生效');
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
        showToast('warning', `请输入方块 ${key.toUpperCase()} 坐标。`);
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
      if (toast) showToast(kind, message, '方块交互');
    }
  }

  function sendSwitch(ws) {
    if (activeId == null) return;
    clearConsole();
    ws.send(JSON.stringify({ action: 'switch_instance', target_instance: activeId, instance: activeId }));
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
    const url = new URL('/ws', window.location.href);
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    url.searchParams.set('instance', initialId);
    const ws = new WebSocket(url);
    socket = ws;
    let openedAt = 0;
    ws.addEventListener('open', () => {
      if (socket !== ws) return;
      openedAt = Date.now();
      if (activeId !== initialId) sendSwitch(ws);
      else clearConsole();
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
        receiveStatus(id, asObject(contents?.instance) ? { ...contents, ...contents.instance }
          : asObject(instance) ? { ...instance, ...contents } : contents);
        break;
      case 'log':
        if (id === activeId) {
          const entries = contents?.entries ?? contents?.logs ?? contents?.entry ?? contents?.log ?? contents;
          appendLogs(Array.isArray(entries) ? entries : [entries]);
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
      case 'inventory':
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

  function receiveAuthPrompt(id, data, autoOpen = true) {
    const prompt = data?.prompt ?? data?.auth_prompt ?? data;
    const previous = authPrompts.get(id);
    if (!prompt || prompt?.active === false || prompt?.visible === false || prompt?.completed === true
        || ['complete', 'completed', 'success', 'expired', 'cancelled', 'closed'].includes(prompt?.status)) {
      authPrompts.delete(id);
    } else if (prompt.type === 'auth_error') {
      const message = String(prompt.message ?? '账号认证失败，请检查账号配置或重试。');
      authPrompts.set(id, {
        kind: 'error',
        code: '',
        url: defaultVerificationUrl,
        message: `认证失败：${message}`,
        dismissed: previous?.kind === 'error' && previous.message === `认证失败：${message}` && previous.dismissed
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
          message: prompt.message ?? `Microsoft 登录：请前往 ${url} 输入设备码 ${codeStr}`,
          dismissed: !isNewCode && previous.dismissed
        });
        if (autoOpen && id === activeId && isNewCode && !isVisible('auth-modal') && !isVisible('password-modal')) {
          renderAuthPrompt();
          visible('ms-auth-modal', true);
          return;
        }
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
    $('ms-auth-link').href = prompt?.url ?? defaultVerificationUrl;
    if (!isDeviceCode) visible('ms-auth-modal', false);
  }

  async function copyDeviceCode() {
    const prompt = authPrompts.get(activeId);
    if (!prompt) return;
    try {
      await navigator.clipboard.writeText(prompt.code);
      if (authPrompts.get(activeId) === prompt) text('ms-auth-status', '设备码已复制。');
    } catch (_) {
      if (authPrompts.get(activeId) !== prompt) return;
      const range = document.createRange();
      range.selectNodeContents($('ms-auth-code'));
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      text('ms-auth-status', '请手动复制选中的设备码。');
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
      text('password-error', '请输入 8–128 个字符的新密码。');
      next.focus();
      return;
    }
    if (newPassword !== confirm.value) {
      text('password-error', '两次输入的新密码不一致。');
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
      showToast('success', '控制台密码已修改。');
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

  const addAccountCopy = {
    microsoft: {
      label: '角色备注（可选）',
      placeholder: '留空也可以，登录后自动识别',
      hint: '启动后会自动弹出微软设备码，扫码登录即可，不用在这里填密码。'
    },
    yggdrasil: {
      label: '登录邮箱 / 账号',
      placeholder: '例如：player@example.com',
      hint: '填写皮肤站的 Authlib-Injector / Yggdrasil 接口地址。'
    },
    offline: {
      label: '游戏角色名',
      placeholder: '例如：Steve',
      hint: '仅适用于关闭正版验证的离线服务器。'
    }
  };
  const invalidAddAuthUrl = '请输入以 http:// 或 https:// 开头的皮肤站 Yggdrasil API 地址。';

  function updateAddFields() {
    for (const group of $('add-instance-form').querySelectorAll('[data-add-choice]')) {
      const value = $(group.dataset.addChoice).value;
      for (const button of group.querySelectorAll('button')) {
        button.setAttribute('aria-pressed', String(button.value === value));
      }
    }

    const accountType = $('add-inst-account-type').value;
    const copy = addAccountCopy[accountType];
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
    const showVending = $('add-inst-mode').value === 'gtnh_interactive';
    visible('group-add-inst-vending-coords', showVending);
    $('group-add-inst-vending-coords').disabled = !showVending;
  }

  function setAddInstance(open) {
    if (open) {
      setDrawer(false);
      addInstanceFocus = document.activeElement;
    }
    $('add-instance-form').reset();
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
      text('add-instance-error', '请输入实例名称和服务器地址。');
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
      const label = addAccountCopy[body.account_type].label;
      text('add-instance-error', `请输入${label}。`);
      $('add-inst-login').focus();
      return;
    }
    const pin = fields.get('pin');
    if (pin) body.pin = pin;
    if (body.account_type === 'yggdrasil') {
      const authUrl = String(fields.get('auth_url') ?? '').trim();
      if (!/^https?:\/\//i.test(authUrl)) {
        text('add-instance-error', invalidAddAuthUrl);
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
        text('add-instance-error', '售货机坐标请同时填写 X、Y、Z，或全部留空。');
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
      if (rawId == null) throw new Error('未收到新实例的信息，请刷新实例列表。');
      const id = String(rawId);
      instances.set(id, mergeInstance(id, created, instances.get(id)));
      if (pin) pins.set(id, pin);
      setAddInstance(false);
      selectInstance(id);
      loadInstances().catch(reportError);
      try {
        if (autostart) await changeLifecycle('start', instances.get(id));
        if (version === sessionVersion) showToast('success', `已创建「${name}」`);
      } catch (error) {
        reportError(error);
      }
    } catch (error) {
      if (error?.status !== 401) text('add-instance-error', errorMessage(error));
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

  function bindControls() {
    click(['btn-theme-toggle', 'drawer-btn-theme'], () =>
      setTheme(document.documentElement.dataset.theme === 'classic' ? 'dark' : 'classic', true));
    click(['btn-toggle-voice'], () => {
      if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
        showToast('info', '此浏览器不支持语音播报。');
        return;
      }
      voiceEnabled = !voiceEnabled;
      text('btn-toggle-voice', voiceEnabled ? '语音: 开' : '语音: 关');
      $('btn-toggle-voice').setAttribute('aria-pressed', String(voiceEnabled));
      if (!voiceEnabled) window.speechSynthesis.cancel();
      else announce('语音播报已开启');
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
    click(['btn-logout', 'drawer-btn-logout'], run(logout));
    on('auth-form', 'submit', (event) => { event.preventDefault(); login(); });
    on('password-form', 'submit', (event) => { event.preventDefault(); changePassword(); });
    click(['btn-add-instance', 'drawer-btn-add-instance'], () => setAddInstance(true));
    click(['btn-close-add-instance', 'btn-cancel-add-instance'], cancelAddInstance);
    on('add-inst-account-type', 'change', updateAddFields);
    on('add-inst-mode', 'change', updateAddFields);
    on('add-instance-form', 'click', (event) => {
      const button = event.target.closest('[data-add-choice] > button');
      if (!button) return;
      $(button.parentElement.dataset.addChoice).value = button.value;
      updateAddFields();
      text('add-instance-error', '');
    });
    on('add-instance-form', 'input', () => text('add-instance-error', ''));
    on('add-inst-auth-url', 'invalid', () => text('add-instance-error', invalidAddAuthUrl));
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
    click(['btn-clear'], clearConsole);
    click(['btn-autoscroll'], () => {
      autoScroll = !autoScroll;
      text('btn-autoscroll', autoScroll ? '滚屏: 开' : '滚屏: 关');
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
        else if (isVisible('about-modal')) closeAbout();
        else if (isVisible('ms-auth-modal')) visible('ms-auth-modal', false);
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
    let theme = 'dark';
    try {
      if (window.localStorage.getItem('gtnh_mc_theme') === 'classic') theme = 'classic';
    } catch (_) {
      // Dark is the default if storage is unavailable.
    }
    setTheme(theme);
    setDrawer(false);
    $('btn-toggle-voice').setAttribute('aria-pressed', 'false');
    $('btn-autoscroll').setAttribute('aria-pressed', 'true');
    activateTab('terminal');
    renderActive();
    bindControls();
    window.setInterval(tickUptime, 1000);
    checkSession().then((valid) => valid && loadInstances()).catch(reportError);
  }

  window.GtnhApp = {
    escapeHtml, renderMcText, apiFetch, apiMutateWithPin, getActiveInstance,
    getActiveTab: () => activeTab,
    setTab, switchMode, showToast, confirmDialog, showTooltip, moveTooltip, hideTooltip,
    updateTabBadges, registerViews
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
