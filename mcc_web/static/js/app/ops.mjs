import {
  $, alertBadge, asObject, click, create, getLang, on, setDrawer,
  showToast, t, text, visible,
} from '../core/dom.mjs';
import { errorMessage, isSafeHttpsUrl } from '../core/format.mjs';
import { apiFetch, appState, instances, reportError } from '../core/api.mjs';

const opsTabs = ['backup', 'audit'];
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

export function bindOpsControls() {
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
