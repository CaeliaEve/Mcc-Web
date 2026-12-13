import {
  COORDS, actionData, array, badge, button, categoryLabel, changeFilter, chip,
  currencyLabel, el, endpoint, getLang, gtnhState, hideTooltip, occupied,
  pageOf, plainName, render, renderProgress, replace, setBlocked, shown,
  snapshot, syncProgressSummary, t, updateButtons, usable, visible, write,
} from './shared.mjs';

export const vendingShell = `
    <div class="mc-subpanel mc-vm-hud">
      <div class="mc-vm-hud-top">
        <div class="mc-vm-telemetry">
          <span class="mc-badge" data-part="session"></span>
          <span class="mc-badge" data-part="sync-status"></span>
          <span class="mc-badge" data-part="space"></span>
          <span class="mc-badge" data-part="team-size"></span>
          <span class="mc-badge" data-part="player-pos"></span>
        </div>
        <button type="button" class="mc-btn mc-btn-sm mc-vm-coords-btn" data-action="toggle-coords" data-part="coords-toggle" aria-expanded="false">Coords: Unset</button>
      </div>
      <div class="mc-vm-hud-actions">
        <button type="button" class="mc-btn mc-btn-primary" data-action="locate" data-write data-i18n="vm.locate">Locate &amp; Open</button>
        <button type="button" class="mc-btn" data-action="session" data-write data-i18n="vm.open">Open</button>
        <select class="mc-select mc-vm-wallet-select" data-part="wallet" aria-label="Payment wallet" data-i18n-aria="vm.wallet_aria">
          <option value="personal" data-i18n="vm.wallet_personal">Personal Wallet</option>
          <option value="team" disabled data-i18n="vm.wallet_team">Team Wallet</option>
        </select>
        <button type="button" class="mc-btn" data-action="deposit" data-write data-i18n="vm.deposit">Deposit Coins</button>
        <button type="button" class="mc-btn" data-action="collect" data-write data-i18n="vm.collect">Collect Output</button>
      </div>
      <div class="mc-vm-coords-drawer" data-part="coords-drawer" hidden>
        <label class="mc-vm-coord-field"><span data-i18n="inst.vending_dim">Dim</span><input class="mc-input" type="number" step="1" data-coord="dim"></label>
        <label class="mc-vm-coord-field"><span>X</span><input class="mc-input" type="number" step="1" data-coord="x"></label>
        <label class="mc-vm-coord-field"><span>Y</span><input class="mc-input" type="number" step="1" data-coord="y"></label>
        <label class="mc-vm-coord-field"><span>Z</span><input class="mc-input" type="number" step="1" data-coord="z"></label>
        <button type="button" class="mc-btn mc-btn-primary mc-btn-sm" data-action="coords" data-write data-i18n="vm.coords_save">Save Coords</button>
      </div>
    </div>
    <div data-part="progress"></div>
    <div class="mc-vm-coin-bar">
      <div class="mc-vm-coin-header">
        <span class="mc-badge" data-part="coins-summary"></span>
        <button type="button" class="mc-btn mc-btn-sm" data-action="toggle-coins" data-part="coins-toggle"></button>
      </div>
      <div class="mc-coin-grid" data-part="coins" aria-label="Coin balances" data-i18n-aria="vm.coins_aria"></div>
    </div>
    <div class="mc-output-tray" data-part="output" hidden>
      <strong data-i18n="vm.output_ready">Output Tray Ready</strong>
      <div class="mc-vm-output-items" data-part="output-items"></div>
      <div class="mc-vm-output-actions">
        <button type="button" class="mc-btn mc-btn-primary" data-action="collect" data-write data-i18n="vm.output_collect">Collect to Inventory</button>
        <button type="button" class="mc-btn mc-btn-gold" data-action="drop-output" data-write data-i18n="vm.output_drop">Drop All</button>
      </div>
    </div>
    <div class="mc-vm-subtabs" role="tablist">
      <button type="button" class="mc-vm-subtab is-active" role="tab" aria-selected="true" data-action="vm-tab" data-vm-tab="catalog" data-part="vm-tab-catalog">
        <span data-i18n="vm.tab_catalog">Catalog</span>
        <span class="mc-tab-badge" data-part="vm-catalog-count">0</span>
      </button>
      <button type="button" class="mc-vm-subtab" role="tab" aria-selected="false" data-action="vm-tab" data-vm-tab="autobuy" data-part="vm-tab-autobuy">
        <span class="mc-tab-dot hidden" data-part="vm-ab-dot" aria-hidden="true"></span>
        <span data-i18n="vm.tab_autobuy">Auto-Buy</span>
        <span class="mc-tab-badge" data-part="vm-ab-count">0</span>
      </button>
    </div>
    <div class="mc-vm-panel" data-part="vm-panel-catalog">
      <div class="mc-toolbar mc-vm-filter-bar">
        <select class="mc-select" data-part="category" aria-label="Trade category" data-i18n-aria="vm.category_aria"><option value="" data-i18n="vm.all_categories">All Categories</option></select>
        <input class="mc-input" type="search" data-part="search" aria-label="Search trades or items..." data-i18n-aria="vm.search" placeholder="Search trades or items..." data-i18n-placeholder="vm.search">
        <label class="mc-vm-check"><input type="checkbox" data-part="only"> <span data-i18n="vm.only_available">Available only</span></label>
        <label class="mc-vm-check"><input type="checkbox" data-part="auto-collect" checked> <span data-i18n="vm.auto_collect">Auto-collect</span></label>
        <label class="mc-vm-check"><input type="checkbox" data-part="keep-open"> <span data-i18n="vm.keep_open">Keep open</span></label>
      </div>
      <div class="mc-trade-grid" data-part="list"></div>
      <p class="mc-vm-empty" data-part="empty" hidden data-i18n="vm.empty_trades">No matching trades found.</p>
      <div class="mc-vm-pager">
        <button type="button" class="mc-btn" data-action="previous" hidden data-i18n="gtnh.prev_page">Previous</button>
        <span data-part="page" hidden></span>
        <button type="button" class="mc-btn" data-action="more" hidden data-i18n="gtnh.load_more">Load More (+60)</button>
      </div>
    </div>
    <div class="mc-vm-panel" data-part="vm-panel-autobuy" hidden>
      <section class="mc-subpanel mc-autobuy-panel" aria-label="Automated Purchasing" data-i18n-aria="vm.ab_title">
        <div class="mc-toolbar">
          <strong data-i18n="vm.ab_title">Automated Purchasing</strong>
          <label class="mc-vm-check"><input type="checkbox" data-part="auto-enabled" data-write> <span data-i18n="vm.ab_enable">Enable Auto-Buy</span></label>
          <span class="mc-badge" data-part="auto-status"></span>
          <span class="mc-badge mc-autobuy-clock" data-part="auto-countdown"></span>
          <span class="mc-badge" data-part="auto-stats"></span>
          <button type="button" class="mc-btn mc-btn-primary mc-btn-sm" data-action="auto-run" data-write data-i18n="vm.ab_run_now">Run Now</button>
        </div>
        <div class="mc-vm-autobuy-layout">
          <form class="mc-autobuy-form" data-part="auto-form">
            <div class="mc-autobuy-settings">
              <label><span data-i18n="vm.ab_wallet">Payment Wallet</span>
                <select name="wallet_mode">
                  <option value="personal" data-i18n="vm.wallet_personal">Personal Wallet</option>
                  <option value="team" disabled data-i18n="vm.wallet_team">Team Wallet</option>
                </select>
              </label>
              <label><span data-i18n="vm.ab_interval">Poll Interval (60–3600s)</span>
                <input type="number" name="poll_interval_seconds" min="60" max="3600" step="1" required value="300">
              </label>
              <label><span data-i18n="vm.ab_reserve">Minimum Coin Reserve</span>
                <input type="number" name="min_coin_reserve" min="0" step="1" required value="0">
              </label>
              <label class="mc-autobuy-drop">
                <input type="checkbox" name="drop_output"> <span data-i18n="vm.ab_drop">Drop purchased items directly</span>
                <small class="mc-autobuy-hint" data-i18n="vm.ab_drop_hint">Leave unchecked to collect into player inventory.</small>
              </label>
            </div>
            <div class="mc-vm-targets-header">
              <strong data-i18n="vm.ab_targets_title">Subscriptions</strong>
              <span class="mc-autobuy-hint" data-i18n="vm.ab_targets_hint">Max per cycle: 0 = scale to online team size</span>
            </div>
            <div class="mc-autobuy-targets" data-part="auto-targets"></div>
            <p class="mc-autobuy-hint" data-part="auto-empty" data-i18n="vm.ab_targets_empty">No targets subscribed. Click "☆ Auto-Buy" on any trade in Catalog to add.</p>
            <div>
              <button type="submit" class="mc-btn mc-btn-primary mc-btn-sm" data-part="auto-save" data-write data-i18n="vm.ab_save">Save Settings</button>
            </div>
          </form>
          <div class="mc-autobuy-history">
            <strong data-i18n="vm.ab_history_title">Execution Log</strong>
            <ol data-part="auto-history"></ol>
          </div>
        </div>
      </section>
    </div>`;

export function renderVendingSubTab(view) {
  const isAuto = view.vmSubTab === 'autobuy';
  const catTab = view.parts['vm-tab-catalog'];
  const autoTab = view.parts['vm-tab-autobuy'];
  catTab.classList.toggle('is-active', !isAuto);
  catTab.setAttribute('aria-selected', String(!isAuto));
  autoTab.classList.toggle('is-active', isAuto);
  autoTab.setAttribute('aria-selected', String(isAuto));
  visible(view.parts['vm-panel-catalog'], !isAuto);
  visible(view.parts['vm-panel-autobuy'], isAuto);
}

export function renderCoordsDrawer(view) {
  const open = Boolean(view.coordsOpen);
  visible(view.parts['coords-drawer'], open);
  const toggle = view.parts['coords-toggle'];
  toggle.setAttribute('aria-expanded', String(open));
  toggle.classList.toggle('is-active', open);
}

export function setupVending(view) {
  setupAutoBuy(view);
  renderVendingSubTab(view);
  renderCoordsDrawer(view);
  view.coords = Object.fromEntries(COORDS.map((key) => [key, view.root.querySelector(`[data-coord="${key}"]`)]));
  for (const [key, field] of Object.entries(view.coords)) {
    field.addEventListener('input', () => view.coordDirty.add(key));
    field.addEventListener('blur', () => queueMicrotask(() => {
      if (usable(view)) renderCoordinates(view, snapshot(view));
    }));
  }
  view.parts.wallet.addEventListener('change', () => {
    view.wallet = view.parts.wallet.value;
    if (snapshot(view).session_open) {
      void write(view, '/session/open', { wallet_mode: walletMode(view) }, t('vm.wallet_switched'));
    }
  });
  view.parts.category.addEventListener('change', () => {
    view.category = view.parts.category.value;
    changeFilter(view);
  });
  view.parts.category.addEventListener('blur', () => queueMicrotask(() => {
    if (gtnhState.tab === view.key && usable(view)) renderCategories(view, snapshot(view));
  }));
  view.parts.list.addEventListener('focusout', () => queueMicrotask(() => {
    if (gtnhState.tab === view.key && usable(view) && view.tradesDeferred
        && !view.parts.list.contains(document.activeElement)) render(view);
  }));
}

export function renderCoordinates(view, data) {
  const coords = Object.hasOwn(data, 'coords') ? data.coords : gtnhState.active?.vending_coords;
  for (const key of COORDS) {
    const field = view.coords[key];
    if (field !== document.activeElement && !view.coordDirty.has(key)) {
      const value = String(coords?.[key] ?? '');
      if (field.value !== value) field.value = value;
    }
  }
  const hasCoords = coords && Number.isFinite(Number(coords.x))
    && Number.isFinite(Number(coords.y)) && Number.isFinite(Number(coords.z));
  view.parts['coords-toggle'].textContent = hasCoords
    ? t('vm.coords_badge', { dim: coords.dim ?? 0, x: coords.x, y: coords.y, z: coords.z })
    : t('vm.coords_unset');
  renderCoordsDrawer(view);
}

export function saveCoordinates(view) {
  const draft = Object.fromEntries(COORDS.map((key) => [key, view.coords[key].value]));
  const coords = Object.fromEntries(COORDS.map((key) => [key, Number(draft[key])]));
  if (COORDS.some((key) => !draft[key].trim() || !Number.isSafeInteger(coords[key]))) {
    gtnhState.app.showToast('warning', t('vm.coords_err_int'));
    return;
  }
  void write(view, '/coords', coords, t('vm.coords_saved'), {
    after: () => {
      for (const key of COORDS) {
        if (view.coords[key].value === draft[key]) view.coordDirty.delete(key);
      }
      view.live.coords = coords;
      view.coordsOpen = false;
      renderCoordinates(view, snapshot(view));
    },
  });
}

export function walletMode(view, data = snapshot(view)) {
  return data.has_team && (view.wallet ?? data.wallet_mode) === 'team' ? 'team' : 'personal';
}

export function setupAutoBuy(view) {
  const form = view.parts['auto-form'];
  const fields = Object.fromEntries(['wallet_mode', 'drop_output', 'poll_interval_seconds', 'min_coin_reserve']
    .map((key) => [key, form.elements.namedItem(key)]));
  view.auto = { fields, dirty: new Set(), rows: new Map(), trades: new Map() };
  for (const [key, field] of Object.entries(fields)) {
    field.addEventListener('input', () => view.auto.dirty.add(key));
  }
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    saveAutoBuyForm(view);
  });
  const master = view.parts['auto-enabled'];
  master.addEventListener('change', () => saveAutoBuy(view, { enabled: master.checked }));
  setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return;
    if (gtnhState.tab === view.key && usable(view)) renderVendingClock(view);
  }, 1000);
  gtnhState.app?.onVisibilityChange?.((visibleNow) => {
    if (visibleNow && gtnhState.tab === view.key && usable(view)) renderVendingClock(view);
  });
}

export async function loadMissingTargets(view, data, get, current) {
  const trades = new Map(array(data.trades).map((trade) => [tradeKey(trade), trade]));
  const previous = view.auto.trades;
  view.auto.trades = trades;
  const filtered = view.category || view.parts.search.value.trim() || view.parts.only.checked;
  if (!filtered || !data.db_synced) return;
  const missing = new Set(array(snapshot(view).auto_buy?.config?.targets).map(tradeKey).filter((key) => !trades.has(key)));
  if (!missing.size) return;
  for (const key of missing) if (previous.has(key)) trades.set(key, previous.get(key));
  try {
    const unfiltered = await get(endpoint(view));
    if (!current()) return;
    for (const key of missing) trades.delete(key);
    for (const trade of array(unfiltered.trades)) {
      const key = tradeKey(trade);
      if (missing.has(key)) trades.set(key, trade);
    }
    if (gtnhState.tab === view.key) {
      renderAutoTargets(view, array(snapshot(view).auto_buy?.config?.targets));
      renderVendingClock(view);
      updateButtons(view);
    }
  } catch {
    // Filtered view remains usable if supplemental snapshot is unavailable.
  }
}

export function autoBuyTargetRow(view, key) {
  const node = el('div', 'mc-autobuy-target');
  const name = el('strong');
  const status = el('span');
  const enabled = el('input');
  enabled.type = 'checkbox';
  enabled.dataset.write = '';
  const enabledLabel = el('label', 'mc-vm-check');
  enabledLabel.append(enabled, ` ${t('vm.ab_enabled_short')}`);
  const maximum = el('input');
  Object.assign(maximum, { type: 'number', min: '0', max: '64', step: '1', required: true });
  const cap = el('label', '', `${t('vm.ab_max_cycle')} `);
  cap.append(maximum);
  const remove = button(t('vm.ab_remove'), 'auto-remove', 'mc-btn mc-btn-sm', true);
  actionData.set(remove, key);
  node.append(name, status, enabledLabel, cap, remove);
  const row = { node, name, status, enabled, maximum, dirty: false, target: null };
  maximum.addEventListener('input', () => { row.dirty = true; });
  enabled.addEventListener('change', () => changeAutoTargets(view, key, { enabled: enabled.checked }));
  return row;
}

export function renderAutoTargets(view, targets) {
  const list = view.parts['auto-targets'];
  const rows = view.auto.rows;
  const keys = new Set();
  for (const target of targets) {
    const key = tradeKey(target);
    const row = rows.get(key) ?? autoBuyTargetRow(view, key);
    const trade = view.auto.trades.get(key);
    const item = trade?.display_item ?? array(trade?.to_items)[0];
    const label = occupied(item)
      ? plainName(item)
      : (target.label || t('vm.trade_group_fallback', { group: target.trade_group_id.slice(0, 8), order: target.order + 1 }));
    row.target = target;
    if (row.name.textContent !== label) {
      row.name.textContent = label;
      row.enabled.setAttribute('aria-label', t('vm.ab_enable_aria', { label }));
      row.maximum.setAttribute('aria-label', t('vm.ab_cap_aria', { label }));
    }
    if (!view.pending || !row.node.parentNode) row.enabled.checked = target.enabled;
    if (!row.dirty && document.activeElement !== row.maximum) row.maximum.value = String(target.max_per_cycle ?? 0);
    rows.set(key, row);
    keys.add(key);
    if (row.node.parentNode !== list) list.append(row.node);
  }
  for (const [key, row] of rows) {
    if (keys.has(key)) continue;
    row.node.remove();
    rows.delete(key);
  }
  visible(view.parts['auto-empty'], !keys.size);
}

export function renderAutoBuyHistory(view, history) {
  const entries = array(history).slice(-5).reverse();
  const lang = getLang();
  const signature = JSON.stringify([lang, entries]);
  if (view.auto.historySignature === signature) return;
  view.auto.historySignature = signature;
  const locale = lang === 'zh-CN' ? 'zh-CN' : 'en-US';
  replace(view.parts['auto-history'], ...(entries.length ? entries.map((entry) => {
    const row = el('li');
    const date = new Date(entry.at * 1000);
    if (Number.isFinite(date.getTime())) {
      const time = el('time', '', date.toLocaleTimeString(locale, { hour12: false }));
      time.dateTime = date.toISOString();
      row.append(time, ' ');
    }
    row.append(t('vm.ab_history_row', { bought: entry.bought ?? 0, dropped: entry.dropped_items ?? 0 }));
    if (entry.error) row.append(el('span', 'mc-autobuy-error', ` · ${entry.error}`));
    return row;
  }) : [el('li', '', t('vm.ab_history_empty'))]));
}

export function renderAutoBuy(view, data) {
  const autoBuy = data.auto_buy;
  const config = autoBuy?.config;
  const running = autoBuy?.running_round || view.pending?.suffix === '/auto-buy/run';
  badge(
    view.parts['auto-status'],
    running ? t('vm.ab_running') : autoBuy?.active ? t('vm.ab_active') : t('vm.ab_paused'),
    running ? 'gold' : autoBuy?.active ? 'emerald' : 'muted',
  );
  badge(view.parts['auto-stats'], t('vm.ab_stats', {
    bought: autoBuy?.total_bought ?? 0,
    dropped: autoBuy?.total_dropped_items ?? 0,
  }));
  const master = view.parts['auto-enabled'];
  if (!view.pending) master.checked = config?.enabled === true;
  setBlocked(master, !config);
  setBlocked(view.parts['auto-save'], !config);
  const targets = array(config?.targets);
  view.parts['vm-ab-count'].textContent = String(targets.length);
  const abActive = Boolean(autoBuy?.active);
  view.parts['vm-ab-dot'].classList.toggle('hidden', !abActive);
  visible(view.parts['vm-ab-dot'], abActive);
  setBlocked(view.root.querySelector('[data-action="auto-run"]'), !targets.some((target) => target.enabled) || running);
  view.auto.fields.wallet_mode.options[1].disabled = !data.has_team;
  for (const [key, field] of Object.entries(view.auto.fields)) {
    field.disabled = !config;
    if (!config || view.auto.dirty.has(key) || document.activeElement === field) continue;
    if (field.type === 'checkbox') field.checked = config[key] === true;
    else field.value = String(config[key]);
  }
  renderAutoTargets(view, targets);
  renderAutoBuyHistory(view, autoBuy?.history);
  renderVendingClock(view, data);
}

export function renderVendingClock(view, data = snapshot(view)) {
  const now = Date.now() / 1000;
  const remaining = secondsUntil(data.auto_buy?.next_check_at, now);
  badge(view.parts['auto-countdown'], t('vm.ab_next_check', { time: remaining === null ? '—' : `${remaining}s` }), remaining === 0 ? 'gold' : 'muted');
  const wallet = data.auto_buy?.config?.wallet_mode;
  for (const [key, row] of view.auto.rows) {
    const [status, tone] = row.target.enabled ? tradeAvailability(view.auto.trades.get(key), now, wallet) : [t('vm.ab_disabled_short'), 'muted'];
    badge(row.status, status, tone);
  }
  for (const card of view.cards.values()) renderTradeTime(card, now, data.team_size);
}

export function saveAutoBuy(view, patch, saved, toastKey = 'vm.toast_ab_saved') {
  if (!usable(view) || view.pending || !snapshot(view).auto_buy?.config) return;
  void write(view, '/auto-buy', patch, t(toastKey), {
    after: (result) => {
      view.revision += 1;
      view.live.auto_buy = result;
      saved?.();
    },
    settled: () => render(view, false),
  });
}

export function saveAutoBuyForm(view) {
  const data = snapshot(view);
  const config = data.auto_buy?.config;
  if (!config || !view.parts['auto-form'].reportValidity()) return;
  const { fields, dirty, rows } = view.auto;
  const valueOf = (field) => field.type === 'checkbox' ? field.checked : field.value;
  const draft = new Map([...dirty].map((key) => [key, valueOf(fields[key])]));
  const patch = {};
  for (const [key, value] of draft) {
    const field = fields[key];
    if (field.type === 'number' && !Number.isSafeInteger(Number(value))) {
      gtnhState.app.showToast('warning', t('vm.ab_err_int'));
      return;
    }
    if (key === 'wallet_mode' && value === 'team' && !data.has_team) {
      gtnhState.app.showToast('warning', t('vm.ab_err_no_team'));
      return;
    }
    patch[key] = field.type === 'number' ? Number(value) : value;
  }
  const caps = new Map([...rows].filter(([, row]) => row.dirty).map(([key, row]) => [key, row.maximum.value]));
  if (caps.size) {
    patch.targets = array(config.targets).map((target) => {
      const key = tradeKey(target);
      return caps.has(key) ? { ...target, max_per_cycle: Number(caps.get(key)) } : target;
    });
  }
  if (!Object.keys(patch).length) return;
  saveAutoBuy(view, patch, () => {
    for (const [key, value] of draft) if (valueOf(fields[key]) === value) dirty.delete(key);
    for (const [key, value] of caps) {
      const row = rows.get(key);
      if (row?.maximum.value === value) row.dirty = false;
    }
  });
}

export function changeAutoTargets(view, key, changes = null) {
  const targets = [...array(snapshot(view).auto_buy?.config?.targets)];
  const index = targets.findIndex((target) => tradeKey(target) === key);
  let toastKey = 'vm.toast_ab_saved';
  if (index === -1) {
    if (!changes?.trade_group_id) return;
    targets.push(changes);
    toastKey = 'vm.toast_ab_added';
  } else if (changes) {
    targets[index] = { ...targets[index], ...changes };
  } else {
    targets.splice(index, 1);
    toastKey = 'vm.toast_ab_removed';
  }
  saveAutoBuy(view, { targets }, undefined, toastKey);
}

export function toggleAutoTarget(view, card) {
  const trade = card?.trade;
  if (!trade) return;
  const key = tradeKey(trade);
  const subscribed = array(snapshot(view).auto_buy?.config?.targets).some((target) => tradeKey(target) === key);
  const item = trade.display_item ?? array(trade.to_items)[0];
  changeAutoTargets(view, key, subscribed ? null : {
    trade_group_id: trade.trade_group_id,
    order: trade.order,
    label: occupied(item) ? plainName(item) : t('vm.trade_fallback', { order: trade.order + 1 }),
    enabled: true,
    max_per_cycle: 0,
  });
}

export function runAutoBuy(view) {
  void write(
    view,
    '/auto-buy/run',
    {},
    (result) => t('vm.ab_run_toast', { bought: result.bought ?? 0, dropped: result.dropped_items ?? 0 }),
    { inventory: true, settled: () => render(view, false) },
  );
  render(view, false);
}

export function renderVending(view, data, full) {
  const open = data.session_open === true;
  badge(view.parts.session, open ? t('vm.session_open') : t('vm.session_closed'), open ? 'emerald' : 'muted');
  const syncLabel = t('vm.syncing_trades');
  const showingProgress = renderProgress(view, syncLabel, data.sync_progress, Boolean(data.sync_progress?.active));
  if (showingProgress) {
    badge(view.parts['sync-status'], syncProgressSummary(syncLabel, data.sync_progress).badgeText, 'gold');
  } else {
    badge(
      view.parts['sync-status'],
      data.db_synced ? t('vm.sync_done', { count: shown(data.total_trades) }) : t('vm.sync_pending'),
      data.db_synced ? 'emerald' : 'muted',
    );
  }
  badge(view.parts.space, t('inv.space', { count: shown(data.free_slots) }));
  badge(view.parts['team-size'], t('vm.team_online', { count: shown(data.team_size) }), data.has_team ? 'emerald' : 'muted');
  const pos = data.player_pos;
  if (pos && Number.isFinite(pos.x) && Number.isFinite(pos.y) && Number.isFinite(pos.z)) {
    badge(
      view.parts['player-pos'],
      t('vm.pos', { dim: shown(pos.dim), x: Math.floor(pos.x), y: Math.floor(pos.y), z: Math.floor(pos.z) }),
    );
  } else {
    badge(view.parts['player-pos'], t('vm.pos_empty'));
  }
  renderCoordinates(view, data);
  const wallet = view.parts.wallet;
  wallet.options[1].disabled = !data.has_team;
  if (wallet.value !== walletMode(view, data)) wallet.value = walletMode(view, data);
  const session = view.root.querySelector('[data-action="session"]');
  session.textContent = open ? t('vm.close') : t('vm.open');
  session.classList.toggle('mc-btn-danger', open);

  const currencies = array(data.currencies);
  const labels = new Map(currencies.map(({ type, label }) => [type, currencyLabel(type, label)]));
  const enrichedCoins = currencies.map(({ type, label }) => ({
    type,
    label: currencyLabel(type, label),
    balance: Number(data.wallet_coins?.[type]) || 0,
    me: Number(data.me_coins?.[type]) || 0,
  }));
  const nonZeroCoins = enrichedCoins.filter((entry) => entry.balance > 0 || entry.me > 0);
  badge(
    view.parts['coins-summary'],
    t('vm.coins_non_zero_count', { shown: nonZeroCoins.length, total: enrichedCoins.length }),
    nonZeroCoins.length > 0 ? 'gold' : 'muted',
  );
  const coinToggle = view.parts['coins-toggle'];
  const canToggleCoins = enrichedCoins.length > 0 && nonZeroCoins.length < enrichedCoins.length;
  visible(coinToggle, canToggleCoins);
  if (canToggleCoins) {
    coinToggle.textContent = view.showAllCoins
      ? t('vm.coins_non_zero')
      : t('vm.coins_show_all', { total: enrichedCoins.length });
  }
  const visibleCoins = view.showAllCoins ? enrichedCoins : nonZeroCoins;
  const coinNodes = visibleCoins.length
    ? visibleCoins.map(({ label, balance, me }) => {
      const coin = el('div', 'mc-coin-tile');
      coin.append(
        el('span', 'mc-coin-label', label),
        badge(el('span'), t('vm.coin_wallet', { amount: balance }), balance ? 'gold' : 'muted'),
      );
      if (me > 0) coin.append(badge(el('span'), t('vm.coin_me', { amount: me }), 'gold'));
      return coin;
    })
    : [el('span', 'mc-autobuy-hint', t('vm.coins_empty'))];
  replace(view.parts.coins, ...coinNodes);

  const outputs = array(data.output_items).filter(occupied);
  visible(view.parts.output, outputs.length > 0);
  replace(view.parts['output-items'], ...outputs.map((item) => chip(item)));
  view.parts['vm-catalog-count'].textContent = String(data.total_trades ?? array(data.trades).length ?? 0);
  renderAutoBuy(view, data);
  const subscribed = new Set(array(data.auto_buy?.config?.targets).map(tradeKey));
  for (const [key, card] of view.cards) renderSubscription(card, subscribed.has(key), Boolean(data.auto_buy?.config));
  if (!full) return;

  renderCategories(view, data);
  renderTrades(view, pageOf(view, array(data.trades)), labels, subscribed, Boolean(data.auto_buy?.config));
}

export function renderCategories(view, data) {
  const select = view.parts.category;
  if (select === document.activeElement) return;
  const categories = array(data.categories);
  const options = [['', t('vm.all_categories')], ...categories.map((category) => [
    category, categoryLabel(category),
  ])];
  if (view.category && !categories.includes(view.category)) {
    options.push([view.category, categoryLabel(view.category)]);
  }
  const signature = JSON.stringify([getLang(), options]);
  if (view.categorySignature !== signature) {
    replace(select, ...options.map(([value, label]) => {
      const opt = el('option', '', label);
      opt.value = value;
      return opt;
    }));
    select.value = view.category;
    view.categorySignature = signature;
  }
}

export function tradeKey({ trade_group_id, order }) {
  return JSON.stringify([trade_group_id, order]);
}

export function secondsUntil(timestamp, now) {
  return Number.isFinite(timestamp) ? Math.max(0, Math.ceil(timestamp - now)) : null;
}

export function cooldownLabel(seconds) {
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes}m${String(seconds % 60).padStart(2, '0')}s` : `${seconds}s`;
}

export function tradeAvailability(trade, now, wallet) {
  const live = trade?.live;
  if (!live) return [t('vm.status_unchecked'), 'muted', 0, false];
  if (live.enabled === false) return [t('vm.status_unavailable'), 'redstone', 0, false];
  const available = wallet ? live[`tradable_now_${wallet}`] ?? live.available : live.available;
  const remaining = secondsUntil(live.ready_at, now) ?? Math.max(0, live.cooldown ?? 0);
  const exhausted = live.remaining_in_window === 0;
  if (remaining > 0 && (exhausted || (!available && live.remaining_in_window == null))) {
    return [t('vm.status_cooldown', { time: cooldownLabel(remaining) }), 'gold', remaining, true];
  }
  if (available && !exhausted) return [t('vm.status_available'), 'emerald', remaining, false];
  if (live.ready_at != null && !remaining) return [t('vm.status_refreshing'), 'muted', 0, false];
  return [t('vm.status_unavailable'), 'redstone', remaining, false];
}

export function renderTradeTime(card, now, teamSize) {
  const [status, tone, cooldown, isCooling] = tradeAvailability(card.trade, now);
  badge(card.status, status, tone);
  const live = card.trade?.live;
  const hasQuota = Number.isFinite(live?.remaining_in_window);
  visible(card.quota, hasQuota);
  if (hasQuota) {
    const used = live.cooldown >= 0 ? Math.max(0, live.cd_trade_count ?? 0) : 0;
    const limit = Number.isFinite(teamSize) ? Math.max(1, teamSize) : used + live.remaining_in_window;
    badge(card.quota, t('vm.quota', { used, limit }), 'muted');
  }
  const refreshing = cooldown > 0 && !isCooling;
  visible(card.refresh, refreshing);
  if (refreshing) badge(card.refresh, t('vm.refresh_in', { time: cooldownLabel(cooldown) }), 'gold');
}

export function renderSubscription(card, subscribed, ready) {
  const control = card.subscribe;
  control.textContent = subscribed ? t('vm.subscribed') : t('vm.subscribe');
  control.classList.toggle('is-subscribed', subscribed);
  control.setAttribute('aria-pressed', String(subscribed));
  setBlocked(control, !ready);
}

export function tradeCard(view, key) {
  const node = el('article', 'mc-trade-card');
  const info = el('div', 'mc-trade-info');
  const qty = el('input', 'mc-qty-input');
  qty.type = 'number';
  qty.min = '1';
  qty.max = '64';
  qty.step = '1';
  qty.required = true;
  qty.value = view.quantities.get(key) ?? '1';
  qty.setAttribute('aria-label', t('vm.qty_aria'));
  qty.addEventListener('input', () => view.quantities.set(key, qty.value));
  const buy = button(t('vm.buy'), 'buy', 'mc-btn mc-btn-primary', true);
  const buyDrop = button(t('vm.buy_drop'), 'buy-drop', 'mc-btn mc-btn-gold', true);
  const subscribe = button(t('vm.subscribe'), 'subscribe', 'mc-btn', true);
  const controls = el('div', 'mc-trade-controls');
  controls.append(qty, buy, buyDrop, subscribe);
  node.append(info, controls);
  const card = {
    node, info, qty, buy, buyDrop, subscribe, trade: null, labelSignature: null,
    status: el('span'), quota: el('span'), refresh: el('span'),
  };
  for (const control of [buy, buyDrop, subscribe]) actionData.set(control, card);
  return card;
}

export function renderTrade(card, trade, labels, labelSignature) {
  if (card.trade === trade && card.labelSignature === labelSignature) return;
  card.trade = trade;
  card.labelSignature = labelSignature;
  card.qty.setAttribute('aria-label', t('vm.qty_aria'));
  card.buy.textContent = t('vm.buy');
  card.buyDrop.textContent = t('vm.buy_drop');
  const outputs = array(trade.to_items);
  const outputRow = el('div', 'mc-trade-output');
  for (const item of (outputs.length ? outputs : [trade.display_item]).filter(occupied)) outputRow.append(chip(item));
  const costs = el('div', 'mc-trade-cost');
  costs.append(el('span', '', t('vm.cost')));
  for (const { type, value } of array(trade.from_currency)) {
    costs.append(badge(el('span'), `${labels.get(type) ?? currencyLabel(type, type)} ×${value}`, 'gold'));
  }
  for (const item of array(trade.from_items).filter(occupied)) costs.append(chip(item));
  for (const item of array(trade.non_consumed_items).filter(occupied)) {
    const required = el('span', 'mc-trade-required');
    required.append(chip(item), badge(el('span'), `[${t('vm.non_consumed')}]`, 'muted'));
    costs.append(required);
  }
  const meta = el('div', 'mc-trade-meta');
  meta.append(card.status, card.quota, card.refresh);
  replace(card.info, outputRow, meta, costs);
  for (const control of [card.buy, card.buyDrop]) setBlocked(control, trade.live?.available === false);
}

export function renderTrades(view, trades, labels, subscribed, ready) {
  const grid = view.parts.list;
  const focused = document.activeElement;
  const labelSignature = JSON.stringify([getLang(), [...labels]]);
  const shownCards = new Map();
  for (const trade of trades) {
    const key = tradeKey(trade);
    const card = view.cards.get(key) ?? tradeCard(view, key);
    renderTrade(card, trade, labels, labelSignature);
    renderSubscription(card, subscribed.has(key), ready);
    shownCards.set(key, card);
  }
  view.tradesDeferred = grid.contains(focused);
  for (const [key, card] of view.cards) {
    if (shownCards.has(key)) continue;
    if (card.node.contains(focused)) continue;
    if (gtnhState.tooltipOwner && card.node.contains(gtnhState.tooltipOwner)) hideTooltip();
    card.node.remove();
    view.cards.delete(key);
  }
  let next = grid.firstElementChild;
  for (const [key, card] of shownCards) {
    view.cards.set(key, card);
    if (view.tradesDeferred) {
      if (card.node.parentNode !== grid) grid.append(card.node);
    } else if (card.node === next) {
      next = next.nextElementSibling;
    } else {
      grid.insertBefore(card.node, next);
    }
  }
  visible(view.parts.empty, Boolean(view.data && !grid.childElementCount));
  renderVendingClock(view);
}

export function vendingDropMessage(result, bought = false) {
  const base = t(bought ? 'vm.toast_bought_drop' : 'vm.toast_dropped', {
    items: result.dropped_items ?? 0,
    slots: result.dropped_slots ?? 0,
  });
  const rem = result.remaining_output > 0 ? t('vm.toast_dropped_rem', { rem: result.remaining_output }) : '';
  return `${base}${rem}`;
}

export function buyTrade(view, card, dropOutput = false) {
  const trade = card?.trade;
  if (!trade || trade.live?.available === false || !card.qty.reportValidity()) return;
  void write(
    view,
    '/buy',
    {
      trade_group_id: trade.trade_group_id,
      order: trade.order,
      wallet_mode: walletMode(view),
      count: Number(card.qty.value),
      drop_output: dropOutput,
      auto_collect: !dropOutput && view.parts['auto-collect'].checked,
      keep_session_open: view.parts['keep-open'].checked,
    },
    dropOutput ? (result) => vendingDropMessage(result, true) : t('vm.toast_buy_done'),
    { inventory: true },
  );
}
