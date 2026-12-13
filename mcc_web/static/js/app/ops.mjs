import {
  $, alertBadge, asObject, click, confirmDialog, create, getLang, on, setDrawer,
  showToast, t, text, visible,
} from '../core/dom.mjs';
import { errorMessage, isSafeHttpsUrl } from '../core/format.mjs';
import { apiFetch, appState, instances, isAdmin, reportError } from '../core/api.mjs';

const opsTabs = ['backup', 'audit', 'security', 'users'];
const GITHUB_REPO = 'CaeliaEve/Mcc-Web';
const DEFAULT_CONTRIBUTORS = [
  {
    login: 'CaeliaEve',
    html_url: 'https://github.com/CaeliaEve',
    avatar_url: 'https://github.com/CaeliaEve.png?size=64',
  },
];

let aboutFocus = null;
let contributorsLoaded = false;
let contributorsLoading = false;
let ops = null;
const opsHooks = { loadInstances: null };

export function configureOpsHooks(hooks) {
  Object.assign(opsHooks, hooks);
}

export function renderContributors(list) {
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

export async function loadContributors() {
  if (contributorsLoaded || contributorsLoading) return;
  contributorsLoading = true;
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = controller ? window.setTimeout(() => controller.abort(), 4000) : null;
  try {
    const response = await fetch(
      `https://api.github.com/repos/${GITHUB_REPO}/contributors?per_page=12`,
      {
        headers: { Accept: 'application/vnd.github+json' },
        signal: controller ? controller.signal : undefined,
      },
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

export function openAbout() {
  setDrawer(false);
  aboutFocus = document.activeElement;
  if (!contributorsLoaded) renderContributors(DEFAULT_CONTRIBUTORS);
  visible('about-modal', true);
  $('btn-close-about')?.focus();
  loadContributors();
}

export function closeAbout() {
  visible('about-modal', false);
  aboutFocus?.focus();
  aboutFocus = null;
}

export function openOps() {
  if (!appState.authenticated || ops) return;
  setDrawer(false);
  const admin = isAdmin();
  ops = {
    focus: document.activeElement, tab: admin ? 'backup' : 'security', busy: false,
    entries: [], users: [], totp: null, status: null,
  };
  $('ops-import-form').reset();
  $('ops-export-secrets').checked = false;
  $('ops-export-passphrase').value = '';
  $('ops-totp-enable-form')?.reset();
  $('ops-totp-disable-form')?.reset();
  $('ops-user-create-form')?.reset();
  visible('ops-totp-enable-form', false);
  visible('ops-totp-recovery-box', false);
  text('ops-import-error', '');
  visible('btn-ops-tab-backup', admin);
  visible('btn-ops-tab-audit', admin);
  visible('btn-ops-tab-users', admin);
  updateOpsExportFields();
  renderOpsAuditInstanceOptions();
  setOpsSubTab(admin ? 'backup' : 'security');
  visible('ops-modal', true);
  $('btn-close-ops').focus();
  void loadTotpStatus();
  if (admin) {
    void loadUsers();
    return loadAuditLog();
  }
  return undefined;
}

export function closeOps() {
  if (!ops) return;
  const { focus } = ops;
  visible('ops-modal', false);
  $('ops-import-form').reset();
  $('ops-export-passphrase').value = '';
  text('ops-import-error', '');
  ops = null;
  renderOpsStatus();
  renderAuditLog();
  if (appState.authenticated) focus?.focus();
}

export function setOpsSubTab(tab) {
  if (!ops || !opsTabs.includes(tab)) return;
  if (!isAdmin() && tab !== 'security') tab = 'security';
  ops.tab = tab;
  for (const name of opsTabs) {
    const selected = name === tab;
    const button = $(`btn-ops-tab-${name}`);
    if (!button) continue;
    button.classList.toggle('is-active', selected);
    button.setAttribute('aria-selected', String(selected));
    button.tabIndex = selected ? 0 : -1;
    visible(`ops-panel-${name}`, selected);
  }
  if (tab === 'audit') void loadAuditLog();
  else if (tab === 'security') void loadTotpStatus();
  else if (tab === 'users') void loadUsers();
}

export function renderOpsStatus() {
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

export function updateOpsExportFields() {
  const includeSecrets = $('ops-export-secrets').checked;
  visible('ops-export-passphrase-wrap', includeSecrets);
  $('ops-export-passphrase').disabled = !includeSecrets;
  $('ops-export-passphrase').required = includeSecrets;
  if (!includeSecrets) $('ops-export-passphrase').value = '';
}

export function renderOpsAuditInstanceOptions() {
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

export async function exportBackup() {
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

export async function importBackup() {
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
    await opsHooks.loadInstances?.().catch(reportError);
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

export async function loadAuditLog() {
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
  } catch (_) {
    if (ops === state && state.tab === 'audit') {
      setOpsStatus('ops.audit_load_failed', 'error');
    }
  }
}

export function renderAuditLog() {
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

export function renderTotpPanel() {
  const info = ops?.totp;
  const enabled = Boolean(info?.enabled);
  const badge = $('ops-totp-badge');
  if (badge) {
    text('ops-totp-badge', enabled
      ? t('sec.totp_enabled', { remaining: info?.recovery_codes_remaining ?? 0 })
      : t('sec.totp_disabled'));
    badge.className = `mc-badge ${enabled ? 'is-emerald' : 'is-muted'}`;
  }
  visible('ops-totp-start-wrap', !enabled);
  visible('ops-totp-disable-form', enabled);
  if (enabled) visible('ops-totp-enable-form', false);
}

export async function loadTotpStatus() {
  const state = ops;
  if (!state) return;
  try {
    const data = await apiFetch('/api/auth/totp/status');
    if (ops !== state) return;
    state.totp = data;
    appState.totpEnabled = Boolean(data?.enabled);
    renderTotpPanel();
  } catch (_) {
    // Keep current panel state quietly.
  }
}

function mountQrSvg(container, svgMarkup) {
  if (!container || typeof DOMParser === 'undefined') return;
  const parsed = new DOMParser().parseFromString(String(svgMarkup || ''), 'image/svg+xml');
  const svgNode = parsed.documentElement;
  if (svgNode && svgNode.tagName.toLowerCase() === 'svg') {
    container.replaceChildren(document.importNode(svgNode, true));
  }
}

export async function startTotpSetup() {
  const state = ops;
  if (!state || state.busy) return;
  state.busy = true;
  $('btn-ops-totp-setup').disabled = true;
  try {
    const setup = await apiFetch('/api/auth/totp/setup', { method: 'POST', body: {} });
    if (ops !== state) return;
    mountQrSvg($('ops-totp-qr'), setup?.qr_svg);
    text('ops-totp-secret', setup?.secret || '—');
    $('ops-totp-enable-form').reset();
    visible('ops-totp-enable-form', true);
    visible('ops-totp-recovery-box', false);
    $('ops-totp-enable-password').focus();
  } catch (error) {
    if (ops === state) setOpsStatus(null, 'error', null, error?.data?.error || errorMessage(error));
  } finally {
    if (ops === state) {
      state.busy = false;
      $('btn-ops-totp-setup').disabled = false;
    }
  }
}

export async function confirmTotpEnable() {
  const state = ops;
  if (!state || state.busy) return;
  state.busy = true;
  $('btn-ops-totp-enable').disabled = true;
  try {
    const res = await apiFetch('/api/auth/totp/enable', {
      method: 'POST',
      body: {
        password: $('ops-totp-enable-password').value,
        code: $('ops-totp-enable-code').value.trim(),
      },
      loginOnUnauthorized: false,
    });
    if (ops !== state) return;
    const codes = Array.isArray(res?.recovery_codes) ? res.recovery_codes : [];
    $('ops-totp-recovery-list').replaceChildren(
      ...codes.map((code) => create('code', 'mc-recovery-code', String(code))),
    );
    visible('ops-totp-recovery-box', codes.length > 0);
    $('ops-totp-enable-form').reset();
    setOpsStatus('sec.totp_enabled_toast', 'success');
    showToast('success', t('sec.totp_enabled_toast'));
    await loadTotpStatus();
  } catch (error) {
    if (ops === state) setOpsStatus(null, 'error', null, error?.data?.error || errorMessage(error));
  } finally {
    if (ops === state) {
      state.busy = false;
      $('btn-ops-totp-enable').disabled = false;
    }
  }
}

export async function disableTotp() {
  const state = ops;
  if (!state || state.busy) return;
  state.busy = true;
  $('btn-ops-totp-disable').disabled = true;
  try {
    await apiFetch('/api/auth/totp/disable', {
      method: 'POST',
      body: {
        password: $('ops-totp-disable-password').value,
        code: $('ops-totp-disable-code').value.trim(),
      },
      loginOnUnauthorized: false,
    });
    if (ops !== state) return;
    $('ops-totp-disable-form').reset();
    visible('ops-totp-recovery-box', false);
    setOpsStatus('sec.totp_disabled_toast', 'success');
    showToast('success', t('sec.totp_disabled_toast'));
    await loadTotpStatus();
  } catch (error) {
    if (ops === state) setOpsStatus(null, 'error', null, error?.data?.error || errorMessage(error));
  } finally {
    if (ops === state) {
      state.busy = false;
      $('btn-ops-totp-disable').disabled = false;
    }
  }
}

export async function loadUsers() {
  const state = ops;
  if (!state || !isAdmin()) return;
  try {
    const data = await apiFetch('/api/users');
    if (ops !== state) return;
    state.users = Array.isArray(data?.users) ? data.users : [];
    renderUsers();
  } catch (_) {
    // Ignore when non-admin or unavailable.
  }
}

export function renderUsers() {
  const users = ops?.users ?? [];
  const rows = users.map((user) => {
    const row = create('li', 'mc-user-row');
    const meta = create('div', 'mc-user-meta');
    const roleTone = user.role === 'admin' ? 'emerald' : user.role === 'operator' ? 'gold' : 'muted';
    const scopeText = (!user.allowed_instances?.length || user.allowed_instances.includes('*'))
      ? t('rbac.scope_all')
      : user.allowed_instances.join(', ');
    meta.append(
      create('strong', '', user.username),
      alertBadge(user.role.toUpperCase(), roleTone),
      alertBadge(scopeText, 'muted'),
    );
    if (user.totp_enabled) meta.append(alertBadge(t('rbac.totp_badge'), 'emerald'));
    if (user.disabled) meta.append(alertBadge(t('rbac.disabled_badge'), 'redstone'));

    const actions = create('div', 'mc-user-actions');
    const toggleBtn = create('button', 'mc-btn mc-btn-sm', t(user.disabled ? 'rbac.enable' : 'rbac.disable'));
    toggleBtn.type = 'button';
    toggleBtn.addEventListener('click', () => void toggleUserDisabled(user));
    const delBtn = create('button', 'mc-btn mc-btn-danger mc-btn-sm', t('common.delete'));
    delBtn.type = 'button';
    delBtn.addEventListener('click', () => void deleteUser(user));
    actions.append(toggleBtn, delBtn);

    row.append(meta, actions);
    return row;
  });
  $('ops-users-list').replaceChildren(...rows);
  text('ops-users-count', String(users.length));
  visible('ops-users-empty', Boolean(ops && !users.length));
}

export async function createUser() {
  const state = ops;
  if (!state || state.busy || !isAdmin()) return;
  const username = $('ops-user-username').value.trim();
  const password = $('ops-user-password').value;
  const role = $('ops-user-role').value;
  const rawScope = $('ops-user-instances').value.trim();
  const allowed_instances = !rawScope || rawScope === '*'
    ? ['*']
    : rawScope.split(',').map((s) => s.trim()).filter(Boolean);
  state.busy = true;
  $('btn-ops-user-create').disabled = true;
  try {
    await apiFetch('/api/users', {
      method: 'POST',
      body: { username, password, role, allowed_instances },
    });
    if (ops !== state) return;
    $('ops-user-create-form').reset();
    $('ops-user-instances').value = '*';
    setOpsStatus('rbac.user_created', 'success', { name: username });
    showToast('success', t('rbac.user_created', { name: username }));
    await loadUsers();
  } catch (error) {
    if (ops === state) setOpsStatus(null, 'error', null, error?.data?.error || errorMessage(error));
  } finally {
    if (ops === state) {
      state.busy = false;
      $('btn-ops-user-create').disabled = false;
    }
  }
}

export async function toggleUserDisabled(user) {
  const state = ops;
  if (!state || state.busy || !isAdmin()) return;
  try {
    await apiFetch(`/api/users/${encodeURIComponent(user.id)}`, {
      method: 'PATCH',
      body: { disabled: !user.disabled },
    });
    if (ops !== state) return;
    showToast('success', t('rbac.user_updated', { name: user.username }));
    await loadUsers();
  } catch (error) {
    if (ops === state) setOpsStatus(null, 'error', null, error?.data?.error || errorMessage(error));
  }
}

export async function deleteUser(user) {
  const state = ops;
  if (!state || state.busy || !isAdmin()) return;
  const ok = await confirmDialog(t('common.delete'), t('rbac.delete_confirm', { name: user.username }));
  if (!ok || ops !== state) return;
  try {
    await apiFetch(`/api/users/${encodeURIComponent(user.id)}`, { method: 'DELETE' });
    if (ops !== state) return;
    showToast('success', t('rbac.user_deleted', { name: user.username }));
    await loadUsers();
  } catch (error) {
    if (ops === state) setOpsStatus(null, 'error', null, error?.data?.error || errorMessage(error));
  }
}

export function bindOpsControls() {
  click(['btn-open-ops', 'drawer-btn-ops'], openOps);
  click(['btn-close-ops'], closeOps);
  for (const tab of opsTabs) click([`btn-ops-tab-${tab}`], () => setOpsSubTab(tab));
  on('ops-tabs', 'keydown', (event) => {
    if (!ops || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const available = isAdmin() ? opsTabs : ['security'];
    event.preventDefault();
    const idx = available.indexOf(ops.tab);
    const next = event.key === 'Home' ? available[0]
      : event.key === 'End' ? available.at(-1)
      : available[(idx + available.length + (event.key === 'ArrowRight' ? 1 : -1)) % available.length];
    setOpsSubTab(next);
    $(`btn-ops-tab-${next}`)?.focus();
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
  click(['btn-ops-totp-setup'], () => startTotpSetup().catch(reportError));
  on('ops-totp-enable-form', 'submit', (event) => { event.preventDefault(); confirmTotpEnable().catch(reportError); });
  on('ops-totp-disable-form', 'submit', (event) => { event.preventDefault(); disableTotp().catch(reportError); });
  on('ops-user-create-form', 'submit', (event) => { event.preventDefault(); createUser().catch(reportError); });
}
