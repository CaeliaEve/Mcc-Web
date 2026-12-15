import {
  $, asObject, click, create, on, setDrawer, showToast, t, text, visible,
} from '../core/dom.mjs';
import { displayTimestamp, errorMessage } from '../core/format.mjs';
import { apiFetch, appState, getActiveInstance, instanceUrl, statusOf } from '../core/api.mjs';

export const ftbStates = new Map();

const FTB_TABS = ['stats', 'leaderboards', 'team', 'claims'];
const SU_COLORS = new Set([
  'blue', 'cyan', 'green', 'yellow', 'orange', 'red', 'pink', 'magenta', 'purple', 'gray',
]);
const PREFERRED_BOARDS = [
  'serverutilities:time_active',
  'serverutilities:stat.playOneMinute',
  'ftbutilities:time_active',
  'serverutilities:time_afk',
  'serverutilities:deaths',
];

let ftbModal = null;

export function isFtbModalOpen() {
  return Boolean(ftbModal);
}

export function formatPlaytime(seconds) {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '—';
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days > 0) return `${days}d ${hours}h ${mins}m`;
  if (hours > 0) return `${hours}h ${mins}m`;
  if (mins > 0) return `${mins}m ${secs}s`;
  return `${secs}s`;
}

export function formatPlaytimeCompact(seconds) {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '—';
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const mins = Math.floor((total % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${mins}m`;
  if (mins > 0) return `${mins}m`;
  return `${total}s`;
}

function formatNumber(value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  return value.toLocaleString();
}

function formatDistance(blocks) {
  if (typeof blocks !== 'number' || !Number.isFinite(blocks)) return '—';
  if (blocks >= 1000) return `${(blocks / 1000).toFixed(1)} km`;
  return `${blocks.toLocaleString()} m`;
}

function normalizeTeamColor(name) {
  const clean = String(name || 'gray').toLowerCase();
  return SU_COLORS.has(clean) ? clean : 'gray';
}

export function receiveFtbStats(id, data, partial = false) {
  if (id == null || !asObject(data)) return;
  const key = String(id);
  const prev = ftbStates.get(key) || {};
  const merged = partial ? { ...prev, ...data } : { ...data };
  ftbStates.set(key, merged);
  if (key === appState.activeId) {
    renderFtbIndicators();
    if (ftbModal && ftbModal.tab === 'stats') renderFtbStatsPanel();
  }
}

export function renderFtbIndicators() {
  const id = appState.activeId;
  const snap = id != null ? (ftbStates.get(id) || null) : null;
  const playSec = snap?.play_time_seconds;
  const afkPct = snap?.afk_percent;
  const hasPlay = typeof playSec === 'number' && Number.isFinite(playSec);

  const pill = $('telemetry-ftb-badge');
  if (pill) {
    visible('telemetry-ftb-badge', hasPlay);
    if (hasPlay) {
      const compact = formatPlaytimeCompact(playSec);
      const hasAfk = typeof afkPct === 'number' && Number.isFinite(afkPct) && snap?.afk_time_seconds != null;
      pill.textContent = hasAfk
        ? t('ftb.pill_text_afk', { time: compact, pct: afkPct.toFixed(0) })
        : t('ftb.pill_text', { time: compact });
    }
  }

  const sidebarVal = $('active-bot-playtime');
  if (sidebarVal) {
    if (hasPlay) {
      const compact = formatPlaytimeCompact(playSec);
      const hasAfk = typeof afkPct === 'number' && Number.isFinite(afkPct) && snap?.afk_time_seconds != null;
      sidebarVal.textContent = hasAfk ? `${compact} · AFK ${afkPct.toFixed(0)}%` : compact;
    } else {
      sidebarVal.textContent = '—';
    }
  }
}

function setFtbStatus(key, kind, rawText) {
  if (!ftbModal) return;
  ftbModal.status = (key || rawText) ? { key, kind, text: rawText } : null;
  const st = ftbModal.status;
  text('ftb-status', st ? (st.text ?? t(st.key)) : '');
  const node = $('ftb-status');
  if (node) {
    node.classList.toggle('is-error', st?.kind === 'error');
    node.classList.toggle('is-success', st?.kind === 'success');
  }
}

export function openFtbModal(tab = 'stats') {
  if (!appState.authenticated) return;
  if (appState.activeId == null) {
    showToast('info', t('inst.select_first'));
    return;
  }
  setDrawer(false);
  const initialTab = FTB_TABS.includes(tab) ? tab : 'stats';
  if (ftbModal) {
    switchFtbTab(initialTab);
    return;
  }
  ftbModal = {
    focus: document.activeElement,
    tab: initialTab,
    busy: false,
    status: null,
    leaderboards: [],
    lbSelectedId: '',
    lbData: null,
    lbManaged: new Set(),
    teamData: null,
    claimsData: null,
    claimsOrigin: null,
    selectedChunk: null,
  };
  $('ftb-lb-search').value = '';
  renderFtbModal();
  visible('ftb-modal', true);
  $('btn-close-ftb').focus();
  void reloadFtbActiveTab(false);
}

export function closeFtbModal() {
  if (!ftbModal) return;
  const { focus } = ftbModal;
  visible('ftb-modal', false);
  $('ftb-lb-tbody').replaceChildren();
  $('ftb-team-list').replaceChildren();
  $('ftb-claims-grid').replaceChildren();
  $('ftb-claims-legend').replaceChildren();
  $('ftb-claims-detail').replaceChildren();
  text('ftb-status', '');
  ftbModal = null;
  if (appState.authenticated) focus?.focus();
}

export function switchFtbTab(tab) {
  if (!ftbModal || !FTB_TABS.includes(tab)) return;
  const changed = ftbModal.tab !== tab;
  ftbModal.tab = tab;
  setFtbStatus(null);
  renderFtbTabs();
  if (changed) void reloadFtbActiveTab(false);
}

function renderFtbTabs() {
  if (!ftbModal) return;
  for (const name of FTB_TABS) {
    const selected = ftbModal.tab === name;
    const btn = $(`btn-ftb-tab-${name}`);
    if (btn) {
      btn.classList.toggle('is-active', selected);
      btn.setAttribute('aria-selected', String(selected));
      btn.tabIndex = selected ? 0 : -1;
    }
    visible(`ftb-panel-${name}`, selected);
  }
}

export function renderFtbModal() {
  if (!ftbModal) return;
  const inst = getActiveInstance();
  text('ftb-instance-badge', inst ? `${inst.name} (${inst.id})` : (appState.activeId || '—'));
  renderFtbTabs();
  renderFtbStatsPanel();
  renderFtbLeaderboardsPanel();
  renderFtbTeamPanel();
  renderFtbClaimsPanel();
  if (ftbModal.status) {
    text('ftb-status', ftbModal.status.text ?? t(ftbModal.status.key));
  }
}

export function resetFtbModalForInstance() {
  if (!ftbModal) return;
  ftbModal.leaderboards = [];
  ftbModal.lbSelectedId = '';
  ftbModal.lbData = null;
  ftbModal.lbManaged = new Set();
  ftbModal.teamData = null;
  ftbModal.claimsData = null;
  ftbModal.claimsOrigin = null;
  ftbModal.selectedChunk = null;
  setFtbStatus(null);
  renderFtbModal();
  void reloadFtbActiveTab(false);
}

export async function reloadFtbActiveTab(force = false) {
  if (!ftbModal || appState.activeId == null) return;
  if (ftbModal.tab === 'stats') return loadFtbStats(force);
  if (ftbModal.tab === 'leaderboards') return loadFtbLeaderboards(force);
  if (ftbModal.tab === 'team') return loadFtbTeam();
  if (ftbModal.tab === 'claims') return loadFtbClaims(ftbModal.claimsOrigin || {});
}

// ---------------------------------------------------------------------------
// Tab 1: Overview & Personal Stats
// ---------------------------------------------------------------------------

export async function loadFtbStats(force = false) {
  const state = ftbModal;
  const id = appState.activeId;
  if (!state || id == null) return;
  const btn = $('btn-ftb-refresh-stats');
  if (btn) btn.disabled = true;
  if (force) setFtbStatus('ftb.loading_stats');
  try {
    const data = await apiFetch(instanceUrl(id, `/ftb/stats?refresh=${force ? '1' : '0'}`));
    if (ftbModal !== state || appState.activeId !== id) return;
    receiveFtbStats(id, data, false);
    if (data?.ok === false && data?.error) {
      setFtbStatus(null, 'error', data.error);
    } else if (force) {
      setFtbStatus('ftb.stats_synced_toast', 'success');
    } else {
      setFtbStatus(null);
    }
    renderFtbStatsPanel();
  } catch (error) {
    if (ftbModal === state && appState.activeId === id) {
      setFtbStatus(null, 'error', error?.data?.error || errorMessage(error) || t('ftb.load_failed'));
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderFtbStatsPanel() {
  if (!ftbModal) return;
  const id = appState.activeId;
  const snap = id != null ? (ftbStates.get(id) || {}) : {};
  const synced = Boolean(snap.synced);

  const syncBadge = $('ftb-stats-synced');
  if (syncBadge) {
    syncBadge.textContent = synced
      ? t('ftb.synced_at', { time: displayTimestamp(snap.synced_at) })
      : t('ftb.not_synced');
    syncBadge.className = `mc-badge is-${synced ? 'emerald' : 'muted'}`;
  }
  const suDetected = Boolean(snap.server_utilities_detected ?? snap.su);
  const suBadge = $('ftb-su-badge');
  if (suBadge) {
    suBadge.textContent = suDetected ? t('ftb.su_detected') : t('ftb.su_vanilla_only');
    suBadge.className = `mc-badge is-${suDetected ? 'diamond' : 'muted'}`;
  }

  const inst = getActiveInstance();
  const isOnline = statusOf(inst)[0] === 'online';
  const refreshBtn = $('btn-ftb-refresh-stats');
  if (refreshBtn) refreshBtn.disabled = !isOnline;

  text('ftb-kpi-total', formatPlaytime(snap.play_time_seconds));
  text('ftb-kpi-total-sub', snap.play_time_ticks != null ? `${formatNumber(snap.play_time_ticks)} ticks` : '');
  text('ftb-kpi-active', formatPlaytime(snap.active_time_seconds));
  text('ftb-kpi-active-sub', snap.play_time_seconds != null && snap.afk_time_seconds == null ? t('ftb.no_afk_stat') : '');
  text('ftb-kpi-afk', formatPlaytime(snap.afk_time_seconds));
  text('ftb-kpi-afk-sub', snap.afk_time_ticks != null ? `${formatNumber(snap.afk_time_ticks)} ticks` : '');

  const afkPct = typeof snap.afk_percent === 'number' && Number.isFinite(snap.afk_percent) ? snap.afk_percent : null;
  text('ftb-kpi-afk-pct', afkPct != null ? `${afkPct.toFixed(1)}%` : '—');
  const ratioFill = $('ftb-afk-ratio-fill');
  if (ratioFill) {
    ratioFill.style.width = `${afkPct != null ? Math.max(0, Math.min(100, afkPct)) : 0}%`;
  }

  const dist = asObject(snap.distance_blocks) ? snap.distance_blocks : {};
  const claimsStr = snap.claimed_chunks != null && snap.max_claimed_chunks != null
    ? `${snap.claimed_chunks} / ${snap.max_claimed_chunks}` : '—';
  const loadedStr = snap.loaded_chunks != null && snap.max_loaded_chunks != null
    ? `${snap.loaded_chunks} / ${snap.max_loaded_chunks}` : '—';

  const detailItems = [
    [t('ftb.stat_team'), snap.team_name || (snap.has_team === false ? t('ftb.team_none') : '—')],
    [t('ftb.stat_claimed'), claimsStr],
    [t('ftb.stat_loaded'), loadedStr],
    [t('ftb.stat_deaths'), formatNumber(snap.deaths)],
    [t('ftb.stat_mob_kills'), formatNumber(snap.mob_kills)],
    [t('ftb.stat_player_kills'), formatNumber(snap.player_kills)],
    [t('ftb.stat_jumps'), formatNumber(snap.jumps)],
    [t('ftb.stat_sessions'), formatNumber(snap.sessions)],
    [t('ftb.stat_walk'), formatDistance(dist.walk)],
    [t('ftb.stat_sprint'), formatDistance(dist.sprint)],
    [t('ftb.stat_fly'), formatDistance(dist.fly)],
    [t('ftb.stat_damage'), snap.damage_dealt != null || snap.damage_taken != null
      ? `${formatNumber(snap.damage_dealt ?? 0)} / ${formatNumber(snap.damage_taken ?? 0)}` : '—'],
  ];

  const dl = $('ftb-stats-details');
  if (dl) {
    const rows = detailItems.map(([label, val]) => {
      const box = create('div', 'mc-ftb-meta-item');
      box.append(create('dt', '', label), create('dd', '', String(val)));
      return box;
    });
    dl.replaceChildren(...rows);
  }
  visible('ftb-stats-empty', !synced && snap.play_time_seconds == null);
}

// ---------------------------------------------------------------------------
// Tab 2: Server Leaderboards
// ---------------------------------------------------------------------------

export async function loadFtbLeaderboards(force = false) {
  const state = ftbModal;
  const id = appState.activeId;
  if (!state || id == null) return;
  const btn = $('btn-ftb-lb-refresh');
  if (btn) btn.disabled = true;
  setFtbStatus('ftb.loading_lb');
  try {
    const data = await apiFetch(instanceUrl(id, `/ftb/leaderboards?refresh=${force ? '1' : '0'}`));
    if (ftbModal !== state || appState.activeId !== id) return;
    state.leaderboards = Array.isArray(data?.leaderboards) ? data.leaderboards : [];
    populateLeaderboardSelect(state);
    if (data?.ok === false && data?.error) {
      setFtbStatus(null, 'error', data.error);
      renderFtbLeaderboardsPanel();
      return;
    }
    if (state.lbSelectedId) {
      await loadFtbLeaderboardBoard(state.lbSelectedId, force);
    } else {
      setFtbStatus(null);
      renderFtbLeaderboardsPanel();
    }
  } catch (error) {
    if (ftbModal === state && appState.activeId === id) {
      setFtbStatus(null, 'error', error?.data?.error || errorMessage(error) || t('ftb.load_failed'));
      renderFtbLeaderboardsPanel();
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function populateLeaderboardSelect(state) {
  const select = $('ftb-lb-select');
  if (!select) return;
  const items = state.leaderboards;
  if (!items.length) {
    select.replaceChildren(create('option', '', t('ftb.lb_none_option')));
    select.disabled = true;
    state.lbSelectedId = '';
    return;
  }
  select.disabled = false;
  const options = items.map((item) => {
    const opt = create('option', '', item.title || item.id);
    opt.value = item.id;
    return opt;
  });
  select.replaceChildren(...options);
  const exists = items.some((item) => item.id === state.lbSelectedId);
  if (!exists) {
    const preferred = PREFERRED_BOARDS.find((cand) => items.some((item) => item.id === cand));
    state.lbSelectedId = preferred || items[0].id;
  }
  select.value = state.lbSelectedId;
}

export async function loadFtbLeaderboardBoard(lbId, force = false) {
  const state = ftbModal;
  const id = appState.activeId;
  if (!state || id == null || !lbId) return;
  state.lbSelectedId = lbId;
  const btn = $('btn-ftb-lb-refresh');
  if (btn) btn.disabled = true;
  setFtbStatus('ftb.loading_lb');
  try {
    const params = new URLSearchParams({ id: lbId, refresh: force ? '1' : '0' });
    const data = await apiFetch(instanceUrl(id, `/ftb/leaderboard?${params}`));
    if (ftbModal !== state || appState.activeId !== id || state.lbSelectedId !== lbId) return;
    if (data?.ok === false) {
      state.lbData = null;
      setFtbStatus(null, 'error', data.error || t('ftb.load_failed'));
    } else {
      state.lbData = data;
      const managed = Array.isArray(data?.managed_players) ? data.managed_players : [];
      state.lbManaged = new Set(managed.map((name) => String(name).toLowerCase()));
      setFtbStatus(null);
    }
    renderFtbLeaderboardsPanel();
  } catch (error) {
    if (ftbModal === state && appState.activeId === id) {
      setFtbStatus(null, 'error', error?.data?.error || errorMessage(error) || t('ftb.load_failed'));
      renderFtbLeaderboardsPanel();
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderFtbLeaderboardsPanel() {
  if (!ftbModal) return;
  const board = ftbModal.lbData;
  const tbody = $('ftb-lb-tbody');
  if (!tbody) return;
  const query = ($('ftb-lb-search')?.value || '').trim().toLowerCase();
  const entries = Array.isArray(board?.entries) ? board.entries : [];
  const filtered = query
    ? entries.filter((entry) => String(entry?.username || '').toLowerCase().includes(query))
    : entries;

  const activePlayer = String(getActiveInstance()?.player || getActiveInstance()?.login || '').toLowerCase();

  const rows = filtered.map((entry) => {
    const uname = String(entry?.username || '—');
    const ulow = uname.toLowerCase();
    const isSelf = Boolean(entry?.is_self) || (Boolean(activePlayer) && ulow === activePlayer);
    const isManaged = !isSelf && ftbModal.lbManaged.has(ulow);
    const rowCls = isSelf ? 'is-ftb-self' : isManaged ? 'is-ftb-managed' : '';
    const tr = create('tr', rowCls);

    const rankTd = create('td', 'mc-ftb-rank', `#${entry?.rank ?? '—'}`);
    const nameTd = create('td', 'mc-ftb-player', uname);
    const valTd = create('td', 'mc-ftb-val', String(entry?.value || '—'));
    const tagTd = create('td', 'mc-ftb-tag');
    if (isSelf) {
      tagTd.append(create('span', 'mc-badge is-emerald', t('ftb.tag_self')));
    } else if (isManaged) {
      tagTd.append(create('span', 'mc-badge is-gold', t('ftb.tag_managed')));
    }
    tr.append(rankTd, nameTd, valTd, tagTd);
    return tr;
  });
  tbody.replaceChildren(...rows);

  if (board) {
    const cacheTag = board.cached ? t('ftb.lb_cached') : t('ftb.lb_live');
    text('ftb-lb-meta', t('ftb.lb_meta', {
      title: board.title || board.id || '—',
      shown: filtered.length,
      total: entries.length,
      source: cacheTag,
    }));
  } else {
    text('ftb-lb-meta', '');
  }
  visible('ftb-lb-empty', !rows.length);
}

// ---------------------------------------------------------------------------
// Tab 3: Team (Read-Only)
// ---------------------------------------------------------------------------

export async function loadFtbTeam() {
  const state = ftbModal;
  const id = appState.activeId;
  if (!state || id == null) return;
  const btn = $('btn-ftb-team-refresh');
  if (btn) btn.disabled = true;
  setFtbStatus('ftb.loading_team');
  try {
    const data = await apiFetch(instanceUrl(id, '/ftb/team?members=1'));
    if (ftbModal !== state || appState.activeId !== id) return;
    state.teamData = data;
    if (data?.ok === false) {
      setFtbStatus(null, 'error', data.error || t('ftb.load_failed'));
    } else {
      setFtbStatus(null);
      if (data?.has_team && data?.title) {
        receiveFtbStats(id, { has_team: true, team_name: data.title }, true);
      } else if (data?.has_team === false) {
        receiveFtbStats(id, { has_team: false, team_name: null }, true);
      }
    }
    renderFtbTeamPanel();
  } catch (error) {
    if (ftbModal === state && appState.activeId === id) {
      setFtbStatus(null, 'error', error?.data?.error || errorMessage(error) || t('ftb.load_failed'));
      renderFtbTeamPanel();
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function teamRoleBadgeTone(status) {
  if (status === 'owner') return 'gold';
  if (status === 'mod') return 'diamond';
  if (status === 'member') return 'emerald';
  if (status === 'ally') return 'muted';
  if (status === 'enemy') return 'redstone';
  return 'muted';
}

function renderFtbTeamPanel() {
  if (!ftbModal) return;
  const data = ftbModal.teamData;
  const list = $('ftb-team-list');
  const stateBadge = $('ftb-team-state');
  const noteEl = $('ftb-team-note');
  if (!list) return;

  if (!data || data.ok === false) {
    text('ftb-team-name', '—');
    if (stateBadge) {
      stateBadge.textContent = '—';
      stateBadge.className = 'mc-badge is-muted';
    }
    visible('ftb-team-note', false);
    list.replaceChildren();
    visible('ftb-team-empty', true);
    return;
  }

  if (data.has_team) {
    text('ftb-team-name', data.title || t('ftb.team_unnamed'));
    const members = Array.isArray(data.members) ? data.members : [];
    if (stateBadge) {
      stateBadge.textContent = data.members_available
        ? t('ftb.team_member_count', { count: members.length })
        : t('ftb.team_in_team');
      stateBadge.className = 'mc-badge is-emerald';
    }
    if (!data.members_available) {
      text('ftb-team-note', t('ftb.team_members_restricted'));
      visible('ftb-team-note', true);
    } else {
      visible('ftb-team-note', false);
    }

    const rows = members.map((member) => {
      const li = create('li', 'mc-ftb-team-row');
      const status = String(member?.status || 'none').toLowerCase();
      const left = create('div', 'mc-ftb-team-member-info');
      left.append(create('strong', '', member?.name || '—'));
      if (member?.requesting_invite) {
        left.append(create('span', 'mc-badge is-gold', t('ftb.team_requesting')));
      }
      const roleKey = `ftb.role_${status}`;
      const roleLabel = t(roleKey) === roleKey ? status.toUpperCase() : t(roleKey);
      li.append(left, create('span', `mc-badge is-${teamRoleBadgeTone(status)}`, roleLabel));
      return li;
    });
    list.replaceChildren(...rows);
    visible('ftb-team-empty', !rows.length && data.members_available);
  } else {
    text('ftb-team-name', t('ftb.team_none'));
    const pubTeams = Array.isArray(data.public_teams) ? data.public_teams : [];
    if (stateBadge) {
      stateBadge.textContent = t('ftb.team_public_count', { count: data.public_team_count ?? pubTeams.length });
      stateBadge.className = 'mc-badge is-muted';
    }
    if (noteEl) {
      text('ftb-team-note', t('ftb.team_not_joined_note'));
      visible('ftb-team-note', true);
    }
    const rows = pubTeams.map((team) => {
      const li = create('li', 'mc-ftb-team-row');
      const left = create('div', 'mc-ftb-team-member-info');
      const swatch = create('span', `mc-ftb-swatch is-su-${normalizeTeamColor(team.color)}`);
      swatch.setAttribute('aria-hidden', 'true');
      left.append(swatch, create('strong', '', team.name || team.id || '—'));
      if (team.description) {
        left.append(create('span', 'mc-form-note', team.description));
      }
      const typeKey = `ftb.pub_${team.type || 'needs_invite'}`;
      const typeLabel = t(typeKey) === typeKey ? String(team.type || '') : t(typeKey);
      li.append(left, create('span', `mc-badge is-${team.type === 'can_join' ? 'emerald' : 'muted'}`, typeLabel));
      return li;
    });
    list.replaceChildren(...rows);
    visible('ftb-team-empty', !rows.length);
  }
}

// ---------------------------------------------------------------------------
// Tab 4: Claimed & Force-Loaded Chunks (15x15 Read-Only Pixel Grid)
// ---------------------------------------------------------------------------

export async function loadFtbClaims({ startX = null, startZ = null } = {}) {
  const state = ftbModal;
  const id = appState.activeId;
  if (!state || id == null) return;
  const btn = $('btn-ftb-claims-refresh');
  if (btn) btn.disabled = true;
  setFtbStatus('ftb.loading_claims');
  try {
    const params = new URLSearchParams();
    if (Number.isInteger(startX) && Number.isInteger(startZ)) {
      params.set('start_x', String(startX));
      params.set('start_z', String(startZ));
      state.claimsOrigin = { startX, startZ };
    } else {
      state.claimsOrigin = null;
    }
    const qs = params.toString();
    const data = await apiFetch(instanceUrl(id, `/ftb/claims${qs ? `?${qs}` : ''}`));
    if (ftbModal !== state || appState.activeId !== id) return;
    state.claimsData = data;
    state.selectedChunk = null;
    if (data?.ok === false) {
      setFtbStatus(null, 'error', data.error || t('ftb.load_failed'));
    } else {
      setFtbStatus(null);
      if (Number.isInteger(data?.start_x) && Number.isInteger(data?.start_z)) {
        state.claimsOrigin = { startX: data.start_x, startZ: data.start_z };
      }
      receiveFtbStats(id, {
        claimed_chunks: data.claimed_chunks,
        max_claimed_chunks: data.max_claimed_chunks,
        loaded_chunks: data.loaded_chunks,
        max_loaded_chunks: data.max_loaded_chunks,
      }, true);
    }
    renderFtbClaimsPanel();
  } catch (error) {
    if (ftbModal === state && appState.activeId === id) {
      setFtbStatus(null, 'error', error?.data?.error || errorMessage(error) || t('ftb.load_failed'));
      renderFtbClaimsPanel();
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function panClaims(dx, dz) {
  if (!ftbModal) return;
  const data = ftbModal.claimsData;
  const baseX = ftbModal.claimsOrigin?.startX ?? data?.start_x;
  const baseZ = ftbModal.claimsOrigin?.startZ ?? data?.start_z;
  if (!Number.isInteger(baseX) || !Number.isInteger(baseZ)) {
    void loadFtbClaims({});
    return;
  }
  void loadFtbClaims({ startX: baseX + dx, startZ: baseZ + dz });
}

function renderChunkDetail(cellInfo) {
  const detail = $('ftb-claims-detail');
  if (!detail) return;
  if (!cellInfo) {
    detail.replaceChildren(create('p', 'mc-form-note', t('ftb.claims_inspect_hint')));
    return;
  }
  const { cx, cz, team, loaded, isPlayer } = cellInfo;
  const x0 = cx * 16;
  const z0 = cz * 16;
  const heading = create('div', 'mc-ftb-detail-head');
  heading.append(create('strong', '', t('ftb.chunk_coords', { cx, cz })));
  if (isPlayer) heading.append(create('span', 'mc-badge is-diamond', t('ftb.chunk_player')));
  if (loaded) heading.append(create('span', 'mc-badge is-gold', t('ftb.chunk_loaded')));

  const blocksLine = create('p', 'mc-form-note', `X: ${x0}..${x0 + 15} · Z: ${z0}..${z0 + 15}`);
  const ownerRow = create('div', 'mc-ftb-detail-owner');
  if (team) {
    const swatch = create('span', `mc-ftb-swatch is-su-${normalizeTeamColor(team.color)}`);
    swatch.setAttribute('aria-hidden', 'true');
    ownerRow.append(swatch, create('strong', '', team.name));
    if (team.is_member) ownerRow.append(create('span', 'mc-badge is-emerald', t('ftb.chunk_own_team')));
    else if (team.is_ally) ownerRow.append(create('span', 'mc-badge is-muted', t('ftb.role_ally')));
  } else {
    ownerRow.append(create('span', 'mc-form-note', t('ftb.chunk_unclaimed')));
  }
  detail.replaceChildren(heading, blocksLine, ownerRow);
}

function renderFtbClaimsPanel() {
  if (!ftbModal) return;
  const data = ftbModal.claimsData;
  const grid = $('ftb-claims-grid');
  const legend = $('ftb-claims-legend');
  if (!grid || !legend) return;

  if (!data || data.ok === false) {
    text('ftb-claims-quota', t('ftb.quota_claimed', { cur: '—', max: '—' }));
    text('ftb-loaded-quota', t('ftb.quota_loaded', { cur: '—', max: '—' }));
    text('ftb-claims-pos', 'DIM —');
    grid.replaceChildren();
    legend.replaceChildren();
    renderChunkDetail(null);
    visible('ftb-claims-empty', true);
    return;
  }

  visible('ftb-claims-empty', false);
  const cBadge = $('ftb-claims-quota');
  const lBadge = $('ftb-loaded-quota');
  if (cBadge) {
    cBadge.textContent = t('ftb.quota_claimed', { cur: data.claimed_chunks ?? 0, max: data.max_claimed_chunks ?? 0 });
    cBadge.className = 'mc-badge is-emerald';
  }
  if (lBadge) {
    lBadge.textContent = t('ftb.quota_loaded', { cur: data.loaded_chunks ?? 0, max: data.max_loaded_chunks ?? 0 });
    lBadge.className = 'mc-badge is-gold';
  }
  text('ftb-claims-pos', `DIM ${data.dimension ?? 0} · (${data.player_chunk_x ?? 0}, ${data.player_chunk_z ?? 0})`);

  const teamsByUid = new Map();
  const teamStats = new Map();
  for (const team of (Array.isArray(data.teams) ? data.teams : [])) {
    teamsByUid.set(team.uid, team);
    teamStats.set(team.uid, { claimed: 0, loaded: 0 });
  }

  const cellMap = new Map();
  for (const cell of (Array.isArray(data.cells) ? data.cells : [])) {
    cellMap.set(`${cell.rel_x},${cell.rel_z}`, cell);
    const st = teamStats.get(cell.team_uid);
    if (st) {
      st.claimed += 1;
      if (cell.loaded) st.loaded += 1;
    }
  }

  const startX = Number(data.start_x) || 0;
  const startZ = Number(data.start_z) || 0;
  const pCx = data.player_chunk_x;
  const pCz = data.player_chunk_z;
  const nodes = [];
  let defaultInspect = null;

  for (let rz = 0; rz < 15; rz += 1) {
    for (let rx = 0; rx < 15; rx += 1) {
      const cx = startX + rx;
      const cz = startZ + rz;
      const cell = cellMap.get(`${rx},${rz}`) || null;
      const team = cell ? (teamsByUid.get(cell.team_uid) || null) : null;
      const isPlayer = cx === pCx && cz === pCz;
      const classes = ['mc-ftb-cell'];
      if (team) classes.push('is-claimed', `is-su-${normalizeTeamColor(team.color)}`);
      if (cell?.loaded) classes.push('is-loaded');
      if (isPlayer) classes.push('is-player');

      const btn = create('button', classes.join(' '));
      btn.type = 'button';
      const info = { cx, cz, team, loaded: Boolean(cell?.loaded), isPlayer };
      btn.setAttribute('aria-label', `${cx},${cz}${team ? ` ${team.name}` : ''}${cell?.loaded ? ' (loaded)' : ''}`);
      btn.title = `${cx}, ${cz}${team ? ` · ${team.name}` : ''}${cell?.loaded ? ` · ${t('ftb.chunk_loaded')}` : ''}`;
      if (isPlayer) defaultInspect = info;

      btn.addEventListener('mouseenter', () => {
        if (!ftbModal?.selectedChunk) renderChunkDetail(info);
      });
      btn.addEventListener('focus', () => renderChunkDetail(info));
      btn.addEventListener('click', () => {
        if (!ftbModal) return;
        for (const prev of grid.querySelectorAll('.mc-ftb-cell.is-selected')) {
          prev.classList.remove('is-selected');
        }
        btn.classList.add('is-selected');
        ftbModal.selectedChunk = info;
        renderChunkDetail(info);
      });
      nodes.push(btn);
    }
  }
  grid.replaceChildren(...nodes);
  renderChunkDetail(ftbModal.selectedChunk || defaultInspect);

  const legendRows = [...teamsByUid.values()].map((team) => {
    const counts = teamStats.get(team.uid) || { claimed: 0, loaded: 0 };
    const li = create('li', 'mc-ftb-legend-item');
    const left = create('span', 'mc-ftb-legend-name');
    const swatch = create('span', `mc-ftb-swatch is-su-${normalizeTeamColor(team.color)}`);
    swatch.setAttribute('aria-hidden', 'true');
    left.append(swatch, create('span', '', team.name));
    const right = create('span', 'mc-ftb-legend-counts', `${counts.claimed} (${counts.loaded}★)`);
    li.append(left, right);
    return li;
  });
  if (legendRows.length) {
    legend.replaceChildren(...legendRows);
  } else {
    legend.replaceChildren(create('li', 'mc-form-note', t('ftb.claims_no_teams')));
  }
}

// ---------------------------------------------------------------------------
// Bindings
// ---------------------------------------------------------------------------

export function bindFtbControls() {
  click(['btn-open-ftb', 'drawer-btn-ftb', 'telemetry-ftb-badge'], () => openFtbModal('stats'));
  click(['btn-close-ftb'], closeFtbModal);
  on('ftb-modal', 'click', (event) => {
    if (event.target === $('ftb-modal')) closeFtbModal();
  });
  for (const tab of FTB_TABS) {
    click([`btn-ftb-tab-${tab}`], () => switchFtbTab(tab));
  }
  on('ftb-tabs', 'keydown', (event) => {
    const cur = event.target?.dataset?.ftbTab;
    const idx = FTB_TABS.indexOf(cur);
    if (idx < 0 || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const nextIdx = event.key === 'Home' ? 0 : event.key === 'End' ? FTB_TABS.length - 1
      : (idx + FTB_TABS.length + (event.key === 'ArrowRight' ? 1 : -1)) % FTB_TABS.length;
    const nextTab = FTB_TABS[nextIdx];
    switchFtbTab(nextTab);
    $(`btn-ftb-tab-${nextTab}`)?.focus();
  });
  click(['btn-ftb-refresh-stats'], () => void loadFtbStats(true));
  on('ftb-lb-select', 'change', () => {
    const selected = $('ftb-lb-select').value;
    if (selected) void loadFtbLeaderboardBoard(selected, false);
  });
  on('ftb-lb-search', 'input', () => renderFtbLeaderboardsPanel());
  click(['btn-ftb-lb-refresh'], () => void loadFtbLeaderboards(true));
  click(['btn-ftb-team-refresh'], () => void loadFtbTeam());
  click(['btn-ftb-claims-refresh'], () => void loadFtbClaims(ftbModal?.claimsOrigin || {}));
  click(['btn-ftb-claims-center'], () => void loadFtbClaims({}));
  click(['btn-ftb-claims-n'], () => panClaims(0, -7));
  click(['btn-ftb-claims-s'], () => panClaims(0, 7));
  click(['btn-ftb-claims-w'], () => panClaims(-7, 0));
  click(['btn-ftb-claims-e'], () => panClaims(7, 0));
}
