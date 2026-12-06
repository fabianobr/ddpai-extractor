"""Read the camera's own GPS tracks (``DCIM/205trajectory/<uuid>/seg_NNNNNN.geojson.gz``).

Each folder is one camera "trip" (the camera starts a new one at every stop). A segment is a
gzip-compressed GeoJSON FeatureCollection whose LineString feature carries parallel arrays
(``ts`` epoch ms UTC, ``speed`` km/h, ``course``, ``hdop``, ``sat``) and ``coordinates``
as ``[lon, lat, alt]``.

Points are returned in the same dict format the NMEA builder uses (``lat, lon, speed_kmh,
altitude, heading, timestamp``) so they can feed ``compute_trip_stats``, ``validate_gps``,
``detect_idle_segments`` and ``assemble_trip``. Timestamps are naive UTC datetimes with
millisecond precision kept as-is (no rounding); duplicates are removed by exact timestamp.
"""
import glob
import gzip
import json
import logging
import os
import re
from collections import namedtuple
from datetime import datetime, timedelta, timezone

from src.extraction.build_database import GAP_THRESHOLD, compute_trip_stats

logger = logging.getLogger(__name__)

Trajectory = namedtuple('Trajectory', 'folder points')

MIN_TRAJECTORY_TRIP_KM = 2.0
INVALID_HDOP = 99.0          # hdop >= 99 (the camera writes 99.9) marks an invalid fix
PARKED_MAX_DISTANCE_KM = 0.6  # same parked rule as build_database.is_parking_file
PARKED_MAX_AVG_SPEED_KMH = 3.0
CAMERA_OFFSET_ENV = 'DDPAI_CAMERA_UTC_OFFSET_S'

_EPOCH = datetime(1970, 1, 1)
_VIDEO_NAME = re.compile(r'^(\d{14})_(\d{4})(?:_[A-Za-z])?\.mp4$')


def _utc_from_ms(ms):
    return _EPOCH + timedelta(milliseconds=ms)


def _segment_points(path):
    """Parse one segment file into point dicts (invalid fixes dropped). Raises on unreadable data."""
    with gzip.open(path, 'rt', encoding='utf-8') as handle:
        collection = json.load(handle)
    points = []
    for feature in collection['features']:
        coordinates = feature['geometry']['coordinates']
        props = feature['properties']
        count = len(coordinates)
        stamps = props['ts']
        speeds = props.get('speed') or [0.0] * count
        courses = props.get('course') or [0.0] * count
        hdops = props.get('hdop') or [0.0] * count
        sats = props.get('sat') or [1] * count
        for i in range(count):
            if hdops[i] is not None and hdops[i] >= INVALID_HDOP:
                continue
            if sats[i] == 0:
                continue
            lon, lat = coordinates[i][0], coordinates[i][1]
            altitude = coordinates[i][2] if len(coordinates[i]) > 2 else 0.0
            points.append({
                'lat': lat,
                'lon': lon,
                'speed_kmh': float(speeds[i] or 0.0),
                'altitude': float(altitude or 0.0),
                'heading': float(courses[i] or 0.0),
                'timestamp': _utc_from_ms(stamps[i]),
            })
    return points


def _dedup_sorted(points):
    """Sort by timestamp and keep the first point of each timestamp."""
    seen = set()
    unique = []
    for point in sorted(points, key=lambda p: p['timestamp']):
        if point['timestamp'] not in seen:
            seen.add(point['timestamp'])
            unique.append(point)
    return unique


def read_trajectory(folder, errors=None):
    """Read every segment of one trajectory folder as sorted, deduplicated point dicts.

    A segment that cannot be read (corrupt gzip/JSON, unexpected structure) is never silent:
    the path and exception are logged and, if ``errors`` is a list, appended as
    ``(path, exception)``. Points of the other segments are still returned.
    """
    points = []
    for path in sorted(glob.glob(os.path.join(folder, 'seg_*.geojson.gz'))):
        try:
            points.extend(_segment_points(path))
        except Exception as e:
            logger.warning("Unreadable trajectory segment %s: %s: %s", path, type(e).__name__, e)
            if errors is not None:
                errors.append((path, e))
    return _dedup_sorted(points)


def load_trajectories(root, errors=None):
    """Load every trajectory folder under ``root``, sorted by first timestamp.

    Skips ``.state``, anything that is not a folder, and folders without valid points.
    """
    trajectories = []
    for name in sorted(os.listdir(root)):
        folder = os.path.join(root, name)
        if name == '.state' or not os.path.isdir(folder):
            continue
        points = read_trajectory(folder, errors=errors)
        if points:
            trajectories.append(Trajectory(folder, points))
    trajectories.sort(key=lambda t: t.points[0]['timestamp'])
    return trajectories


def _is_parked(trajectory):
    stats = compute_trip_stats(trajectory.points)
    return (stats['distance_km'] < PARKED_MAX_DISTANCE_KM
            or stats['avg_speed'] < PARKED_MAX_AVG_SPEED_KMH)


def trip_points(group):
    """Merge the points of a group of trajectories (sorted, deduplicated by timestamp)."""
    return _dedup_sorted([p for trajectory in group for p in trajectory.points])


def group_trajectories(trajectories):
    """Group trajectories into trips.

    Parked pieces are dropped; remaining ones whose gap to the previous piece is at most
    ``GAP_THRESHOLD`` seconds join the same trip; trips under ``MIN_TRAJECTORY_TRIP_KM`` are dropped.
    """
    moving = sorted((t for t in trajectories if not _is_parked(t)),
                    key=lambda t: t.points[0]['timestamp'])
    groups = []
    prev_end = None
    for trajectory in moving:
        start = trajectory.points[0]['timestamp']
        if groups and (start - prev_end).total_seconds() <= GAP_THRESHOLD:
            groups[-1].append(trajectory)
        else:
            groups.append([trajectory])
        end = trajectory.points[-1]['timestamp']
        prev_end = end if prev_end is None else max(prev_end, end)
    return [g for g in groups
            if compute_trip_stats(trip_points(g))['distance_km'] >= MIN_TRAJECTORY_TRIP_KM]


def camera_offset_s(timestamp):
    """Camera-clock offset in seconds: ``offset_s = point_timestamp - camera_time``.

    Env ``DDPAI_CAMERA_UTC_OFFSET_S`` overrides; otherwise it is minus the host local zone's
    UTC offset at ``timestamp`` (naive UTC), e.g. UTC-3 -> 10800.
    """
    override = os.environ.get(CAMERA_OFFSET_ENV)
    if override not in (None, ''):
        return float(override)
    local = timestamp.replace(tzinfo=timezone.utc).astimezone()
    return -local.utcoffset().total_seconds()


def trip_id(points):
    """Trip id: camera-clock time of the first point, ``YYYYMMDDHHMMSS``."""
    first = points[0]['timestamp']
    camera_time = first - timedelta(seconds=camera_offset_s(first))
    return camera_time.strftime('%Y%m%d%H%M%S')


def select_videos(video_dir, start_cam, end_cam):
    """Videos in ``video_dir`` whose window ``[start, start+DDDD s)`` overlaps ``[start_cam, end_cam]``.

    Names are ``YYYYMMDDHHMMSS_DDDD.mp4`` or ``..._DDDD_A.mp4``; others are ignored. Sorted by path.
    """
    selected = []
    for path in glob.glob(os.path.join(video_dir, '*.mp4')):
        match = _VIDEO_NAME.match(os.path.basename(path))
        if not match:
            continue
        try:
            start = datetime.strptime(match.group(1), '%Y%m%d%H%M%S')
        except ValueError:
            continue
        end = start + timedelta(seconds=int(match.group(2)))
        if start <= end_cam and end > start_cam:
            selected.append(path)
    return sorted(selected)
