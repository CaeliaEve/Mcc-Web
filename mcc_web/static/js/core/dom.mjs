import { escapeHtml, escape, renderMcFormattedLine } from './format.mjs';

export { escapeHtml, escape };

export const $ = (id) => document.getElementById(id);

export function html(markup) {
  const tpl = document.createElement('template');
  tpl.innerHTML = String(markup ?? '').trim();
  return tpl.content;
}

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

const i18nRef = () => (typeof window !== 'undefined' ? (window.MCC_I18N || window.MccI18n) : null);

export function getLang() {
  return i18nRef()?.getLang?.() || 'en';
}

export function t(key, params) {
  const i18n = i18nRef();
  if (i18n?.t) return i18n.t(key, params);
  let out = FALLBACK_TEXT[key] ?? key;
  if (params && typeof params === 'object') {
    out = out.replace(/\{(\w+)\}/g, (_, k) => (params[k] === undefined || params[k] === null ? '' : String(params[k])));
  }
  return out;
}

export function itemName(item) {
  const i18n = i18nRef();
  if (i18n?.itemName) return i18n.itemName(item);
  if (!item || typeof item !== 'object') return '';
  return String(item.name_en || item.name || item.name_zh || item.registry || (item.item_id != null ? `Item #${item.item_id}` : t('common.item')));
}

export function currencyLabel(type, fallback) {
  const i18n = i18nRef();
  return i18n?.currencyLabel ? i18n.currencyLabel(type, fallback) : (fallback || type);
}

export function categoryLabel(category) {
  const i18n = i18nRef();
  return i18n?.categoryLabel ? i18n.categoryLabel(category) : category;
}

export function applyDom(root) {
  i18nRef()?.applyDom?.(root);
}

export function getAssetVersion() {
  return document.querySelector?.('meta[name="mcc-asset-v"]')?.getAttribute?.('content')?.trim() || '';
}

export const asObject = (value) => value && typeof value === 'object' && !Array.isArray(value);
export const text = (id, value) => { $(id).textContent = value ?? ''; };
export const visible = (id, show) => {
  const node = $(id);
  node.hidden = !show;
  node.classList.toggle('hidden', !show);
};
export const isVisible = (id) => !$(id).hidden && !$(id).classList.contains('hidden');
export const create = (tag, className, label) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (label != null) node.textContent = label;
  return node;
};
export const replace = (node, ...children) => node.replaceChildren(...children);
export const on = (id, event, handler) => $(id).addEventListener(event, handler);
export const click = (ids, handler) => ids.forEach((id) => on(id, 'click', handler));

export function numberFrom(id) {
  const field = $(id);
  const value = field.type === 'number' ? field.valueAsNumber : Number(field.value);
  return field.value !== '' && Number.isFinite(value) ? value : undefined;
}

export function alertBadge(label, tone = 'muted') {
  return create('span', `mc-badge is-${tone}`, label);
}

export function showToast(kind, message, title) {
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

let pendingConfirm = null;

export function isConfirmOpen() {
  return Boolean(pendingConfirm);
}

export function confirmDialog({ title = t('confirm.title'), message = '', confirmText = t('common.confirm'), danger = false } = {}) {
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

export function finishConfirm(result) {
  if (!pendingConfirm) return;
  const { resolve, previousFocus } = pendingConfirm;
  pendingConfirm = null;
  visible('confirm-modal', false);
  previousFocus?.focus();
  resolve(result);
}

export function setTheme(theme, shouldAnnounce = false) {
  document.documentElement.dataset.theme = theme;
  const label = theme === 'classic' ? t('theme.to_dark') : t('theme.to_classic');
  text('btn-theme-toggle', label);
  text('drawer-btn-theme', label);
  if (shouldAnnounce) {
    try {
      window.localStorage.setItem('gtnh_mc_theme', theme);
    } catch (_) {
      // The theme still works when browser storage is unavailable.
    }
    showToast('info', theme === 'classic' ? t('theme.toast_classic') : t('theme.toast_dark'));
  }
}

let voiceEnabled = false;

export function getVoiceEnabled() {
  return voiceEnabled;
}

export function setVoiceEnabled(enabled) {
  voiceEnabled = Boolean(enabled);
}

export function announce(message) {
  if (!voiceEnabled || !window.speechSynthesis || !window.SpeechSynthesisUtterance) return;
  const speech = new window.SpeechSynthesisUtterance(message);
  speech.lang = getLang() === 'zh-CN' ? 'zh-CN' : 'en-US';
  window.speechSynthesis.speak(speech);
}

export function setDrawer(open) {
  const wasOpen = isVisible('mobile-drawer');
  visible('mobile-drawer', open);
  visible('drawer-backdrop', open);
  $('btn-mobile-drawer').setAttribute('aria-expanded', String(open));
  if (open) $('btn-close-drawer').focus();
  else if (wasOpen) $('btn-mobile-drawer').focus();
}

const tooltipTags = new Set(['b', 'br', 'code', 'div', 'em', 'i', 'p', 'small', 'span', 'strong', 'u']);
const tooltipDiscard = new Set(['embed', 'iframe', 'math', 'object', 'script', 'style', 'svg', 'template']);
const tooltipClasses = (classes) => String(classes ?? '').split(/\s+/)
  .filter((name) => /^(?:mc-|gtnh-|tooltip-|rarity-)[a-z\d_-]+$/i.test(name)).join(' ');
let tooltipAnchor = null;

export function appendTooltipHtml(target, markup) {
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

export function showTooltip(anchor, spec) {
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

export function moveTooltip(anchor = tooltipAnchor) {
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

export function hideTooltip() {
  visible('mc-tooltip', false);
  tooltipAnchor = null;
}
