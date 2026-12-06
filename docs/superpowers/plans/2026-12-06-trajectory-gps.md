# Trajectory GPS Source Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and import trips from the camera's `DCIM/205trajectory` GeoJSON tracks, with the card's videos merged and synced, so trips whose NMEA archives were overwritten are recovered.

**Architecture:** A pure module `src/extraction/trajectory.py` reads/group trajectories and checks the clock; the per-trip body of `build_database.main()` becomes a reusable `assemble_trip()` helper used by both the NMEA builder and a new `build_from_trajectory` entry point; `trip_import` chooses the source and calls the right builder.

**Tech Stack:** Python 3 standard library (gzip, json, unittest), existing ffmpeg helpers (mocked in tests), plain JS frontend.

**Spec:** `docs/superpowers/specs/2026-12-06-trajectory-gps-design.md`

## Global Constraints

- Python standard library only; no new dependencies.
- Tests run with `python3 -m unittest discover -s tests -v`; every test uses synthetic data only (coordinates near lat 0 / lon 0, made-up times). Never copy real trips, coordinates or places into tracked files.
- NMEA path (`build.sh`, `build_database.main()`, `build_database_parallel.py`, `refresh_video_sync.py`) keeps its behaviour; existing tests must keep passing.
- Trajectory constants: invalid fix = `hdop >= 99` or `sat == 0`; parked piece = distance < 0.6 km OR avg speed < 3.0 km/h (existing `compute_trip_stats`); merge gap ≤ `GAP_THRESHOLD` (1800 s); `MIN_TRAJECTORY_TRIP_KM = 2.0`; clock agreement ≤ 3 s → `high`, ≤ 10 s → `medium`, else `low`; no NMEA overlap → `medium`; NMEA shift search −180..180 s on points with speed > 10 km/h.
- Clock sign convention (same as `video_timeline`): `offset_s = point_timestamp - camera_time`, so `camera_time = timestamp - timedelta(seconds=offset_s)`. Default `offset_s` Z = minus the host local zone's UTC offset at that instant (UTC−3 → `10800`), overridable by env `DDPAI_CAMERA_UTC_OFFSET_S` (seconds, same sign). Point timestamps are naive UTC. Trip id = camera time of the first point, `%Y%m%d%H%M%S`.
- Conventional Commits; end each commit message with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Work on branch `feature/trajectory-gps`.
- User-facing CLI text in `trip_import` is Portuguese (pt-BR), like the existing messages.

## Review Focus

1. A trajectory `.gz` that is truncated/corrupt → its readable points are skipped with a warning naming the file; the rest of the import continues (test in Task 3).
2. A trip with videos on only one camera, or none → imported, `video_status` `no_front`/`no_rear`/`no_videos`, no crash (test in Task 5).
3. Duplicate/overlapping timestamps across consecutive segment files of one trajectory → deduplicated, sorted (test in Task 3).
4. Trip crossing local midnight → listed under the day it starts *or* ends, like `choose_groups` today (test in Task 6).
5. NMEA overlap present but stationary (no point > 10 km/h) → falls back to default offset with `medium`, no exception (test in Task 4).

---

### Task 1: Calibration override in `build_video_sync`

**Files:**
- Modify: `src/extraction/video_timeline.py` (`build_video_sync`)
- Test: `tests/test_segment_sync.py` (add a class `TestCalibrationOverride`)

**Interfaces:**
- Produces: `build_video_sync(points, rear_videos, front_videos, duration_fn, calibration=None) -> dict`. When `calibration` (same keys as `estimate_clock_calibration` returns: `offset_s, offset_spread_s, offset_typical_spread_s, offset_outlier_segments, offset_samples, confidence`) is given it is used instead of estimating from `camera_segment`. Points without `camera_segment` are located via the existing window lookup.

- [ ] **Step 1: Write the failing test** `test_override_maps_points_without_camera_segment`: two front videos `20260101100000_0060.mp4`, `20260101100100_0060.mp4` (fake paths, `duration_fn=lambda p: 60.0`), no rear; points (no `camera_segment`) with timestamps `datetime(2026,1,1,13,0,30)` and `datetime(2026,1,1,13,1,10)` and `datetime(2026,1,1,13,5,0)`; calibration `{'offset_s': 10800.0, 'offset_spread_s': None, 'offset_typical_spread_s': None, 'offset_outlier_segments': 0, 'offset_samples': 0, 'confidence': 'medium'}`. Assert `front == [30.0, 70.0, None]`, `status == 'partial'`, `confidence == 'medium'`, `clock_offset_s == 10800.0`. Also assert that calling without `calibration` on the same points gives `front == [None, None, None]` (unchanged behaviour).
- [ ] **Step 2: Run** `python3 -m unittest tests.test_segment_sync -v` → new test FAILS (unexpected keyword).
- [ ] **Step 3: Implement** the optional parameter (default keeps current behaviour).
- [ ] **Step 4: Run** the full suite → all PASS.
- [ ] **Step 5: Commit** `feat(sync): allow an explicit clock calibration in build_video_sync`.

### Task 2: Extract `assemble_trip()` from `build_database.main()`

**Files:**
- Modify: `src/extraction/build_database.py` (`main()` per-group body, lines ~1300–1530)
- Test: `tests/test_assemble_trip.py` (new)

**Interfaces:**
- Consumes: Task 1 `build_video_sync(..., calibration=None)`.
- Produces: `assemble_trip(group_id: str, all_points: list, rear_videos: list, front_videos: list, merged_video_dir: str, merge_info: list, calibration: dict | None = None) -> dict | None` — returns the trip dict (same keys/values as `main()` writes today), or `None` when GPS validation fails (it prints the same messages). Appends merge debug lines (preceded by `report_trip_marker(group_id)` when merging) to `merge_info`. Applies the existing min(rear, front) pairing by truncating the sorted lists. Output video files are `os.path.join(merged_video_dir, f'{group_id}_rear.mp4')`; JSON paths stay `merged_videos/{id}_rear.mp4`; existence checks use the real output path. When `calibration` is given it is passed to `build_video_sync`.

- [ ] **Step 1: Write characterization test first** `test_main_output_unchanged`: build a temp dir with one synthetic `.git` TAR (helper like `tests/test_gps_residue.py`: one `.gpx` member `20260101100000_0060_A.gpx` with 60 RMC+GGA sentences moving ~15 m/s, altitude ≠ 0) named `20260101100000_0060.git`, front/rear dirs with empty files `20260101100000_0060.mp4` / `20260101100000_0060_A.mp4`; patch module globals `WORKING_DIR, VIDEO_DIR_REAR, VIDEO_DIR_FRONT, OUTPUT_DIR, MERGED_VIDEO_DIR, OUTPUT_JSON`, patch `merge_videos` to create the output file and return `(True, ['merged'])`, patch `extract_video_duration` to return `60.0`. Run `main()`; assert return 0 and the written trip has `id == '20260101100000'`, `video_status == 'ok'`, `video_rear == 'merged_videos/20260101100000_rear.mp4'`, `gps_points_count == 60`, `video_sync['status'] in ('ok','partial')`, and the report contains `TRIP: 20260101100000`. Run it: PASS on current code (it pins behaviour).
- [ ] **Step 2: Write failing tests for the helper**: `test_assemble_trip_without_videos` (empty lists → `video_status == 'no_videos'`, both video paths `None`, `merge_info == []`), `test_assemble_trip_only_front` (→ `'no_rear'`), `test_assemble_trip_uses_calibration` (calibration with `confidence: 'medium'` → `trip['video_sync']['confidence'] == 'medium'`), `test_assemble_trip_rejects_gps_without_altitude` (all altitudes 0 → returns `None`). Run → FAIL (no `assemble_trip`).
- [ ] **Step 3: Implement** `assemble_trip` by moving the per-group body; `main()` calls it with `MERGED_VIDEO_DIR` and appends non-`None` results.
- [ ] **Step 4: Run** full suite → all PASS (including the characterization test and `build_database_parallel` import).
- [ ] **Step 5: Commit** `refactor(build): extract assemble_trip from main`.

### Task 3: Read and group trajectories (`src/extraction/trajectory.py`)

**Files:**
- Create: `src/extraction/trajectory.py`
- Create: `tests/trajectory_fixtures.py` (writer helper), `tests/test_trajectory.py`

**Interfaces:**
- Consumes: `build_database.compute_trip_stats`, `GAP_THRESHOLD`.
- Produces:
  - `Trajectory = namedtuple('Trajectory', 'folder points')`
  - `read_trajectory(folder: str, errors: list | None = None) -> list[dict]` points `{lat, lon, speed_kmh, altitude, heading, timestamp}` (timestamp naive UTC from `ts` ms), sorted, deduplicated by timestamp, invalid fixes dropped; unreadable files appended to `errors` as `(path, exc)` and logged.
  - `load_trajectories(root: str, errors: list | None = None) -> list[Trajectory]` sorted by first timestamp; skips `.state`, non-dirs and folders with no valid points.
  - `group_trajectories(trajectories: list[Trajectory]) -> list[list[Trajectory]]`.
  - `trip_points(group: list[Trajectory]) -> list[dict]` merged, sorted, deduplicated.
  - `camera_offset_s(timestamp: datetime) -> float` (Z, see Global Constraints).
  - `trip_id(points: list[dict]) -> str`.
  - `select_videos(video_dir: str, start_cam: datetime, end_cam: datetime) -> list[str]` — `*.mp4` whose name window `[start, start+DDDD s)` overlaps `[start_cam, end_cam]`; names `YYYYMMDDHHMMSS_DDDD.mp4` or `..._DDDD_A.mp4`; unparseable names ignored; sorted.
  - `MIN_TRAJECTORY_TRIP_KM = 2.0`
- Fixture helper: `write_trajectory(root, name, start: datetime, n: int, step_deg=0.0002, speed=50.0, alt=10.0, segment_size=600, hdop=1.0, sat=10) -> str` writing `seg_000000.geojson.gz`, … in the real format (top-level `properties` + one LineString feature per file with parallel `ts/speed/course/hdop/sat/event` arrays, `coordinates` `[lon, lat, alt]`), 1 point/s.

- [ ] **Step 1: Write failing tests** in `tests/test_trajectory.py`:
  - `test_reads_points_in_builder_format`: 3 points → `speed_kmh == 50.0`, `altitude == 10.0`, `timestamp == start` (naive UTC), lat/lon swapped correctly from `[lon, lat, alt]`.
  - `test_drops_invalid_fixes`: points with `hdop 99.9` or `sat 0` are dropped.
  - `test_multi_segment_dedup_and_sort`: 1200 points with `segment_size=600` plus a duplicated boundary timestamp → 1200 unique sorted points.
  - `test_corrupt_segment_is_reported`: overwrite one `.gz` with garbage → points of the other segment returned, `errors` has that path.
  - `test_load_skips_state_and_empty`: `.state/x.state` file and an empty folder are ignored.
  - `test_groups_merge_small_gaps_and_drop_parked`: A (10 min moving), B (3 min, speed 0, step 0), C (10 min moving) starting 5 min after A ends → one trip containing A and C only; D starting 40 min after C → second trip.
  - `test_drops_trips_under_2km`: a moving piece of 1.5 km → no trips.
  - `test_trip_id_uses_camera_clock`: with env `DDPAI_CAMERA_UTC_OFFSET_S=10800`, first point `2026-01-01 13:00:05` → `'20260101100005'`.
  - `test_select_videos_overlap`: files `..095930_0060.mp4` (overlaps start), `..100000_0060.mp4`, `..101100_0060.mp4` (after end), `junk.mp4`, rear `..100000_0060_A.mp4` in another dir; window 10:00:00–10:10:00 → first two only.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_trajectory -v` → FAIL (module missing).
- [ ] **Step 3: Implement** the module.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(trajectory): read and group camera trajectory tracks`.

### Task 4: Clock check against NMEA (`check_clock`)

**Files:**
- Modify: `src/extraction/trajectory.py`
- Test: `tests/test_trajectory_clock.py`

**Interfaces:**
- Consumes: `video_timeline.estimate_clock_calibration`, `build_database.haversine_distance`, Task 3 point format.
- Produces: `check_clock(points: list[dict], nmea_points: list[dict], default_offset_s: float) -> dict` returning a calibration dict with the keys of `estimate_clock_calibration` plus `'clock_check': 'nmea' | 'none'` and `'clock_check_delta_s'` (measured − default, or `None`).

Algorithm (not determined by the tests): `O_n = estimate_clock_calibration(nmea_points)['offset_s']`; index trajectory points by whole-second timestamp; take NMEA points with `speed_kmh > 10` (at most 300, evenly sampled); for each shift `s` in −180..180 compute the median distance between each NMEA point at `t` and the trajectory point at `t + s` (skip missing); best `s` = minimum median, accepted only if that median < 30 m; measured offset `Z_m = O_n + s`; `delta = Z_m - default`; `|delta| ≤ 3` → `high` with `offset_s = Z_m`; `≤ 10` → `medium` with `Z_m`; else `low` with `Z_m` and a printed warning. No usable NMEA → `offset_s = default`, `confidence 'medium'`, `clock_check 'none'`.

- [ ] **Step 1: Write failing tests**: synthetic trajectory moving 15 m/s from 13:00:00 for 10 min; NMEA points = same path but timestamps +49 s, each with `camera_segment` = camera-minute name such that `estimate_clock_calibration` gives `O_n = 10849`:
  - `test_agreeing_clock_is_high`: default 10800 → `confidence 'high'`, `offset_s == 10800`, `clock_check 'nmea'`, `clock_check_delta_s == 0`.
  - `test_disagreeing_clock_is_low`: NMEA built with `O_n = 10869` → `confidence 'low'`, `clock_check_delta_s == 20`.
  - `test_no_nmea_is_medium_default`: `nmea_points=[]` → `offset_s == 10800`, `'medium'`, `'none'`.
  - `test_stationary_nmea_falls_back`: all NMEA speeds 0 → same as no NMEA.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(trajectory): check trajectory clock against NMEA`.

### Task 5: Builder entry point `build_from_trajectory`

**Files:**
- Create: `src/extraction/build_from_trajectory.py`
- Test: `tests/test_build_from_trajectory.py`

**Interfaces:**
- Consumes: Task 2 `assemble_trip`, `save_merge_report`, `report_trip_marker`, `extract_gps_from_tar`, `parse_tar_filename`; Task 3 `load_trajectories, group_trajectories, trip_points, trip_id, camera_offset_s, select_videos`; Task 4 `check_clock`.
- Produces: `build(traj_dir: str, tar_dir: str | None, rear_dir: str, front_dir: str, out_dir: str) -> int` (0 ok, 1 no trips) and `python3 -m src.extraction.build_from_trajectory TRAJ_DIR TAR_DIR REAR FRONT OUT` (`TAR_DIR` may be `-` for none). Writes `OUT/data/trips.json` (`{'generated_at', 'trips'}`), `OUT/data/merge_report.txt`, videos to `OUT/merged_videos/`. Per trip: camera window = first/last point `- offset`; videos via `select_videos`; NMEA points from `.git` files in `tar_dir` whose name window overlaps the camera window; `calibration = check_clock(...)`; `trip = assemble_trip(id, points, rear, front, OUT/merged_videos, merge_info, calibration)`; then `trip['video_sync']['clock_source'] = 'trajectory'` and `trip['video_sync']['clock_check'] = calibration['clock_check']`. Avoid importing `build_database` side effects that depend on `sys.argv` length (it reads `sys.argv` at import; call `build()` with explicit paths and never use its globals).

- [ ] **Step 1: Write failing tests** (patch `merge_videos` and `extract_video_duration` as in Task 2):
  - `test_builds_trip_with_videos`: one moving trajectory 10:00–10:10 camera time (env offset 10800), front/rear files covering it, no tar dir → 1 trip, `id` = camera start, `video_status 'ok'`, `video_sync['clock_source'] == 'trajectory'`, `video_sync['confidence'] == 'medium'`, report contains `TRIP: <id>`.
  - `test_trip_without_any_video`: no matching videos → trip present, `video_status 'no_videos'`, `video_rear is None`, `video_sync['status'] == 'unavailable'`.
  - `test_only_front_videos`: → `'no_rear'`.
  - `test_no_trips_returns_1`: only a parked trajectory → returns 1, no JSON written.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(build): build trips from trajectory tracks`.

### Task 6: `trip_import` source selection

**Files:**
- Modify: `src/processing/trip_import.py` (`find_disks`, `import_trips`, `main`, new helpers)
- Test: `tests/test_trip_import_trajectory.py`

**Interfaces:**
- Consumes: Task 3 `load_trajectories, group_trajectories, trip_points, select_videos, camera_offset_s`; Task 5 module CLI.
- Produces:
  - `find_disks()` also returns mounts having `DCIM/205trajectory` (dir).
  - `choose_source(disk: Path, requested: str) -> str` → `'trajeto'` or `'gps'` (`auto`: `trajeto` if `DCIM/205trajectory` is a dir, else `gps`; explicit value must have its folder or `ValueError`).
  - `discover_trajectory_trips(root: str, day: date, zone=None) -> (trips: list[list[Trajectory]], unreadable: list)` — trips overlapping the local day (start or end date == day, like `choose_groups`).
  - `import_trips(paths, rear, front, root=ROOT, runner=subprocess.call, replace_unreadable_index=False, notify=print, source='gps', nmea_dir=None)` — for `source='trajeto'`, `paths` are trajectory folders symlinked into `tmp/traj`, runner command `[sys.executable, '-m', 'src.extraction.build_from_trajectory', tmp/traj, nmea_dir or '-', rear, front, out_dir]`; everything else (backup, merge, report merge) unchanged.
  - CLI: `--fonte {auto,trajeto,gps}` (default `auto`); trajectory listing line `  N. dd/mm HH:MM → dd/mm HH:MM | X.X km | com vídeo|sem vídeo` (vídeo = `select_videos` on front non-empty).
- [ ] **Step 1: Write failing tests**: `test_choose_source_auto_prefers_trajectory`, `test_choose_source_explicit_missing_raises`, `test_find_disks_accepts_trajectory_only_card` (patch `glob.glob`), `test_discover_trips_by_local_day_including_midnight_crossing` (zone UTC−3; a trip 02:50–03:20 UTC on day D+1 belongs to local day D and D+1), `test_import_trajectory_runs_trajectory_builder` (fake runner records argv and writes a minimal `out/data/trips.json`; assert argv[1:3] == `['-m', 'src.extraction.build_from_trajectory']`, the traj dir contains symlinks to the given folders, index merged).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** full suite → PASS (existing `test_trip_import*.py` unchanged).
- [ ] **Step 5: Commit** `feat(import): import trips from trajectory tracks`.

### Task 7: Frontend trip without any video + docs

**Files:**
- Modify (only if needed): `web/index.html`, `web/trip-model.js`
- Test: `tests/test_frontend_no_video.py` (new; Node-based like `tests/test_frontend_timeline.py`, or static checks if the logic is in `index.html`)
- Modify: `CLAUDE.md`, `AGENTS.md` (if it lists sources), `README.md`, `docs/CHANGELOG.md`

- [ ] **Step 1:** Trace in `web/index.html` what happens for a trip with `video_rear: null, video_front: null, video_status: 'no_videos', video_sync: {status: 'unavailable', rear: [null…], front: [null…]}`: video stage, transport, chapters, PiP/swap, keyboard shortcuts. Write a test pinning the pure logic involved (e.g. `trip-model.js` chapters for a no-video trip include no crash and a "Sem vídeo" chapter/state) → run, observe pass/fail.
- [ ] **Step 2:** Fix only what fails; rerun → PASS.
- [ ] **Step 3:** Docs: CLAUDE.md (code map: `trajectory.py`, `build_from_trajectory.py`; Data Processing: trajectory source, clock finding, `clock_source`/`clock_check` fields; `trip_import --fonte`), README usage line, CHANGELOG `Unreleased` entry.
- [ ] **Step 4:** Full suite → PASS. **Commit** `feat(web): open trips without video` / `docs: trajectory GPS source` (separate commits).
