(() => {
  'use strict';

  const PAGE_SIZE = 60;
  const COORDS = ['dim', 'x', 'y', 'z'];
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const MIN_ZOOM = 0.35;
  const MAX_ZOOM = 2.5;
  const PRESET_API = '/api/quest-choice-presets';
  const INVENTORY_GROUPS = [
    ['armor', 5, 4], ['offhand', 45, 1], ['main', 9, 27], ['hotbar', 36, 9],
  ];
  const inventoryShell = `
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

  const questPresetBar = `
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

  const questsShell = `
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

  const quests2dShell = `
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
      </div>
      <aside class="mc-subpanel mc-q2d-inspector" data-part="inspector" aria-label="Quest details" data-i18n-aria="quest.2d_inspector_aria"></aside>
    </div>`;

  const vendingShell = `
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

  function init() {
    const app = window.GtnhApp;
    if (!app) return;

    const views = {};
    const items = new WeakMap();
    const actionData = new WeakMap();
    const questRepeatBadges = new WeakMap();
    let tooltipOwner = null;
    let active = null;
    let activeId = null;
    let tab = app.getActiveTab();
    let badges = { inv: 0, quests: 0, vendingOpen: false };
    let presetList = [];
    let presetListRequest = null;
    let presetListNotice = null;
    let presetSession = 0;
    let questBinding = newQuestBinding();

    const array = (value) => Array.isArray(value) ? value : [];
    const occupied = (item) => Boolean(item && !item.empty);
    const shown = (value) => value ?? '—';
    const cancelled = (error) => error?.aborted || error?.name === 'AbortError';
    const t = (key, params) => (app.t ? app.t(key, params) : (window.MccI18n ? window.MccI18n.t(key, params) : key));
    const getLang = () => (app.getLang ? app.getLang() : (window.MccI18n?.getLang?.() || 'en'));
    const currencyLabel = (type, fallback) => (app.currencyLabel ? app.currencyLabel(type, fallback) : (fallback || type));
    const categoryLabel = (category) => (app.categoryLabel ? app.categoryLabel(category) : category);

    function el(tag, className, text) {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text != null) node.textContent = String(text);
      return node;
    }

    function mcText(tag, raw, className) {
      const node = el(tag, className);
      // The bridge formats Minecraft colors and escapes the source text.
      node.innerHTML = app.renderMcText(String(raw ?? ''));
      return node;
    }

    function visible(node, show) {
      node.hidden = !show;
      node.style.display = show ? '' : 'none';
    }

    function badge(node, text, tone = '') {
      const className = `mc-badge${tone ? ` is-${tone}` : ''}`;
      if (node.className !== className) node.className = className;
      if (node.textContent !== text) node.textContent = text;
      return node;
    }

    function button(label, action, className = 'mc-btn', writable = false) {
      const node = el('button', className, label);
      node.type = 'button';
      node.dataset.action = action;
      if (writable) node.dataset.write = '';
      return node;
    }

    function setBlocked(node, blocked) {
      node.toggleAttribute('data-blocked', Boolean(blocked));
    }

    function updateButtons(view) {
      const busy = view.pending || (view.apiKey === 'quests' && questBinding.pending);
      for (const node of view.root.querySelectorAll('[data-write]')) {
        node.disabled = Boolean(busy || node.hasAttribute('data-blocked'));
      }
    }

    function hideTooltip() {
      if (tooltipOwner) app.hideTooltip();
      tooltipOwner = null;
    }

    function showTooltip(owner, position) {
      const item = items.get(owner);
      if (!item) return;
      tooltipOwner = owner;
      app.showTooltip(position, {
        title: nameOf(item), mod: item.mod_id, id: item.registry, lines: array(item.tooltip),
      });
    }

    function replace(node, ...children) {
      if (tooltipOwner && node.contains(tooltipOwner)) hideTooltip();
      node.replaceChildren(...children);
    }

    function nameOf(item) {
      if (app.itemName) return app.itemName(item);
      return item?.name || item?.registry || item?.item_id || t('common.item');
    }

    function plainName(item) {
      return String(nameOf(item)).replace(/§[0-9a-fk-or]/gi, '');
    }

    function icon(item) {
      const box = el('span', 'mc-item-visual');
      const initials = Array.from(plainName(item).trim().toUpperCase()).slice(0, 2).join('');
      const fallback = el('span', 'mc-item-fallback', initials || '??');
      box.append(fallback);
      if (item.has_icon && item.icon_key) {
        const image = el('img', 'mc-item-icon');
        image.draggable = false;
        image.loading = 'lazy';
        image.alt = '';
        image.width = 32;
        image.height = 32;
        image.style.imageRendering = 'pixelated';
        visible(fallback, false);
        image.addEventListener('error', () => {
          image.remove();
          visible(fallback, true);
        }, { once: true });
        image.src = `/api/catalog/icon/${encodeURIComponent(item.icon_key)}`;
        box.prepend(image);
      }
      return box;
    }

    function itemVisual(item, glyph) {
      return occupied(item) ? icon(item) : el('span', 'mc-item-visual mc-item-fallback', glyph);
    }

    function chip(item, choice = false) {
      const node = choice
        ? button('', 'choice', 'mc-item-chip mc-choice-btn', true)
        : el('span', 'mc-item-chip');
      if (!choice) node.tabIndex = 0;
      items.set(node, item);
      node.append(icon(item), mcText('span', nameOf(item), 'mc-item-name'));
      if (item.count != null) node.append(el('span', 'mc-item-count', `×${item.count}`));
      return node;
    }

    function attachItemTooltips(root) {
      root.addEventListener('mouseenter', (event) => {
        if (items.has(event.target)) showTooltip(event.target, event);
      }, true);
      root.addEventListener('mousemove', (event) => {
        const owner = event.target.closest?.('.mc-slot, .mc-item-chip, .mc-q2d-node');
        if (!items.has(owner)) return;
        if (owner === tooltipOwner) app.moveTooltip(event);
        else showTooltip(owner, event);
      });
      root.addEventListener('mouseleave', (event) => {
        if (event.target === tooltipOwner) hideTooltip();
      }, true);
      root.addEventListener('focus', (event) => {
        if (items.has(event.target)) showTooltip(event.target, event.target);
      }, true);
      root.addEventListener('blur', (event) => {
        if (event.target === tooltipOwner) hideTooltip();
      }, true);
    }

    function mount(key, shell, actions, { apiKey = key } = {}) {
      const root = document.getElementById(`view-${key}`);
      if (!root) return null;
      const gate = el('div', 'mc-subpanel');
      const gateText = el('p');
      const modeButton = button(t('inst.switch_gtnh_btn'), 'mode', 'mc-btn mc-btn-primary');
      gate.append(gateText, modeButton);
      const body = el('div');
      body.innerHTML = shell;
      const notice = el('p', 'mc-view-notice');
      notice.setAttribute('role', 'status');
      body.prepend(notice);
      root.replaceChildren(gate, body);
      app.applyDom?.(root);

      const view = {
        key, apiKey, root, gate, gateText, modeButton, body, notice, data: null, live: {},
        dataSyncedAtSec: 0, liveSyncedAtSec: 0,
        generation: 0, seq: 0, revision: 0, controller: null, filterTimer: null, wsTimer: null,
        loadingTimer: null, loadingShown: false, progressTimer: null, progressShown: false,
        dirty: true, pending: null, error: '', page: 0,
        chapter: '', category: '', selected: null, dragFrom: null, slots: new Map(),
        coordDirty: new Set(), wallet: null, cards: new Map(), quantities: new Map(),
        invSubTab: 'backpack', container: null, containerPending: false,
        vmSubTab: 'catalog', coordsOpen: false, showAllCoins: false,
        parts: Object.fromEntries(Array.from(body.querySelectorAll('[data-part]'),
          (node) => [node.dataset.part, node])),
      };
      views[key] = view;

      root.addEventListener('click', (event) => {
        const control = event.target.closest('button[data-action]');
        if (!control || control.disabled || !root.contains(control)) return;
        const action = control.dataset.action;
        if (action === 'mode') {
          app.switchMode('gtnh_interactive').catch((error) => {
            if (!cancelled(error) && error?.status !== 401) app.showToast('error', error.message);
          });
        } else if (usable(view)) {
          actions[action]?.(view, actionData.get(control), control);
        }
      });
      attachItemTooltips(root);

      if (view.parts.search) {
        view.parts.search.addEventListener('input', () => changeFilter(view, 220));
        view.parts.only.addEventListener('change', () => changeFilter(view));
      }
      return view;
    }

    function usable(view) {
      return activeId !== null && active?.mode === 'gtnh_interactive';
    }

    function renderGate(view) {
      const ready = usable(view);
      visible(view.gate, !ready);
      visible(view.body, ready);
      visible(view.modeButton, !ready && activeId !== null);
      view.modeButton.textContent = t('inst.switch_gtnh_btn');
      view.gateText.textContent = activeId === null
        ? t('gtnh.no_instance')
        : t('gtnh.mode_required');
    }

    function snapshot(view) {
      return { ...view.data, ...view.live };
    }

    function syncBadges(view) {
      const data = snapshot(view);
      if (view.key === 'inventory' && Number.isFinite(data.free_slots)) badges.inv = data.free_slots;
      if (view.apiKey === 'quests' && Number.isFinite(data.claimable_count)) badges.quests = data.claimable_count;
      if (view.key === 'vending' && typeof data.session_open === 'boolean') {
        badges.vendingOpen = data.session_open;
        if (inventory && tab === 'inventory') renderContainer(inventory);
      }
    }

    function publishBadges() {
      app.updateTabBadges({ ...badges });
    }

    function clearVisualTimers(view) {
      clearTimeout(view.loadingTimer);
      clearTimeout(view.progressTimer);
      view.loadingTimer = view.progressTimer = null;
      view.loadingShown = false;
      view.progressShown = false;
    }

    function renderNotice(view) {
      const loading = Boolean(!view.error && !view.data && view.controller);
      if (!loading) {
        clearTimeout(view.loadingTimer);
        view.loadingTimer = null;
        view.loadingShown = false;
      } else if (!view.loadingShown && view.loadingTimer == null) {
        view.loadingTimer = setTimeout(() => {
          view.loadingTimer = null;
          if (!view.error && !view.data && view.controller && tab === view.key) {
            view.loadingShown = true;
            renderNotice(view);
          }
        }, 200);
      }
      const message = view.error || (loading && view.loadingShown ? t('gtnh.loading') : '');
      view.notice.textContent = message;
      view.notice.classList.toggle('is-loading', Boolean(!view.error && message));
      view.notice.classList.toggle('is-error', Boolean(view.error));
      visible(view.notice, Boolean(message));
    }

    function render(view, full = true) {
      renderGate(view);
      if (tab !== view.key || !usable(view)) return;
      const data = snapshot(view);
      renderNotice(view);
      if (view.key === 'inventory') {
        renderInventory(view, data);
        renderContainer(view);
      }
      if (view.key === 'quests') renderQuests(view, data, full);
      if (view.key === 'quests-2d') renderQuests2D(view, data);
      if (view.key === 'vending') renderVending(view, data, full);
      updateButtons(view);
    }

    function endpoint(view, suffix = '') {
      return `/api/instances/${encodeURIComponent(activeId)}/${view.apiKey}${suffix}`;
    }

    function query(view) {
      if (view.key === 'inventory') return '';
      if (view.key === 'quests-2d') return `?${new URLSearchParams({ chapter: view.chapter })}`;
      const params = new URLSearchParams({ search: view.parts.search.value.trim() });
      if (view.key === 'quests') {
        params.set('chapter', view.chapter);
        params.set('only_claimable', String(view.parts.only.checked));
        params.set('offset', String(view.page * PAGE_SIZE));
        params.set('limit', String(PAGE_SIZE));
      } else {
        params.set('category', view.category);
        params.set('only_available', String(view.parts.only.checked));
      }
      return `?${params}`;
    }

    function invalidate(view) {
      view.seq += 1;
      view.controller?.abort();
      view.controller = null;
      clearTimeout(view.wsTimer);
      clearTimeout(view.filterTimer);
      view.wsTimer = view.filterTimer = null;
    }

    async function load(view) {
      if (!view || tab !== view.key || !usable(view)) return;
      invalidate(view);
      const seq = view.seq;
      const epoch = view.generation;
      const revision = view.revision;
      const controller = new AbortController();
      const current = () => view.generation === epoch && view.seq === seq && usable(view);
      view.controller = controller;
      view.error = '';
      view.dirty = false;
      renderNotice(view);
      try {
        const get = (path) => app.apiFetch(path, { signal: controller.signal });
        // An unmatched chapter returns the chapter list without the whole quest library.
        const suffix = view.key === 'quests-2d' && !view.chapter ? '?chapter=-' : query(view);
        let data = await get(endpoint(view) + suffix);
        if (!current()) return;
        while (view.key === 'quests' && data.matched_quests != null && view.page > lastPageOf(data.matched_quests)) {
          // A claim or sync can remove the last page while it is open.
          view.page = lastPageOf(data.matched_quests);
          data = await get(endpoint(view) + query(view));
          if (!current()) return;
        }
        if (view.key === 'quests-2d') {
          const chapters = array(data.chapters);
          if (!chapters.some((chapter) => String(chapter.id) === view.chapter)) {
            const first = chapters.find((chapter) => questEntries(chapter).length) ?? chapters[0];
            view.chapter = first ? String(first.id) : '';
            if (first) data = await get(endpoint(view) + query(view));
            if (!current()) return;
          }
          view.loadedChapter = view.chapter;
        }
        const fetchedAt = Date.now() / 1000;
        view.data = data;
        view.dataSyncedAtSec = fetchedAt;
        if (view.apiKey === 'quests') syncPresetSnapshot(view, data);
        if (view.revision === revision) {
          view.live = {};
          view.liveSyncedAtSec = fetchedAt;
        }
        syncBadges(view);
        publishBadges();
        const targets = view.key === 'vending' ? loadMissingTargets(view, data, get, current) : null;
        render(view);
        if (targets) await targets;
      } catch (error) {
        if (current() && !cancelled(error)) {
          view.error = String(error?.data?.message || error?.message || t('gtnh.load_failed'));
          view.dirty = true;
        }
      } finally {
        if (current()) {
          view.controller = null;
          renderNotice(view);
          if (view.dirty && !view.error) scheduleRefresh(view);
        }
      }
    }

    function changeFilter(view, delay = 0) {
      invalidate(view);
      view.page = 0;
      view.dirty = true;
      if (tab !== view.key) return;
      if (delay) view.filterTimer = setTimeout(() => load(view), delay);
      else void load(view);
    }

    function scheduleRefresh(view) {
      if (!view || !usable(view)) return;
      view.dirty = true;
      if (tab !== view.key || view.wsTimer != null || view.filterTimer != null || view.controller) return;
      view.wsTimer = setTimeout(() => load(view), 120);
    }

    function refreshWrite(view, options, inventoryRevision) {
      if (view.key !== 'inventory' || view.revision === inventoryRevision) scheduleRefresh(view);
      if (view.apiKey === 'quests') {
        scheduleRefresh(views[view.key === 'quests' ? 'quests-2d' : 'quests']);
      }
      if (options.inventory && views.inventory?.revision === inventoryRevision) scheduleRefresh(views.inventory);
    }

    async function write(view, suffix, body, message, options = {}) {
      if (!usable(view) || view.pending || (view.apiKey === 'quests' && questBinding.pending)) return;
      const epoch = view.generation;
      const inventoryRevision = views.inventory?.revision;
      const id = active?.id;
      const url = endpoint(view, suffix);
      const pending = { suffix };
      const current = () => view.generation === epoch && usable(view);
      const post = (payload) => app.apiMutateWithPin(url, payload, id);
      view.pending = pending;
      if (view.apiKey === 'quests') renderPresetBars();
      else updateButtons(view);
      try {
        let result;
        try {
          result = await post(body);
        } catch (error) {
          if (!current() || cancelled(error)) return;
          if (!options.claim || body.drop_after_claim || error?.status !== 409 || error.data?.code !== 'inventory_full') throw error;
          const needed = error.data.needed ?? error.data.needed_slots ?? options.estimated ?? t('common.unknown');
          const free = error.data.free ?? error.data.free_slots ?? snapshot(view).free_slots ?? t('common.unknown');
          const confirmed = await app.confirmDialog({
            title: t('quest.overflow_title'),
            message: t('quest.overflow_msg', { free, needed }),
            confirmText: t('quest.overflow_confirm'),
            danger: true,
          });
          if (!confirmed || !current()) return;
          result = await post({ ...body, force: true });
        }
        if (!current()) return;
        options.after?.(result);
        const emptyClaim = options.claim && Array.isArray(result.claimed_ids) && result.claimed_ids.length === 0;
        app.showToast(emptyClaim ? 'info' : 'success', typeof message === 'function' ? message(result) : message);
        refreshWrite(view, options, inventoryRevision);
      } catch (error) {
        if (!current() || cancelled(error)) return;
        if (options.claim && error?.status === 409 && error.data?.code === 'preset_conflict') {
          app.showToast('warning', t('qpreset.toast_conflict'));
          refreshQuestSnapshots();
        } else if (options.claim && error?.status === 400 && error.data?.code === 'no_preset') {
          app.showToast('warning', t('qpreset.toast_no_preset'));
          refreshQuestSnapshots();
        } else if (options.claim && error?.status === 409 && error.data?.code === 'choice_required') {
          app.showToast('warning', t('quest.choice_required_toast'));
        } else if (body.drop_after_claim && error?.data?.code === 'inventory_full') {
          const partial = array(error.data.claimed_ids).length;
          app.showToast('warning', t('quest.inv_full_drop_toast', {
            partial: partial ? `${questDropMessage(error.data)} ` : '',
          }));
          if (partial) refreshWrite(view, options, inventoryRevision);
        } else {
          app.showToast('error', String(error?.data?.message || error?.message || t('gtnh.action_failed')));
        }
      } finally {
        if (view.pending === pending) {
          view.pending = null;
          if (view.key === 'inventory') render(view);
          else {
            options.settled?.();
            if (view.apiKey === 'quests') renderPresetBars();
            else updateButtons(view);
          }
        }
      }
    }

    function slotContents(node, item) {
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

    function clearDragState(view) {
      view.dragFrom = null;
      for (const { node } of view.slots.values()) {
        node.classList.remove('is-dragging', 'is-drag-over');
      }
    }

    function swapSlots(view, fromSlot, toSlot) {
      if (!view.data || view.pending || fromSlot === toSlot) return;
      void write(view, '/swap', { from_slot: fromSlot, to_slot: toSlot }, t('inv.toast_swapped'), {
        after: () => { view.selected = null; render(view); },
      });
    }

    function setupInventory(view) {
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
          view.slots.set(slot, { node, item: undefined });
          view.parts[part].append(node);
        }
      }
      setupContainer(view);
    }

    function containerEndpoint(suffix = '') {
      return `/api/instances/${encodeURIComponent(activeId)}/container${suffix}`;
    }

    function renderInventorySubTab(view) {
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

    function setupContainer(view) {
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
      }
    }

    function fillContainerFromKeeper(view) {
      const afk = app.getAfkConfig?.();
      const keeper = afk?.block_keeper || afk?.config?.block_keeper;
      if (!keeper) return;
      if (keeper.x != null) view.containerCoords.x.value = String(Math.trunc(keeper.x));
      if (keeper.y != null) view.containerCoords.y.value = String(Math.trunc(keeper.y));
      if (keeper.z != null) view.containerCoords.z.value = String(Math.trunc(keeper.z));
      if (keeper.direction != null) view.containerCoords.direction.value = String(keeper.direction);
      if (active?.dim != null) view.containerCoords.dim.value = String(active.dim);
    }

    function containerSlotButton(item, slotIndex, busy) {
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

    function renderContainer(view) {
      const c = view.container || { open: false };
      const open = c.open === true;
      const vmOpen = Boolean(badges.vendingOpen);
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

    async function loadContainer(view) {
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

    async function openContainer(view) {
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

    async function clickContainerSlot(view, slot, button = 0, mode = 0) {
      if (!usable(view) || view.containerPending || !view.container?.open) return;
      const epoch = view.generation;
      const id = activeId;
      view.containerPending = true;
      renderContainer(view);
      try {
        const result = await app.apiMutateWithPin(containerEndpoint('/click'), { slot, button, mode }, id);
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

    async function closeContainer(view) {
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

    function renderInventory(view, data) {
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
        const canDrag = occupied(item) && !view.pending && !hasCursor;
        node.draggable = canDrag;
        node.classList.toggle('is-held', held !== null && slot === 36 + held);
        node.classList.toggle('is-selected', slot === view.selected);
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

    function selectSlot(view, slot) {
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

    function drop(view, all) {
      const slot = view.selected;
      if (occupied(view.slots.get(slot)?.item)) {
        void write(view, '/drop', { slot, drop_all: all }, all ? t('inv.toast_dropped_stack') : t('inv.toast_dropped_one'));
      }
    }

    function byteLabel(bytes) {
      const size = Math.max(0, Number(bytes) || 0);
      if (size >= 1024 ** 2) return `${(size / 1024 ** 2).toFixed(2)} MB`;
      if (size >= 1024) return `${Math.round(size / 1024)} KB`;
      return `${size} B`;
    }

    function syncProgressSummary(label, sync) {
      const bytes = Number(sync?.received_bytes) || 0;
      const total = Number(sync?.total_bytes) || 0;
      const pct = total > 0 ? Math.max(0, Math.min(100, Math.round(100 * bytes / total))) : null;
      const badgeText = pct === null
        ? (bytes > 0 ? t('gtnh.syncing_bytes', { bytes: byteLabel(bytes) }) : t('gtnh.syncing_ellipsis'))
        : t('gtnh.syncing_pct', { pct, bytes: byteLabel(bytes) });
      const fullText = pct === null
        ? `${label} ${byteLabel(bytes)}`
        : `${label} ${byteLabel(bytes)} / ${byteLabel(total)} (${pct}%)`;
      return { pct, badgeText, fullText };
    }

    function renderProgress(view, label, sync, show) {
      const part = view.parts.progress;
      if (!show) {
        clearTimeout(view.progressTimer);
        view.progressTimer = null;
        view.progressShown = false;
        visible(part, false);
        return false;
      }
      if (!view.progressShown) {
        visible(part, false);
        if (view.progressTimer == null) {
          view.progressTimer = setTimeout(() => {
            view.progressTimer = null;
            view.progressShown = true;
            if (tab === view.key && usable(view)) render(view, false);
          }, 200);
        }
        return false;
      }
      visible(part, true);
      if (!part.firstElementChild) {
        const wrap = el('div', 'mc-xp-wrap');
        const text = el('div', 'mc-xp-label');
        const bar = el('div', 'mc-xp-bar');
        bar.setAttribute('role', 'progressbar');
        const fill = el('div', 'mc-xp-fill');
        bar.append(fill);
        wrap.append(text, bar);
        part.append(wrap);
      }
      const wrap = part.firstElementChild;
      const [text, bar] = wrap.children;
      const { pct, fullText } = syncProgressSummary(label, sync);
      text.textContent = fullText;
      bar.setAttribute('aria-label', label);
      bar.setAttribute('aria-valuetext', fullText);
      if (pct === null) bar.removeAttribute('aria-valuenow');
      else bar.setAttribute('aria-valuenow', String(pct));
      wrap.classList.toggle('is-indeterminate', pct === null);
      bar.firstElementChild.style.width = pct === null ? '' : `${pct}%`;
      return true;
    }

    function lastPageOf(total) {
      return Math.max(0, Math.ceil(total / PAGE_SIZE) - 1);
    }

    function pageOf(view, entries) {
      view.page = Math.min(view.page, lastPageOf(entries.length));
      const start = view.page * PAGE_SIZE;
      const end = Math.min(start + PAGE_SIZE, entries.length);
      renderPage(view, start, end, entries.length);
      return entries.slice(start, end);
    }

    function renderPage(view, start, end, total) {
      const page = view.parts.page;
      page.textContent = `${total ? start + 1 : 0}–${end} / ${total}`;
      visible(page, total > PAGE_SIZE);
      visible(view.root.querySelector('[data-action="previous"]'), start > 0);
      visible(view.root.querySelector('[data-action="more"]'), end < total);
    }

    function formatQuestCooldown(seconds) {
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

    function questRepeatRemaining(quest, syncedAtSec = 0, nowSec = Date.now() / 1000) {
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

    function updateQuestRepeatBadge(node, quest, syncedAtSec, nowSec = Date.now() / 1000) {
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

    function questRepeatBadge(quest, syncedAtSec = 0) {
      const node = el('span');
      const originSec = Number.isFinite(syncedAtSec) && syncedAtSec > 0 ? syncedAtSec : Date.now() / 1000;
      questRepeatBadges.set(node, { quest, syncedAtSec: originSec });
      return updateQuestRepeatBadge(node, quest, originSec);
    }

    function renderQuestSummaryRepeat(view, data, nowSec = Date.now() / 1000) {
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

    function renderQuestRepeatClock(view) {
      if (!view || !usable(view)) return;
      const nowSec = Date.now() / 1000;
      renderQuestSummaryRepeat(view, snapshot(view), nowSec);
      for (const node of view.root.querySelectorAll('[data-repeat-badge]')) {
        const meta = questRepeatBadges.get(node);
        if (meta) updateQuestRepeatBadge(node, meta.quest, meta.syncedAtSec, nowSec);
      }
    }

    function renderQuestSummary(view, data) {
      renderQuestPresetBar(view);
      const isOnline = active?.in_game === 'online' || active?.in_game === true;
      const syncing = Boolean(data.sync_progress?.active || (!data.synced && isOnline));
      const syncLabel = t('quest.syncing_lib');
      const showingProgress = renderProgress(view, syncLabel, data.sync_progress, syncing);
      if (showingProgress) {
        badge(view.parts['sync-status'], syncProgressSummary(syncLabel, data.sync_progress).badgeText, 'gold');
      } else {
        badge(view.parts['sync-status'], data.synced ? t('quest.sync_done', { count: shown(data.total_quests) }) : t('quest.sync_pending'),
          data.synced ? 'emerald' : 'muted');
      }
      badge(view.parts.space, t('inv.space', { count: shown(data.free_slots) }));
      badge(view.parts.claimable, t('quest.claimable_badge', { count: shown(data.claimable_count) }), data.claimable_count > 0 ? 'emerald' : '');
      renderQuestSummaryRepeat(view, data);
    }

    function renderQuests(view, data, full) {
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
        control.append(mcText('span', name),
          badge(el('span'), t('quest.chapter_claimable', { count: shown(claimable) }), claimable > 0 ? 'emerald' : 'muted'),
          badge(el('span'), t('quest.chapter_total', { count: shown(total) }), 'muted'));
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

    function questCard(quest) {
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

    function questRewards(quest, inspect = false) {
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
            // The request identifies the reward by its index; reward_id in the list names its type.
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

    function questClaimButtons(quest) {
      const row = el('div', 'mc-quest-actions');
      const claim = button(t('quest.claim'), 'claim', 'mc-btn mc-btn-primary', true);
      const drop = button(t('quest.claim_drop'), 'claim-drop', 'mc-btn mc-btn-gold', true);
      actionData.set(claim, quest);
      actionData.set(drop, quest);
      row.append(claim, drop);
      return row;
    }

    function questDropMessage(result) {
      return t('quest.toast_drop_msg', { items: result.dropped_items ?? 0, slots: result.dropped_slots ?? 0 });
    }

    function questClaimMessage(result, quest, dropAfterClaim) {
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

    function claim(view, quest, dropAfterClaim = false) {
      const target = quest ? { quest_id: quest.id } : { chapter_id: view.chapter || null };
      const boundPresetId = questBinding.id;
      void write(view, quest ? '/claim' : '/claim-all', {
        ...target, force: false, use_preset: true,
        force_choice: boundPresetId ? false : view.parts['auto-choice'].checked,
        ...(!quest && { preset_only: Boolean(boundPresetId && view.parts['preset-only']?.checked) }),
        drop_after_claim: dropAfterClaim,
      }, (result) => questClaimMessage(result, quest, dropAfterClaim),
      { claim: true, inventory: true, estimated: quest?.estimated_slots });
    }

    function chooseQuestReward(view, body) {
      const record_to_preset = Boolean(questBinding.id && view.parts['record-preset'].checked);
      void write(view, '/choice', { ...body, record_to_preset },
        (result) => t(result.recorded_to_preset ? 'qpreset.toast_recorded' : 'quest.toast_choice_saved'), {
          after: (result) => {
            if (result.recorded_to_preset) void loadPresetList();
            refreshPresetPreview();
          },
        });
    }

    function newQuestBinding(id = null) {
      return { id, name: null, policy: null, record: false, only: false, pending: false };
    }

    const questViews = () => [views.quests, views['quests-2d']].filter(Boolean);
    const questWritePending = () => questViews().some((view) => view.pending);
    const presetUrl = (id) => `${PRESET_API}/${encodeURIComponent(id)}`;
    const presetInstanceUrl = (id, suffix = '') => `/api/instances/${encodeURIComponent(id)}/quests${suffix ? `/${suffix}` : ''}`;
    const policyLabel = (policy) => t(`qpreset.policy_${policy || 'skip'}`);
    const presetNoticeText = (notice) => notice ? t(...notice) : '';
    const presetError = (error) => ['qpreset.error_detail', {
      reason: error?.data?.message || error?.message || t('gtnh.action_failed'),
    }];

    function option(value, text) {
      const node = el('option', '', text);
      node.value = value;
      return node;
    }

    function renderQuestPresetBar(view) {
      const { parts } = view;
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

    function renderPresetBars() {
      for (const view of questViews()) {
        renderQuestPresetBar(view);
        updateButtons(view);
      }
      renderPresetControls();
    }

    function setPresetBinding(id, name = null, policy = null) {
      const changed = questBinding.id !== id;
      if (changed) Object.assign(questBinding, { record: false, only: false });
      Object.assign(questBinding, { id, name, policy });
      renderPresetBars();
      if (changed) renderPresetList();
      return changed;
    }

    function syncPresetSnapshot(view, data) {
      if (Object.hasOwn(data, 'bound_preset_id')
          && setPresetBinding(data.bound_preset_id, data.bound_preset_name, data.bound_preset_policy)) {
        for (const other of questViews()) if (other !== view) other.dirty = true;
      }
      if (data.synced && !editor.action && editor.catalog?.synced === false && !editor.catalogRequest) refreshPresetPreview();
    }

    function refreshQuestSnapshots() {
      for (const view of questViews()) {
        view.dirty = true;
        if (view.key === tab) void load(view);
      }
    }

    async function loadPresetList() {
      if (activeId === null) return;
      presetListRequest?.abort();
      const request = new AbortController();
      presetListRequest = request;
      presetListNotice = !presetList.length ? ['gtnh.loading'] : null;
      renderPresetList();
      try {
        const data = await app.apiFetch(PRESET_API, { signal: request.signal });
        if (request.signal.aborted) return;
        presetList = array(data.presets);
        presetListNotice = null;
        const bound = presetList.find((preset) => preset.id === questBinding.id);
        if (bound) Object.assign(questBinding, { name: bound.name, policy: bound.unmatched_policy });
        if (!editor.root.hidden && !editor.action && (editor.selected === null
            || (editor.selected && !presetList.some((preset) => preset.id === editor.selected)))) {
          selectEditorPreset(preferredPresetId());
        }
        renderPresetBars();
      } catch (error) {
        if (!request.signal.aborted && !cancelled(error) && error?.status !== 401) {
          presetListNotice = presetError(error);
        }
      } finally {
        if (presetListRequest === request) {
          presetListRequest = null;
          renderPresetList();
        }
      }
    }

    async function bindQuestPreset(presetId) {
      if (activeId === null || questBinding.pending || questWritePending() || presetId === questBinding.id) return;
      const binding = questBinding;
      const instanceId = activeId;
      binding.pending = true;
      renderPresetBars();
      try {
        const result = await app.apiMutateWithPin(presetInstanceUrl(instanceId, 'choice-preset'), { preset_id: presetId }, instanceId);
        if (binding !== questBinding) return;
        setPresetBinding(result.preset_id, result.preset_name, result.unmatched_policy);
        app.showToast('success', result.preset_id ? t('qpreset.toast_bound', { name: result.preset_name }) : t('qpreset.toast_unbound'));
        refreshQuestSnapshots();
      } catch (error) {
        if (binding === questBinding) throw error;
      } finally {
        if (binding === questBinding) {
          binding.pending = false;
          renderPresetBars();
        }
      }
    }

    function setupQuestPresetBar(view) {
      const { parts } = view;
      parts['preset-select'].addEventListener('change', (event) => {
        void bindQuestPreset(event.target.value || null).catch((error) => {
          if (!cancelled(error) && error?.status !== 401) app.showToast('error', presetNoticeText(presetError(error)));
        });
      });
      for (const [part, field] of [['record-preset', 'record'], ['preset-only', 'only']]) {
        parts[part].addEventListener('change', (event) => {
          questBinding[field] = Boolean(questBinding.id && event.target.checked);
          renderPresetBars();
        });
      }
    }

    function markPresetChoice(control, reward, selection) {
      const status = reward.preset_status;
      if (reward.preset_selection !== selection || !['exact', 'relocated', 'rule', 'first'].includes(status)) return;
      const tag = status === 'relocated' ? 'relocated' : status === 'rule' ? 'rule' : 'preset';
      control.classList.add('is-preset');
      control.append(el('span', 'mc-preset-tag', t(`qpreset.tag_${tag}`)));
      control.title = t(`qpreset.tip_${status}`, { rule: reward.preset_rule ?? '' });
    }

    function markPresetConflict(choices, reward, heading = choices) {
      if (reward.preset_status !== 'conflict') return false;
      choices.classList.add('has-preset-conflict');
      heading.append(badge(el('span'), t('qpreset.conflict'), 'redstone'));
      return true;
    }

    function setupPresetEditor() {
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
        bindQuestPreset(questBinding.id === editor.selected ? null : editor.selected), 'toast'));
      controls.remove.addEventListener('click', deletePreset);
      controls.capture.addEventListener('click', capturePreset);
      controls.export.addEventListener('click', exportPreset);
      controls.select.addEventListener('change', () => selectEditorPreset(controls.select.value));
      for (const [mode, control] of [['map', controls.mapTab], ['list', controls.listTab]]) {
        control.addEventListener('click', () => setPresetView(mode));
        control.addEventListener('keydown', (event) => {
          const next = { ArrowLeft: mode === 'map' ? 'list' : 'map', ArrowRight: mode === 'map' ? 'list' : 'map',
            Home: 'map', End: 'list' }[event.key];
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
      return controls;
    }

    function preferredPresetId() {
      return (presetList.find((preset) => preset.id === questBinding.id) ?? presetList[0])?.id ?? null;
    }

    function openPresetEditor(opener) {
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

    function closePresetEditor(restoreFocus = true) {
      if (editor.root.hidden) return false;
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

    function handleEscape() {
      if (editor.root.hidden) return false;
      if (closePresetPopover(true)) return true;
      if (editor.drawer) {
        setPresetDrawer(null);
        return true;
      }
      return closePresetEditor();
    }

    function trapPresetFocus(event) {
      if (event.key !== 'Tab') return;
      const controls = [...editor.root.querySelectorAll('button:enabled, input:enabled, select:enabled, textarea:enabled, [tabindex="0"]')]
        .filter((control) => control.tabIndex >= 0 && !control.closest('[inert]') && control.getClientRects().length);
      const index = controls.indexOf(document.activeElement);
      if (index !== -1 && index !== (event.shiftKey ? 0 : controls.length - 1)) return;
      event.preventDefault();
      controls[event.shiftKey ? controls.length - 1 : 0]?.focus();
    }

    function setPresetDrawer(drawer, focus = true) {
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

    function resetPresetImport() {
      editor.importPanel.reset();
      editor.importStatus = null;
    }

    function renderPresetList() {
      if (editor.root.hidden) return;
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
        replace(editor.select, empty, ...rows.map(([id, text]) => option(id, text)));
        editor.select.title = presetListNotice ? placeholder : '';
      }
      editor.select.value = editor.selected || '';
      editor.select.disabled = Boolean(editor.action) || !rows.length;
    }

    function renderPresetControls() {
      if (editor.root.hidden) return;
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
      for (const [node, notice] of [[editor.formError, editor.formStatus], [editor.importError, editor.importStatus],
        [editor.catalogNotice, editor.catalogStatus]]) {
        const text = presetNoticeText(notice);
        if (node.textContent !== text) node.textContent = text;
      }
    }

    function fillPresetForm(preset) {
      editor.name.value = preset?.name ?? '';
      editor.policy.value = preset?.unmatched_policy ?? 'skip';
      editor.rules.value = array(preset?.rules).join('\n');
    }

    function selectEditorPreset(id, preset = null, reset = false) {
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

    async function loadPresetDetail(id) {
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

    function resetPresetFilters() {
      replace(editor.chapter, option('', t('quest.all_chapters')));
      editor.search.value = '';
      editor.unbound.checked = false;
      editor.catalogList.scrollTop = 0;
    }

    function cancelPresetCatalog() {
      clearTimeout(editor.searchTimer);
      editor.catalogRequest?.abort();
      editor.catalogRequest = null;
    }

    function presetUnavailable() {
      return !editor.selected ? 'qpreset.catalog_select'
        : active?.mode !== 'gtnh_interactive' ? 'qpreset.catalog_afk' : null;
    }

    function refreshPresetPreview({ reset = false, afterGraph } = {}) {
      if (editor.root.hidden) return;
      if (reset) {
        editor.catalog = null;
        replace(editor.catalogList);
        resetPresetMap();
      }
      return Promise.all([refreshPresetCatalog(), refreshPresetMap(afterGraph)]);
    }

    function refreshPresetCatalog(delay = 0) {
      cancelPresetCatalog();
      if (editor.root.hidden) return;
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
        // Catalog totals cover all chapters even if the chapter filter matches no quests.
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

    async function loadPresetCatalog(url, request) {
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

    function renderPresetCatalog() {
      if (editor.root.hidden) return;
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

    function presetQuestStatus(quest) {
      return quest.claimed ? ['quest.status_claimed', 'muted']
        : quest.can_claim ? ['quest.status_claimable', 'emerald'] : ['quest.status_incomplete', 'muted'];
    }

    function presetCatalogCard(quest) {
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

    function presetRewardGroups(quest) {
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

    function setPresetView(mode, chapter, intent) {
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

    function resetPresetMap() {
      const { map } = editor;
      map.request?.abort();
      closePresetPopover();
      stopCanvasPan(map);
      stopCanvasCenter(map);
      Object.assign(map, { data: null, chapter: '', loadedChapter: null, request: null, status: null, intent: null, lastJump: null });
    }

    async function refreshPresetMap(afterGraph) {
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

    function presetMapChapters() {
      const progress = new Map(array(editor.catalog?.chapters).map((chapter) => [String(chapter.id), chapter]));
      return array(editor.map.data?.chapters).map((chapter) => {
        const id = String(chapter.id);
        const counts = progress.get(id);
        return {
          ...chapter, id, name: chapter.name ?? counts?.name,
          choice_quest_count: counts?.choice_quest_count ?? 0,
          bound_count: counts?.bound_count ?? 0,
          conflict_count: counts?.conflict_count ?? 0,
        };
      });
    }

    function chapterNeedsChoice(chapter) {
      return chapter.conflict_count > 0 || chapter.bound_count < chapter.choice_quest_count;
    }

    function preferredMapChapter(chapters) {
      return (chapters.find(chapterNeedsChoice) ?? chapters.find((chapter) => chapter.choice_quest_count > 0)
        ?? chapters.find((chapter) => questEntries(chapter).length))?.id;
    }

    function selectDefaultPresetChapter() {
      const { map } = editor;
      if (map.chapter || !map.data?.synced || map.request || editor.catalogRequest) return;
      const id = preferredMapChapter(presetMapChapters());
      if (id != null) changePresetChapter(id);
    }

    function renderPresetMap(afterGraph) {
      if (editor.root.hidden) return;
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

    function renderPresetMapChapters(chapters) {
      const { map, hideEmpty } = editor;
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
        const active = chapter.id === map.chapter;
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
        control.classList.toggle('is-active', active);
        control.setAttribute('aria-pressed', String(active));
        actionData.set(control, chapter.id);
        return control;
      });
      if (chapters.length && !controls.length) controls.push(el('p', 'mc-qpreset-notice', t('qpreset.no_choice_chapters')));
      replace(rail, ...controls);
      if (focused != null) controls.find((control) => actionData.get(control) === focused)?.focus({ preventScroll: true });
      if (previous !== map.chapter) revealPresetChapter();
    }

    function revealPresetChapter() {
      if (editor.mode === 'map') {
        editor.map.parts.chapters.querySelector('.is-active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      }
    }

    function changePresetChapter(chapter, intent = null) {
      const { map } = editor;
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

    function finishPresetMapJump() {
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

    function nextChoiceInChapter(map) {
      const ids = [...map.canvas.nodes.keys()];
      const offset = ids.indexOf(editor.openPopover?.id ?? map.lastJump) + 1;
      return [...ids.slice(offset), ...ids.slice(0, offset)].find((id) => {
        const choice = map.canvas.nodes.get(id).choice;
        return choice && choice.state !== 'bound';
      });
    }

    function nextUnboundPresetNode() {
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

    function openPresetPopover(id, center = false) {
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

    function presetNodeInStage(map, record) {
      const frame = map.parts.stage.getBoundingClientRect();
      const node = record.button.getBoundingClientRect();
      return node.left >= frame.left && node.right <= frame.right && node.top >= frame.top && node.bottom <= frame.bottom;
    }

    function closePresetPopover(restoreFocus = false) {
      if (!editor.openPopover) return false;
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

    function renderPresetPopover() {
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

    function presetPopoverPosition(anchor, frame, width, height) {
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

    function positionPresetPopover() {
      const { map, popover, openPopover } = editor;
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

    async function runPresetAction(action, area = 'form') {
      if (editor.action || editor.root.hidden) return;
      const session = presetSession;
      const opening = editor.opening;
      const current = () => session === presetSession;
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

    function rememberPreset(preset) {
      const summary = { ...preset, entry_count: Object.keys(preset.entries ?? {}).length };
      delete summary.entries;
      presetList = presetList.some((item) => item.id === preset.id)
        ? presetList.map((item) => item.id === preset.id ? summary : item) : [...presetList, summary];
      if (questBinding.id === preset.id) Object.assign(questBinding, {
        name: preset.name, policy: preset.unmatched_policy,
      });
      if (presetListRequest) void loadPresetList();
      renderPresetBars();
      renderPresetList();
      refreshQuestSnapshots();
    }

    function savePreset() {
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

    function duplicatePreset() {
      const id = editor.selected;
      void runPresetAction(async (current, isOpen) => {
        const { preset: source } = await app.apiFetch(presetUrl(id));
        if (!isOpen()) return;
        const suffix = t('qpreset.copy_suffix');
        const name = source.name.slice(0, 64 - suffix.length).replace(/[\uD800-\uDBFF]$/, '').trimEnd() + suffix;
        const { unmatched_policy, rules, entries } = source;
        const { preset } = await app.apiFetch(PRESET_API, {
          method: 'POST', body: { name, unmatched_policy, rules, entries },
        });
        if (!current()) return;
        rememberPreset(preset);
        if (isOpen()) selectEditorPreset(preset.id, preset);
        app.showToast('success', t('qpreset.toast_duplicated'));
      }, 'toast');
    }

    function deletePreset() {
      const { id, name } = editor.detail;
      void runPresetAction(async (current, isOpen) => {
        const confirmed = await app.confirmDialog({
          title: t('qpreset.delete_title'), message: t('qpreset.delete_confirm', { name }),
          confirmText: t('common.delete'), danger: true,
        });
        if (!confirmed || !isOpen()) return;
        await app.apiFetch(presetUrl(id), { method: 'DELETE' });
        if (!current()) return;
        presetList = presetList.filter((preset) => preset.id !== id);
        if (presetListRequest) void loadPresetList();
        if (questBinding.id === id) setPresetBinding(null);
        else renderPresetBars();
        if (!editor.root.hidden && editor.selected === id) selectEditorPreset(preferredPresetId());
        refreshQuestSnapshots();
        app.showToast('success', t('qpreset.toast_deleted'));
      });
    }

    function capturePreset() {
      const instanceId = activeId;
      const presetId = editor.selected;
      void runPresetAction(async (current) => {
        const result = await app.apiMutateWithPin(presetInstanceUrl(instanceId, 'choice-preset/capture'),
          { preset_id: presetId, overwrite: true }, instanceId);
        if (!current()) return;
        await updatePresetEntries(result.preset);
        app.showToast('success', t('qpreset.toast_captured', result));
      }, 'toast');
    }

    function exportPreset() {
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

    function importPreset() {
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
          method: 'POST', body: { data, target_preset_id: target, merge },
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

    function editPresetEntry({ quest_id, reward_id, selection, remove, conflict }, fromPopover) {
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

    function updatePresetEntries(preset, afterGraph) {
      rememberPreset(preset);
      if (!editor.root.hidden && editor.selected === preset.id) {
        editor.detail = preset;
        return refreshPresetPreview({ afterGraph });
      }
    }

    function questEntries(chapter) {
      return array(chapter?.entries);
    }

    function questState(quest) {
      if (quest.can_claim && !quest.claimed) return ['is-claimable', t('quest.status_claimable'), 'emerald'];
      // The API marks rewardless quests as claimed even before they are completed.
      if (quest.completed) return quest.claimed ? ['is-claimed', t('quest.status_claimed'), 'emerald'] : ['is-done', t('quest.status_completed'), 'gold'];
      return quest.unlocked ? ['is-unlocked', t('quest.status_unlocked'), 'gold'] : ['is-locked', t('quest.status_locked'), 'muted'];
    }

    function questVisual(quest) {
      const rewardIcon = array(quest.rewards).flatMap((reward) => array(reward.items ?? reward.choices)).find(occupied);
      return itemVisual(occupied(quest.icon) ? quest.icon : rewardIcon, '◆');
    }

    function drawCamera(view) {
      const { scale, tx, ty } = view.canvas;
      view.parts.viewport.style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`;
      view.parts.zoom.textContent = `${Math.round(scale * 100)}%`;
      view.canvas.onDraw?.();
    }

    function fitCanvas(view) {
      const { canvas, parts } = view;
      const { clientWidth: width, clientHeight: height } = parts.stage;
      if (!width || !height || !canvas.bounds) return;
      stopCanvasCenter(view);
      const { left, top, right, bottom } = canvas.bounds;
      const padding = Math.min(28, width / 8, height / 8);
      // The overview can fit below the manual zoom floor on very large chapters.
      canvas.scale = Math.min(1.25, (width - 2 * padding) / (right - left), (height - 2 * padding) / (bottom - top));
      canvas.tx = (width - (left + right) * canvas.scale) / 2;
      canvas.ty = (height - (top + bottom) * canvas.scale) / 2;
      canvas.autoFit = true;
      hideTooltip();
      drawCamera(view);
    }

    function zoomCanvas(view, targetScale, x = view.parts.stage.clientWidth / 2, y = view.parts.stage.clientHeight / 2) {
      const { canvas } = view;
      stopCanvasCenter(view);
      if (!canvas.bounds || (canvas.scale < MIN_ZOOM && targetScale <= canvas.scale)) return;
      const scale = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, targetScale));
      if (scale === canvas.scale) return;
      const ratio = scale / canvas.scale;
      canvas.tx = x - (x - canvas.tx) * ratio;
      canvas.ty = y - (y - canvas.ty) * ratio;
      canvas.scale = scale;
      canvas.autoFit = false;
      hideTooltip();
      drawCamera(view);
    }

    function centerCanvasNode(view, record, smooth = false) {
      stopCanvasCenter(view);
      const { canvas, parts } = view;
      const x = parts.stage.clientWidth / 2 - record.cx * canvas.scale;
      const y = parts.stage.clientHeight / 2 - record.cy * canvas.scale;
      canvas.autoFit = false;
      if (!smooth || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        Object.assign(canvas, { tx: x, ty: y });
        drawCamera(view);
        return;
      }
      const { tx, ty } = canvas;
      const start = performance.now();
      const step = (now) => {
        const progress = Math.min(1, Math.max(0, (now - start) / 220));
        const ease = 1 - (1 - progress) ** 3;
        Object.assign(canvas, { tx: tx + (x - tx) * ease, ty: ty + (y - ty) * ease });
        drawCamera(view);
        canvas.centerFrame = progress < 1 ? requestAnimationFrame(step) : null;
      };
      canvas.centerFrame = requestAnimationFrame(step);
    }

    function stopCanvasCenter(view) {
      if (view.canvas.centerFrame == null) return;
      cancelAnimationFrame(view.canvas.centerFrame);
      view.canvas.centerFrame = null;
    }

    function setupQuestCanvas(view, { isActive = () => tab === view.key && usable(view), onNavigate, onDraw, onResize } = {}) {
      const stage = view.parts.stage;
      const canvas = view.canvas = { nodes: new Map(), scale: 1, tx: 0, ty: 0, autoFit: true, drag: null, onDraw };
      stage.addEventListener('pointerdown', (event) => {
        if (!canvas.bounds || canvas.drag || event.button !== 0 || event.target.closest('.mc-q2d-node:not(.is-landmark)')) return;
        onNavigate?.(event);
        stopCanvasCenter(view);
        canvas.drag = { id: event.pointerId, x: event.clientX, y: event.clientY };
        stage.setPointerCapture(event.pointerId);
        stage.classList.add('is-panning');
        hideTooltip();
      });
      stage.addEventListener('pointermove', (event) => {
        const drag = canvas.drag;
        if (drag?.id !== event.pointerId) return;
        canvas.tx += event.clientX - drag.x;
        canvas.ty += event.clientY - drag.y;
        canvas.autoFit = false;
        drag.x = event.clientX;
        drag.y = event.clientY;
        drawCamera(view);
      });
      stage.addEventListener('lostpointercapture', () => stopCanvasPan(view));
      stage.addEventListener('wheel', (event) => {
        if (!canvas.bounds) return;
        event.preventDefault();
        onNavigate?.(event);
        const rect = stage.getBoundingClientRect();
        const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? stage.clientHeight : 1);
        zoomCanvas(view, canvas.scale * Math.exp(-delta * 0.0015),
          event.clientX - rect.left - stage.clientLeft, event.clientY - rect.top - stage.clientTop);
      }, { passive: false });
      stage.addEventListener('keydown', (event) => {
        if (event.target !== stage || !canvas.bounds) return;
        const [x, y] = { ArrowLeft: [40, 0], ArrowRight: [-40, 0], ArrowUp: [0, 40], ArrowDown: [0, -40] }[event.key] ?? [];
        if (x === undefined) return;
        event.preventDefault();
        onNavigate?.(event);
        stopCanvasCenter(view);
        canvas.tx += x;
        canvas.ty += y;
        canvas.autoFit = false;
        drawCamera(view);
      });
      new ResizeObserver(() => {
        if (!isActive()) return;
        if (canvas.autoFit) fitCanvas(view);
        else onDraw?.();
        onResize?.();
      }).observe(stage);
    }

    function stopCanvasPan(view) {
      const { stage } = view.parts;
      const drag = view.canvas.drag;
      view.canvas.drag = null;
      if (drag && stage.hasPointerCapture(drag.id)) stage.releasePointerCapture(drag.id);
      stage.classList.remove('is-panning');
    }

    function svg(tag, attrs) {
      const node = document.createElementNS(SVG_NS, tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      return node;
    }

    function questEdge(prereq, node) {
      const { cx: x1, cy: y1, quest } = prereq;
      const { cx: x2, cy: y2, w, h } = node;
      const edge = svg('g', { class: quest.completed ? 'is-done' : quest.unlocked ? 'is-unlocked' : 'is-locked' });
      edge.append(svg('line', { x1, y1, x2, y2 }));
      // Place the arrow before the destination frame, which covers the line's endpoint.
      const dx = x2 - x1;
      const dy = y2 - y1;
      const distance = Math.hypot(dx, dy);
      if (distance) {
        const ux = dx / distance;
        const uy = dy / distance;
        const inset = Math.min(w / (2 * Math.abs(ux)), h / (2 * Math.abs(uy))) + 5;
        if (distance > inset + 6) {
          const x = x2 - ux * inset;
          const y = y2 - uy * inset;
          const a = `${x - 5 * ux + 3 * uy},${y - 5 * uy - 3 * ux}`;
          const b = `${x - 5 * ux - 3 * uy},${y - 5 * uy + 3 * ux}`;
          edge.append(svg('polyline', { points: `${a} ${x},${y} ${b}` }));
        }
      }
      return edge;
    }

    function explicitPresetChoice(reward) {
      return reward.preset_status === 'exact' || reward.preset_status === 'relocated';
    }

    function presetNodeChoice(quest) {
      const rewards = array(quest.rewards).filter((reward) => reward.reward_id === 'bq_standard:choice');
      if (!rewards.length) return null;
      const picked = rewards.filter(explicitPresetChoice);
      const fallback = rewards.filter((reward) => reward.preset_status === 'rule' || reward.preset_status === 'first');
      const chosenItems = (group) => group.map((reward) => array(reward.choices)[reward.preset_selection]).filter(occupied);
      const state = rewards.some((reward) => reward.preset_status === 'conflict') ? 'conflict'
        : picked.length === rewards.length ? 'bound' : picked.length ? 'partial' : fallback.length ? 'rule' : 'unbound';
      return { rewards, state, bound: picked.length, picked: chosenItems(picked), fallback: chosenItems(fallback) };
    }

    function decoratePresetNode(node, choice) {
      if (!choice) {
        node.classList.add('is-landmark');
        node.setAttribute('aria-disabled', 'true');
        node.tabIndex = -1;
        return [];
      }
      const { state, picked, fallback, bound, rewards } = choice;
      const total = rewards.length;
      node.classList.add('is-choice', `is-choice-${state}`);
      node.setAttribute('aria-haspopup', 'dialog');
      node.setAttribute('aria-controls', 'qpreset-popover');
      node.setAttribute('aria-pressed', 'false');
      const marker = { conflict: '!', partial: `${bound}/${total}`, unbound: '•' }[state];
      if (marker) {
        const badge = el('span', `mc-qpreset-node-badge is-${state}`, marker);
        badge.setAttribute('aria-hidden', 'true');
        node.append(badge);
      }
      const item = state === 'rule' ? fallback[0] : (state === 'bound' || state === 'partial') && picked[0];
      if (item) {
        const mini = el('span', 'mc-qpreset-chosen-mini');
        mini.setAttribute('aria-hidden', 'true');
        mini.append(icon(item));
        node.append(mini);
      }
      const lines = [];
      if (state === 'conflict') lines.push(t('qpreset.conflict'));
      if (state === 'partial') lines.push(t('qpreset.node_partial', { bound, total }));
      if (state === 'unbound') lines.push(t('qpreset.node_unbound'));
      const labels = (choices) => choices.map(plainName).join(t('qpreset.item_separator'));
      if (bound) lines.push(picked.length ? t('qpreset.node_picked', { items: labels(picked) }) : t('qpreset.state_bound'));
      if (fallback.length) lines.push(t('qpreset.node_rule', { items: labels(fallback) }));
      else if (state === 'rule') lines.push(t('qpreset.state_rule'));
      return lines;
    }

    function questNode(id, record, presetMap) {
      const { quest, cx, cy, w, h, choice } = record;
      const [state, status] = questState(quest);
      const node = button('', 'select-quest', 'mc-q2d-node');
      if (!presetMap) node.classList.add(state);
      node.classList.toggle('is-main', quest.is_main === true);
      const width = Math.max(24, w);
      const height = Math.max(24, h);
      Object.assign(node.style, {
        left: `${cx - width / 2}px`, top: `${cy - height / 2}px`, width: `${width}px`, height: `${height}px`,
      });
      node.append(questVisual(quest));
      const choiceStatus = presetMap ? decoratePresetNode(node, choice) : [];
      node.setAttribute('aria-label', [plainName(quest), status, ...choiceStatus].join(' · '));
      const description = String(quest.desc ?? '').trim().replace(/\s+/g, ' ');
      items.set(node, {
        name: quest.name,
        tooltip: [`${status}${quest.is_main ? ` · ${t('quest.main_quest')}` : ''}`, ...choiceStatus,
          ...(description ? [`${description.slice(0, 110)}${description.length > 110 ? '…' : ''}`] : [])],
      });
      if (!presetMap && (state === 'is-claimable' || state === 'is-claimed')) {
        const mark = el('span', 'mc-q2d-node-mark', state === 'is-claimed' ? '✓' : '');
        mark.setAttribute('aria-hidden', 'true');
        node.append(mark);
      }
      actionData.set(node, id);
      return node;
    }

    function renderQuestGraph(view, chapter) {
      const { canvas, parts } = view;
      if (canvas.payload === view.data && canvas.chapter === view.chapter) return;
      const sameChapter = canvas.chapter === view.chapter && Boolean(canvas.bounds);
      const focused = document.activeElement;
      const focusedId = parts.nodes.contains(focused) ? actionData.get(focused) : null;
      canvas.payload = view.data;
      canvas.chapter = view.chapter;
      canvas.nodes.clear();
      canvas.bounds = null;
      const quests = new Map(array(view.data?.quests).map((quest) => [String(quest.id), quest]));
      const buttons = document.createDocumentFragment();
      const edges = document.createDocumentFragment();
      for (const entry of questEntries(chapter)) {
        const id = String(entry.quest_id);
        const quest = quests.get(id);
        if (!quest || canvas.nodes.has(id) || !Number.isFinite(entry.x) || !Number.isFinite(entry.y)) continue;
        const w = Math.max(1, entry.size_x || 24);
        const h = Math.max(1, entry.size_y || 24);
        const cx = entry.x + w / 2;
        const cy = entry.y + h / 2;
        const record = { quest, cx, cy, w, h, choice: view.presetMap ? presetNodeChoice(quest) : null };
        record.button = questNode(id, record, view.presetMap);
        const left = cx - Math.max(24, w) / 2;
        const top = cy - Math.max(24, h) / 2;
        const right = 2 * cx - left;
        const bottom = 2 * cy - top;
        const bounds = canvas.bounds;
        canvas.bounds = bounds ? {
          left: Math.min(left, bounds.left), top: Math.min(top, bounds.top),
          right: Math.max(right, bounds.right), bottom: Math.max(bottom, bounds.bottom),
        } : { left, top, right, bottom };
        canvas.nodes.set(id, record);
        buttons.append(record.button);
      }
      for (const record of canvas.nodes.values()) {
        for (const id of array(record.quest.prerequisites)) {
          const prereq = canvas.nodes.get(String(id));
          if (prereq) {
            const edge = questEdge(prereq, record);
            if (view.presetMap && (!prereq.choice || !record.choice)) edge.classList.add('is-landmark-edge');
            edges.append(edge);
          }
        }
      }
      replace(parts.edges, edges);
      replace(parts.nodes, buttons);
      if (!sameChapter) {
        stopCanvasCenter(view);
        Object.assign(canvas, { scale: 1, tx: 0, ty: 0, autoFit: true });
        drawCamera(view);
        fitCanvas(view);
      }
      if (sameChapter && focusedId) canvas.nodes.get(focusedId)?.button.focus({ preventScroll: true });
    }

    function renderQuestChapters2D(view, chapters) {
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
        counts.append(badge(el('span'), t('quest.chapter_claimable', { count: shown(chapter.claimable_count) }), chapter.claimable_count > 0 ? 'emerald' : 'muted'),
          badge(el('span'), t('quest.chapter_total', { count: shown(chapter.quest_count) }), 'muted'));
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

    function renderQuestInspector(view, quest) {
      const part = view.parts.inspector;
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
      const details = [title, el('div', 'mc-q2d-progress',
        t('quest.2d_tasks_progress', { done: quest.completed_task_count ?? 0, total: quest.task_count ?? quest.tasks_count ?? 0 }))];
      if (quest.desc) details.push(mcText('p', quest.desc, 'mc-q2d-description'));

      if (array(quest.prerequisites).length) {
        const group = el('div', 'mc-q2d-details');
        const prereqs = el('div', 'mc-q2d-prereqs');
        group.append(el('strong', '', t('quest.2d_prereqs')), prereqs);
        const chapters = array(view.data?.chapters);
        for (const id of quest.prerequisites.map(String)) {
          const local = view.canvas.nodes.get(id)?.quest;
          const chapter = local ? null : chapters.find((candidate) => String(candidate.id) !== view.chapter &&
            questEntries(candidate).some((entry) => String(entry.quest_id) === id));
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

    function selectQuest2D(view, id, focus = false) {
      const { canvas } = view;
      const record = canvas.nodes.get(id);
      if (!record) return;
      view.selected = id;
      for (const [key, { button }] of canvas.nodes) {
        const selected = key === id;
        button.classList.toggle('is-selected', selected);
        button.setAttribute('aria-pressed', String(selected));
      }
      renderQuestInspector(view, record.quest);
      updateButtons(view);
      if (focus) {
        centerCanvasNode(view, record);
        record.button.focus({ preventScroll: true });
      }
    }

    function renderQuests2D(view, data) {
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
      for (const control of view.root.querySelectorAll('.mc-q2d-zoom button')) control.disabled = !canvas.bounds;
    }

    function changeQuestChapter2D(view, chapter, jump = null) {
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

    function renderVendingSubTab(view) {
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

    function renderCoordsDrawer(view) {
      const open = Boolean(view.coordsOpen);
      visible(view.parts['coords-drawer'], open);
      const toggle = view.parts['coords-toggle'];
      toggle.setAttribute('aria-expanded', String(open));
      toggle.classList.toggle('is-active', open);
    }

    function setupVending(view) {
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
        if (tab === view.key && usable(view)) renderCategories(view, snapshot(view));
      }));
      view.parts.list.addEventListener('focusout', () => queueMicrotask(() => {
        if (tab === view.key && usable(view) && view.tradesDeferred &&
            !view.parts.list.contains(document.activeElement)) render(view);
      }));
    }

    function renderCoordinates(view, data) {
      const coords = Object.hasOwn(data, 'coords') ? data.coords : active?.vending_coords;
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

    function saveCoordinates(view) {
      const draft = Object.fromEntries(COORDS.map((key) => [key, view.coords[key].value]));
      const coords = Object.fromEntries(COORDS.map((key) => [key, Number(draft[key])]));
      if (COORDS.some((key) => !draft[key].trim() || !Number.isSafeInteger(coords[key]))) {
        app.showToast('warning', t('vm.coords_err_int'));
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

    function walletMode(view, data = snapshot(view)) {
      return data.has_team && (view.wallet ?? data.wallet_mode) === 'team' ? 'team' : 'personal';
    }

    function setupAutoBuy(view) {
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
      // The timer only repaints local countdowns. Configuration and results come from snapshots and WS.
      setInterval(() => {
        if (tab === view.key && usable(view)) renderVendingClock(view);
      }, 1000);
    }

    async function loadMissingTargets(view, data, get, current) {
      const trades = new Map(array(data.trades).map((trade) => [tradeKey(trade), trade]));
      const previous = view.auto.trades;
      view.auto.trades = trades;
      const filtered = view.category || view.parts.search.value.trim() || view.parts.only.checked;
      if (!filtered || !data.db_synced) return;
      const missing = new Set(array(snapshot(view).auto_buy?.config?.targets).map(tradeKey).filter((key) => !trades.has(key)));
      if (!missing.size) return;
      for (const key of missing) if (previous.has(key)) trades.set(key, previous.get(key));
      try {
        // The summary carries auto-buy configuration but only the trade snapshot carries live quotas.
        const unfiltered = await get(endpoint(view));
        if (!current()) return;
        for (const key of missing) trades.delete(key);
        for (const trade of array(unfiltered.trades)) {
          const key = tradeKey(trade);
          if (missing.has(key)) trades.set(key, trade);
        }
        if (tab === view.key) {
          renderAutoTargets(view, array(snapshot(view).auto_buy?.config?.targets));
          renderVendingClock(view);
          updateButtons(view);
        }
      } catch {
        // The filtered view remains usable if the supplemental trade snapshot is unavailable.
      }
    }

    function autoBuyTargetRow(view, key) {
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

    function renderAutoTargets(view, targets) {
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

    function renderAutoBuyHistory(view, history) {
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

    function renderAutoBuy(view, data) {
      const autoBuy = data.auto_buy;
      const config = autoBuy?.config;
      const running = autoBuy?.running_round || view.pending?.suffix === '/auto-buy/run';
      badge(view.parts['auto-status'], running ? t('vm.ab_running') : autoBuy?.active ? t('vm.ab_active') : t('vm.ab_paused'),
        running ? 'gold' : autoBuy?.active ? 'emerald' : 'muted');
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

    function renderVendingClock(view, data = snapshot(view)) {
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

    function saveAutoBuy(view, patch, saved, toastKey = 'vm.toast_ab_saved') {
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

    function saveAutoBuyForm(view) {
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
          app.showToast('warning', t('vm.ab_err_int'));
          return;
        }
        if (key === 'wallet_mode' && value === 'team' && !data.has_team) {
          app.showToast('warning', t('vm.ab_err_no_team'));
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

    function changeAutoTargets(view, key, changes = null) {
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

    function toggleAutoTarget(view, card) {
      const trade = card?.trade;
      if (!trade) return;
      const key = tradeKey(trade);
      const subscribed = array(snapshot(view).auto_buy?.config?.targets).some((target) => tradeKey(target) === key);
      const item = trade.display_item ?? array(trade.to_items)[0];
      changeAutoTargets(view, key, subscribed ? null : {
        trade_group_id: trade.trade_group_id, order: trade.order,
        label: occupied(item) ? plainName(item) : t('vm.trade_fallback', { order: trade.order + 1 }),
        enabled: true, max_per_cycle: 0,
      });
    }

    function runAutoBuy(view) {
      void write(view, '/auto-buy/run', {},
        (result) => t('vm.ab_run_toast', { bought: result.bought ?? 0, dropped: result.dropped_items ?? 0 }),
        { inventory: true, settled: () => render(view, false) });
      render(view, false);
    }

    function renderVending(view, data, full) {
      const open = data.session_open === true;
      badge(view.parts.session, open ? t('vm.session_open') : t('vm.session_closed'), open ? 'emerald' : 'muted');
      const syncLabel = t('vm.syncing_trades');
      const showingProgress = renderProgress(view, syncLabel, data.sync_progress, Boolean(data.sync_progress?.active));
      if (showingProgress) {
        badge(view.parts['sync-status'], syncProgressSummary(syncLabel, data.sync_progress).badgeText, 'gold');
      } else {
        badge(view.parts['sync-status'], data.db_synced ? t('vm.sync_done', { count: shown(data.total_trades) }) : t('vm.sync_pending'),
          data.db_synced ? 'emerald' : 'muted');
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
          coin.append(el('span', 'mc-coin-label', label),
            badge(el('span'), t('vm.coin_wallet', { amount: balance }), balance ? 'gold' : 'muted'));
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

    function renderCategories(view, data) {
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
          const option = el('option', '', label);
          option.value = value;
          return option;
        }));
        select.value = view.category;
        view.categorySignature = signature;
      }
    }

    function tradeKey({ trade_group_id, order }) {
      return JSON.stringify([trade_group_id, order]);
    }

    function secondsUntil(timestamp, now) {
      return Number.isFinite(timestamp) ? Math.max(0, Math.ceil(timestamp - now)) : null;
    }

    function cooldownLabel(seconds) {
      const minutes = Math.floor(seconds / 60);
      return minutes ? `${minutes}m${String(seconds % 60).padStart(2, '0')}s` : `${seconds}s`;
    }

    function tradeAvailability(trade, now, wallet) {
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

    function renderTradeTime(card, now, teamSize) {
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

    function renderSubscription(card, subscribed, ready) {
      const control = card.subscribe;
      control.textContent = subscribed ? t('vm.subscribed') : t('vm.subscribe');
      control.classList.toggle('is-subscribed', subscribed);
      control.setAttribute('aria-pressed', String(subscribed));
      setBlocked(control, !ready);
    }

    function tradeCard(view, key) {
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

    function renderTrade(card, trade, labels, labelSignature) {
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

    function renderTrades(view, trades, labels, subscribed, ready) {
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
        if (tooltipOwner && card.node.contains(tooltipOwner)) hideTooltip();
        card.node.remove();
        view.cards.delete(key);
      }
      let next = grid.firstElementChild;
      for (const [key, card] of shownCards) {
        view.cards.set(key, card);
        // Moving or removing the focused card can blur its quantity input.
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

    function vendingDropMessage(result, bought = false) {
      const base = t(bought ? 'vm.toast_bought_drop' : 'vm.toast_dropped', {
        items: result.dropped_items ?? 0,
        slots: result.dropped_slots ?? 0,
      });
      const rem = result.remaining_output > 0 ? t('vm.toast_dropped_rem', { rem: result.remaining_output }) : '';
      return `${base}${rem}`;
    }

    function buyTrade(view, card, dropOutput = false) {
      const trade = card?.trade;
      if (!trade || trade.live?.available === false || !card.qty.reportValidity()) return;
      void write(view, '/buy', {
        trade_group_id: trade.trade_group_id,
        order: trade.order,
        wallet_mode: walletMode(view),
        count: Number(card.qty.value),
        drop_output: dropOutput,
        auto_collect: !dropOutput && view.parts['auto-collect'].checked,
        keep_session_open: view.parts['keep-open'].checked,
      }, dropOutput ? (result) => vendingDropMessage(result, true) : t('vm.toast_buy_done'), { inventory: true });
    }

    function turnPage(view, direction) {
      const page = Math.max(0, view.page + direction);
      if (view.key === 'quests') {
        const total = view.data?.matched_quests ?? array(view.data?.quests).length;
        const next = Math.min(page, lastPageOf(total));
        if (next === view.page) return;
        view.page = next;
        void load(view);
      } else {
        view.page = page;
        render(view);
      }
      view.parts.list.scrollIntoView({ block: 'nearest' });
    }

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

    const questActions = {
      sync: (view) => void write(view, '/sync', { config: true, progress: true }, t('quest.toast_synced')),
      detect: (view) => void write(view, '/detect', {}, t('quest.toast_detected')),
      choice: chooseQuestReward,
      'manage-presets': (view, _, control) => openPresetEditor(control),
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
        changeFilter(view);
      },
      previous: (view) => turnPage(view, -1),
      more: (view) => turnPage(view, 1),
    });

    const quests2d = mount('quests-2d', quests2dShell, {
      ...questActions,
      chapter: changeQuestChapter2D,
      'select-quest': selectQuest2D,
      'jump-quest': (view, { id, chapter }) => changeQuestChapter2D(view, chapter, id),
      'zoom-out': (view) => zoomCanvas(view, view.canvas.scale / 1.25),
      'zoom-reset': (view) => zoomCanvas(view, 1),
      'zoom-in': (view) => zoomCanvas(view, view.canvas.scale * 1.25),
      fit: fitCanvas,
    }, { apiKey: 'quests' });
    if (quests2d) setupQuestCanvas(quests2d);
    for (const view of questViews()) setupQuestPresetBar(view);
    setInterval(() => {
      if (tab === 'quests' || tab === 'quests-2d') renderQuestRepeatClock(views[tab]);
    }, 1000);
    const editor = setupPresetEditor();

    const vending = mount('vending', vendingShell, {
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
        void write(view, open ? '/session/close' : '/session/open', open ? {} : { wallet_mode: walletMode(view) },
          open ? t('vm.toast_close_team') : t('vm.toast_opened'));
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
      const changed = nextId !== activeId;
      const modeChanged = instance?.mode !== active?.mode;
      const nextPresetId = instance?.quest_choice_preset_id ?? null;
      const rosterBindingChanged = nextPresetId !== (active?.quest_choice_preset_id ?? null);
      active = instance ?? null;
      activeId = nextId;
      editor.afkOpen.disabled = activeId === null;
      if (changed) questBinding = newQuestBinding(nextPresetId);
      else if (rosterBindingChanged && nextPresetId !== questBinding.id) {
        setPresetBinding(nextPresetId);
        if (!modeChanged) refreshQuestSnapshots();
        void loadPresetList();
      }
      if (activeId === null) {
        closePresetEditor(false);
        presetSession += 1;
        presetListRequest?.abort();
        presetListRequest = presetListNotice = null;
        presetList = [];
        editor.action = null;
      }
      if (!changed && !modeChanged) {
        renderPresetControls();
        for (const view of Object.values(views)) render(view, false);
        return;
      }

      hideTooltip();
      badges = { inv: 0, quests: 0, vendingOpen: false };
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
              view.containerCoords.dim.value = String(active?.dim ?? 0);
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
      if (!editor.root.hidden || views[tab]?.apiKey === 'quests') void loadPresetList();
      void load(views[tab]);
    }

    function onTabChanged(nextTab) {
      if (tab !== nextTab) {
        const previous = views[tab];
        hideTooltip();
        if (previous) {
          if (previous.controller || previous.filterTimer != null || previous.wsTimer != null) previous.dirty = true;
          invalidate(previous);
          clearVisualTimers(previous);
        }
        if (previous === inventory && inventory) clearDragState(inventory);
        if (previous === quests2d && quests2d) stopCanvasPan(quests2d);
      }
      tab = nextTab;
      const view = views[tab];
      if (!view) return;
      render(view);
      if (view.apiKey === 'quests' && usable(view)) void loadPresetList();
      if (view.dirty && !view.controller && view.filterTimer == null && view.wsTimer == null) void load(view);
    }

    function handleWsEvent(type, instanceId, data) {
      if (activeId === null || String(instanceId) !== activeId || !data || typeof data !== 'object') return;
      if (type === 'quests' && data.synced && !editor.action && !editor.catalogRequest && editor.catalog?.synced === false) {
        refreshPresetPreview();
      }
      if (type === 'container') {
        if (inventory && usable(inventory)) {
          inventory.container = data;
          if (tab === 'inventory') renderContainer(inventory);
        }
        return;
      }
      const recipients = type === 'quests' ? [views.quests, quests2d] : [views[type]];
      for (const view of recipients) {
        if (!view || !usable(view)) continue;
        view.revision += 1;
        if (type === 'inventory') {
          // Inventory pushes are complete and supersede any outstanding read.
          invalidate(view);
          Object.assign(view, { data, live: {}, dirty: false, error: '' });
          syncBadges(view);
          publishBadges();
          if (tab === view.key) render(view);
          return;
        }

        Object.assign(view.live, data);
        view.liveSyncedAtSec = Date.now() / 1000;
        syncBadges(view);
        publishBadges();
        if (tab === view.key) {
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
        if (tab === view.key && usable(view)) render(view, true);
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
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
