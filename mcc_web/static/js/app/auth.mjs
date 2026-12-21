import { $, finishConfirm, hideTooltip, isVisible, setDrawer, showToast, t, text, visible } from '../core/dom.mjs';
import { defaultVerificationUrl, errorMessage, verificationLink, verificationUrl } from '../core/format.mjs';
import { apiFetch, appState, cancelPins, instances, isAdmin, notifyViews, pins, reportError, updateTabBadges } from '../core/api.mjs';
import { closeSocket, connectSocket, lastLogSeqByInstance } from '../core/ws.mjs';

export const authPrompts = new Map();

let authFocus = null;
let passwordFocus = null;
let pendingMfaToken = null;

const authHooks = {
  loadInstances: null,
  loadAfkIfLoading: null,
  onResetUi: null,
};

export function configureAuthHooks(hooks) {
  Object.assign(authHooks, hooks);
}

function applyPrincipal(result) {
  const user = result?.user;
  const role = user?.role || result?.role || 'admin';
  const username = user?.username || result?.username || 'admin';
  appState.role = role;
  appState.username = username;
  appState.totpEnabled = Boolean(user?.totp_enabled);
  appState.multiUser = Boolean(result?.multi_user);
  const badge = $('top-role-badge');
  if (badge) {
    const showBadge = appState.authenticated && (role !== 'admin' || username !== 'admin');
    visible('top-role-badge', showBadge);
    if (showBadge) {
      text('top-role-badge', `${username} · ${role.toUpperCase()}`);
      badge.className = `mc-badge ${role === 'viewer' ? 'is-muted' : role === 'operator' ? 'is-gold' : 'is-emerald'}`;
    }
  }
}

export function setAuthenticated(signedIn, result) {
  appState.authenticated = signedIn;
  if (signedIn && result && (result.user || result.role)) {
    applyPrincipal(result);
  } else if (!signedIn) {
    applyPrincipal({ role: 'admin', username: 'admin', multi_user: false });
  }
  const admin = signedIn && isAdmin();
  $('btn-change-password').disabled = !signedIn;
  $('drawer-btn-change-password').disabled = !signedIn;
  $('btn-open-alerts').disabled = !admin;
  $('drawer-btn-alerts').disabled = !admin;
  $('btn-open-ops').disabled = !signedIn;
  $('drawer-btn-ops').disabled = !signedIn;
  $('btn-open-ftb').disabled = !signedIn;
  $('drawer-btn-ftb').disabled = !signedIn;
  $('btn-open-waypoints').disabled = !signedIn;
  $('drawer-btn-waypoints').disabled = !signedIn;
  $('btn-open-packet-tap').disabled = !signedIn;
  $('drawer-btn-packet-tap').disabled = !signedIn;
  visible('btn-add-instance', admin);
  visible('drawer-btn-add-instance', admin);
  visible('password-warning-banner', signedIn && result?.must_change_password === true);
}

export async function checkSession() {
  const version = appState.sessionVersion;
  const result = await apiFetch('/api/auth/check');
  if (version !== appState.sessionVersion) return false;
  let profile = result;
  if (result?.authenticated === true) {
    try {
      const me = await apiFetch('/api/auth/me', { loginOnUnauthorized: false });
      if (version !== appState.sessionVersion) return false;
      if (me?.authenticated) profile = { ...result, ...me };
    } catch (_) {
      // Fallback gracefully to basic check response.
    }
  }
  setAuthenticated(result?.authenticated === true, profile);
  return appState.authenticated;
}

export function renewSession(result) {
  appState.sessionVersion += 1;
  setAuthenticated(true, result);
  closeSocket();
  connectSocket();
  authHooks.loadAfkIfLoading?.();
}

export function resetAuthTotpStep() {
  pendingMfaToken = null;
  visible('auth-credentials-step', true);
  visible('auth-totp-step', false);
  visible('btn-auth-totp-back', false);
  const pw = $('password-input');
  const totp = $('auth-totp-input');
  if (pw) pw.disabled = false;
  if (totp) {
    totp.value = '';
    totp.disabled = true;
    totp.required = false;
  }
  text('btn-login', t('auth.submit'));
}

export function openAuth() {
  const authenticated = appState.authenticated;
  if (!isVisible('auth-modal') || !authenticated) authFocus = authenticated ? document.activeElement : null;
  resetAuthTotpStep();
  text('auth-error', '');
  visible('btn-close-auth', authenticated);
  visible('auth-modal', true);
  $('password-input').focus();
}

export function closeAuth() {
  resetAuthTotpStep();
  visible('auth-modal', false);
  $('auth-form').reset();
  text('auth-error', '');
  authFocus?.focus();
  authFocus = null;
}

export function cancelAuth() {
  if (appState.authenticated && !$('btn-login').disabled) closeAuth();
}

export function openPassword() {
  if (!appState.authenticated) return;
  setDrawer(false);
  passwordFocus = document.activeElement;
  text('password-error', '');
  visible('password-modal', true);
  $('current-password').focus();
}

export function closePassword() {
  visible('password-modal', false);
  $('password-form').reset();
  text('password-error', '');
  if (appState.authenticated && passwordFocus) {
    passwordFocus.focus();
    if (document.activeElement !== passwordFocus) $('btn-change-password').focus();
  }
  passwordFocus = null;
}

export function cancelPassword() {
  if (!$('btn-save-password').disabled) closePassword();
}

export function requireLogin() {
  setAuthenticated(false);
  appState.sessionVersion += 1;
  closeSocket();
  closePassword();
  pins.clear();
  cancelPins();
  finishConfirm(false);
  visible('ms-auth-modal', false);
  hideTooltip();
  setDrawer(false);
  instances.clear();
  authPrompts.clear();
  lastLogSeqByInstance.clear();
  $('cmd-input').value = '';
  $('password-input').value = '';
  $('toast-stack').replaceChildren();
  $('afk-config-form').reset();
  appState.activeId = null;
  updateTabBadges({ inv: 0, quests: 0, vendingOpen: false });
  authHooks.onResetUi?.();
  renderAuthPrompt();
  notifyViews('onInstanceChanged', null);
  openAuth();
}

export async function login() {
  const username = $('auth-username');
  const password = $('password-input');
  const totpInput = $('auth-totp-input');
  const submit = $('btn-login');
  if (submit.disabled) return;
  submit.disabled = $('btn-close-auth').disabled = true;
  text('auth-error', '');
  try {
    let result;
    if (pendingMfaToken) {
      result = await apiFetch('/api/auth/totp', {
        method: 'POST',
        body: { mfa_token: pendingMfaToken, code: totpInput.value.trim() },
        loginOnUnauthorized: false,
      });
    } else {
      const cleanUser = username?.value?.trim() || undefined;
      result = await apiFetch('/api/auth', {
        method: 'POST',
        body: { password: password.value, username: cleanUser },
        loginOnUnauthorized: false,
      });
      if (result?.mfa_required && result?.mfa_token) {
        pendingMfaToken = result.mfa_token;
        visible('auth-credentials-step', false);
        visible('auth-totp-step', true);
        visible('btn-auth-totp-back', true);
        password.disabled = true;
        totpInput.disabled = false;
        totpInput.required = true;
        totpInput.value = '';
        text('btn-login', t('auth.totp_submit'));
        totpInput.focus();
        return;
      }
    }
    closeAuth();
    renewSession(result);
    await authHooks.loadInstances?.();
  } catch (error) {
    if (isVisible('auth-modal')) {
      text('auth-error', errorMessage(error));
      if (pendingMfaToken) totpInput.focus();
      else password.focus();
    } else {
      reportError(error);
    }
  } finally {
    if (!pendingMfaToken) password.value = '';
    submit.disabled = $('btn-close-auth').disabled = false;
  }
}

export async function changePassword() {
  const submit = $('btn-save-password');
  if (!appState.authenticated || submit.disabled) return;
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
  const version = appState.sessionVersion;
  const attempt = { sessionRejected: false };
  appState.passwordChange = attempt;
  submit.disabled = $('btn-close-password').disabled = true;
  text('password-error', '');
  try {
    const result = await apiFetch('/api/auth/password', {
      method: 'POST', body: { current_password: current.value, new_password: newPassword },
      loginOnUnauthorized: false,
    });
    if (version !== appState.sessionVersion) return;
    appState.passwordChange = null;
    renewSession(result);
    closePassword();
    showToast('success', t('pw.saved'));
  } catch (error) {
    appState.passwordChange = null;
    if (version !== appState.sessionVersion) return;
    // A 401 here can also mean the current password was mistyped.
    if (error?.status === 401 || attempt.sessionRejected) await checkSession().catch(reportError);
    if (version !== appState.sessionVersion || !appState.authenticated) return;
    connectSocket();
    text('password-error', errorMessage(error));
    current.value = '';
    current.focus();
  } finally {
    appState.passwordChange = null;
    submit.disabled = $('btn-close-password').disabled = false;
  }
}

export async function logout() {
  const version = appState.sessionVersion;
  await apiFetch('/api/auth/logout', { method: 'POST' });
  if (version === appState.sessionVersion) requireLogin();
}

export function maybeOpenMsAuthModal(id) {
  const prompt = authPrompts.get(id);
  if (!prompt || prompt.kind !== 'device_code' || prompt.opened || prompt.dismissed) return false;
  if (id !== appState.activeId || isVisible('auth-modal') || isVisible('password-modal')) return false;
  prompt.opened = true;
  renderAuthPrompt();
  visible('ms-auth-modal', true);
  $('ms-auth-link')?.focus?.();
  return true;
}

export function receiveAuthPrompt(id, data, autoOpen = true) {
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
      opened: false,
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
        opened: !isNewCode && Boolean(previous?.opened),
      });
      if (autoOpen && maybeOpenMsAuthModal(id)) return;
    }
  }
  if (id === appState.activeId) renderAuthPrompt();
}

export function renderAuthPrompt() {
  const prompt = authPrompts.get(appState.activeId);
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

export async function copyDeviceCode({ silent = false } = {}) {
  const prompt = authPrompts.get(appState.activeId);
  if (!prompt || !prompt.code) return;
  try {
    await navigator.clipboard.writeText(prompt.code);
    if (authPrompts.get(appState.activeId) === prompt) text('ms-auth-status', t('ms.copied'));
  } catch (_) {
    if (silent || authPrompts.get(appState.activeId) !== prompt) return;
    const range = document.createRange();
    range.selectNodeContents($('ms-auth-code'));
    const selection = window.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);
    text('ms-auth-status', t('ms.copy_manual'));
  }
}
