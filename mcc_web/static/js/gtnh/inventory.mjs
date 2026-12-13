import {
  INVENTORY_GROUPS, actionData, array, badge, button, cancelled, chip, el,
  gtnhState, hideTooltip, icon, items, load, mcText, mount, occupied, plainName,
  render, replace, setBlocked, shown, snapshot, t, updateButtons, usable,
  visible, write,
} from './shared.mjs';

export const inventoryShell = `
  <div class="mc-inv-subtabs" role="tablist">
    <button type="button" class="mc-inv-subtab is-active" role="tab" aria-selected="true" data-action="inv-tab" data-inv-tab="backpack" data-part="inv-tab-backpack">
      <span data-i18n="inv.tab_backpack">Backpack</span>
    </button>
    <button type="button" class="mc-inv-subtab" role="tab" aria-selected="false" data-action="inv-tab" data-inv-tab="container" data-part="inv-tab-container">
      <span class="mc-tab-dot hidden" data-part="inv-container-dot" aria-hidden="true"></span>
      <span data-i18n="inv.tab_container">Container</span>
    </button>
  </div>
  <div data-part="inv-panel-backpack">
    <div class="mc-toolbar">
      <span data-part="space" class="mc-badge"></span>
      <span data-part="held" class="mc-badge"></span>
      <button type="button" class="mc-btn" data-action="refresh" data-i18n="inv.refresh">Refresh</button>
      <button type="button" class="mc-btn" data-action="use" data-write data-i18n="inv.use_held_desc">Right-Click Held Item (Open Lootbags)</button>
      <span data-part="selection" hidden>
        <button type="button" class="mc-btn" data-action="hold" data-write data-i18n="inv.set_held">Hold Slot</button>
        <button type="button" class="mc-btn" data-action="drop-one" data-write data-i18n="inv.drop_one">Drop 1</button>
        <button type="button" class="mc-btn mc-btn-danger" data-action="drop-all" data-write data-i18n="inv.drop_all">Drop Stack</button>
        <button type="button" class="mc-btn" data-action="unselect" data-i18n="inv.unselect">Deselect</button>
        <span data-i18n="inv.hint">Click another slot or drag to swap / move items</span>
      </span>
    </div>
    <div class="mc-inv-layout">
      <div class="mc-subpanel mc-inv-panel">
        <div class="mc-inv-top-row">
          <div><span data-i18n="inv.armor">Armor</span><div class="mc-inv-grid-4" data-part="armor"></div></div>
          <div><span data-i18n="inv.offhand">Offhand</span><div data-part="offhand"></div></div>
          <div data-part="cursor" hidden></div>
        </div>
        <div data-i18n="inv.main">Inventory</div><div class="mc-inv-grid-9" data-part="main"></div>
        <div data-i18n="inv.hotbar">Hotbar</div><div class="mc-inv-grid-9" data-part="hotbar"></div>
      </div>
      <div class="mc-subpanel mc-inv-detail" data-part="detail"></div>
    </div>
  </div>
  <div data-part="inv-panel-container" hidden>
    <div class="mc-banner is-error" data-part="container-vm-warn" hidden data-i18n="inv.container_vm_open">VendingMachine session is currently open. Close it in the Vending tab before inspecting another container.</div>
    <div class="mc-subpanel mc-container-controls">
      <span class="mc-badge is-muted" data-part="container-status"></span>
      <div class="mc-container-coords">
        <label class="mc-vm-coord-field"><span data-i18n="inst.vending_dim">Dim</span><input class="mc-input" type="number" step="1" data-c-coord="dim" value="0"></label>
        <label class="mc-vm-coord-field"><span>X</span><input class="mc-input" type="number" step="1" data-c-coord="x"></label>
        <label class="mc-vm-coord-field"><span>Y</span><input class="mc-input" type="number" step="1" data-c-coord="y"></label>
        <label class="mc-vm-coord-field"><span>Z</span><input class="mc-input" type="number" step="1" data-c-coord="z"></label>
        <label class="mc-vm-coord-field mc-container-dir-field">
          <span data-i18n="inv.container_dir">Face</span>
          <select class="mc-select" data-c-coord="direction">
            <option value="0" data-i18n="afk.face_0">0 · Bottom (-Y)</option>
            <option value="1" selected data-i18n="afk.face_1">1 · Top (+Y)</option>
            <option value="2" data-i18n="afk.face_2">2 · North (-Z)</option>
            <option value="3" data-i18n="afk.face_3">3 · South (+Z)</option>
            <option value="4" data-i18n="afk.face_4">4 · West (-X)</option>
            <option value="5" data-i18n="afk.face_5">5 · East (+X)</option>
          </select>
        </label>
      </div>
      <button type="button" class="mc-btn mc-btn-sm" data-action="container-use-keeper" data-i18n="inv.container_use_keeper">Use Block Keeper Coords</button>
      <button type="button" class="mc-btn mc-btn-primary mc-btn-sm" data-action="container-open" data-write data-i18n="inv.container_open">Open Container</button>
      <button type="button" class="mc-btn mc-btn-sm" data-action="container-refresh" data-i18n="inv.refresh">Refresh</button>
      <button type="button" class="mc-btn mc-btn-danger mc-btn-sm" data-action="container-close" data-write data-i18n="inv.container_close">Close Container</button>
    </div>
    <div class="mc-toolbar">
      <span class="mc-form-note" data-i18n="inv.container_hint">Left-click to pick/place · Right-click to split · Shift+Click to quick-move</span>
      <div data-part="container-cursor" hidden></div>
    </div>
    <p class="mc-container-empty" data-part="container-empty" data-i18n="inv.container_empty_state">Enter container coordinates (or use Block Keeper target) and click Open Container.</p>
    <div class="mc-container-layout" data-part="container-layout" hidden>
      <div class="mc-subpanel mc-container-panel">
        <div class="mc-container-grid-head">
          <strong data-part="container-slots-title"></strong>
        </div>
        <div class="mc-inv-grid-9" data-part="container-grid"></div>
      </div>
      <div class="mc-subpanel mc-container-player-panel">
        <div class="mc-container-grid-head">
          <strong data-i18n="inv.container_player_title">Player Inventory</strong>
        </div>
        <div data-i18n="inv.main">Inventory</div>
        <div class="mc-inv-grid-9" data-part="container-player-grid"></div>
        <div data-i18n="inv.hotbar">Hotbar</div>
        <div class="mc-inv-grid-9" data-part="container-hotbar-grid"></div>
      </div>
    </div>
  </div>`;

export function slotContents(node, item) {
  if (!occupied(item)) {
    items.delete(node);
    replace(node);
    return;
  }
  const content = [icon(item)];
  if (item.count > 1) content.push(el('span', 'mc-slot-count', item.count));
  if (item.durability > 0 && item.damage > 0) {
    const pct = Math.max(0, 100 * (1 - item.damage / item.durability));
    const durability = el('span', `mc-durability-bar${pct <= 25 ? ' is-low' : pct <= 60 ? ' is-mid' : ''}`);
    durability.style.width = `${pct}%`;
    content.push(durability);
  }
  items.set(node, item);
  replace(node, ...content);
}

export function clearDragState(view) {
  view.dragFrom = null;
  for (const { node } of view.slots.values()) {
    node.classList.remove('is-dragging', 'is-drag-over');
  }
}

function attachLongPress(node, onTrigger) {
  let timer = null;
  let origin = null;
  let fired = false;
  const clear = () => {
    if (timer != null) clearTimeout(timer);
    timer = null;
    origin = null;
  };
  node.addEventListener('pointerdown', (event) => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    if (event.pointerType === 'mouse' && !gtnhState.app?.isCoarsePointer?.()) return;
    clear();
    fired = false;
    origin = { id: event.pointerId, x: event.clientX, y: event.clientY };
    timer = setTimeout(() => {
      timer = null;
      fired = true;
      try { navigator.vibrate?.(15); } catch (_) { /* ignore */ }
      onTrigger(event);
    }, 450);
  });
  node.addEventListener('pointermove', (event) => {
    if (!origin || event.pointerId !== origin.id) return;
    if (Math.hypot(event.clientX - origin.x, event.clientY - origin.y) >= 8) clear();
  });
  node.addEventListener('pointerup', clear);
  node.addEventListener('pointercancel', clear);
  node.addEventListener('click', (event) => {
    if (!fired) return;
    fired = false;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);
}

function openBackpackActionSheet(view, slot) {
  const openSheet = gtnhState.app?.openTouchActionSheet;
  if (!openSheet || !view.data || view.pending) return;
  const item = view.slots.get(slot)?.item;
  view.selected = slot;
  render(view);
  const title = occupied(item)
    ? `${plainName(item)} (#${slot})`
    : t('inv.detail_title_slot', { slot });
  const actions = [];
  if (slot >= 36 && slot <= 44) {
    actions.push({
      label: t('touch.hold'),
      primary: true,
      onSelect: () => void write(view, '/hotbar', { slot: slot - 36 }, t('inv.toast_held', { slot: slot - 35 })),
    });
  }
  actions.push(
    {
      label: t('touch.drop_one'),
      disabled: !occupied(item),
      onSelect: () => drop(view, false),
    },
    {
      label: t('touch.drop_all'),
      danger: true,
      disabled: !occupied(item),
      onSelect: () => drop(view, true),
    },
    {
      label: t('touch.use_held'),
      onSelect: () => void write(view, '/use', {}, t('inv.toast_used')),
    },
  );
  openSheet({ title, actions });
}

function openContainerActionSheet(view, slot, item) {
  const openSheet = gtnhState.app?.openTouchActionSheet;
  if (!openSheet || !usable(view) || view.containerPending || !view.container?.open) return;
  const title = occupied(item) ? `${plainName(item)} (#${slot})` : t('inv.detail_title_slot', { slot });
  openSheet({
    title,
    actions: [
      {
        label: t('touch.quick_move'),
        primary: true,
        onSelect: () => void clickContainerSlot(view, slot, 0, 1),
      },
      {
        label: t('touch.split_half'),
        onSelect: () => void clickContainerSlot(view, slot, 1, 0),
      },
      {
        label: t('touch.pick_place'),
        onSelect: () => void clickContainerSlot(view, slot, 0, 0),
      },
    ],
  });
}

export function swapSlots(view, fromSlot, toSlot) {
  if (!view.data || view.pending || fromSlot === toSlot) return;
  void write(view, '/swap', { from_slot: fromSlot, to_slot: toSlot }, t('inv.toast_swapped'), {
    after: () => { view.selected = null; render(view); },
  });
}

export function setupInventory(view) {
  for (const [part, first, count] of INVENTORY_GROUPS) {
    for (let slot = first; slot < first + count; slot += 1) {
      const node = button('', 'slot', 'mc-slot');
      actionData.set(node, slot);
      node.dataset.slot = String(slot);
      node.addEventListener('dragstart', (event) => {
        const record = view.slots.get(slot);
        if (!view.data || view.pending || !occupied(record?.item) || occupied(snapshot(view).cursor)) {
          event.preventDefault();
          return;
        }
        view.dragFrom = slot;
        hideTooltip();
        node.classList.add('is-dragging');
        if (event.dataTransfer) {
          event.dataTransfer.effectAllowed = 'move';
          event.dataTransfer.setData('text/plain', String(slot));
        }
      });
      node.addEventListener('dragenter', (event) => {
        if (view.dragFrom === null || view.dragFrom === slot || view.pending) return;
        event.preventDefault();
        node.classList.add('is-drag-over');
      });
      node.addEventListener('dragover', (event) => {
        if (view.dragFrom === null || view.dragFrom === slot || view.pending) return;
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
        node.classList.add('is-drag-over');
      });
      node.addEventListener('dragleave', () => {
        node.classList.remove('is-drag-over');
      });
      node.addEventListener('drop', (event) => {
        event.preventDefault();
        const fromSlot = view.dragFrom;
        clearDragState(view);
        if (!view.data || view.pending || fromSlot === null || fromSlot === slot || occupied(snapshot(view).cursor)) return;
        if (!occupied(view.slots.get(fromSlot)?.item)) return;
        swapSlots(view, fromSlot, slot);
      });
      node.addEventListener('dragend', () => {
        clearDragState(view);
      });
      attachLongPress(node, () => openBackpackActionSheet(view, slot));
      view.slots.set(slot, { node, item: undefined });
      view.parts[part].append(node);
    }
  }
  setupContainer(view);
}

export function containerEndpoint(suffix = '') {
  return `/api/instances/${encodeURIComponent(gtnhState.activeId)}/container${suffix}`;
}

export function renderInventorySubTab(view) {
  const isContainer = view.invSubTab === 'container';
  const bpTab = view.parts['inv-tab-backpack'];
  const ctTab = view.parts['inv-tab-container'];
  bpTab.classList.toggle('is-active', !isContainer);
  bpTab.setAttribute('aria-selected', String(!isContainer));
  ctTab.classList.toggle('is-active', isContainer);
  ctTab.setAttribute('aria-selected', String(isContainer));
  visible(view.parts['inv-panel-backpack'], !isContainer);
  visible(view.parts['inv-panel-container'], isContainer);
}

export function setupContainer(view) {
  view.containerCoords = Object.fromEntries(
    ['dim', 'x', 'y', 'z', 'direction'].map((key) => [key, view.root.querySelector(`[data-c-coord="${key}"]`)])
  );
  renderInventorySubTab(view);
  for (const part of ['container-grid', 'container-player-grid', 'container-hotbar-grid']) {
    const grid = view.parts[part];
    grid.addEventListener('click', (event) => {
      const btn = event.target.closest('button[data-c-slot]');
      if (!btn || btn.disabled || !usable(view)) return;
      const slot = Number(btn.dataset.cSlot);
      if (Number.isInteger(slot)) {
        void clickContainerSlot(view, slot, 0, event.shiftKey ? 1 : 0);
      }
    });
    grid.addEventListener('contextmenu', (event) => {
      const btn = event.target.closest('button[data-c-slot]');
      if (!btn || btn.disabled || !usable(view)) return;
      event.preventDefault();
      const slot = Number(btn.dataset.cSlot);
      if (Number.isInteger(slot)) {
        void clickContainerSlot(view, slot, 1, 0);
      }
    });
    attachLongPress(grid, (event) => {
      const btn = event.target.closest?.('button[data-c-slot]');
      if (!btn || btn.disabled || !usable(view)) return;
      const slot = Number(btn.dataset.cSlot);
      if (Number.isInteger(slot)) {
        openContainerActionSheet(view, slot, items.get(btn));
      }
    });
  }
}

export function fillContainerFromKeeper(view) {
  const { app, active } = gtnhState;
  const afk = app.getAfkConfig?.();
  const keeper = afk?.block_keeper || afk?.config?.block_keeper;
  if (!keeper) return;
  if (keeper.x != null) view.containerCoords.x.value = String(Math.trunc(keeper.x));
  if (keeper.y != null) view.containerCoords.y.value = String(Math.trunc(keeper.y));
  if (keeper.z != null) view.containerCoords.z.value = String(Math.trunc(keeper.z));
  if (keeper.direction != null) view.containerCoords.direction.value = String(keeper.direction);
  if (active?.dim != null) view.containerCoords.dim.value = String(active.dim);
}

export function containerSlotButton(item, slotIndex, busy) {
  const node = el('button', 'mc-slot');
  node.type = 'button';
  node.dataset.cSlot = String(slotIndex);
  node.disabled = busy;
  node.classList.toggle('is-empty', !occupied(item));
  node.setAttribute('aria-label', t('inv.slot_aria', {
    slot: slotIndex, name: occupied(item) ? plainName(item) : t('inv.empty_word'),
  }));
  slotContents(node, item);
  return node;
}

export function renderContainer(view) {
  const c = view.container || { open: false };
  const open = c.open === true;
  const vmOpen = Boolean(gtnhState.badges.vendingOpen);
  const busy = Boolean(view.pending || view.containerPending);
  const dot = view.parts['inv-container-dot'];
  dot.classList.toggle('hidden', !open);
  visible(dot, open);
  visible(view.parts['container-vm-warn'], vmOpen);
  badge(
    view.parts['container-status'],
    open ? t('inv.container_open_title', { id: shown(c.window_id), title: c.title || 'Container' }) : t('inv.container_closed'),
    open ? 'emerald' : 'muted',
  );
  setBlocked(view.root.querySelector('[data-action="container-open"]'), vmOpen || busy);
  setBlocked(view.root.querySelector('[data-action="container-close"]'), !open || vmOpen || busy);
  if (c.coords && !view.containerCoords.x.matches(':focus') && !view.containerCoords.y.matches(':focus')
      && !view.containerCoords.z.matches(':focus')) {
    if (c.coords.dim != null) view.containerCoords.dim.value = String(c.coords.dim);
    if (c.coords.x != null) view.containerCoords.x.value = String(c.coords.x);
    if (c.coords.y != null) view.containerCoords.y.value = String(c.coords.y);
    if (c.coords.z != null) view.containerCoords.z.value = String(c.coords.z);
    if (c.coords.direction != null) view.containerCoords.direction.value = String(c.coords.direction);
  }

  const hasCursor = open && occupied(c.cursor);
  visible(view.parts['container-cursor'], hasCursor);
  replace(view.parts['container-cursor'], ...(hasCursor ? [el('span', '', t('inv.cursor_hint')), chip(c.cursor)] : []));

  visible(view.parts['container-empty'], !open);
  visible(view.parts['container-layout'], open);
  if (!open) {
    replace(view.parts['container-grid']);
    replace(view.parts['container-player-grid']);
    replace(view.parts['container-hotbar-grid']);
    return;
  }

  const cSlots = array(c.container_slots);
  const pSlots = array(c.player_slots);
  view.parts['container-slots-title'].textContent = t('inv.container_slots_title', {
    count: c.slot_count ?? cSlots.length,
  });
  replace(
    view.parts['container-grid'],
    ...cSlots.map((item, idx) => containerSlotButton(item, item?.slot ?? idx, busy)),
  );
  const mainCount = Math.max(0, pSlots.length - 9);
  replace(
    view.parts['container-player-grid'],
    ...pSlots.slice(0, mainCount).map((item, idx) => containerSlotButton(item, item?.slot ?? ((c.slot_count ?? cSlots.length) + idx), busy)),
  );
  replace(
    view.parts['container-hotbar-grid'],
    ...pSlots.slice(mainCount).map((item, idx) => containerSlotButton(item, item?.slot ?? ((c.slot_count ?? cSlots.length) + mainCount + idx), busy)),
  );
}

export async function loadContainer(view) {
  const { app, tab } = gtnhState;
  if (!view || !usable(view)) return;
  const epoch = view.generation;
  try {
    const data = await app.apiFetch(containerEndpoint());
    if (view.generation !== epoch || !usable(view)) return;
    view.container = data;
    if (tab === view.key) renderContainer(view);
  } catch (error) {
    if (view.generation === epoch && !cancelled(error) && error?.status !== 401) {
      app.showToast('error', String(error?.data?.error || error?.message || t('gtnh.load_failed')));
    }
  }
}

export async function openContainer(view) {
  const { app, activeId } = gtnhState;
  if (!usable(view) || view.containerPending) return;
  const x = Number(view.containerCoords.x.value);
  const y = Number(view.containerCoords.y.value);
  const z = Number(view.containerCoords.z.value);
  const dim = Number(view.containerCoords.dim.value || '0');
  const direction = Number(view.containerCoords.direction.value || '1');
  if (!view.containerCoords.x.value.trim() || !view.containerCoords.y.value.trim() || !view.containerCoords.z.value.trim()
      || !Number.isSafeInteger(x) || !Number.isSafeInteger(y) || !Number.isSafeInteger(z)
      || !Number.isSafeInteger(dim) || !Number.isSafeInteger(direction)) {
    app.showToast('warning', t('inv.container_coords_err'));
    return;
  }
  const epoch = view.generation;
  const id = activeId;
  view.containerPending = true;
  renderContainer(view);
  try {
    const result = await app.apiMutateWithPin(containerEndpoint('/open'), { x, y, z, dim, direction }, id);
    if (view.generation !== epoch || !usable(view)) return;
    view.container = result;
    app.showToast('success', t('inv.container_toast_opened', { title: result.title || 'Container' }));
  } catch (error) {
    if (view.generation === epoch && !cancelled(error)) {
      if (error?.status === 409 && error?.data?.code === 'vending_session_open') {
        app.showToast('warning', t('inv.container_toast_vm_conflict'));
      } else {
        app.showToast('error', String(error?.data?.error || error?.message || t('gtnh.action_failed')));
      }
    }
  } finally {
    if (view.generation === epoch) {
      view.containerPending = false;
      renderContainer(view);
      updateButtons(view);
    }
  }
}

export async function clickContainerSlot(view, slot, buttonCode = 0, mode = 0) {
  const { app, activeId } = gtnhState;
  if (!usable(view) || view.containerPending || !view.container?.open) return;
  const epoch = view.generation;
  const id = activeId;
  view.containerPending = true;
  renderContainer(view);
  try {
    const result = await app.apiMutateWithPin(containerEndpoint('/click'), { slot, button: buttonCode, mode }, id);
    if (view.generation !== epoch || !usable(view)) return;
    if (result?.container) view.container = result.container;
  } catch (error) {
    if (view.generation === epoch && !cancelled(error)) {
      app.showToast('error', String(error?.data?.error || error?.message || t('gtnh.action_failed')));
    }
  } finally {
    if (view.generation === epoch) {
      view.containerPending = false;
      renderContainer(view);
      updateButtons(view);
    }
  }
}

export async function closeContainer(view) {
  const { app, activeId } = gtnhState;
  if (!usable(view) || view.containerPending) return;
  const epoch = view.generation;
  const id = activeId;
  view.containerPending = true;
  renderContainer(view);
  try {
    const result = await app.apiMutateWithPin(containerEndpoint('/close'), {}, id);
    if (view.generation !== epoch || !usable(view)) return;
    view.container = result;
    app.showToast('success', t('inv.container_toast_closed'));
  } catch (error) {
    if (view.generation === epoch && !cancelled(error)) {
      app.showToast('error', String(error?.data?.error || error?.message || t('gtnh.action_failed')));
    }
  } finally {
    if (view.generation === epoch) {
      view.containerPending = false;
      renderContainer(view);
      updateButtons(view);
    }
  }
}

export function renderInventory(view, data) {
  const held = Number.isInteger(data.held_slot) && data.held_slot >= 0 && data.held_slot <= 8
    ? data.held_slot : null;
  badge(view.parts.space, t('inv.space', { count: shown(data.free_slots) }));
  badge(view.parts.held, t('inv.held_value', { slot: held === null ? '—' : `#${held + 1}` }));
  const slots = new Map([...array(data.armor), ...array(data.main), ...array(data.hotbar)]
    .filter(Boolean).map((item) => [item.slot, item]));
  if (data.offhand) slots.set(45, data.offhand);
  const hasCursor = occupied(data.cursor);
  for (const [slot, record] of view.slots) {
    const item = slots.get(slot);
    const node = record.node;
    const isTouchDevice = Boolean(gtnhState.app?.isCoarsePointer?.());
    const canDrag = occupied(item) && !view.pending && !hasCursor && !isTouchDevice;
    node.draggable = canDrag;
    node.classList.toggle('is-held', held !== null && slot === 36 + held);
    node.classList.toggle('is-selected', slot === view.selected);
    node.classList.toggle('is-touch-source', slot === view.selected);
    node.classList.toggle('is-empty', !occupied(item));
    node.classList.toggle('is-draggable', canDrag);
    node.setAttribute('aria-pressed', String(slot === view.selected));
    node.setAttribute('aria-label', t('inv.slot_aria', { slot, name: occupied(item) ? plainName(item) : t('inv.empty_word') }));
    if (item !== record.item) {
      slotContents(node, item);
      record.item = item;
    }
  }
  visible(view.parts.cursor, hasCursor);
  if (view.cursor !== data.cursor) {
    view.cursor = data.cursor;
    replace(view.parts.cursor, ...(hasCursor
      ? [el('span', '', t('inv.cursor_hint')), chip(data.cursor)]
      : []));
  }
  const selected = view.selected;
  const item = slots.get(selected);
  visible(view.parts.selection, selected !== null);
  visible(view.root.querySelector('[data-action="hold"]'), selected !== null && selected >= 36 && selected <= 44);
  setBlocked(view.root.querySelector('[data-action="use"]'), !view.data);
  for (const action of ['drop-one', 'drop-all']) {
    setBlocked(view.root.querySelector(`[data-action="${action}"]`), !occupied(item));
  }
  if (view.detailSlot === selected && view.detailItem === item) return;
  view.detailSlot = selected;
  view.detailItem = item;
  const title = el('strong', '', selected === null ? t('inv.detail_title') : t('inv.detail_title_slot', { slot: selected }));
  if (!occupied(item)) {
    replace(
      view.parts.detail,
      title,
      el('p', '', selected === null ? t('inv.detail_hint') : t('inv.detail_empty_slot')),
    );
    return;
  }
  const details = [title, chip(item)];
  if (item.mod_id) details.push(badge(el('span'), item.mod_id));
  if (item.registry) details.push(el('div', 'mc-item-registry', item.registry));
  details.push(el('div', '', t('inv.detail_damage_val', { damage: shown(item.damage), durability: shown(item.durability) })));
  details.push(...array(item.tooltip).map((line) => mcText('div', line, 'mc-item-tooltip-line')));
  replace(view.parts.detail, ...details);
}

export function selectSlot(view, slot) {
  if (!view.data || view.pending) return;
  if (occupied(snapshot(view).cursor)) {
    void write(view, '/click', { slot, button: 0, mode: 0, window_id: 0 }, t('inv.toast_cursor_placed'), {
      after: () => { view.selected = null; render(view); },
    });
    return;
  }
  if (view.selected !== null && view.selected !== slot) {
    swapSlots(view, view.selected, slot);
  } else {
    view.selected = view.selected === slot ? null : slot;
    render(view);
  }
}

export function drop(view, all) {
  const slot = view.selected;
  if (occupied(view.slots.get(slot)?.item)) {
    void write(view, '/drop', { slot, drop_all: all }, all ? t('inv.toast_dropped_stack') : t('inv.toast_dropped_one'));
  }
}

export function mountInventoryView() {
  const inventory = mount('inventory', inventoryShell, {
    refresh: load,
    slot: selectSlot,
    unselect: (view) => { view.selected = null; render(view); },
    hold: (view) => void write(view, '/hotbar', { slot: view.selected - 36 }, t('inv.toast_held', { slot: view.selected - 35 })),
    'drop-one': (view) => drop(view, false),
    'drop-all': (view) => drop(view, true),
    use: (view) => void write(view, '/use', {}, t('inv.toast_used')),
    'inv-tab': (view, _, control) => {
      const next = control?.dataset?.invTab === 'container' ? 'container' : 'backpack';
      if (view.invSubTab === next) return;
      view.invSubTab = next;
      renderInventorySubTab(view);
      if (next === 'container') void loadContainer(view);
    },
    'container-use-keeper': fillContainerFromKeeper,
    'container-open': (view) => void openContainer(view),
    'container-refresh': (view) => void loadContainer(view),
    'container-close': (view) => void closeContainer(view),
  });
  if (inventory) setupInventory(inventory);
  gtnhState.inventory = inventory;
  return inventory;
}
