(() => {
  'use strict';

  const PAGE_SIZE = 60;
  const COORDS = ['dim', 'x', 'y', 'z'];
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const MIN_ZOOM = 0.35;
  const MAX_ZOOM = 2.5;
  const CATEGORY_LABELS = new Map([
    ['raw', '原矿/材料'], ['components', '部件/机器'], ['chemistry', '化工'],
    ['bees', '蜜蜂'], ['farming', '农业'], ['magic', '魔法'], ['misc', '杂项'],
  ]);
  const INVENTORY_GROUPS = [
    ['armor', 5, 4], ['offhand', 45, 1], ['main', 9, 27], ['hotbar', 36, 9],
  ];
  const inventoryShell = `
    <div class="mc-toolbar">
      <span data-part="space" class="mc-badge"></span>
      <span data-part="held" class="mc-badge"></span>
      <button type="button" class="mc-btn" data-action="refresh">刷新背包</button>
      <button type="button" class="mc-btn" data-action="use" data-write>右键使用手持物(开战利品袋)</button>
      <span data-part="selection" hidden>
        <button type="button" class="mc-btn" data-action="hold" data-write>设为手持</button>
        <button type="button" class="mc-btn" data-action="drop-one" data-write>丢弃 1 个</button>
        <button type="button" class="mc-btn mc-btn-danger" data-action="drop-all" data-write>丢弃整组</button>
        <button type="button" class="mc-btn" data-action="unselect">取消选中</button>
        <span>再点任意格或拖拽即可交换/移动物品</span>
      </span>
    </div>
    <div class="mc-inv-layout">
      <div class="mc-subpanel mc-inv-panel">
        <div class="mc-inv-top-row">
          <div><span>护甲</span><div class="mc-inv-grid-4" data-part="armor"></div></div>
          <div><span>副手</span><div data-part="offhand"></div></div>
          <div data-part="cursor" hidden></div>
        </div>
        <div>背包</div><div class="mc-inv-grid-9" data-part="main"></div>
        <div>快捷栏</div><div class="mc-inv-grid-9" data-part="hotbar"></div>
      </div>
      <div class="mc-subpanel mc-inv-detail" data-part="detail"></div>
    </div>`;

  const questsShell = `
    <div class="mc-toolbar">
      <span class="mc-badge" data-part="sync-status"></span>
      <span class="mc-badge" data-part="space"></span>
      <span class="mc-badge" data-part="claimable"></span>
      <input type="search" data-part="search" aria-label="搜索任务" placeholder="搜索任务">
      <label><input type="checkbox" data-part="only"> 仅看可领取</label>
      <label><input type="checkbox" data-part="auto-choice" checked> 自动选择多选奖励</label>
      <button type="button" class="mc-btn" data-action="sync" data-write>刷新同步</button>
      <button type="button" class="mc-btn" data-action="detect" data-write>检测完成</button>
      <button type="button" class="mc-btn mc-btn-primary" data-action="claim-all" data-write>一键领取全部</button>
      <button type="button" class="mc-btn mc-btn-gold" data-action="claim-all-drop" data-write>全部领取并丢出</button>
    </div>
    <div data-part="progress"></div>
    <div class="mc-book-layout">
      <div class="mc-chapter-list" data-part="chapters"></div>
      <div>
        <div class="mc-quest-list" data-part="list"></div>
        <button type="button" class="mc-btn" data-action="previous" hidden>上一页</button>
        <span data-part="page" hidden></span>
        <button type="button" class="mc-btn" data-action="more" hidden>加载更多 (+60)</button>
      </div>
    </div>`;

  const quests2dShell = `
    <div class="mc-toolbar">
      <span class="mc-badge" data-part="sync-status"></span>
      <span class="mc-badge" data-part="space"></span>
      <span class="mc-badge" data-part="claimable"></span>
      <button type="button" class="mc-btn" data-action="sync" data-write>同步进度</button>
      <button type="button" class="mc-btn" data-action="detect" data-write>检测完成</button>
      <button type="button" class="mc-btn mc-btn-primary" data-action="claim-all" data-write>一键领取本章</button>
      <button type="button" class="mc-btn mc-btn-gold" data-action="claim-all-drop" data-write>本章全部领完丢出</button>
      <label><input type="checkbox" data-part="auto-choice" checked> 自动选第一项</label>
      <div class="mc-q2d-zoom" role="group" aria-label="画布缩放">
        <button type="button" class="mc-btn mc-btn-sm" data-action="zoom-out" aria-label="缩小">−</button>
        <button type="button" class="mc-btn mc-btn-sm" data-action="zoom-reset" data-part="zoom" aria-label="重置缩放为 100%">100%</button>
        <button type="button" class="mc-btn mc-btn-sm" data-action="zoom-in" aria-label="放大">+</button>
        <button type="button" class="mc-btn mc-btn-sm" data-action="fit">居中适应</button>
      </div>
    </div>
    <div data-part="progress"></div>
    <div class="mc-q2d-layout">
      <nav class="mc-q2d-chapters" data-part="chapters" aria-label="任务章节"></nav>
      <div class="mc-q2d-stage" data-part="stage" role="region" tabindex="0" aria-label="任务图，拖动或按方向键平移，滚轮缩放">
        <div class="mc-q2d-viewport" data-part="viewport">
          <svg class="mc-q2d-edges" data-part="edges" width="1" height="1" aria-hidden="true"></svg>
          <div data-part="nodes"></div>
        </div>
        <p class="mc-q2d-empty" data-part="empty"></p>
      </div>
      <aside class="mc-subpanel mc-q2d-inspector" data-part="inspector" aria-label="任务详情"></aside>
    </div>`;

  const vendingShell = `
    <div class="mc-subpanel mc-machine-header">
      <div class="mc-toolbar">
        <span class="mc-badge" data-part="session"></span>
        <span class="mc-badge" data-part="sync-status"></span>
        <span class="mc-badge" data-part="space"></span>
        <span class="mc-badge" data-part="team-size"></span>
        <span class="mc-badge" data-part="player-pos"></span>
      </div>
      <div class="mc-toolbar">
        <label>维度 <input type="number" step="1" data-coord="dim"></label>
        <label>X <input type="number" step="1" data-coord="x"></label>
        <label>Y <input type="number" step="1" data-coord="y"></label>
        <label>Z <input type="number" step="1" data-coord="z"></label>
        <button type="button" class="mc-btn" data-action="coords" data-write>记下坐标</button>
        <button type="button" class="mc-btn mc-btn-primary" data-action="locate" data-write>就近找售货机并打开</button>
        <select data-part="wallet" aria-label="钱包">
          <option value="personal">个人钱包</option>
          <option value="team" disabled>团队钱包</option>
        </select>
        <button type="button" class="mc-btn" data-action="session" data-write>打开售货机</button>
        <button type="button" class="mc-btn" data-action="deposit" data-write>存手上的硬币</button>
        <button type="button" class="mc-btn" data-action="collect" data-write>收出货口</button>
      </div>
    </div>
    <div data-part="progress"></div>
    <div class="mc-coin-grid" data-part="coins" aria-label="硬币余额"></div>
    <div class="mc-output-tray" data-part="output" hidden>
      <strong>出货口里有东西没拿</strong>
      <div data-part="output-items"></div>
      <button type="button" class="mc-btn mc-btn-primary" data-action="collect" data-write>全收进包里</button>
      <button type="button" class="mc-btn mc-btn-gold" data-action="drop-output" data-write>全部直接丢出</button>
    </div>
    <section class="mc-subpanel mc-autobuy-panel" aria-label="自动抢购">
      <div class="mc-toolbar">
        <strong>自动抢购 · 一刷新就买满</strong>
        <label><input type="checkbox" data-part="auto-enabled" data-write> 开启自动买</label>
        <span class="mc-badge" data-part="auto-status"></span>
        <span class="mc-badge mc-autobuy-clock" data-part="auto-countdown"></span>
        <span class="mc-badge" data-part="auto-stats"></span>
        <button type="button" class="mc-btn mc-btn-primary" data-action="auto-run" data-write>现在买一轮</button>
      </div>
      <form class="mc-autobuy-form" data-part="auto-form">
        <div class="mc-autobuy-settings">
          <label>从哪个钱包扣钱
            <select name="wallet_mode">
              <option value="personal">个人钱包</option>
              <option value="team" disabled>团队钱包</option>
            </select>
          </label>
          <label>兜底巡逻间隔（60–3600 秒）
            <input type="number" name="poll_interval_seconds" min="60" max="3600" step="1" required value="300">
          </label>
          <label>至少留多少硬币不花
            <input type="number" name="min_coin_reserve" min="0" step="1" required value="0">
          </label>
          <label class="mc-autobuy-drop">
            <input type="checkbox" name="drop_output"> 买完直接扔地上（给真空箱子 / 漏斗吸）
            <small class="mc-autobuy-hint">不勾选的话就自动收进自己背包</small>
          </label>
        </div>
        <div>
          <strong>自动买清单</strong>
          <span class="mc-autobuy-hint">单轮上限填 0 = 按队里在线人数直接拉满</span>
        </div>
        <div class="mc-autobuy-targets" data-part="auto-targets"></div>
        <p class="mc-autobuy-hint" data-part="auto-empty">清单还是空的，在下面商品卡片点「☆ 自动买」就能加进来。</p>
        <div>
          <button type="submit" class="mc-btn" data-part="auto-save" data-write>保存设置</button>
        </div>
      </form>
      <div class="mc-autobuy-history">
        <strong>最近战绩</strong>
        <ol data-part="auto-history"></ol>
      </div>
    </section>
    <div class="mc-toolbar">
      <select data-part="category" aria-label="商品分类"><option value="">全部分类</option></select>
      <input type="search" data-part="search" aria-label="搜商品名" placeholder="搜商品名">
      <label><input type="checkbox" data-part="only"> 只看现在能买的</label>
      <label><input type="checkbox" data-part="auto-collect" checked> 买完自动收进包</label>
      <label><input type="checkbox" data-part="keep-open"> 买完先不关机器</label>
    </div>
    <div class="mc-trade-grid" data-part="list"></div>
    <p data-part="empty" hidden>没找到符合条件的商品。</p>
    <button type="button" class="mc-btn" data-action="previous" hidden>上一页</button>
    <span data-part="page" hidden></span>
    <button type="button" class="mc-btn" data-action="more" hidden>加载更多 (+60)</button>`;

  function init() {
    const app = window.GtnhApp;
    if (!app) return;

    const views = {};
    const items = new WeakMap();
    const actionData = new WeakMap();
    let tooltipOwner = null;
    let active = null;
    let activeId = null;
    let tab = app.getActiveTab();
    let badges = { inv: 0, quests: 0, vendingOpen: false };

    const array = (value) => Array.isArray(value) ? value : [];
    const occupied = (item) => Boolean(item && !item.empty);
    const shown = (value) => value ?? '—';
    const cancelled = (error) => error?.aborted || error?.name === 'AbortError';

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
      for (const node of view.root.querySelectorAll('[data-write]')) {
        node.disabled = Boolean(view.pending || node.hasAttribute('data-blocked'));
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
        title: item.name, mod: item.mod_id, id: item.registry, lines: array(item.tooltip),
      });
    }

    function replace(node, ...children) {
      if (tooltipOwner && node.contains(tooltipOwner)) hideTooltip();
      node.replaceChildren(...children);
    }

    function nameOf(item) {
      return item.name || item.registry || item.item_id || '物品';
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

    function mount(key, shell, actions, { apiKey = key } = {}) {
      const root = document.getElementById(`view-${key}`);
      if (!root) return null;
      const gate = el('div', 'mc-subpanel');
      const gateText = el('p');
      const modeButton = button('不断线热切至 GTNH 交互模式', 'mode', 'mc-btn mc-btn-primary');
      gate.append(gateText, modeButton);
      const body = el('div');
      body.innerHTML = shell;
      const notice = el('p', 'mc-view-notice');
      notice.setAttribute('role', 'status');
      body.prepend(notice);
      root.replaceChildren(gate, body);

      const view = {
        key, apiKey, root, gate, gateText, modeButton, body, notice, data: null, live: {},
        generation: 0, seq: 0, revision: 0, controller: null, filterTimer: null, wsTimer: null,
        loadingTimer: null, loadingShown: false, progressTimer: null, progressShown: false,
        dirty: true, pending: null, error: '', page: 0,
        chapter: '', category: '', selected: null, dragFrom: null, slots: new Map(),
        coordDirty: new Set(), wallet: null, cards: new Map(), quantities: new Map(),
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
          actions[action]?.(view, actionData.get(control));
        }
      });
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
      view.gateText.textContent = activeId === null
        ? '请先选择实例。'
        : '当前实例处于纯净挂机模式，请先热切至 GTNH 交互模式。';
    }

    function snapshot(view) {
      return { ...view.data, ...view.live };
    }

    function syncBadges(view) {
      const data = snapshot(view);
      if (view.key === 'inventory' && Number.isFinite(data.free_slots)) badges.inv = data.free_slots;
      if (view.apiKey === 'quests' && Number.isFinite(data.claimable_count)) badges.quests = data.claimable_count;
      if (view.key === 'vending' && typeof data.session_open === 'boolean') badges.vendingOpen = data.session_open;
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
      const message = view.error || (loading && view.loadingShown ? '正在加载…' : '');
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
      if (view.key === 'inventory') renderInventory(view, data);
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
        view.data = data;
        if (view.revision === revision) view.live = {};
        syncBadges(view);
        publishBadges();
        const targets = view.key === 'vending' ? loadMissingTargets(view, data, get, current) : null;
        render(view);
        if (targets) await targets;
      } catch (error) {
        if (current() && !cancelled(error)) {
          view.error = String(error?.data?.message || error?.message || '读取失败，请重试。');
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
      if (!usable(view) || view.pending) return;
      const epoch = view.generation;
      const inventoryRevision = views.inventory?.revision;
      const id = active?.id;
      const url = endpoint(view, suffix);
      const pending = { suffix };
      const current = () => view.generation === epoch && usable(view);
      const post = (payload) => app.apiMutateWithPin(url, payload, id);
      view.pending = pending;
      updateButtons(view);
      try {
        let result;
        try {
          result = await post(body);
        } catch (error) {
          if (!current() || cancelled(error)) return;
          if (!options.claim || body.drop_after_claim || error?.status !== 409 || error.data?.code !== 'inventory_full') throw error;
          const needed = error.data.needed ?? error.data.needed_slots ?? options.estimated ?? '未知';
          const free = error.data.free ?? error.data.free_slots ?? snapshot(view).free_slots ?? '未知';
          const confirmed = await app.confirmDialog({
            title: '背包空间不足',
            message: `需要 ${needed} 格，当前仅剩 ${free} 格，是否强制领取？`,
            confirmText: '强制领取',
            danger: true,
          });
          if (!confirmed || !current()) return;
          result = await post({ ...body, force: true });
        }
        if (!current()) return;
        options.after?.(result);
        app.showToast('success', typeof message === 'function' ? message(result) : message);
        refreshWrite(view, options, inventoryRevision);
      } catch (error) {
        if (!current() || cancelled(error)) return;
        if (options.claim && error?.status === 409 && error.data?.code === 'choice_required') {
          app.showToast('warning', '请先点选该任务的一项可选奖励');
        } else if (body.drop_after_claim && error?.data?.code === 'inventory_full') {
          const partial = array(error.data.claimed_ids).length;
          app.showToast('warning', `${partial ? `${questDropMessage(error.data)}。` : ''}背包已满，请先留出 1 个空位。`);
          if (partial) refreshWrite(view, options, inventoryRevision);
        } else {
          app.showToast('error', String(error?.data?.message || error?.message || '操作失败，请重试。'));
        }
      } finally {
        if (view.pending === pending) {
          view.pending = null;
          if (view.key === 'inventory') render(view);
          else {
            options.settled?.();
            updateButtons(view);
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
      void write(view, '/swap', { from_slot: fromSlot, to_slot: toSlot }, '背包物品已移动', {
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
    }

    function renderInventory(view, data) {
      const held = Number.isInteger(data.held_slot) && data.held_slot >= 0 && data.held_slot <= 8
        ? data.held_slot : null;
      badge(view.parts.space, `背包空位 · ${shown(data.free_slots)}`);
      badge(view.parts.held, `手持快捷栏 ${held === null ? '—' : `#${held + 1}`}`);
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
        node.setAttribute('aria-label', `格 ${slot}：${occupied(item) ? plainName(item) : '空'}`);
        if (item !== record.item) {
          slotContents(node, item);
          record.item = item;
        }
      }
      visible(view.parts.cursor, hasCursor);
      if (view.cursor !== data.cursor) {
        view.cursor = data.cursor;
        replace(view.parts.cursor, ...(hasCursor
          ? [el('span', '', '光标（点任意格放下）'), chip(data.cursor)]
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
      const title = el('strong', '', selected === null ? '物品详情' : `物品详情 · 格 ${selected}`);
      if (!occupied(item)) {
        replace(
          view.parts.detail,
          title,
          el('p', '', selected === null ? '点选背包格查看详情，或直接拖拽物品到目标格换位。' : '此格为空。'),
        );
        return;
      }
      const details = [title, chip(item)];
      if (item.mod_id) details.push(badge(el('span'), item.mod_id));
      if (item.registry) details.push(el('div', 'mc-item-registry', item.registry));
      details.push(el('div', '', `损伤 / 耐久：${shown(item.damage)} / ${shown(item.durability)}`));
      details.push(...array(item.tooltip).map((line) => mcText('div', line, 'mc-item-tooltip-line')));
      replace(view.parts.detail, ...details);
    }

    function selectSlot(view, slot) {
      if (!view.data || view.pending) return;
      if (occupied(snapshot(view).cursor)) {
        void write(view, '/click', { slot, button: 0, mode: 0, window_id: 0 }, '已放下/交换光标物品', {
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
        void write(view, '/drop', { slot, drop_all: all }, all ? '已丢弃整组物品' : '已丢弃 1 个物品');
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
        ? (bytes > 0 ? `同步中 · ${byteLabel(bytes)}` : '同步中…')
        : `同步中 ${pct}% · ${byteLabel(bytes)}`;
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

    function renderQuestSummary(view, data) {
      const isOnline = active?.in_game === 'online' || active?.in_game === true;
      const syncing = Boolean(data.sync_progress?.active || (!data.synced && isOnline));
      const showingProgress = renderProgress(view, '任务库同步中', data.sync_progress, syncing);
      if (showingProgress) {
        badge(view.parts['sync-status'], syncProgressSummary('任务库同步中', data.sync_progress).badgeText, 'gold');
      } else {
        badge(view.parts['sync-status'], data.synced ? `已同步 · ${shown(data.total_quests)} 任务` : '任务库未同步',
          data.synced ? 'emerald' : 'muted');
      }
      badge(view.parts.space, `背包空位 · ${shown(data.free_slots)}`);
      badge(view.parts.claimable, `可领取数 · ${shown(data.claimable_count)}`, data.claimable_count > 0 ? 'emerald' : '');
    }

    function renderQuests(view, data, full) {
      renderQuestSummary(view, data);
      if (!full) return;
      const chapters = [['', '全部章节', '', data.total_quests, data.claimable_count]];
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
          badge(el('span'), `可领 ${shown(claimable)}`, claimable > 0 ? 'emerald' : 'muted'),
          badge(el('span'), `共 ${shown(total)}`, 'muted'));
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
      if (view.data && !cards.length) cards.push(el('p', '', '没有符合条件的任务。'));
      replace(view.parts.list, ...cards);
    }

    function questCard(quest) {
      const card = el('article', 'mc-quest-card');
      card.classList.toggle('is-claimable', Boolean(quest.can_claim && !quest.claimed));
      card.classList.toggle('is-claimed', Boolean(quest.claimed));
      const header = el('header', 'mc-quest-header');
      const [status, tone] = quest.claimed ? ['已领取', 'muted']
        : quest.can_claim ? ['可领取', 'emerald']
          : quest.completed ? ['已完成', 'gold'] : ['未完成', 'muted'];
      header.append(badge(el('span'), status, tone), mcText('strong', quest.name, 'mc-quest-title'));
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
            const unselected = reward.selection == null && !quest.claimed;
            choices.classList.toggle('needs-choice', unselected);
            choices.append(badge(el('span'), unselected ? '可选奖励 · 尚未选择' : '可选奖励', unselected ? 'gold' : 'muted'));
          } else choices.append(el('span', '', '可选奖励'));
          array(reward.choices).forEach((item, selection) => {
            if (!occupied(item)) return;
            const control = chip(item, true);
            const selected = reward.selection === selection;
            control.classList.toggle('is-selected', selected);
            control.setAttribute('aria-pressed', String(selected));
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
      const claim = button('领取奖励', 'claim', 'mc-btn mc-btn-primary', true);
      const drop = button('领取并丢出', 'claim-drop', 'mc-btn mc-btn-gold', true);
      actionData.set(claim, quest);
      actionData.set(drop, quest);
      row.append(claim, drop);
      return row;
    }

    function questDropMessage(result) {
      return `已领取并丢出 ${result.dropped_items ?? 0} 件奖励物品（${result.dropped_slots ?? 0} 格）`;
    }

    function claim(view, quest, dropAfterClaim = false) {
      const target = quest ? { quest_id: quest.id } : { chapter_id: view.chapter || null };
      void write(view, quest ? '/claim' : '/claim-all', {
        ...target, force: false, force_choice: view.parts['auto-choice'].checked, drop_after_claim: dropAfterClaim,
      }, dropAfterClaim ? questDropMessage : quest ? '任务奖励已领取' : '已处理可领取的任务奖励',
      { claim: true, inventory: true, estimated: quest?.estimated_slots });
    }

    function questEntries(chapter) {
      return array(chapter?.entries);
    }

    function questState(quest) {
      if (quest.can_claim && !quest.claimed) return ['is-claimable', '可领取', 'emerald'];
      // The API marks rewardless quests as claimed even before they are completed.
      if (quest.completed) return quest.claimed ? ['is-claimed', '已领取', 'emerald'] : ['is-done', '已完成', 'gold'];
      return quest.unlocked ? ['is-unlocked', '已解锁', 'gold'] : ['is-locked', '未解锁', 'muted'];
    }

    function questVisual(quest) {
      const rewardIcon = array(quest.rewards).flatMap((reward) => array(reward.items ?? reward.choices)).find(occupied);
      return itemVisual(occupied(quest.icon) ? quest.icon : rewardIcon, '◆');
    }

    function drawCamera(view) {
      const { scale, tx, ty } = view.canvas;
      view.parts.viewport.style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`;
      view.parts.zoom.textContent = `${Math.round(scale * 100)}%`;
    }

    function fitCanvas(view) {
      const { canvas, parts } = view;
      const { clientWidth: width, clientHeight: height } = parts.stage;
      if (!width || !height || !canvas.bounds) return;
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

    function setupQuestCanvas(view) {
      const stage = view.parts.stage;
      const canvas = view.canvas = { nodes: new Map(), scale: 1, tx: 0, ty: 0, autoFit: true, drag: null };
      stage.addEventListener('pointerdown', (event) => {
        if (!canvas.bounds || canvas.drag || event.button !== 0 || event.target.closest('.mc-q2d-node')) return;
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
        canvas.tx += x;
        canvas.ty += y;
        canvas.autoFit = false;
        drawCamera(view);
      });
      new ResizeObserver(() => {
        if (tab === view.key && usable(view) && canvas.autoFit) fitCanvas(view);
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

    function questNode(id, record) {
      const { quest, cx, cy, w, h } = record;
      const [state, status] = questState(quest);
      const node = button('', 'select-quest', 'mc-q2d-node');
      node.classList.add(state);
      node.classList.toggle('is-main', quest.is_main === true);
      const width = Math.max(24, w);
      const height = Math.max(24, h);
      Object.assign(node.style, {
        left: `${cx - width / 2}px`, top: `${cy - height / 2}px`, width: `${width}px`, height: `${height}px`,
      });
      node.setAttribute('aria-label', `${plainName(quest)} · ${status}`);
      const description = String(quest.desc ?? '').trim().replace(/\s+/g, ' ');
      items.set(node, {
        name: quest.name,
        tooltip: [`${status}${quest.is_main ? ' · 主线任务' : ''}`,
          ...(description ? [`${description.slice(0, 110)}${description.length > 110 ? '…' : ''}`] : [])],
      });
      node.append(questVisual(quest));
      if (state === 'is-claimable' || state === 'is-claimed') {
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
        const record = { quest, cx, cy, w, h };
        record.button = questNode(id, record);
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
          if (prereq) edges.append(questEdge(prereq, record));
        }
      }
      replace(parts.edges, edges);
      replace(parts.nodes, buttons);
      if (!sameChapter) {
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
        counts.append(badge(el('span'), `可领 ${shown(chapter.claimable_count)}`, chapter.claimable_count > 0 ? 'emerald' : 'muted'),
          badge(el('span'), `共 ${shown(chapter.quest_count)}`, 'muted'));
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
        replace(part, el('strong', '', '任务详情'), el('p', '', '点选画布中的任务以查看详情。'));
        return;
      }
      const [, status, tone] = questState(quest);
      const title = el('header', 'mc-q2d-title');
      const labels = el('div', 'mc-q2d-details');
      labels.append(mcText('strong', quest.name), badge(el('span'), status, tone));
      if (quest.is_main) labels.append(badge(el('span'), '主线任务', 'gold'));
      title.append(questVisual(quest), labels);
      const details = [title, el('div', 'mc-q2d-progress',
        `已完成任务目标: ${quest.completed_task_count ?? 0} / ${quest.task_count ?? quest.tasks_count ?? 0}`)];
      if (quest.desc) details.push(mcText('p', quest.desc, 'mc-q2d-description'));

      if (array(quest.prerequisites).length) {
        const group = el('div', 'mc-q2d-details');
        const prereqs = el('div', 'mc-q2d-prereqs');
        group.append(el('strong', '', '前置任务'), prereqs);
        const chapters = array(view.data?.chapters);
        for (const id of quest.prerequisites.map(String)) {
          const local = view.canvas.nodes.get(id)?.quest;
          const chapter = local ? null : chapters.find((candidate) => String(candidate.id) !== view.chapter &&
            questEntries(candidate).some((entry) => String(entry.quest_id) === id));
          const control = button('', 'jump-quest', 'mc-btn mc-btn-sm');
          control.append(mcText('span', local?.name ?? (chapter ? `${chapter.name} · ${id.slice(0, 8)}` : id.slice(0, 8))));
          control.disabled = !local && !chapter;
          if (chapter) control.title = '跳到前置任务所在章节';
          actionData.set(control, { id, chapter: chapter ? String(chapter.id) : view.chapter });
          prereqs.append(control);
        }
        details.push(group);
      }
      const rewards = questRewards(quest, true);
      if (rewards.childElementCount) details.push(el('strong', '', '任务奖励'), rewards);
      if (quest.can_claim && !quest.claimed) {
        const footer = el('footer', 'mc-q2d-claim');
        footer.append(questClaimButtons(quest), el('small', '', '仅丢出本次新领物品，不碰背包原有装备'));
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
      const { canvas, parts } = view;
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
        canvas.autoFit = false;
        canvas.tx = parts.stage.clientWidth / 2 - record.cx * canvas.scale;
        canvas.ty = parts.stage.clientHeight / 2 - record.cy * canvas.scale;
        drawCamera(view);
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
        parts.empty.textContent = chapter ? '本章没有可显示的任务布局。'
          : view.chapter ? '正在读取本章布局…' : '同步任务库后可查看章节布局。';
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

    function setupVending(view) {
      setupAutoBuy(view);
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
          void write(view, '/session/open', { wallet_mode: walletMode(view) }, '已切换售货机钱包模式');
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
    }

    function saveCoordinates(view) {
      const draft = Object.fromEntries(COORDS.map((key) => [key, view.coords[key].value]));
      const coords = Object.fromEntries(COORDS.map((key) => [key, Number(draft[key])]));
      if (COORDS.some((key) => !draft[key].trim() || !Number.isSafeInteger(coords[key]))) {
        app.showToast('warning', '请为 Dim、X、Y、Z 填写整数。');
        return;
      }
      void write(view, '/coords', coords, '售货机坐标已保存', {
        after: () => {
          for (const key of COORDS) {
            if (view.coords[key].value === draft[key]) view.coordDirty.delete(key);
          }
          view.live.coords = coords;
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
      const enabledLabel = el('label');
      enabledLabel.append(enabled, ' 开启');
      const maximum = el('input');
      Object.assign(maximum, { type: 'number', min: '0', max: '64', step: '1', required: true });
      const cap = el('label', '', '单轮最多买 ');
      cap.append(maximum);
      const remove = button('删掉', 'auto-remove', 'mc-btn mc-btn-sm', true);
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
        const label = target.label || (occupied(item) ? plainName(item) : `交易 ${target.trade_group_id.slice(0, 8)} #${target.order + 1}`);
        row.target = target;
        if (row.name.textContent !== label) {
          row.name.textContent = label;
          row.enabled.setAttribute('aria-label', `启用 ${label} 的自动购买`);
          row.maximum.setAttribute('aria-label', `${label} 每周期上限`);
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
      const signature = JSON.stringify(entries);
      if (view.auto.historySignature === signature) return;
      view.auto.historySignature = signature;
      replace(view.parts['auto-history'], ...(entries.length ? entries.map((entry) => {
        const row = el('li');
        const date = new Date(entry.at * 1000);
        if (Number.isFinite(date.getTime())) {
          const time = el('time', '', date.toLocaleTimeString('zh-CN', { hour12: false }));
          time.dateTime = date.toISOString();
          row.append(time, ' ');
        }
        row.append(`买了 ${entry.bought ?? 0} 次 · 扔出 ${entry.dropped_items ?? 0} 个`);
        if (entry.error) row.append(el('span', 'mc-autobuy-error', ` · ${entry.error}`));
        return row;
      }) : [el('li', '', '还没跑过呢')]));
    }

    function renderAutoBuy(view, data) {
      const autoBuy = data.auto_buy;
      const config = autoBuy?.config;
      const running = autoBuy?.running_round || view.pending?.suffix === '/auto-buy/run';
      badge(view.parts['auto-status'], running ? '正在扫货…' : autoBuy?.active ? '蹲点守货中' : '没开',
        running ? 'gold' : autoBuy?.active ? 'emerald' : 'muted');
      badge(view.parts['auto-stats'], `一共买了 ${autoBuy?.total_bought ?? 0} 次 · 扔地上 ${autoBuy?.total_dropped_items ?? 0} 个`);
      const master = view.parts['auto-enabled'];
      if (!view.pending) master.checked = config?.enabled === true;
      setBlocked(master, !config);
      setBlocked(view.parts['auto-save'], !config);
      const targets = array(config?.targets);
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
      badge(view.parts['auto-countdown'], `下次看货: ${remaining === null ? '—' : `${remaining}s`}`, remaining === 0 ? 'gold' : 'muted');
      const wallet = data.auto_buy?.config?.wallet_mode;
      for (const [key, row] of view.auto.rows) {
        const [status, tone] = row.target.enabled ? tradeAvailability(view.auto.trades.get(key), now, wallet) : ['已关掉', 'muted'];
        badge(row.status, status, tone);
      }
      for (const card of view.cards.values()) renderTradeTime(card, now, data.team_size);
    }

    function saveAutoBuy(view, patch, saved) {
      if (!usable(view) || view.pending || !snapshot(view).auto_buy?.config) return;
      void write(view, '/auto-buy', patch, '自动买设置存好了', {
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
          app.showToast('warning', '请输入有效的整数。');
          return;
        }
        if (key === 'wallet_mode' && value === 'team' && !data.has_team) {
          app.showToast('warning', '当前没有可用的团队钱包。');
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
      if (index === -1) {
        if (!changes?.trade_group_id) return;
        targets.push(changes);
      } else if (changes) targets[index] = { ...targets[index], ...changes };
      else targets.splice(index, 1);
      saveAutoBuy(view, { targets });
    }

    function toggleAutoTarget(view, card) {
      const trade = card?.trade;
      if (!trade) return;
      const key = tradeKey(trade);
      const subscribed = array(snapshot(view).auto_buy?.config?.targets).some((target) => tradeKey(target) === key);
      const item = trade.display_item ?? array(trade.to_items)[0];
      changeAutoTargets(view, key, subscribed ? null : {
        trade_group_id: trade.trade_group_id, order: trade.order,
        label: occupied(item) ? plainName(item) : `交易 ${trade.order + 1}`,
        enabled: true, max_per_cycle: 0,
      });
    }

    function runAutoBuy(view) {
      void write(view, '/auto-buy/run', {},
        (result) => `这轮买了 ${result.bought ?? 0} 次 · 直接扔了 ${result.dropped_items ?? 0} 个`,
        { inventory: true, settled: () => render(view, false) });
      render(view, false);
    }

    function renderVending(view, data, full) {
      const open = data.session_open === true;
      badge(view.parts.session, open ? '售货机已打开（占用中）' : '还没打开', open ? 'emerald' : 'muted');
      const showingProgress = renderProgress(view, '正在同步商品列表', data.sync_progress, Boolean(data.sync_progress?.active));
      if (showingProgress) {
        badge(view.parts['sync-status'], syncProgressSummary('正在同步商品列表', data.sync_progress).badgeText, 'gold');
      } else {
        badge(view.parts['sync-status'], data.db_synced ? `商品已同步 · ${shown(data.total_trades)} 种` : '还没同步商品',
          data.db_synced ? 'emerald' : 'muted');
      }
      badge(view.parts.space, `背包空位 · ${shown(data.free_slots)}`);
      badge(view.parts['team-size'], `队里在线 · ${shown(data.team_size)} 人`, data.has_team ? 'emerald' : 'muted');
      const pos = data.player_pos;
      if (pos && Number.isFinite(pos.x) && Number.isFinite(pos.y) && Number.isFinite(pos.z)) {
        badge(
          view.parts['player-pos'],
          `人物位置 · Dim ${shown(pos.dim)} (${Math.floor(pos.x)}, ${Math.floor(pos.y)}, ${Math.floor(pos.z)})`,
        );
      } else {
        badge(view.parts['player-pos'], '人物位置 · —');
      }
      renderCoordinates(view, data);
      const wallet = view.parts.wallet;
      wallet.options[1].disabled = !data.has_team;
      if (wallet.value !== walletMode(view, data)) wallet.value = walletMode(view, data);
      const session = view.root.querySelector('[data-action="session"]');
      session.textContent = open ? '关掉机器（免占用）' : '打开售货机';
      session.classList.toggle('mc-btn-danger', open);

      const currencies = array(data.currencies);
      const labels = new Map(currencies.map(({ type, label }) => [type, label]));
      const coins = currencies.map(({ type, label }) => {
        const coin = el('div', 'mc-coin-tile');
        const balance = Number(data.wallet_coins?.[type]) || 0;
        const me = Number(data.me_coins?.[type]) || 0;
        coin.append(el('span', 'mc-coin-label', label || type),
          badge(el('span'), `钱包 ${balance}`, balance ? 'gold' : 'muted'));
        if (me > 0) coin.append(badge(el('span'), `ME ${me}`, 'gold'));
        return coin;
      });
      replace(view.parts.coins, ...coins);
      const outputs = array(data.output_items).filter(occupied);
      visible(view.parts.output, outputs.length > 0);
      replace(view.parts['output-items'], ...outputs.map((item) => chip(item)));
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
      const options = [['', '全部分类'], ...categories.map((category) => [
        category, CATEGORY_LABELS.get(category) ?? category,
      ])];
      if (view.category && !categories.includes(view.category)) {
        options.push([view.category, CATEGORY_LABELS.get(view.category) ?? view.category]);
      }
      const signature = JSON.stringify(options);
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
      if (!live) return ['还没查过', 'muted'];
      if (live.enabled === false) return ['暂时买不了', 'redstone'];
      const available = wallet ? live[`tradable_now_${wallet}`] ?? live.available : live.available;
      const remaining = secondsUntil(live.ready_at, now) ?? Math.max(0, live.cooldown ?? 0);
      const exhausted = live.remaining_in_window === 0;
      if (remaining > 0 && (exhausted || (!available && live.remaining_in_window == null))) {
        return [`冷却中 ${cooldownLabel(remaining)}`, 'gold', remaining];
      }
      if (available && !exhausted) return ['现在能买', 'emerald', remaining];
      if (live.ready_at != null && !remaining) return ['快刷好了', 'muted'];
      return ['暂时买不了', 'redstone', remaining];
    }

    function renderTradeTime(card, now, teamSize) {
      const [status, tone, cooldown] = tradeAvailability(card.trade, now);
      badge(card.status, status, tone);
      const live = card.trade?.live;
      const hasQuota = Number.isFinite(live?.remaining_in_window);
      visible(card.quota, hasQuota);
      if (hasQuota) {
        const used = live.cooldown >= 0 ? Math.max(0, live.cd_trade_count ?? 0) : 0;
        const limit = Number.isFinite(teamSize) ? Math.max(1, teamSize) : used + live.remaining_in_window;
        badge(card.quota, `这轮买了 ${used}/${limit}`, 'muted');
      }
      const refreshing = cooldown > 0 && !status.startsWith('冷却中');
      visible(card.refresh, refreshing);
      if (refreshing) badge(card.refresh, `还有 ${cooldownLabel(cooldown)} 刷新`, 'gold');
    }

    function renderSubscription(card, subscribed, ready) {
      const control = card.subscribe;
      control.textContent = subscribed ? '★ 在清单里' : '☆ 自动买';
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
      qty.setAttribute('aria-label', '买几个');
      qty.addEventListener('input', () => view.quantities.set(key, qty.value));
      const buy = button('买', 'buy', 'mc-btn mc-btn-primary', true);
      const buyDrop = button('买了直接扔', 'buy-drop', 'mc-btn mc-btn-gold', true);
      const subscribe = button('☆ 自动买', 'subscribe', 'mc-btn', true);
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
      const outputs = array(trade.to_items);
      const outputRow = el('div', 'mc-trade-output');
      for (const item of (outputs.length ? outputs : [trade.display_item]).filter(occupied)) outputRow.append(chip(item));
      const costs = el('div', 'mc-trade-cost');
      costs.append(el('span', '', '花费'));
      for (const { type, value } of array(trade.from_currency)) {
        costs.append(badge(el('span'), `${labels.get(type) ?? type} ×${value}`, 'gold'));
      }
      for (const item of array(trade.from_items).filter(occupied)) costs.append(chip(item));
      for (const item of array(trade.non_consumed_items).filter(occupied)) {
        const required = el('span', 'mc-trade-required');
        required.append(chip(item), badge(el('span'), '[不消耗]', 'muted'));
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
      const labelSignature = JSON.stringify([...labels]);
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

    function vendingDropMessage(result, prefix = '直接扔了') {
      const remaining = result.remaining_output > 0 ? ` · 出货口还剩 ${result.remaining_output} 组` : '';
      return `${prefix} ${result.dropped_items ?? 0} 个东西（${result.dropped_slots ?? 0} 组）${remaining}`;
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
      }, dropOutput ? (result) => vendingDropMessage(result, '买完顺手扔了') : '买好了！', { inventory: true });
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
      hold: (view) => void write(view, '/hotbar', { slot: view.selected - 36 }, '已切换手持快捷栏'),
      'drop-one': (view) => drop(view, false),
      'drop-all': (view) => drop(view, true),
      use: (view) => void write(view, '/use', {}, '已右键使用手持物'),
    });
    if (inventory) setupInventory(inventory);

    const questActions = {
      sync: (view) => void write(view, '/sync', { config: true, progress: true }, '已请求同步任务库'),
      detect: (view) => void write(view, '/detect', {}, '已请求检测任务进度'),
      choice: (view, body) => void write(view, '/choice', body, '已选择任务奖励'),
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

    const vending = mount('vending', vendingShell, {
      previous: (view) => turnPage(view, -1),
      more: (view) => turnPage(view, 1),
      coords: saveCoordinates,
      locate: (view) => void write(view, '/locate', { wallet_mode: walletMode(view) }, '找到售货机并打开了！', {
        after: (result) => {
          if (result?.coords) {
            view.coordDirty.clear();
            view.live.coords = result.coords;
          }
        },
      }),
      session: (view) => {
        const open = snapshot(view).session_open;
        void write(view, open ? '/session/close' : '/session/open', open ? {} : { wallet_mode: walletMode(view) },
          open ? '售货机关上了，队友现在可以用了' : '售货机已打开');
      },
      deposit: (view) => void write(view, '/deposit', { wallet_mode: walletMode(view) }, '手上的硬币存进钱包了', { inventory: true }),
      collect: (view) => void write(view, '/collect', {}, '出货口的东西全收进包里了', { inventory: true }),
      'drop-output': (view) => void write(view, '/drop', {}, vendingDropMessage, { inventory: true }),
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
      active = instance ?? null;
      activeId = nextId;
      if (!changed && !modeChanged) {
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
        Object.assign(view, { data: null, live: {}, pending: null, dirty: true, error: '', selected: null });
        if (view.canvas) {
          stopCanvasPan(view);
          view.loadedChapter = null;
          Object.assign(view.canvas, { payload: undefined, chapter: null, jump: null, autoFit: true, bounds: null });
        }
        view.auto?.trades.clear();
        if (changed) {
          Object.assign(view, {
            page: 0, chapter: '', category: '', categorySignature: null, wallet: null,
          });
          const { search, only } = view.parts;
          if (search) search.value = '';
          if (only) only.checked = false;
          view.coordDirty.clear();
          view.quantities.clear();
          if (view.key === 'vending') {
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
      if (view.dirty && !view.controller && view.filterTimer == null && view.wsTimer == null) void load(view);
    }

    function handleWsEvent(type, instanceId, data) {
      if (activeId === null || String(instanceId) !== activeId || !data || typeof data !== 'object') return;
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

    app.registerViews({ onInstanceChanged, onTabChanged, handleWsEvent });
    onInstanceChanged(app.getActiveInstance());
    onTabChanged(app.getActiveTab());
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
