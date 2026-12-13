// Native ES module entry point for GTNH interactive views (zero bundler).
(() => {
  const meta = typeof document !== 'undefined' && typeof document.querySelector === 'function'
    ? document.querySelector('meta[name="mcc-asset-v"]')
    : null;
  const v = meta?.getAttribute('content')?.trim() || '';
  const suffix = v ? `?v=${encodeURIComponent(v)}` : '';
  void import(`./js/gtnh/main.mjs${suffix}`);
})();
