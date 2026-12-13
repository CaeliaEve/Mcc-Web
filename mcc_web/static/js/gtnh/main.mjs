import {
  actionData, clearVisualTimers, gtnhHooks, gtnhState, hideTooltip, invalidate,
  load, mount, newQuestBinding, publishBadges, questViews, render, renderGate,
  replace, scheduleRefresh, snapshot, syncBadges, t, turnPage, usable, views,
  write,
} from './shared.mjs';
import {
  clearDragState, mountInventoryView, renderContainer, renderInventory,
  renderInventorySubTab,
} from './inventory.mjs';
import {
  fitCanvas, questEntries, setupQuestCanvas, stopCanvasPan, zoomCanvas,
} from './canvas2d.mjs';
import {
  changeQuestChapter2D, chooseQuestReward, claim, cycleQuestSheetSnap,
  jumpNextClaimable2D, questDropMessage, questRepeatBadge, quests2dShell,
  questsShell, renderQuestRepeatClock, renderQuests, renderQuests2D,
  selectQuest2D, setQuestSheetSnap,
} from './quests.mjs';
import {
  closePresetEditor, handleEscape, loadPresetList, openPresetEditor,
  refreshPresetCatalog, refreshPresetPreview, refreshQuestSnapshots,
  renderPresetBars, renderPresetCatalog, renderPresetControls, renderPresetList,
  renderPresetMap, resetPresetFilters, setPresetBinding, setupPresetEditor,
  setupQuestPresetBar, syncPresetSnapshot,
} from './choice_presets.mjs';
import {
  buyTrade, changeAutoTargets, loadMissingTargets, renderCoordinates,
  renderCoordsDrawer, renderVending, renderVendingSubTab, runAutoBuy,
  saveCoordinates, setupVending, toggleAutoTarget, vendingDropMessage,
  vendingShell, walletMode,
} from './vending.mjs';

let initialized = false;

export function initGtnhViews(app = typeof window !== 'undefined' ? window.GtnhApp : null) {
  if (initialized || !app) return false;
  initialized = true;
  gtnhState.app = app;

  Object.assign(gtnhHooks, {
    renderInventory,
    renderContainer,
    renderQuests,
    renderQuests2D,
    renderVending,
    loadMissingTargets,
    questEntries,
    syncPresetSnapshot,
    renderPresetBars,
    refreshQuestSnapshots,
    questDropMessage,
  });

  const inventory = gtnhState.inventory = mountInventoryView();

  const questActions = {
    sync: (view) => void write(view, '/sync', { config: true, progress: true }, t('quest.toast_synced')),
    detect: (view) => void write(view, '/detect', {}, t('quest.toast_detected')),
    choice: chooseQuestReward,
    'manage-presets': (_view, _, control) => openPresetEditor(control),
    claim,
    'claim-drop': (view, quest) => claim(view, quest, true),
    'claim-all': (view) => claim(view),
    'claim-all-drop': (view) => claim(view, null, true),
  };

  mount('quests', questsShell, {
    ...questActions,
    chapter: (view, id) => {
      if (view.chapter === id) return;
      view.chapter = id;
      for (const node of view.parts.chapters.querySelectorAll('button')) {
        const selected = actionData.get(node) === id;
        node.classList.toggle('is-active', selected);
        node.setAttribute('aria-pressed', String(selected));
      }
      view.page = 0;
      view.dirty = true;
      if (gtnhState.tab === view.key) void load(view);
    },
    previous: (view) => turnPage(view, -1),
    more: (view) => turnPage(view, 1),
  });

  const quests2d = gtnhState.quests2d = mount('quests-2d', quests2dShell, {
    ...questActions,
    chapter: changeQuestChapter2D,
    'select-quest': (view, id) => selectQuest2D(view, id, false, true),
    'jump-quest': (view, { id, chapter }) => changeQuestChapter2D(view, chapter, id),
    'zoom-out': (view) => zoomCanvas(view, view.canvas.scale / 1.25),
    'zoom-reset': (view) => zoomCanvas(view, 1),
    'zoom-in': (view) => zoomCanvas(view, view.canvas.scale * 1.25),
    fit: fitCanvas,
    'next-claimable': jumpNextClaimable2D,
    'cycle-sheet': cycleQuestSheetSnap,
    'toggle-inspector': (view, _, control) => {
      const shell = view.parts['inspector-shell'];
      if (!shell) return;
      if (typeof window !== 'undefined' && window.innerWidth < 768) {
        cycleQuestSheetSnap(view);
      } else {
        const opened = shell.classList.toggle('is-tablet-open');
        control?.setAttribute('aria-expanded', String(opened));
      }
    },
  }, { apiKey: 'quests' });
  if (quests2d) {
    setupQuestCanvas(quests2d);
    const handle = quests2d.parts['sheet-handle'];
    if (handle) {
      let sheetDrag = null;
      handle.addEventListener('pointerdown', (event) => {
        if (window.innerWidth >= 768 || event.button !== 0) return;
        sheetDrag = { id: event.pointerId, y0: event.clientY, moved: false };
      });
      handle.addEventListener('pointermove', (event) => {
        if (!sheetDrag || event.pointerId !== sheetDrag.id) return;
        if (Math.abs(event.clientY - sheetDrag.y0) > 10) sheetDrag.moved = true;
      });
      const finishSheet = (event) => {
        if (!sheetDrag || event.pointerId !== sheetDrag.id) return;
        const dy = event.clientY - sheetDrag.y0;
        const { moved } = sheetDrag;
        sheetDrag = null;
        if (!moved) return;
        if (dy < -36) setQuestSheetSnap(quests2d, quests2d.sheetSnap === 'collapsed' ? 'half' : 'full');
        else if (dy > 36) setQuestSheetSnap(quests2d, quests2d.sheetSnap === 'full' ? 'half' : 'collapsed');
      };
      handle.addEventListener('pointerup', finishSheet);
      handle.addEventListener('pointercancel', finishSheet);
    }
  }
  for (const view of questViews()) setupQuestPresetBar(view);
  setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return;
    if (gtnhState.tab === 'quests' || gtnhState.tab === 'quests-2d') {
      renderQuestRepeatClock(views[gtnhState.tab]);
    }
  }, 1000);
  app.onVisibilityChange?.((vis) => {
    if (vis && (gtnhState.tab === 'quests' || gtnhState.tab === 'quests-2d')) {
      renderQuestRepeatClock(views[gtnhState.tab]);
    }
  });
  const editor = setupPresetEditor();

  const vending = gtnhState.vending = mount('vending', vendingShell, {
    previous: (view) => turnPage(view, -1),
    more: (view) => turnPage(view, 1),
    'toggle-coords': (view) => {
      view.coordsOpen = !view.coordsOpen;
      renderCoordsDrawer(view);
    },
    'toggle-coins': (view) => {
      view.showAllCoins = !view.showAllCoins;
      render(view, false);
    },
    'vm-tab': (view, _, control) => {
      const next = control?.dataset?.vmTab === 'autobuy' ? 'autobuy' : 'catalog';
      if (view.vmSubTab === next) return;
      view.vmSubTab = next;
      renderVendingSubTab(view);
    },
    coords: saveCoordinates,
    locate: (view) => void write(view, '/locate', { wallet_mode: walletMode(view) }, t('vm.toast_located'), {
      after: (result) => {
        if (result?.coords) {
          view.coordDirty.clear();
          view.live.coords = result.coords;
          renderCoordinates(view, snapshot(view));
        }
      },
    }),
    session: (view) => {
      const open = snapshot(view).session_open;
      void write(
        view,
        open ? '/session/close' : '/session/open',
        open ? {} : { wallet_mode: walletMode(view) },
        open ? t('vm.toast_close_team') : t('vm.toast_opened'),
      );
    },
    deposit: (view) => void write(view, '/deposit', { wallet_mode: walletMode(view) }, t('vm.toast_deposited'), { inventory: true }),
    collect: (view) => void write(view, '/collect', {}, t('vm.toast_collect_done'), { inventory: true }),
    'drop-output': (view) => void write(view, '/drop', {}, (result) => vendingDropMessage(result, false), { inventory: true }),
    buy: buyTrade,
    'buy-drop': (view, card) => buyTrade(view, card, true),
    subscribe: toggleAutoTarget,
    'auto-remove': (view, key) => changeAutoTargets(view, key),
    'auto-run': runAutoBuy,
  });
  if (vending) setupVending(vending);

  function onInstanceChanged(instance) {
    const nextId = instance?.id == null ? null : String(instance.id);
    const changed = nextId !== gtnhState.activeId;
    const modeChanged = instance?.mode !== gtnhState.active?.mode;
    const nextPresetId = instance?.quest_choice_preset_id ?? null;
    const rosterBindingChanged = nextPresetId !== (gtnhState.active?.quest_choice_preset_id ?? null);
    gtnhState.active = instance ?? null;
    gtnhState.activeId = nextId;
    editor.afkOpen.disabled = gtnhState.activeId === null;
    if (changed) gtnhState.questBinding = newQuestBinding(nextPresetId);
    else if (rosterBindingChanged && nextPresetId !== gtnhState.questBinding.id) {
      setPresetBinding(nextPresetId);
      if (!modeChanged) refreshQuestSnapshots();
      void loadPresetList();
    }
    if (gtnhState.activeId === null) {
      closePresetEditor(false);
      gtnhState.presetSession += 1;
      gtnhState.presetListRequest?.abort();
      gtnhState.presetListRequest = gtnhState.presetListNotice = null;
      gtnhState.presetList = [];
      editor.action = null;
    }
    if (!changed && !modeChanged) {
      renderPresetControls();
      for (const view of Object.values(views)) render(view, false);
      return;
    }

    hideTooltip();
    gtnhState.badges = { inv: 0, quests: 0, vendingOpen: false };
    publishBadges();
    if (inventory) clearDragState(inventory);
    for (const view of Object.values(views)) {
      view.generation += 1;
      invalidate(view);
      clearVisualTimers(view);
      Object.assign(view, {
        data: null, live: {}, pending: null, dirty: true, error: '', selected: null,
        dataSyncedAtSec: 0, liveSyncedAtSec: 0,
        container: null, containerPending: false,
      });
      if (view.canvas) {
        stopCanvasPan(view);
        view.loadedChapter = null;
        Object.assign(view.canvas, { payload: undefined, chapter: null, jump: null, autoFit: true, bounds: null });
      }
      view.auto?.trades.clear();
      if (changed) {
        Object.assign(view, {
          page: 0, chapter: '', category: '', categorySignature: null, wallet: null,
          invSubTab: 'backpack', vmSubTab: 'catalog', coordsOpen: false, showAllCoins: false,
        });
        if (view.key === 'inventory') {
          renderInventorySubTab(view);
          if (view.containerCoords) {
            view.containerCoords.dim.value = String(gtnhState.active?.dim ?? 0);
            view.containerCoords.x.value = '';
            view.containerCoords.y.value = '';
            view.containerCoords.z.value = '';
            view.containerCoords.direction.value = '1';
          }
        }
        const { search, only } = view.parts;
        if (search) search.value = '';
        if (only) only.checked = false;
        view.coordDirty.clear();
        view.quantities.clear();
        if (view.key === 'vending') {
          renderVendingSubTab(view);
          renderCoordsDrawer(view);
          view.cards.clear();
          view.tradesDeferred = false;
          view.parts.category.value = '';
          replace(view.parts.list);
          for (const field of Object.values(view.coords)) field.value = '';
          view.auto.dirty.clear();
          view.auto.rows.clear();
          replace(view.parts['auto-targets']);
          view.parts['auto-form'].reset();
          view.parts['auto-enabled'].checked = false;
        }
      }
      render(view);
    }
    renderPresetBars();
    if (!editor.root.hidden) {
      if (changed) resetPresetFilters();
      renderPresetList();
      refreshPresetPreview({ reset: true });
    }
    if (!editor.root.hidden || views[gtnhState.tab]?.apiKey === 'quests') void loadPresetList();
    void load(views[gtnhState.tab]);
  }

  function onTabChanged(nextTab) {
    if (gtnhState.tab !== nextTab) {
      const previous = views[gtnhState.tab];
      hideTooltip();
      if (previous) {
        if (previous.controller || previous.filterTimer != null || previous.wsTimer != null) previous.dirty = true;
        invalidate(previous);
        clearVisualTimers(previous);
      }
      if (previous === inventory && inventory) clearDragState(inventory);
      if (previous === quests2d && quests2d) stopCanvasPan(quests2d);
    }
    gtnhState.tab = nextTab;
    const view = views[gtnhState.tab];
    if (!view) return;
    render(view);
    if (view.apiKey === 'quests' && usable(view)) void loadPresetList();
    if (view.dirty && !view.controller && view.filterTimer == null && view.wsTimer == null) void load(view);
  }

  function handleWsEvent(type, instanceId, data) {
    if (gtnhState.activeId === null || String(instanceId) !== gtnhState.activeId || !data || typeof data !== 'object') return;
    if (type === 'quests' && data.synced && !editor.action && !editor.catalogRequest && editor.catalog?.synced === false) {
      refreshPresetPreview();
    }
    if (type === 'inventory_summary') {
      if (inventory && usable(inventory)) {
        Object.assign(inventory.live, data);
        syncBadges(inventory);
        publishBadges();
        if (gtnhState.tab !== 'inventory') inventory.dirty = true;
      }
      return;
    }
    if (type === 'container') {
      if (inventory && usable(inventory)) {
        inventory.container = data;
        if (gtnhState.tab === 'inventory') renderContainer(inventory);
      }
      return;
    }
    const recipients = type === 'quests' ? [views.quests, quests2d] : [views[type]];
    for (const view of recipients) {
      if (!view || !usable(view)) continue;
      view.revision += 1;
      if (type === 'inventory') {
        invalidate(view);
        Object.assign(view, { data, live: {}, dirty: false, error: '' });
        syncBadges(view);
        publishBadges();
        if (gtnhState.tab === view.key) render(view);
        return;
      }

      Object.assign(view.live, data);
      view.liveSyncedAtSec = Date.now() / 1000;
      syncBadges(view);
      publishBadges();
      if (gtnhState.tab === view.key) {
        render(view, false);
        scheduleRefresh(view);
      } else {
        view.dirty = true;
      }
    }
  }

  function onLangChanged() {
    hideTooltip();
    app.applyDom?.(editor.root);
    for (const view of Object.values(views)) {
      app.applyDom?.(view.root);
      view.detailSlot = undefined;
      view.detailItem = undefined;
      view.cursor = undefined;
      for (const rec of view.slots.values()) rec.item = undefined;
      if (view.canvas) {
        view.canvas.payload = undefined;
        view.canvas.chapterSignature = null;
        view.canvas.inspected = undefined;
      }
      if (view.key === 'vending') {
        view.categorySignature = null;
        if (view.auto) {
          view.auto.historySignature = null;
          for (const row of view.auto.rows.values()) row.node.remove();
          view.auto.rows.clear();
        }
        for (const card of view.cards.values()) card.labelSignature = null;
      }
      renderGate(view);
      if (gtnhState.tab === view.key && usable(view)) render(view, true);
    }
    renderPresetBars();
    renderPresetList();
    renderPresetCatalog();
    editor.map.canvas.payload = undefined;
    if (editor.openPopover) editor.openPopover.quest = null;
    renderPresetMap();
  }

  app.registerViews({ onInstanceChanged, onTabChanged, handleWsEvent, onLangChanged, handleEscape });
  onInstanceChanged(app.getActiveInstance());
  onTabChanged(app.getActiveTab());
  return true;
}

export function bootGtnhViews() {
  if (typeof window === 'undefined') return;
  window.__MCC_INIT_GTNH__ = initGtnhViews;
  const run = () => {
    if (window.GtnhApp) initGtnhViews(window.GtnhApp);
  };
  if (typeof document !== 'undefined' && document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', run, { once: true });
  } else {
    run();
  }
}

export { questRepeatBadge };
bootGtnhViews();
