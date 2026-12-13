import {
  PRESET_API, actionData, array, attachItemTooltips, badge, button, cancelled,
  chip, el, getLang, gtnhState, hideTooltip, itemVisual, load, mcText,
  occupied, option, plainName, questViews, questWritePending, replace,
  setBlocked, t, updateButtons, visible,
} from './shared.mjs';
import {
  centerCanvasNode, explicitPresetChoice, fitCanvas, questEntries,
  renderQuestGraph, setupQuestCanvas, stopCanvasCenter, stopCanvasPan,
  zoomCanvas,
} from './canvas2d.mjs';

const presetUrl = (id) => `${PRESET_API}/${encodeURIComponent(id)}`;
const presetInstanceUrl = (id, suffix = '') => `/api/instances/${encodeURIComponent(id)}/quests${suffix ? `/${suffix}` : ''}`;
const policyLabel = (policy) => t(`qpreset.policy_${policy || 'skip'}`);
const presetNoticeText = (notice) => notice ? t(...notice) : '';
const presetError = (error) => ['qpreset.error_detail', {
  reason: error?.data?.message || error?.message || t('gtnh.action_failed'),
}];

export function renderQuestPresetBar(view) {
  const { parts } = view;
  const { questBinding, presetList } = gtnhState;
  const { id, name, policy, record, only, pending } = questBinding;
  const select = parts['preset-select'];
  const rows = [['', t('qpreset.none')], ...presetList.map((preset) => [
    preset.id, `${preset.name} (${preset.entry_count})`,
  ])];
  if (id && !presetList.some((preset) => preset.id === id)) rows.push([id, name || id]);
  const signature = JSON.stringify(rows);
  if (view.presetOptions !== signature) {
    view.presetOptions = signature;
    replace(select, ...rows.map(([key, label]) => option(key, label)));
  }
  select.value = id || '';
  setBlocked(select, questWritePending());
  badge(parts['preset-policy'], id ? policyLabel(policy || presetList.find((preset) => preset.id === id)?.unmatched_policy) : '', 'gold');
  visible(parts['preset-policy'], Boolean(id));
  visible(parts['auto-choice-wrap'], !id);
  parts['record-preset'].checked = Boolean(id && record);
  parts['preset-only'].checked = Boolean(id && only);
  parts['record-preset'].disabled = parts['preset-only'].disabled = !id || pending;

  const scope = view.key === 'quests-2d' ? 'chapter' : 'all';
  const prefix = id && only ? 'qpreset' : 'quest';
  for (const [action, suffix] of [['claim-all', ''], ['claim-all-drop', '_drop']]) {
    const control = view.root.querySelector(`[data-action="${action}"]`);
    const key = `${prefix}.claim_${scope}${suffix}`;
    const label = t(key);
    control.dataset.i18n = key;
    if (control.textContent !== label) control.textContent = label;
  }
}

export function renderPresetBars() {
  for (const view of questViews()) {
    renderQuestPresetBar(view);
    updateButtons(view);
  }
  renderPresetControls();
}

export function setPresetBinding(id, name = null, policy = null) {
  const { questBinding } = gtnhState;
  const changed = questBinding.id !== id;
  if (changed) Object.assign(questBinding, { record: false, only: false });
  Object.assign(questBinding, { id, name, policy });
  renderPresetBars();
  if (changed) renderPresetList();
  return changed;
}

export function syncPresetSnapshot(view, data) {
  const { editor } = gtnhState;
  if (Object.hasOwn(data, 'bound_preset_id')
      && setPresetBinding(data.bound_preset_id, data.bound_preset_name, data.bound_preset_policy)) {
    for (const other of questViews()) if (other !== view) other.dirty = true;
  }
  if (data.synced && editor && !editor.action && editor.catalog?.synced === false && !editor.catalogRequest) {
    refreshPresetPreview();
  }
}

export function refreshQuestSnapshots() {
  for (const view of questViews()) {
    view.dirty = true;
    if (view.key === gtnhState.tab) void load(view);
  }
}

export async function loadPresetList() {
  if (gtnhState.activeId === null) return;
  const { app, editor, questBinding } = gtnhState;
  gtnhState.presetListRequest?.abort();
  const request = new AbortController();
  gtnhState.presetListRequest = request;
  gtnhState.presetListNotice = !gtnhState.presetList.length ? ['gtnh.loading'] : null;
  renderPresetList();
  try {
    const data = await app.apiFetch(PRESET_API, { signal: request.signal });
    if (request.signal.aborted) return;
    gtnhState.presetList = array(data.presets);
    gtnhState.presetListNotice = null;
    const bound = gtnhState.presetList.find((preset) => preset.id === questBinding.id);
    if (bound) Object.assign(questBinding, { name: bound.name, policy: bound.unmatched_policy });
    if (editor && !editor.root.hidden && !editor.action && (editor.selected === null
        || (editor.selected && !gtnhState.presetList.some((preset) => preset.id === editor.selected)))) {
      selectEditorPreset(preferredPresetId());
    }
    renderPresetBars();
  } catch (error) {
    if (!request.signal.aborted && !cancelled(error) && error?.status !== 401) {
      gtnhState.presetListNotice = presetError(error);
    }
  } finally {
    if (gtnhState.presetListRequest === request) {
      gtnhState.presetListRequest = null;
      renderPresetList();
    }
  }
}

export async function bindQuestPreset(presetId) {
  const { app, activeId, questBinding } = gtnhState;
  if (activeId === null || questBinding.pending || questWritePending() || presetId === questBinding.id) return;
  const binding = questBinding;
  const instanceId = activeId;
  binding.pending = true;
  renderPresetBars();
  try {
    const result = await app.apiMutateWithPin(presetInstanceUrl(instanceId, 'choice-preset'), { preset_id: presetId }, instanceId);
    if (binding !== gtnhState.questBinding) return;
    setPresetBinding(result.preset_id, result.preset_name, result.unmatched_policy);
    app.showToast('success', result.preset_id ? t('qpreset.toast_bound', { name: result.preset_name }) : t('qpreset.toast_unbound'));
    refreshQuestSnapshots();
  } catch (error) {
    if (binding === gtnhState.questBinding) throw error;
  } finally {
    if (binding === gtnhState.questBinding) {
      binding.pending = false;
      renderPresetBars();
    }
  }
}

export function setupQuestPresetBar(view) {
  const { parts } = view;
  parts['preset-select'].addEventListener('change', (event) => {
    void bindQuestPreset(event.target.value || null).catch((error) => {
      if (!cancelled(error) && error?.status !== 401) gtnhState.app.showToast('error', presetNoticeText(presetError(error)));
    });
  });
  for (const [part, field] of [['record-preset', 'record'], ['preset-only', 'only']]) {
    parts[part].addEventListener('change', (event) => {
      gtnhState.questBinding[field] = Boolean(gtnhState.questBinding.id && event.target.checked);
      renderPresetBars();
    });
  }
}

export function markPresetChoice(control, reward, selection) {
  const status = reward.preset_status;
  if (reward.preset_selection !== selection || !['exact', 'relocated', 'rule', 'first'].includes(status)) return;
  const tag = status === 'relocated' ? 'relocated' : status === 'rule' ? 'rule' : 'preset';
  control.classList.add('is-preset');
  control.append(el('span', 'mc-preset-tag', t(`qpreset.tag_${tag}`)));
  control.title = t(`qpreset.tip_${status}`, { rule: reward.preset_rule ?? '' });
}

export function markPresetConflict(choices, reward, heading = choices) {
  if (reward.preset_status !== 'conflict') return false;
  choices.classList.add('has-preset-conflict');
  heading.append(badge(el('span'), t('qpreset.conflict'), 'redstone'));
  return true;
}

export function setupPresetEditor() {
  const $ = (id) => document.getElementById(id);
  const controls = {
    root: $('quest-presets-modal'), close: $('btn-close-quest-presets'), instance: $('qpreset-instance-badge'),
    afkOpen: $('btn-afk-quest-presets'), select: $('qpreset-select'), newButton: $('btn-new-quest-preset'),
    duplicate: $('btn-duplicate-qpreset'), settingsToggle: $('btn-toggle-settings-qpreset'),
    importToggle: $('btn-toggle-import-qpreset'),
    settingsDrawer: $('qpreset-settings-drawer'), transferDrawer: $('qpreset-transfer-drawer'),
    importPanel: $('qpreset-import-panel'), importFile: $('qpreset-import-file'),
    importText: $('qpreset-import-text'), importMerge: $('qpreset-import-merge'), importError: $('qpreset-import-error'),
    importCancel: $('btn-cancel-import-qpreset'), importSubmit: $('btn-submit-import-qpreset'),
    form: $('qpreset-form'), name: $('qpreset-name'), policy: $('qpreset-policy'),
    rulesWrap: $('qpreset-rules-wrap'), rules: $('qpreset-rules'), formError: $('qpreset-form-error'),
    save: $('btn-save-qpreset'), bind: $('btn-bind-qpreset'), remove: $('btn-delete-qpreset'),
    capture: $('btn-capture-qpreset'), export: $('btn-export-qpreset'),
    bound: $('qpreset-stat-bound'), conflicts: $('qpreset-stat-conflicts'), chapter: $('qpreset-chapter'),
    search: $('qpreset-search'), unbound: $('qpreset-only-unbound'), catalogNotice: $('qpreset-catalog-notice'),
    catalogList: $('qpreset-catalog-list'), selected: null, opening: 0,
    mapTab: $('btn-qpreset-view-map'), listTab: $('btn-qpreset-view-list'),
    mapPanel: $('qpreset-panel-map'), listPanel: $('qpreset-panel-list'), mode: 'map',
    hideEmpty: $('qpreset-hide-empty-chapters'), dimBound: $('qpreset-dim-bound'), next: $('btn-qpreset-next-unbound'),
    popover: $('qpreset-popover'), popoverClose: $('btn-close-qpreset-popover'), popoverTitle: $('qpreset-popover-title'),
    popoverStatus: $('qpreset-popover-status'), popoverBody: $('qpreset-popover-body'),
  };
  const map = controls.map = {
    presetMap: true, chapter: '', data: null, loadedChapter: null,
    parts: {
      chapters: $('qpreset-map-chapters'), stage: $('qpreset-stage'), viewport: $('qpreset-viewport'),
      edges: $('qpreset-edges'), nodes: $('qpreset-nodes'), zoom: $('btn-qpreset-zoom-reset'), empty: $('qpreset-map-empty'),
    },
  };
  const zoomActions = [
    [$('btn-qpreset-zoom-out'), () => zoomCanvas(map, map.canvas.scale / 1.25)],
    [map.parts.zoom, () => zoomCanvas(map, 1)],
    [$('btn-qpreset-zoom-in'), () => zoomCanvas(map, map.canvas.scale * 1.25)],
    [$('btn-qpreset-fit'), () => fitCanvas(map)],
  ];
  controls.zoomControls = zoomActions.map(([control]) => control);
  const submit = (form, action) => form.addEventListener('submit', (event) => {
    event.preventDefault();
    action();
  });
  controls.afkOpen.addEventListener('click', () => openPresetEditor(controls.afkOpen));
  controls.close.addEventListener('click', () => closePresetEditor());
  controls.root.addEventListener('click', (event) => {
    if (event.target === controls.root) closePresetEditor();
  });
  document.addEventListener('keydown', (event) => {
    if (controls.root.hidden || (!controls.root.contains(event.target) && event.target !== document.body)) return;
    trapPresetFocus(event);
    if (controls.mode === 'map' && !controls.next.disabled && !event.defaultPrevented && !event.isComposing
        && !event.ctrlKey && !event.metaKey && !event.altKey && event.key.toLowerCase() === 'n'
        && !event.target.closest?.('input, textarea, select, [contenteditable="true"]')) {
      event.preventDefault();
      nextUnboundPresetNode();
    }
  });
  attachItemTooltips(controls.root);
  controls.newButton.addEventListener('click', () => {
    selectEditorPreset('');
    setPresetDrawer('settings');
  });
  controls.duplicate.addEventListener('click', duplicatePreset);
  controls.settingsToggle.addEventListener('click', () => setPresetDrawer(controls.settingsDrawer.hidden ? 'settings' : null));
  controls.importToggle.addEventListener('click', () => setPresetDrawer(controls.transferDrawer.hidden ? 'transfer' : null));
  controls.importCancel.addEventListener('click', () => {
    resetPresetImport();
    setPresetDrawer(null);
  });
  controls.importFile.addEventListener('change', () => { controls.importText.value = ''; });
  controls.importText.addEventListener('input', () => { controls.importFile.value = ''; });
  submit(controls.importPanel, importPreset);
  submit(controls.form, savePreset);
  controls.policy.addEventListener('change', renderPresetControls);
  controls.bind.addEventListener('click', () => void runPresetAction(() =>
    bindQuestPreset(gtnhState.questBinding.id === gtnhState.editor.selected ? null : gtnhState.editor.selected), 'toast'));
  controls.remove.addEventListener('click', deletePreset);
  controls.capture.addEventListener('click', capturePreset);
  controls.export.addEventListener('click', exportPreset);
  controls.select.addEventListener('change', () => selectEditorPreset(controls.select.value));
  for (const [mode, control] of [['map', controls.mapTab], ['list', controls.listTab]]) {
    control.addEventListener('click', () => setPresetView(mode));
    control.addEventListener('keydown', (event) => {
      const next = {
        ArrowLeft: mode === 'map' ? 'list' : 'map',
        ArrowRight: mode === 'map' ? 'list' : 'map',
        Home: 'map',
        End: 'list',
      }[event.key];
      if (!next) return;
      event.preventDefault();
      setPresetView(next);
      (next === 'map' ? controls.mapTab : controls.listTab).focus();
    });
  }
  setupQuestCanvas(map, {
    isActive: () => !controls.root.hidden && controls.mode === 'map',
    onNavigate: (event) => {
      map.intent = null;
      closePresetPopover();
      if (event.type === 'pointerdown') map.parts.stage.focus({ preventScroll: true });
    },
    onDraw: positionPresetPopover,
    onResize: () => {
      revealPresetChapter();
      const record = map.canvas.nodes.get(controls.openPopover?.id);
      if (record && (map.canvas.centerFrame != null || !presetNodeInStage(map, record))) centerCanvasNode(map, record);
    },
  });
  for (const [control, change] of zoomActions) {
    control.addEventListener('click', () => {
      closePresetPopover();
      change();
    });
  }
  controls.hideEmpty.addEventListener('change', () => {
    const chapters = presetMapChapters();
    if (controls.hideEmpty.checked && chapters.some((chapter) => chapter.choice_quest_count)
        && !chapters.find((chapter) => chapter.id === map.chapter)?.choice_quest_count) {
      changePresetChapter(preferredMapChapter(chapters));
    } else renderPresetMap();
  });
  controls.dimBound.addEventListener('change', () => {
    map.parts.stage.classList.toggle('is-dim-bound', controls.dimBound.checked);
  });
  controls.next.addEventListener('click', nextUnboundPresetNode);
  map.parts.chapters.addEventListener('click', (event) => {
    const id = actionData.get(event.target.closest('button'));
    if (id != null) changePresetChapter(id);
  });
  map.parts.stage.addEventListener('click', (event) => {
    const node = event.target.closest('.mc-q2d-node');
    if (!node) {
      closePresetPopover();
      map.parts.stage.focus({ preventScroll: true });
    } else if (node.classList.contains('is-choice')) openPresetPopover(actionData.get(node));
  });
  controls.popoverClose.addEventListener('click', () => closePresetPopover(true));
  controls.chapter.addEventListener('change', () => refreshPresetCatalog());
  controls.search.addEventListener('input', () => refreshPresetCatalog(200));
  controls.unbound.addEventListener('change', () => refreshPresetCatalog());
  for (const container of [controls.catalogList, controls.popoverBody]) {
    container.addEventListener('click', (event) => {
      const control = event.target.closest('button[data-action]');
      if (control?.dataset.action === 'preset-locate') {
        const { id, chapter } = actionData.get(control);
        setPresetView('map', chapter, { id });
      } else if (control?.dataset.action === 'preset-entry' && !controls.action
          && !(container === controls.popoverBody ? map.request : controls.catalogRequest)) {
        editPresetEntry(actionData.get(control), container === controls.popoverBody);
      }
    });
  }
  gtnhState.editor = controls;
  return controls;
}

export function preferredPresetId() {
  const { presetList, questBinding } = gtnhState;
  return (presetList.find((preset) => preset.id === questBinding.id) ?? presetList[0])?.id ?? null;
}

export function openPresetEditor(opener) {
  const { editor, app } = gtnhState;
  hideTooltip();
  editor.opener = opener;
  editor.opening += 1;
  editor.root.classList.remove('hidden');
  visible(editor.root, true);
  app.applyDom?.(editor.root);
  setPresetDrawer(null, false);
  resetPresetImport();
  resetPresetFilters();
  editor.hideEmpty.checked = true;
  editor.dimBound.checked = false;
  editor.map.parts.stage.classList.remove('is-dim-bound');
  setPresetView('map');
  selectEditorPreset(preferredPresetId(), null, true);
  editor.close.focus();
  void loadPresetList();
}

export function closePresetEditor(restoreFocus = true) {
  const { editor } = gtnhState;
  if (!editor || editor.root.hidden) return false;
  hideTooltip();
  editor.detailRequest?.abort();
  editor.detailRequest = null;
  cancelPresetCatalog();
  editor.catalog = null;
  resetPresetMap();
  setPresetDrawer(null, false);
  editor.selected = null;
  editor.root.classList.add('hidden');
  visible(editor.root, false);
  if (restoreFocus) editor.opener?.focus({ preventScroll: true });
  editor.opener = null;
  return true;
}

export function handleEscape() {
  const { editor } = gtnhState;
  if (!editor || editor.root.hidden) return false;
  if (closePresetPopover(true)) return true;
  if (editor.drawer) {
    setPresetDrawer(null);
    return true;
  }
  return closePresetEditor();
}

export function trapPresetFocus(event) {
  const { editor } = gtnhState;
  if (event.key !== 'Tab') return;
  const controls = [...editor.root.querySelectorAll('button:enabled, input:enabled, select:enabled, textarea:enabled, [tabindex="0"]')]
    .filter((control) => control.tabIndex >= 0 && !control.closest('[inert]') && control.getClientRects().length);
  const index = controls.indexOf(document.activeElement);
  if (index !== -1 && index !== (event.shiftKey ? 0 : controls.length - 1)) return;
  event.preventDefault();
  controls[event.shiftKey ? controls.length - 1 : 0]?.focus();
}

export function setPresetDrawer(drawer, focus = true) {
  const { editor } = gtnhState;
  const previous = editor.drawer;
  editor.drawer = drawer;
  if (drawer) {
    editor.map.intent = null;
    closePresetPopover();
  }
  for (const [key, panel, toggle, input] of [
    ['settings', editor.settingsDrawer, editor.settingsToggle, editor.name],
    ['transfer', editor.transferDrawer, editor.importToggle, editor.importFile],
  ]) {
    const open = drawer === key;
    visible(panel, open);
    toggle.setAttribute('aria-expanded', String(open));
    if (focus && open && !input.disabled) input.focus();
    else if (focus && !drawer && previous === key) toggle.focus();
  }
  hideTooltip();
  renderPresetControls();
}

export function resetPresetImport() {
  const { editor } = gtnhState;
  editor.importPanel.reset();
  editor.importStatus = null;
}

export function renderPresetList() {
  const { editor, presetList, presetListNotice, questBinding } = gtnhState;
  if (!editor || editor.root.hidden) return;
  const placeholder = editor.selected === '' ? t('qpreset.draft')
    : presetListNotice ? presetNoticeText(presetListNotice)
      : presetList.length ? t('qpreset.choose_preset') : t('qpreset.list_empty');
  const rows = presetList.map((preset) => [preset.id, `${preset.name} (${preset.entry_count})${
    preset.id === questBinding.id ? ` · ${t('qpreset.bound')}` : ''}`]);
  const signature = JSON.stringify([placeholder, rows]);
  if (editor.listSignature !== signature) {
    editor.listSignature = signature;
    const empty = option('', placeholder);
    empty.disabled = true;
    replace(editor.select, empty, ...rows.map(([id, label]) => option(id, label)));
    editor.select.title = presetListNotice ? placeholder : '';
  }
  editor.select.value = editor.selected || '';
  editor.select.disabled = Boolean(editor.action) || !rows.length;
}

export function renderPresetControls() {
  const { editor, active, activeId, presetList, questBinding } = gtnhState;
  if (!editor || editor.root.hidden) return;
  const busy = Boolean(editor.action);
  const saved = Boolean(editor.detail);
  const editable = !busy && (saved || editor.selected === '');
  const interactive = active?.mode === 'gtnh_interactive';
  badge(editor.instance, active?.name || activeId || t('gtnh.no_instance'), interactive ? 'emerald' : 'muted');
  visible(editor.form, editor.selected !== null);
  visible(editor.rulesWrap, editor.policy.value === 'rule');
  for (const field of [editor.name, editor.policy, editor.rules, editor.save]) field.disabled = !editable;
  for (const field of [editor.remove, editor.export]) field.disabled = busy || !saved;
  editor.select.disabled = busy || !presetList.length;
  editor.duplicate.disabled = busy || !editor.selected;
  editor.settingsToggle.disabled = editor.selected === null;
  editor.bind.disabled = busy || !saved || activeId === null || questBinding.pending || questWritePending();
  editor.bind.textContent = t(editor.selected && editor.selected === questBinding.id ? 'qpreset.unbind' : 'qpreset.bind');
  editor.capture.disabled = busy || !saved || !interactive;
  editor.importMerge.disabled = busy || !saved;
  if (!saved) editor.importMerge.checked = false;
  for (const field of [editor.newButton, editor.importFile, editor.importText, editor.importCancel, editor.importSubmit]) {
    field.disabled = busy;
  }
  for (const filter of [editor.chapter, editor.search, editor.unbound, editor.hideEmpty, editor.dimBound]) {
    filter.disabled = !editor.selected || !interactive;
  }
  editor.catalogList.inert = busy || !saved;
  editor.catalogList.setAttribute('aria-busy', String(Boolean(editor.catalogRequest)));
  editor.popoverBody.setAttribute('aria-busy', String(busy || Boolean(editor.map.request)));
  for (const [node, notice] of [
    [editor.formError, editor.formStatus],
    [editor.importError, editor.importStatus],
    [editor.catalogNotice, editor.catalogStatus],
  ]) {
    const label = presetNoticeText(notice);
    if (node.textContent !== label) node.textContent = label;
  }
}

export function fillPresetForm(preset) {
  const { editor } = gtnhState;
  editor.name.value = preset?.name ?? '';
  editor.policy.value = preset?.unmatched_policy ?? 'skip';
  editor.rules.value = array(preset?.rules).join('\n');
}

export function selectEditorPreset(id, preset = null, reset = false) {
  const { editor } = gtnhState;
  const changed = editor.selected !== id;
  editor.detailRequest?.abort();
  editor.detailRequest = null;
  editor.selected = id;
  editor.detail = preset;
  editor.formStatus = id && !preset ? ['gtnh.loading'] : null;
  if (changed) {
    editor.importMerge.checked = false;
    if (id === null && editor.drawer === 'settings') setPresetDrawer(null);
  }
  fillPresetForm(preset);
  renderPresetList();
  refreshPresetPreview({ reset: changed || reset });
  if (id && !preset) void loadPresetDetail(id);
}

export async function loadPresetDetail(id) {
  const { editor, app } = gtnhState;
  const request = new AbortController();
  editor.detailRequest = request;
  try {
    const data = await app.apiFetch(presetUrl(id), { signal: request.signal });
    if (request.signal.aborted) return;
    editor.detail = data.preset;
    editor.formStatus = null;
    fillPresetForm(data.preset);
  } catch (error) {
    if (!request.signal.aborted && !cancelled(error) && error?.status !== 401) editor.formStatus = presetError(error);
  } finally {
    if (editor.detailRequest === request) {
      editor.detailRequest = null;
      renderPresetControls();
    }
  }
}

export function resetPresetFilters() {
  const { editor } = gtnhState;
  replace(editor.chapter, option('', t('quest.all_chapters')));
  editor.search.value = '';
  editor.unbound.checked = false;
  editor.catalogList.scrollTop = 0;
}

export function cancelPresetCatalog() {
  const { editor } = gtnhState;
  clearTimeout(editor.searchTimer);
  editor.catalogRequest?.abort();
  editor.catalogRequest = null;
}

export function presetUnavailable() {
  const { editor, active } = gtnhState;
  return !editor.selected ? 'qpreset.catalog_select'
    : active?.mode !== 'gtnh_interactive' ? 'qpreset.catalog_afk' : null;
}

export function refreshPresetPreview({ reset = false, afterGraph } = {}) {
  const { editor } = gtnhState;
  if (!editor || editor.root.hidden) return;
  if (reset) {
    editor.catalog = null;
    replace(editor.catalogList);
    resetPresetMap();
  }
  return Promise.all([refreshPresetCatalog(), refreshPresetMap(afterGraph)]);
}

export function refreshPresetCatalog(delay = 0) {
  const { editor, activeId } = gtnhState;
  cancelPresetCatalog();
  if (!editor || editor.root.hidden) return;
  const unavailable = presetUnavailable();
  if (unavailable) {
    editor.catalog = null;
    editor.catalogStatus = [unavailable];
    renderPresetCatalog();
    return;
  }
  const params = new URLSearchParams({ preset_id: editor.selected });
  if (editor.mode === 'list') {
    params.set('chapter', editor.chapter.value);
    params.set('search', editor.search.value.trim());
    if (editor.unbound.checked) params.set('only_unbound', '1');
  } else {
    params.set('chapter', '-');
  }
  const url = `${presetInstanceUrl(activeId, 'choice-catalog')}?${params}`;
  const request = new AbortController();
  editor.catalogRequest = request;
  editor.catalogStatus = ['gtnh.loading'];
  if (editor.catalog) renderPresetControls();
  else renderPresetCatalog();
  if (delay) editor.searchTimer = setTimeout(() => loadPresetCatalog(url, request), delay);
  else return loadPresetCatalog(url, request);
}

export async function loadPresetCatalog(url, request) {
  const { editor, app } = gtnhState;
  try {
    const catalog = await app.apiFetch(url, { signal: request.signal });
    if (request.signal.aborted) return;
    editor.catalog = catalog;
    editor.catalogStatus = [!catalog.synced ? 'qpreset.catalog_unsynced'
      : array(catalog.quests).length ? 'qpreset.catalog_hint' : 'qpreset.catalog_empty'];
  } catch (error) {
    if (request.signal.aborted || cancelled(error) || error?.status === 401) return;
    editor.catalog = null;
    editor.catalogStatus = error?.status === 400 || error?.data?.code === 'mode_afk'
      ? ['qpreset.catalog_afk'] : presetError(error);
  } finally {
    if (editor.catalogRequest === request) {
      editor.catalogRequest = null;
      renderPresetCatalog();
      renderPresetMap();
      selectDefaultPresetChapter();
    }
  }
}

export function renderPresetCatalog() {
  const { editor } = gtnhState;
  if (!editor || editor.root.hidden) return;
  const catalog = editor.catalog;
  const chapters = [['', t('quest.all_chapters')]];
  for (const chapter of array(catalog?.chapters)) {
    const name = String(chapter.name ?? '').replace(/§[0-9a-fk-or]/gi, '');
    chapters.push([String(chapter.id), `${name} (${chapter.bound_count} / ${chapter.choice_quest_count})`]);
  }
  if (catalog || editor.chapter.options.length <= 1) {
    const selected = editor.chapter.value;
    replace(editor.chapter, ...chapters.map(([id, name]) => option(id, name)));
    editor.chapter.value = chapters.some(([id]) => id === selected) ? selected : '';
  }
  const synced = Boolean(catalog?.synced);
  if (synced) {
    editor.bound.textContent = t('qpreset.stat_bound', { bound: catalog.bound_rewards, total: catalog.total_choice_rewards });
    editor.conflicts.textContent = t('qpreset.stat_conflicts', { count: catalog.conflict_rewards });
  }
  visible(editor.bound, synced);
  visible(editor.conflicts, synced && catalog.conflict_rewards > 0);
  if (editor.mode === 'list') {
    replace(editor.catalogList, ...(synced ? array(catalog.quests).map(presetCatalogCard) : []));
  }
  renderPresetControls();
}

export function presetQuestStatus(quest) {
  return quest.claimed ? ['quest.status_claimed', 'muted']
    : quest.can_claim ? ['quest.status_claimable', 'emerald'] : ['quest.status_incomplete', 'muted'];
}

export function presetCatalogCard(quest) {
  const card = el('article', 'mc-quest-card mc-qpreset-catalog-card');
  const header = el('header', 'mc-qpreset-card-header');
  const [status, tone] = presetQuestStatus(quest);
  header.append(mcText('strong', quest.name, 'mc-quest-title'), badge(el('span'), t(status), tone));
  const chapters = array(quest.chapter_ids);
  if (chapters.length) {
    const locate = button(t('qpreset.locate'), 'preset-locate', 'mc-btn mc-btn-sm');
    actionData.set(locate, { id: String(quest.id), chapter: String(chapters[0]) });
    header.append(locate);
  }
  card.append(header, ...presetRewardGroups(quest));
  return card;
}

export function presetRewardGroups(quest) {
  const rewards = array(quest.rewards).filter((reward) => reward.reward_id === 'bq_standard:choice');
  return rewards.map((reward, index) => {
    const choices = el('div', 'mc-quest-choices');
    const heading = el('div', 'mc-qpreset-actions');
    const target = { quest_id: quest.id, reward_id: reward.index ?? reward.reward_id };
    heading.append(el('strong', '', rewards.length > 1
      ? t('qpreset.choice_number', { number: index + 1 }) : t('quest.choice_reward')));
    const conflict = markPresetConflict(choices, reward, heading);
    if (conflict || explicitPresetChoice(reward)) {
      const clear = button(t('qpreset.clear'), 'preset-entry', 'mc-btn mc-btn-danger mc-btn-sm');
      actionData.set(clear, { ...target, remove: true, conflict });
      heading.append(clear);
    }
    const row = el('div', 'mc-reward-row');
    array(reward.choices).forEach((item, selection) => {
      if (!occupied(item)) return;
      const control = chip(item, true);
      control.dataset.action = 'preset-entry';
      const remove = explicitPresetChoice(reward) && reward.preset_selection === selection;
      control.classList.toggle('is-selected', remove);
      control.setAttribute('aria-pressed', String(remove));
      markPresetChoice(control, reward, selection);
      actionData.set(control, { ...target, selection, remove });
      row.append(control);
    });
    choices.append(heading, row);
    return choices;
  });
}

export function setPresetView(mode, chapter, intent) {
  const { editor } = gtnhState;
  const changed = editor.mode !== mode;
  editor.mode = mode;
  for (const [key, control, panel] of [
    ['map', editor.mapTab, editor.mapPanel], ['list', editor.listTab, editor.listPanel],
  ]) {
    const activeTab = mode === key;
    control.classList.toggle('is-active', activeTab);
    control.setAttribute('aria-selected', String(activeTab));
    control.tabIndex = activeTab ? 0 : -1;
    visible(panel, activeTab);
  }
  if (mode === 'list') {
    editor.map.intent = null;
    closePresetPopover();
    stopCanvasPan(editor.map);
    stopCanvasCenter(editor.map);
  }
  if (changed) {
    if (mode === 'map') revealPresetChapter();
    void refreshPresetCatalog();
  }
  if (chapter != null) changePresetChapter(chapter, intent);
}

export function resetPresetMap() {
  const { map } = gtnhState.editor;
  map.request?.abort();
  closePresetPopover();
  stopCanvasPan(map);
  stopCanvasCenter(map);
  Object.assign(map, { data: null, chapter: '', loadedChapter: null, request: null, status: null, intent: null, lastJump: null });
}

export async function refreshPresetMap(afterGraph) {
  const { editor, app, activeId } = gtnhState;
  const { map } = editor;
  if (presetUnavailable()) {
    renderPresetMap();
    return;
  }
  map.request?.abort();
  const request = new AbortController();
  const chapter = map.chapter;
  map.request = request;
  const params = new URLSearchParams({ preset_id: editor.selected, chapter: chapter || '-' });
  map.status = null;
  renderPresetMap();
  let loaded = false;
  try {
    const data = await app.apiFetch(`${presetInstanceUrl(activeId)}?${params}`, { signal: request.signal });
    if (request.signal.aborted) return;
    Object.assign(map, { data, loadedChapter: chapter });
    loaded = true;
  } catch (error) {
    if (request.signal.aborted || cancelled(error) || error?.status === 401) return;
    map.status = error?.data?.code === 'mode_afk' ? ['qpreset.catalog_afk'] : presetError(error);
    map.intent = null;
  } finally {
    if (map.request === request) {
      map.request = null;
      renderPresetMap(loaded ? afterGraph : null);
      if (loaded) {
        finishPresetMapJump();
        selectDefaultPresetChapter();
      }
    }
  }
}

export function presetMapChapters() {
  const { editor } = gtnhState;
  const progress = new Map(array(editor.catalog?.chapters).map((chapter) => [String(chapter.id), chapter]));
  return array(editor.map.data?.chapters).map((chapter) => {
    const id = String(chapter.id);
    const counts = progress.get(id);
    return {
      ...chapter,
      id,
      name: chapter.name ?? counts?.name,
      choice_quest_count: counts?.choice_quest_count ?? 0,
      bound_count: counts?.bound_count ?? 0,
      conflict_count: counts?.conflict_count ?? 0,
    };
  });
}

export function chapterNeedsChoice(chapter) {
  return chapter.conflict_count > 0 || chapter.bound_count < chapter.choice_quest_count;
}

export function preferredMapChapter(chapters) {
  return (chapters.find(chapterNeedsChoice) ?? chapters.find((chapter) => chapter.choice_quest_count > 0)
    ?? chapters.find((chapter) => questEntries(chapter).length))?.id;
}

export function selectDefaultPresetChapter() {
  const { editor } = gtnhState;
  const { map } = editor;
  if (map.chapter || !map.data?.synced || map.request || editor.catalogRequest) return;
  const id = preferredMapChapter(presetMapChapters());
  if (id != null) changePresetChapter(id);
}

export function renderPresetMap(afterGraph) {
  const { editor } = gtnhState;
  if (!editor || editor.root.hidden) return;
  const { map } = editor;
  const { canvas, parts } = map;
  const synced = Boolean(map.data?.synced);
  const chapters = synced ? presetMapChapters() : [];
  renderPresetMapChapters(chapters);
  const chapter = map.loadedChapter === map.chapter ? chapters.find(({ id }) => id === map.chapter) : null;
  renderQuestGraph(map, chapter);
  const notice = presetUnavailable() || (map.status ? null : map.request || (!map.chapter && editor.catalogRequest)
    ? 'quest.2d_loading_layout' : synced ? 'quest.2d_empty_layout' : 'quest.2d_unsynced_layout');
  parts.empty.textContent = notice ? t(notice) : presetNoticeText(map.status);
  visible(parts.empty, !canvas.nodes.size || Boolean(map.status));
  for (const control of editor.zoomControls) control.disabled = !canvas.bounds;
  editor.next.disabled = !synced || Boolean(map.status || map.request || (!map.chapter && editor.catalogRequest));
  afterGraph?.();
  if (editor.openPopover) renderPresetPopover();
  renderPresetControls();
}

export function renderPresetMapChapters(chapters) {
  const { map, hideEmpty } = gtnhState.editor;
  const rail = map.parts.chapters;
  const listed = hideEmpty.checked ? chapters.filter((chapter) => chapter.choice_quest_count > 0) : chapters;
  const signature = JSON.stringify([getLang(), map.chapter, chapters.length, listed.map((chapter) => [
    chapter.id, chapter.name, chapter.icon, chapter.choice_quest_count, chapter.bound_count, chapter.conflict_count,
  ])]);
  if (map.canvas.chapterSignature === signature) return;
  map.canvas.chapterSignature = signature;
  const focused = rail.contains(document.activeElement) ? actionData.get(document.activeElement) : null;
  const previous = actionData.get(rail.querySelector('.is-active'));
  const controls = listed.map((chapter) => {
    const control = button('', 'preset-chapter', 'mc-chapter-btn mc-qpreset-chapter');
    const isActive = chapter.id === map.chapter;
    const { choice_quest_count: total, bound_count: bound, conflict_count: conflicts } = chapter;
    const complete = total > 0 && bound === total && !conflicts;
    const summary = el('span', 'mc-qpreset-chapter-progress');
    if (conflicts) {
      const conflict = badge(el('span'), `! ${conflicts}`, 'redstone');
      conflict.setAttribute('aria-label', t('qpreset.stat_conflicts', { count: conflicts }));
      summary.append(conflict);
    }
    const progress = badge(el('span'), `${complete ? '✓ ' : ''}${bound}/${total}`,
      complete ? 'emerald' : total ? 'gold' : 'muted');
    progress.setAttribute('aria-label', t('qpreset.stat_bound', { bound, total }));
    summary.append(progress);
    control.append(itemVisual(chapter.icon, '▤'), mcText('span', chapter.name, 'mc-qpreset-chapter-name'), summary);
    control.title = plainName({ name: chapter.name });
    control.classList.toggle('is-active', isActive);
    control.setAttribute('aria-pressed', String(isActive));
    actionData.set(control, chapter.id);
    return control;
  });
  if (chapters.length && !controls.length) controls.push(el('p', 'mc-qpreset-notice', t('qpreset.no_choice_chapters')));
  replace(rail, ...controls);
  if (focused != null) controls.find((control) => actionData.get(control) === focused)?.focus({ preventScroll: true });
  if (previous !== map.chapter) revealPresetChapter();
}

export function revealPresetChapter() {
  const { editor } = gtnhState;
  if (editor.mode === 'map') {
    editor.map.parts.chapters.querySelector('.is-active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
}

export function changePresetChapter(chapter, intent = null) {
  const { map } = gtnhState.editor;
  if (map.chapter !== chapter) {
    closePresetPopover();
    stopCanvasPan(map);
    stopCanvasCenter(map);
    map.lastJump = null;
    map.chapter = chapter;
    map.intent = intent;
    void refreshPresetMap();
  } else {
    map.intent = intent;
    if (!map.request && (map.status || map.loadedChapter !== chapter)) void refreshPresetMap();
    else if (!map.request) finishPresetMapJump();
  }
}

export function finishPresetMapJump() {
  const { editor, app } = gtnhState;
  const { map } = editor;
  const intent = map.intent;
  if (!intent || editor.mode !== 'map') return;
  map.intent = null;
  const id = intent.id ?? nextChoiceInChapter(map);
  if (map.canvas.nodes.get(id)?.choice) {
    map.lastJump = id;
    openPresetPopover(id, true);
  } else if (intent.chapters?.length) {
    const [chapter, ...chapters] = intent.chapters;
    changePresetChapter(chapter, { chapters });
  } else {
    app.showToast('info', t(intent.id == null ? 'qpreset.no_unbound_nodes' : 'qpreset.no_quest_node'));
    editor.mapTab.focus();
  }
}

export function nextChoiceInChapter(map) {
  const { editor } = gtnhState;
  const ids = [...map.canvas.nodes.keys()];
  const offset = ids.indexOf(editor.openPopover?.id ?? map.lastJump) + 1;
  return [...ids.slice(offset), ...ids.slice(0, offset)].find((id) => {
    const choice = map.canvas.nodes.get(id).choice;
    return choice && choice.state !== 'bound';
  });
}

export function nextUnboundPresetNode() {
  const { editor, app } = gtnhState;
  const { map } = editor;
  const id = nextChoiceInChapter(map);
  if (id != null) {
    map.lastJump = id;
    openPresetPopover(id, true);
    return;
  }
  const chapters = presetMapChapters();
  const offset = chapters.findIndex((chapter) => chapter.id === map.chapter) + 1;
  const [next, ...remaining] = [...chapters.slice(offset), ...chapters.slice(0, offset)]
    .filter((chapter) => chapter.id !== map.chapter && chapterNeedsChoice(chapter) && questEntries(chapter).length);
  if (next) changePresetChapter(next.id, { chapters: remaining.map((chapter) => chapter.id) });
  else app.showToast('info', t('qpreset.no_unbound_nodes'));
}

export function openPresetPopover(id, center = false) {
  const { editor } = gtnhState;
  const { map } = editor;
  const record = map.canvas.nodes.get(id);
  if (!record?.choice) return;
  setPresetDrawer(null, false);
  closePresetPopover();
  stopCanvasCenter(map);
  editor.openPopover = { id };
  renderPresetPopover();
  if (center || !presetNodeInStage(map, record)) centerCanvasNode(map, record, true);
  editor.popoverClose.focus({ preventScroll: true });
}

export function presetNodeInStage(map, record) {
  const frame = map.parts.stage.getBoundingClientRect();
  const node = record.button.getBoundingClientRect();
  return node.left >= frame.left && node.right <= frame.right && node.top >= frame.top && node.bottom <= frame.bottom;
}

export function closePresetPopover(restoreFocus = false) {
  const { editor } = gtnhState;
  if (!editor?.openPopover) return false;
  const record = editor.map.canvas.nodes.get(editor.openPopover.id);
  record?.button.classList.remove('is-selected');
  record?.button.setAttribute('aria-pressed', 'false');
  editor.openPopover = null;
  visible(editor.popover, false);
  replace(editor.popoverBody);
  hideTooltip();
  if (restoreFocus) (record?.button ?? editor.map.parts.stage).focus({ preventScroll: true });
  return true;
}

export function renderPresetPopover() {
  const { editor } = gtnhState;
  const { openPopover, map } = editor;
  const record = map.canvas.nodes.get(openPopover?.id);
  if (!record?.choice) {
    closePresetPopover(true);
    return;
  }
  record.button.classList.add('is-selected');
  record.button.setAttribute('aria-pressed', 'true');
  const { quest } = record;
  if (openPopover.quest !== quest) {
    openPopover.quest = quest;
    const body = editor.popoverBody;
    const focused = body.contains(document.activeElement) ? actionData.get(document.activeElement) : null;
    const scroll = body.scrollTop;
    const [status, tone] = presetQuestStatus(quest);
    replace(editor.popoverTitle, mcText('span', quest.name));
    badge(editor.popoverStatus, t(status), tone);
    replace(body, ...presetRewardGroups(quest));
    body.scrollTop = scroll;
    if (focused) {
      const control = [...body.querySelectorAll('button')].find((candidate) => {
        const choice = actionData.get(candidate);
        return choice.reward_id === focused.reward_id && choice.selection === focused.selection;
      });
      (control ?? editor.popoverClose).focus({ preventScroll: true });
    }
  }
  visible(editor.popover, true);
  positionPresetPopover();
}

export function presetPopoverPosition(anchor, frame, width, height) {
  const gap = 10;
  const padding = 8;
  const leftEdge = frame.left + padding;
  const rightEdge = frame.right - padding;
  const topEdge = frame.top + padding;
  const bottomEdge = frame.bottom - padding;
  let left = anchor.right + gap;
  let top = anchor.top;
  if (left + width > rightEdge) {
    left = anchor.left - gap - width;
    if (left < leftEdge) {
      left = (anchor.left + anchor.right - width) / 2;
      top = anchor.bottom + gap;
      if (top + height > bottomEdge) top = anchor.top - gap - height;
    }
  }
  return {
    left: Math.max(leftEdge, Math.min(left, rightEdge - width)),
    top: Math.max(topEdge, Math.min(top, bottomEdge - height)),
  };
}

export function positionPresetPopover() {
  const { map, popover, openPopover } = gtnhState.editor;
  const node = map.canvas.nodes.get(openPopover?.id)?.button;
  const stage = map.parts.stage;
  if (!node || popover.hidden || !stage.clientHeight || !stage.clientWidth) return;
  const wrap = stage.parentElement.getBoundingClientRect();
  const frame = stage.getBoundingClientRect();
  popover.style.maxHeight = `${Math.max(0, frame.height - 16)}px`;
  const { width, height } = popover.getBoundingClientRect();
  const { left, top } = presetPopoverPosition(node.getBoundingClientRect(), frame, width, height);
  Object.assign(popover.style, { left: `${left - wrap.left}px`, top: `${top - wrap.top}px` });
}

export async function runPresetAction(action, area = 'form') {
  const { editor, app } = gtnhState;
  if (editor.action || editor.root.hidden) return;
  const session = gtnhState.presetSession;
  const opening = editor.opening;
  const current = () => session === gtnhState.presetSession;
  const isOpen = () => current() && !editor.root.hidden && editor.opening === opening;
  const pending = {};
  editor.action = pending;
  if (area !== 'toast') editor[`${area}Status`] = null;
  renderPresetControls();
  try {
    await action(current, isOpen);
  } catch (error) {
    if (isOpen() && !cancelled(error) && error?.status !== 401) {
      const notice = presetError(error);
      if (area === 'toast') app.showToast('error', presetNoticeText(notice));
      else editor[`${area}Status`] = notice;
    }
  } finally {
    if (editor.action === pending) {
      editor.action = null;
      renderPresetControls();
    }
  }
}

export function rememberPreset(preset) {
  const { questBinding } = gtnhState;
  const summary = { ...preset, entry_count: Object.keys(preset.entries ?? {}).length };
  delete summary.entries;
  gtnhState.presetList = gtnhState.presetList.some((item) => item.id === preset.id)
    ? gtnhState.presetList.map((item) => item.id === preset.id ? summary : item)
    : [...gtnhState.presetList, summary];
  if (questBinding.id === preset.id) {
    Object.assign(questBinding, { name: preset.name, policy: preset.unmatched_policy });
  }
  if (gtnhState.presetListRequest) void loadPresetList();
  renderPresetBars();
  renderPresetList();
  refreshQuestSnapshots();
}

export function savePreset() {
  const { editor, app } = gtnhState;
  const id = editor.selected;
  const body = {
    name: editor.name.value.trim(),
    unmatched_policy: editor.policy.value,
    rules: editor.rules.value.split(/\r?\n/).map((rule) => rule.trim()).filter(Boolean),
  };
  void runPresetAction(async (current, isOpen) => {
    if (!body.name) {
      editor.formStatus = ['qpreset.name_required'];
      return;
    }
    const { preset } = await app.apiFetch(id ? presetUrl(id) : PRESET_API, { method: id ? 'PATCH' : 'POST', body });
    if (!current()) return;
    rememberPreset(preset);
    if (isOpen()) selectEditorPreset(preset.id, preset);
    app.showToast('success', t('qpreset.toast_saved'));
  });
}

export function duplicatePreset() {
  const { editor, app } = gtnhState;
  const id = editor.selected;
  void runPresetAction(async (current, isOpen) => {
    const { preset: source } = await app.apiFetch(presetUrl(id));
    if (!isOpen()) return;
    const suffix = t('qpreset.copy_suffix');
    const name = source.name.slice(0, 64 - suffix.length).replace(/[\uD800-\uDBFF]$/, '').trimEnd() + suffix;
    const { unmatched_policy, rules, entries } = source;
    const { preset } = await app.apiFetch(PRESET_API, {
      method: 'POST',
      body: { name, unmatched_policy, rules, entries },
    });
    if (!current()) return;
    rememberPreset(preset);
    if (isOpen()) selectEditorPreset(preset.id, preset);
    app.showToast('success', t('qpreset.toast_duplicated'));
  }, 'toast');
}

export function deletePreset() {
  const { editor, app, questBinding } = gtnhState;
  const { id, name } = editor.detail;
  void runPresetAction(async (current, isOpen) => {
    const confirmed = await app.confirmDialog({
      title: t('qpreset.delete_title'),
      message: t('qpreset.delete_confirm', { name }),
      confirmText: t('common.delete'),
      danger: true,
    });
    if (!confirmed || !isOpen()) return;
    await app.apiFetch(presetUrl(id), { method: 'DELETE' });
    if (!current()) return;
    gtnhState.presetList = gtnhState.presetList.filter((preset) => preset.id !== id);
    if (gtnhState.presetListRequest) void loadPresetList();
    if (questBinding.id === id) setPresetBinding(null);
    else renderPresetBars();
    if (!editor.root.hidden && editor.selected === id) selectEditorPreset(preferredPresetId());
    refreshQuestSnapshots();
    app.showToast('success', t('qpreset.toast_deleted'));
  });
}

export function capturePreset() {
  const { editor, app, activeId } = gtnhState;
  const instanceId = activeId;
  const presetId = editor.selected;
  void runPresetAction(async (current) => {
    const result = await app.apiMutateWithPin(
      presetInstanceUrl(instanceId, 'choice-preset/capture'),
      { preset_id: presetId, overwrite: true },
      instanceId,
    );
    if (!current()) return;
    await updatePresetEntries(result.preset);
    app.showToast('success', t('qpreset.toast_captured', result));
  }, 'toast');
}

export function exportPreset() {
  const { editor, app } = gtnhState;
  const { id, name } = editor.detail;
  void runPresetAction(async (_, isOpen) => {
    const data = await app.apiFetch(`${presetUrl(id)}/export`);
    if (!isOpen()) return;
    const slug = String(data.preset?.name || name).normalize('NFKC').toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '') || id;
    const url = URL.createObjectURL(new Blob([`${JSON.stringify(data, null, 2)}\n`], { type: 'application/json' }));
    const link = el('a');
    link.href = url;
    link.download = `preset-${slug}.json`;
    editor.root.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }, 'import');
}

export function importPreset() {
  const { editor, app } = gtnhState;
  const merge = Boolean(editor.detail && editor.importMerge.checked);
  const target = merge ? editor.selected : null;
  void runPresetAction(async (current, isOpen) => {
    let data;
    try {
      const raw = editor.importText.value.trim() || (await editor.importFile.files[0]?.text())?.trim();
      data = JSON.parse(raw);
      if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error();
    } catch (_) {
      if (isOpen()) editor.importStatus = ['qpreset.import_invalid'];
      return;
    }
    if (!isOpen()) return;
    const { preset } = await app.apiFetch(`${PRESET_API}/import`, {
      method: 'POST',
      body: { data, target_preset_id: target, merge },
    });
    if (!current()) return;
    rememberPreset(preset);
    if (isOpen()) {
      resetPresetImport();
      setPresetDrawer(null);
      selectEditorPreset(preset.id, preset);
    }
    app.showToast('success', t('qpreset.toast_imported'));
  }, 'import');
}

export function editPresetEntry({ quest_id, reward_id, selection, remove, conflict }, fromPopover) {
  const { editor, app, activeId } = gtnhState;
  const instanceId = activeId;
  const id = editor.selected;
  const opened = fromPopover ? editor.openPopover : null;
  const singleGroup = editor.map.canvas.nodes.get(opened?.id)?.choice?.rewards.length === 1;
  void runPresetAction(async (current, isOpen) => {
    const body = { quest_id, reward_id };
    const { preset } = await app.apiFetch(`${presetUrl(id)}/entries`, {
      method: remove ? 'DELETE' : 'PUT',
      body: remove ? body : { ...body, selection, instance_id: instanceId },
    });
    if (!current()) return;
    const samePopover = () => opened && isOpen() && editor.openPopover === opened;
    if (samePopover() && remove && singleGroup && !conflict) closePresetPopover(true);
    await updatePresetEntries(preset, () => {
      if (samePopover() && !remove && editor.map.canvas.nodes.get(opened.id)?.choice?.state === 'bound') {
        closePresetPopover(true);
      }
    });
    app.showToast('success', t(remove ? 'qpreset.toast_entry_removed' : 'qpreset.toast_entry_saved'));
  }, fromPopover ? 'toast' : 'catalog');
}

export function updatePresetEntries(preset, afterGraph) {
  const { editor } = gtnhState;
  rememberPreset(preset);
  if (!editor.root.hidden && editor.selected === preset.id) {
    editor.detail = preset;
    return refreshPresetPreview({ afterGraph });
  }
}
