"""Tests for the Minecraft pixel UI served by the aiohttp application."""

import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from aiohttp.test_utils import AioHTTPTestCase

import mcc_web
from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.instances import MultiInstanceManager
from mcc_web.server import create_app

STATIC_DIR = Path(__file__).resolve().parents[1] / "mcc_web" / "static"
CSS = "/static/mc-theme.css"
I18N_JS = "/static/i18n.js"
APP_JS = "/static/app.js"
VIEWS_JS = "/static/gtnh_views.js"
GTNH_VIEWS = {"inventory", "quests", "quests-2d", "vending"}
CSS_IMPORT = re.compile(r"""@import\s+url\(\s*['"](\./css/[^'"]+\.css)['"]\s*\)""")

ID_LOOKUP = re.compile(r"(?<![\w$])(?:\$|getElementById)\s*\(([^()]*)\)")
JS_ID = re.compile(r"""(['"`])([\w:-]+)\1""")
VIEW_MOUNT = re.compile(r"""\bmount\(\s*(['"])([\w-]+)\1\s*,""")
THEME_STORAGE = re.compile(
    r"""(?x)\blocalStorage\s*\.\s*(?:
        getItem\s*\(\s*(['"])gtnh_mc_theme\1\s*\)
        | setItem\s*\(\s*(['"])gtnh_mc_theme\2\s*,\s*theme\s*\)
    )"""
)


class IndexMarkup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.root = {}
        self.elements = {}
        self.meta = {}
        self.stylesheets = set()
        self.raw_stylesheets = set()
        self.scripts = set()
        self.raw_scripts = set()
        self.feed(html)
        self.close()

    @property
    def ids(self):
        return self.elements.keys()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html":
            self.root = attrs
        if tag == "meta" and "name" in attrs:
            self.meta[attrs["name"]] = attrs.get("content", "")
        if "id" in attrs:
            self.elements[attrs["id"]] = (tag, attrs)
        if tag == "link" and "stylesheet" in (attrs.get("rel") or "").split():
            href = attrs.get("href")
            if href:
                self.raw_stylesheets.add(href)
                self.stylesheets.add(urlsplit(href).path)
        if tag == "script":
            src = attrs.get("src")
            if src:
                self.raw_scripts.add(src)
                self.scripts.add(urlsplit(src).path)


class TestFrontend(AioHTTPTestCase):
    async def get_application(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        config = ConfigManager(str(base / "web_config.json"))
        bot = GtnhClient(
            server_host="127.0.0.1", account_type="offline", login="TestBot",
            mode="afk", auto_restart=False, query_mod_list=False,
        )
        instances = MultiInstanceManager(base_dir=str(base), default_proc_mgr=bot, cfg_manager=config)
        return create_app(config, bot, instances)

    async def _get_text(self, path, *, content_type=None):
        async with self.client.get(path) as response:
            self.assertEqual(response.status, 200, path)
            if content_type is not None:
                if isinstance(content_type, tuple):
                    self.assertIn(response.content_type, content_type, path)
                else:
                    self.assertEqual(response.content_type, content_type, path)
            return await response.text(encoding="utf-8")

    async def _get_css_bundle(self):
        entry = await self._get_text(CSS, content_type="text/css")
        parts = [entry]
        for rel in CSS_IMPORT.findall(entry):
            layer_path = "/static/" + rel.lstrip("./")
            parts.append(await self._get_text(layer_path, content_type="text/css"))
        return "\n".join(parts)

    async def _get_esm_bundle(self, entry_path, subdirs):
        parts = [await self._get_text(entry_path, content_type=("text/javascript", "application/javascript"))]
        for subdir in subdirs:
            folder = STATIC_DIR / "js" / subdir
            for file_path in sorted(folder.glob("*.mjs")):
                url = f"/static/js/{subdir}/{file_path.name}"
                parts.append(await self._get_text(url, content_type=("text/javascript", "application/javascript")))
        return "\n".join(parts)

    async def _get_app_bundle(self):
        return await self._get_esm_bundle(APP_JS, ("core", "app"))

    async def _get_views_bundle(self):
        return await self._get_esm_bundle(VIEWS_JS, ("gtnh",))

    def _function(self, source, name):
        match = re.search(
            rf"(?ms)^(?P<indent> *)(?:export\s+)?(?:async\s+)?function {name}\([^\n]*\) \{{\n(?P<body>.*?)^(?P=indent)\}}",
            source,
        )
        self.assertIsNotNone(match, name)
        return match["body"]

    async def test_asset_fingerprinting_cache_headers_and_esm_mime(self):
        html = await self._get_text("/", content_type="text/html")
        index = IndexMarkup(html)
        asset_v = index.meta.get("mcc-asset-v", "")
        self.assertRegex(asset_v, r"^[0-9a-f]{8}$")
        self.assertIn(f"{CSS}?v={asset_v}", index.raw_stylesheets)
        for script in (I18N_JS, APP_JS, VIEWS_JS):
            self.assertIn(f"{script}?v={asset_v}", index.raw_scripts)
        self.assertIn(f'/static/logo.svg?v={asset_v}', html)
        self.assertIn(f'/static/manifest.json?v={asset_v}', html)
        # Strict CSP: no inline <script> blocks in index.html.
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)[^>]*>")

        for path in (f"{CSS}?v={asset_v}", f"/static/js/app/main.mjs?v={asset_v}", f"/static/css/tokens.css?v={asset_v}"):
            async with self.client.get(path) as response:
                self.assertEqual(response.status, 200, path)
                cache = response.headers.get("Cache-Control", "")
                self.assertIn("immutable", cache, path)
                self.assertIn("max-age=31536000", cache, path)
                if path.startswith("/static/js/"):
                    self.assertIn(response.content_type, ("text/javascript", "application/javascript"))

        for path in (CSS, "/static/sw.js", f"/static/sw.js?v={asset_v}"):
            async with self.client.get(path) as response:
                self.assertEqual(response.status, 200, path)
                cache = response.headers.get("Cache-Control", "")
                self.assertIn("no-cache", cache, path)
                self.assertNotIn("immutable", cache, path)

    async def test_index_serves_dual_theme_pixel_ui(self):
        html = await self._get_text("/", content_type="text/html")
        index = IndexMarkup(html)
        self.assertEqual(index.root.get("lang"), "en")
        self.assertEqual(index.root.get("data-theme"), "dark")
        self.assertIn(CSS, index.stylesheets)
        self.assertEqual({I18N_JS, APP_JS, VIEWS_JS} - index.scripts, set())
        self.assertTrue(all(src and src.startswith("/static/") for src in index.stylesheets | index.scripts))
        for legacy in ("spatial-radar-card", "device-keeper-card"):
            self.assertNotIn(legacy, html)
        required_ids = {
            "console-box", "btn-mode-afk", "btn-mode-gtnh", "btn-theme-toggle", "btn-lang-toggle",
            "edit-instance-modal", "view-afk", "view-inventory", "view-quests", "view-vending", "mc-tooltip",
        }
        self.assertEqual(required_ids - index.ids, set())

    async def test_theme_stylesheet_defines_both_themes_and_pixel_styles(self):
        css = await self._get_css_bundle()
        for theme in ("dark", "classic"):
            self.assertRegex(css, rf'html\[data-theme="{theme}"\]\s*\{{')
        for selector in (".mc-tooltip", ".mc-xp-bar", ".mc-slot", ".mc-c-a"):
            self.assertRegex(css, rf"(?m)^\s*{re.escape(selector)}\s*\{{")
        self.assertRegex(css, r"\bimage-rendering\s*:\s*pixelated\b")

    async def test_add_instance_modal_uses_generic_defaults_and_pixel_layout(self):
        html = await self._get_text("/")
        app = await self._get_app_bundle()
        css = await self._get_css_bundle()
        for source in (html, app):
            self.assertNotIn("btn-preset-server", source.lower())

        for name in ("mc-modal-instance", "mc-form-section", "mc-segment-group", "mc-mode-cards", "mc-modal-footer"):
            self.assertRegex(html, rf'class="[^"]*\b{name}\b')
            self.assertRegex(css, rf"\.{name}\b")
        add_modal_html = html.split('id="add-instance-modal"', 1)[1].split('id="edit-instance-modal"', 1)[0]
        edit_modal_html = html.split('id="edit-instance-modal"', 1)[1].split('id="pin-unlock-modal"', 1)[0]
        self.assertEqual(len(re.findall(r'class="mc-subpanel mc-form-section"', add_modal_html)), 3)
        self.assertEqual(len(re.findall(r'class="mc-subpanel mc-form-section"', edit_modal_html)), 3)

        index = IndexMarkup(html)
        host = index.elements["add-inst-host"][1]
        self.assertNotIn("value", host)
        self.assertIn("required", host)
        self.assertEqual(host["placeholder"], "mc.example.com")
        self.assertEqual(index.elements["add-inst-port"][1]["value"], "25565")
        url = index.elements["add-inst-auth-url"][1]
        self.assertEqual((url["type"], url["placeholder"]), ("url", "https://skin.example.com/api/yggdrasil"))
        self.assertIn("disabled", url)
        for field in ("add-inst-account-type", "add-inst-mode"):
            self.assertIn("hidden", index.elements[field][1])
        self.assertRegex(html, r'<option value="microsoft" selected>')
        self.assertRegex(html, r'<option value="afk" selected>')

    async def test_add_instance_auth_fields_and_url_validation(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is required to exercise instance form validation")
        roster_url = (STATIC_DIR / "js" / "app" / "roster.mjs").as_uri()
        script = f"""
            import assert from 'node:assert/strict';
            const fields = new Map();
            const wrapper = () => ({{ classList: {{ toggle() {{}} }} }});
            const field = (id) => {{
                if (!fields.has(id)) {{
                    const parent = wrapper();
                    fields.set(id, {{ ...wrapper(), closest: () => parent, focus() {{}}, querySelectorAll: () => [] }});
                }}
                return fields.get(id);
            }};
            globalThis.document = {{ readyState: 'loading', addEventListener() {{}}, getElementById: field }};
            globalThis.window = {{}};
            const form = field('add-instance-form');
            const changes = {{ name: 'Test bot', host: 'mc.example.com', login: 'Alex', account_password: 'test-password' }};
            globalThis.FormData = class {{
                constructor(element) {{ assert.equal(element, form); }}
                get(key) {{
                    if (key === 'account_type') return field('add-inst-account-type').value;
                    if (key === 'mode') return 'afk';
                    return changes[key] ?? null;
                }}
                has(key) {{ return this.get(key) !== null; }}
            }};
            const requests = [];
            globalThis.fetch = async (url, options) => {{
                assert.equal(url, '/api/instances');
                requests.push(JSON.parse(options.body));
                return {{ ok: false, status: 400, text: async () => '{{"error":"test response"}}' }};
            }};
            const {{ updateAddFields, addInstance }} = await import({json.dumps(roster_url)});
            const login = field('add-inst-login');
            const credentials = [field('add-inst-password'), field('add-inst-auth-url')];
            for (const account of ['microsoft', 'yggdrasil', 'offline']) {{
                field('add-inst-account-type').value = account;
                updateAddFields();
                assert.equal(login.required, account !== 'microsoft');
                for (const input of credentials) {{
                    assert.equal(input.required, account === 'yggdrasil');
                    assert.equal(input.disabled, account !== 'yggdrasil');
                    assert.equal(input.closest().hidden, account !== 'yggdrasil');
                }}
                const before = requests.length;
                if (account === 'yggdrasil') {{
                    for (const value of ['', 'ftp://skin.example.com/api/yggdrasil']) {{
                        changes.auth_url = value;
                        await addInstance();
                        assert.equal(requests.length, before);
                        assert.match(field('add-instance-error').textContent, /https:/);
                    }}
                }}
                changes.auth_url = ' https://skin.example.com/api/yggdrasil ';
                await addInstance();
                assert.equal(requests.length, before + 1);
                assert.equal(requests.at(-1).account_type, account);
                assert.equal(requests.at(-1).auth_server_url,
                    account === 'yggdrasil' ? changes.auth_url.trim() : undefined);
                assert.equal(requests.at(-1).password, account === 'yggdrasil' ? changes.account_password : undefined);
            }}
        """
        result = subprocess.run(
            [node, "--input-type=module", "-"], input=script, encoding="utf-8", capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_password_change_ui_and_auth_session_wiring(self):
        index = IndexMarkup(await self._get_text("/"))
        self.assertIn("password-modal", index.ids)
        self.assertIn("password-warning-banner", index.ids)
        tag, attrs = index.elements["password-form"]
        self.assertEqual((tag, attrs["method"]), ("form", "post"))
        for field, autocomplete in (
            ("current-password", "current-password"),
            ("new-password", "new-password"),
            ("confirm-new-password", "new-password"),
        ):
            tag, attrs = index.elements[field]
            self.assertEqual((tag, attrs["type"], attrs["autocomplete"]), ("input", "password", autocomplete))
            self.assertIn("required", attrs)
        for button in (
            "btn-change-password", "drawer-btn-change-password", "btn-warning-change-password",
            "btn-close-password", "btn-close-auth",
        ):
            tag, attrs = index.elements[button]
            self.assertEqual((tag, attrs["type"]), ("button", "button"))
        self.assertEqual(index.elements["btn-save-password"][1]["type"], "submit")
        self.assertEqual(index.elements["password-error"][1]["role"], "alert")

        app = await self._get_app_bundle()
        self.assertIn("apiFetch('/api/auth/check')", self._function(app, "checkSession"))
        self.assertIn("must_change_password === true", self._function(app, "setAuthenticated"))
        self.assertRegex(app, r"on\('password-form', 'submit', [^\n]+changePassword\(\)")
        change = self._function(app, "changePassword")
        self.assertRegex(change, r"apiFetch\('/api/auth/password',\s*\{\s*method: 'POST',")
        self.assertRegex(change, r"body: \{\s*current_password: [^,]+,\s*new_password: [^}]+\}")
        self.assertIn("length < 8 || length > 128", change)
        self.assertIn("newPassword !== confirm.value", change)
        self.assertIn("renewSession(result)", change)
        self.assertIn("closePassword()", change)
        self.assertIn("showToast('success'", change)
        self.assertIn("visible('btn-close-auth', authenticated)", self._function(app, "openAuth"))
        login = self._function(app, "login")
        self.assertRegex(login, r"apiFetch\('/api/auth',\s*\{[^}]+\}[^}]+loginOnUnauthorized: false")
        self.assertIn("text('auth-error', errorMessage(error))", login)
        self.assertIn("renewSession(result)", login)
        self.assertRegex(self._function(app, "renewSession"), r"closeSocket\(\);\s*connectSocket\(\);")

    async def test_rendered_classes_match_theme_styles(self):
        css = await self._get_css_bundle()
        app = await self._get_app_bundle()
        views = await self._get_views_bundle()
        tooltip = self._function(app, "showTooltip")
        logs = self._function(app, "appendLogs")
        for selector, source in (
            (".mc-tooltip-mod", tooltip), (".mc-tooltip-id", tooltip),
            (".mc-log-time", logs), (".mc-roster-select", app), (".mc-coin-tile", views),
            *((f".mc-fmt-{code}", app) for code in "lonm"),
        ):
            with self.subTest(selector=selector):
                self.assertRegex(css, rf"{re.escape(selector)}\s*\{{")
                self.assertIn(f"'{selector[1:]}'", source)
        self.assertIn("spec.mod", tooltip)
        self.assertIn("spec.id", tooltip)
        self.assertIn("entry.time", logs)
        self.assertRegex(self._function(app, "renderMcFormattedLine"), r"/§\(\[[^\]]*k[^\]]*\]\)/gi")
        self.assertIn("`mc-toast is-${flavor}`", self._function(app, "showToast"))
        for flavor in ("success", "warning", "error"):
            self.assertRegex(css, rf"\.mc-toast\.is-{flavor}\s*\{{")
        self.assertRegex(css, r"\.mc-slot\s+\.mc-item-icon\s*\{")
        self.assertIn("'mc-item-icon'", self._function(views, "icon"))
        self.assertIn("'mc-slot'", self._function(views, "setupInventory"))

        chapters = self._function(views, "renderQuests")
        self.assertIn("'mc-chapter-btn'", chapters)
        self.assertIn("classList.toggle('is-active'", chapters)
        self.assertRegex(css, r"\.mc-chapter-btn\.is-active\s*\{")
        quest_card = self._function(views, "questCard")
        self.assertIn("'mc-quest-card'", quest_card)
        for state in ("is-claimable", "is-claimed"):
            self.assertIn(f"classList.toggle('{state}'", quest_card)
            self.assertRegex(css, rf"\.mc-quest-card\.{state}\s*\{{")
        for tone in ("emerald", "gold", "redstone", "muted"):
            with self.subTest(tone=tone):
                self.assertIn(f"'{tone}'", views)
                self.assertRegex(css, rf"(?m)^\.mc-badge\.is-{tone}\s*\{{")
                self.assertRegex(css, rf'html\[data-theme="classic"\] \.mc-badge\.is-{tone}\s*\{{')
        self.assertIn("""`mc-badge${tone ? ` is-${tone}` : ''}`""", self._function(views, "badge"))

    async def test_scripts_use_instance_endpoints_and_keep_tokens_out_of_local_storage(self):
        app = await self._get_app_bundle()
        views = await self._get_views_bundle()
        self.assertRegex(app, r"`/api/instances/\$\{[^}]+\}\$\{suffix\}`")
        for endpoint in ("/mode", "/afk", "/block/interact"):
            self.assertRegex(app, rf"""instanceUrl\(\s*[^,]+,\s*(['"]){re.escape(endpoint)}\1\s*\)""")

        # UI tab keys can share an API resource, while retaining separate panels and state.
        self.assertRegex(views, r"`/api/instances/\$\{[^}]+\}/\$\{view\.apiKey\}\$\{suffix\}`")
        mounted = {key for _, key in VIEW_MOUNT.findall(views)}
        self.assertEqual(GTNH_VIEWS - mounted, set())

        for path, source in ((APP_JS, app), (VIEWS_JS, views)):
            with self.subTest(path=path):
                # Only the theme preference should use localStorage.
                self.assertNotRegex(THEME_STORAGE.sub("", source), r"\blocalStorage\b")

        node = shutil.which("node")
        if node:
            js_files = [
                STATIC_DIR / "i18n.js",
                STATIC_DIR / "app.js",
                STATIC_DIR / "gtnh_views.js",
                STATIC_DIR / "sw.js",
                *sorted((STATIC_DIR / "js").rglob("*.mjs")),
            ]
            for file_path in js_files:
                with self.subTest(file=str(file_path.relative_to(STATIC_DIR))):
                    checked = subprocess.run(
                        [node, "--check", str(file_path)],
                        encoding="utf-8", capture_output=True, check=False, timeout=10,
                    )
                    self.assertEqual(checked.returncode, 0, checked.stderr)

    async def test_script_id_lookups_match_index_markup(self):
        index = IndexMarkup(await self._get_text("/"))
        for path, source in ((APP_JS, await self._get_app_bundle()), (VIEWS_JS, await self._get_views_bundle())):
            referenced = {
                element_id
                for argument in ID_LOOKUP.findall(source)
                for _, element_id in JS_ID.findall(argument)
            }
            if "getElementById(`view-${key}`)" in source:
                referenced.update(f"view-{key}" for _, key in VIEW_MOUNT.findall(source))
            self.assertEqual(referenced - index.ids, set(), f"{path} refers to missing IDs")

    async def test_frontend_ws_and_api_contracts(self):
        app = await self._get_app_bundle()
        views = await self._get_views_bundle()
        self.assertIn("action: 'switch_instance'", app)
        self.assertIn("target_instance: activeId", app)
        self.assertIn("server_host: host", app)
        self.assertIn("interaction_timeout", app)
        self.assertIn("auth_error", app)
        ws = self._function(app, "connectSocket")
        self.assertRegex(ws, r"event.code === 4401 \|\| event.code === 4001")
        self.assertRegex(ws, r"(?s)event.code === 4404.*loadInstances\('default'\)")
        self.assertIn("clearConsole()", ws)
        self.assertIn("clearConsole()", self._function(app, "sendSwitch"))
        dispatch = self._function(app, "handleWsMessage")
        self.assertRegex(dispatch, r"if \(type === 'instance_created'\) \{\s*loadInstances\(")
        self.assertRegex(dispatch, r"if \(type === 'instance_deleted'\) \{\s*refreshDeletedInstance\(id, [^\n]+'default'")
        self.assertIn("active?.mode === 'gtnh_interactive'", views)
        self.assertNotIn("mc-player-preview", views)
        for token in ("dragstart", "dragover", "drop", "is-drag-over", "swapSlots"):
            self.assertIn(token, views)
        # player-pos only exists in vendingShell and must not be referenced in inventory/quests renderers.
        self.assertEqual(views.count('data-part="player-pos"'), 1)
        self.assertEqual(views.count("view.parts['player-pos']"), 2)
        self.assertIn('data-part="player-pos"', views.split("const vendingShell = `", 1)[1].split("`;", 1)[0])
        css = await self._get_css_bundle()
        self.assertNotIn("mc-player-preview", css)
        self.assertIn(".mc-slot.is-drag-over", css)

    async def test_gtnh_snapshots_and_lazy_tab_refresh(self):
        views = await self._get_views_bundle()
        dragstart = self._function(views, "setupInventory").split("node.addEventListener('dragenter'", 1)[0]
        self.assertIn("snapshot(view).cursor", dragstart)
        self.assertIn("snapshot(view).cursor", self._function(views, "selectSlot"))
        self.assertNotIn("view.data.cursor", views)

        dispatch = self._function(views, "handleWsEvent")
        inventory, summaries = dispatch.split("Object.assign(view.live, data);", 1)
        self.assertIn("if (type === 'inventory')", inventory)
        self.assertRegex(inventory, r"if \((?:gtnhState\.)?tab === view.key\) render\(view\);\s+return;")
        self.assertNotRegex(inventory, r"\b(?:load|scheduleRefresh)\(")
        for update in (inventory, summaries):
            self.assertIn("syncBadges(view)", update)
            self.assertIn("publishBadges()", update)
        self.assertRegex(
            summaries,
            r"(?s)if \((?:gtnhState\.)?tab === view.key\).*scheduleRefresh\(view\);\s*\} else \{\s*view.dirty = true;",
        )
        self.assertRegex(self._function(views, "onTabChanged"), r"if \(view.dirty\b[^\n]+load\(view\)")
        self.assertRegex(self._function(views, "load"), r"if \([^\n]*(?:gtnhState\.)?tab !== view.key[^\n]*\) return;")
        instance_changed = self._function(views, "onInstanceChanged")
        for reset in ("view.generation += 1", "pending: null", "search.value = ''", "only.checked = false",
                      "clearDragState(inventory)"):
            self.assertIn(reset, instance_changed)

    async def test_quest_tabs_have_independent_list_and_graph_views(self):
        index = IndexMarkup(await self._get_text("/"))
        ids = list(index.ids)
        for key in ("quests", "quests-2d"):
            tag, tab = index.elements[f"tab-{key}"]
            self.assertEqual((tag, tab["role"], tab["data-tab"], tab["aria-controls"]),
                             ("button", "tab", key, f"view-{key}"))
            tag, panel = index.elements[f"view-{key}"]
            self.assertEqual((tag, panel["role"]), ("section", "tabpanel"))
            self.assertIn(f"tab-badge-{key}", index.ids)
        self.assertEqual(ids[ids.index("tab-badge-quests") + 1], "tab-quests-2d")
        self.assertEqual(ids[ids.index("view-quests") + 1], "view-quests-2d")

        app = await self._get_app_bundle()
        views = await self._get_views_bundle()
        css = await self._get_css_bundle()
        self.assertRegex(app, r"\bconst tabs = \[[^\]]*'quests', 'quests-2d'")
        for key in ("quests", "quests-2d"):
            self.assertIn(f"text('tab-badge-{key}'", self._function(app, "updateTabBadges"))
        query = self._function(views, "query")
        self.assertRegex(query, r"if \(view\.key === 'quests-2d'\) return `\?\$\{new URLSearchParams\(\{ chapter: view\.chapter \}\)\}`")
        self.assertIn("params.set('only_claimable', String(view.parts.only.checked))", query)
        self.assertRegex(views, r"(?s)mount\('quests-2d', quests2dShell, \{.*?\}, \{ apiKey: 'quests' \}\)")
        self.assertIn("[views.quests, quests2d]", self._function(views, "handleWsEvent"))

        for selector in (".mc-q2d-chapters", ".mc-q2d-stage", ".mc-q2d-viewport", ".mc-q2d-inspector",
                         ".mc-q2d-edges", ".mc-q2d-node"):
            self.assertIn(selector, css)
            self.assertIn(selector[1:], views)
        self.assertRegex(views, r'<svg class="mc-q2d-edges"')
        for state in ("is-main", "is-claimable", "is-claimed", "is-unlocked", "is-locked", "is-selected"):
            self.assertRegex(css, rf"\.mc-q2d-node[^\n{{]*\.{state}\b")
            self.assertIn(f"'{state}'", views)
        edge = self._function(views, "questEdge")
        self.assertIn("svg('line', { x1, y1, x2, y2 })", edge)
        for state in ("is-done", "is-unlocked", "is-locked"):
            self.assertIn(f"'{state}'", edge)
            self.assertIn(f".mc-q2d-edges .{state}", css)

    async def test_quest_list_turns_fetch_server_pages_and_graph_stays_unpaginated(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is required to exercise quest pagination")
        views = await self._get_views_bundle()
        page_size = re.search(r"\bconst PAGE_SIZE = \d+;", views)[0]
        methods = {
            "query": "view", "lastPageOf": "total", "turnPage": "view, direction",
            "pageOf": "view, entries", "renderPage": "view, start, end, total",
            "renderQuests": "view, data, full",
        }
        source = "\n".join([page_size, *(
            f"function {name}({args}) {{\n{self._function(views, name)}}}" for name, args in methods.items()
        )])
        script = source + """
            const assert = require('node:assert/strict');
            const calls = [];
            const array = (items) => Array.isArray(items) ? items : [];
            const load = (view) => calls.push(Object.fromEntries(new URLSearchParams(query(view))));
            const visible = (node, state) => { node.hidden = !state; };
            const replace = (node, ...children) => { node.children = children; };
            const el = () => ({});
            const badge = el;
            const mcText = el;
            const shown = String;
            const t = (key) => key;
            const button = () => ({classList: {toggle() {}}, setAttribute() {}, append() {}});
            const actionData = new WeakMap();
            const renderQuestSummary = () => {};
            const questCard = (quest) => quest.id;
            const view = {
                key: 'quests', page: 0, chapter: 'steam',
                parts: {search: {value: ' Ore '}, only: {checked: true}, chapters: {},
                        page: {}, list: {scrollIntoView() {}}},
                root: {querySelector(selector) { return controls[selector]; }},
                data: {matched_quests: 122, quests: [{id: 'first'}]},
            };
            const controls = {'[data-action="previous"]': {}, '[data-action="more"]': {}};
            load(view);
            turnPage(view, 1);
            assert.deepEqual(calls, [
                {search: 'Ore', chapter: 'steam', only_claimable: 'true', offset: '0', limit: '60'},
                {search: 'Ore', chapter: 'steam', only_claimable: 'true', offset: '60', limit: '60'},
            ]);
            const data = {offset: 60, matched_quests: 122,
                          quests: Array.from({length: 60}, (_, i) => ({id: i + 60}))};
            renderQuests(view, data, true);
            assert.equal(view.parts.page.textContent, '61\\u2013120 / 122');
            assert.equal(view.parts.list.children.length, 60);
            assert.equal(view.parts.list.children[0], 60);
            assert.equal(controls['[data-action="more"]'].hidden, false);
            turnPage(view, -1);
            assert.equal(calls.at(-1).offset, '0');
            assert.deepEqual(
                Object.fromEntries(new URLSearchParams(query({key: 'quests-2d', chapter: 'steam'}))),
                {chapter: 'steam'},
            );
        """
        result = subprocess.run([node, "-"], input=script, text=True, capture_output=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_quest_claim_and_drop_contract(self):
        views = await self._get_views_bundle()
        i18n = await self._get_text(I18N_JS)
        claim = self._function(views, "claim")
        self.assertIn("{ quest_id: quest.id } : { chapter_id: view.chapter || null }", claim)
        self.assertIn("quest ? '/claim' : '/claim-all'", claim)
        self.assertRegex(claim, r"force:\s*false,\s*use_preset:\s*true")
        self.assertIn("force_choice: boundPresetId ? false : view.parts['auto-choice'].checked", claim)
        self.assertIn("!quest && { preset_only: Boolean(boundPresetId && view.parts['preset-only']?.checked) }", claim)
        self.assertIn("drop_after_claim: dropAfterClaim", claim)
        self.assertIn("'claim-drop': (view, quest) => claim(view, quest, true)", views)
        self.assertIn("'claim-all-drop': (view) => claim(view, null, true)", views)
        for key in ("quest.claim_all_drop", "quest.claim_chapter_drop", "quest.claim_drop"):
            self.assertIn(key, views)
            self.assertIn(f"'{key}'", i18n)
        message = self._function(views, "questDropMessage")
        self.assertIn("result.dropped_items", message)
        self.assertIn("result.dropped_slots", message)

    async def test_quest_choice_presets_ui_contracts(self):
        html = await self._get_text("/")
        index = IndexMarkup(html)
        views = await self._get_views_bundle()
        app = await self._get_app_bundle()
        css = await self._get_css_bundle()
        i18n = await self._get_text(I18N_JS)
        alerts, modal, tooltip = ('id="alerts-modal"', 'id="quest-presets-modal"', 'id="mc-tooltip"')
        self.assertLess(html.index(alerts), html.index(modal))
        self.assertLess(html.index(modal), html.index(tooltip))
        modal_html = html.split(modal, 1)[1].split(tooltip, 1)[0]
        for disallowed in ("proxy_url", "api_base"):
            self.assertNotIn(disallowed, modal_html)
        self.assertIn("hidden", index.elements["quest-presets-modal"][1])
        self.assertRegex(modal_html, r'role="dialog" aria-modal="true" aria-labelledby="quest-presets-title"')
        preset_ids = {
            "quest-presets-title", "qpreset-instance-badge", "qpreset-select", "btn-close-quest-presets",
            "btn-new-quest-preset", "btn-duplicate-qpreset", "btn-toggle-settings-qpreset", "qpreset-settings-drawer",
            "btn-toggle-import-qpreset", "qpreset-transfer-drawer", "qpreset-import-panel",
            "qpreset-import-file", "qpreset-import-text", "qpreset-import-merge", "qpreset-import-error",
            "btn-cancel-import-qpreset", "btn-submit-import-qpreset", "qpreset-form", "qpreset-name",
            "qpreset-policy", "qpreset-rules-wrap", "qpreset-rules", "btn-save-qpreset", "btn-bind-qpreset",
            "btn-delete-qpreset", "btn-capture-qpreset", "btn-export-qpreset", "qpreset-form-error",
            "qpreset-stat-bound", "qpreset-stat-conflicts", "qpreset-chapter", "qpreset-search",
            "qpreset-only-unbound", "qpreset-catalog-notice", "qpreset-catalog-list",
            "btn-qpreset-view-map", "btn-qpreset-view-list", "qpreset-panel-map", "qpreset-panel-list",
            "qpreset-hide-empty-chapters", "qpreset-map-chapters", "qpreset-dim-bound", "btn-qpreset-next-unbound",
            "btn-qpreset-zoom-out", "btn-qpreset-zoom-reset", "btn-qpreset-zoom-in", "btn-qpreset-fit",
            "qpreset-stage", "qpreset-viewport", "qpreset-edges", "qpreset-nodes", "qpreset-map-empty",
            "qpreset-popover", "qpreset-popover-body", "btn-close-qpreset-popover",
        }
        self.assertEqual(preset_ids - IndexMarkup(modal_html).ids, set())
        self.assertEqual(index.elements["btn-afk-quest-presets"][1]["aria-controls"], "quest-presets-modal")
        self.assertEqual(index.elements["qpreset-select"][0], "select")
        self.assertEqual(index.elements["qpreset-map-chapters"][0], "nav")
        self.assertIn("checked", index.elements["qpreset-hide-empty-chapters"][1])
        self.assertEqual(index.elements["qpreset-edges"][0], "svg")
        self.assertIn("hidden", index.elements["qpreset-popover"][1])
        self.assertRegex(modal_html, r'class="mc-qpreset-view-tabs" role="tablist"')
        for mode in ("map", "list"):
            tab = index.elements[f"btn-qpreset-view-{mode}"][1]
            panel = index.elements[f"qpreset-panel-{mode}"][1]
            self.assertEqual(tab["aria-controls"], f"qpreset-panel-{mode}")
            self.assertEqual(tab["aria-selected"], "true" if mode == "map" else "false")
            self.assertEqual(panel["role"], "tabpanel")
            self.assertEqual("hidden" in panel, mode == "list")
        for toggle, drawer in (("settings", "settings"), ("import", "transfer")):
            attrs = index.elements[f"btn-toggle-{toggle}-qpreset"][1]
            self.assertEqual(attrs["aria-controls"], f"qpreset-{drawer}-drawer")
            self.assertEqual(attrs["aria-expanded"], "false")
            self.assertIn("hidden", index.elements[f"qpreset-{drawer}-drawer"][1])
        self.assertEqual(index.elements["qpreset-import-file"][1]["accept"], ".json,application/json")
        self.assertEqual(index.elements["qpreset-name"][1]["maxlength"], "64")
        self.assertIn("required", index.elements["qpreset-name"][1])

        bar = views.split("const questPresetBar = `", 1)[1].split("`;", 1)[0]
        self.assertIn('class="mc-qpreset-bar"', bar)
        for shell in ("questsShell", "quests2dShell"):
            markup = views.split(f"const {shell} = `", 1)[1].split("`;", 1)[0]
            self.assertRegex(markup, r'</div>\s*\$\{questPresetBar\}\s*<div data-part="progress">')
            self.assertIn('<label data-part="auto-choice-wrap"><input type="checkbox" data-part="auto-choice"', markup)
        for part in ("preset-select", "preset-policy", "preset-only", "record-preset"):
            self.assertIn(f'data-part="{part}"', bar)
        self.assertIn('data-action="manage-presets"', bar)
        self.assertIn("renderQuestPresetBar(view)", self._function(views, "renderQuestSummary"))
        self.assertIn("appState.views?.handleEscape?.()", app)
        self.assertIn("closePresetEditor(false)", self._function(views, "onInstanceChanged"))
        self.assertIn("app.applyDom?.(editor.root)", self._function(views, "onLangChanged"))
        self.assertIn("attachItemTooltips(controls.root)", self._function(views, "setupPresetEditor"))
        self.assertIn("setupQuestCanvas(map,", self._function(views, "setupPresetEditor"))
        self.assertIn("renderQuestGraph(map, chapter)", self._function(views, "renderPresetMap"))
        self.assertIn("sameChapter", self._function(views, "renderQuestGraph"))
        snapshot = self._function(views, "refreshPresetMap")
        self.assertIn("preset_id: editor.selected", snapshot)
        self.assertNotRegex(snapshot, r"\b(offset|limit)\b")
        escape = self._function(views, "handleEscape")
        self.assertLess(escape.index("closePresetPopover"), escape.index("setPresetDrawer"))
        self.assertLess(escape.index("setPresetDrawer"), escape.index("closePresetEditor"))
        self.assertIn("'preset-locate'", self._function(views, "presetCatalogCard"))
        self.assertIn("setPresetView('map', chapter, { id })", self._function(views, "setupPresetEditor"))
        for action in ("bindQuestPreset", "capturePreset"):
            self.assertIn("app.apiMutateWithPin(", self._function(views, action))
        for action in ("savePreset", "deletePreset", "duplicatePreset", "editPresetEntry", "importPreset", "exportPreset"):
            self.assertIn("app.apiFetch(", self._function(views, action))
        self.assertIn("instance_id: instanceId", self._function(views, "editPresetEntry"))
        self.assertIn("error.data?.code === 'preset_conflict'", self._function(views, "write"))
        self.assertIn("error.data?.code === 'no_preset'", self._function(views, "write"))
        overlay = re.search(r"#quest-presets-modal\s*\{([^}]+)}", css)[1]
        self.assertRegex(overlay, r"z-index:\s*89;")
        self.assertRegex(overlay, r"padding:\s*0;")
        shell = re.search(r"\.mc-modal\.mc-modal-qpresets\s*\{([^}]+)}", css)[1]
        self.assertRegex(shell, r"width:\s*100vw;")
        self.assertRegex(shell, r"height:\s*100vh;\s*height:\s*100dvh;")
        for selector in (
            ".mc-qpreset-bar", ".mc-qpreset-select", ".mc-qpreset-topbar", ".mc-qpreset-drawer",
            ".mc-qpreset-chapters-rail", ".mc-qpreset-map-hud", ".mc-qpreset-list-panel",
            ".mc-choice-btn.is-preset", ".mc-q2d-node.is-landmark", "#qpreset-stage.is-dim-bound",
            'html[data-theme="classic"] .mc-modal-qpresets',
            *[f".is-choice-{state}" for state in ("unbound", "bound", "partial", "rule", "conflict")],
        ):
            self.assertIn(selector, css)
        self.assertRegex(css, r"\.mc-qpreset-popover\s*\{\s*z-index:\s*6;")
        self.assertRegex(css, r"\.mc-qpreset-chosen-mini :is\([^)]+\)\s*\{\s*"
                             r"width:\s*16px;\s*height:\s*16px;\s*image-rendering:\s*pixelated;")
        decoration = self._function(views, "decoratePresetNode")
        self.assertIn("mini.append(icon(item))", decoration)
        self.assertIn("items.set(node,", self._function(views, "questNode"))

        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is required to exercise the preset workbench")
        methods = {
            "claim": "view, quest, dropAfterClaim = false",
            "questClaimMessage": "result, quest, dropAfterClaim",
            "questDropMessage": "result",
            "chooseQuestReward": "view, body",
            "explicitPresetChoice": "reward",
            "presetNodeChoice": "quest",
            "questEntries": "chapter",
            "chapterNeedsChoice": "chapter",
            "preferredMapChapter": "chapters",
            "nextChoiceInChapter": "map",
            "presetPopoverPosition": "anchor, frame, width, height",
            "duplicatePreset": "",
        }
        source = "\n".join(
            f"function {name}({args}) {{\n{self._function(views, name)}}}" for name, args in methods.items()
        )
        script = "const window = {};\n" + i18n + "\n" + source + """
            const assert = require('node:assert/strict');
            const { t, setLang } = window.MccI18n;
            const writes = [];
            const write = (view, path, body, message, options) => writes.push({ path, body, message, options });
            const questBinding = { id: 'starter' };
            const editor = { selected: 'starter', openPopover: { id: 'partial' } };
            const requests = [];
            const original = { name: 'a'.repeat(56) + '🌟 Extra', unmatched_policy: 'rule',
                rules: ['copper'], entries: { foo: { selection: 0 } } };
            const app = {
                apiFetch: async (url, options) => {
                    requests.push({ url, options });
                    return { preset: options ? { id: 'copy', ...options.body } : original };
                },
                showToast() {},
            };
            const gtnhState = { questBinding, editor, app };
            let listRefreshes = 0;
            let previewRefreshes = 0;
            const loadPresetList = () => listRefreshes++;
            const refreshPresetPreview = () => previewRefreshes++;
            const view = { chapter: 'steam', parts: {
                'auto-choice': { checked: true },
                'preset-only': { checked: true },
                'record-preset': { checked: true },
            } };
            claim(view, null, true);
            assert.deepEqual(writes[0].body, {
                chapter_id: 'steam', force: false, use_preset: true, force_choice: false,
                preset_only: true, drop_after_claim: true,
            });
            assert.equal(writes[0].path, '/claim-all');
            assert.equal(writes[0].message({ claimed_ids: ['q1'], preset_applied_count: 2,
                skipped_unmatched_count: 3, skipped_conflict_count: 1, dropped_items: 8, dropped_slots: 1 }),
                'Claimed 1 quest(s) · 2 preset choices applied · 3 unmatched skipped · 1 conflicts skipped · dropped 8 item(s) (1 stack(s))');
            assert.equal(writes[0].message({ claimed_ids: [], skipped_unmatched_count: 2 }),
                'No eligible quests claimed (2 unmatched skipped)');
            setLang('zh-CN');
            assert.equal(writes[0].message({ claimed_ids: [], skipped_conflict_count: 1 }),
                '没有领取到符合条件的任务奖励 (已跳过 1 项冲突任务)');
            setLang('en');
            claim(view, { id: 'q1' });
            assert.equal(writes[1].path, '/claim');
            assert.deepEqual(writes[1].body, {
                quest_id: 'q1', force: false, use_preset: true, force_choice: false, drop_after_claim: false,
            });
            const choice = { quest_id: 'q1', reward_id: 2, selection: 0 };
            chooseQuestReward(view, choice);
            assert.equal(writes[2].path, '/choice');
            assert.deepEqual(writes[2].body, { ...choice, record_to_preset: true });
            const recorded = { recorded_to_preset: 'starter' };
            assert.equal(writes[2].message(recorded), 'Choice selected and saved to the preset.');
            writes[2].options.after(recorded);
            assert.equal(listRefreshes, 1);
            assert.equal(previewRefreshes, 1);
            questBinding.id = null;
            claim(view, null);
            assert.equal(writes[3].body.preset_only, false);
            assert.equal(writes[3].body.force_choice, true);
            chooseQuestReward(view, choice);
            assert.equal(writes[4].body.record_to_preset, false);

            const array = (items) => Array.isArray(items) ? items : [];
            const occupied = (item) => item && !item.empty;
            const tin = { name: 'Tin' }, copper = { name: 'Copper' };
            const reward = (status, selection = null) => ({
                reward_id: 'bq_standard:choice', preset_status: status, preset_selection: selection,
                choices: [tin, copper],
            });
            const node = (...rewards) => presetNodeChoice({ rewards });
            assert.equal(node({ reward_id: 'bq_standard:item' }), null);
            const bound = node(reward('exact', 0), reward('relocated', 1));
            assert.equal(bound.state, 'bound');
            assert.deepEqual(bound.picked, [tin, copper]);
            const partial = node(reward('exact', 0), reward('rule', 1));
            assert.equal(partial.state, 'partial');
            assert.equal(partial.bound, 1);
            assert.deepEqual(partial.picked, [tin]);
            const fallback = node(reward('unmatched'), reward('first', 1));
            assert.equal(fallback.state, 'rule');
            assert.deepEqual(fallback.fallback, [copper]);
            const unbound = node(reward('unmatched'));
            assert.equal(unbound.state, 'unbound');
            const conflict = node(reward('exact', 0), reward('conflict'));
            assert.equal(conflict.state, 'conflict');
            const map = { canvas: { nodes: new Map([
                ['landmark', { choice: null }], ['unbound', { choice: unbound }],
                ['partial', { choice: partial }], ['bound', { choice: bound }],
            ]) } };
            assert.equal(nextChoiceInChapter(map), 'unbound');
            assert.equal(preferredMapChapter([
                { id: 'layout', choice_quest_count: 0, bound_count: 0, entries: [{}] },
                { id: 'finished', choice_quest_count: 2, bound_count: 2 },
                { id: 'broken', choice_quest_count: 1, bound_count: 1, conflict_count: 1 },
                { id: 'unfinished', choice_quest_count: 1, bound_count: 0 },
            ]), 'broken');

            const frame = { left: 100, top: 80, right: 600, bottom: 530 };
            const place = (left, top, width = 200) => presetPopoverPosition(
                { left, top, right: left + 40, bottom: top + 30 }, frame, width, 120,
            );
            assert.deepEqual(place(120, 160), { left: 170, top: 160 });
            assert.deepEqual(place(550, 500), { left: 340, top: 402 });
            assert.deepEqual(place(290, 100, 380), { left: 120, top: 140 });
            assert.deepEqual(place(290, 495, 380), { left: 120, top: 365 });

            const PRESET_API = '/api/quest-choice-presets';
            const presetUrl = (id) => PRESET_API + '/' + id;
            let action;
            const runPresetAction = (cb) => { action = cb(() => true, () => true); };
            const rememberPreset = () => {};
            const selectEditorPreset = (id) => { editor.selected = id; };
            (async () => {
                duplicatePreset();
                await action;
                assert.equal(editor.selected, 'copy');
                assert.deepEqual(requests, [
                    { url: presetUrl('starter'), options: undefined },
                    { url: PRESET_API, options: { method: 'POST', body: {
                        ...original, name: 'a'.repeat(56) + ' (Copy)',
                    } } },
                ]);
                setLang('zh-CN');
                duplicatePreset();
                await action;
                assert.ok(requests.at(-1).options.body.name.endsWith('（副本）'));
                assert.ok(requests.at(-1).options.body.name.length <= 64);
            })().catch((error) => { console.error(error); process.exitCode = 1; });
        """
        result = subprocess.run([node, "-"], input=script, text=True, capture_output=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_vending_drop_and_auto_buy_contracts(self):
        views = await self._get_views_bundle()
        i18n = await self._get_text(I18N_JS)
        css = await self._get_css_bundle()
        self.assertIn('class="mc-subpanel mc-autobuy-panel"', views)
        self.assertIn('class="mc-subpanel mc-vm-hud"', views)
        self.assertIn('class="mc-vm-subtabs"', views)
        self.assertIn('data-action="toggle-coords"', views)
        self.assertIn('data-action="toggle-coins"', views)
        for selector in (
            r"\.mc-autobuy-panel\s*\{",
            r"\.mc-trade-controls \.is-subscribed\s*\{",
            r"\.mc-vm-hud\s*\{",
            r"\.mc-vm-coords-drawer\s*\{",
            r"\.mc-vm-coin-bar\s*\{",
            r"\.mc-vm-subtabs\s*\{",
            r"\.mc-vm-subtab\.is-active\s*\{",
            r"\.mc-vm-autobuy-layout\s*\{",
        ):
            self.assertRegex(css, selector)
        self.assertIn('data-action="drop-output" data-write data-i18n="vm.output_drop"', views)
        self.assertIn("'drop-output': (view) => void write(view, '/drop'", views)
        buy = self._function(views, "buyTrade")
        self.assertRegex(buy, r"write\(\s*view,\s*'/buy'")
        self.assertIn("drop_output: dropOutput", buy)
        self.assertIn("auto_collect: !dropOutput", buy)
        self.assertIn("'buy-drop': (view, card) => buyTrade(view, card, true)", views)
        self.assertRegex(self._function(views, "saveAutoBuy"), r"write\(\s*view,\s*'/auto-buy'")
        self.assertRegex(self._function(views, "runAutoBuy"), r"write\(\s*view,\s*'/auto-buy/run'")
        self.assertIn("targets", self._function(views, "changeAutoTargets"))
        self.assertIn("data.auto_buy?.next_check_at", self._function(views, "renderVendingClock"))
        setup = self._function(views, "setupAutoBuy")
        self.assertRegex(setup, r"(?s)setInterval\(\(\) => \{.*renderVendingClock\(view\);\s*\}, 1000\);")
        self.assertNotIn("apiFetch", setup)
        # Ensure old colloquial Chinese slang has been replaced with concise tool-grade copy.
        for slang in ("蹲点守货中", "正在扫货", "买完顺手扔了", "买完直接扔地上", "还没跑过呢", "最近战绩", "出货口里有东西没拿"):
            self.assertNotIn(slang, views)
            self.assertNotIn(slang, i18n)

    async def test_i18n_dictionary_parity_and_runtime_behavior(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is required to test i18n.js")
        i18n = await self._get_text(I18N_JS)
        script = """
            const assert = require('node:assert/strict');
            const store = new Map();
            const listeners = [];
            globalThis.window = {
                localStorage: {
                    getItem: (k) => store.has(k) ? store.get(k) : null,
                    setItem: (k, v) => store.set(k, String(v)),
                },
            };
            globalThis.document = {
                documentElement: { lang: 'en' },
                title: '',
                querySelectorAll: () => [],
            };
        """ + i18n + """
            const api = window.MccI18n;
            assert.ok(api, 'MccI18n must be attached to window');
            assert.equal(api.getLang(), 'en');
            const enKeys = Object.keys(api.MESSAGES.en).sort();
            const zhKeys = Object.keys(api.MESSAGES['zh-CN']).sort();
            assert.deepEqual(enKeys, zhKeys);
            assert.ok(enKeys.length >= 200);
            assert.equal(api.t('sidebar.online_count', { count: 3 }), '3 Online');
            assert.equal(api.itemName({ name_en: 'Copper Ingot', name_zh: '铜锭', name: '铜锭' }), 'Copper Ingot');
            assert.equal(api.currencyLabel('smith'), 'Smith Coin');
            assert.equal(api.categoryLabel('raw'), 'Ores & Materials');
            api.onChange((lang) => listeners.push(lang));
            assert.equal(api.toggleLang(), 'zh-CN');
            assert.equal(store.get('mcc_web_lang'), 'zh-CN');
            assert.deepEqual(listeners, ['zh-CN']);
            assert.equal(api.t('sidebar.online_count', { count: 3 }), '3 在线');
            assert.equal(api.itemName({ name_en: 'Copper Ingot', name_zh: '铜锭', name: '铜锭' }), '铜锭');
            assert.equal(api.currencyLabel('smith'), '铁匠币');
            assert.equal(api.categoryLabel('raw'), '原矿 / 材料');
            assert.equal(api.toggleLang(), 'en');
            assert.equal(api.getLang(), 'en');
        """
        result = subprocess.run([node, "-"], input=script, encoding="utf-8", capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_edit_instance_modal_and_patch_contracts(self):
        html = await self._get_text("/")
        app = await self._get_app_bundle()
        css = await self._get_css_bundle()
        index = IndexMarkup(html)
        for element_id in (
            "edit-instance-modal", "edit-instance-form", "edit-inst-name", "edit-inst-host",
            "edit-inst-port", "edit-inst-account-type", "edit-inst-login", "edit-inst-password",
            "edit-inst-auth-url", "edit-inst-new-pin", "edit-inst-clear-pin",
            "edit-inst-reset-vending", "edit-inst-reconnect", "btn-submit-edit-instance",
        ):
            self.assertIn(element_id, index.ids)
        self.assertRegex(css, r"\.mc-edit-options\s*\{")
        roster = self._function(app, "rosterCard")
        self.assertIn("mc-roster-edit", roster)
        self.assertIn("openEditInstance(instance)", roster)
        save_edit = self._function(app, "saveEditInstance")
        self.assertIn("mutateWithPin('PATCH', instanceUrl(id), body, id)", save_edit)
        self.assertIn("reset_vending_on_server_change", save_edit)
        self.assertIn("case 'instance_updated':", self._function(app, "handleWsMessage"))

    async def test_brand_logo_and_about_contributors_modal_contracts(self):
        logo = await self._get_text("/static/logo.svg")
        self.assertIn('viewBox="0 0 24 24"', logo)
        self.assertIn('shape-rendering="crispEdges"', logo)

        html = await self._get_text("/")
        index = IndexMarkup(html)
        self.assertIn("<title>MCC-web", html)
        self.assertRegex(html, r'<link rel="icon" type="image/svg\+xml" href="/static/logo\.svg(?:\?v=[0-9a-f]+)?">')
        for element_id in (
            "btn-brand-about",
            "btn-open-about",
            "drawer-btn-about",
            "about-modal",
            "btn-close-about",
            "about-contributors-list",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, index.ids)
        self.assertIn("https://github.com/CaeliaEve/Mcc-Web", html)
        self.assertIn("https://github.com/CaeliaEve/NeoNEI-Exporter", html)
        self.assertIn("https://github.com/MCCTeam/Minecraft-Console-Client", html)

        app = await self._get_app_bundle()
        for token in (
            "openAbout",
            "closeAbout",
            "loadContributors",
            "isSafeHttpsUrl",
            "mc-contributor-chip",
            "['btn-brand-about', 'btn-open-about', 'drawer-btn-about']",
            "else if (isVisible('about-modal')) closeAbout();",
        ):
            with self.subTest(token=token):
                self.assertIn(token, app)
        self.assertNotIn("次提交", app)

        css = await self._get_css_bundle()
        for selector in (
            r"\.mc-sidebar-about\s*\{",
            r"\.mc-modal-about\s*\{",
            r"\.mc-about-banner\s*\{",
            r"\.mc-contributor-chip\s*\{",
            r"\.mc-about-credits\s*\{",
            r"\.mc-fmt-k\s*\{",
            r"\.mc-chat-link\s*\{",
        ):
            with self.subTest(selector=selector):
                self.assertRegex(css, selector)

    async def test_notifications_alerts_modal_contracts(self):
        html = await self._get_text("/")
        app = await self._get_app_bundle()
        css = await self._get_css_bundle()
        index = IndexMarkup(html)
        for element_id in (
            "btn-open-alerts", "drawer-btn-alerts", "alerts-modal", "alerts-network-badges",
            "btn-alerts-tab-channels", "btn-alerts-tab-history", "alerts-channel-list",
            "alerts-channel-form", "alert-ch-type", "alert-ch-webhook", "alert-ch-bot-token",
            "alert-ch-chat-id", "alert-ch-events", "alert-ch-keywords", "alert-ch-all-instances",
            "alerts-history-list",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, index.ids)
        # Backend-only proxy/relay config must never be editable from the frontend modal.
        alerts_markup = html.split('id="alerts-modal"', 1)[1].split('id="mc-tooltip"', 1)[0]
        self.assertNotIn("proxy_url", alerts_markup.lower())
        self.assertNotIn("api_base", alerts_markup.lower())
        # Microsoft device login modal includes MCC-web logo.
        ms_markup = html.split('id="ms-auth-modal"', 1)[1].split('id="confirm-modal"', 1)[0]
        self.assertIn('/static/logo.svg', ms_markup)
        for token in (
            "/api/notifications",
            "/api/notifications/channels",
            "openAlerts",
            "closeAlerts",
            "testAlertChannel",
            "saveAlertChannel",
        ):
            self.assertIn(token, app)
        for selector in (
            r"\.mc-modal-alerts\s*\{",
            r"\.mc-alerts-network\s*\{",
            r"\.mc-alert-card\s*\{",
            r"\.mc-alert-events-grid\s*\{",
            r"\.mc-alert-history-row\s*\{",
        ):
            self.assertRegex(css, selector)

    async def test_microsoft_auth_prompt_auto_opens_after_status_cache_and_prefills_otc(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is required to exercise Microsoft auth prompt behavior")
        html = await self._get_text("/")
        index = IndexMarkup(html)
        self.assertIn("checked", index.elements["add-inst-autostart"][1])
        roster_url = (STATIC_DIR / "js" / "app" / "roster.mjs").as_uri()
        auth_url = (STATIC_DIR / "js" / "app" / "auth.mjs").as_uri()
        format_url = (STATIC_DIR / "js" / "core" / "format.mjs").as_uri()
        api_url = (STATIC_DIR / "js" / "core" / "api.mjs").as_uri()
        script = f"""
            import assert from 'node:assert/strict';
            const fields = new Map();
            const wrapper = () => ({{ classList: {{ toggle() {{}}, contains() {{ return false; }} }} }});
            const field = (id) => {{
                if (!fields.has(id)) {{
                    const classes = new Set(id.endsWith('-modal') || id.endsWith('-banner') ? ['hidden'] : []);
                    const parent = wrapper();
                    fields.set(id, {{
                        hidden: classes.has('hidden'),
                        checked: false,
                        href: '',
                        focusCount: 0,
                        classList: {{
                            toggle(name, force) {{
                                const on = force === undefined ? !classes.has(name) : Boolean(force);
                                if (on) classes.add(name); else classes.delete(name);
                                return on;
                            }},
                            contains(name) {{ return classes.has(name); }},
                        }},
                        closest: () => parent,
                        focus() {{ this.focusCount += 1; }},
                        querySelectorAll: () => [],
                    }});
                }}
                return fields.get(id);
            }};
            globalThis.document = {{ readyState: 'loading', addEventListener() {{}}, getElementById: field }};
            globalThis.window = {{}};
            const {{ updateAddFields }} = await import({json.dumps(roster_url)});
            const {{ receiveAuthPrompt, maybeOpenMsAuthModal }} = await import({json.dumps(auth_url)});
            const {{ verificationLink }} = await import({json.dumps(format_url)});
            const {{ appState }} = await import({json.dumps(api_url)});
            assert.equal(verificationLink('https://www.microsoft.com/link', 'ABCD1234'), 'https://www.microsoft.com/link');
            assert.equal(verificationLink('https://www.microsoft.com/link?otc=ABCD1234', 'ABCD1234'), 'https://www.microsoft.com/link');
            assert.equal(verificationLink('https://evil.example/phish', 'ABCD1234'), 'https://www.microsoft.com/link');

            field('add-inst-account-type').value = 'microsoft';
            updateAddFields();
            assert.equal(field('add-inst-autostart').checked, true);
            field('add-inst-account-type').value = 'yggdrasil';
            updateAddFields();
            assert.equal(field('add-inst-autostart').checked, false);

            appState.activeId = 'ms_alt';
            const payload = {{ type: 'microsoft_device_code', url: 'https://www.microsoft.com/link', code: 'MZ8HPATF' }};
            // First seen via loadInstances/receiveStatus (autoOpen = false): caches prompt without opening modal.
            receiveAuthPrompt('ms_alt', payload, false);
            assert.equal(field('ms-auth-modal').hidden, true);
            assert.equal(field('ms-auth-link').href, 'https://www.microsoft.com/link');

            // Subsequent live WS auth_prompt (autoOpen = true) MUST still open modal because opened was false!
            receiveAuthPrompt('ms_alt', payload, true);
            assert.equal(field('ms-auth-modal').hidden, false);
            assert.equal(field('ms-auth-link').focusCount, 1);

            // Closing modal and receiving the same code again must NOT force-reopen it.
            field('ms-auth-modal').hidden = true;
            field('ms-auth-modal').classList.toggle('hidden', true);
            receiveAuthPrompt('ms_alt', payload, true);
            assert.equal(field('ms-auth-modal').hidden, true);
            assert.equal(maybeOpenMsAuthModal('ms_alt'), false);
        """
        result = subprocess.run(
            [node, "--input-type=module", "-"], input=script, encoding="utf-8", capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_v05_telemetry_container_ops_alerts_and_pwa_contracts(self):
        html = await self._get_text("/")
        app = await self._get_app_bundle()
        views = await self._get_views_bundle()
        css = await self._get_css_bundle()
        i18n = await self._get_text(I18N_JS)
        index = IndexMarkup(html)

        # PWA manifest & theme-color + silent SW registration
        self.assertRegex(html, r'<link rel="manifest" href="/static/manifest\.json(?:\?v=[0-9a-f]+)?">')
        self.assertIn('<meta name="theme-color" content="#11131a">', html)
        self.assertIn("/static/sw.js", app)
        self.assertRegex(app, r"navigator\.serviceWorker\.register\((?:'/static/sw\.js'|swUrl)\)")

        # Survival Telemetry Bar & Low-HP Safety Guard
        for element_id in (
            "telemetry-bar", "telemetry-hp-fill", "telemetry-hp-val",
            "telemetry-food-fill", "telemetry-food-val", "telemetry-xp-badge",
            "telemetry-tps-badge", "btn-telemetry-players", "telemetry-players-count",
            "telemetry-players-popover", "telemetry-players-list", "btn-telemetry-respawn",
            "afk-guard-enabled", "afk-guard-threshold", "afk-guard-action",
            "afk-guard-autorespawn", "afk-guard-low-tps",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, index.ids)
        self.assertIn("low_health_guard", app)
        self.assertIn("case 'telemetry':", app)
        self.assertIn("'/respawn'", app)
        self.assertIn("'/telemetry'", app)

        # Generic Container Inspector inside view-inventory (no extra top-level tabs)
        for token in (
            'data-part="inv-tab-backpack"', 'data-part="inv-tab-container"',
            'data-part="container-vm-warn"', 'data-part="container-grid"',
            'data-part="container-player-grid"', 'data-action="container-open"',
            'data-action="container-close"', "containerEndpoint('/open')",
            "containerEndpoint('/click')", "containerEndpoint('/close')",
            "event.shiftKey ? 1 : 0", "if (type === 'container')",
        ):
            with self.subTest(token=token):
                self.assertIn(token, views)
        self.assertIn("case 'container':", app)

        # Alerts modal Telegram Remote Control & new survival events
        for element_id in (
            "alert-ch-remote-control", "alert-ch-allowed-chats-wrap",
            "alert-ch-allowed-chats", "alert-ch-remote-note",
        ):
            self.assertIn(element_id, index.ids)
        self.assertIn("Fixed safe commands only: /status, /start, /stop, /relog, /claim", html)
        for ev_key in ("alerts.event.low_health", "alerts.event.player_died", "alerts.event.low_tps"):
            self.assertIn(f"'{ev_key}'", i18n)

        # Ops / Backup & Audit Modal placement and structure
        qpresets, ops_id, tooltip = ('id="quest-presets-modal"', 'id="ops-modal"', 'id="mc-tooltip"')
        self.assertLess(html.index(qpresets), html.index(ops_id))
        self.assertLess(html.index(ops_id), html.index(tooltip))
        for element_id in (
            "btn-open-ops", "drawer-btn-ops", "ops-modal", "btn-close-ops",
            "btn-ops-tab-backup", "btn-ops-tab-audit", "ops-panel-backup", "ops-panel-audit",
            "ops-export-secrets", "ops-export-passphrase", "btn-ops-export",
            "ops-import-form", "ops-import-file", "ops-import-text", "ops-import-passphrase",
            "ops-import-merge", "btn-ops-import", "ops-audit-action", "ops-audit-instance",
            "btn-ops-audit-refresh", "ops-audit-list",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, index.ids)
        for token in ("/api/backup/export", "/api/backup/import", "/api/audit", "openOps", "closeOps"):
            self.assertIn(token, app)

        # CSS selectors for new pixel components & dual themes
        for selector in (
            r"\.mc-telemetry-bar\s*\{",
            r"\.mc-players-popover\s*\{",
            r"\.mc-inv-subtabs\s*\{",
            r"\.mc-container-layout\s*\{",
            r"\.mc-modal-ops\s*\{",
            r"\.mc-audit-row\s*\{",
        ):
            self.assertRegex(css, selector)

    async def test_v06_ping_radar_waypoints_packet_tap_and_repeatable_quests(self):
        html = await self._get_text("/")
        app = await self._get_app_bundle()
        views = await self._get_views_bundle()
        css = await self._get_css_bundle()
        i18n = await self._get_text(I18N_JS)
        index = IndexMarkup(html)

        # 1. Version badges & modal placement invariants
        expected_ver = f"v{mcc_web.__version__}"
        self.assertIn(f'<span class="mc-badge">{expected_ver}</span>', html)
        self.assertIn(f'<span class="mc-about-tag">{expected_ver}</span>', html)
        ops_id, wp_id, ptap_id, tooltip = (
            'id="ops-modal"', 'id="waypoints-modal"', 'id="packet-tap-modal"', 'id="mc-tooltip"',
        )
        self.assertLess(html.index(ops_id), html.index(wp_id))
        self.assertLess(html.index(wp_id), html.index(ptap_id))
        self.assertLess(html.index(ptap_id), html.index(tooltip))

        # 2. Required DOM IDs for SLP Ping, Nearby Radar, Alerts nearby_player, Waypoints & Packet Tap
        required_ids = (
            "btn-top-ping", "btn-ping-instance", "drawer-btn-ping", "inst-ping-card",
            "inst-ping-badges", "inst-ping-motd", "inst-ping-players", "btn-close-inst-ping",
            "btn-test-add-server", "add-inst-ping-result", "btn-test-edit-server", "edit-inst-ping-result",
            "btn-telemetry-nearby", "telemetry-nearby-count", "telemetry-nearby-popover",
            "btn-close-nearby-popover", "telemetry-nearby-list", "telemetry-nearby-empty",
            "alert-ev-nearby-player",
            "btn-open-waypoints", "drawer-btn-waypoints", "waypoints-modal", "btn-close-waypoints",
            "waypoints-seed-bar", "waypoints-seed-value", "btn-copy-seed", "waypoints-form",
            "wp-input-label", "wp-input-category", "wp-input-note", "wp-input-dim",
            "wp-input-x", "wp-input-y", "wp-input-z", "waypoints-pos-hint", "btn-save-waypoint",
            "waypoints-filter-tabs", "btn-wp-cat-all", "btn-wp-cat-death", "btn-wp-cat-vein",
            "btn-wp-cat-machine", "btn-wp-cat-vending", "btn-wp-cat-custom", "waypoints-list",
            "btn-open-packet-tap", "drawer-btn-packet-tap", "btn-ops-open-packet-tap",
            "packet-tap-modal", "btn-close-packet-tap", "ptap-stat-rx", "ptap-stat-tx",
            "ptap-stat-skipped", "ptap-stat-buffer", "ptap-channels-bar",
            "btn-ptap-dir-all", "btn-ptap-dir-s2c", "btn-ptap-dir-c2s",
            "ptap-filter-channel", "ptap-include-skipped", "btn-ptap-refresh",
            "btn-ptap-clear", "ptap-entries-body",
        )
        for element_id in required_ids:
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, index.ids)
        self.assertEqual(index.elements["alert-ev-nearby-player"][1].get("value"), "nearby_player")

        # 3. API & WS contracts in app.js and gtnh_views.js
        for token in (
            "instanceUrl(id, '/ping')",
            "apiFetch('/api/ping', { method: 'POST', body:",
            "apiFetch('/api/network/egress')",
            "nearby_player",
            "nearby_players",
            "nearby_player_count",
            "apiMutateWithPin(instanceUrl(id, '/waypoints'), body, id)",
            "mutateWithPin('DELETE', instanceUrl(id, `/waypoints/${encodeURIComponent(wp.id)}`), {}, id)",
            "instanceUrl(id, `/packet-tap?${params}`)",
            "apiMutateWithPin(instanceUrl(id, '/packet-tap/clear'), {}, id)",
        ):
            with self.subTest(app_token=token):
                self.assertIn(token, app)

        for shell in ("questsShell", "quests2dShell"):
            markup = views.split(f"const {shell} = `", 1)[1].split("`;", 1)[0]
            self.assertIn('data-part="repeat-summary"', markup)

        # 4. Pixel CSS classes & classic-theme overrides
        for selector in (
            r"\.mc-ping-card\s*\{",
            r"\.mc-ping-inline\s*\{",
            r"\.mc-quest-repeat-badge",
            r"\.mc-nearby-popover\s*\{",
            r"\.mc-modal-waypoints\s*\{",
            r"\.mc-wp-row\s*\{",
            r"\.mc-modal-ptap\s*\{",
            r"\.mc-ptap-table\s*\{",
            r'html\[data-theme="classic"\] #btn-telemetry-nearby\.is-nearby-online\s*\{',
        ):
            with self.subTest(selector=selector):
                self.assertRegex(css, selector)

        # 5. Node runtime verification: EN/zh-CN i18n parity + repeatable quest cooldown formatting & ticking
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is required to exercise v0.6.0 i18n and quest cooldown logic")

        methods = {
            "formatQuestCooldown": "seconds",
            "questRepeatRemaining": "quest, syncedAtSec = 0, nowSec = Date.now() / 1000",
            "updateQuestRepeatBadge": "node, quest, syncedAtSec, nowSec = Date.now() / 1000",
            "renderQuestSummaryRepeat": "view, data, nowSec = Date.now() / 1000",
        }
        extracted = "\n".join(
            f"function {name}({args}) {{\n{self._function(views, name)}}}" for name, args in methods.items()
        )
        script = """
            const assert = require('node:assert/strict');
            const store = new Map();
            globalThis.window = {
                localStorage: {
                    getItem: (k) => store.has(k) ? store.get(k) : null,
                    setItem: (k, v) => store.set(k, String(v)),
                },
            };
            globalThis.document = {
                documentElement: { lang: 'en' },
                title: '',
                querySelectorAll: () => [],
            };
        """ + i18n + """
            const api = window.MccI18n;
            const enKeys = Object.keys(api.MESSAGES.en).sort();
            const zhKeys = Object.keys(api.MESSAGES['zh-CN']).sort();
            assert.deepEqual(enKeys, zhKeys);
            for (const key of [
                'ping.btn', 'ping.test_btn', 'telemetry.nearby', 'alerts.event.nearby_player',
                'alerts.mc_proxy_active', 'alerts.srv_on', 'wp.title', 'wp.seed_uncaptured',
                'ptap.title', 'ptap.stat_skipped', 'quest.repeat_ready', 'quest.repeat_cooldown',
                'quest.repeat_summary',
            ]) {
                assert.ok(Object.prototype.hasOwnProperty.call(api.MESSAGES.en, key), `Missing EN key: ${key}`);
                assert.ok(Object.prototype.hasOwnProperty.call(api.MESSAGES['zh-CN'], key), `Missing ZH key: ${key}`);
            }
            const t = (key, params) => api.t(key, params);
            const visible = (node, show) => { node.hidden = !show; };
            const badge = (node, text, tone = '') => {
                node.className = `mc-badge${tone ? ` is-${tone}` : ''}`;
                node.textContent = text;
                visible(node, Boolean(text));
                return node;
            };
            const makeNode = () => {
                const classes = new Set();
                return {
                    className: '',
                    textContent: '',
                    hidden: false,
                    title: '',
                    dataset: {},
                    classList: { add: (c) => classes.add(c) },
                    removeAttribute(attr) { if (attr === 'title') this.title = ''; },
                };
            };
        """ + extracted + """
            assert.equal(formatQuestCooldown(45), '45s');
            assert.equal(formatQuestCooldown(720), '12m');
            assert.equal(formatQuestCooldown(735), '12m 15s');
            assert.equal(formatQuestCooldown(8100), '2h 15m');
            assert.equal(formatQuestCooldown(90000), '1d 1h');

            assert.equal(questRepeatRemaining({ repeatable: false }, 1000, 1005), null);
            assert.equal(questRepeatRemaining({ repeatable: true, repeat_cooldown_seconds: 0 }, 1000, 1005), 0);
            assert.equal(questRepeatRemaining({ repeatable: true, next_claim_at: 2050 }, 2000, 2005), 45);
            assert.equal(questRepeatRemaining({ repeatable: true, repeat_cooldown_seconds: 60 }, 1000, 1018), 42);

            const node = makeNode();
            const quest = { repeatable: true, repeat_cooldown_seconds: 8100 };
            updateQuestRepeatBadge(node, quest, 1000, 1000);
            assert.equal(node.textContent, 'Cooldown · 2h 15m');
            assert.equal(node.className, 'mc-badge is-gold');
            updateQuestRepeatBadge(node, quest, 1000, 9105);
            assert.equal(node.textContent, 'Repeatable · Ready');
            assert.equal(node.className, 'mc-badge is-emerald');

            api.toggleLang();
            updateQuestRepeatBadge(node, { repeatable: true, repeat_cooldown_seconds: 0 }, 1000, 1000);
            assert.equal(node.textContent, '可重复 · 可领');
            api.toggleLang();

            const summaryPart = makeNode();
            const view = { parts: { 'repeat-summary': summaryPart }, dataSyncedAtSec: 5000, liveSyncedAtSec: 5000, live: {} };
            renderQuestSummaryRepeat(view, { repeatable_cooldown_count: 0, next_repeat_ready_in: null }, 5000);
            assert.equal(summaryPart.hidden, true);

            renderQuestSummaryRepeat(view, { repeatable_cooldown_count: 2, next_repeat_ready_in: 720 }, 5000);
            assert.equal(summaryPart.hidden, false);
            assert.equal(summaryPart.textContent, 'Next repeat: 12m');
            assert.equal(summaryPart.className, 'mc-badge is-gold');

            renderQuestSummaryRepeat(view, { repeatable_cooldown_count: 2, next_repeat_ready_in: 720 }, 5800);
            assert.equal(summaryPart.textContent, 'Repeat ready');
            assert.equal(summaryPart.className, 'mc-badge is-emerald');
        """
        result = subprocess.run([node, "-"], input=script, encoding="utf-8", capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_v07_phase2_observatory_and_lazy_ws_contracts(self):
        html = await self._get_text("/")
        app = await self._get_app_bundle()
        views = await self._get_views_bundle()
        css = await self._get_css_bundle()
        i18n = await self._get_text(I18N_JS)
        index = IndexMarkup(html)

        for element_id in (
            "telemetry-astro-badge", "telemetry-astro-popover", "telemetry-astro-title",
            "btn-close-astro-popover", "telemetry-astro-details", "telemetry-astro-empty",
            "alert-ev-moon-phase", "alert-ch-moon-lead-wrap", "alert-ch-moon-lead",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, index.ids)
        self.assertEqual(index.elements["alert-ev-moon-phase"][1].get("value"), "moon_phase")
        self.assertEqual(index.elements["alert-ch-moon-lead"][1].get("min"), "1")
        self.assertEqual(index.elements["alert-ch-moon-lead"][1].get("max"), "60")

        for token in (
            "status.probing_slp", "status.authenticating", "status.reconnecting",
            "action: 'subscribe_view'", "type === 'fleet_digest'", "case 'inventory_summary':",
            "setAstroPopover", "receiveFleetDigest", "moon_lead_minutes",
        ):
            with self.subTest(app_token=token):
                self.assertIn(token, app)
        self.assertIn("if (type === 'inventory_summary')", views)

        for selector in (r"\.mc-astro-badge\s*\{", r"\.mc-astro-popover\s*\{", r"\.mc-astro-row\s*\{"):
            self.assertRegex(css, selector)
        for key in (
            "status.probing_slp", "status.authenticating", "status.reconnecting",
            "telemetry.astro_title", "telemetry.astro_frozen", "telemetry.moon.full_moon",
            "telemetry.moon.new_moon", "alerts.event.moon_phase", "alerts.moon_lead",
        ):
            self.assertIn(f"'{key}'", i18n)

    async def test_v07_phase3_mobile_touch_contracts(self):
        html = await self._get_text("/")
        app = await self._get_app_bundle()
        views = await self._get_views_bundle()
        css = await self._get_css_bundle()
        i18n = await self._get_text(I18N_JS)
        index = IndexMarkup(html)

        self.assertIn("viewport-fit=cover", html)
        self.assertIn('name="apple-mobile-web-app-capable"', html)
        self.assertIn('name="mobile-web-app-capable"', html)

        for element_id in (
            "btn-tablet-rail-toggle",
            "mobile-quests-switch",
            "btn-mobile-quests-1d",
            "btn-mobile-quests-2d",
            "mobile-bottom-nav",
            "mnav-slot-0",
            "mnav-slot-1",
            "mnav-slot-2",
            "mnav-slot-3",
            "mnav-slot-4",
            "touch-action-sheet",
            "touch-action-title",
            "touch-action-list",
            "btn-close-touch-action",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, index.elements)

        for css_token in (
            "min-width: 1180.02px",
            "(min-width: 768px) and (max-width: 1180px)",
            "(min-width: 640px) and (max-width: 767.98px)",
            "max-width: 639.98px",
            "env(safe-area-inset-bottom)",
            "env(safe-area-inset-top)",
            "touch-action: manipulation",
            "touch-action: none",
            ".mc-bottom-nav",
            ".mc-slot.is-touch-source",
            ".mc-q2d-fab",
            '.mc-q2d-inspector[data-snap="half"]',
            ".mc-touch-sheet",
            "scroll-snap-type: x mandatory",
            "html.is-keyboard-open",
        ):
            with self.subTest(css_token=css_token):
                self.assertIn(css_token, css)

        for js_token in ("visualViewport", "getMobileSlots", "openTouchActionSheet", "visibilitychange"):
            self.assertIn(js_token, app)
        for view_token in ("computePinchStep", "is-touch-source", "setQuestSheetSnap", "document.hidden"):
            self.assertIn(view_token, views)
        for key in (
            "nav.m_terminal", "nav.m_inventory", "nav.m_quests", "nav.m_vending",
            "nav.m_more", "touch.sheet_title", "touch.drop_one", "q2d.fab_fit",
            "q2d.fab_next", "q2d.sheet_toggle",
        ):
            self.assertIn(f"'{key}'", i18n)

    def test_v07_phase3_mobile_runtime_helpers(self):
        mobile_uri = (STATIC_DIR / "js" / "app" / "mobile.mjs").resolve().as_uri()
        canvas_uri = (STATIC_DIR / "js" / "gtnh" / "canvas2d.mjs").resolve().as_uri()
        quests_uri = (STATIC_DIR / "js" / "gtnh" / "quests.mjs").resolve().as_uri()
        script = f"""
import assert from 'node:assert/strict';
import {{ getMobileSlots, computeKeyboardInset }} from {json.dumps(mobile_uri)};
import {{ computePinchStep }} from {json.dumps(canvas_uri)};
import {{ setQuestSheetSnap, cycleQuestSheetSnap }} from {json.dumps(quests_uri)};

const gtnhSlots = getMobileSlots('gtnh_interactive');
assert.equal(gtnhSlots.length, 5);
assert.deepEqual(gtnhSlots.map((s) => s.key), ['terminal', 'inventory', 'quests', 'vending', 'more']);

const afkSlots = getMobileSlots('afk');
assert.equal(afkSlots.length, 5);
assert.deepEqual(afkSlots.map((s) => s.key), ['terminal', 'afk', 'waypoints', 'alerts', 'more']);

assert.equal(computeKeyboardInset(844, 520, 0), 324);
assert.equal(computeKeyboardInset(844, 844, 0), 0);
assert.equal(computeKeyboardInset(844, 520, 24), 300);

// Pinch 2x around midpoint (200, 150) inside stage offset (20, 10)
const p = computePinchStep(
  {{ x: 150, y: 150 }}, {{ x: 250, y: 150 }},
  {{ x: 100, y: 150 }}, {{ x: 300, y: 150 }},
  {{ left: 20, top: 10 }}, 1.0, 0.35, 2.5
);
assert.equal(p.nextScale, 2.0);
assert.equal(p.anchorX, 180);
assert.equal(p.anchorY, 140);
assert.equal(p.dx, 0);
assert.equal(p.dy, 0);

// 3-snap quest bottom sheet state transitions
const view = {{ parts: {{ 'inspector-shell': {{ dataset: {{}} }} }}, sheetSnap: 'collapsed' }};
cycleQuestSheetSnap(view);
assert.equal(view.sheetSnap, 'half');
assert.equal(view.parts['inspector-shell'].dataset.snap, 'half');
cycleQuestSheetSnap(view);
assert.equal(view.sheetSnap, 'full');
cycleQuestSheetSnap(view);
assert.equal(view.sheetSnap, 'collapsed');
setQuestSheetSnap(view, 'invalid');
assert.equal(view.sheetSnap, 'collapsed');
console.log('OK');
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertEqual(proc.stdout.strip(), "OK")

    async def test_v07_phase4_security_governance_frontend_contracts(self):
        html = await self._get_text("/")
        app = await self._get_app_bundle()
        i18n = await self._get_text(I18N_JS)
        index = IndexMarkup(html)

        for element_id in (
            "top-role-badge",
            "auth-username",
            "auth-credentials-step",
            "auth-totp-step",
            "auth-totp-input",
            "btn-auth-totp-back",
            "btn-ops-tab-security",
            "btn-ops-tab-users",
            "ops-panel-security",
            "ops-panel-users",
            "ops-totp-badge",
            "btn-ops-totp-setup",
            "ops-totp-enable-form",
            "ops-totp-qr",
            "ops-totp-secret",
            "ops-totp-enable-password",
            "ops-totp-enable-code",
            "btn-ops-totp-enable",
            "ops-totp-recovery-box",
            "ops-totp-recovery-list",
            "ops-totp-disable-form",
            "ops-totp-disable-code",
            "btn-ops-totp-disable",
            "ops-user-create-form",
            "ops-user-username",
            "ops-user-role",
            "ops-user-password",
            "ops-user-instances",
            "ops-users-list",
            "add-inst-proxy-alias",
            "edit-inst-proxy-alias",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, index.ids)

        for token in (
            "/api/auth/me",
            "/api/auth/totp",
            "/api/auth/totp/status",
            "/api/auth/totp/setup",
            "/api/auth/totp/enable",
            "/api/auth/totp/disable",
            "/api/users",
            "DOMParser",
            "proxy_pool",
            "proxy_alias",
        ):
            with self.subTest(app_token=token):
                self.assertIn(token, app)

        for key in (
            "auth.username",
            "auth.totp_submit",
            "ops.tab_security",
            "ops.tab_users",
            "sec.totp_setup_btn",
            "sec.totp_disabled",
            "rbac.create_btn",
            "rbac.role_admin",
            "rbac.role_operator",
            "rbac.role_viewer",
            "inst.proxy_alias",
        ):
            with self.subTest(i18n_key=key):
                self.assertIn(f"'{key}'", i18n)

    async def test_ftb_server_utilities_readonly_ui_contracts(self):
        html = await self._get_text("/")
        app = await self._get_app_bundle()
        css = await self._get_css_bundle()
        i18n = await self._get_text(I18N_JS)
        index = IndexMarkup(html)

        # Modal ordering invariant: packet-tap-modal < ftb-modal < mc-tooltip
        self.assertLess(html.index('id="packet-tap-modal"'), html.index('id="ftb-modal"'))
        self.assertLess(html.index('id="ftb-modal"'), html.index('id="mc-tooltip"'))

        for element_id in (
            "btn-open-ftb",
            "drawer-btn-ftb",
            "active-bot-playtime",
            "telemetry-ftb-badge",
            "ftb-modal",
            "ftb-title",
            "ftb-instance-badge",
            "btn-close-ftb",
            "ftb-tabs",
            "btn-ftb-tab-stats",
            "btn-ftb-tab-leaderboards",
            "btn-ftb-tab-team",
            "btn-ftb-tab-claims",
            "ftb-status",
            "ftb-panel-stats",
            "ftb-stats-synced",
            "ftb-su-badge",
            "btn-ftb-refresh-stats",
            "ftb-kpi-total",
            "ftb-kpi-active",
            "ftb-kpi-afk",
            "ftb-kpi-afk-pct",
            "ftb-afk-ratio-fill",
            "ftb-stats-details",
            "ftb-panel-leaderboards",
            "ftb-lb-select",
            "ftb-lb-search",
            "btn-ftb-lb-refresh",
            "ftb-lb-tbody",
            "ftb-panel-team",
            "ftb-team-name",
            "ftb-team-state",
            "btn-ftb-team-refresh",
            "ftb-team-list",
            "ftb-panel-claims",
            "ftb-claims-quota",
            "ftb-loaded-quota",
            "ftb-claims-pos",
            "btn-ftb-claims-n",
            "btn-ftb-claims-s",
            "btn-ftb-claims-w",
            "btn-ftb-claims-e",
            "btn-ftb-claims-center",
            "btn-ftb-claims-refresh",
            "ftb-claims-grid",
            "ftb-claims-detail",
            "ftb-claims-legend",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, index.ids)

        for token in (
            "/ftb/stats",
            "/ftb/leaderboards",
            "/ftb/leaderboard",
            "/ftb/team",
            "/ftb/claims",
            "case 'ftb_stats':",
            "receiveFtbStats",
            "openFtbModal",
            "closeFtbModal",
        ):
            with self.subTest(app_token=token):
                self.assertIn(token, app)

        # Ensure strict read-only frontend: never sends mutating requests to /ftb/
        self.assertNotRegex(app, r"apiMutateWithPin\([^)]*/ftb/")

        for selector in (
            r"\.mc-ftb-pill\s*\{",
            r"\.mc-modal-ftb\s*\{",
            r"\.mc-ftb-kpi-grid\s*\{",
            r"\.mc-ftb-claims-grid\s*\{",
            r"\.mc-ftb-cell\.is-loaded::after\s*\{",
            r"\.is-su-blue\s*\{",
        ):
            with self.subTest(selector=selector):
                self.assertRegex(css, selector)

        for key in (
            "sidebar.ftb",
            "sidebar.playtime",
            "ftb.title",
            "ftb.readonly_badge",
            "ftb.tab_stats",
            "ftb.tab_leaderboards",
            "ftb.tab_team",
            "ftb.tab_claims",
            "ftb.kpi_total",
            "ftb.kpi_active",
            "ftb.kpi_afk",
            "ftb.kpi_afk_pct",
            "ftb.quota_claimed",
            "ftb.quota_loaded",
        ):
            with self.subTest(i18n_key=key):
                self.assertIn(f"'{key}'", i18n)

        node = shutil.which("node")
        if node is not None:
            ftb_uri = (STATIC_DIR / "js" / "app" / "ftb.mjs").resolve().as_uri()
            script = f"""
import assert from 'node:assert/strict';
import {{ formatPlaytime, formatPlaytimeCompact }} from {json.dumps(ftb_uri)};
assert.equal(formatPlaytime(null), '—');
assert.equal(formatPlaytime(45), '45s');
assert.equal(formatPlaytime(125), '2m 5s');
assert.equal(formatPlaytime(3665), '1h 1m');
assert.equal(formatPlaytime(90060), '1d 1h 1m');
assert.equal(formatPlaytimeCompact(90060), '1d 1h');
assert.equal(formatPlaytimeCompact(3665), '1h 1m');
console.log('OK');
"""
            proc = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertEqual(proc.stdout.strip(), "OK")

    async def test_roster_real_player_head_avatar_contracts(self):
        app = await self._get_app_bundle()
        css = await self._get_css_bundle()

        for token in ("instanceAvatarUrl", "instanceAvatar", "avatarLoadStates", "/avatar"):
            with self.subTest(app_token=token):
                self.assertIn(token, app)

        for selector in (
            r"\.mc-avatar\s*\{",
            r"\.mc-avatar\s*>\s*img\.mc-roster-avatar\s*\{",
            r"\.mc-avatar\s*>\s*img\.mc-roster-avatar\.is-loading\s*\{",
        ):
            with self.subTest(selector=selector):
                self.assertRegex(css, selector)

        node = shutil.which("node")
        if node is not None:
            roster_uri = (STATIC_DIR / "js" / "app" / "roster.mjs").resolve().as_uri()
            script = f"""
import assert from 'node:assert/strict';
import {{ instanceAvatarUrl }} from {json.dumps(roster_uri)};
assert.equal(instanceAvatarUrl({{ id: 'off1', account_type: 'offline', player: 'Steve' }}), null);
const ms1 = instanceAvatarUrl({{ id: 'ms1', account_type: 'microsoft', player: 'CaeliaEve', player_uuid: 'aaaa' }});
const ms2 = instanceAvatarUrl({{ id: 'ms1', account_type: 'microsoft', player: 'CaeliaEve', player_uuid: 'bbbb' }});
assert.match(ms1, /^\\/api\\/instances\\/ms1\\/avatar\\?v=[0-9a-f]{{8}}$/);
assert.notEqual(ms1, ms2);
const ygg = instanceAvatarUrl({{ id: 'y1', account_type: 'yggdrasil', player: 'Alex', auth_server_url: 'https://littleskin.cn/api/yggdrasil' }});
assert.match(ygg, /^\\/api\\/instances\\/y1\\/avatar\\?v=[0-9a-f]{{8}}$/);
console.log('OK');
"""
            proc = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertEqual(proc.stdout.strip(), "OK")
