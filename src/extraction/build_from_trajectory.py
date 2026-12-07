"""Build ``data/trips.json`` from the camera's own GPS tracks (``DCIM/205trajectory``).

Usage: ``python3 -m src.extraction.build_from_trajectory TRAJ_DIR TAR_DIR REAR FRONT OUT [--ids ID,ID]``
(``TAR_DIR`` may be ``-`` for none; ``--ids`` assembles only those entries). Besides trips, footage
outside them becomes ``stop`` and ``video`` entries (see ``trajectory.plan_entries``). The NMEA ``.git`` archives in ``TAR_DIR`` are only used to
check the trajectory clock; the trips themselves come from the trajectory points.
``build`` takes explicit paths and never uses the ``sys.argv`` globals of ``build_database``.
"""
import glob
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from src.extraction import build_database as bd
from src.extraction.trajectory import (CameraOffsetError, camera_offset_s, check_clock, load_trajectories,
                                       plan_entries, select_videos)

CLOCK_WIDE_WINDOW = timedelta(days=1)       # archive search margin when the default offset may be wrong
CLOCK_UTC_MARGIN = timedelta(minutes=5)    # NMEA points kept around the trip (true UTC time)


def _nmea_points(tar_dir, start_cam, end_cam, unreadable, utc_range, cache):
    """GPS points of the ``.git`` archives whose camera-clock window overlaps ``[start_cam, end_cam]``.

    Only archives with at least one point inside ``utc_range`` (UTC, the trip plus a margin) are
    used, and they are used whole: clipping one would make its first fixes look late and skew the
    clock calibration. ``cache`` maps an archive path to its parsed points so each archive is
    read, and its errors reported, once.
    """
    points = []
    if not tar_dir:
        return points
    first_utc, last_utc = utc_range
    for path in sorted(glob.glob(os.path.join(tar_dir, '*.git'))):
        start, duration = bd.parse_tar_filename(path)
        if start is None or not (start <= end_cam and start + timedelta(seconds=duration) > start_cam):
            continue
        if path not in cache:
            errors = []
            cache[path] = bd.extract_gps_from_tar(path, errors=errors)
            unreadable.extend(errors)
        if any(first_utc <= p['timestamp'] <= last_utc for p in cache[path]):
            points.extend(cache[path])
    return sorted(points, key=lambda point: point['timestamp'])


def _warn_unreadable(title, errors):
    if errors:
        print("AVISO: %s (%d):" % (title, len(errors)))
        for path, error in errors:
            print("  %s: %s: %s" % (path, type(error).__name__, error))


def _camera_window(points, offset):
    """Camera-clock ``(start, end)`` of the trip for a given offset."""
    return (points[0]['timestamp'] - timedelta(seconds=offset),
            points[-1]['timestamp'] - timedelta(seconds=offset))


def build(traj_dir, tar_dir, rear_dir, front_dir, out_dir, ids=None):
    """Write ``OUT/data/trips.json``, the merge report and merged videos.

    ``ids`` (optional) limits the entries that are assembled; all trajectories are still read so
    that videos of the other trips are never taken by a stop.
    Returns 0, 1 without trips, or 2 when ``DDPAI_CAMERA_UTC_OFFSET_S`` is invalid.
    """
    try:
        return _build(traj_dir, tar_dir, rear_dir, front_dir, out_dir, ids)
    except CameraOffsetError as error:
        print("ERRO: %s" % error, file=sys.stderr)
        return 2


def _build(traj_dir, tar_dir, rear_dir, front_dir, out_dir, ids=None):
    if tar_dir == '-':
        tar_dir = None
    merged_dir = os.path.join(out_dir, 'merged_videos')
    report_file = os.path.join(out_dir, 'data', 'merge_report.txt')
    report_lines = ["VIDEO MERGE DEBUG REPORT", "=" * 80,
                    f"Generated: {datetime.now(timezone.utc).isoformat()}",
                    f"Trajectory Directory: {traj_dir}",
                    f"TAR Directory: {tar_dir}",
                    f"Rear Videos: {rear_dir}",
                    f"Front Videos: {front_dir}",
                    f"Output Directory: {out_dir}",
                    "=" * 80]

    print("Lendo trajetórias de %s ..." % traj_dir)
    trajectory_errors = []
    entries = plan_entries(load_trajectories(traj_dir, errors=trajectory_errors), rear_dir, front_dir)
    _warn_unreadable("segmentos de trajetória ilegíveis", trajectory_errors)
    # Videos planned for stop/video entries never go to a trip, even when the measured clock
    # widens the trip window over them.
    others = {path for entry in entries if entry.kind != 'trip' for path in entry.rear + entry.front}
    if ids is not None:
        wanted = set(ids)
        entries = [entry for entry in entries if entry.id in wanted]
    print("  %d viagem(ns), %d parada(s) com vídeo, %d trecho(s) de vídeo sem GPS"
          % tuple(sum(entry.kind == kind for entry in entries) for kind in ('trip', 'stop', 'video')))

    os.makedirs(merged_dir, exist_ok=True)
    merge_info = []
    unreadable_tars = []
    archive_cache = {}
    trips = []
    for entry in entries:
        points = entry.points
        offset = camera_offset_s(points[0]['timestamp'])
        group_id = entry.id
        if entry.kind == 'trip':
            start_cam, end_cam = _camera_window(points, offset)
            utc_range = (points[0]['timestamp'] - CLOCK_UTC_MARGIN, points[-1]['timestamp'] + CLOCK_UTC_MARGIN)
            nmea = _nmea_points(tar_dir, start_cam, end_cam, unreadable_tars, utc_range, archive_cache)
            calibration = check_clock(points, nmea, offset)
            if calibration['clock_check'] != 'nmea' and tar_dir:
                # The default offset may be wrong (host zone differs from the camera zone), which would
                # hide the right archives: search a wide window and let check_clock measure it.
                nmea = _nmea_points(tar_dir, start_cam - CLOCK_WIDE_WINDOW, end_cam + CLOCK_WIDE_WINDOW,
                                    unreadable_tars, utc_range, archive_cache)
                calibration = check_clock(points, nmea, offset)
            if calibration['clock_check'] == 'nmea':
                start_cam, end_cam = _camera_window(points, calibration['offset_s'])
            rear = [path for path in select_videos(rear_dir, start_cam, end_cam) if path not in others]
            front = [path for path in select_videos(front_dir, start_cam, end_cam) if path not in others]
        else:
            # Stops and footage without GPS: nothing moves to measure the clock against.
            calibration = check_clock(points, [], offset)
            rear, front = entry.rear, entry.front

        trip = bd.assemble_trip(group_id, points, rear, front, merged_dir, merge_info,
                                calibration=calibration, require_motion=entry.kind == 'trip')
        if trip is None:
            report_lines.append(f"\nGROUP: {group_id} - SKIPPED (GPS validation failed)")
            for err in bd.validate_gps(points):
                report_lines.append(f"  • {err}")
            continue
        trip['kind'] = entry.kind
        estimated = sum(1 for point in points if point.get('estimated'))
        if estimated:
            trip['position_source'] = 'estimated' if estimated == len(points) else 'partly_estimated'
            trip['estimated_points'] = estimated
        trip['video_sync']['clock_source'] = 'trajectory'
        trip['video_sync']['clock_check'] = calibration['clock_check']
        trip['video_sync']['clock_check_delta_s'] = calibration['clock_check_delta_s']
        trips.append(trip)
        print("%s %s: %.1f km, %d vídeo(s) dianteiro(s), %d traseiro(s), relógio %s"
              % ({'trip': 'Viagem', 'stop': 'Parada', 'video': 'Vídeo sem GPS'}[entry.kind], group_id,
                 trip['distance_km'], len(front), len(rear), calibration['confidence']))

    _warn_unreadable("arquivos .git ilegíveis", unreadable_tars)
    if not trips:
        print("Nenhuma viagem válida encontrada.")
        return 1

    output_json = os.path.join(out_dir, 'data', 'trips.json')
    os.makedirs(os.path.dirname(output_json), exist_ok=True)
    with open(output_json, 'w') as handle:
        json.dump({'generated_at': datetime.now(timezone.utc).isoformat(), 'trips': trips}, handle)
    report_lines.extend(merge_info)
    bd.save_merge_report(report_file, report_lines)
    print("Banco de dados gravado: %s (%d viagem(ns))" % (output_json, len(trips)))
    return 0


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    ids = None
    if len(args) == 7 and args[5] == '--ids':
        ids = [value for value in args[6].split(',') if value]
        args = args[:5]
    if len(args) != 5:
        print("Uso: python3 -m src.extraction.build_from_trajectory TRAJ_DIR TAR_DIR REAR FRONT OUT [--ids ID,ID] "
              "(TAR_DIR pode ser '-')")
        return 2
    return build(*args, ids=ids)


if __name__ == '__main__':
    sys.exit(main())
