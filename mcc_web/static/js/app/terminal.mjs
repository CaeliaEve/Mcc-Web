import { $, asObject, create, showToast, t, text } from '../core/dom.mjs';
import { renderMcFormattedLine } from '../core/format.mjs';
import { apiMutateWithPin, appState, getActiveInstance, instanceUrl, reportError } from '../core/api.mjs';
import { lastLogSeqByInstance } from '../core/ws.mjs';

export const logEntriesByInstance = new Map();
export const commandHistory = [];
export const terminalState = {
  autoScroll: true,
  historyIndex: 0,
  historyDraft: '',
};

export function resetTerminalHistory() {
  commandHistory.length = 0;
  terminalState.historyIndex = 0;
  terminalState.historyDraft = '';
}

export function resetTerminalInputDraft() {
  terminalState.historyIndex = commandHistory.length;
  terminalState.historyDraft = '';
}

export function scrollConsole() {
  const box = $('console-box');
  if (terminalState.autoScroll) box.scrollTop = box.scrollHeight;
}

export function clearConsole() {
  $('console-box').replaceChildren();
  text('console-line-count', '0');
}

export function clearActiveConsole() {
  if (appState.activeId != null) logEntriesByInstance.delete(appState.activeId);
  clearConsole();
}

export function recordInstanceLogs(id, entries) {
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

export function appendLogs(entries) {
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

export async function sendCommand(value, fromInput = false) {
  const instance = getActiveInstance();
  const command = value.trim();
  if (!instance || !command) return;
  const version = appState.sessionVersion;
  const result = await apiMutateWithPin(instanceUrl(instance.id, '/command'), { command }, instance.id);
  if (version !== appState.sessionVersion) return;
  if (result?.success === false) {
    showToast('warning', result.error ?? result.message ?? t('terminal.send_failed'));
    return;
  }
  if (commandHistory.at(-1) !== command) commandHistory.push(command);
  if (commandHistory.length > 50) commandHistory.shift();
  terminalState.historyIndex = commandHistory.length;
  terminalState.historyDraft = '';
  const input = $('cmd-input');
  if (fromInput && instance.id === appState.activeId && input.value === value) input.value = '';
}

export function commandKey(event) {
  if (event.isComposing) return;
  const input = event.currentTarget;
  if (event.key === 'Enter') {
    event.preventDefault();
    if (!event.repeat) sendCommand(input.value, true).catch(reportError);
  } else if (commandHistory.length && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
    event.preventDefault();
    if (event.key === 'ArrowUp') {
      if (terminalState.historyIndex === commandHistory.length) terminalState.historyDraft = input.value;
      terminalState.historyIndex = Math.max(0, terminalState.historyIndex - 1);
    } else {
      terminalState.historyIndex = Math.min(commandHistory.length, terminalState.historyIndex + 1);
    }
    input.value = commandHistory[terminalState.historyIndex] ?? terminalState.historyDraft;
    input.setSelectionRange(input.value.length, input.value.length);
  }
}
