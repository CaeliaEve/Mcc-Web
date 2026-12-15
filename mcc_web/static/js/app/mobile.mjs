import { $, create, isVisible, setDrawer, t, text, visible } from '../core/dom.mjs';
import { appState, getActiveInstance } from '../core/api.mjs';

let lastQuestTab = 'quests-2d';
let tabletRailExpanded = false;
let touchActionFocus = null;
const visibilityListeners = new Set();

const mobileHooks = {
  setTab: null,
  openWaypoints: null,
  openAlerts: null,
  scrollConsole: null,
};

export function configureMobileHooks(hooks) {
  Object.assign(mobileHooks, hooks);
}

export function isPageVisible() {
  return typeof document === 'undefined' ? true : !document.hidden;
}

export function onVisibilityChange(callback) {
  visibilityListeners.add(callback);
  return () => visibilityListeners.delete(callback);
}

export function isCoarsePointer() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia('(pointer: coarse)').matches;
}

export function getMobileSlots(mode) {
  if (mode === 'gtnh_interactive') {
    return [
      { key: 'terminal', icon: '>_', labelKey: 'nav.m_terminal', kind: 'tab', tab: 'terminal' },
      { key: 'inventory', icon: '▦', labelKey: 'nav.m_inventory', kind: 'tab', tab: 'inventory' },
      { key: 'quests', icon: '◆', labelKey: 'nav.m_quests', kind: 'quests' },
      { key: 'vending', icon: '◎', labelKey: 'nav.m_vending', kind: 'tab', tab: 'vending' },
      { key: 'more', icon: '≡', labelKey: 'nav.m_more', kind: 'more' },
    ];
  }
  return [
    { key: 'terminal', icon: '>_', labelKey: 'nav.m_terminal', kind: 'tab', tab: 'terminal' },
    { key: 'afk', icon: '⚡', labelKey: 'nav.m_afk', kind: 'tab', tab: 'afk' },
    { key: 'waypoints', icon: '⚑', labelKey: 'nav.m_waypoints', kind: 'waypoints' },
    { key: 'alerts', icon: '🔔', labelKey: 'nav.m_alerts', kind: 'alerts' },
    { key: 'more', icon: '≡', labelKey: 'nav.m_more', kind: 'more' },
  ];
}

export function renderMobileNav() {
  const nav = $('mobile-bottom-nav');
  if (!nav) return;
  const active = getActiveInstance();
  const mode = active?.mode === 'gtnh_interactive' ? 'gtnh_interactive' : 'afk';
  const currentTab = appState.activeTab || 'terminal';
  if (currentTab === 'quests' || currentTab === 'quests-2d') lastQuestTab = currentTab;

  const slots = getMobileSlots(mode);
  const readText = (id) => String($(id)?.textContent ?? '').trim();
  const badgeValues = {
    terminal: readText('console-line-count'),
    afk: readText('tab-badge-afk'),
    inventory: readText('tab-badge-inv'),
    quests: readText('tab-badge-quests'),
    vending: $('tab-dot-vending') && !$('tab-dot-vending').hidden && !$('tab-dot-vending').classList.contains('hidden') ? '●' : '',
  };

  slots.forEach((slot, index) => {
    const btn = $(`mnav-slot-${index}`);
    if (!btn) return;
    btn.dataset.mnavKey = slot.key;
    const isActive = (slot.kind === 'tab' && currentTab === slot.tab)
      || (slot.kind === 'quests' && (currentTab === 'quests' || currentTab === 'quests-2d'))
      || (slot.kind === 'more' && isVisible('mobile-drawer'));
    btn.classList.toggle('is-active', isActive);
    btn.setAttribute('aria-current', isActive ? 'page' : 'false');
    const iconEl = btn.querySelector?.('.mc-mnav-icon');
    const labelEl = btn.querySelector?.('.mc-mnav-label');
    const badgeEl = btn.querySelector?.('.mc-mnav-badge');
    if (iconEl) iconEl.textContent = slot.icon;
    if (labelEl) {
      labelEl.dataset.i18n = slot.labelKey;
      labelEl.textContent = t(slot.labelKey);
    }
    if (badgeEl) {
      const val = badgeValues[slot.key] || '';
      const showBadge = Boolean(val && val !== '0');
      badgeEl.textContent = val;
      badgeEl.hidden = !showBadge;
      badgeEl.classList.toggle('hidden', !showBadge);
    }
  });

  const questSwitch = $('mobile-quests-switch');
  if (questSwitch) {
    const showSwitch = mode === 'gtnh_interactive' && (currentTab === 'quests' || currentTab === 'quests-2d');
    visible('mobile-quests-switch', showSwitch);
    $('btn-mobile-quests-1d')?.classList.toggle('is-active', currentTab === 'quests');
    $('btn-mobile-quests-2d')?.classList.toggle('is-active', currentTab === 'quests-2d');
  }
}

export function setTabletRailExpanded(expanded) {
  tabletRailExpanded = Boolean(expanded);
  document.body?.classList.toggle('is-tablet-rail-expanded', tabletRailExpanded);
  const toggle = $('btn-tablet-rail-toggle');
  if (toggle) {
    toggle.setAttribute('aria-expanded', String(tabletRailExpanded));
    toggle.textContent = tabletRailExpanded ? '«' : '»';
    const labelKey = tabletRailExpanded ? 'nav.rail_collapse' : 'nav.rail_expand';
    toggle.setAttribute('aria-label', t(labelKey));
    toggle.title = t(labelKey);
  }
}

export function isTouchActionSheetOpen() {
  return Boolean($('touch-action-sheet') && isVisible('touch-action-sheet'));
}

export function openTouchActionSheet({ title, actions = [] } = {}) {
  const sheet = $('touch-action-sheet');
  const list = $('touch-action-list');
  if (!sheet || !list) return;
  touchActionFocus = document.activeElement;
  text('touch-action-title', title || t('touch.sheet_title'));
  const buttons = actions.map((item) => {
    const cls = `mc-btn mc-touch-action-btn${item.danger ? ' mc-btn-danger' : item.primary ? ' mc-btn-primary' : ''}`;
    const btn = create('button', cls, item.label);
    btn.type = 'button';
    btn.disabled = Boolean(item.disabled);
    btn.addEventListener('click', () => {
      closeTouchActionSheet(false);
      item.onSelect?.();
    });
    return btn;
  });
  list.replaceChildren(...buttons);
  visible('touch-action-sheet', true);
  (buttons.find((b) => !b.disabled) || $('btn-close-touch-action'))?.focus();
}

export function closeTouchActionSheet(restoreFocus = true) {
  if (!isTouchActionSheetOpen()) return;
  visible('touch-action-sheet', false);
  $('touch-action-list')?.replaceChildren();
  if (restoreFocus) touchActionFocus?.focus?.();
  touchActionFocus = null;
}

export function computeKeyboardInset(innerHeight, vvHeight, vvOffsetTop = 0) {
  const inset = Math.round((Number(innerHeight) || 0) - ((Number(vvHeight) || 0) + (Number(vvOffsetTop) || 0)));
  return Math.max(0, inset);
}

function initVisualViewport() {
  if (typeof window === 'undefined' || !window.visualViewport) return;
  const vv = window.visualViewport;
  const syncViewport = () => {
    const kb = computeKeyboardInset(window.innerHeight, vv.height, vv.offsetTop);
    const open = kb > 100;
    document.documentElement.style.setProperty('--vv-bottom', `${open ? kb : 0}px`);
    document.documentElement.classList.toggle('is-keyboard-open', open);
    if (open && appState.activeTab === 'terminal') {
      mobileHooks.scrollConsole?.();
    }
  };
  vv.addEventListener('resize', syncViewport);
  vv.addEventListener('scroll', syncViewport);
  window.addEventListener('orientationchange', () => window.setTimeout(syncViewport, 120));
  syncViewport();
}

function initSheetSwipeDismiss() {
  const closeMap = {
    'touch-action-sheet': () => closeTouchActionSheet(),
    'add-instance-modal': () => $('btn-close-add-instance')?.click(),
    'edit-instance-modal': () => $('btn-close-edit-instance')?.click(),
    'alerts-modal': () => $('btn-close-alerts')?.click(),
    'ops-modal': () => $('btn-close-ops')?.click(),
    'waypoints-modal': () => $('btn-close-waypoints')?.click(),
    'packet-tap-modal': () => $('btn-close-packet-tap')?.click(),
    'ftb-modal': () => $('btn-close-ftb')?.click(),
    'about-modal': () => $('btn-close-about')?.click(),
    'password-modal': () => $('btn-close-password')?.click(),
    'ms-auth-modal': () => $('btn-close-ms-auth')?.click(),
  };
  let drag = null;
  document.addEventListener('pointerdown', (event) => {
    if (window.innerWidth >= 768 || event.button !== 0) return;
    const trigger = event.target.closest?.('.mc-sheet-handle, .mc-modal > .mc-panel-header');
    if (!trigger) return;
    const backdrop = trigger.closest('.mc-modal-backdrop');
    if (!backdrop || !Object.hasOwn(closeMap, backdrop.id)) return;
    const modal = backdrop.querySelector('.mc-modal');
    if (!modal || modal.scrollTop > 2) return;
    drag = { id: event.pointerId, y0: event.clientY, backdropId: backdrop.id, modal };
  });
  document.addEventListener('pointermove', (event) => {
    if (!drag || event.pointerId !== drag.id) return;
    const dy = Math.max(0, event.clientY - drag.y0);
    if (dy > 4) drag.modal.style.transform = `translate3d(0, ${Math.min(dy, 220)}px, 0)`;
  });
  const endDrag = (event) => {
    if (!drag || event.pointerId !== drag.id) return;
    const dy = event.clientY - drag.y0;
    const { modal, backdropId } = drag;
    drag = null;
    modal.style.transform = '';
    if (dy >= 72) closeMap[backdropId]?.();
  };
  document.addEventListener('pointerup', endDrag);
  document.addEventListener('pointercancel', endDrag);
}

export function initMobileShell() {
  const nav = $('mobile-bottom-nav');
  if (nav) {
    nav.addEventListener('click', (event) => {
      const btn = event.target.closest('button[data-mnav-slot]');
      if (!btn) return;
      const mode = getActiveInstance()?.mode === 'gtnh_interactive' ? 'gtnh_interactive' : 'afk';
      const slot = getMobileSlots(mode)[Number(btn.dataset.mnavSlot)];
      if (!slot) return;
      if (slot.kind === 'tab') {
        setDrawer(false);
        void mobileHooks.setTab?.(slot.tab);
      } else if (slot.kind === 'quests') {
        setDrawer(false);
        void mobileHooks.setTab?.(lastQuestTab);
      } else if (slot.kind === 'waypoints') {
        setDrawer(false);
        mobileHooks.openWaypoints?.();
      } else if (slot.kind === 'alerts') {
        setDrawer(false);
        mobileHooks.openAlerts?.();
      } else if (slot.kind === 'more') {
        setDrawer(!isVisible('mobile-drawer'));
      }
      renderMobileNav();
    });
  }

  $('btn-mobile-quests-1d')?.addEventListener('click', () => void mobileHooks.setTab?.('quests'));
  $('btn-mobile-quests-2d')?.addEventListener('click', () => void mobileHooks.setTab?.('quests-2d'));
  $('btn-tablet-rail-toggle')?.addEventListener('click', () => setTabletRailExpanded(!tabletRailExpanded));
  $('btn-close-touch-action')?.addEventListener('click', () => closeTouchActionSheet());
  $('touch-action-sheet')?.addEventListener('click', (event) => {
    if (event.target === $('touch-action-sheet')) closeTouchActionSheet();
  });

  document.addEventListener('click', (event) => {
    if (tabletRailExpanded && !event.target.closest?.('#desktop-sidebar')) {
      setTabletRailExpanded(false);
    }
  });

  document.addEventListener('visibilitychange', () => {
    const visibleNow = !document.hidden;
    for (const cb of visibilityListeners) {
      try {
        cb(visibleNow);
      } catch (_) {
        // Keep other visibility listeners running.
      }
    }
  });

  initVisualViewport();
  initSheetSwipeDismiss();
  renderMobileNav();
}
