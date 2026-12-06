"""Build ``data/trips.json`` from the camera's own GPS tracks (``DCIM/205trajectory``).

Usage: ``python3 -m src.extraction.build_from_trajectory TRAJ_DIR TAR_DIR REAR FRONT OUT``
(``TAR_DIR`` may be ``-`` for none). The NMEA ``.git`` archives in ``TAR_DIR`` are only used to
check the trajectory clock; the trips themselves come from the trajectory points.
``build`` takes explicit paths and never uses the ``sys.argv`` globals of ``build_database``.
"""
import glob
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from src.extraction import build_database as bd
from src.extraction.trajectory import (camera_offset_s, check_clock, group_trajectories,
                                       load_trajectories, select_videos, trip_id, trip_points)


def _nmea_points(tar_dir, start_cam, end_cam, unreadable):
    """GPS points of the ``.git`` archives whose camera-clock window overlaps ``[start_cam, end_cam]``."""
    points = []
    if not tar_dir:
        return points
    for path in sorted(glob.glob(os.path.join(tar_dir, '*.git'))):
        start, duration = bd.parse_tar_filename(path)
        if start is None or not (start <= end_cam and start + timedelta(seconds=duration) > start_cam):
            continue
        errors = []
        points.extend(bd.extract_gps_from_tar(path, errors=errors))
        unreadable.extend(errors)
    return sorted(points, key=lambda point: point['timestamp'])


def _warn_unreadable(title, errors):
    if errors:
        print("Aviso: %s (%d):" % (title, len(errors)))
        for path, error in errors:
            print("  %s: %s: %s" % (path, type(error).__name__, error))


def build(traj_dir, tar_dir, rear_dir, front_dir, out_dir):
    """Write ``OUT/data/trips.json``, the merge report and merged videos. Returns 0, or 1 without trips."""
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

    print("Lendo trajetorias de %s ..." % traj_dir)
    trajectory_errors = []
    groups = group_trajectories(load_trajectories(traj_dir, errors=trajectory_errors))
    _warn_unreadable("segmentos de trajetoria ilegiveis", trajectory_errors)
    print("  %d viagem(ns) detectada(s)" % len(groups))

    os.makedirs(merged_dir, exist_ok=True)
    merge_info = []
    unreadable_tars = []
    trips = []
    for group in groups:
        points = trip_points(group)
        offset = camera_offset_s(points[0]['timestamp'])
        start_cam = points[0]['timestamp'] - timedelta(seconds=offset)
        end_cam = points[-1]['timestamp'] - timedelta(seconds=offset)
        group_id = trip_id(points)

        rear = select_videos(rear_dir, start_cam, end_cam)
        front = select_videos(front_dir, start_cam, end_cam)
        nmea = _nmea_points(tar_dir, start_cam, end_cam, unreadable_tars)
        calibration = check_clock(points, nmea, offset)

        trip = bd.assemble_trip(group_id, points, rear, front, merged_dir, merge_info,
                                calibration=calibration)
        if trip is None:
            report_lines.append(f"\nGROUP: {group_id} - SKIPPED (GPS validation failed)")
            for err in bd.validate_gps(points):
                report_lines.append(f"  • {err}")
            continue
        trip['video_sync']['clock_source'] = 'trajectory'
        trip['video_sync']['clock_check'] = calibration['clock_check']
        trips.append(trip)
        print("Viagem %s: %.1f km, %d video(s) frontal(is), %d traseiro(s), relogio %s"
              % (group_id, trip['distance_km'], len(front), len(rear), calibration['confidence']))

    _warn_unreadable("arquivos .git ilegiveis", unreadable_tars)
    if not trips:
        print("Nenhuma viagem valida encontrada.")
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
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 5:
        print("Uso: python3 -m src.extraction.build_from_trajectory TRAJ_DIR TAR_DIR REAR FRONT OUT "
              "(TAR_DIR pode ser '-')")
        return 2
    return build(*args)


if __name__ == '__main__':
    sys.exit(main())
