"""Tests for the Minecraft pixel UI served by the aiohttp application."""

import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.instances import MultiInstanceManager
from mcc_web.server import create_app

CSS = "/static/mc-theme.css"
APP_JS = "/static/app.js"
VIEWS_JS = "/static/gtnh_views.js"
GTNH_VIEWS = {"inventory", "quests", "quests-2d", "vending"}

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
        self.stylesheets = set()
        self.scripts = set()
        self.feed(html)
        self.close()

    @property
    def ids(self):
        return self.elements.keys()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html":
            self.root = attrs
        if "id" in attrs:
            self.elements[attrs["id"]] = (tag, attrs)
        if tag == "link" and "stylesheet" in (attrs.get("rel") or "").split():
            self.stylesheets.add(attrs.get("href"))
        if tag == "script":
            self.scripts.add(attrs.get("src"))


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
                self.assertEqual(response.content_type, content_type, path)
            return await response.text(encoding="utf-8")

    def _function(self, source, name):
        match = re.search(rf"(?ms)^( +)(?:async )?function {name}\([^\n]*\) \{{\n(.*?)^\1\}}", source)
        self.assertIsNotNone(match, name)
        return match[2]

    async def test_index_serves_dual_theme_pixel_ui(self):
        html = await self._get_text("/", content_type="text/html")
        index = IndexMarkup(html)
        self.assertEqual(index.root.get("lang"), "zh-CN")
        self.assertEqual(index.root.get("data-theme"), "dark")
        self.assertIn(CSS, index.stylesheets)
        self.assertEqual({APP_JS, VIEWS_JS} - index.scripts, set())
        self.assertTrue(all(src and src.startswith("/static/") for src in index.stylesheets | index.scripts))
        for legacy in ("spatial-radar-card", "device-keeper-card"):
            self.assertNotIn(legacy, html)
        required_ids = {
            "console-box", "btn-mode-afk", "btn-mode-gtnh", "btn-theme-toggle",
            "view-afk", "view-inventory", "view-quests", "view-vending", "mc-tooltip",
        }
        self.assertEqual(required_ids - index.ids, set())

    async def test_theme_stylesheet_defines_both_themes_and_pixel_styles(self):
        css = await self._get_text(CSS)
        for theme in ("dark", "classic"):
            self.assertRegex(css, rf'html\[data-theme="{theme}"\]\s*\{{')
        for selector in (".mc-tooltip", ".mc-xp-bar", ".mc-slot", ".mc-c-a"):
            self.assertRegex(css, rf"(?m)^\s*{re.escape(selector)}\s*\{{")
        self.assertRegex(css, r"\bimage-rendering\s*:\s*pixelated\b")

    async def test_add_instance_modal_uses_generic_defaults_and_pixel_layout(self):
        html = await self._get_text("/")
        app = await self._get_text(APP_JS)
        css = await self._get_text(CSS)
        for source in (html, app):
            self.assertNotIn("btn-preset-server", source.lower())

        for name in ("mc-modal-instance", "mc-form-section", "mc-segment-group", "mc-mode-cards", "mc-modal-footer"):
            self.assertRegex(html, rf'class="[^"]*\b{name}\b')
            self.assertRegex(css, rf"\.{name}\b")
        self.assertEqual(len(re.findall(r'class="mc-subpanel mc-form-section"', html)), 3)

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
        app = (await self._get_text(APP_JS)).replace(
            "\n})();", "\n  globalThis.addForm = { updateAddFields, addInstance };\n})();",
        )
        script = """
            const assert = require('node:assert/strict');
            const fields = new Map();
            const wrapper = () => ({ classList: { toggle() {} } });
            const field = (id) => {
                if (!fields.has(id)) {
                    const parent = wrapper();
                    fields.set(id, { ...wrapper(), closest: () => parent, focus() {}, querySelectorAll: () => [] });
                }
                return fields.get(id);
            };
            const document = { readyState: 'loading', addEventListener() {}, getElementById: field };
            const window = {};
            const form = field('add-instance-form');
            const changes = { name: 'Test bot', host: 'mc.example.com', login: 'Alex', account_password: 'test-password' };
            globalThis.FormData = class {
                constructor(element) { assert.equal(element, form); }
                get(key) {
                    if (key === 'account_type') return field('add-inst-account-type').value;
                    if (key === 'mode') return 'afk';
                    return changes[key] ?? null;
                }
                has(key) { return this.get(key) !== null; }
            };
            const requests = [];
            globalThis.fetch = async (url, options) => {
                assert.equal(url, '/api/instances');
                requests.push(JSON.parse(options.body));
                return { ok: false, status: 400, text: async () => '{"error":"test response"}' };
            };
        """ + app + """
            void (async () => {
                const { updateAddFields, addInstance } = globalThis.addForm;
                const login = field('add-inst-login');
                const credentials = [field('add-inst-password'), field('add-inst-auth-url')];
                for (const account of ['microsoft', 'yggdrasil', 'offline']) {
                    field('add-inst-account-type').value = account;
                    updateAddFields();
                    assert.equal(login.required, account !== 'microsoft');
                    for (const input of credentials) {
                        assert.equal(input.required, account === 'yggdrasil');
                        assert.equal(input.disabled, account !== 'yggdrasil');
                        assert.equal(input.closest().hidden, account !== 'yggdrasil');
                    }
                    const before = requests.length;
                    if (account === 'yggdrasil') {
                        for (const value of ['', 'ftp://skin.example.com/api/yggdrasil']) {
                            changes.auth_url = value;
                            await addInstance();
                            assert.equal(requests.length, before);
                            assert.match(field('add-instance-error').textContent, /https:/);
                        }
                    }
                    changes.auth_url = ' https://skin.example.com/api/yggdrasil ';
                    await addInstance();
                    assert.equal(requests.length, before + 1);
                    assert.equal(requests.at(-1).account_type, account);
                    assert.equal(requests.at(-1).auth_server_url,
                        account === 'yggdrasil' ? changes.auth_url.trim() : undefined);
                    assert.equal(requests.at(-1).password, account === 'yggdrasil' ? changes.account_password : undefined);
                }
            })().catch((error) => { console.error(error); process.exitCode = 1; });
        """
        result = subprocess.run([node, "-"], input=script, encoding="utf-8", capture_output=True, timeout=10)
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

        app = await self._get_text(APP_JS)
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
        css = await self._get_text(CSS)
        app = await self._get_text(APP_JS)
        views = await self._get_text(VIEWS_JS)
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
        app = await self._get_text(APP_JS)
        views = await self._get_text(VIEWS_JS)
        self.assertRegex(app, r"`/api/instances/\$\{[^}]+\}\$\{suffix\}`")
        for endpoint in ("/mode", "/afk", "/block/interact"):
            self.assertRegex(app, rf"""instanceUrl\(\s*[^,]+,\s*(['"]){re.escape(endpoint)}\1\s*\)""")

        # UI tab keys can share an API resource, while retaining separate panels and state.
        self.assertRegex(views, r"`/api/instances/\$\{[^}]+\}/\$\{view\.apiKey\}\$\{suffix\}`")
        mounted = {key for _, key in VIEW_MOUNT.findall(views)}
        self.assertEqual(GTNH_VIEWS - mounted, set())

        node = shutil.which("node")
        for path, source in ((APP_JS, app), (VIEWS_JS, views)):
            with self.subTest(path=path):
                # Only the theme preference should use localStorage.
                self.assertNotRegex(THEME_STORAGE.sub("", source), r"\blocalStorage\b")
                if node:
                    checked = subprocess.run(
                        [node, "--check"], input=source, encoding="utf-8",
                        capture_output=True, check=False, timeout=10,
                    )
                    self.assertEqual(checked.returncode, 0, checked.stderr)

    async def test_script_id_lookups_match_index_markup(self):
        index = IndexMarkup(await self._get_text("/"))
        for path in (APP_JS, VIEWS_JS):
            source = await self._get_text(path)
            referenced = {
                element_id
                for argument in ID_LOOKUP.findall(source)
                for _, element_id in JS_ID.findall(argument)
            }
            if "getElementById(`view-${key}`)" in source:
                referenced.update(f"view-{key}" for _, key in VIEW_MOUNT.findall(source))
            self.assertEqual(referenced - index.ids, set(), f"{path} refers to missing IDs")

    async def test_frontend_ws_and_api_contracts(self):
        app = await self._get_text(APP_JS)
        views = await self._get_text(VIEWS_JS)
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
        css = await self._get_text(CSS)
        self.assertNotIn("mc-player-preview", css)
        self.assertIn(".mc-slot.is-drag-over", css)

    async def test_gtnh_snapshots_and_lazy_tab_refresh(self):
        views = await self._get_text(VIEWS_JS)
        dragstart = self._function(views, "setupInventory").split("node.addEventListener('dragenter'", 1)[0]
        self.assertIn("snapshot(view).cursor", dragstart)
        self.assertIn("snapshot(view).cursor", self._function(views, "selectSlot"))
        self.assertNotIn("view.data.cursor", views)

        dispatch = self._function(views, "handleWsEvent")
        inventory, summaries = dispatch.split("Object.assign(view.live, data);", 1)
        self.assertIn("if (type === 'inventory')", inventory)
        self.assertRegex(inventory, r"if \(tab === view.key\) render\(view\);\s+return;")
        self.assertNotRegex(inventory, r"\b(?:load|scheduleRefresh)\(")
        for update in (inventory, summaries):
            self.assertIn("syncBadges(view)", update)
            self.assertIn("publishBadges()", update)
        self.assertRegex(
            summaries,
            r"(?s)if \(tab === view.key\).*scheduleRefresh\(view\);\s*\} else \{\s*view.dirty = true;",
        )
        self.assertRegex(self._function(views, "onTabChanged"), r"if \(view.dirty\b[^\n]+load\(view\)")
        self.assertRegex(self._function(views, "load"), r"if \([^\n]*tab !== view.key[^\n]*\) return;")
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

        app = await self._get_text(APP_JS)
        views = await self._get_text(VIEWS_JS)
        css = await self._get_text(CSS)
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
        views = await self._get_text(VIEWS_JS)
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
        views = await self._get_text(VIEWS_JS)
        claim = self._function(views, "claim")
        self.assertIn("{ quest_id: quest.id } : { chapter_id: view.chapter || null }", claim)
        self.assertIn("quest ? '/claim' : '/claim-all'", claim)
        self.assertIn("force: false, force_choice: view.parts['auto-choice'].checked", claim)
        self.assertIn("drop_after_claim: dropAfterClaim", claim)
        self.assertIn("'claim-drop': (view, quest) => claim(view, quest, true)", views)
        self.assertIn("'claim-all-drop': (view) => claim(view, null, true)", views)
        for label in ("全部领取并丢出", "本章全部领完丢出", "领取并丢出"):
            self.assertIn(label, views)
        message = self._function(views, "questDropMessage")
        self.assertIn("result.dropped_items", message)
        self.assertIn("result.dropped_slots", message)

    async def test_vending_drop_and_auto_buy_contracts(self):
        views = await self._get_text(VIEWS_JS)
        css = await self._get_text(CSS)
        self.assertIn('class="mc-subpanel mc-autobuy-panel"', views)
        self.assertRegex(css, r"\.mc-autobuy-panel\s*\{")
        self.assertRegex(css, r"\.mc-trade-controls \.is-subscribed\s*\{")
        self.assertIn("""data-action="drop-output" data-write>全部直接丢出""", views)
        self.assertIn("'drop-output': (view) => void write(view, '/drop'", views)
        buy = self._function(views, "buyTrade")
        self.assertIn("write(view, '/buy'", buy)
        self.assertIn("drop_output: dropOutput", buy)
        self.assertIn("auto_collect: !dropOutput", buy)
        self.assertIn("'buy-drop': (view, card) => buyTrade(view, card, true)", views)
        self.assertIn("write(view, '/auto-buy'", self._function(views, "saveAutoBuy"))
        self.assertIn("write(view, '/auto-buy/run'", self._function(views, "runAutoBuy"))
        self.assertIn("targets", self._function(views, "changeAutoTargets"))
        self.assertIn("data.auto_buy?.next_check_at", self._function(views, "renderVendingClock"))
        setup = self._function(views, "setupAutoBuy")
        self.assertRegex(setup, r"(?s)setInterval\(\(\) => \{.*renderVendingClock\(view\);\s*\}, 1000\);")
        self.assertNotIn("apiFetch", setup)

    async def test_brand_logo_and_about_contributors_modal_contracts(self):
        logo = await self._get_text("/static/logo.svg")
        self.assertIn('viewBox="0 0 24 24"', logo)
        self.assertIn('shape-rendering="crispEdges"', logo)

        html = await self._get_text("/")
        index = IndexMarkup(html)
        self.assertIn("<title>MCC-web", html)
        self.assertIn('<link rel="icon" type="image/svg+xml" href="/static/logo.svg">', html)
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

        app = await self._get_text(APP_JS)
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

        css = await self._get_text(CSS)
        for selector in (
            r"\.mc-sidebar-about\s*\{",
            r"\.mc-modal-about\s*\{",
            r"\.mc-about-banner\s*\{",
            r"\.mc-contributor-chip\s*\{",
            r"\.mc-about-credits\s*\{",
        ):
            with self.subTest(selector=selector):
                self.assertRegex(css, selector)
