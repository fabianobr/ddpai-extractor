# Share with friends — Phase 1 (local export) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local `share` CLI that records which index entries are shared (open/private, cameras), and prepares a staging tree (sanitized JSON + transcoded, audio-less videos) plus a publish plan, with no network access.

**Architecture:** New package `src/sharing/` with four focused modules (manifest, export, transcode, stage) and a CLI module. Everything it writes lives under `working_data/share/` (gitignored). Staging mirrors the future R2 keys (`a/…`, `p/…`), so Phase 4 only has to sync it.

**Tech Stack:** Python 3 standard library, ffmpeg/ffprobe (external, mocked in tests), `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-07-share-with-friends-design.md`

## Global Constraints

- Branch `feature/share-export` from `develop`; Conventional Commits; tests first; run `python3 -m unittest discover -s tests -v` before the PR.
- Python standard library only. ffmpeg/ffprobe are called via `subprocess`; unit tests mock them.
- Nothing personal in tracked files: tests use synthetic trips only; outputs only under `working_data/share/`.
- Share id: 128 random bits, base64url, 22 chars (`secrets.token_urlsafe(16)`). It replaces the trip id in every published name and field.
- Visibility `open` → key prefix `a`; `private` → `p`. Keys: `{prefix}/{sid}.json`, `{prefix}/v/{sid}_{camera}.mp4`, `p/index.json`.
- Camera names internally `front` / `rear`; in the CLI `dianteira` / `traseira`. CLI text and errors in Portuguese.
- Video: libx264, `scale=-2:720`, CRF and preset from `build_database.VIDEO_CRF` / `VIDEO_PRESET` / `OUTPUT_HEIGHT` (import them, do not copy), `-pix_fmt yuv420p`, `-an`, `-movflags +faststart`. Output duration within 1.0 s of the source.
- R2 free tier for the size warning: `10 * 10**9` bytes.
- Phase 1 never uploads and never updates `manifest['published']`.

## Review Focus

- A manifest entry whose trip id is no longer in `data/trips.json` (a re-import replaced it): `preparar` must stop with a message naming every missing id and write nothing — Task 4 test `test_missing_trip_lists_all_ids`.
- The merged video for a chosen camera is missing on disk: fail before any transcoding starts, naming the file — Task 4 test `test_missing_video_fails_before_transcoding`.
- ffmpeg interrupted or producing a short file: no partial file may enter the cache and be reused later — Task 3 tests `test_failed_run_leaves_no_cache_file`, `test_short_output_is_rejected`.
- Switching an entry from private to open: the old `p/` keys must be in the delete list and the private share id must not appear anywhere under `a/` — Task 4 test `test_visibility_change_deletes_old_keys`.
- A hand-edited or corrupt manifest (bad JSON, unknown visibility): clear error, the file is not overwritten — Task 1 test `test_invalid_manifest_is_rejected_not_overwritten`.

---

### Task 1: Manifest

**Files:**
- Create: `src/sharing/__init__.py` (empty), `src/sharing/manifest.py`
- Test: `tests/test_share_manifest.py`

**Interfaces:**
- Produces (`src/sharing/manifest.py`):
  - `CAMERAS = ('front', 'rear')`, `VISIBILITIES = ('open', 'private')`, `PREFIX = {'open': 'a', 'private': 'p'}`
  - `class ManifestError(ValueError)`
  - `new_share_id() -> str`
  - `empty_manifest() -> dict` → `{'version': 1, 'entries': [], 'published': {}}`
  - `load_manifest(path: Path) -> dict` (missing file → `empty_manifest()`)
  - `save_manifest(path: Path, manifest: dict) -> None` (atomic: temp file in the same dir + `os.replace`; creates parent dirs)
  - `find_entry(manifest: dict, trip_id: str) -> dict | None`
  - `add_entry(manifest: dict, trip: dict, visibility: str, cameras: list[str], title: str | None = None) -> dict`
  - `update_entry(manifest: dict, trip: dict, visibility: str | None = None, cameras: list[str] | None = None, title: str | None = None) -> dict`
  - `remove_entry(manifest: dict, trip_id: str) -> dict`
  - Entry shape: `{'trip_id': str, 'share_id': str, 'visibility': 'open'|'private', 'cameras': [..], 'title': str|None}`; `trip_id` is `str(trip['id'])`.

- [ ] **Step 1: Write the failing tests**

```python
TRIP = {'id': '20261201080000', 'video_front': 'merged_videos/x_front.mp4', 'video_rear': None}

def test_share_id_is_22_char_base64url_and_unique(self):
    ids = {new_share_id() for _ in range(200)}
    self.assertEqual(len(ids), 200)
    for sid in ids:
        self.assertRegex(sid, r'^[A-Za-z0-9_-]{22}$')

def test_add_entry_records_choice(self):
    m = empty_manifest()
    e = add_entry(m, TRIP, 'private', ['front'], title='Serra')
    self.assertEqual(e['trip_id'], '20261201080000')
    self.assertEqual((e['visibility'], e['cameras'], e['title']), ('private', ['front'], 'Serra'))
    self.assertIs(find_entry(m, '20261201080000'), e)

def test_add_rejects_duplicate_unknown_visibility_and_camera_without_video(self):
    m = empty_manifest(); add_entry(m, TRIP, 'open', ['front'])
    with self.assertRaises(ManifestError): add_entry(m, TRIP, 'open', ['front'])
    m2 = empty_manifest()
    with self.assertRaises(ManifestError): add_entry(m2, TRIP, 'public', ['front'])
    with self.assertRaises(ManifestError): add_entry(m2, TRIP, 'open', ['rear'])   # no rear video
    with self.assertRaises(ManifestError): add_entry(m2, TRIP, 'open', ['side'])

def test_visibility_change_issues_new_share_id(self):
    m = empty_manifest(); e = add_entry(m, TRIP, 'private', ['front']); old = e['share_id']
    update_entry(m, TRIP, cameras=[])
    self.assertEqual(e['share_id'], old)              # other changes keep the id
    update_entry(m, TRIP, visibility='open')
    self.assertNotEqual(e['share_id'], old)

def test_remove_and_round_trip(self):  # save_manifest + load_manifest give an equal dict; remove_entry of unknown id raises ManifestError

def test_invalid_manifest_is_rejected_not_overwritten(self):
    # write '{"version": 1, "entries": [{"trip_id": "1", "share_id": "x", "visibility": "public", "cameras": []}], "published": {}}'
    # and then 'not json'; each: load_manifest raises ManifestError whose message contains the path;
    # the file's bytes are unchanged afterwards.
```

- [ ] **Step 2: Run to verify they fail**

Run: `python3 -m unittest tests.test_share_manifest -v`
Expected: FAIL / ERROR (`ModuleNotFoundError: src.sharing`)

- [ ] **Step 3: Implement `src/sharing/manifest.py` with the interfaces above**

`load_manifest` validates: `version == 1`, every entry has the five keys, `visibility` in `VISIBILITIES`, every camera in `CAMERAS`, unique `trip_id` and `share_id`. Error messages in Portuguese.

- [ ] **Step 4: Run to verify they pass**

Run: `python3 -m unittest tests.test_share_manifest -v` → all OK

- [ ] **Step 5: Commit** — `feat(share): manifest of shared entries`

---

### Task 2: Sanitized export

**Files:**
- Create: `src/sharing/export.py`
- Test: `tests/test_share_export.py`

**Interfaces:**
- Consumes: `PREFIX`, `CAMERAS` from Task 1; entry shape from Task 1.
- Produces (`src/sharing/export.py`):
  - `TRIP_FIELDS = ('label', 'date', 'duration_min', 'distance_km', 'max_speed', 'avg_speed', 'points', 'idle_segments', 'video_duration_s', 'start_timestamp', 'video_sync', 'video_status', 'kind', 'position_source', 'estimated_points')` — copied when present; nothing else is copied.
  - `data_key(entry: dict) -> str` → `'{prefix}/{sid}.json'`
  - `video_key(entry: dict, camera: str) -> str` → `'{prefix}/v/{sid}_{camera}.mp4'`
  - `sanitize_trip(trip: dict, entry: dict) -> dict`
  - `entry_document(trip: dict, entry: dict) -> dict` → `{'version': 1, 'trips': [sanitize_trip(...)]}` (same `trips` list shape the page already loads)
  - `index_item(trip: dict, entry: dict) -> dict` → keys `id, visibility, data, label, date, start_timestamp, duration_min, distance_km, kind, cameras`
  - `build_private_index(pairs: list[tuple[dict, dict]]) -> dict` → `{'version': 1, 'trips': [index_item...]}`, newest `start_timestamp` first (missing timestamp last)

- [ ] **Step 1: Write the failing tests**

```python
def test_sanitize_keeps_only_allowed_fields_and_replaces_id(self):
    out = sanitize_trip(full_trip(), entry(visibility='private', cameras=['front', 'rear']))
    self.assertEqual(out['id'], SID)
    self.assertEqual(set(out) - set(TRIP_FIELDS), {'id', 'video_front', 'video_rear'})
    for leaked in ('video_notes', 'gps_points_count', 'sparse_timestamps', 'video_duration_status'):
        self.assertNotIn(leaked, out)
    blob = json.dumps(out)
    self.assertNotIn('20261201080000', blob)      # original id
    self.assertNotIn('merged_videos', blob)       # original paths

def test_video_paths_point_to_share_keys(self):
    out = sanitize_trip(full_trip(), entry(visibility='open', cameras=['front', 'rear']))
    self.assertEqual(out['video_front'], f'a/v/{SID}_front.mp4')
    self.assertEqual(out['video_rear'], f'a/v/{SID}_rear.mp4')

def test_omitted_camera_is_null_everywhere(self):
    out = sanitize_trip(full_trip(), entry(cameras=['front']))
    self.assertIsNone(out['video_rear'])
    self.assertIsNone(out['video_sync']['rear'])
    self.assertEqual(out['video_sync']['front'], full_trip()['video_sync']['front'])
    self.assertEqual(out['video_status'], 'no_rear')
    self.assertEqual(sanitize_trip(full_trip(), entry(cameras=[]))['video_status'], 'no_videos')
    self.assertEqual(sanitize_trip(full_trip(), entry(cameras=['front', 'rear']))['video_status'], 'ok')  # original kept

def test_title_overrides_label(self):  # entry title 'Serra' → out['label'] == 'Serra'; title None → original label

def test_input_trip_not_mutated(self):  # deep copy of full_trip() equal before and after sanitize_trip

def test_private_index_lists_both_visibilities_newest_first(self):
    idx = build_private_index([(trip_at('2026-12-01T08:00:00'), entry_open), (trip_at('2026-12-02T08:00:00'), entry_private)])
    self.assertEqual([t['visibility'] for t in idx['trips']], ['private', 'open'])
    self.assertEqual(idx['trips'][1]['data'], f'a/{entry_open["share_id"]}.json')
    self.assertEqual(idx['trips'][0]['kind'], 'trip')   # missing kind defaults to 'trip'
```

`full_trip()` is a synthetic trip with every field of the CLAUDE.md schema (including `video_notes`, `sparse_timestamps`, `video_sync` with `front`/`rear` lists, `video_status: 'ok'`) and made-up coordinates.

- [ ] **Step 2: Run to verify they fail** — `python3 -m unittest tests.test_share_export -v` → ERROR (module missing)

- [ ] **Step 3: Implement `src/sharing/export.py`**

`video_status` rule: both cameras chosen → original value; only `front` → `'no_rear'`; only `rear` → `'no_front'`; none → `'no_videos'`. `video_sync` is deep-copied and the omitted camera's list set to `None`; when the trip has no `video_sync` it stays absent.

- [ ] **Step 4: Run to verify they pass** — all OK

- [ ] **Step 5: Commit** — `feat(share): sanitized trip export and private index`

---

### Task 3: Transcode with cache

**Files:**
- Create: `src/sharing/transcode.py`
- Test: `tests/test_share_transcode.py`

**Interfaces:**
- Consumes: `OUTPUT_HEIGHT`, `VIDEO_CRF`, `VIDEO_PRESET` from `src.extraction.build_database`.
- Produces (`src/sharing/transcode.py`):
  - `TRANSCODE_VERSION = 1`, `DURATION_TOLERANCE_S = 1.0`
  - `class TranscodeError(RuntimeError)`
  - `cache_key(src: Path) -> str` — first 32 hex chars of sha256 over `f'{src.resolve()}|{size}|{mtime_ns}|{TRANSCODE_VERSION}|{OUTPUT_HEIGHT}|{VIDEO_CRF}|{VIDEO_PRESET}'`
  - `transcode_command(src: Path, dst: Path) -> list[str]`
  - `probe_duration(path: Path, runner=subprocess.run) -> float` (ffprobe `-show_entries format=duration -of csv=p=0`)
  - `ensure_transcoded(src: Path, cache_dir: Path, runner=subprocess.run, probe=probe_duration, notify=print) -> tuple[Path, str]` → `(cache_dir / f'{key}.mp4', key)`

- [ ] **Step 1: Write the failing tests**

```python
def test_command_has_required_settings(self):
    cmd = transcode_command(Path('in.mp4'), Path('out.part'))
    self.assertEqual(cmd[0], 'ffmpeg')
    for flag in (['-c:v', 'libx264'], ['-crf', str(VIDEO_CRF)], ['-preset', VIDEO_PRESET],
                 ['-vf', f'scale=-2:{OUTPUT_HEIGHT}'], ['-pix_fmt', 'yuv420p'],
                 ['-movflags', '+faststart'], ['-f', 'mp4'], ['-map', '0:v:0']):
        self.assertTrue(contains_run(cmd, flag), flag)
    self.assertIn('-an', cmd)
    self.assertNotIn('-c:a', cmd)
    self.assertEqual(cmd[-1], 'out.part')

def test_cache_key_changes_with_file(self):  # same file → same key; touch with new mtime → different key

def test_cache_hit_skips_ffmpeg(self):
    # pre-create cache_dir/<key>.mp4; runner = Mock(); ensure_transcoded(...) returns that path; runner.assert_not_called()

def test_success_renames_part_into_cache(self):
    # runner writes bytes to cmd[-1] and returns returncode 0; probe returns 120.0 for src and 120.4 for the output
    # → result path exists, no '*.part' left in cache_dir

def test_failed_run_leaves_no_cache_file(self):
    # runner writes a partial file then returns returncode 1 → TranscodeError; cache_dir has no files at all

def test_short_output_is_rejected(self):
    # probe: src 120.0, output 100.0 → TranscodeError mentioning both durations; cache_dir has no files
```

- [ ] **Step 2: Run to verify they fail** — `python3 -m unittest tests.test_share_transcode -v` → ERROR

- [ ] **Step 3: Implement `src/sharing/transcode.py`**

Write to `cache_dir / f'{key}.mp4.part'`, then `os.replace` to the final name only after returncode 0 and the duration check; delete the `.part` on any failure (also on `KeyboardInterrupt`, then re-raise). No subprocess timeout (interactive command; Ctrl+C stops it). `notify` prints one line before (`Convertendo <nome> …`) and one after.

- [ ] **Step 4: Run to verify they pass** — all OK

- [ ] **Step 5: Commit** — `feat(share): cached H.264 720p transcode without audio`

---

### Task 4: Staging tree and publish plan

**Files:**
- Create: `src/sharing/stage.py`
- Test: `tests/test_share_stage.py`

**Interfaces:**
- Consumes: Task 1 (`PREFIX`, entry shape), Task 2 (`data_key`, `video_key`, `entry_document`, `build_private_index`), Task 3 (`ensure_transcoded` signature).
- Produces (`src/sharing/stage.py`):
  - `FREE_TIER_BYTES = 10 * 10**9`
  - `class StagingError(ValueError)`
  - `resolve_entries(manifest: dict, trips: list[dict]) -> list[tuple[dict, dict]]` → `(trip, entry)` pairs in manifest order
  - `build_staging(pairs, root: Path, staging_dir: Path, cache_dir: Path, transcoder=ensure_transcoded) -> dict[str, dict]` → `{key: {'path': str, 'digest': str, 'size': int}}`; `root` resolves the trip's relative video paths (repo root)
  - `plan_publish(desired: dict[str, dict], published: dict[str, str]) -> dict` → `{'upload': [...], 'delete': [...], 'unchanged': [...]}`, each sorted; `published` maps key → digest
  - `format_plan(plan: dict, desired: dict) -> str`

- [ ] **Step 1: Write the failing tests**

```python
def test_missing_trip_lists_all_ids(self):
    # manifest with entries for '1', '2', '3'; trips only has '2'
    with self.assertRaises(StagingError) as ctx: resolve_entries(m, trips)
    self.assertIn('1', str(ctx.exception)); self.assertIn('3', str(ctx.exception))

def test_missing_video_fails_before_transcoding(self):
    transcoder = Mock()
    # two pairs; the second one's front video file does not exist under root
    with self.assertRaises(StagingError) as ctx: build_staging(pairs, root, staging, cache, transcoder)
    transcoder.assert_not_called()
    self.assertIn('x2_front.mp4', str(ctx.exception))
    self.assertFalse(staging.exists())

def test_staging_layout_and_digests(self):
    # fake transcoder: copies src to cache_dir/<name>.mp4 and returns (path, 'k-' + name)
    desired = build_staging([(trip_a, open_entry), (trip_b, private_entry)], root, staging, cache, fake)
    self.assertEqual(set(desired), {
        f'a/{OPEN}.json', f'a/v/{OPEN}_front.mp4',
        f'p/{PRIV}.json', f'p/v/{PRIV}_front.mp4', f'p/v/{PRIV}_rear.mp4', 'p/index.json'})
    for key, obj in desired.items():
        self.assertTrue((staging / key).is_file()); self.assertEqual(obj['size'], (staging / key).stat().st_size)
    self.assertEqual(desired[f'a/v/{OPEN}_front.mp4']['digest'], 'k-...')       # video digest = cache key
    self.assertEqual(len(desired[f'a/{OPEN}.json']['digest']), 64)              # json digest = sha256 hex of the bytes

def test_private_ids_never_under_open_prefix(self):
    # same fixture: every key containing PRIV starts with 'p/'; no file under staging/'a'
    # contains PRIV, the original trip ids, 'merged_videos' or the video_notes text

def test_rebuild_removes_stale_files(self):  # build, remove an entry, build again → its files are gone from staging

def test_plan_publish(self):
    desired = {'a/x.json': {'digest': 'd1', ...}, 'p/y.json': {'digest': 'd2', ...}, 'p/index.json': {'digest': 'd3', ...}}
    plan = plan_publish(desired, {'a/x.json': 'd1', 'p/y.json': 'old', 'p/gone.json': 'd9'})
    self.assertEqual(plan, {'upload': ['p/index.json', 'p/y.json'], 'delete': ['p/gone.json'], 'unchanged': ['a/x.json']})

def test_visibility_change_deletes_old_keys(self):
    # published = keys of a previous build with the entry private; update_entry(..., visibility='open'); rebuild
    # → every old p/<old sid>… key is in plan['delete']; no key in plan['upload'] under 'a/' contains the old sid

def test_format_plan_warns_over_free_tier(self):
    # desired total size 11 * 10**9 → text contains 'acima dos 10 GB gratuitos'; 1 * 10**9 → does not
```

- [ ] **Step 2: Run to verify they fail** — `python3 -m unittest tests.test_share_stage -v` → ERROR

- [ ] **Step 3: Implement `src/sharing/stage.py`**

`build_staging` order: check every chosen video exists → transcode all → build into `staging_dir.with_name(staging_dir.name + '.tmp')` → replace `staging_dir` (so a failure never leaves a half tree). `p/index.json` is always written (empty `trips` list when nothing is shared). JSON written with `ensure_ascii=False`, `sort_keys=True`, compact separators. Videos are hard links to the cache file (`os.link`), falling back to `shutil.copy2` across filesystems. `format_plan` (Portuguese) lists counts and sizes for enviar / apagar / sem mudança, the total size of `desired`, and the free-tier warning.

- [ ] **Step 4: Run to verify they pass** — all OK

- [ ] **Step 5: Commit** — `feat(share): staging tree and publish plan`

---

### Task 5: CLI and docs

**Files:**
- Create: `src/sharing/share.py`
- Modify: `CLAUDE.md` (Quick Start line, Code map entry, Project Layout), `AGENTS.md` if it lists modules, `docs/CHANGELOG.md` (Unreleased)
- Test: `tests/test_share_cli.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces: `main(argv: list[str] | None = None, out=sys.stdout, err=sys.stderr, transcoder=ensure_transcoded) -> int`; run as `python3 -m src.sharing.share`.
  - Global options: `--indice` (default `<repo>/data/trips.json`), `--pasta` (default `<repo>/working_data/share`). Manifest at `<pasta>/manifest.json`, staging `<pasta>/staging`, cache `<pasta>/cache`.
  - `listar`: one line per index entry, newest first: number, id, kind label (`viagem` / `parada` / `vídeo sem GPS`), date, km, cameras with video, and `aberta` / `privada` / `—`.
  - `adicionar ID (--aberta | --privada) [--cameras dianteira,traseira] [--titulo T]`: visibility is required (no default); cameras default to every camera with video.
  - `alterar ID [--aberta | --privada] [--cameras …] [--titulo T]`: on a visibility change prints `O link antigo deixa de funcionar.`
  - `remover ID`
  - `preparar`: resolve → build staging → print `format_plan` against `manifest['published']`; never modifies the manifest.
  - Exit 0 on success; 2 on `ManifestError` / `StagingError` / `TranscodeError` / unknown id / unreadable index, with the message on `err`.

- [ ] **Step 1: Write the failing tests** (temp dir with a synthetic `trips.json` and fake videos)

```python
def test_add_requires_visibility(self):
    self.assertEqual(run('adicionar', TRIP_ID), 2)                 # argparse error → exit 2
def test_add_list_alter_remove_flow(self):
    self.assertEqual(run('adicionar', TRIP_ID, '--privada', '--cameras', 'dianteira'), 0)
    self.assertIn('privada', run_out('listar'))
    out = run_out('alterar', TRIP_ID, '--aberta'); self.assertIn('O link antigo deixa de funcionar.', out)
    self.assertEqual(run('remover', TRIP_ID), 0)
    self.assertEqual(json.load(open(manifest_path))['entries'], [])
def test_unknown_id_exits_2_with_message(self):  # 'adicionar 999 --aberta' → 2, err mentions '999'
def test_prepare_builds_staging_and_leaves_manifest_unchanged(self):
    # with a fake transcoder; staging has p/index.json; manifest bytes identical before/after; output mentions 'enviar'
def test_camera_names_are_portuguese(self):  # '--cameras front' → exit 2
```

- [ ] **Step 2: Run to verify they fail** — `python3 -m unittest tests.test_share_cli -v` → ERROR

- [ ] **Step 3: Implement `src/sharing/share.py`** (argparse subcommands, `ROOT` resolved like `trip_import.py`)

- [ ] **Step 4: Run the whole suite** — `python3 -m unittest discover -s tests -v` → all OK (no new failures vs `develop`)

- [ ] **Step 5: Manual smoke run on real data (owner's machine, nothing published)**

Run: `python3 -m src.sharing.share listar`, then `adicionar <a short trip id> --privada`, then `preparar`.
Expected: one transcoded file in `working_data/share/cache/`, which plays in Firefox and Chrome (H.264, no audio track: `ffprobe` shows a single video stream); `git status` shows no files under `working_data/`.

- [ ] **Step 6: Update docs and commit** — CLAUDE.md (Quick Start: `python3 -m src.sharing.share listar|adicionar|alterar|remover|preparar`; Code map: `src/sharing/` one line per module; Project Layout), CHANGELOG Unreleased. Commit `feat(share): share CLI` and `docs: share export CLI`.

- [ ] **Step 7: Push and open the PR to `develop`** (after `/verify-before-completion`).
