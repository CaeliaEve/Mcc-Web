import {
  $, announce, applyDom, categoryLabel, click, confirmDialog, currencyLabel,
  escapeHtml, finishConfirm, getAssetVersion, getLang, getVoiceEnabled,
  hideTooltip, isConfirmOpen, isVisible, itemName, moveTooltip, on, setDrawer,
  setTheme, setVoiceEnabled, showToast, showTooltip, t, text, visible,
} from '../core/dom.mjs';
import { renderMcText } from '../core/format.mjs';
import {
  apiFetch, apiMutateWithPin, appState, configureApiHooks, finishPin,
  getActiveInstance, instances, isPinDialogOpen, notifyViews, pins,
  registerViews, renderPinBadge, reportError, requestPin, run, submitPin, tabs,
  updateTabBadges,
} from '../core/api.mjs';
import { configureWsHandlers } from '../core/ws.mjs';
import {
  authPrompts, cancelAuth, cancelPassword, changePassword, checkSession,
  configureAuthHooks, copyDeviceCode, login, logout, openAuth, openPassword,
  receiveAuthPrompt, renderAuthPrompt, requireLogin, resetAuthTotpStep,
} from './auth.mjs';
import {
  appendLogs, clearActiveConsole, clearConsole, commandKey,
  logEntriesByInstance, recordInstanceLogs, resetTerminalHistory, scrollConsole,
  sendCommand, terminalState,
} from './terminal.mjs';
import {
  afkMeta, afkStates, getAfkConfig, interactWithBlock, loadAfkConfig, mergeAfk,
  receiveDeviceGui, renderAfkStatus, resetAfkFormState, saveAfk,
} from './afk.mjs';
import {
  isAstroPopoverOpen, isNearbyPopoverOpen, isPlayersPopoverOpen, receiveTelemetry,
  renderTelemetry, setAstroPopover, setNearbyPopover, setPlayersPopover,
  telemetryStates, triggerRespawn,
} from './telemetry.mjs';
import {
  bindAlertsControls, closeAlertForm, closeAlerts, getAlertsState, openAlerts,
  renderAlertChannels, renderAlertHistory, renderAlertsNetwork,
  renderAlertsStatus, updateAlertFormFields,
} from './alerts.mjs';
import {
  bindOpsControls, closeAbout, closeOps, configureOpsHooks, openAbout,
  renderAuditLog, renderOpsAuditInstanceOptions, renderOpsStatus,
} from './ops.mjs';
import {
  bindWaypointsControls, closeWaypoints, configureWaypointsHooks, openWaypoints,
  renderWaypoints,
} from './waypoints.mjs';
import {
  closeTouchActionSheet, configureMobileHooks, initMobileShell, isCoarsePointer,
  isPageVisible, isTouchActionSheetOpen, onVisibilityChange, openTouchActionSheet,
  renderMobileNav, setTabletRailExpanded,
} from './mobile.mjs';
import {
  bindPacketTapControls, closePacketTap, configurePacketTapHooks,
  renderPacketTap,
} from './packet_tap.mjs';
import {
  bindFtbControls, closeFtbModal, ftbStates, receiveFtbStats,
  renderFtbIndicators, renderFtbModal,
} from './ftb.mjs';
import {
  activateTab, addInstance, avatarLoadStates, cancelAddInstance, cancelEditInstance,
  changeLifecycle, closeEditInstance, dismissInstancePing, getEditingInstanceId,
  loadInstances, markAddAutostartTouched, pingActiveInstance, pingStates,
  receiveFleetDigest, receiveStatus, refreshDeletedInstance, renderActive, renderRoster,
  saveEditInstance, selectInstance, setAddInstance, setTab, switchMode,
  testModalServer, tickUptime, updateAddFields, updateEditFields,
} from './roster.mjs';

let initialized = false;

function resetUiOnLogout() {
  closeAlerts();
  closeOps();
  closeWaypoints();
  closePacketTap();
  closeFtbModal();
  closeTouchActionSheet(false);
  setTabletRailExpanded(false);
  setPlayersPopover(false);
  setNearbyPopover(false);
  setAstroPopover(false);
  setAddInstance(false);
  closeEditInstance();
  afkStates.clear();
  telemetryStates.clear();
  ftbStates.clear();
  pingStates.clear();
  avatarLoadStates.clear();
  logEntriesByInstance.clear();
  resetTerminalHistory();
  $('cmd-input').value = '';
  $('password-input').value = '';
  $('toast-stack').replaceChildren();
  $('afk-config-form').reset();
  resetAfkFormState();
  clearConsole();
  activateTab('terminal');
  renderRoster();
  renderActive();
  renderAfkStatus();
  renderTelemetry();
  renderFtbIndicators();
  renderAuthPrompt();
  renderMobileNav();
}

export function refreshLocalizedUi() {
  setTheme(document.documentElement.dataset.theme === 'classic' ? 'classic' : 'dark', false);
  text('btn-toggle-voice', getVoiceEnabled() ? t('voice.on') : t('voice.off'));
  text('btn-autoscroll', terminalState.autoScroll ? t('terminal.autoscroll_on') : t('terminal.autoscroll_off'));
  renderRoster();
  renderActive();
  renderAfkStatus();
  renderTelemetry();
  renderFtbIndicators();
  renderAuthPrompt();
  renderMobileNav();
  if (isVisible('add-instance-modal')) updateAddFields();
  if (isVisible('edit-instance-modal')) {
    const target = instances.get(getEditingInstanceId());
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
  if (isVisible('ftb-modal')) {
    applyDom($('ftb-modal'));
    renderFtbModal();
  }
  notifyViews('onLangChanged', getLang());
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
    const next = !getVoiceEnabled();
    setVoiceEnabled(next);
    text('btn-toggle-voice', next ? t('voice.on') : t('voice.off'));
    $('btn-toggle-voice').setAttribute('aria-pressed', String(next));
    if (!next) window.speechSynthesis.cancel();
    else announce(t('voice.enabled'));
  });
  click(['btn-mobile-drawer'], () => setDrawer(true));
  click(['btn-close-drawer', 'drawer-backdrop'], () => setDrawer(false));
  click(['btn-relogin', 'drawer-btn-auth'], () => { setDrawer(false); openAuth(); });
  click(['btn-close-auth'], cancelAuth);
  click(['btn-auth-totp-back'], () => { resetAuthTotpStep(); text('auth-error', ''); $('password-input').focus(); });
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
  bindFtbControls();
  click(['btn-top-ping', 'btn-ping-instance', 'drawer-btn-ping'], run(pingActiveInstance));
  click(['btn-close-inst-ping'], dismissInstancePing);
  click(['btn-test-add-server'], run(() => testModalServer('add')));
  click(['btn-test-edit-server'], run(() => testModalServer('edit')));
  click(['btn-telemetry-players'], () => setPlayersPopover(!isPlayersPopoverOpen()));
  click(['btn-close-players-popover'], () => setPlayersPopover(false));
  click(['btn-telemetry-nearby'], () => setNearbyPopover(!isNearbyPopoverOpen()));
  click(['btn-close-nearby-popover'], () => setNearbyPopover(false));
  click(['telemetry-astro-badge'], () => setAstroPopover(!isAstroPopoverOpen()));
  click(['btn-close-astro-popover'], () => setAstroPopover(false));
  click(['btn-telemetry-respawn'], run(triggerRespawn));
  document.addEventListener('click', (event) => {
    if (isPlayersPopoverOpen() && !event.target.closest?.('#telemetry-players-popover, #btn-telemetry-players')) {
      setPlayersPopover(false);
    }
    if (isNearbyPopoverOpen() && !event.target.closest?.('#telemetry-nearby-popover, #btn-telemetry-nearby')) {
      setNearbyPopover(false);
    }
    if (isAstroPopoverOpen() && !event.target.closest?.('#telemetry-astro-popover, #telemetry-astro-badge')) {
      setAstroPopover(false);
    }
  });
  click(['btn-logout', 'drawer-btn-logout'], run(logout));
  on('auth-form', 'submit', (event) => { event.preventDefault(); login(); });
  on('password-form', 'submit', (event) => { event.preventDefault(); changePassword(); });
  click(['btn-add-instance', 'drawer-btn-add-instance'], () => setAddInstance(true));
  click(['btn-close-add-instance', 'btn-cancel-add-instance'], cancelAddInstance);
  on('add-inst-account-type', 'change', updateAddFields);
  on('add-inst-mode', 'change', updateAddFields);
  on('add-inst-autostart', 'change', () => { markAddAutostartTouched(); });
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
    const prompt = authPrompts.get(appState.activeId);
    if (!prompt || prompt.kind !== 'device_code') return;
    visible('ms-auth-modal', true);
    $('btn-copy-ms-code').focus();
  });
  click(['btn-close-ms-auth'], () => visible('ms-auth-modal', false));
  click(['btn-copy-ms-code'], run(() => copyDeviceCode()));
  click(['ms-auth-link'], () => { void copyDeviceCode({ silent: true }); });
  click(['btn-dismiss-auth-banner'], () => {
    const prompt = authPrompts.get(appState.activeId);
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
    terminalState.autoScroll = !terminalState.autoScroll;
    text('btn-autoscroll', terminalState.autoScroll ? t('terminal.autoscroll_on') : t('terminal.autoscroll_off'));
    $('btn-autoscroll').setAttribute('aria-pressed', String(terminalState.autoScroll));
    scrollConsole();
  });
  on('cmd-input', 'keydown', commandKey);
  click(['btn-send'], run(() => sendCommand($('cmd-input').value, true)));
  for (const button of $('quick-hotbar').querySelectorAll('.quick-cmd')) {
    button.addEventListener('click', run(() => sendCommand(button.dataset.cmd)));
  }
  click(['cmd-pin-badge'], () => {
    const id = appState.activeId;
    if (!getActiveInstance()?.has_pin) return;
    if (pins.delete(id)) renderPinBadge();
    else requestPin(id);
  });
  on('afk-config-form', 'submit', (event) => { event.preventDefault(); saveAfk().catch(reportError); });
  click(['btn-reload-afk'], run(() => appState.activeId == null ? undefined : loadAfkConfig(appState.activeId)));
  click(['btn-block-interact-now'], run(interactWithBlock));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      const alerts = getAlertsState();
      if (isPinDialogOpen()) finishPin(null);
      else if (isConfirmOpen()) finishConfirm(false);
      else if (isTouchActionSheetOpen()) closeTouchActionSheet();
      else if (isVisible('password-modal')) cancelPassword();
      else if (appState.views?.handleEscape?.()) { event.preventDefault(); return; }
      else if (isVisible('alerts-modal')) {
        if (alerts?.form && alerts.tab === 'channels' && !alerts.busy) closeAlertForm();
        else closeAlerts();
      }
      else if (isVisible('ops-modal')) closeOps();
      else if (isVisible('packet-tap-modal')) closePacketTap();
      else if (isVisible('ftb-modal')) closeFtbModal();
      else if (isVisible('waypoints-modal')) closeWaypoints();
      else if (isVisible('about-modal')) closeAbout();
      else if (isPlayersPopoverOpen()) setPlayersPopover(false);
      else if (isNearbyPopoverOpen()) setNearbyPopover(false);
      else if (isAstroPopoverOpen()) setAstroPopover(false);
      else if (isVisible('ms-auth-modal')) visible('ms-auth-modal', false);
      else if (isVisible('edit-instance-modal')) cancelEditInstance();
      else if (isVisible('add-instance-modal')) cancelAddInstance();
      else if (isVisible('mobile-drawer')) setDrawer(false);
      else if (appState.authenticated && isVisible('auth-modal')) cancelAuth();
      else return;
      event.preventDefault();
    } else if (event.ctrlKey && !event.altKey && event.key.toLowerCase() === 'l') {
      event.preventDefault();
      clearConsole();
    }
  });
  window.addEventListener('resize', () => moveTooltip());
}

export function initApp() {
  if (initialized) return;
  initialized = true;

  configureApiHooks({ onSessionRejected: requireLogin });
  configureAuthHooks({
    loadInstances,
    loadAfkIfLoading: () => {
      if (appState.activeId != null && (afkMeta.loading || !afkMeta.ready)) {
        void loadAfkConfig(appState.activeId);
      }
    },
    onResetUi: resetUiOnLogout,
  });
  configureOpsHooks({ loadInstances });
  configurePacketTapHooks({ onCloseOps: closeOps });
  configureWaypointsHooks({
    getKnownSeed: (id) => telemetryStates.get(id)?.known_seed ?? instances.get(id)?.known_seed ?? null,
  });
  configureMobileHooks({
    setTab,
    openWaypoints,
    openAlerts,
    scrollConsole,
  });
  configureWsHandlers({
    loadInstances,
    selectInstance,
    refreshDeletedInstance,
    receiveStatus,
    clearConsole,
    appendLogs,
    recordInstanceLogs,
    getCachedLogs: (id) => logEntriesByInstance.get(id),
    deleteCachedLogs: (id) => logEntriesByInstance.delete(id),
    mergeAfk,
    renderAfkStatus,
    receiveDeviceGui,
    receiveAuthPrompt,
    receiveTelemetry,
    receiveFtbStats,
    receiveFleetDigest,
  });

  window.GtnhApp = {
    escapeHtml, renderMcText, apiFetch, apiMutateWithPin, getActiveInstance,
    getActiveTab: () => appState.activeTab,
    getAfkConfig,
    setTab, switchMode, showToast, confirmDialog, showTooltip, moveTooltip, hideTooltip,
    updateTabBadges: (badges) => { updateTabBadges(badges); renderMobileNav(); },
    registerViews,
    openTouchActionSheet, closeTouchActionSheet, isCoarsePointer, isPageVisible, onVisibilityChange,
    t, getLang, itemName, currencyLabel, categoryLabel, applyDom,
  };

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
  renderFtbIndicators();
  bindControls();
  initMobileShell();
  window.__MCC_INIT_GTNH__?.(window.GtnhApp);
  if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
    const assetV = getAssetVersion();
    const swUrl = assetV ? `/static/sw.js?v=${encodeURIComponent(assetV)}` : '/static/sw.js';
    navigator.serviceWorker.register(swUrl).catch(() => {});
  }
  window.setInterval(() => {
    if (isPageVisible()) tickUptime();
  }, 1000);
  onVisibilityChange((vis) => { if (vis) tickUptime(); });
  checkSession().then((valid) => valid && loadInstances()).catch(reportError);
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initApp, { once: true });
  else initApp();
}
