# Video-first trajectory import: stops and video without GPS — design

Status: approved by the project owner on 2026-12-07 (option "2a", short design).

## Why

Trajectory trips are built from GPS first and only then get the videos of their window. Parked
pieces (< 0.6 km or < 3 km/h) and trips under 2 km are dropped, so the footage recorded while the
car stood still with the camera on (or drove a short hop) is never merged. On a real weekend that
was ~100 min per camera. For the owner the **video is mandatory; GPS, km and stats are not**.

## Goals

- Every video of an imported period ends up in the index: in a trip, in a **stop** entry, or in a
  **video-without-GPS** entry.
- Existing trips keep their ids, windows and merged files (no re-merge of large videos).
- The import can build only the new entries of a day.

## Non-goals

- Merging stops into the neighbouring trips (option "2b", rejected: re-merges ~150 GB).
- The NMEA source (`build.sh`) and `refresh_video_sync.py`.

## Anti-goals

- A video merged twice (in a trip and in a stop).
- A stop replacing a trip (or the other way round) as a "duplicate from another source".
- Invented positions presented as measured GPS.

## Approaches

1. **Separate entries for leftover footage (chosen).** Trips unchanged; leftover pieces with video
   become `kind: "stop"`; videos with no trajectory near them become `kind: "video"`.
2. Merge stops into the adjacent trips — rejected (re-merge, no disk space, ids change).
3. Only copy the leftover files aside — kept as a safety step, not as the archive.

## Design

```mermaid
flowchart TD
    T[load_trajectories] --> G[group_trajectories: trips as today]
    T --> L[leftover pieces: not in a trip, not overlapping a trip window]
    G --> UV[videos used by trips]
    L --> S["stop blocks (gap <= 5 min) with unused videos -> kind stop"]
    UV --> S
    V[all videos of the card] --> O["unused videos within 30 min of any trajectory point -> kind video"]
    S --> O
    G --> E[plan_entries: trip / stop / video, each with id, points, rear, front]
    S --> E
    O --> E
    E --> B["build_from_trajectory (optional --ids: assemble only those)"]
    E --> I["trip_import listing: viagem / parada / vídeo sem GPS"]
```

- `trajectory.plan_entries(trajectories, rear_dir, front_dir)` returns `Entry(kind, id, points,
  rear, front)` sorted by start; video selection uses the default camera offset.
  - `trip`: `group_trajectories` as today; the builder still re-selects its videos with the
    measured clock.
  - `stop`: leftover pieces (not in a trip and not overlapping any trip window), merged while the
    gap is <= `STOP_GAP_S` (300 s); kept only if they have videos not used by a trip.
  - `video`: unused videos, grouped while the gap is <= `STOP_GAP_S`, whose window is within
    `ORPHAN_ATTACH_S` (1800 s) of a trajectory point. Points: 1 per second over the block, all at
    the position of the trajectory point nearest in time, speed 0 (`position_source:
    "estimated"`). Videos far from any trajectory are left out (other days/old files).
  - Stops get the same kind of still points for every second of their videos that has no real
    point (recording starts before the GPS fix), so the whole footage is reachable on the
    timeline (`position_source: "partly_estimated"`, `estimated_points`).
- Stops and video entries are not GPS-validated (motion/altitude are not required) and get
  `video_sync` with the default offset (`clock_check: "none"`).
- JSON: new field `kind` (`trip`/`stop`/`video`; missing = `trip`) and, for `video`,
  `position_source: "estimated"`. Frontend: title prefixed "Parada · " / "Vídeo sem GPS · ".
- `build_from_trajectory ... [--ids ID,ID]`; `trip_import` passes all trajectory folders of the
  card plus the ids of the selected entries, so videos used by unselected trips stay excluded.
- `trip_import` overlap replacement ignores `stop`/`video` entries on both sides.

## Left to the builder

Exact listing wording and report lines, as long as the NMEA path and existing trips are unchanged.
