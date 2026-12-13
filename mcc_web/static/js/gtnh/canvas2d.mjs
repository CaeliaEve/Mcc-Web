import {
  MAX_ZOOM, MIN_ZOOM, actionData, array, button, el, gtnhState, hideTooltip,
  icon, itemVisual, items, occupied, plainName, replace, svg, t, usable,
} from './shared.mjs';

export function questEntries(chapter) {
  return array(chapter?.entries);
}

export function questState(quest) {
  if (quest.can_claim && !quest.claimed) return ['is-claimable', t('quest.status_claimable'), 'emerald'];
  // The API marks rewardless quests as claimed even before they are completed.
  if (quest.completed) return quest.claimed ? ['is-claimed', t('quest.status_claimed'), 'emerald'] : ['is-done', t('quest.status_completed'), 'gold'];
  return quest.unlocked ? ['is-unlocked', t('quest.status_unlocked'), 'gold'] : ['is-locked', t('quest.status_locked'), 'muted'];
}

export function questVisual(quest) {
  const rewardIcon = array(quest.rewards).flatMap((reward) => array(reward.items ?? reward.choices)).find(occupied);
  return itemVisual(occupied(quest.icon) ? quest.icon : rewardIcon, '◆');
}

export function drawCamera(view) {
  const { scale, tx, ty } = view.canvas;
  view.parts.viewport.style.transform = `translate3d(${tx}px, ${ty}px, 0) scale(${scale})`;
  view.parts.zoom.textContent = `${Math.round(scale * 100)}%`;
  view.canvas.onDraw?.();
}

export function fitCanvas(view) {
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

export function zoomCanvas(view, targetScale, x = view.parts.stage.clientWidth / 2, y = view.parts.stage.clientHeight / 2) {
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

export function centerCanvasNode(view, record, smooth = false) {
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

export function stopCanvasCenter(view) {
  if (view.canvas.centerFrame != null) {
    cancelAnimationFrame(view.canvas.centerFrame);
    view.canvas.centerFrame = null;
  }
  stopCanvasMomentum(view);
}

export function stopCanvasMomentum(view) {
  if (view.canvas?.momentumFrame == null) return;
  cancelAnimationFrame(view.canvas.momentumFrame);
  view.canvas.momentumFrame = null;
}

export function computePinchStep(p1Prev, p2Prev, p1Curr, p2Curr, stageRect, scale, minZoom = MIN_ZOOM, maxZoom = MAX_ZOOM) {
  const prevDist = Math.hypot(p2Prev.x - p1Prev.x, p2Prev.y - p1Prev.y);
  const currDist = Math.hypot(p2Curr.x - p1Curr.x, p2Curr.y - p1Curr.y);
  const prevMidX = (p1Prev.x + p2Prev.x) / 2;
  const prevMidY = (p1Prev.y + p2Prev.y) / 2;
  const currMidX = (p1Curr.x + p2Curr.x) / 2;
  const currMidY = (p1Curr.y + p2Curr.y) / 2;
  const factor = prevDist > 4 ? currDist / prevDist : 1;
  const nextScale = Math.min(maxZoom, Math.max(minZoom, scale * factor));
  return {
    nextScale,
    anchorX: currMidX - (stageRect?.left || 0),
    anchorY: currMidY - (stageRect?.top || 0),
    dx: currMidX - prevMidX,
    dy: currMidY - prevMidY,
  };
}

function startCanvasMomentum(view, vx, vy) {
  stopCanvasMomentum(view);
  if (typeof document !== 'undefined' && document.hidden) return;
  if (typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
  if (Math.hypot(vx, vy) < 0.35) return;
  const { canvas } = view;
  let velX = Math.max(-48, Math.min(48, vx));
  let velY = Math.max(-48, Math.min(48, vy));
  let last = performance.now();
  const step = (now) => {
    if (typeof document !== 'undefined' && document.hidden) {
      canvas.momentumFrame = null;
      return;
    }
    const dt = Math.min(40, Math.max(4, now - last));
    last = now;
    const frames = dt / 16.667;
    canvas.tx += velX * frames;
    canvas.ty += velY * frames;
    const decay = 0.92 ** frames;
    velX *= decay;
    velY *= decay;
    drawCamera(view);
    if (Math.hypot(velX, velY) >= 0.22) {
      canvas.momentumFrame = requestAnimationFrame(step);
    } else {
      canvas.momentumFrame = null;
    }
  };
  canvas.momentumFrame = requestAnimationFrame(step);
}

export function setupQuestCanvas(view, { isActive = () => gtnhState.tab === view.key && usable(view), onNavigate, onDraw, onResize } = {}) {
  const stage = view.parts.stage;
  const pointers = new Map();
  const canvas = view.canvas = {
    nodes: new Map(), scale: 1, tx: 0, ty: 0, autoFit: true,
    drag: null, pointers, momentumFrame: null, onDraw,
  };

  stage.addEventListener('pointerdown', (event) => {
    if (!canvas.bounds || (event.pointerType === 'mouse' && event.button !== 0)) return;
    if (pointers.size === 0 && event.target.closest('.mc-q2d-node:not(.is-landmark), .mc-q2d-fab')) return;
    onNavigate?.(event);
    stopCanvasCenter(view);
    const point = { x: event.clientX, y: event.clientY, t: performance.now() };
    pointers.set(event.pointerId, point);
    if (pointers.size === 1) {
      canvas.drag = { id: event.pointerId, x: point.x, y: point.y, vx: 0, vy: 0, t: point.t, moved: false };
    } else {
      canvas.drag = null;
    }
    try { stage.setPointerCapture(event.pointerId); } catch (_) { /* synthetic pointer */ }
    stage.classList.add('is-panning');
    hideTooltip();
  });

  stage.addEventListener('pointermove', (event) => {
    const prev = pointers.get(event.pointerId);
    if (!prev) return;
    const now = performance.now();
    const curr = { x: event.clientX, y: event.clientY, t: now };
    if (pointers.size >= 2) {
      const ids = [...pointers.keys()];
      const otherId = ids[0] === event.pointerId ? ids[1] : ids[0];
      const other = pointers.get(otherId);
      if (other) {
        const rect = stage.getBoundingClientRect();
        const step = computePinchStep(prev, other, curr, other, {
          left: rect.left + stage.clientLeft,
          top: rect.top + stage.clientTop,
        }, canvas.scale);
        canvas.tx += step.dx;
        canvas.ty += step.dy;
        canvas.autoFit = false;
        pointers.set(event.pointerId, curr);
        if (Math.abs(step.nextScale - canvas.scale) > 1e-4) {
          zoomCanvas(view, step.nextScale, step.anchorX, step.anchorY);
        } else {
          drawCamera(view);
        }
      }
      return;
    }
    pointers.set(event.pointerId, curr);
    const drag = canvas.drag;
    if (drag?.id !== event.pointerId) return;
    const dx = curr.x - drag.x;
    const dy = curr.y - drag.y;
    const dt = Math.max(4, now - drag.t);
    drag.vx = drag.vx * 0.45 + (dx / dt) * 16.667 * 0.55;
    drag.vy = drag.vy * 0.45 + (dy / dt) * 16.667 * 0.55;
    drag.x = curr.x;
    drag.y = curr.y;
    drag.t = now;
    if (Math.hypot(dx, dy) > 1) drag.moved = true;
    canvas.tx += dx;
    canvas.ty += dy;
    canvas.autoFit = false;
    drawCamera(view);
  });

  const releasePointer = (event) => {
    if (!pointers.has(event.pointerId)) return;
    const drag = canvas.drag;
    pointers.delete(event.pointerId);
    if (stage.hasPointerCapture?.(event.pointerId)) {
      try { stage.releasePointerCapture(event.pointerId); } catch (_) { /* ignore */ }
    }
    if (pointers.size === 1) {
      const [[remainingId, pt]] = pointers.entries();
      canvas.drag = { id: remainingId, x: pt.x, y: pt.y, vx: 0, vy: 0, t: performance.now(), moved: false };
      return;
    }
    canvas.drag = null;
    stage.classList.remove('is-panning');
    if (drag?.id === event.pointerId && drag.moved && performance.now() - drag.t < 90) {
      startCanvasMomentum(view, drag.vx, drag.vy);
    }
  };
  stage.addEventListener('pointerup', releasePointer);
  stage.addEventListener('pointercancel', releasePointer);
  stage.addEventListener('lostpointercapture', releasePointer);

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
  gtnhState.app?.onVisibilityChange?.((vis) => {
    if (!vis) stopCanvasCenter(view);
  });
}

export function stopCanvasPan(view) {
  const { stage } = view.parts;
  const { canvas } = view;
  if (!canvas) return;
  stopCanvasMomentum(view);
  const ids = canvas.pointers ? [...canvas.pointers.keys()] : (canvas.drag ? [canvas.drag.id] : []);
  canvas.pointers?.clear();
  canvas.drag = null;
  for (const id of ids) {
    if (stage.hasPointerCapture?.(id)) {
      try { stage.releasePointerCapture(id); } catch (_) { /* ignore */ }
    }
  }
  stage.classList.remove('is-panning');
}

export function questEdge(prereq, node) {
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

export function explicitPresetChoice(reward) {
  return reward.preset_status === 'exact' || reward.preset_status === 'relocated';
}

export function presetNodeChoice(quest) {
  const rewards = array(quest.rewards).filter((reward) => reward.reward_id === 'bq_standard:choice');
  if (!rewards.length) return null;
  const picked = rewards.filter(explicitPresetChoice);
  const fallback = rewards.filter((reward) => reward.preset_status === 'rule' || reward.preset_status === 'first');
  const chosenItems = (group) => group.map((reward) => array(reward.choices)[reward.preset_selection]).filter(occupied);
  const state = rewards.some((reward) => reward.preset_status === 'conflict') ? 'conflict'
    : picked.length === rewards.length ? 'bound' : picked.length ? 'partial' : fallback.length ? 'rule' : 'unbound';
  return { rewards, state, bound: picked.length, picked: chosenItems(picked), fallback: chosenItems(fallback) };
}

export function decoratePresetNode(node, choice) {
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
    const badgeNode = el('span', `mc-qpreset-node-badge is-${state}`, marker);
    badgeNode.setAttribute('aria-hidden', 'true');
    node.append(badgeNode);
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

export function questNode(id, record, presetMap) {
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

export function renderQuestGraph(view, chapter) {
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
