# Share with friends — Phase 2 (frontend share mode) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The same `web/index.html` works in two modes. Local mode (`./run.sh`) stays exactly as today. Share mode (published shell) opens open links `#a-<sid>` without login, lists everything for a logged-in friend through `p/index.json`, shows a login landing or a "link not available" page when needed, and hides local-only details. The owner can try all of it locally before Phase 4 publishes anything.

**Architecture:**
- Pure share-mode logic (hash parsing, URL building, boot decision, fetch outcome) lives in a new UMD module `web/share-mode.js`, tested with Node like `trip-model.js`.
- `web/share-config.js` (committed) sets `window.SHARE_CONFIG = null`, which means local mode. The published shell gets a generated one with `{"mode": "share"}`.
- A local preview server (`share visualizar`) serves the generated shell plus `working_data/share/staging/` with the same routes the Phase 3 Worker will have. It can simulate a visitor without login.

**Tech Stack:** Python 3 standard library (`http.server`, reusing `RangeHandler`), plain browser JS (no build, no new CDN dependency), Node for tests (optional, skipped when missing), `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-07-share-with-friends-design.md` (section "Frontend: share mode in `web/`"). Phase 1 code: `src/sharing/` (merged in PR #27).

## Global Constraints

**Process and stack:**
- Branch `feature/share-frontend` from `develop`. Conventional Commits, tests first.
- Run `python3 -m unittest discover -s tests` before the PR.
- Python code must run on Python 3.6:
  - no `from __future__ import annotations`, no `X | None`, no `list[str]` in annotations (use `typing`);
  - no `capture_output=` and no `text=` in `subprocess`.
- Standard library only. The frontend stays plain HTML/JS with no build step and no new external script.

**Local mode must not change:**
- With `window.SHARE_CONFIG` null or missing, the page fetches `../data/trips.json`, uses `#viagem-<id>`, and resolves videos as `'../' + path`.
- The tech details keep the file names and notes.
- Every existing frontend test still passes.

**Share id and object keys** (from Phase 1, unchanged):
- Share id regex: `^[A-Za-z0-9_-]{22}$`.
- Keys have no leading slash: `a/<sid>.json`, `p/<sid>.json`, `a/v/<sid>_front.mp4`, `a/v/<sid>_rear.mp4` (same under `p/`), and `p/index.json`.
- In share mode the browser requests `'/' + key`, but only for a key matching `^[ap]/(?:v/[A-Za-z0-9_-]{22}_(?:front|rear)\.mp4|[A-Za-z0-9_-]{22}\.json)$`. Any other value is never requested. This settles ruling R9's first point: keys stay without `/`, and the frontend adds it.

**Hashes:**
- Open entry `#a-<sid>`, private entry `#p-<sid>`.
- The page writes the hash of the entry on screen, using that entry's visibility.
- Use `replaceState` at boot. On a change of entry, assign the hash the same way local mode does.

**Login handoff contract** (Phase 3 Worker and the preview must match):
- `GET /p/entrar?volta=<v>` redirects with 302 to `/#<v>` when `<v>` matches `^[ap]-[A-Za-z0-9_-]{22}$`. Otherwise it redirects to `/`.
- An unauthenticated `/p/...` answers 403 (the Worker) or with a redirect to the Access login (Cloudflare). The page treats both as "needs login".

**Fixed UI text (Portuguese, exact):**
- Login landing:
  - h1 `Viagens compartilhadas`;
  - p `Para ver as viagens compartilhadas com você, entre com o seu e-mail ou com a sua conta Google.`;
  - link `Entrar`.
- Missing landing:
  - h1 `Este link não está mais disponível`;
  - p `A viagem pode ter sido retirada do compartilhamento ou o link mudou. Peça um link novo a quem compartilhou.`
- Share-mode empty state: h1 `Nenhuma viagem compartilhada ainda`, with no import command and no copy button.
- Share-mode fatal state: keep `Não foi possível abrir as viagens` and the reason. Replace the `./run.sh` paragraph with `Tente recarregar a página.`
- Owner title: when a trip or index item has a non-empty `title`, it replaces `TripModel.tripTitle(...)` in the header, the picker and `document.title`.

**Data privacy:**
- No personal data in tracked files. Tests and fixtures use synthetic trips only.
- Preview output lives under `working_data/share/`.

## Review Focus

1. **A visitor without login opens `#p-<sid>`** (403, or a redirect seen by `fetch(..., {redirect: 'manual'})` as `type: 'opaqueredirect'`).
   - Expected: the login landing, whose `Entrar` link is `/p/entrar?volta=p-<sid>`. Never a blank page and never the fatal state.
   - Covered by: Task 2 `fetchOutcome` and `loginUrl` cases; Task 4 manual check with `visualizar --sem-login`.
2. **A withdrawn or mistyped link** (404 on `/a/<sid>.json`, a sid that is not in the index, or a malformed hash like `#a-abc`).
   - Expected: the missing landing.
   - Covered by: Task 2 `bootPlan` invalid case; Task 4 `selectInitial` behaviour; Task 4 manual check.
3. **Local mode regressions.**
   - Expected: `./run.sh` behaves exactly as before.
   - Covered by: Task 2 `bootPlan` with null config; Task 4 test that local video URLs still use `'../'`; the existing suite.
4. **Hostile or corrupt values in the published JSON** (a video path `../../x`, `https://evil/x`, `/etc/passwd`, `a/v/x.mp4` with a short id).
   - Expected: never requested.
   - Covered by: Task 2 `isShareKey` and `assetUrl` cases.
5. **A friend clicks another entry while the previous one is still loading.**
   - Expected: the last choice wins, and map, video and header never mix two entries.
   - Covered by: Task 4 request token, plus the manual check in Task 4 Step 6.
6. **Preview path traversal** (`/a/../manifest.json`, `/p/%2e%2e/x`, `/web/index.html`, a directory).
   - Expected: 404, never a file outside the allowlist, never a directory listing.
   - Covered by: Task 3 tests.

---

### Task 1: Owner title in the exported data

**Files:**
- Modify: `src/sharing/export.py` (`sanitize_trip`, `index_item`)
- Test: `tests/test_share_export.py`

**Interfaces:**
- Consumes: entry `{'trip_id', 'share_id', 'visibility', 'cameras', 'title'}` from `src/sharing/manifest.py`.
- Produces:
  - `sanitize_trip(trip, entry)` and `index_item(trip, entry)` gain the key `'title'` when `entry['title']` is a non-empty string. The key is absent otherwise.
  - Everything else is unchanged, including `label`, which still takes the title when there is one.

- [ ] **Step 1: Write the failing tests**

```python
def test_title_is_exported_when_set(self):
    doc = sanitize_trip(full_trip(), entry(title='Serra do Rio do Rastro'))
    self.assertEqual(doc['title'], 'Serra do Rio do Rastro')
    self.assertEqual(index_item(full_trip(), entry(title='Serra do Rio do Rastro'))['title'], 'Serra do Rio do Rastro')

def test_title_absent_when_not_set(self):
    self.assertNotIn('title', sanitize_trip(full_trip(), entry(title=None)))
    self.assertNotIn('title', index_item(full_trip(), entry(title=None)))
    self.assertNotIn('title', sanitize_trip(full_trip(), entry(title='')))
```

(`full_trip()` and `entry(...)` are the existing helpers in that test file. Add the `title` keyword to `entry(...)` if it lacks one.)

- [ ] **Step 2: Run** `python3 -m unittest tests.test_share_export -v`. Expected: the 2 new tests FAIL.
- [ ] **Step 3: Implement** the change in both functions.
- [ ] **Step 4: Run** `python3 -m unittest tests.test_share_export tests.test_share_stage tests.test_share_cli`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(share): export the owner's title`.

---

### Task 2: `web/share-mode.js` (pure share-mode logic)

**Files:**
- Create: `web/share-mode.js`, `web/share-config.js`, `tests/share_mode_cases.js`, `tests/test_share_mode.py`

**Interfaces:**
- Produces (`web/share-mode.js`):
  - Module pattern: same UMD wrapper as `web/trip-model.js`. Export through `module.exports` under Node, and as `window.ShareMode` in the browser.
  - `parseHash(hash)` returns one of:
    - `{kind: 'open', id}` for `#a-<sid>`;
    - `{kind: 'private', id}` for `#p-<sid>`;
    - `{kind: 'invalid'}` when the hash starts with `#a-` or `#p-` but the id fails the regex;
    - `{kind: 'none'}` for anything else, including `''`, `'#'` and `'#viagem-1'`.
  - `isShareKey(key)` returns a boolean, using the key regex from Global Constraints. A non-string returns false.
  - `assetUrl(path, shared)`:
    - `shared` false: returns `'../' + path` (local behaviour), or `null` when `path` is falsy.
    - `shared` true: returns `'/' + path` when `isShareKey(path)`, else `null`.
  - `bootPlan(config, hash)` returns one of:
    - `{source: 'local', url: '../data/trips.json'}` when `!config || config.mode !== 'share'`. The hash is ignored.
    - `{source: 'open', id, url: '/a/<id>.json'}` for an open hash.
    - `{source: 'index', id, url: '/p/index.json'}` for a private hash.
    - `{source: 'index', id: null, url: '/p/index.json'}` for `none`.
    - `{source: 'missing'}` for `invalid`.
  - `fetchOutcome(res)` takes `{ok, status, type}` and returns:
    - `'login'` when `type === 'opaqueredirect'` or `status` is 401 or 403;
    - `'missing'` for 404 or 410;
    - `'ok'` when `ok`;
    - `'error'` otherwise.
  - `loginUrl(id)` returns `'/p/entrar?volta=p-' + id` when `id` matches the share id regex, else `'/p/entrar'`.
  - `hashFor(item)` returns `'#a-' + item.id` when `item.visibility === 'open'`, else `'#p-' + item.id`.
  - `displayTitle(trip, fallback)` returns `trip.title.trim()` when that is a non-empty string, else `fallback`.
- Produces (`web/share-config.js`): the single statement `window.SHARE_CONFIG = null;`, preceded by a one-line comment saying the published shell replaces this file.

- [ ] **Step 1: Write the failing tests.**
  - `tests/share_mode_cases.js` follows `tests/trip_model_cases.js`: groups selected by `process.argv[2]`, plain `assert`.
  - `tests/test_share_mode.py` runs each group like `tests/test_trip_model.py`, with Python 3.6-compatible subprocess arguments. It is skipped without Node.

```js
const SID = 'AbCdEfGhIjKlMnOpQrStUv';   // 22 chars
hash() {
  assert.deepStrictEqual(S.parseHash('#a-' + SID), {kind: 'open', id: SID});
  assert.deepStrictEqual(S.parseHash('#p-' + SID), {kind: 'private', id: SID});
  assert.deepStrictEqual(S.parseHash('#a-abc'), {kind: 'invalid'});
  assert.deepStrictEqual(S.parseHash('#p-' + SID + 'x'), {kind: 'invalid'});
  for (const h of ['', '#', '#viagem-20260101', '#x-' + SID]) assert.deepStrictEqual(S.parseHash(h), {kind: 'none'});
  assert.strictEqual(S.hashFor({id: SID, visibility: 'open'}), '#a-' + SID);
  assert.strictEqual(S.hashFor({id: SID, visibility: 'private'}), '#p-' + SID);
},
urls() {
  assert.strictEqual(S.isShareKey('a/' + SID + '.json'), true);
  assert.strictEqual(S.isShareKey('p/v/' + SID + '_rear.mp4'), true);
  for (const bad of ['../../x', 'https://evil/x', '/etc/passwd', 'a/v/x.mp4', 'a/v/' + SID + '_side.mp4',
                     'b/' + SID + '.json', 'a/' + SID + '.json?x', null, undefined, 42])
    assert.strictEqual(S.isShareKey(bad), false, String(bad));
  assert.strictEqual(S.assetUrl('merged_videos/1_front.mp4', false), '../merged_videos/1_front.mp4');
  assert.strictEqual(S.assetUrl(null, false), null);
  assert.strictEqual(S.assetUrl('a/v/' + SID + '_front.mp4', true), '/a/v/' + SID + '_front.mp4');
  assert.strictEqual(S.assetUrl('../../x', true), null);
  assert.strictEqual(S.loginUrl(SID), '/p/entrar?volta=p-' + SID);
  assert.strictEqual(S.loginUrl(null), '/p/entrar');
  assert.strictEqual(S.loginUrl('../x'), '/p/entrar');
},
boot() {
  assert.deepStrictEqual(S.bootPlan(null, '#a-' + SID), {source: 'local', url: '../data/trips.json'});
  assert.deepStrictEqual(S.bootPlan({}, ''), {source: 'local', url: '../data/trips.json'});
  const share = {mode: 'share'};
  assert.deepStrictEqual(S.bootPlan(share, '#a-' + SID), {source: 'open', id: SID, url: '/a/' + SID + '.json'});
  assert.deepStrictEqual(S.bootPlan(share, '#p-' + SID), {source: 'index', id: SID, url: '/p/index.json'});
  assert.deepStrictEqual(S.bootPlan(share, ''), {source: 'index', id: null, url: '/p/index.json'});
  assert.deepStrictEqual(S.bootPlan(share, '#a-bad'), {source: 'missing'});
},
outcome() {
  assert.strictEqual(S.fetchOutcome({ok: false, status: 0, type: 'opaqueredirect'}), 'login');
  assert.strictEqual(S.fetchOutcome({ok: false, status: 403, type: 'basic'}), 'login');
  assert.strictEqual(S.fetchOutcome({ok: false, status: 401, type: 'basic'}), 'login');
  assert.strictEqual(S.fetchOutcome({ok: false, status: 404, type: 'basic'}), 'missing');
  assert.strictEqual(S.fetchOutcome({ok: true, status: 200, type: 'basic'}), 'ok');
  assert.strictEqual(S.fetchOutcome({ok: false, status: 500, type: 'basic'}), 'error');
},
titles() {
  assert.strictEqual(S.displayTitle({title: '  Serra  '}, 'x'), 'Serra');
  for (const t of [undefined, null, '', '   ', 5]) assert.strictEqual(S.displayTitle({title: t}, 'Fallback'), 'Fallback');
},
```

Also in `tests/test_share_mode.py`: `test_local_share_config_is_null` asserts that `web/share-config.js`, with its comments removed, is exactly `window.SHARE_CONFIG = null;`.

- [ ] **Step 2: Run** `python3 -m unittest tests.test_share_mode -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `web/share-mode.js` and `web/share-config.js`.
- [ ] **Step 4: Run** `python3 -m unittest tests.test_share_mode tests.test_trip_model -v`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(web): share-mode helpers`.

---

### Task 3: Shell builder and local preview (`share visualizar`)

**Files:**
- Create: `src/sharing/shell.py`, `src/sharing/preview.py`, `tests/test_share_preview.py`
- Modify: `src/sharing/share.py` (new subcommand), `tests/test_share_cli.py`

**Interfaces:**
- Consumes:
  - `RangeHandler` from `src/processing/http_server.py`, which already handles Range, 206 and 416.
  - `paths['staging']` from `share.py`, which is `<pasta>/staging`.
- Produces (`src/sharing/shell.py`):
  - `SHELL_FILES = ('index.html', 'trip-model.js', 'video-sync.js', 'share-mode.js', 'favicon.ico', 'favicon.png')`
  - `SHARE_CONFIG_JS = 'window.SHARE_CONFIG = {"mode": "share"};\n'`
  - `build_shell(web_dir: Path, shell_dir: Path) -> None`:
    - replaces `shell_dir` wholesale;
    - copies exactly `SHELL_FILES` from `web_dir`;
    - writes `share-config.js` with `SHARE_CONFIG_JS`.
    - It never copies `web/share-config.js`. A missing source file raises `FileNotFoundError` naming it. Phase 4 deploys this same directory.
- Produces (`src/sharing/preview.py`):
  - `make_handler(shell_dir: Path, staging_dir: Path, logged_in: bool)` returns a `RangeHandler` subclass with these routes. Only `GET` and `HEAD` are served. The path is matched after splitting off the query string. Percent-decoding happens before matching, so `%2e%2e` cannot slip past.
    - `/` → `shell_dir/index.html`.
    - `/<name>` where `<name>` is in `SHELL_FILES` or is `share-config.js` → `shell_dir/<name>`.
    - `/p/entrar`:
      - when `logged_in`: 302 with `Location: /#<v>` if the query `volta=<v>` matches `^[ap]-[A-Za-z0-9_-]{22}$`, else `Location: /`;
      - when not `logged_in`: 403.
    - `/p/index.json` and `/p/<key>`: 403 when not `logged_in`. Otherwise served from `staging_dir`, under the same key rule as `/a/`.
    - `/a/<key>` → `staging_dir/a/<key>` when `'a/' + <key>` passes the share key regex (the same regex as Task 2, kept as `KEY_RE` in `preview.py`).
    - Anything else → 404. A missing file → 404. No directory listing, ever.
    - Every response carries `X-Robots-Tag: noindex, nofollow` and `Cache-Control: no-store`.
  - `serve(shell_dir, staging_dir, port: int, logged_in: bool) -> None` binds `127.0.0.1` only.
- Produces (`share.py`): the subcommand `visualizar [--porta N] [--sem-login]`.
  - The default port is `8766`.
  - It refuses to start, with exit 2 and the message `Rode "preparar" antes de visualizar.`, when `<pasta>/staging` does not exist.
  - Otherwise it builds the shell into `<pasta>/shell` and serves it.
  - It prints `Visualização em http://127.0.0.1:<porta>/ (Ctrl+C para parar)`. With `--sem-login` it adds the line `Simulando visitante sem login: /p/ responde 403.`
  - Update the `comando is None` message and the help so they list `visualizar`.

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_share_preview.py` builds a temporary `web` dir (all `SHELL_FILES` with dummy content), a staging tree with `a/<SID>.json`, `a/v/<SID>_front.mp4` (1000 bytes), `p/index.json` and `p/<SID2>.json`, and a staging sibling `manifest.json` used as a traversal target.
  - It starts `http.server.ThreadingHTTPServer(('127.0.0.1', 0), make_handler(...))` in a daemon thread and requests with `http.client` (no redirect following).
  - Tests:
    - `test_build_shell_copies_allowlist_and_writes_config`: the exact file set is `SHELL_FILES` plus `share-config.js`; the content equals `SHARE_CONFIG_JS`; a stale file left in `shell_dir` is gone after a rebuild.
    - `test_build_shell_missing_file_raises`
    - `test_root_serves_index`
    - `test_open_json_and_range`: `Range: bytes=0-99` on the mp4 gives 206, `Content-Range: bytes 0-99/1000` and a 100-byte body.
    - `test_private_needs_login`: with `logged_in=False`, `/p/index.json`, `/p/<SID2>.json` and `/p/entrar` all answer 403.
    - `test_private_served_when_logged_in`
    - `test_login_redirect_keeps_valid_volta_only`:
      - `volta=p-<SID>` → `Location: /#p-<SID>`;
      - `volta=https://evil` → `/`;
      - no `volta` → `/`.
    - `test_rejects_traversal_and_unknown_paths`: `/a/../manifest.json`, `/a/%2e%2e/manifest.json`, `/manifest.json`, `/web/index.html`, `/a/`, `/a/v/`, `/share-config.js.bak` and `/a/v/<SID>_front.mp4/..` all answer 404.
    - `test_headers_present`: on 200, 206, 403 and 404 responses alike.
  - `tests/test_share_cli.py` adds `test_visualizar_requires_staging` (exit 2 and the message). It does not start a server.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_share_preview tests.test_share_cli -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Override `send_head` so it maps the path with the route table above, or answers 403/404/302 itself and returns `None`. Pass the mapped file through `translate_path` so the Range code in `RangeHandler.send_head` stays the one used. Add the two headers in `end_headers`.
- [ ] **Step 4: Run** the full suite (`python3 -m unittest discover -s tests`). Expected: all pass.
- [ ] **Step 5: Commit** `feat(share): shell builder and local preview server`.

---

### Task 4: Share mode in `web/index.html`

**Files:**
- Modify: `web/index.html`
- Test: `tests/test_share_mode.py` (new HTML checks), the existing frontend tests unchanged
- Docs: `CLAUDE.md` (Quick Start line, `src/sharing/` and `web/` code map, Dashboard section, Project Layout), `AGENTS.md` (one line if it lists web files), `docs/CHANGELOG.md` (Unreleased: "Share mode (phase 2)")

**Interfaces:**
- Consumes:
  - `window.SHARE_CONFIG` and `window.ShareMode` (Task 2);
  - the `title` field (Task 1);
  - the `visualizar` preview (Task 3) for the manual check;
  - the index item shape `{id, visibility, data, label, title?, date, start_timestamp, duration_min, distance_km, kind, cameras}` and the entry document `{version: 1, trips: [trip]}` from Phase 1.
- Produces: the page behaviour described in Global Constraints. There is no new global except `const SHARED`.

**Behaviour:**
1. **Script order.** `<script src="share-config.js"></script>` and `<script src="share-mode.js"></script>` load before the main inline app script, after `video-sync.js`. Set `const SHARED = !!(window.SHARE_CONFIG && window.SHARE_CONFIG.mode === 'share');`.
2. **Boot.** Start from `plan = ShareMode.bootPlan(window.SHARE_CONFIG, location.hash)`.
   - **`local`:** today's `loadDatabase()` path, unchanged.
   - **`missing`:** show the missing landing.
   - **`open` or `index`:** `fetch(plan.url, {redirect: 'manual', credentials: 'same-origin'})`, then switch on `ShareMode.fetchOutcome(res)`.
     - `login`: login landing, with the link `ShareMode.loginUrl(plan.id)`.
     - `missing`: for `open`, the missing landing; for `index`, the share-mode empty state.
     - `error`: fatal state.
     - `ok`, `open` source: the entry document's `trips` (one trip) becomes the list.
     - `ok`, `index` source: the items become the list. When `plan.id` is set and not found among the items, show the missing landing. Otherwise start on that item, or on the newest.
     - `ok` with an empty list: the share-mode empty state.
     - A thrown fetch or JSON error: the fatal state.
3. **Lazy entries (index source).**
   - The list holds summary items without `points`.
   - `selectTrip(i)` becomes async-safe. When the item has no `points`, it fetches `ShareMode.assetUrl(item.data, true)` (a `null` URL is an error), checks `doc.trips[0].points.length >= 2`, caches the trip by id, then renders exactly as today.
   - A per-call request token ensures only the latest selection renders.
   - On a failed fetch: `login` → login landing; `missing` → missing landing; anything else → fatal state.
4. **Picker for summary items.** No route thumbnail (keep the box empty). The time span comes from `start_timestamp` plus `duration_min`. Km and duration come from the item. No quality badge. The title is `ShareMode.displayTitle(item, TripModel.tripTitle(item))`.
5. **Titles.** The header and `document.title` use `ShareMode.displayTitle(trip, TripModel.tripTitle(trip))` in both modes. Local trips have no `title` field, so local behaviour is unchanged.
6. **Videos.** `video.dataset.lazySrc = ShareMode.assetUrl(trip['video_' + camera], SHARED)`. A `null` result counts as "no file", exactly like a null path.
7. **Hash.**
   - Local: unchanged.
   - Shared: `history.replaceState(null, '', ShareMode.hashFor(item))` at boot. `location.hash = ShareMode.hashFor(item).slice(1)` on a user selection.
   - The `hashchange` handler in share mode parses with `ShareMode.parseHash`. It selects a loaded item with that id and ignores everything else.
8. **Local-only UI hidden in share mode.**
   - The tech-details rows `Vídeo dianteiro`, `Vídeo traseiro` and `Observações` are omitted.
   - The empty state and the fatal state use the share-mode texts.
9. **Markup.** New `<main id="login-state" class="wrap" hidden>` and `<main id="missing-state" class="wrap" hidden>`, styled like the existing `.state` blocks. The texts are exactly those in Global Constraints. The `Entrar` link is `<a class="btn primary" id="login-link">`.

- [ ] **Step 1: Write the failing tests** in `tests/test_share_mode.py`, reading `web/index.html` as text:
  - `test_share_scripts_load_before_app`: `share-config.js` and `share-mode.js` script tags appear before the inline script that contains `'use strict'`, and after `video-sync.js`.
  - `test_login_and_missing_states_markup`: `id="login-state"` and `id="missing-state"` exist, `hidden`, with the exact h1 and p texts, plus `id="login-link"`.
  - `test_share_empty_and_fatal_texts_present`: `Nenhuma viagem compartilhada ainda` and `Tente recarregar a página.` both appear.
  - `test_videos_go_through_asset_url`: the HTML no longer contains `'../' + trip[`, and it contains `ShareMode.assetUrl(`.
  - `test_fetch_uses_manual_redirect`: the HTML contains `redirect: 'manual'`.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_share_mode -v`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** the behaviour above in `web/index.html`. Keep pure logic in `share-mode.js`, and add any new pure helper there with a test case.
- [ ] **Step 4: Run** the full suite. Expected: all pass, including `test_frontend_*` and `test_trip_model`.
- [ ] **Step 5: Docs.** Update `CLAUDE.md`:
  - share mode in the Dashboard section;
  - `share-mode.js` and `share-config.js` in the code map and the layout;
  - `visualizar` in the Quick Start line and the `src/sharing/` bullets;
  - the login handoff contract (so Phase 3 implements it).

  Also update the `docs/CHANGELOG.md` Unreleased entry, and `AGENTS.md` if it lists web files.
- [ ] **Step 6: Manual check** (by the controller, with synthetic data only: build a staging tree from a synthetic trip and a 5 s `ffmpeg -f lavfi -i testsrc` clip, never real trips in the repo). Run `python3 -m src.sharing.share visualizar` and capture with `node tools/cdp-shot.js`:
  - an open `#a-` link plays;
  - `/` lists the entries;
  - `#p-<sid>` opens that entry;
  - a bad hash shows the missing landing;
  - `--sem-login` shows the login landing, and its link carries `volta`;
  - `./run.sh` local mode still opens `#viagem-<id>` with file names in the tech details.
- [ ] **Step 7: Commit** `feat(web): share mode` and `docs: share mode and preview`.

---

## Out of scope (later phases)

- **CSP and the inline scripts:**
  - Phase 3: the Worker sends the headers.
  - Phase 3/4: hash the inline scripts at deploy time, or move them to files.
- **Real Access login, the Worker, the JWT check and deploy:** Phases 3 and 4.
- **The `published` contract (R9 second point):** Phase 4.
