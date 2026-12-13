const VERSION =
  (self.location && self.location.href
    ? new URL(self.location.href).searchParams.get('v')
    : null) || 'v0';
const CACHE_PREFIX = 'mcc-web-static-';
const CACHE_NAME = CACHE_PREFIX + VERSION;

self.addEventListener('install', (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME)
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

function classifyRequest(request) {
  if (!request || request.method !== 'GET') return null;
  let url;
  try {
    url = new URL(request.url);
  } catch (_err) {
    return null;
  }
  if (url.origin !== self.location.origin) return null;
  const path = url.pathname;
  if (
    path === '/api' ||
    path.startsWith('/api/') ||
    path === '/ws' ||
    path.startsWith('/ws/') ||
    path === '/healthz'
  ) {
    return null;
  }
  if (path === '/') {
    return 'network-first';
  }
  if (path.startsWith('/static/') && path !== '/static/sw.js') {
    return url.searchParams.has('v') ? 'cache-first' : 'network-first';
  }
  return null;
}

function fetchAndCache(request) {
  return fetch(request).then((response) => {
    if (response && response.ok && response.type === 'basic') {
      const copy = response.clone();
      caches
        .open(CACHE_NAME)
        .then((cache) => cache.put(request, copy))
        .catch(() => {});
    }
    return response;
  });
}

self.addEventListener('fetch', (event) => {
  const strategy = classifyRequest(event.request);
  if (!strategy) {
    return;
  }
  if (strategy === 'cache-first') {
    event.respondWith(
      caches.match(event.request).then(
        (cached) =>
          cached ||
          fetchAndCache(event.request).catch(() => Response.error())
      )
    );
    return;
  }
  event.respondWith(
    fetchAndCache(event.request).catch(() =>
      caches.match(event.request).then((cached) => cached || Response.error())
    )
  );
});
