import {
  PAGE_SIZE, actionData, array, badge, button, changeFilter, chip, el,
  gtnhState, itemVisual, mcText, occupied, pageOf, questRepeatBadges, render,
  renderPage, renderProgress, replace, setBlocked, shown, snapshot,
  syncProgressSummary, t, updateButtons, usable, views, visible, write,
} from './shared.mjs';
import {
  centerCanvasNode, questEntries, questState, questVisual, renderQuestGraph,
  stopCanvasPan,
} from './canvas2d.mjs';
import {
  loadPresetList, markPresetChoice, markPresetConflict, refreshPresetPreview,
  renderQuestPresetBar,
} from './choice_presets.mjs';

export const questPresetBar = `
    <div class="mc-qpreset-bar">
      <label class="mc-qpreset-picker">
        <span data-i18n="qpreset.bar_label">Choice Preset</span>
        <select class="mc-select mc-qpreset-select" data-part="preset-select" data-write>
          <option value="" data-i18n="qpreset.none">None (Manual)</option>
        </select>
      </label>
      <span class="mc-badge" data-part="preset-policy" hidden></span>
      <label class="mc-qpreset-check" data-part="record-preset-wrap"><input type="checkbox" class="mc-checkbox" data-part="record-preset" disabled> <span data-i18n="qpreset.record_clicks">Record clicks to preset</span></label>
      <label class="mc-qpreset-check mc-qpreset-only-check" data-part="preset-only-wrap"><input type="checkbox" class="mc-checkbox" data-part="preset-only" disabled> <span data-i18n="qpreset.preset_only">Preset choice quests only</span></label>
      <button type="button" class="mc-btn mc-btn-sm" data-action="manage-presets" aria-haspopup="dialog" aria-controls="quest-presets-modal" data-i18n="qpreset.manage">Manage Presets</button>
    </div>`;

export const questsShell = `
    <div class="mc-toolbar">
      <span class="mc-badge" data-part="sync-status"></span>
      <span class="mc-badge" data-part="space"></span>
      <span class="mc-badge" data-part="claimable"></span>
      <span class="mc-badge" data-part="repeat-summary" hidden></span>
      <input type="search" data-part="search" aria-label="Search quests..." data-i18n-aria="quest.search" placeholder="Search quests..." data-i18n-placeholder="quest.search">
      <label><input type="checkbox" data-part="only"> <span data-i18n="quest.only_claimable">Claimable only</span></label>
      <label data-part="auto-choice-wrap"><input type="checkbox" data-part="auto-choice" checked> <span data-i18n="quest.auto_choice">Auto-pick choice rewards</span></label>
      <button type="button" class="mc-btn" data-action="sync" data-write data-i18n="quest.sync">Sync</button>
      <button type="button" class="mc-btn" data-action="detect" data-write data-i18n="quest.detect">Detect</button>
      <button type="button" class="mc-btn mc-btn-primary" data-action="claim-all" data-write data-i18n="quest.claim_all">Claim All</button>
      <button type="button" class="mc-btn mc-btn-gold" data-action="claim-all-drop" data-write data-i18n="quest.claim_all_drop">Claim All &amp; Drop</button>
    </div>
    ${questPresetBar}
    <div data-part="progress"></div>
    <div class="mc-book-layout">
      <div class="mc-chapter-list" data-part="chapters"></div>
      <div>
        <div class="mc-quest-list" data-part="list"></div>
        <button type="button" class="mc-btn" data-action="previous" hidden data-i18n="gtnh.prev_page">Previous</button>
        <span data-part="page" hidden></span>
        <button type="button" class="mc-btn" data-action="more" hidden data-i18n="gtnh.load_more">Load More (+60)</button>
      </div>
    </div>`;

export const quests2dShell = `
    <div class="mc-toolbar">
      <span class="mc-badge" data-part="sync-status"></span>
      <span class="mc-badge" data-part="space"></span>
      <span class="mc-badge" data-part="claimable"></span>
      <span class="mc-badge" data-part="repeat-summary" hidden></span>
      <button type="button" class="mc-btn" data-action="sync" data-write data-i18n="quest.sync">Sync</button>
      <button type="button" class="mc-btn" data-action="detect" data-write data-i18n="quest.detect">Detect</button>
      <button type="button" class="mc-btn mc-btn-primary" data-action="claim-all" data-write data-i18n="quest.claim_chapter">Claim Chapter</button>
      <button type="button" class="mc-btn mc-btn-gold" data-action="claim-all-drop" data-write data-i18n="quest.claim_chapter_drop">Claim Chapter &amp; Drop</button>
      <label data-part="auto-choice-wrap"><input type="checkbox" data-part="auto-choice" checked> <span data-i18n="quest.auto_choice_first">Auto-pick first choice</span></label>
      <div class="mc-q2d-zoom" role="group" aria-label="Canvas zoom" data-i18n-aria="quest.2d_zoom_aria">
        <button type="button" class="mc-btn mc-btn-sm" data-action="zoom-out" aria-label="Zoom -" data-i18n-aria="quest.zoom_out">−</button>
        <button type="button" class="mc-btn mc-btn-sm" data-action="zoom-reset" data-part="zoom" aria-label="Reset zoom to 100%" data-i18n-aria="quest.2d_zoom_reset_aria">100%</button>
        <button type="button" class="mc-btn mc-btn-sm" data-action="zoom-in" aria-label="Zoom +" data-i18n-aria="quest.zoom_in">+</button>
        <button type="button" class="mc-btn mc-btn-sm" data-action="fit" data-i18n="quest.fit">Fit View</button>
        <button type="button" class="mc-btn mc-btn-sm mc-q2d-inspector-toggle" data-action="toggle-inspector" data-i18n="q2d.inspector_toggle">Details</button>
      </div>
    </div>
    ${questPresetBar}
    <div data-part="progress"></div>
    <div class="mc-q2d-layout">
      <nav class="mc-q2d-chapters" data-part="chapters" aria-label="Quest chapters" data-i18n-aria="quest.2d_chapters_aria"></nav>
      <div class="mc-q2d-stage" data-part="stage" role="region" tabindex="0" aria-label="Quest graph — drag or use arrow keys to pan, scroll to zoom" data-i18n-aria="quest.2d_stage_aria">
        <div class="mc-q2d-viewport" data-part="viewport">
          <svg class="mc-q2d-edges" data-part="edges" width="1" height="1" aria-hidden="true"></svg>
          <div data-part="nodes"></div>
        </div>
        <p class="mc-q2d-empty" data-part="empty"></p>
        <div class="mc-q2d-fabs" role="group" aria-label="Canvas quick controls">
          <button type="button" class="mc-btn mc-q2d-fab" data-action="next-claimable" aria-label="Jump to next claimable quest" data-i18n-aria="q2d.fab_next" title="Jump to next claimable quest" data-i18n-title="q2d.fab_next">★</button>
          <button type="button" class="mc-btn mc-q2d-fab" data-action="fit" aria-label="Fit view" data-i18n-aria="q2d.fab_fit" title="Fit view" data-i18n-title="q2d.fab_fit">⊞</button>
        </div>
      </div>
      <aside class="mc-subpanel mc-q2d-inspector" data-part="inspector-shell" data-snap="collapsed" aria-label="Quest details" data-i18n-aria="quest.2d_inspector_aria">
        <button type="button" class="mc-q2d-sheet-bar" data-action="cycle-sheet" data-part="sheet-handle" aria-label="Toggle quest details sheet" data-i18n-aria="q2d.sheet_toggle">
          <span class="mc-sheet-handle" aria-hidden="true"></span>
          <span class="mc-q2d-sheet-title" data-part="sheet-title"></span>
        </button>
        <div class="mc-q2d-inspector-body" data-part="inspector"></div>
      </aside>
    </div>`;

export function formatQuestCooldown(seconds) {
  const total = Math.max(0, Math.ceil(Number(seconds) || 0));
  if (total >= 86400) {
    const days = Math.floor(total / 86400);
    const hours = Math.floor((total % 86400) / 3600);
    return hours > 0 ? `${days}d ${hours}h` : `${days}d`;
  }
  if (total >= 3600) {
    const hours = Math.floor(total / 3600);
    const mins = Math.floor((total % 3600) / 60);
    return mins > 0 ? `${hours}h ${mins}m` : `${hours}h`;
  }
  if (total >= 60) {
    const mins = Math.floor(total / 60);
    const secs = total % 60;
    return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
  }
  return `${total}s`;
}

export function questRepeatRemaining(quest, syncedAtSec = 0, nowSec = Date.now() / 1000) {
  if (!quest || !quest.repeatable) return null;
  if (Number.isFinite(quest.next_claim_at) && quest.next_claim_at > 0) {
    const targetSec = quest.next_claim_at > 1e11 ? quest.next_claim_at / 1000 : quest.next_claim_at;
    return Math.max(0, Math.ceil(targetSec - nowSec));
  }
  if (Number.isFinite(quest.repeat_cooldown_seconds) && quest.repeat_cooldown_seconds > 0) {
    const elapsed = Number.isFinite(syncedAtSec) && syncedAtSec > 0 ? Math.max(0, nowSec - syncedAtSec) : 0;
    return Math.max(0, Math.ceil(quest.repeat_cooldown_seconds - elapsed));
  }
  return 0;
}

export function updateQuestRepeatBadge(node, quest, syncedAtSec, nowSec = Date.now() / 1000) {
  const rem = questRepeatRemaining(quest, syncedAtSec, nowSec);
  if (rem === null) {
    visible(node, false);
    return node;
  }
  const state = rem > 0 ? 'cooldown' : 'ready';
  const text = rem > 0
    ? t('quest.repeat_cooldown', { time: formatQuestCooldown(rem) })
    : t('quest.repeat_ready');
  if (node.textContent !== text || node.dataset.repeatBadge !== state) {
    badge(node, text, rem > 0 ? 'gold' : 'emerald');
    node.classList.add('mc-quest-repeat-badge');
    node.dataset.repeatBadge = state;
  }
  return node;
}

export function questRepeatBadge(quest, syncedAtSec = 0) {
  const node = el('span');
  const originSec = Number.isFinite(syncedAtSec) && syncedAtSec > 0 ? syncedAtSec : Date.now() / 1000;
  questRepeatBadges.set(node, { quest, syncedAtSec: originSec });
  return updateQuestRepeatBadge(node, quest, originSec);
}

export function renderQuestSummaryRepeat(view, data, nowSec = Date.now() / 1000) {
  const part = view.parts['repeat-summary'];
  if (!part) return;
  const count = Number(data?.repeatable_cooldown_count) || 0;
  if (count <= 0 || data?.next_repeat_ready_in == null) {
    part.removeAttribute('title');
    delete part.dataset.repeatState;
    visible(part, false);
    return;
  }
  const syncedAt = view.live && Object.prototype.hasOwnProperty.call(view.live, 'next_repeat_ready_in')
    ? view.liveSyncedAtSec
    : view.dataSyncedAtSec;
  const elapsed = Number.isFinite(syncedAt) && syncedAt > 0 ? Math.max(0, nowSec - syncedAt) : 0;
  const rem = Math.max(0, Math.ceil((Number(data.next_repeat_ready_in) || 0) - elapsed));
  const state = rem > 0 ? 'cooldown' : 'ready';
  const text = rem > 0
    ? t('quest.repeat_summary', { time: formatQuestCooldown(rem) })
    : t('quest.repeat_summary_ready');
  const title = t('quest.repeat_summary_title', { count });
  if (part.textContent !== text || part.dataset.repeatState !== state) {
    badge(part, text, rem > 0 ? 'gold' : 'emerald');
    part.dataset.repeatState = state;
  } else {
    visible(part, true);
  }
  if (part.title !== title) part.title = title;
}

export function renderQuestRepeatClock(view) {
  if (!view || !usable(view)) return;
  const nowSec = Date.now() / 1000;
  renderQuestSummaryRepeat(view, snapshot(view), nowSec);
  for (const node of view.root.querySelectorAll('[data-repeat-badge]')) {
    const meta = questRepeatBadges.get(node);
    if (meta) updateQuestRepeatBadge(node, meta.quest, meta.syncedAtSec, nowSec);
  }
}

export function renderQuestSummary(view, data) {
  renderQuestPresetBar(view);
  const { active } = gtnhState;
  const isOnline = active?.in_game === 'online' || active?.in_game === true;
  const syncing = Boolean(data.sync_progress?.active || (!data.synced && isOnline));
  const syncLabel = t('quest.syncing_lib');
  const showingProgress = renderProgress(view, syncLabel, data.sync_progress, syncing);
  if (showingProgress) {
    badge(view.parts['sync-status'], syncProgressSummary(syncLabel, data.sync_progress).badgeText, 'gold');
  } else {
    badge(
      view.parts['sync-status'],
      data.synced ? t('quest.sync_done', { count: shown(data.total_quests) }) : t('quest.sync_pending'),
      data.synced ? 'emerald' : 'muted',
    );
  }
  badge(view.parts.space, t('inv.space', { count: shown(data.free_slots) }));
  badge(
    view.parts.claimable,
    t('quest.claimable_badge', { count: shown(data.claimable_count) }),
    data.claimable_count > 0 ? 'emerald' : '',
  );
  renderQuestSummaryRepeat(view, data);
}

export function renderQuests(view, data, full) {
  renderQuestSummary(view, data);
  if (!full) return;
  const chapters = [['', t('quest.all_chapters'), '', data.total_quests, data.claimable_count]];
  for (const chapter of array(data.chapters)) {
    chapters.push([String(chapter.id), chapter.name, chapter.desc, chapter.quest_count, chapter.claimable_count]);
  }
  const chapterNodes = chapters.map(([id, name, desc, total, claimable]) => {
    const control = button('', 'chapter', 'mc-chapter-btn');
    actionData.set(control, id);
    control.classList.toggle('is-active', id === view.chapter);
    control.setAttribute('aria-pressed', String(id === view.chapter));
    if (desc) control.title = String(desc).replace(/§[0-9a-fk-or]/gi, '');
    control.append(
      mcText('span', name),
      badge(el('span'), t('quest.chapter_claimable', { count: shown(claimable) }), claimable > 0 ? 'emerald' : 'muted'),
      badge(el('span'), t('quest.chapter_total', { count: shown(total) }), 'muted'),
    );
    return control;
  });
  replace(view.parts.chapters, ...chapterNodes);
  const entries = array(data.quests);
  let rows = entries;
  if (data.matched_quests == null) {
    rows = pageOf(view, entries);
  } else {
    const start = data.offset ?? view.page * PAGE_SIZE;
    renderPage(view, start, start + entries.length, data.matched_quests);
  }
  const cards = rows.map(questCard);
  if (view.data && !cards.length) cards.push(el('p', '', t('quest.empty')));
  replace(view.parts.list, ...cards);
}

export function questCard(quest) {
  const card = el('article', 'mc-quest-card');
  card.classList.toggle('is-claimable', Boolean(quest.can_claim && !quest.claimed));
  card.classList.toggle('is-claimed', Boolean(quest.claimed));
  const header = el('header', 'mc-quest-header');
  const [status, tone] = quest.claimed ? [t('quest.status_claimed'), 'muted']
    : quest.can_claim ? [t('quest.status_claimable'), 'emerald']
      : quest.completed ? [t('quest.status_completed'), 'gold'] : [t('quest.status_incomplete'), 'muted'];
  header.append(badge(el('span'), status, tone), mcText('strong', quest.name, 'mc-quest-title'));
  if (quest.repeatable) header.append(questRepeatBadge(quest, views.quests?.dataSyncedAtSec));
  card.append(header);
  if (quest.desc) card.append(mcText('p', quest.desc, 'mc-quest-desc'));
  const rewards = questRewards(quest);
  if (rewards.childElementCount) card.append(rewards);
  if (quest.can_claim && !quest.claimed) card.append(questClaimButtons(quest));
  return card;
}

export function questRewards(quest, inspect = false) {
  const rewards = el('div', 'mc-quest-rewards');
  for (const reward of array(quest.rewards)) {
    if (reward.reward_id === 'bq_standard:choice') {
      const choices = el('div', 'mc-quest-choices');
      if (inspect) {
        const unselected = reward.selection == null && reward.preset_selection == null && !quest.claimed;
        choices.classList.toggle('needs-choice', unselected);
        choices.append(badge(el('span'), unselected ? t('quest.choice_unselected') : t('quest.choice_reward'), unselected ? 'gold' : 'muted'));
      } else choices.append(el('span', '', t('quest.choice_reward')));
      markPresetConflict(choices, reward);
      array(reward.choices).forEach((item, selection) => {
        if (!occupied(item)) return;
        const control = chip(item, true);
        const selected = reward.selection === selection;
        control.classList.toggle('is-selected', selected);
        control.setAttribute('aria-pressed', String(selected));
        markPresetChoice(control, reward, selection);
        if (inspect && selected) control.append(el('span', 'mc-q2d-check', '✓'));
        setBlocked(control, quest.claimed);
        actionData.set(control, { quest_id: quest.id, reward_id: reward.index, selection });
        choices.append(control);
      });
      rewards.append(choices);
    } else if (!inspect || reward.reward_id === 'bq_standard:item') {
      rewards.append(...array(reward.items).filter(occupied).map((item) => chip(item)));
    }
  }
  return rewards;
}

export function questClaimButtons(quest) {
  const row = el('div', 'mc-quest-actions');
  const claimBtn = button(t('quest.claim'), 'claim', 'mc-btn mc-btn-primary', true);
  const dropBtn = button(t('quest.claim_drop'), 'claim-drop', 'mc-btn mc-btn-gold', true);
  actionData.set(claimBtn, quest);
  actionData.set(dropBtn, quest);
  row.append(claimBtn, dropBtn);
  return row;
}

export function questDropMessage(result) {
  return t('quest.toast_drop_msg', { items: result.dropped_items ?? 0, slots: result.dropped_slots ?? 0 });
}

export function questClaimMessage(result, quest, dropAfterClaim) {
  const count = Array.isArray(result.claimed_ids) ? result.claimed_ids.length : null;
  const details = [];
  for (const [field, key] of [
    ['preset_applied_count', 'qpreset.claim_applied'],
    ['skipped_unmatched_count', 'qpreset.claim_unmatched'],
    ['skipped_conflict_count', 'qpreset.claim_conflicts'],
  ]) {
    if (result[field] > 0) details.push(t(key, { count: result[field] }));
  }
  if (dropAfterClaim && (count > 0 || result.dropped_items > 0 || result.dropped_slots > 0)) {
    details.push(t('qpreset.claim_dropped', { items: result.dropped_items ?? 0, slots: result.dropped_slots ?? 0 }));
  }
  if (count === 0) {
    const empty = t('qpreset.none_claimed');
    return details.length ? `${empty} (${details.join(' · ')})` : empty;
  }
  const summary = count != null ? t('qpreset.claimed', { count })
    : t(quest ? 'quest.toast_claim_one' : 'quest.toast_claim_all');
  if (count == null && dropAfterClaim && !details.length) return questDropMessage(result);
  return [summary, ...details].join(' · ');
}

export function claim(view, quest, dropAfterClaim = false) {
  const target = quest ? { quest_id: quest.id } : { chapter_id: view.chapter || null };
  const boundPresetId = gtnhState.questBinding.id;
  void write(
    view,
    quest ? '/claim' : '/claim-all',
    {
      ...target,
      force: false,
      use_preset: true,
      force_choice: boundPresetId ? false : view.parts['auto-choice'].checked,
      ...(!quest && { preset_only: Boolean(boundPresetId && view.parts['preset-only']?.checked) }),
      drop_after_claim: dropAfterClaim,
    },
    (result) => questClaimMessage(result, quest, dropAfterClaim),
    { claim: true, inventory: true, estimated: quest?.estimated_slots },
  );
}

export function chooseQuestReward(view, body) {
  const record_to_preset = Boolean(gtnhState.questBinding.id && view.parts['record-preset'].checked);
  void write(
    view,
    '/choice',
    { ...body, record_to_preset },
    (result) => t(result.recorded_to_preset ? 'qpreset.toast_recorded' : 'quest.toast_choice_saved'),
    {
      after: (result) => {
        if (result.recorded_to_preset) void loadPresetList();
        refreshPresetPreview();
      },
    },
  );
}

export function renderQuestChapters2D(view, chapters) {
  const signature = JSON.stringify([view.chapter, chapters.map(({ id, name, icon, quest_count, claimable_count }) =>
    [id, name, icon, quest_count, claimable_count])]);
  if (view.canvas.chapterSignature === signature) return;
  view.canvas.chapterSignature = signature;
  const focused = view.parts.chapters.contains(document.activeElement) ? actionData.get(document.activeElement) : null;
  let restoreFocus;
  const controls = chapters.map((chapter) => {
    const id = String(chapter.id);
    const control = button('', 'chapter', 'mc-chapter-btn mc-q2d-chapter');
    const counts = el('span', 'mc-q2d-chapter-counts');
    counts.append(
      badge(el('span'), t('quest.chapter_claimable', { count: shown(chapter.claimable_count) }), chapter.claimable_count > 0 ? 'emerald' : 'muted'),
      badge(el('span'), t('quest.chapter_total', { count: shown(chapter.quest_count) }), 'muted'),
    );
    control.append(itemVisual(chapter.icon, '▤'), mcText('span', chapter.name), counts);
    control.classList.toggle('is-active', id === view.chapter);
    control.setAttribute('aria-pressed', String(id === view.chapter));
    actionData.set(control, id);
    if (id === focused) restoreFocus = control;
    return control;
  });
  replace(view.parts.chapters, ...controls);
  restoreFocus?.focus({ preventScroll: true });
}

export function setQuestSheetSnap(view, snap) {
  const shell = view?.parts?.['inspector-shell'];
  if (!shell) return;
  const next = ['collapsed', 'half', 'full'].includes(snap) ? snap : 'collapsed';
  view.sheetSnap = next;
  shell.dataset.snap = next;
}

export function cycleQuestSheetSnap(view) {
  const order = ['collapsed', 'half', 'full'];
  const curr = view?.sheetSnap || 'collapsed';
  setQuestSheetSnap(view, order[(order.indexOf(curr) + 1) % order.length]);
}

export function jumpNextClaimable2D(view) {
  const nodes = view?.canvas?.nodes;
  if (!nodes?.size) return;
  const claimables = [...nodes.entries()].filter(([, { quest }]) => quest.can_claim && !quest.claimed);
  if (!claimables.length) return;
  const idx = claimables.findIndex(([id]) => id === view.selected);
  const [nextId] = claimables[(idx + 1) % claimables.length];
  selectQuest2D(view, nextId, true);
  if (typeof window !== 'undefined' && window.innerWidth < 768) setQuestSheetSnap(view, 'half');
}

export function renderQuestInspector(view, quest) {
  const part = view.parts.inspector;
  const sheetTitle = view.parts['sheet-title'];
  if (sheetTitle) sheetTitle.textContent = quest ? String(quest.name || '').replace(/§./g, '') : t('quest.2d_inspector_title');
  if (view.canvas.inspected === quest) return;
  view.canvas.inspected = quest;
  if (!quest) {
    replace(part, el('strong', '', t('quest.2d_inspector_title')), el('p', '', t('quest.2d_select_hint')));
    return;
  }
  const [, status, tone] = questState(quest);
  const title = el('header', 'mc-q2d-title');
  const labels = el('div', 'mc-q2d-details');
  labels.append(mcText('strong', quest.name), badge(el('span'), status, tone));
  if (quest.is_main) labels.append(badge(el('span'), t('quest.main_quest'), 'gold'));
  if (quest.repeatable) labels.append(questRepeatBadge(quest, view.dataSyncedAtSec));
  title.append(questVisual(quest), labels);
  const details = [
    title,
    el('div', 'mc-q2d-progress', t('quest.2d_tasks_progress', {
      done: quest.completed_task_count ?? 0,
      total: quest.task_count ?? quest.tasks_count ?? 0,
    })),
  ];
  if (quest.desc) details.push(mcText('p', quest.desc, 'mc-q2d-description'));

  if (array(quest.prerequisites).length) {
    const group = el('div', 'mc-q2d-details');
    const prereqs = el('div', 'mc-q2d-prereqs');
    group.append(el('strong', '', t('quest.2d_prereqs')), prereqs);
    const chapters = array(view.data?.chapters);
    for (const id of quest.prerequisites.map(String)) {
      const local = view.canvas.nodes.get(id)?.quest;
      const chapter = local ? null : chapters.find((candidate) => String(candidate.id) !== view.chapter
        && questEntries(candidate).some((entry) => String(entry.quest_id) === id));
      const control = button('', 'jump-quest', 'mc-btn mc-btn-sm');
      control.append(mcText('span', local?.name ?? (chapter ? `${chapter.name} · ${id.slice(0, 8)}` : id.slice(0, 8))));
      control.disabled = !local && !chapter;
      if (chapter) control.title = t('quest.2d_jump_prereq');
      actionData.set(control, { id, chapter: chapter ? String(chapter.id) : view.chapter });
      prereqs.append(control);
    }
    details.push(group);
  }
  const rewards = questRewards(quest, true);
  if (rewards.childElementCount) details.push(el('strong', '', t('quest.rewards')), rewards);
  if (quest.can_claim && !quest.claimed) {
    const footer = el('footer', 'mc-q2d-claim');
    footer.append(questClaimButtons(quest), el('small', '', t('quest.2d_drop_safe_hint')));
    details.push(footer);
  }
  const selectedChoice = part.contains(document.activeElement) && document.activeElement.matches('[data-action="choice"]')
    ? actionData.get(document.activeElement) : null;
  replace(part, ...details);
  if (selectedChoice?.quest_id === quest.id) {
    const control = [...part.querySelectorAll('[data-action="choice"]')].find((node) => {
      const choice = actionData.get(node);
      return choice.reward_id === selectedChoice.reward_id && choice.selection === selectedChoice.selection;
    });
    control?.focus({ preventScroll: true });
  }
}

export function selectQuest2D(view, id, focus = false, fromTap = false) {
  const { canvas } = view;
  const record = canvas.nodes.get(id);
  if (!record) return;
  view.selected = id;
  for (const [key, { button: nodeBtn }] of canvas.nodes) {
    const selected = key === id;
    nodeBtn.classList.toggle('is-selected', selected);
    nodeBtn.setAttribute('aria-pressed', String(selected));
  }
  renderQuestInspector(view, record.quest);
  updateButtons(view);
  if (fromTap && typeof window !== 'undefined' && window.innerWidth < 768) {
    setQuestSheetSnap(view, 'half');
  }
  if (focus) {
    centerCanvasNode(view, record);
    record.button.focus({ preventScroll: true });
  }
}

export function renderQuests2D(view, data) {
  renderQuestSummary(view, data);
  renderQuestChapters2D(view, array(data.chapters));
  const chapter = view.loadedChapter === view.chapter
    ? array(view.data?.chapters).find((entry) => String(entry.id) === view.chapter) : null;
  renderQuestGraph(view, chapter);
  const { canvas, parts } = view;
  visible(parts.empty, !canvas.nodes.size);
  if (!canvas.nodes.size) {
    parts.empty.textContent = chapter ? t('quest.2d_empty_layout')
      : view.chapter ? t('quest.2d_loading_layout') : t('quest.2d_unsynced_layout');
    renderQuestInspector(view, null);
  } else {
    const jump = canvas.jump;
    canvas.jump = null;
    const firstClaimable = [...canvas.nodes].find(([, { quest }]) => quest.can_claim && !quest.claimed)?.[0];
    const id = canvas.nodes.has(view.selected) ? view.selected : firstClaimable ?? canvas.nodes.keys().next().value;
    selectQuest2D(view, id, jump === id);
  }
  for (const action of ['claim-all', 'claim-all-drop']) {
    setBlocked(view.root.querySelector(`[data-action="${action}"]`), !chapter);
  }
  for (const control of view.root.querySelectorAll('.mc-q2d-zoom button:not([data-action="toggle-inspector"])')) {
    control.disabled = !canvas.bounds;
  }
}

export function changeQuestChapter2D(view, chapter, jump = null) {
  if (view.chapter === chapter) {
    if (jump) selectQuest2D(view, jump, true);
    return;
  }
  stopCanvasPan(view);
  view.chapter = chapter;
  view.selected = jump;
  view.canvas.jump = jump;
  render(view);
  changeFilter(view);
}
