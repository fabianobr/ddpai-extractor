# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# DDpai Z50 Pro Dashcam Extractor

Extracts GPS and trips from DDpai Z50 Pro dashcam archives into a JSON database (`data/trips.json`), merges the rear/front videos, and serves a static web UI ("Estúdio de viagem", Portuguese UI) that loads that JSON dynamically. Python standard library only; the frontend is plain HTML/JS (Leaflet from cdnjs, no Chart.js, no build step). The repo is **public**: never commit personal data (trip JSON, videos, photos, coordinates, places).

## Quick Start

```bash
./build.sh                  # TAR + videos -> data/trips.json + merged_videos/ (args: TAR REAR FRONT OUT)
./run.sh [port]             # static server with Range support, http://127.0.0.1:8765/web/ (default port 8765)
python3 -m unittest discover -s tests -v   # test suite

python3 -m src.processing.trip_import      # import trips of one day from a mounted DDPAI disk (prefers 205trajectory)
./watch.sh [--parallel]                    # macOS-only SD card watcher (see Input paths)

python3 -m src.sharing.share listar|adicionar|alterar|remover|preparar   # choose trips to share and build the publish tree (these commands upload nothing; setup and runbook: docs/SHARING.md)
python3 -m src.sharing.share visualizar [--porta N] [--sem-login]        # local preview of the share mode at http://127.0.0.1:8766/ (after preparar)
python3 -m src.sharing.share implantar [--simular]   # build the shell, render wrangler.toml, `wrangler deploy` the Worker (--simular = --dry-run)
python3 -m src.sharing.share publicar [--simular] [--sim]   # upload what changed to R2 with rclone, delete what left (asks first; --sim skips the question)
python3 -m src.sharing.share conferir      # live checks of the published site (headers, /p/ blocked without login, open objects reachable)
```

`./run.sh` refuses to start without `data/trips.json`. The server binds to `127.0.0.1` only. Deep link to a trip: `/web/#viagem-<id>`.

## ⚠️ MUST DO: Development Workflow (Git Flow + TDD)

**🔴 ALL changes to this project MUST follow this exact workflow — NO EXCEPTIONS:**

1. **Branch:** Create a feature branch from `develop` (format: `feature/*`, `fix/*`, `docs/*` or `refactor/*`)
   - ✅ DO: `git checkout -b feature/video-sync-gps`
   - ❌ DON'T: Commit directly to main or develop

2. **Test:** Write tests FIRST (Test-Driven Development)
   - ✅ DO: Add test cases under `tests/` before implementation
   - ✅ DO: Run tests locally: `python3 -m unittest discover -s tests -v`
   - ❌ DON'T: Write code without tests

3. **Code:** Implement changes, confirm all tests pass
   - ✅ DO: Follow commit message conventions (see CONTRIBUTING.md)
   - ✅ DO: Keep changes focused (one feature per PR)
   - ❌ DON'T: Mix multiple features in one commit

4. **PR:** Push branch and create Pull Request on GitHub
   - ✅ DO: Push with: `git push -u origin feature/your-name`
   - ✅ DO: Link PR to GitHub Projects board
   - ❌ DON'T: Merge directly without PR review

5. **Review:** Get approval from project owner before merging
   - ✅ DO: Wait for code review feedback
   - ✅ DO: Fix review comments in new commits (don't amend)
   - ✅ DO: Use `/verify-before-completion` skill to confirm work is ready
   - ❌ DON'T: Self-approve or force-merge

6. **Merge:** Merge via GitHub UI (squash or rebase to keep history clean)
   - ✅ DO: Merge through GitHub interface
   - ✅ DO: Delete feature branch after merge
   - ❌ DON'T: Use force-push (`git push --force`)
   - ❌ DON'T: Merge to main directly (use develop first)

7. **Sync:** After merge to main, sync develop branch
   ```bash
   git checkout develop
   git pull origin develop
   git merge main
   git push origin develop
   git checkout main
   ```

**Why This Matters:**
- ✅ Code quality & test coverage before production
- ✅ Clean git history (easy to revert if needed)
- ✅ Prevents conflicts between main/develop
- ✅ Every commit is deployable
- ✅ Easy code review & knowledge sharing

**For Claude Code Users:**
- 🔴 **MUST** use `/verify-before-completion` skill before marking work done
- 🔴 **MUST** follow TDD: tests first, then code
- 🔴 **MUST** create feature branches (never commit to main/develop directly)
- 🔴 **MUST** use Conventional Commits for clear history

## Documentation Standards

**Diagrams & Visualizations:**
- 🔴 **MUST** use Mermaid for all diagrams (flowcharts, architecture, data flow, etc.)
- Save Mermaid code in design specs and commit to `docs/superpowers/specs/`
- Renders automatically on GitHub (no external tools needed)


## Architecture & Workflow

```mermaid
flowchart TD
    T["205trajectory/*/seg_*.geojson.gz"] --> TB[build_from_trajectory: trips + clock check]
    TB --> G
    A["*.git TAR archives (NMEA .gpx inside)"] --> B[parse_tar_filename + detect_trip_groups]
    B --> C["extract_gps_from_tar -> merge_gps_points (RMC speed/heading + GGA altitude)"]
    C --> D[validate_gps / validate_videos]
    C --> E["build_video_sync (per-camera GPS point -> video second)"]
    A --> F["merge_videos: ffmpeg concat, stream copy; libx264 720p fallback"]
    D --> G[data/trips.json]
    E --> G
    F --> H["merged_videos/{trip_id}_rear|front.mp4"]
    G --> I["web/index.html fetches JSON, renders map, timeline, videos"]
    H --> I
```

Trip id = camera-clock time (local to the camera, not UTC) of the first archive (NMEA source) or of the first trajectory point (trajectory source), `YYYYMMDDHHMMSS`; the same drive imported from the two sources can therefore get different ids. Input archives are named `YYYYMMDDHHMMSS_DURATION_SECONDS.git` (camera clock).

### Code map

- `src/extraction/build_database.py` (main, run via `./build.sh`): NMEA parsing (`parse_rmc`, `parse_gga`, `extract_gps_from_nmea`), `detect_trip_groups` (splits on `GAP_THRESHOLD`, pre-filters parking files with `is_parking_file`), `detect_idle_segments`, `compute_trip_stats`, `merge_videos`, `main()` writes `data/trips.json` and `data/merge_report.txt`.
- `src/extraction/build_database_parallel.py`: same pipeline, groups merged in a thread pool (up to 4 groups x 2 cameras); **imports from `build_database`**, so shared logic and constants live only there. Run via `./tools/build_parallel.sh` (same positional args as `build.sh`).
- `src/extraction/trajectory.py`: reads the camera trajectory tracks (`read_trajectory`/`load_trajectories` drop invalid fixes, `group_trajectories` builds trips, `plan_entries` adds `stop`/`video` entries for the footage outside trips), `camera_offset_s`, `trip_id`, `select_videos` and `check_clock` (trajectory clock vs NMEA).
- `src/extraction/build_from_trajectory.py` (`TRAJ_DIR TAR_DIR REAR FRONT OUT [--ids ID,ID]`): same outputs as `build.sh`, but trips come from the trajectory points; NMEA (if still on the card) only checks the clock. Trips without footage are kept (`video_status: no_videos`).
- `src/extraction/video_timeline.py`: `build_video_sync`, estimates the GPS (UTC) vs camera-clock offset (median per-segment offset) and maps each GPS point to a second in each merged video, with a `confidence` (`high`/`medium`/`low`).
- `src/processing/trip_import.py`: interactive import from a mounted disk (auto-detects `/run/media/*/*`, `/media/*/*`, `/Volumes/*` having `DCIM/203gps/tar` or `DCIM/205trajectory`); options `--disco PATH`, `--data AAAA-MM-DD` (default: yesterday, local time), `--todas`, `--substituir-indice-ilegivel`, `--fonte {auto,trajeto,gps}` (`auto` uses `trajeto` when `DCIM/205trajectory` exists, else `gps`; `find_disks` also accepts cards that only have `205trajectory`). Runs `build.sh` (`gps`) or `python3 -m src.extraction.build_from_trajectory` (`trajeto`; NMEA dir `DCIM/203gps/tar` if present, else `-`; every trajectory folder of the card plus `--ids` of the selected entries; the listing marks entries `já no índice`) on a temporary copy and merges the result into `data/trips.json` (same-id trips replaced; an old trip with another id whose `[start_timestamp, +duration_min]` overlaps new ones is also replaced, with a warning listing its id and video files, which are never deleted, but only if every overlapping new entry has video for at least as many cameras; otherwise the old one stays and the overlapping new entries with fewer cameras are rejected (warning lists their files left on disk); a same-id re-import without any video keeps the old entry; drives are only compared with drives and `stop`/`video` entries with each other; an entry whose id is already in the index with another `kind` is not built (its merged files would be overwritten); others kept; trips without `start_timestamp` are never removed), backing up the old index to `working_data/backups/`.
- `src/sharing/` (share, phases 1-4: prepares a sanitized tree, previews it locally, deploys the Worker and uploads to R2; only `implantar`/`publicar` touch the network (`conferir` only reads it); runbook in `docs/SHARING.md`; state lives in gitignored `working_data/share/`: `manifest.json`, `config.json`, `staging/`, `cache/`, `shell/`):
  - `manifest.py`: `manifest.json` of shared entries (`trip_id`, random `share_id`, `visibility` `open`/`private`, `cameras` (at least one), `title`, optional `expires_at` in `YYYY-MM-DDTHH:MM:SSZ` UTC, only for `open` entries) plus the `published` digests; changing visibility, or `update_entry(..., new_link=True)` (`alterar ID --novo-link`), issues a new `share_id` (the old link stops working after `publicar`; the leak response). `load_manifest` validates the file (`share_id` must match `[A-Za-z0-9_-]{22}` since it becomes object keys and paths). `parse_validity` (`12h`/`1d`/`3d`, or `sempre` = no expiry), `expiry_from`, `is_expired`, `valid_expires_at`; `update_entry` takes `expires_at` with a `KEEP` sentinel (turning an entry private clears it). Expired entries stay in the manifest; `publicar` drops them from the staging so their objects are deleted.
  - `export.py`: sanitized trip document (whitelisted fields only, so no `video_notes`; the trip `id` is replaced by the `share_id`, video paths by object keys) and the private index (`p/index.json`); object keys `a/` (open) and `p/` (private).
  - `transcode.py`: cached H.264 720p, no audio, limited (TV) range transcode of the merged videos (`ensure_transcoded`, `-maxrate` `MAXRATE` 2500k / `-bufsize` `BUFSIZE` 5000k on top of CRF; cache key from file identity, encoder settings, the rate caps and `TRANSCODE_VERSION` = 3; ~1.1 GB per hour per camera).
  - `stage.py`: `resolve_entries`, `build_staging` (replaces `staging/` wholesale, hard-links or copies the cached videos), `plan_publish` (upload/delete/unchanged by digest) and `format_plan`.
  - `shell.py`: `build_shell` copies `SHELL_FILES` (`index.html`, `trip-model.js`, `video-sync.js`, `share-mode.js`, favicons) from `web/` into `working_data/share/shell/` and writes `share-config.js` as `window.SHARE_CONFIG = {"mode": "share"};` (the local stub `web/share-config.js` is never copied).
  - `preview.py`: loopback-only server that imitates the future Worker routes: the shell at `/`, `staging/` objects at `/a/...` and `/p/...` (only keys matching the object-key allowlist; everything else is 404, no directory listing), `/p/entrar?volta=<v>`; with `--sem-login` every `/p/` route answers 403 (visitor without login).
  - `config.py`: `load_config` reads and validates the gitignored `working_data/share/config.json` (`hostname`, `account_id`, `bucket`, `rclone_remote`, `access_team_domain`, `access_aud`, optional `worker_name`; rejects the template placeholders and malformed values) and `render_wrangler` fills the gitignored `deploy/share-worker/wrangler.toml` from `wrangler.template.toml`. No real hostname, account id, team domain, aud, bucket or e-mail is ever written to a tracked file.
  - `publish.py`: rclone `copyto --s3-no-check-bucket --s3-no-head` / `delete` per object (env `RCLONE` overrides the binary); an upload of an entry with `expires_at` adds `--header-upload "X-Amz-Meta-Expires-At: <expires_at>"` (R2 metadata `expires-at`, read by the Worker); an invalid `expires_at` aborts before anything is sent; only allowlisted keys reach rclone; order: deletes, videos, entry documents, `p/index.json` last; the manifest's `published` map is saved after each object, so an interrupted run resumes by running `publicar` again. Before uploading a key not yet in `published`, it is recorded with the digest `''` (upload started, not confirmed) and saved, so an object that rclone stored but whose success was never recorded is still known: the next `publicar` re-uploads it (`''` never equals a digest) or, once its entry is removed, deletes it. A failed upload leaves the marker in place.
  - `check.py`: the checks `conferir` runs with plain GETs (no credentials): `/` with security headers/CSP, `/share-config.js` 200 containing `"mode": "share"`, `/robots.txt` 200, unknown path 404, `/p/index.json` and `/p/entrar` blocked without login (only a 302/303 to a `*.cloudflareaccess.com` host or to the checked host's own `/cdn-cgi/access/` path counts; the Worker's own 401/403 fails with a hint that the Access app is missing or does not cover `/p`), every published `p/` key blocked, every published `a/` key reachable (videos with Range answer 206); `run_checks(..., expired_keys=)` takes the published `a/` keys of expired entries (documents and videos) and expects 410 or 404 for them (`expired_keys` is built by `share.py conferir`); `expected_expiry` (JSON key -> manifest `expires_at` or `None`; absent keys are not checked) makes the live open document's 200 carry `X-Link-Expires-At` equal to it (case-insensitive lookup; `None` = header must be absent).
  - `share.py`: CLI, Portuguese UI. `listar`, `adicionar ID (--aberta|--privada)` (visibility is required; `--aberta` = anyone with the link, no login, never listed publicly, valid 1 day by default with `--valido 12h|1d|3d|sempre`; `--privada` = only invited friends, after logging in, and `--valido` is an error), `alterar` (`--novo-link` issues a new `share_id` keeping visibility, cameras, title and expiry; `--valido X` keeps the link; `--aberta` from private defaults to 1d; `--privada` clears the expiry), `listar` (`aberta até …` / `aberta (expirada)`), `adicionar`/`alterar` print `Válido até …` and `Link: https://<hostname>/#a-<sid>` when the config is valid, `publicar` prints `Expirada(s), tirada(s) do site: …`, `remover`, `preparar` (never changes the manifest), `visualizar [--porta N] [--sem-login]` (rebuilds the shell and serves it with `staging/`; needs `preparar` first; default port 8766), `implantar [--simular]` (builds `working_data/share/shell`, renders `wrangler.toml`, runs `wrangler deploy --config`; wrangler is env `WRANGLER`, else `wrangler` on the PATH, else `npx --yes wrangler@4`; `--simular` adds `--dry-run`), `publicar [--simular] [--sim]` (transcodes and stages, then plans and uploads/deletes through `publish.py`; asks for confirmation unless `--sim`), `conferir` (exit 1 when any check fails). `--indice` and `--pasta` work before or after the subcommand. Exit 2 on any user-facing error.
- `deploy/share-worker/` (share phase 3, deployed in phase 4 with `share implantar`: the Cloudflare Worker that serves the shell and the shared objects; plain ES modules, no npm dependencies, no build step; Node only for tests and the local harness):
  - `src/worker.js`: `fetch` routing (`KEY_RE`, `VOLTA_RE`), fail closed on `/p/`, every response through `withSecurityHeaders` (a thrown error becomes a 500 `Erro interno.`, `no-store`); inline-script CSP hashes computed once per isolate from `env.ASSETS` `/index.html`.
  - `/a/` (open): HEADs `a/<sid>.json` for every request (also the videos, via the sid in `a/v/<sid>_*.mp4`); missing document → 404; `expires-at` metadata past, equal to now, or malformed/impossible date → 410 `Este link expirou.` with `no-store`; otherwise `Cache-Control: public, max-age=min(300, seconds left)` and, when the entry has a valid `expires-at`, every 200/206 response carries `X-Link-Expires-At: <value>` (read by `conferir`); no metadata (entries published before expiry) never expires. The `expires-at` value is validated in `secondsLeft` (`EXPIRES_AT_RE` plus a round-trip through `Date`).
  - `src/ranges.js` (`parseRange`, `objectResponse`, same Range semantics as `http_server.py`, including `If-Range`), `src/access.js` (`configOk`, `verifyAccess`: Cloudflare Access JWT, JWKS cache; when a certs refresh fails the cached keys are reused for up to 24 h, then it fails closed), `src/headers.js` (`SECURITY_HEADERS`, `buildCsp`, `inlineScriptHashes`, `withSecurityHeaders`).
  - `test/*.test.js` (`node:test`, fakes for R2/ASSETS and JWT helpers, synthetic data only), run from Python by `tests/test_share_worker.py`.
  - `wrangler.template.toml` (placeholders only; Phase 4 renders the real, gitignored `wrangler.toml`), `dev/local.mjs` (Node only, never deployed: runs the real Worker on 127.0.0.1 over `working_data/share/shell` and `staging`; `--logado` signs a JWT for `/p/` against a stubbed certs URL), `README.md`.
- `src/processing/http_server.py`: Range-capable static server used by `run.sh` (needed to seek in large videos).
- `tools/refresh_video_sync.py --disco <mount> [--dry-run]`: recomputes points and `video_sync` for already-imported trips without re-merging video (backs up the index first). It refuses indexes that contain any trajectory trip (the NMEA archives and merge-report sections it needs are missing for them).
- `tools/extract_photos.sh`, `tools/cdp-shot.js` (headless-Chrome screenshot, Node 22+), `tools/debug_videos.sh`, `tools/install_fftools.sh`.
- `src/processing/merge_trips.py`, `src/video/merge_videos.py`, `src/extraction/ddpai_route_improved.py`: legacy/standalone, rarely used; `merge_trips.py` and `tools/debug_videos.sh` still contain hardcoded macOS paths.
- `web/index.html` (UI, CSS and app logic), `web/trip-model.js` (pure trip/point model, also loaded by Node tests), `web/video-sync.js` (point <-> video-time mapping, linked-player helpers, confidence warning), `web/share-mode.js` (pure share-mode helpers, global `ShareMode`: hash parsing, boot plan, fetch outcome, asset URL allowlist, owner title, first entry, `escapeHtml`), `web/share-config.js` (`window.SHARE_CONFIG = null;` in local mode; the published shell replaces it with `{mode: "share"}`).

### Input paths

- `./build.sh` / `tools/build_parallel.sh` default to `working_data/tar`, `working_data/videos/rear`, `working_data/videos/front` and output dir `.` (all gitignored; override with positional args). `LOCAL_SETUP.md` describes the author's local layout.
- `src/extraction/build_database.py` has its own `DEFAULT_*` constants (lines 23-26) that are **hardcoded macOS paths of the original author**; they only apply if the module is run directly without arguments. Always go through `build.sh` or pass all four arguments.
- `watch.sh` hardcodes `/Volumes/ddpai/DCIM/...` and uses `osascript` notifications: macOS only. On Linux use `trip_import`.

## Data Processing Details

- **Trip detection:** `GAP_THRESHOLD = 30*60` s between archives splits trips. Parking filter (`is_parking_file`): an archive is parked if distance < 0.6 km OR average speed < 3.0 km/h (unreadable archives are also classified as parked but reported as warnings by `trip_import`).
- **GPS:** `$GPRMC` (speed, heading) + `$GPGGA` (altitude); knots x 1.852 = km/h; DDMM.MMMMM -> decimal degrees; timestamps UTC. Bad checksums/malformed sentences are skipped. Stale buffer residue (a fix whose date+time goes backwards or jumps forward > `MAX_FIX_FORWARD_JUMP_S` = 120 s) ends extraction for that file.
- **Trajectory source (`205trajectory`):** the camera also writes `DCIM/205trajectory/<uuid>/seg_NNNNNN.geojson.gz` (FeatureCollection; LineString `coordinates` `[lon, lat, alt]`; parallel arrays `ts` epoch ms, `speed` km/h, `course`, `hdop`, `sat`). Invalid fix = `hdop >= 99` or `sat == 0`. It outlives the video, so trips can exist with no footage (`video_rear/front: null`, `video_status: no_videos`, `video_sync.status: unavailable`; the UI shows "Sem vídeo" and keeps map, timeline and chapters). Each camera is merged in full (no `min(rear, front)` truncation) and a single camera with footage is still merged (`video_status` `no_front`/`no_rear`, the other path `null`); NMEA trips keep the old behaviour. The import listing says `com vídeo`, `só dianteira`, `só traseira` or `sem vídeo`. Pieces within `GAP_THRESHOLD` are merged; parked pieces are dropped by the usual rule; trips under `MIN_TRAJECTORY_TRIP_KM` (2.0) are skipped. **Video first:** `trajectory.plan_entries` turns the footage outside trips into entries too (each video file in one entry at most): `kind: "stop"` = leftover pieces (parked or short, not overlapping a trip window) grouped while the gap is <= `STOP_GAP_S` (300), kept only with unused video; `kind: "video"` = unused videos with no trajectory point, grouped the same way, kept if a trajectory point is within `ORPHAN_ATTACH_S` (1800) and placed (1 point/s, speed 0) at the position of the point nearest in time (`position_source: "estimated"`). Stops also get such still points for every second of their videos without a real point (the camera records before the GPS fix), so all footage is reachable on the timeline (`position_source: "partly_estimated"`, `estimated_points: N`). Stops/video entries skip the speed/altitude GPS validation (`assemble_trip(require_motion=False)`), use the default offset (`clock_check: "none"`) and are listed as `parada` / `vídeo sem GPS`; the UI title gets the prefix "Parada · " / "Vídeo sem GPS · ". `build_from_trajectory ... --ids ID,ID` assembles only those entries.
- **Trajectory clock:** despite `timeBase: UTC`, `ts` follows the camera clock plus the camera's time-zone offset, **not GPS time** (NMEA is a few tens of seconds off). `offset_s = point_timestamp - camera_time`; default is minus the host's local UTC offset (UTC-3 -> `10800`), overridable with env `DDPAI_CAMERA_UTC_OFFSET_S` (seconds; an invalid value is a clear error, exit 2). The trip id is the camera time of the first point with the default offset. With NMEA overlap, `check_clock` searches shifts of -180..180 s (points above 10 km/h) and sets `confidence` (<= 3 s `high`, <= 10 s `medium`, else `low`); without overlap it is `medium`. The `.git` archives are first searched in the trip's camera window and, if that finds no measurement (default offset wrong), in a window of +-1 day; when the clock is measured, the videos are selected with the measured offset.
- **`video_sync` extra fields (trajectory trips):** `clock_source: "trajectory"` and `clock_check: "nmea"` (clock measured against NMEA) or `"none"` (default offset used, unchecked), and `clock_check_delta_s` (measured minus default offset, seconds; `null` when `none`). NMEA trips do not have them; the frontend ignores unknown fields.
- **Idle segments:** `IDLE_SPEED_THRESHOLD = 0.5` km/h for at least `IDLE_DURATION_THRESHOLD = 300` s; stored per trip as `idle_segments` (start_index, end_index, duration_s, distance_km).
- **Video merging (`merge_videos`):** ffmpeg concat. **Default is stream copy** (`use_stream_copy=True`, `-c:v copy -c:a copy`: lossless, original resolution/codec, I/O bound). Timeout is dynamic (`max(300, MB/10 + 120)` s), retried up to 2 times on timeout with +50% each. If stream copy fails (non-timeout error), it **falls back to libx264 re-encoding**: `scale=-2:OUTPUT_HEIGHT` (720), `VIDEO_CRF` 26, `VIDEO_PRESET` 'fast', AAC 128k, fixed 1800 s timeout. Constants live near the top of `build_database.py` (the parallel build uses them via import). Outputs `merged_videos/{trip_id}_rear.mp4` / `_front.mp4`.
- **Trip JSON fields** (per entry in `trips[]`; top level also has `generated_at`): `id, label, date, duration_min, distance_km, max_speed, avg_speed, points, video_rear, video_front, video_status, video_notes, idle_segments, video_duration_s, start_timestamp, gps_points_count, video_duration_status, video_sync, sparse_timestamps`; trajectory entries also have `kind` (`trip`/`stop`/`video`; missing = `trip`) and `video` entries `position_source: "estimated"`. Changing this schema requires matching changes in `web/`. Older JSON without `video_sync` falls back to linear interpolation in the frontend.
- **`data/trips.json`, `data/merge_report.txt`, `merged_videos/`, `working_data/`, `extracted_photos/` are generated/local and gitignored.** Inspect with `python3 -c "import json; d=json.load(open('data/trips.json')); print(len(d['trips']), 'trips', d['generated_at'])"`. Do not copy trip data, coordinates or places into tracked files.

## Dashboard (web/index.html)

Trip detail screen ("Estúdio de viagem", redesign option C "Diário de viagens"; design in `docs/superpowers/specs/2026-11-22-trip-detail-redesign-design.md`):

- Opens the trip of `#viagem-<id>` (or the latest); the hash is kept in sync (`replaceState`).
- Layout: video stage + Leaflet map + chapters list; chapters include stops, max speed, climbs/descents and "Sem vídeo" gaps. Speed/altitude are shown in an SVG metro-line timeline where the route segment is selectable (drag handles; export the selection as GPX/KML, geometry only).
- One transport with real clock time controls everything. Lock button "Câmeras juntas" (default: both cameras follow play/pause/seek) / "Câmeras separadas". One main camera with the other as picture-in-picture (or side by side); swap with `C`.
- A trip without any video shows "Viagem sem vídeo" instead of the stage (transport disabled, map/timeline/chapters kept). A trip with one camera only (one of `video_front`/`video_rear` is `null`) plays that camera as the main one; the other box says "Sem vídeo desta câmera", and swap and side-by-side are disabled.
- Cameras without footage for a GPS point show a "Sem gravação" note; GPS is the source of truth and the map stays interactive. `video_sync.confidence` of `medium`/`low` shows a warning.
- Map tiles: OpenStreetMap, filtered by the per-theme CSS token `--tile-filter` (light/dark follows `prefers-color-scheme`).
- Keyboard shortcuts (ignored in text fields): Space/K play-pause, J/L or arrows +-10 s (Shift: 60 s), I/O mark start/end of selection, M expand map, C swap main camera, Esc close popovers.
- Needs HTTP (not `file://`) to fetch the JSON; Leaflet loads from cdnjs and tiles from OSM, so the map needs internet.
- **Share mode** (`window.SHARE_CONFIG.mode === 'share'`, `const SHARED` in `web/index.html`; local mode is unchanged: `../data/trips.json`, `#viagem-<id>`, `'../' + path` videos, file names and notes in the tech details):
  - Boot (`ShareMode.bootPlan`): `#a-<sid>` fetches `/a/<sid>.json` (one trip); `#p-<sid>` or no hash fetches `/p/index.json` (summary items, no points) and starts on that id or the newest; an invalid hash (`#a-abc`) shows the "link indisponível" landing. Fetches use `redirect: 'manual'` and `credentials: 'same-origin'`; `ShareMode.fetchOutcome` maps `opaqueredirect`/401/403 to **login**, 404/410 to **missing**, other failures to **error** (fatal state, text "Tente recarregar a página.").
  - Landings: login (`Viagens compartilhadas`, link `Entrar` = `ShareMode.loginUrl(id)` = `/p/entrar?volta=p-<sid>`), missing (`Este link não está mais disponível`), empty (`Nenhuma viagem compartilhada ainda`, no import command).
  - Index items load their entry document (`item.data`) on first selection, cached by id; a per-call token makes the last choice win. The picker shows summary items without thumbnail or quality badge.
  - Hash: `replaceState` with `ShareMode.hashFor(item)` at boot (`#a-` open, `#p-` private); a user selection assigns it; `hashchange` selects a loaded id and ignores anything else.
  - Videos go through `ShareMode.assetUrl(key, true)`: only keys matching the object-key allowlist are ever requested (as `'/' + key`); anything else counts as "no file". The title is `ShareMode.displayTitle(trip, TripModel.tripTitle(trip))` (the owner's `title` wins). The tech details omit file names and notes.
  - **Login handoff contract** (Phase 3 Worker and `visualizar` must match): `GET /p/entrar?volta=<v>` answers 302 to `/#<v>` when `<v>` matches `^[ap]-[A-Za-z0-9_-]{22}$`, otherwise 302 to `/`. An unauthenticated `/p/...` request answers 403 (the Worker) or a redirect to the Access login (Cloudflare); the page treats both as "needs login" and never as an error.
  - **Worker = production twin of the preview:** `deploy/share-worker/src/worker.js` has the same routes as `src/sharing/preview.py` (allowlisted shell, `/a/`, `/p/` after login, `/p/entrar`, everything else 404), plus Range, security headers/CSP and real Access JWT verification. `node deploy/share-worker/dev/local.mjs [--logado]` runs it locally for browser checks (zero CSP violations expected).
  - **Intentional Worker/preview differences:** same routes and status codes, but `Cache-Control` (preview `no-store` everywhere; Worker per route), `/robots.txt` (Worker only), 405 (Worker) versus 501 (preview) for other methods, and percent-decoding (the Worker never decodes the path; the preview does). `tests/test_share_twins.py` pins `KEY_RE`/`VOLTA_RE` (Worker, `web/share-mode.js`, `preview.py`) and the shell allowlist (`SHELL_FILES` + `share-config.js`). The Worker also enforces the open-entry expiry (`expires-at`, 410 after it) while the preview ignores it: `preparar`/`visualizar` show expired entries as if they were live, and `publicar` is the one that leaves them out. Open objects are cached by browsers for up to 5 minutes (`public, max-age=300`, less when the expiry is closer), so withdrawing an open entry can take up to 5 minutes to disappear for someone who already opened it. `dev/local.mjs` only answers `Host` `127.0.0.1:<port>` / `localhost:<port>` (421 otherwise, against DNS rebinding); to rebuild only the shell run `build_shell` (see the Worker README), since `visualizar` blocks while serving.
- Customizing: edit the CSS tokens at the top of `web/index.html` and its JS in place; keep pure logic in `web/trip-model.js` / `web/video-sync.js` so Node tests can cover it.

## Testing

- Run all: `python3 -m unittest discover -s tests -v`. Frontend logic tests run `web/trip-model.js` / `web/video-sync.js` through `node -e` (skipped when Node is missing); `tools/cdp-shot.js` needs Node 22+ and `google-chrome`.
- Share Worker (Node 20+): `node --test deploy/share-worker/test/*.test.js` (the directory form fails on Node 22); `python3 -m unittest discover -s tests` runs the same suite through `tests/test_share_worker.py` (skipped without Node).
- Mock FFmpeg in unit tests; manual browser checklist in `tests/test_video_sync_frontend_manual.md`. For UI-impacting work, run `./run.sh` and check map, timeline and video controls in a browser.
- CI (`.github/workflows/ci.yml`, PRs/pushes to `main`/`develop`) only runs `py_compile`, shellcheck (non-blocking), README/LICENSE/CHANGELOG presence and a JSON validity check; it does **not** run the unit tests, so run them locally before opening a PR.

## Dependencies

Python 3.6+ (standard library only), FFmpeg/ffprobe with libx264 (`ffmpeg -codecs | grep h264`), a modern browser. Node 22+ optional (frontend tests, screenshots). Merged videos need several GB of disk per day of footage.

## Gotchas

- `build_database.py` and `build_database_parallel.py` must both keep working; the parallel one imports from the sequential one.
- **HEVC:** stream copy preserves the camera's codec, and HEVC playback depends on the browser/OS. If a video does not play, check it with `ffprobe` and consider re-encoding (`use_stream_copy=False`).
- **GPS vs camera clock:** the offset is an estimate (about 1 s resolution from file names); `confidence` reflects clock calibration only, not footage coverage (`status`: `ok`/`partial`).
- **Stale GPS residue** can make a few `.git` files count as parked; `refresh_video_sync.py` keeps the already-imported trip composition, a fresh import would drop them. Point indices change when residue is removed, so previously selected ranges no longer apply.
- Some TAR archives may be corrupted/truncated: extraction keeps what it can read and `trip_import` warns with the file list.
- Video paths in the JSON are relative (`merged_videos/*.mp4`) and resolved from the server root; run the server from the repo root (`./run.sh` does).
- `watch.sh` polls every 30 s, backs up `data/trips.json` to `data/trips.json.bak` before each rebuild and keeps its state in `data/.last_tar_count`.

## Project Layout

```
build.sh  run.sh  watch.sh        # entry points
AGENTS.md  LOCAL_SETUP.md  README.md  LICENSE
src/extraction/    build_database.py, build_database_parallel.py, build_from_trajectory.py, trajectory.py, video_timeline.py, ddpai_route_improved.py (reference)
src/processing/    trip_import.py, http_server.py, merge_trips.py (legacy)
src/sharing/       manifest.py, export.py, transcode.py, stage.py, shell.py, preview.py, config.py, publish.py, check.py, share.py (share CLI: export, preview, deploy, publish, check)
src/video/         merge_videos.py (legacy wrapper)
deploy/share-worker/ src/ (worker, ranges, access, headers), test/, dev/local.mjs, wrangler.template.toml, README.md (Cloudflare Worker, phase 3; deployed by `share implantar`)
tools/             build_parallel.sh, refresh_video_sync.py, extract_photos.sh, cdp-shot.js, debug_videos.sh, install_fftools.sh
tests/             unittest suite (test_*.py), trip_model_cases.js, manual frontend checklist
web/               index.html, trip-model.js, video-sync.js, share-mode.js, share-config.js, favicon.*
docs/              SHARING.md (share publishing runbook), CONTRIBUTING.md, CHANGELOG.md, VIDEO_DEBUG_GUIDE.md,
                   superpowers/{specs,plans}/ (design specs and plans), ux/redesign-2026-11/ (redesign prototypes, PROPOSTA.md)
data/ merged_videos/ working_data/ extracted_photos/   # generated or local, gitignored
```

`AGENTS.md` holds the shorter contributor guidelines (style, commit conventions); keep it consistent with this file.
