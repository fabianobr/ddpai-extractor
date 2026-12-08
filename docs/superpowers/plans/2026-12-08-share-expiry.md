# Share expiry, lighter videos Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Open share links expire by themselves (default 1 day), enforced by the Worker; transcoded videos get a bitrate ceiling.

**Architecture:** `expires_at` lives on open manifest entries, is copied into the open entry document and uploaded as R2 metadata `expires-at` on `a/<sid>.json`; the Worker HEADs that document on every `/a/` request and answers 410 after the expiry; `publicar` drops expired entries (their objects get deleted). Transcode adds `-maxrate/-bufsize`.

**Tech Stack:** Python 3.6+ stdlib (`src/sharing/`), Cloudflare Worker ES modules (`deploy/share-worker/`), `node:test`, rclone 1.60.

**Spec:** `docs/superpowers/specs/2026-12-08-share-expiry-design.md`

## Global Constraints

- Python 3.6 compatible, standard library only; Worker: plain ES modules, no npm dependencies.
- The repo is public: only fake values in code, tests and docs (`share.example.net`, `team.cloudflareaccess.com`, synthetic ids); never real hostnames, account ids, e-mails, trip data.
- `expires_at` format exactly `YYYY-MM-DDTHH:MM:SSZ` (UTC); Python regex `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$`; R2 metadata key `expires-at`; rclone flag `--header-upload` with value `X-Amz-Meta-Expires-At: <expires_at>`.
- Durations: `^([1-9][0-9]{0,2})([hd])$` (hours/days) or `sempre`; default for open entries `1d`.
- Only `visibility: open` entries may carry `expires_at`.
- Worker 410 body `Este link expirou.` with `Cache-Control: no-store`.
- CLI user-facing text in Portuguese (pt-BR); exit 2 on user errors.
- TDD: failing test first. Run `python3 -m unittest discover -s tests` (all green) and, for Worker changes, `node --test deploy/share-worker/test/*.test.js`.
- Conventional Commits; never amend, never force-push.

## Review Focus

- An expired or malformed `expires-at` must never let an open object through (fail closed), including video Range requests and HEAD.
- Extending (`alterar --valido`) must keep the `share_id` and must change the uploaded JSON digest (so `publicar` re-uploads it with the new metadata) without re-uploading videos.
- Manifests written before this change (no `expires_at`) keep loading and keep their open links without expiry.
- `--valido` with a private entry, or a malformed duration, is a clear Portuguese error (exit 2), not a traceback.
- Open-object browser caching (`max-age`) must not outlive the expiry.

---

### Task 1: Transcode bitrate ceiling

**Files:** Modify `src/sharing/transcode.py`; Test `tests/test_share_transcode.py`.

- [ ] Write failing tests: `transcode_command(src, dst)` contains the adjacent pairs `'-maxrate', '2500k'` and `'-bufsize', '5000k'` (after `-crf`); `TRANSCODE_VERSION == 3`; `cache_key` changes when `MAXRATE` changes (patch the module constant).
- [ ] Implement: module constants `MAXRATE = '2500k'`, `BUFSIZE = '5000k'`; add both flags right after `-crf`/`-preset`; include `MAXRATE` and `BUFSIZE` in the `cache_key` string; `TRANSCODE_VERSION = 3`.
- [ ] Full suite green; commit `feat(share): cap transcode bitrate at 2.5 Mbps`.

### Task 2: Expiry in manifest, export, staging, publish, CLI and conferir (Python)

**Files:** Modify `src/sharing/manifest.py`, `src/sharing/export.py`, `src/sharing/stage.py`, `src/sharing/publish.py`, `src/sharing/check.py`, `src/sharing/share.py`; Tests `tests/test_share_manifest.py`, `tests/test_share_export.py`, `tests/test_share_stage.py`, `tests/test_share_publish.py`, `tests/test_share_check.py`, `tests/test_share_cli.py`.

**Interfaces (produce):**
- `manifest.EXPIRES_RE`, `manifest.parse_validity(text: str) -> Optional[datetime.timedelta]` (`'sempre'` → `None`; invalid → `ManifestError('Validade inválida: use por exemplo 12h, 1d, 3d ou sempre')`), `manifest.expiry_from(delta, now) -> Optional[str]`, `manifest.is_expired(entry, now: datetime) -> bool` (entry without `expires_at` → False).
- `add_entry(..., expires_at: Optional[str] = None)`, `update_entry(..., expires_at=KEEP)` (a sentinel `KEEP` meaning unchanged; `None` clears). Both raise `ManifestError('A validade só vale para entradas abertas')` if the resulting entry is private with an `expires_at`. Turning an entry private clears `expires_at`.
- `load_manifest` accepts an optional `expires_at` string matching `EXPIRES_RE` on open entries only; otherwise `ManifestError` ("validade inválida").
- `export.entry_document(trip, entry)` includes `'expires_at'` when the entry has one; `index_item` never does.
- `build_staging` sets `desired[data_key(entry)]['expires_at'] = entry['expires_at']` for entries with it (other keys have no such field).
- `publish.publish(...)`: upload argv for a key whose `desired[key]` has `expires_at` is `[rclone, 'copyto', '--s3-no-check-bucket', '--s3-no-head', '--header-upload', 'X-Amz-Meta-Expires-At: ' + expires_at, path, remote]`; the value must match `EXPIRES_RE` or `PublishError` before running anything.
- `check.run_checks(hostname, published, fetch, expired_keys=frozenset())`: published `a/` keys in `expired_keys` must answer 410 or 404 (label `'{key} (aberto, expirado) bloqueado'`); others unchanged.

- [ ] Tests first for each interface above, including: old manifest without `expires_at` loads; private entry with `expires_at` rejected on load; `parse_validity('12h') == timedelta(hours=12)`, `('3d')` days, `('0d')`/`('1w')`/`('')` invalid; `expiry_from(timedelta(days=1), datetime(2026,12,8,15,0,0, tzinfo=timezone.utc)) == '2026-12-09T15:00:00Z'`; `is_expired` boundary (equal to now counts as expired).
- [ ] CLI (`share.py`), tests in `tests/test_share_cli.py` with a fixed clock (inject `now` the same way other CLI dependencies are injected, e.g. `main(..., now=lambda: datetime)`):
  - `adicionar ID --aberta` → `expires_at` = now + 1 day; `--valido 3d`/`12h`/`sempre`; `--valido` with `--privada` → exit 2 with the Portuguese message.
  - `alterar ID --valido 3d` on an open entry keeps `share_id`; `alterar ID --aberta` (from private) without `--valido` → 1 day; `alterar ID --privada` clears it; `--valido` alone counts as something to change (update the "Nada a alterar" message to mention `--valido`).
  - Output: `adicionar`/`alterar` print `Válido até DD/MM/AAAA HH:MM` (local time) or `Sem prazo de validade.` for open entries; when `load_config(paths['config'])` (same path `conferir` uses) succeeds also print `Link: https://<hostname>/#a-<sid>` (or `#p-<sid>` for private); when it fails, print only the code as today, no error.
  - `listar`: state column `aberta até DD/MM HH:MM`, `aberta (expirada)` or `aberta` (no expiry).
  - `publicar`: entries where `is_expired(entry, now)` are left out of `resolve_entries`' pairs before staging (so their objects are deleted) and the CLI prints `Expirada(s), tirada(s) do site: <ids>` when any; the manifest keeps them.
  - `conferir`: passes `expired_keys` = published keys whose share id belongs to an expired open entry.
- [ ] Full suite green; commit(s) `feat(share): open links expire (default 1 day)`.

### Task 3: Worker enforces expiry

**Files:** Modify `deploy/share-worker/src/worker.js`; Tests `deploy/share-worker/test/worker.test.js` (fake R2 must support `head(key)` returning `{customMetadata}` / `null`).

- [ ] Tests first (`node:test`), for GET and HEAD, JSON and video, with and without `Range`:
  - no `expires-at` metadata → served as today (`public, max-age=300`);
  - future `expires-at` 100 s ahead → served with `Cache-Control: public, max-age=100` (never more than 300);
  - past or equal → 410, body `Este link expirou.`, `Cache-Control: no-store`, security headers present;
  - malformed (`'2026-12-09'`, `'amanhã'`, `''`) → 410;
  - video whose `a/<sid>.json` is missing → 404.
  - `/p/` routes unchanged.
- [ ] Implement in the `/a/` branch: from the `KEY_RE` match derive `sid`; `const meta = await env.BUCKET.head('a/' + sid + '.json')`; missing → `notFound()`; read `meta.customMetadata?.['expires-at']`; strict regex `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$` then `Date.parse`; expired/malformed → 410; else pass a `Cache-Control` of `public, max-age=${Math.min(300, secondsLeft)}` to `objectResponse`. Keep everything else (Range, If-Range, headers) as is. Use `Date.now()` through a small injectable clock only if the tests need it.
- [ ] `node --test deploy/share-worker/test/*.test.js` and the Python suite green; commit `feat(share-worker): open links answer 410 after they expire`.

### Task 4: Docs

**Files:** `docs/SHARING.md`, `CLAUDE.md`, `AGENTS.md` (only if it lists share commands), `docs/CHANGELOG.md`, `deploy/share-worker/README.md`.

- [ ] SHARING.md (pt-BR): how to create a link with `--valido` (default 1 day, `sempre`), extend with `alterar --valido`, cut with `alterar --aberta` (new link) or `remover`; that `publicar` removes expired entries; that the preview does not enforce expiry; a generic "limite por IP" section describing the Cloudflare rate-limiting rule (hostname placeholder, 10 s period, block 10 s, threshold 150) and why there is no per-person counter; video size note (~2.5 Mbps ≈ 1.1 GB/h per camera).
- [ ] CLAUDE.md code map: `manifest.py` (`expires_at`), `export.py`, `publish.py` (`--header-upload`), `check.py` (`expired_keys`), `share.py` (`--valido`), `transcode.py` (`MAXRATE`), Worker (`/a/` HEAD + 410 + capped max-age), intentional twin difference (preview ignores expiry). CHANGELOG entry.
- [ ] Full suite green; commit `docs(share): link expiry, rate limit and lighter videos`.
