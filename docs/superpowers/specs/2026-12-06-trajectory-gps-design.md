# Trajectory GPS source (DCIM/205trajectory) — design

Status: approved by the project owner on 2026-12-06 (short design).

## Why

The extractor only reads NMEA archives from `DCIM/203gps/tar`. The camera keeps only ~100 of
them (~13 h of driving) and overwrites the oldest, so trips older than that disappear even when
their video is still on the card. The camera also writes `DCIM/205trajectory/`: one folder per
camera "trip" with 1 Hz GeoJSON segments that it keeps for much longer (days). Using it as the GPS
source recovers those trips: with video where the card still has it, map-only where it doesn't.

## Goals

- Build trips from `205trajectory` and import them with `trip_import` by local date, like today.
- Use the card's videos as the time/footage reference: each trip gets the videos recorded during
  it, merged and synced point-by-point (same `video_sync` contract as today).
- Trips with no video at all (footage already overwritten) are imported map-only and the UI opens
  them without errors.
- Honest sync confidence: verified against NMEA when the card still has it, `medium` otherwise.

## Non-goals

- Mixing NMEA and trajectory points inside one trip.
- Trajectory support in `build_database_parallel.py`, `refresh_video_sync.py` or `watch.sh`
  (they must keep working unchanged on NMEA input).
- Changing the NMEA path's behaviour or trip ids of already imported trips.

## Anti-goals

- Video that plays out of sync with the map without a warning.
- Personal data (coordinates, places, real trip times) in tracked files or test fixtures.

## Findings that shape the design (measured on a real card)

- Folder layout: `205trajectory/<uuid>/seg_NNNNNN.geojson.gz`; each file is a FeatureCollection with
  top-level `properties` (`tripId`, `timeBase: "UTC"`, `startTs`, `endTs`, `pointCount`, ...) and
  LineString features whose `coordinates` are `[lon, lat, alt_m]` and whose `properties` hold
  parallel arrays `ts` (epoch ms), `speed` (**km/h**, checked against haversine distance: ratio
  1.00), `course` (deg), `hdop`, `sat`, `event`. `hdop` 99.9 marks an invalid fix. There is also a
  `.state/` folder (ignore) and folders can be empty (ignore).
- The camera splits driving into many small trajectories at every stop (several with ~0 km).
- **Clock:** despite `timeBase: UTC`, `ts` follows the camera clock, not GPS time:
  `ts - camera_filename_time` = 10800 s (+1..2 s) on samples where both sources exist, while NMEA
  time is 33..49 s off from it. 10800 s is the camera's time-zone offset (camera clock = local
  time, same as video and `.git` file names). So video sync can use `ts - Z` directly, where Z is
  the camera clock offset.
- Video file names: `YYYYMMDDHHMMSS_DDDD.mp4` (front) and `YYYYMMDDHHMMSS_DDDD_A.mp4` (rear),
  camera clock, `DDDD` = duration in seconds (usually 0060).

## Approaches considered

1. **Trajectory as the only GPS source of these trips; NMEA only to check the clock** — chosen.
   One clock per trip, simple grouping, and NMEA (when present) still raises confidence.
2. NMEA where present, trajectory filling gaps — rejected: one trip would mix two clocks ~50 s
   apart, so map and video would jump out of sync mid-trip.
3. Trajectory only, never look at NMEA — rejected: we would lose the only independent check of
   the clock and always report `medium`.

## Design

```mermaid
flowchart TD
    T["205trajectory/*/seg_*.geojson.gz"] --> R[read_trajectory: points, drop invalid fixes]
    R --> G["group_trajectories: drop parked pieces, merge gaps < 30 min, drop trips < 2 km"]
    G --> W["camera window = point ts - Z"]
    V["200video/front + rear"] --> S[select_videos overlapping the window]
    W --> S
    N["203gps/tar (if still present)"] --> C["check_clock: measure Z against NMEA"]
    G --> C
    S --> A[build_video_sync with explicit calibration]
    C --> A
    A --> B["shared trip assembly (merge_videos, build_video_sync, stats, idle)"]
    B --> J[data/trips.json via trip_import merge]
```

- **New pure module `src/extraction/trajectory.py`** (stdlib only):
  - `read_trajectory(folder)` → points in the builder's format (`lat, lon, speed_kmh, altitude,
    heading, timestamp` naive UTC from `ts`), sorted, deduplicated by timestamp, dropping fixes with
    `hdop >= 99` or `sat == 0`. Unreadable/corrupt `.gz` files are reported (like unreadable TARs),
    not fatal.
  - `load_trajectories(root)` → list of point lists, skipping `.state` and empty folders.
  - `group_trajectories(trajectories)` → trips: each trajectory piece classified parked with the
    existing rule (distance < 0.6 km OR avg speed < 3.0 km/h, via `compute_trip_stats`) and
    dropped; remaining pieces merged while the gap is ≤ `GAP_THRESHOLD` (30 min); trips with
    distance < `MIN_TRAJECTORY_TRIP_KM` = 2.0 km dropped (manoeuvres).
  - `camera_clock_offset_s(ts)`: default Z = UTC offset of the host's local time zone at that
    instant (the camera is set to local time); overridable by env `DDPAI_CAMERA_UTC_OFFSET_S`.
  - `select_videos(video_dir, start_cam, end_cam)` → videos whose `[start, start+DDDD)` overlaps
    the trip's camera window, sorted.
  - Video sync: `build_video_sync` accepts an explicit clock calibration, so trajectory points
    (which have no `camera_segment`) are located in the merged video by camera time `ts - Z`.
  - `check_clock(points, nmea_points, default_offset_s)` → `(offset_s, confidence)`: find the shift
    between trajectory and NMEA by minimizing the median distance of moving points (speed > 10 km/h)
    over shifts −180..180 s; combine with the NMEA calibration (`estimate_clock_calibration`) to get
    the trajectory−camera offset. Agreement with the default within 3 s → `high` (use the measured
    value); within 10 s → `medium`; worse → `low` plus a printed warning; no NMEA overlap → default
    offset, `medium`.
  - Trip id: camera-clock start of the first point (`timestamp - Z`), `YYYYMMDDHHMMSS`, the same
    clock and format as NMEA trip ids (`.git` names).
- **Shared assembly:** extract the per-group body of `build_database.main()` (video merge, status,
  `build_video_sync`, idle segments, duration checks, JSON entry) into a helper used by both the
  NMEA `main()` and the trajectory builder; `main()` output must stay identical (existing tests).
  For trajectory trips `video_sync.confidence` is overridden by `check_clock` and
  `video_sync.clock_source = "trajectory"` is added (frontend ignores unknown fields).
- **New entry point `src/extraction/build_from_trajectory.py`** `TRAJ_DIR TAR_DIR REAR FRONT OUT`:
  same outputs as `build.sh` (`OUT/data/trips.json`, `OUT/data/merge_report.txt` with `TRIP:`
  markers, `OUT/merged_videos/`).
- **`trip_import`:** `--fonte {auto,trajeto,gps}` (default `auto` = `trajeto` when
  `DCIM/205trajectory` exists). Disk auto-detection also accepts cards that only have
  `205trajectory`. Listing, selection, backup and index merge work as today; selected trips are
  passed as symlinked trajectory folders to the new builder (NMEA folder passed whole, for the
  clock check). The listing shows, per trip, whether it has video.
- **Frontend:** a trip with `video_rear` and `video_front` null opens (map, timeline, chapters, a
  "Sem vídeo" state) without JS errors; fix only if it doesn't.

## Left to the builder

Exact helper boundaries in `build_database.py`, report wording, and the CLI output format, as long
as the NMEA path keeps its behaviour and tests use synthetic data only.
