const getI18n = () => (typeof window !== 'undefined' ? (window.MCC_I18N || window.MccI18n) : null);

function createEl(tag, className, label) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (label != null) node.textContent = label;
  return node;
}

export function escapeHtml(value) {
  const entities = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value ?? '').replace(/[&<>"']/g, (character) => entities[character]);
}

export const escape = escapeHtml;

export const mcStyles = { k: 'mc-fmt-k', l: 'mc-fmt-l', o: 'mc-fmt-o', n: 'mc-fmt-n', m: 'mc-fmt-m' };
const CHAT_URL_RE = /(https?:\/\/[^\s<>"'`]+)/gi;
const URL_TRAIL_RE = /[.,;:!?)}\]]+$/;

export function renderMcFormattedLine(rawText, plainText, { linkify = false } = {}) {
  const source = String(rawText || (plainText ?? ''));
  const fragment = document.createDocumentFragment();
  const codes = /§([0-9a-fklmnor])/gi;
  // Colors reset Minecraft's active text modifiers.
  let color = '';
  const modifiers = new Set();
  const appendPlain = (part, className) => {
    if (!part) return;
    fragment.append(createEl('span', className, part));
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
        const link = createEl('a', className ? `mc-chat-link ${className}` : 'mc-chat-link', cleanUrl);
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

export function renderMcText(raw) {
  const wrapper = createEl('div');
  wrapper.append(renderMcFormattedLine(raw));
  return wrapper.innerHTML;
}

export function formatUptime(seconds) {
  if (seconds == null || !Number.isFinite(Number(seconds))) return '—';
  const total = Math.max(0, Math.floor(Number(seconds)));
  const time = [Math.floor(total / 3600) % 24, Math.floor(total / 60) % 60, total % 60]
    .map((unit) => String(unit).padStart(2, '0')).join(':');
  const days = Math.floor(total / 86400);
  if (!days) return time;
  const i18n = getI18n();
  return i18n?.t ? i18n.t('uptime.days', { days, time }) : `${days}d ${time}`;
}

export function displayTimestamp(value) {
  if (!value) return '—';
  const number = Number(value);
  const date = new Date(Number.isFinite(number) ? (number < 1e12 ? number * 1000 : number) : value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

export function formatByteSize(bytes) {
  const n = Math.max(0, Number(bytes) || 0);
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KiB`;
  return `${(n / 1048576).toFixed(2)} MiB`;
}

export function isSafeHttpsUrl(value) {
  try {
    const parsed = new URL(String(value || ''));
    return parsed.protocol === 'https:';
  } catch (_) {
    return false;
  }
}

export const defaultVerificationUrl = 'https://www.microsoft.com/link';

export function verificationUrl(value) {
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

export function verificationLink(url, code) {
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

export async function copyClipboardText(value) {
  try {
    await navigator.clipboard.writeText(String(value));
    return true;
  } catch (_) {
    return false;
  }
}

export function errorMessage(error) {
  if (error?.message) return error.message;
  const i18n = getI18n();
  return i18n?.t ? i18n.t('common.request_failed') : 'common.request_failed';
}
