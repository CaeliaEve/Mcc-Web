## Summary

- 

## Related Issue

- Closes #

## Checklist

- [ ] `node --check mcc_web/static/i18n.js mcc_web/static/app.js mcc_web/static/gtnh_views.js mcc_web/static/sw.js` passes
- [ ] `python -m pytest` passes with 0 failures and 0 warnings
- [ ] Added or updated regression tests under `tests/`
- [ ] Kept `en` and `zh-CN` locale keys strictly aligned (if UI or notification text changed)
- [ ] No extra runtime dependencies added beyond `aiohttp` and `cryptography`, and no real IPs/credentials committed
