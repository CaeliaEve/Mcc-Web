import { $, asObject, create, showToast, t, text, visible } from '../core/dom.mjs';
import { apiFetch, apiMutateWithPin, appState, getActiveInstance, instanceUrl, instances, statusOf } from '../core/api.mjs';
import { syncWaypointsSeed } from './waypoints.mjs';

export const telemetryStates = new Map();

let playersPopoverOpen = false;
let nearbyPopoverOpen = false;
let astroPopoverOpen = false;
let respawnBusy = false;

export function isPlayersPopoverOpen() {
  return playersPopoverOpen;
}

export function isNearbyPopoverOpen() {
  return nearbyPopoverOpen;
}

export function isAstroPopoverOpen() {
  return astroPopoverOpen;
}

function formatAstroEta(seconds) {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '—';
  const total = Math.max(0, Math.round(seconds));
  if (total >= 3600) {
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    return m > 0 ? `${h}h ${m}m` : `${h}h`;
  }
  if (total >= 60) {
    const m = Math.floor(total / 60);
    const s = total % 60;
    return m < 5 && s > 0 ? `${m}m ${s}s` : `${m}m`;
  }
  return `${total}s`;
}

export function receiveTelemetry(id, data, partial = false) {
  if (!asObject(data)) return;
  const prev = telemetryStates.get(id) || {};
  const nextNearbyCount = Number(data.nearby_player_count);
  const keepNearby = partial
    ? (nextNearbyCount === 0 ? [] : (data.nearby_players ?? prev.nearby_players))
    : data.nearby_players;
  const merged = partial
    ? { ...prev, ...data, online_players: data.online_players ?? prev.online_players, nearby_players: keepNearby }
    : { ...prev, ...data };
  telemetryStates.set(id, merged);
  if (id === appState.activeId) renderTelemetry();
  if (id === appState.activeId && data.known_seed != null) {
    syncWaypointsSeed(data.known_seed);
  }
}

export async function loadTelemetry(id) {
  if (id == null || !appState.authenticated) return;
  const version = appState.sessionVersion;
  const data = await apiFetch(instanceUrl(id, '/telemetry'));
  if (version !== appState.sessionVersion || !instances.has(id)) return;
  receiveTelemetry(id, data, false);
}

export function renderTelemetry() {
  const instance = getActiveInstance();
  const data = telemetryStates.get(appState.activeId) || {};
  const hasHealth = typeof data.health === 'number' && Number.isFinite(data.health);
  const maxHp = typeof data.max_health === 'number' && data.max_health > 0 ? data.max_health : 20;
  const hpPct = hasHealth ? Math.max(0, Math.min(100, (100 * data.health) / maxHp)) : 0;
  const hpFill = $('telemetry-hp-fill');
  hpFill.style.width = `${hpPct}%`;
  hpFill.classList.toggle('is-low', hasHealth && data.health <= 6);
  text('telemetry-hp-val', data.is_dead ? t('telemetry.dead')
    : hasHealth ? `${data.health.toFixed(1)}/${Math.round(maxHp)}` : '—');

  const hasFood = typeof data.food === 'number' && Number.isFinite(data.food);
  const foodPct = hasFood ? Math.max(0, Math.min(100, (100 * data.food) / 20)) : 0;
  $('telemetry-food-fill').style.width = `${foodPct}%`;
  text('telemetry-food-val', hasFood ? `${Math.round(data.food)}/20` : '—');

  const xpBadge = $('telemetry-xp-badge');
  const hasXp = typeof data.xp_level === 'number' && Number.isFinite(data.xp_level);
  xpBadge.textContent = hasXp ? t('telemetry.xp_val', { level: data.xp_level }) : 'Lv —';
  xpBadge.className = `mc-badge is-${hasXp ? 'emerald' : 'muted'}`;

  const tpsBadge = $('telemetry-tps-badge');
  const hasTps = typeof data.estimated_tps === 'number' && Number.isFinite(data.estimated_tps);
  if (hasTps) {
    const tone = data.estimated_tps >= 18 ? 'emerald' : data.estimated_tps >= 14 ? 'gold' : 'redstone';
    tpsBadge.textContent = t('telemetry.tps_val', { tps: data.estimated_tps.toFixed(1) });
    tpsBadge.className = `mc-badge is-${tone}`;
  } else {
    tpsBadge.textContent = t('telemetry.tps_unknown');
    tpsBadge.className = 'mc-badge is-muted';
  }

  const astro = asObject(data.astronomy) ? data.astronomy : null;
  const astroBtn = $('telemetry-astro-badge');
  const astroDetails = $('telemetry-astro-details');
  if (astroBtn) {
    visible('telemetry-astro-badge', Boolean(astro));
    if (astro) {
      const emoji = astro.moon_phase_emoji || '🌙';
      const dayLabel = `D${astro.day ?? 1}`;
      const clock = astro.clock || '06:00';
      if (astro.daylight_frozen) {
        astroBtn.textContent = `⏸ ${dayLabel} ${clock}`;
      } else if (astro.is_full_moon_night) {
        astroBtn.textContent = `${emoji} ${dayLabel} ${clock} · ${t('telemetry.moon.full_moon')}`;
      } else {
        const nextIcon = astro.next_transition === 'sunset' ? '🌙' : '☀';
        const eta = formatAstroEta(astro.next_transition_sec);
        astroBtn.textContent = `${emoji} ${dayLabel} ${clock} · ${nextIcon} ${eta}`;
      }
      astroBtn.classList.toggle('is-full-moon', Boolean(astro.is_full_moon_night) || (astro.moon_phase === 0 && !astro.daylight_frozen));
    } else if (astroPopoverOpen) {
      setAstroPopover(false);
    }
  }
  if (astroDetails) {
    if (astro) {
      const moonKey = `telemetry.moon.${astro.moon_phase_key || 'full_moon'}`;
      const moonName = `${astro.moon_phase_emoji || '🌙'} ${t(moonKey)}`;
      const cycleText = astro.daylight_frozen
        ? `⏸ ${t('telemetry.astro_frozen')}`
        : astro.next_transition === 'sunset'
          ? t('telemetry.astro_sunset', { eta: formatAstroEta(astro.next_transition_sec) })
          : t('telemetry.astro_sunrise', { eta: formatAstroEta(astro.next_transition_sec) });
      const fullMoonText = astro.daylight_frozen
        ? '⏸ —'
        : astro.is_full_moon_night
          ? `🌕 ${t('telemetry.astro_full_moon_now')}`
          : t('telemetry.astro_full_moon_eta', { eta: formatAstroEta(astro.full_moon_eta_sec) });
      const rows = [
        [t('telemetry.astro_day'), `D${astro.day ?? 1}`],
        [t('telemetry.astro_clock'), astro.clock || '06:00'],
        [t('telemetry.astro_cycle'), cycleText],
        [t('telemetry.astro_moon'), moonName],
        [t('telemetry.astro_full_moon_label'), fullMoonText],
      ].map(([label, value]) => {
        const row = create('div', 'mc-astro-row');
        row.append(create('dt', null, label), create('dd', null, value));
        return row;
      });
      astroDetails.replaceChildren(...rows);
      visible('telemetry-astro-empty', false);
    } else {
      astroDetails.replaceChildren();
      visible('telemetry-astro-empty', true);
    }
  }

  const playersObj = asObject(data.online_players) ? data.online_players : {};
  const entries = Object.entries(playersObj).sort((a, b) => a[0].localeCompare(b[0]));
  const count = Number.isFinite(Number(data.online_count)) ? Number(data.online_count) : entries.length;
  text('telemetry-players-count', String(count));
  const selfPing = $('telemetry-self-ping');
  const hasSelfPing = typeof data.self_ping === 'number' && Number.isFinite(data.self_ping);
  visible('telemetry-self-ping', hasSelfPing);
  if (hasSelfPing) selfPing.textContent = t('telemetry.self_ping', { ping: Math.round(data.self_ping) });

  const rows = entries.map(([name, ping]) => {
    const row = create('li', 'mc-player-row');
    row.append(
      create('span', 'mc-player-name', name),
      create('span', `mc-badge is-${ping <= 100 ? 'emerald' : ping <= 250 ? 'gold' : 'redstone'}`,
        t('telemetry.ping_ms', { ping: Math.round(Number(ping) || 0) })),
    );
    return row;
  });
  $('telemetry-players-list').replaceChildren(...rows);
  visible('telemetry-players-empty', !rows.length);

  const nearbyList = Array.isArray(data.nearby_players) ? data.nearby_players : [];
  const nearbyCount = Number.isFinite(Number(data.nearby_player_count))
    ? Math.max(0, Number(data.nearby_player_count))
    : nearbyList.length;
  text('telemetry-nearby-count', String(nearbyCount));
  const isOnline = statusOf(instance)[0] === 'online';
  const nearbyBtn = $('btn-telemetry-nearby');
  nearbyBtn.classList.toggle('mc-btn-gold', nearbyCount > 0);
  nearbyBtn.classList.toggle('is-nearby-online', isOnline && nearbyCount === 0);

  const nearbyRows = nearbyList.map((player) => {
    const row = create('li', 'mc-player-row mc-nearby-row');
    const dist = typeof player?.distance === 'number' && Number.isFinite(player.distance) ? player.distance : null;
    const tone = dist == null ? 'muted' : dist <= 16 ? 'redstone' : dist <= 48 ? 'gold' : 'emerald';
    const distLabel = dist == null
      ? t('telemetry.nearby_dist_unknown')
      : t('telemetry.nearby_dist', { dist: dist.toFixed(1) });
    const px = Number.isFinite(Number(player?.x)) ? Math.floor(Number(player.x)) : '—';
    const py = Number.isFinite(Number(player?.y)) ? Math.floor(Number(player.y)) : '—';
    const pz = Number.isFinite(Number(player?.z)) ? Math.floor(Number(player.z)) : '—';
    const meta = create('div', 'mc-nearby-meta');
    meta.append(
      create('strong', 'mc-player-name', String(player?.name || player?.uuid || '?')),
      create('code', 'mc-nearby-coords', `(${px}, ${py}, ${pz})`),
    );
    row.append(meta, create('span', `mc-badge is-${tone}`, distLabel));
    return row;
  });
  $('telemetry-nearby-list').replaceChildren(...nearbyRows);
  visible('telemetry-nearby-empty', !nearbyRows.length);

  const dead = Boolean(instance && data.is_dead === true);
  visible('btn-telemetry-respawn', dead);
  $('btn-telemetry-respawn').disabled = respawnBusy || !dead;
}

export function setPlayersPopover(open) {
  playersPopoverOpen = Boolean(open);
  if (playersPopoverOpen && nearbyPopoverOpen) setNearbyPopover(false);
  if (playersPopoverOpen && astroPopoverOpen) setAstroPopover(false);
  visible('telemetry-players-popover', playersPopoverOpen);
  $('btn-telemetry-players').setAttribute('aria-expanded', String(playersPopoverOpen));
  if (playersPopoverOpen && appState.activeId != null) {
    loadTelemetry(appState.activeId).catch(() => {});
  }
}

export function setNearbyPopover(open) {
  nearbyPopoverOpen = Boolean(open);
  if (nearbyPopoverOpen && playersPopoverOpen) setPlayersPopover(false);
  if (nearbyPopoverOpen && astroPopoverOpen) setAstroPopover(false);
  visible('telemetry-nearby-popover', nearbyPopoverOpen);
  $('btn-telemetry-nearby').setAttribute('aria-expanded', String(nearbyPopoverOpen));
  if (nearbyPopoverOpen && appState.activeId != null) {
    loadTelemetry(appState.activeId).catch(() => {});
  }
}

export function setAstroPopover(open) {
  astroPopoverOpen = Boolean(open);
  if (astroPopoverOpen && playersPopoverOpen) setPlayersPopover(false);
  if (astroPopoverOpen && nearbyPopoverOpen) setNearbyPopover(false);
  visible('telemetry-astro-popover', astroPopoverOpen);
  $('telemetry-astro-badge')?.setAttribute('aria-expanded', String(astroPopoverOpen));
  if (astroPopoverOpen && appState.activeId != null) {
    loadTelemetry(appState.activeId).catch(() => {});
  }
}

export async function triggerRespawn() {
  const id = appState.activeId;
  if (id == null || respawnBusy) return;
  const version = appState.sessionVersion;
  respawnBusy = true;
  renderTelemetry();
  try {
    await apiMutateWithPin(instanceUrl(id, '/respawn'), {}, id);
    if (version === appState.sessionVersion) {
      showToast('success', t('telemetry.respawn_sent'));
      loadTelemetry(id).catch(() => {});
    }
  } finally {
    respawnBusy = false;
    renderTelemetry();
  }
}
