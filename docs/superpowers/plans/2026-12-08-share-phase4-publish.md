# Share Phase 4 (publish) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish the shared trips from the owner's machine: render the real `wrangler.toml` from a local config, deploy the Worker, upload/delete R2 objects with rclone, check the live site, and document the whole runbook.

**Architecture:** Three new CLI subcommands in `src/sharing/share.py` (`implantar`, `publicar`, `conferir`) backed by small stdlib modules: `config.py` (local config + template rendering), `publish.py` (ordered rclone operations that update `manifest['published']` object by object), `check.py` (live HTTP checks without following redirects). The Worker gets the parked Phase 3 fixes. The owner's real values live only in the gitignored `working_data/share/config.json` and `deploy/share-worker/wrangler.toml`.

**Tech Stack:** Python 3.6+ stdlib (`subprocess`, `urllib.request`, `json`, `re`), external `rclone` and `wrangler` (v4, via PATH or `npx --yes wrangler@4`), Node `node:test` for the Worker.

**Spec:** `docs/superpowers/specs/2026-12-07-share-with-friends-design.md` (sections "Local side", "Cloudflare side", "Access configuration", "Testing", "Delivery" item 4).

## Global Constraints

- Repo is public: no real hostname, account id, Access team domain, `aud`, bucket name or e-mail in any tracked file. Tests and docs use placeholders (`viagens.example.com`, `example.cloudflareaccess.com`, `AUD_PLACEHOLDER`, `viagens-share`) or obviously fake values (`share.example.net`, `'0' * 32`, `'a' * 64`).
- Python 3.6 compatible: no `X | None`, no `list[str]`, no `capture_output`/`text=` in `subprocess.run` (use `stdout=subprocess.PIPE`, `universal_newlines=True`). Standard library only.
- CLI text in Portuguese; any user-facing error is a `CliError` → message on stderr, exit 2 (existing convention in `share.py`).
- Tests never call the network, `rclone` or `wrangler`: every external call goes through an injectable function.
- Only keys accepted by the object-key allowlist (`preview.KEY_RE.fullmatch(key)` or `key == stage.INDEX_KEY`) are ever passed to rclone.
- `manifest['published']` contract: `{key: digest}`; a key is written only after its upload succeeded and removed only after its delete succeeded; the manifest is saved after every operation; digests are opaque strings.
- Worker tests run with `node --test deploy/share-worker/test/*.test.js` (explicit file list; the directory form fails on Node 22).
- Full suite: `python3 -m unittest discover -s tests` must stay green.

## Review Focus

- Publish interrupted mid-way (rclone fails on the 3rd operation): `published` holds exactly the operations that succeeded, the manifest is saved, a rerun only does what is left. → test in Task 2.
- Missing config file or a config still holding a template placeholder: clear Portuguese error, exit 2, no rclone/wrangler call. → tests in Task 1 and Task 2.
- A `published` key outside the allowlist (hand-edited manifest, e.g. `a/../x` or `data/trips.json`): never handed to rclone; publish stops with an error before any operation. → test in Task 2.
- Visibility change or withdrawal: deletes run before any upload (privacy first), `p/index.json` is uploaded last. → test in Task 2.
- `conferir` facing a private URL that answers 200, or a network error: reported as FALHOU (exit 1), never a crash and never OK. → tests in Task 3.

---

### Task 1: Local config, `wrangler.toml` rendering and `implantar`

**Files:**
- Create: `src/sharing/config.py`
- Modify: `src/sharing/share.py` (new `implantar` subcommand, `paths['config']`, injectable `runner`)
- Test: `tests/test_share_config.py`, `tests/test_share_cli.py` (extend; reuse its `invoke` helper and `fake_transcoder`)

**Interfaces:**
- Produces:
  - `class ConfigError(Exception)`
  - `load_config(path: Path) -> Dict[str, str]`: keys `hostname`, `account_id`, `bucket`, `rclone_remote`, `access_team_domain`, `access_aud` (required) and `worker_name` (optional, default `'viagens-share'`).
  - `render_wrangler(template: str, config: Dict[str, str], assets_dir: str) -> str`
  - `TEMPLATE_PATH = ROOT / 'deploy/share-worker/wrangler.template.toml'`, `RENDERED_PATH = ROOT / 'deploy/share-worker/wrangler.toml'`
  - In `share.py`: `run_command(cmd: List[str], cwd: Path) -> int` (inherits stdout/stderr, returns the exit code; `OSError` → `CliError`), `wrangler_command() -> List[str]`, and `main(..., runner=run_command)`.

- [ ] **Step 1: Write the failing tests** (`tests/test_share_config.py`)

  - `test_load_config_valid`: writes `{"hostname": "share.example.net", "account_id": "0"*32, "bucket": "trips-bucket", "rclone_remote": "r2share", "access_team_domain": "team.cloudflareaccess.com", "access_aud": "a"*64}` → returns those values plus `worker_name == 'viagens-share'`.
  - `test_load_config_missing_file`: `ConfigError` whose message contains `config.json` and `docs/SHARING.md`.
  - `test_load_config_missing_key` / `test_load_config_bad_value`: one test per key with a bad value (`hostname` `"bad host"`, `account_id` `"xyz"`, `bucket` `"Bucket_With_Caps"`, `rclone_remote` `"r2:share"`, `access_team_domain` `"team.example.com"`, `access_aud` `"short"`, `worker_name` `"Bad Name"`) → `ConfigError` naming the key.
  - `test_load_config_rejects_placeholders`: `hostname` `viagens.example.com`, `access_team_domain` `example.cloudflareaccess.com`, `access_aud` `AUD_PLACEHOLDER` each → `ConfigError` mentioning "exemplo"/placeholder.
  - `test_render_replaces_every_placeholder`: renders the real template file; output contains `pattern = "share.example.net"`, `bucket_name = "trips-bucket"`, `ACCESS_TEAM_DOMAIN = "team.cloudflareaccess.com"`, `ACCESS_AUD = "aaaa…"`, `account_id = "000…"`, `name = "viagens-share"`, `directory = "<assets_dir>"`, `workers_dev = false`, `preview_urls = false`; and none of `viagens.example.com`, `example.cloudflareaccess.com`, `AUD_PLACEHOLDER`.
  - `test_render_fails_when_template_drifted`: template missing the `ACCESS_AUD` line → `ConfigError`.
  - `test_rendered_path_is_gitignored`: `git check-ignore deploy/share-worker/wrangler.toml` exits 0 (skip if `git` missing).

  CLI tests (`implantar`), with a fake `runner` recording `(cmd, cwd)` and returning 0:
  - `test_implantar_renders_and_deploys`: valid config in `--pasta`; after `main(['implantar', '--pasta', tmp])`: `tmp/shell/index.html` and `tmp/shell/share-config.js` exist, the rendered file was written (patch `RENDERED_PATH` to a temp path), runner called once with `wrangler_command() + ['deploy', '--config', str(rendered)]` and `cwd == ROOT / 'deploy/share-worker'`; exit 0.
  - `test_implantar_simular_uses_dry_run`: `--simular` → command ends with `['deploy', '--config', str(rendered), '--dry-run']`.
  - `test_implantar_without_config_exits_2`: no config → exit 2, runner never called.
  - `test_implantar_propagates_failure`: runner returns 1 → exit 2 with message containing `wrangler`.
  - `test_wrangler_command`: env `WRANGLER="/x/wrangler --flag"` → `['/x/wrangler', '--flag']`; without env and with `shutil.which` patched to return a path → `['wrangler']`; with `which` → None → `['npx', '--yes', 'wrangler@4']`.

- [ ] **Step 2: Run tests to verify they fail**

  Run: `python3 -m unittest tests.test_share_config -v`
  Expected: FAIL (`ModuleNotFoundError: src.sharing.config`).

- [ ] **Step 3: Implement `src/sharing/config.py`**

  Validation regexes (full match): `hostname` `[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+`; `account_id` `[0-9a-f]{32}`; `bucket` `[a-z0-9][a-z0-9-]{1,61}[a-z0-9]`; `rclone_remote` `[A-Za-z0-9_-]+`; `access_team_domain` `[a-z0-9-]+\.cloudflareaccess\.com` (same as the Worker's `TEAM_RE`); `access_aud` `[0-9a-f]{64}` (Worker's `AUD_RE`); `worker_name` `[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?`. Placeholders rejected: `viagens.example.com`, `example.cloudflareaccess.com`, `AUD_PLACEHOLDER`. Messages in Portuguese, e.g. `'Configuração {path}: valor inválido em "{key}".'`; missing file: `'Configuração não encontrada em {path}. Veja docs/SHARING.md (seção Configuração).'`.

  `render_wrangler` replaces these exact template lines, each of which must occur exactly once (else `ConfigError('Modelo wrangler.template.toml mudou: ...')`):
  `name = "viagens-share"` → `name = "<worker_name>"` followed by a new line `account_id = "<account_id>"`;
  `routes = [{ pattern = "viagens.example.com", custom_domain = true }]`;
  `directory = "../../working_data/share/shell"` → `directory = "<assets_dir>"` (`assets_dir` must not contain `"` or `\`; `ConfigError` otherwise);
  `bucket_name = "viagens-share"`; `ACCESS_TEAM_DOMAIN = "example.cloudflareaccess.com"`; `ACCESS_AUD = "AUD_PLACEHOLDER"`.
  After rendering, assert none of the three placeholders remains. Prepend a header comment `# Gerado por "share implantar" a partir de wrangler.template.toml. Não versionar.`

- [ ] **Step 4: Add `implantar [--simular]` to `share.py`**

  `cmd_implantar(args, paths, out, runner)`: `load_config(paths['config'])` (`ConfigError` → `CliError`), `build_shell(ROOT / 'web', paths['shell'])`, `assets_dir = os.path.relpath(paths['shell'], RENDERED_PATH.parent)`, write the rendered text to `RENDERED_PATH`, run `wrangler_command() + ['deploy', '--config', str(RENDERED_PATH)] (+ ['--dry-run'])` with `cwd=RENDERED_PATH.parent`; non-zero → `CliError('wrangler terminou com código {n}.')`. Print `Worker implantado em https://<hostname>/` (or `Simulação do wrangler concluída (nada foi implantado).`). `paths['config'] = pasta / 'config.json'`. Help text: `'monta o app (shell) e implanta o Worker na Cloudflare com o wrangler'`; `--simular`: `'só valida com wrangler deploy --dry-run'`.

- [ ] **Step 5: Run tests to verify they pass**

  Run: `python3 -m unittest discover -s tests`
  Expected: OK.

- [ ] **Step 6: Commit**

  `git commit -m "feat(share): local config, wrangler.toml rendering and implantar"`

---

### Task 2: `publicar` (rclone upload/delete with per-object state)

**Files:**
- Create: `src/sharing/publish.py`
- Modify: `src/sharing/share.py` (new `publicar` subcommand, injectable `ask`)
- Test: `tests/test_share_publish.py`, CLI tests in `tests/test_share_cli.py`

**Interfaces:**
- Consumes: `load_config` (Task 1), `run_command`/`runner(cmd, cwd) -> int` (Task 1), `build_staging`, `plan_publish`, `format_plan`, `INDEX_KEY` (`stage.py`), `KEY_RE` (`preview.py`), `save_manifest` (`manifest.py`).
- Produces:
  - `class PublishError(Exception)`
  - `allowed_key(key: str) -> bool`
  - `order_operations(plan: Dict[str, List[str]]) -> List[Tuple[str, str]]`: `('delete', key)` for every delete (sorted), then `('upload', key)` for videos (`/v/` in key), then other entry JSON, then `('upload', 'p/index.json')` if present. Raises `PublishError` if any key fails `allowed_key`.
  - `remote_path(config: Dict[str, str], key: str) -> str` → `'{rclone_remote}:{bucket}/{key}'`
  - `rclone_command() -> str`: env `RCLONE` or `'rclone'`.
  - `publish(operations, desired, manifest, save: Callable[[], None], config, runner) -> Dict[str, int]` → `{'uploaded': n, 'deleted': m}`.

- [ ] **Step 1: Write the failing tests** (`tests/test_share_publish.py`, fake runner records commands and returns a scripted exit code per call)

  - `test_order_deletes_first_index_last`: plan `{'upload': ['p/index.json', 'p/<sid>.json', 'p/v/<sid>_front.mp4'], 'delete': ['a/<old>.json', 'a/v/<old>_rear.mp4'], 'unchanged': []}` → deletes (sorted) first, then the video, then `p/<sid>.json`, then `p/index.json`.
  - `test_order_rejects_key_outside_allowlist`: delete list containing `'a/../x'` or `'data/trips.json'` → `PublishError`; nothing returned.
  - `test_upload_command`: one upload → runner got `[rclone_command(), 'copyto', '--s3-no-check-bucket', desired[key]['path'], 'r2share:trips-bucket/' + key]`; afterwards `manifest['published'][key] == desired[key]['digest']`; `save` called once.
  - `test_delete_command`: one delete → `[rclone_command(), 'deletefile', 'r2share:trips-bucket/' + key]`; key removed from `published`; `save` called.
  - `test_delete_missing_object_counts_as_done`: runner returns 4 (rclone "file not found") for the delete → treated as success.
  - `test_failure_stops_and_keeps_progress`: three operations, runner returns 0, 0, 1 → `PublishError` mentioning the third key; `published` reflects exactly the first two; `save` called twice; the third key unchanged.
  - `test_rclone_not_found`: runner raises `OSError` → `PublishError` containing `rclone`.

  CLI tests (fake transcoder like the existing `preparar` tests, fake runner, fake `ask`):
  - `test_publicar_simular_does_nothing`: prints the plan, runner never called, manifest unchanged.
  - `test_publicar_asks_and_aborts_on_no`: `ask` returns `'n'` → prints `Nada foi publicado.`, exit 0, runner not called.
  - `test_publicar_sim_skips_question_and_updates_manifest`: `--sim` → `ask` never called; on disk `manifest.json` `published` has every desired key with its digest; output has `Enviado(s): N` and mentions `conferir`.
  - `test_publicar_nothing_to_do`: second run with everything published → `Nada a publicar.`, runner not called.
  - `test_publicar_without_config_exits_2`: no runner call, no staging rebuild.

- [ ] **Step 2: Run tests to verify they fail**

  Run: `python3 -m unittest tests.test_share_publish -v`
  Expected: FAIL (`ModuleNotFoundError: src.sharing.publish`).

- [ ] **Step 3: Implement `src/sharing/publish.py`**

  Each operation: build the command, `runner(cmd, ROOT)`; exit 0 (or 4 for `deletefile`) = success → update `manifest['published']`, call `save()`; otherwise raise `PublishError('Falha ao {enviar|remover} {key} (rclone saiu com código {n}). O que já foi feito ficou registrado; rode publicar de novo.')`. `OSError` → `PublishError('rclone não encontrado ...')`.

- [ ] **Step 4: Add `publicar [--simular] [--sim]` to `share.py`**

  Flow: `load_config` → trips → manifest → `resolve_entries` → `build_staging` → `plan_publish` → print `format_plan` → `--simular`: print `Simulação: nada foi enviado.` and return 0 → nothing to upload/delete: `Nada a publicar.` → unless `--sim`, `ask('Publicar no bucket {bucket}? [s/N] ')`; answers `s`, `sim`, `y`, `yes` (case-insensitive, stripped) continue, anything else prints `Nada foi publicado.` → `order_operations` → `publish(..., save=lambda: save_manifest(paths['manifest'], manifest))` → print `Enviado(s): {uploaded}; removido(s): {deleted}.` and `Confira o site com: python3 -m src.sharing.share conferir`. `PublishError` → `CliError`. `EOFError` from `ask` = no. `main(..., ask=input)`. Help: `'envia ao R2 o que mudou desde a última publicação e remove o que saiu'`.

- [ ] **Step 5: Run tests to verify they pass**

  Run: `python3 -m unittest discover -s tests`
  Expected: OK.

- [ ] **Step 6: Commit**

  `git commit -m "feat(share): publicar uploads and deletes objects with rclone"`

---

### Task 3: `conferir` (live checks)

**Files:**
- Create: `src/sharing/check.py`
- Modify: `src/sharing/share.py` (new `conferir` subcommand, injectable `fetch`)
- Test: `tests/test_share_check.py`, CLI test in `tests/test_share_cli.py`

**Interfaces:**
- Consumes: `load_config` (Task 1), `load_manifest`.
- Produces:
  - `http_fetch(url: str, headers: Dict[str, str]) -> Tuple[int, Dict[str, str]]`: GET with `urllib.request`, **never follows redirects** (custom `HTTPRedirectHandler` returning `None`), timeout 15 s, reads at most 64 KiB of the body, returns status and lower-cased headers; `HTTPError` → its status and headers.
  - `run_checks(hostname: str, published: Dict[str, str], fetch) -> List[Tuple[bool, str, str]]` → `(ok, description, detail)`; a `fetch` exception becomes `(False, description, str(exc))`.

- [ ] **Step 1: Write the failing tests** (fake `fetch` driven by a dict `url → (status, headers)` or an exception)

  Checks expected, in this order, against `https://<hostname>`:
  1. `/` → 200 and headers: `content-security-policy` contains `frame-ancestors 'none'`, `x-robots-tag` contains `noindex`, `strict-transport-security` present, `x-content-type-options == 'nosniff'`.
  2. `/robots.txt` → 200.
  3. `/nao-existe` → 404.
  4. `/p/index.json` without login → status in `(302, 303, 401, 403)`; if 302/303, `location` host ends with `.cloudflareaccess.com` or the path contains `/cdn-cgi/access/`.
  5. `/p/entrar?volta=` without login → same rule as 4.
  6. For every `published` key starting with `p/` (excluding `p/index.json`): same rule as 4 (videos requested with `Range: bytes=0-1`).
  7. For every `a/*.json` key: 200. For every `a/v/*.mp4` key with `Range: bytes=0-1`: 206 and `content-range` starts with `bytes 0-1/`.

  Tests: `test_all_ok`; `test_private_200_is_failure` (a `p/` video answering 200 → that check False, detail contains `200`); `test_redirect_elsewhere_is_failure` (302 to `https://evil.example/`); `test_network_error_is_failure` (fetch raises `URLError`); `test_missing_security_header_is_failure`; `test_open_video_without_range_support_is_failure` (200 instead of 206); `test_no_redirect_following` (build the opener from `http_fetch`'s handler and assert `redirect_request(...)` returns `None`).

  CLI: `test_conferir_exit_codes`: all OK → prints `OK` lines and exit 0; one failure → line starting `FALHOU`, exit 1; missing config → exit 2.

- [ ] **Step 2: Run tests to verify they fail**

  Run: `python3 -m unittest tests.test_share_check -v`
  Expected: FAIL (module missing).

- [ ] **Step 3: Implement `check.py` and `cmd_conferir(args, paths, out, fetch)`**

  Output one line per check: `OK      <descrição>` or `FALHOU  <descrição>: <detalhe>`, then `Tudo certo.` or `{n} verificação(ões) falharam.`; exit 0 / 1. Help: `'confere o site publicado: cabeçalhos, privadas bloqueadas sem login e abertas acessíveis'`. `main(..., fetch=check.http_fetch)`.

- [ ] **Step 4: Run tests to verify they pass**

  Run: `python3 -m unittest discover -s tests`
  Expected: OK.

- [ ] **Step 5: Commit**

  `git commit -m "feat(share): conferir checks the live site"`

---

### Task 4: Worker follow-ups parked in Phase 3

**Files:**
- Modify: `deploy/share-worker/src/ranges.js`, `deploy/share-worker/src/access.js`
- Test: `deploy/share-worker/test/ranges.test.js`, `deploy/share-worker/test/access.test.js`, `deploy/share-worker/test/worker.test.js`

**Interfaces:** none new; behaviour changes only.

- [ ] **Step 1: Write the failing tests**

  - ranges: `If-Range equal to the ETag keeps the 206`; `If-Range with another ETag serves the whole object (200)`; `If-Range with a date serves 200` (only strong ETag comparison; `httpEtag` of the fake head).
  - access (fake clock + fake `fetchJwks`): `stale keys are reused when the refresh fails` (fetch OK at t0; at t0 + 61 min the fetch throws → a token signed with the cached kid still verifies); `stale keys expire after 24 h` (at t0 + 25 h with fetch failing → `{ok:false, reason:'jwks'}`); `a failing refresh is retried at most once per 60 s` (two verifications 10 s apart during the outage → `fetchJwks` called once for both).
  - worker: `OPTIONS is 405 with Allow: GET, HEAD`; `HEAD /p/index.json without token is 403 and never touches the bucket`.

- [ ] **Step 2: Run tests to verify they fail**

  Run: `node --test deploy/share-worker/test/*.test.js`
  Expected: the new ranges/access tests FAIL (worker ones may already pass; keep them as regression tests).

- [ ] **Step 3: Implement**

  - `objectResponse`: if the request has `If-Range` and its value is not exactly `head.httpEtag`, ignore `Range` (full 200).
  - `access.js`: new constant `JWKS_STALE_MAX_MS = 24 * 60 * 60 * 1000`. In `findKey`, when the TTL has expired: if `now - state.attemptedAt < JWKS_REFETCH_MIN_MS` and the cache is within `JWKS_STALE_MAX_MS` of `fetchedAt`, use the cached keys without fetching; otherwise set `attemptedAt = now` and try `loadJwks`; on failure fall back to the cached keys while `now - fetchedAt <= JWKS_STALE_MAX_MS`, else fail closed (`reason 'jwks'`).
  - Ruling kept from Phase 3: head + get per ranged request stays (R2 class B reads are free up to 10 M/month; one shared trip view is a few hundred requests). Add a one-line comment in `objectResponse` saying so.

- [ ] **Step 4: Run tests to verify they pass**

  Run: `node --test deploy/share-worker/test/*.test.js && python3 -m unittest discover -s tests`
  Expected: all pass.

- [ ] **Step 5: Commit**

  `git commit -m "fix(share-worker): If-Range, stale JWKS on refresh failure, method tests"`

---

### Task 5: Runbook and docs

**Files:**
- Create: `docs/SHARING.md` (Portuguese)
- Modify: `deploy/share-worker/README.md` (section "Deploy" → points to `docs/SHARING.md` and `share implantar`), `CLAUDE.md` (Quick Start lines for `implantar`/`publicar`/`conferir`; `src/sharing/` code map: `config.py`, `publish.py`, `check.py`; phase list now 1-4), `AGENTS.md` (consistent), `docs/CHANGELOG.md`.

- [ ] **Step 1: Write `docs/SHARING.md`** with sections:
  1. Visão geral (Mermaid flowchart: `adicionar/alterar/remover → preparar → implantar (wrangler) → publicar (rclone → R2) → conferir`; visitors → Access → Worker → R2).
  2. Pré-requisitos: `ffmpeg`, `rclone`, Node 22 + `wrangler` 4 (PATH, env `WRANGLER`, or automatic `npx --yes wrangler@4`), `wrangler login`.
  3. Configuração única na Cloudflare, step by step: ativar R2; criar bucket (privado, sem acesso público `r2.dev`); token R2 "Object Read & Write" limitado ao bucket → `rclone config create <remote> s3 provider=Cloudflare access_key_id=… secret_access_key=… endpoint=https://<ACCOUNT_ID>.r2.cloudflarestorage.com acl=private no_check_bucket=true`; Zero Trust: login methods One-time PIN + Google; aplicativo self-hosted com domínio `viagens.example.com/p` (protege `/p` e tudo abaixo), política Allow por lista de e-mails, sessão 7 dias; copiar o `aud`.
  4. `working_data/share/config.json` example with placeholders only (all keys of Task 1), what each is and where to find it.
  5. Uso: primeira vez (`implantar`, `publicar`, `conferir`); dia a dia (adicionar/alterar/remover → `publicar`); quando o código do site/Worker muda (`implantar`).
  6. Amigos: convidar (adicionar e-mail na política), remover (tirar da política + revogar sessões em Zero Trust → Users), duração da sessão.
  7. Retirar uma entrada (`remover` + `publicar`; abertas podem ficar até 5 min no cache do navegador).
  8. Checklist manual (spec "Testing"): anônimo recebe login/403 em `/p/index.json`, `/p/<sid>.json`, vídeo `/p/v/…`; `*.workers.dev` inacessível; link aberto toca e avança; amigo removido é recusado após a sessão; entrada retirada dá 404; cabeçalhos presentes (`conferir`); Safari/iPhone e Firefox tocam o vídeo.
  9. Custos (R2 10 GB grátis, depois ~US$ 0,015/GB-mês; Access até 50 usuários grátis) e problemas comuns (`conferir` FALHOU em `/p/` → aplicativo Access ausente; 403 em tudo de `/p/` mesmo logado → `aud`/equipe errados no config; vídeo não avança → Range).
- [ ] **Step 2: Update the other docs** listed above; no real values anywhere.
- [ ] **Step 3: Verify**: `python3 -m unittest discover -s tests` OK and a `git grep` for the owner's real hostname, account id, team domain and `aud` (taken from the local, gitignored config) finds nothing, and every `cloudflareaccess.com` hit is a placeholder or a test fake.
- [ ] **Step 4: Commit** `git commit -m "docs: share publishing runbook"`

---

### Task 6: Live deployment and verification (controller with the owner; not a subagent task)

Done by the controller with the Cloudflare connection and the owner's approval; nothing from this task is committed except fixes found along the way (each through the normal TDD/commit path).

- [ ] Owner: enable R2 in the dashboard (needs a payment method) and create the bucket-scoped R2 API token; configure the rclone remote locally (secrets never shown in the conversation).
- [ ] Controller (Cloudflare API): create the private bucket; add the One-time PIN login method; create the Access app for `<host>/p` with an Allow policy (owner's e-mail first), session 7 days, login methods OTP + Google; read its `aud`.
- [ ] Write `working_data/share/config.json`; `share implantar --simular`, then `share implantar`.
- [ ] Confirm in the account: custom domain attached, `workers_dev`/preview URLs off (request to the `*.workers.dev` URL fails), `html_handling = "none"` serves `/` correctly.
- [ ] `share publicar`, then `share conferir` (all OK).
- [ ] Headless Chrome on the real host: open entry plays and seeks (206), private hash shows the login landing, `/p/entrar` reaches the Access login page; zero CSP violations.
- [ ] Owner: log in on the phone (e-mail code and Google), open the private entry; test Safari playback.
- [ ] Record results and any remaining manual items in the PR description.
