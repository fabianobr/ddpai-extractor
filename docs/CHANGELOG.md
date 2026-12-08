# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Share link expiry**: open links expire (default 1 day; `adicionar|alterar --aberta --valido 12h|1d|3d|sempre`,
  `alterar ID --valido X` keeps the link). The expiry is stored in the manifest and as R2 metadata `expires-at`;
  the Worker answers 410 `Este link expirou.` after it (documents and videos), and `publicar` removes the objects of
  expired entries while keeping them in the manifest. Private links have no expiry. The Worker echoes the expiry in
  `X-Link-Expires-At` and `conferir` checks it against the manifest; `alterar ID --novo-link` issues a new link
  (leak response) keeping visibility, cameras, title and expiry; `--valido ''` is an error
- **Share rate limit and lighter videos**: `docs/SHARING.md` section 6.3 documents a Cloudflare rate-limiting rule on
  the share hostname (per IP, 10 s, 150 requests, 10 s block; monitoring only, see the note there); the transcode
  caps the bitrate (`-maxrate 2500k -bufsize 5000k`, ~1.1 GB per hour per camera; `TRANSCODE_VERSION` 3 re-encodes
  the cache once)
- **Share export (phase 1)**: `python3 -m src.sharing.share listar|adicionar|alterar|remover|preparar` chooses
  which trips to share (open: anyone with the link, no login, never listed publicly; private: only invited friends, after logging in; per camera), transcodes the videos to H.264 720p without audio
  (cached), and builds a sanitized `staging/` tree with a publish plan; nothing is uploaded
- **Share mode (phase 2)**: the dashboard opens published entries when served with `SHARE_CONFIG.mode === 'share'`
  (`#a-<id>` open entry, `#p-<id>` private index entry, lazy entry documents, login and "link indisponível"
  landings, owner titles, no local file names); `web/share-mode.js` holds the pure helpers and
  `python3 -m src.sharing.share visualizar [--porta N] [--sem-login]` previews the staging tree locally
- **Share Worker (phase 3)**: `deploy/share-worker/` is the Cloudflare Worker that serves the share shell and
  the R2 objects with the same routes as the preview: open entries at `/a/`, private ones at `/p/` only after
  verifying the Cloudflare Access token (fail closed when the Access settings are missing or placeholders),
  `/p/entrar` login landing, Range support, security headers and a CSP with inline script hashes; plain ES
  modules with a Node test suite, a `wrangler.template.toml` with placeholders and `dev/local.mjs` to run the
  real Worker locally (answers only loopback `Host` values); deploy comes in phase 4. The JWKS fetch has a 5 s
  timeout (fails closed), a shell file missing from the assets binding is the uniform 404, and
  `tests/test_share_twins.py` pins the Worker, the preview and `web/share-mode.js` to the same key patterns and
  shell allowlist. Open objects are cached by browsers for up to 5 minutes, so withdrawing an open entry can
  take up to 5 minutes to disappear for someone who already opened it
- **Share publishing (phase 4)**: `python3 -m src.sharing.share implantar [--simular]` builds the shell, renders the
  gitignored `deploy/share-worker/wrangler.toml` from `working_data/share/config.json` (validated by
  `src/sharing/config.py`, placeholders rejected) and deploys the Worker with `wrangler`; `publicar [--simular] [--sim]`
  uploads what changed to R2 with rclone (deletes first, videos, entry documents, `p/index.json` last; the manifest
  records each published object so an interrupted run resumes) and `conferir` checks the live site (security headers,
  `/p/` blocked without login, open objects reachable with Range). The Worker now honours `If-Range` and reuses the
  cached Access keys for up to 24 h when the certs refresh fails. Setup (R2, rclone remote, Access) and day-to-day
  use are in `docs/SHARING.md`
- Trajectory GPS source: trips are built from `DCIM/205trajectory` (`src/extraction/trajectory.py`,
  `src/extraction/build_from_trajectory.py`), including trips whose video was already overwritten
- `trip_import --fonte {auto,trajeto,gps}` (`auto` prefers `205trajectory`); disk detection accepts
  cards that only have `205trajectory`
- `video_sync.clock_source` / `clock_check` fields; the trajectory clock is checked against NMEA when available
- Dashboard: trips without video show a "Sem vídeo" quality pill and the clock source in the technical details
  (`TripModel.tripHasVideo`)
- Video-first trajectory import: footage recorded while parked or on short hops becomes `kind: "stop"`
  entries, and footage with no trajectory point a `kind: "video"` entry at the nearest known position;
  `build_from_trajectory --ids`, the import listing marks entries already in the index

### Fixed
- Re-importing a period no longer replaces a trip that has video with a copy that has less video
- Trajectory reading keeps a segment when one hdop/course/speed value is malformed

## [0.6.0] - 2026-11-22

### Changed
- **Estúdio de viagem redesign**: the trip detail screen has chapters, a Leaflet map, an SVG metro-line timeline
  for speed and altitude, a single transport bar with real clock, light/dark theme and keyboard shortcuts
- **Chart.js removed**: the speed/altitude charts are inline SVG
- **Map tiles**: OpenStreetMap with a per-theme CSS filter (CARTO dropped, it now requires an API key)

### Added
- `web/trip-model.js`: pure trip helpers, tested by `tests/test_trip_model.py`
- `tools/cdp-shot.js`: exact-viewport PNG screenshots through headless Chrome
- Design docs: use cases and user journey, three UX redesign options with prototypes
  (`docs/ux/redesign-2026-11/`), trip detail design and plan

### Fixed
- ±10 s and arrow keys move across GPS gaps instead of getting stuck (`TripModel.nudgeIndex`)
- Trips whose `video_sync` is `unavailable` fall back to elapsed-time mapping (`TripModel.hasFineSync`)
- Side-by-side layout resets for trips with a single camera; swapping the main camera in independent mode
  seeks it to the current point
- Separate "GPS indisponível neste momento do vídeo" note instead of a false "sem gravação" note
- Seeking into a stretch without footage of the main camera pauses both cameras (pre-existing)
- Quality pill tooltip opens on click/tap again; big play button centered on the main camera

### Documentation
- `CLAUDE.md` rewritten to match the current code (code map, real input paths, video merging, new UI,
  tests); personal trip data removed from tracked docs

## [0.5.0] - 2026-11-22

### Added
- **Estúdio de viagem dashboard**: wide map, rear/front cameras side by side and a shared timeline,
  with clickable speed/altitude charts and optional map follow mode
- **Per-camera video/GPS sync (`video_sync`)**: each GPS point maps to the real second of each camera's
  merged video, or `null` where a camera has no footage; the dashboard warns about missing coverage
- **Clock calibration confidence**: `offset_samples`, `offset_spread_s`, `offset_typical_spread_s`,
  `offset_outlier_segments` and `confidence` (`high`/`medium`/`low`) in `video_sync`, with a dashboard warning
  for `medium` and `low`
- **Trip importer** (`python3 -m src.processing.trip_import`): detects the mounted DDPAI disk, lists trips by
  local day and imports one, several or all; new trips are merged into the existing index
- **`tools/refresh_video_sync.py`**: recomputes points and `video_sync` for already imported trips without
  re-merging videos (backs up and replaces `data/trips.json` atomically, preserving its permissions)
- **HTTP server with Range support** (`src.processing.http_server`, port 8765) so large videos can be seeked
- **Route selection and export**: pick a start/end on the timeline and export the geometry as GPX or KML
  (not a guaranteed navigable route)
- Selected route coordinates shown in degrees/minutes/seconds (DMS)
- **`tools/extract_photos.sh`**: copies the camera's JPEGs to a local folder (`--dry-run`, `--include-tmp`)
- Accessibility and responsive layout: keyboard-operable trip list, focus outlines, ARIA labels and live
  regions, cameras stay side by side down to ~700px

### Changed
- `./run.sh` now serves the dashboard on port 8765 (was 8000) through `src.processing.http_server`
- Trip dates and labels use the NMEA RMC date and the local time zone instead of assuming UTC
- CI runner pinned to `ubuntu-24.04` so Python 3.9 stays available

### Fixed
- Stale GPS fixes left in the camera buffer at the end of some `.gpx` files are dropped (a fix whose full
  date+time goes backwards, or jumps forward more than 120 s); boundary points map by the video window that
  contains them instead of only by `camera_segment`
- Unreadable or truncated TAR archives are reported with their path instead of being silently treated as parked
- A trip with only one camera is no longer reported as `partial`
- Linked playback: one camera reaching its natural end no longer pauses the other, and a user scrub is no
  longer snapped to a GPS sample time
- Range server ignores malformed Range headers (serves the full file) and silences client aborts
- `.gitignore` rule for `*.git` TAR archives was disabled by an inline comment

### Known limitations
- The clock offset is a per-trip median estimate with ~1 s resolution (file names), not absolute accuracy
- With stale GPS fixes removed, some `.git` files are classified as parked; a fresh import excludes them from
  the trip, while `refresh_video_sync.py` keeps the composition already imported
- Point indices change when stale fixes are removed, so ranges selected or exported before a refresh no
  longer apply
- GPX export carries no timestamps or elevation

## [0.2.2] - 2026-03-15

### Added
- **watch.sh**: Polling watchdog for real-time SD card monitoring
- Auto-detection of new dashcam TAR archives on SD card (30-second poll interval)
- Automatic build triggering when new recordings detected
- Support for both sequential and parallel builds via `--parallel` flag
- Pre-build backup of `data/trips.json` for safety
- macOS Notification Center alerts on build completion and failure
- State tracking via `data/.last_tar_count` (gitignored)

## [0.1.0] - 2026-03-12

### Added
- GPS extraction from NMEA sentences ($GPRMC, $GPGGA) in .git TAR archives
- Automatic trip group detection (30-minute gap threshold)
- Trip validation (speed > 0 km/h, altitude coverage, matching video counts)
- FFmpeg video merging with H.264 720p re-encoding (CRF 26, ~70% size reduction)
- Parallel build variant (`build_parallel.sh`) for 2.5–3.5× speedup
- Interactive web dashboard (Leaflet.js maps, Chart.js speed/altitude charts)
- Rear + front video players linked to trip GPS data
- Configurable encoding parameters (resolution, quality, preset speed)
- Distance calculation using Haversine formula
- NMEA checksum validation with graceful error handling
- JSON-based trip database with automatic regeneration
