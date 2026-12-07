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
import math
import os
import re
from bisect import bisect_left
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from statistics import median

from src.extraction.build_database import GAP_THRESHOLD, compute_trip_stats, haversine_distance
from src.extraction.video_timeline import estimate_clock_calibration

logger = logging.getLogger(__name__)

Trajectory = namedtuple('Trajectory', 'folder points')
# One item of the archive: kind 'trip' (driving), 'stop' (footage while parked or a short hop) or
# 'video' (footage with no trajectory point; ``points`` stand still at the nearest known position).
Entry = namedtuple('Entry', 'kind id points rear front')

MIN_TRAJECTORY_TRIP_KM = 2.0
INVALID_HDOP = 99.0          # hdop >= 99 (the camera writes 99.9) marks an invalid fix
PARKED_MAX_DISTANCE_KM = 0.6  # same parked rule as build_database.is_parking_file
PARKED_MAX_AVG_SPEED_KMH = 3.0
CAMERA_OFFSET_ENV = 'DDPAI_CAMERA_UTC_OFFSET_S'
CLOCK_HIGH_MAX_DELTA_S = 3.0     # measured vs default offset: <= 3 s high, <= 10 s medium, else low
CLOCK_MEDIUM_MAX_DELTA_S = 10.0
CLOCK_MIN_SPEED_KMH = 10.0       # only moving NMEA points can pin down a time shift
CLOCK_MAX_SAMPLES = 300
CLOCK_MAX_SHIFT_S = 180
CLOCK_MAX_MEDIAN_M = 30.0        # best shift must match the path this closely
CLOCK_MIN_MATCHES = 3            # a shift needs this many overlapping points to count
STOP_GAP_S = 300                 # leftover pieces / videos this close form one stop or video entry
ORPHAN_ATTACH_S = 1800           # footage without GPS is kept if a trajectory point is this close

_EPOCH = datetime(1970, 1, 1)
_VIDEO_NAME = re.compile(r'^(\d{14})_(\d{4})(?:_[A-Za-z])?\.mp4$')


def _is_number(value):
    """True for a finite int/float (``None``, strings and booleans are not numbers)."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _utc_from_ms(ms):
    return _EPOCH + timedelta(milliseconds=ms)


def _item(values, i):
    """``values[i]``, or ``None`` when the array is missing or shorter than the coordinates."""
    return values[i] if isinstance(values, list) and i < len(values) else None


def _number_or_zero(value):
    return float(value) if _is_number(value) else 0.0


def _segment_points(path):
    """Parse one segment file into point dicts (invalid fixes dropped). Raises on unreadable data.

    A bad value in one point (non-numeric speed/course/hdop, short property arrays) affects only
    that point; only a missing time or position drops it.
    """
    with gzip.open(path, 'rt', encoding='utf-8') as handle:
        collection = json.load(handle)
    points = []
    for feature in collection['features']:
        coordinates = feature['geometry']['coordinates']
        props = feature['properties']
        stamps = props['ts']
        speeds, courses = props.get('speed'), props.get('course')
        hdops, sats = props.get('hdop'), props.get('sat')
        for i, coordinate in enumerate(coordinates):
            hdop = _item(hdops, i)
            if _is_number(hdop) and hdop >= INVALID_HDOP:
                continue
            if _item(sats, i) == 0:
                continue
            if not isinstance(coordinate, list) or len(coordinate) < 2:
                continue
            lon, lat = coordinate[0], coordinate[1]
            stamp = _item(stamps, i)
            if not (_is_number(stamp) and _is_number(lat) and _is_number(lon)):
                continue  # a point without a usable time/position cannot be placed on the trip
            altitude = coordinate[2] if len(coordinate) > 2 else 0.0
            if not _is_number(altitude):
                altitude = 0.0  # keep the fix: the position matters more than a missing altitude
            points.append({
                'lat': lat,
                'lon': lon,
                'speed_kmh': _number_or_zero(_item(speeds, i)),
                'altitude': float(altitude),
                'heading': _number_or_zero(_item(courses, i)),
                'timestamp': _utc_from_ms(stamp),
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


class CameraOffsetError(ValueError):
    """``DDPAI_CAMERA_UTC_OFFSET_S`` is set to something that is not a number of seconds."""


def camera_offset_s(timestamp):
    """Camera-clock offset in seconds: ``offset_s = point_timestamp - camera_time``.

    Env ``DDPAI_CAMERA_UTC_OFFSET_S`` overrides (``CameraOffsetError`` if it is not a finite
    number); otherwise it is minus the host local zone's UTC offset at ``timestamp`` (naive UTC),
    e.g. UTC-3 -> 10800. Never returns ``-0.0``.
    """
    override = os.environ.get(CAMERA_OFFSET_ENV)
    if override not in (None, ''):
        try:
            value = float(override)
        except ValueError:
            value = math.nan
        if not math.isfinite(value):
            raise CameraOffsetError(
                'Valor inválido em %s: "%s". Informe o deslocamento do relógio da câmera em relação '
                'ao UTC, em segundos (por exemplo 10800 para uma câmera ajustada em UTC-3).'
                % (CAMERA_OFFSET_ENV, override))
        return value + 0.0
    local = timestamp.replace(tzinfo=timezone.utc).astimezone()
    return 0.0 - local.utcoffset().total_seconds()


def trip_id(points):
    """Trip id: camera-clock time of the first point, ``YYYYMMDDHHMMSS``."""
    first = points[0]['timestamp']
    camera_time = first - timedelta(seconds=camera_offset_s(first))
    return camera_time.strftime('%Y%m%d%H%M%S')


def _video_windows(video_dir):
    """Sorted ``(start, end, path)`` camera-clock windows of the videos in ``video_dir``.

    Names are ``YYYYMMDDHHMMSS_DDDD.mp4`` or ``..._DDDD_A.mp4``; others are ignored.
    """
    windows = []
    for path in glob.glob(os.path.join(video_dir, '*.mp4')):
        match = _VIDEO_NAME.match(os.path.basename(path))
        if not match:
            continue
        try:
            start = datetime.strptime(match.group(1), '%Y%m%d%H%M%S')
        except ValueError:
            continue
        windows.append((start, start + timedelta(seconds=int(match.group(2))), path))
    return sorted(windows)


def select_videos(video_dir, start_cam, end_cam):
    """Videos in ``video_dir`` whose window ``[start, start+DDDD s)`` overlaps ``[start_cam, end_cam]``.

    Names are ``YYYYMMDDHHMMSS_DDDD.mp4`` or ``..._DDDD_A.mp4``; others are ignored. Sorted by path.
    """
    return sorted(path for start, end, path in _video_windows(video_dir) if start <= end_cam and end > start_cam)


def _camera_window(points):
    """Camera-clock ``(start, end)`` of points with the default offset."""
    offset = timedelta(seconds=camera_offset_s(points[0]['timestamp']))
    return points[0]['timestamp'] - offset, points[-1]['timestamp'] - offset


def _blocks(items):
    """Group ``(start, end, payload)`` items sorted by start while the gap is <= STOP_GAP_S."""
    blocks = []
    for item in sorted(items, key=lambda entry: entry[0]):
        if blocks and (item[0] - blocks[-1][1]).total_seconds() <= STOP_GAP_S:
            blocks[-1] = (blocks[-1][0], max(blocks[-1][1], item[1]), blocks[-1][2] + [item[2]])
        else:
            blocks.append((item[0], item[1], [item[2]]))
    return blocks


def _nearest_point(stamps, points, first, last):
    """Point nearest in time to ``[first, last]`` (UTC) and its distance in seconds."""
    best = None
    for index in (bisect_left(stamps, first) - 1, bisect_left(stamps, first), bisect_left(stamps, last)):
        if 0 <= index < len(points):
            moment = stamps[index]
            gap = 0.0 if first <= moment <= last else min(abs((moment - first).total_seconds()),
                                                          abs((moment - last).total_seconds()))
            if best is None or gap < best[1]:
                best = (points[index], gap)
    return best


def _stationary(anchor, moment):
    """An estimated point standing still at ``anchor``'s position at ``moment``."""
    return {'lat': anchor['lat'], 'lon': anchor['lon'], 'speed_kmh': 0.0, 'altitude': anchor['altitude'],
            'heading': 0.0, 'timestamp': moment, 'estimated': True}


def _cover_videos(points, windows):
    """``points`` plus estimated still points for every second of the video ``windows`` (camera clock)
    that has no point, at the position of the real point nearest in time; sorted by time.

    The camera starts recording before the GPS has a fix, and pieces of a stop leave gaps: without
    these points that footage could not be reached on the timeline.
    """
    offset = timedelta(seconds=camera_offset_s(points[0]['timestamp']))
    stamps = [p['timestamp'] for p in points]
    have = {_epoch_second(stamp) for stamp in stamps}
    extra = []
    for start, end in windows:
        for second in range(int((end - start).total_seconds()) + 1):
            moment = start + offset + timedelta(seconds=second)
            if _epoch_second(moment) not in have:
                have.add(_epoch_second(moment))
                extra.append(_stationary(_nearest_point(stamps, points, moment, moment)[0], moment))
    return sorted(points + extra, key=lambda p: p['timestamp'])


def plan_entries(trajectories, rear_dir, front_dir):
    """Every archive entry of these trajectories and the card's videos, sorted by start.

    ``trip``: ``group_trajectories`` as before, with the videos of its window. ``stop``: pieces
    left out of the trips (parked or short) that do not overlap a trip window, grouped while the
    gap is <= STOP_GAP_S, kept only if they have videos no trip uses. ``video``: the remaining
    videos, grouped the same way, whose window is within ORPHAN_ATTACH_S of a trajectory point;
    their points (1 per second, speed 0) stand at the position of the nearest point in time.
    Stops also get such still points for every second of their videos without a real point.
    Estimated points carry ``estimated: True``.
    Each video file belongs to one entry at most. Videos use the default camera offset.
    """
    trajectories = [t for t in trajectories if t.points]
    windows = {path: (start, end) for folder in (rear_dir, front_dir) for start, end, path in _video_windows(folder)}
    entries, used, trip_windows = [], set(), []
    groups = group_trajectories(trajectories)
    for group in groups:
        points = trip_points(group)
        start, end = _camera_window(points)
        rear, front = select_videos(rear_dir, start, end), select_videos(front_dir, start, end)
        used.update(rear + front)
        trip_windows.append((start, end))
        entries.append(Entry('trip', trip_id(points), points, rear, front))

    in_trips = {t.folder for group in groups for t in group}
    leftovers = []
    for trajectory in trajectories:
        start, end = _camera_window(trajectory.points)
        if trajectory.folder in in_trips or any(start <= t_end and t_start <= end for t_start, t_end in trip_windows):
            continue
        leftovers.append((start, end, trajectory))
    for _, _, block in _blocks(leftovers):
        points = trip_points(block)
        start, end = _camera_window(points)
        rear = [path for path in select_videos(rear_dir, start, end) if path not in used]
        front = [path for path in select_videos(front_dir, start, end) if path not in used]
        if rear or front:
            used.update(rear + front)
            covered = _cover_videos(points, [windows[path] for path in rear + front])
            entries.append(Entry('stop', trip_id(points), covered, rear, front))

    known = sorted((p for t in trajectories for p in t.points), key=lambda p: p['timestamp'])
    stamps = [p['timestamp'] for p in known]
    orphans = [(start, end, (camera, path)) for camera, folder in (('rear', rear_dir), ('front', front_dir))
               for start, end, path in _video_windows(folder) if path not in used]
    for start, end, videos in _blocks(orphans):
        # camera_offset_s takes UTC: estimate it from the camera time first, then ask again.
        offset = timedelta(seconds=camera_offset_s(start + timedelta(seconds=camera_offset_s(start))))
        first, last = start + offset, end + offset
        nearest = _nearest_point(stamps, known, first, last)
        if nearest is None or nearest[1] > ORPHAN_ATTACH_S:
            continue
        points = [_stationary(nearest[0], first + timedelta(seconds=i))
                  for i in range(int((last - first).total_seconds()) + 1)]
        entries.append(Entry('video', start.strftime('%Y%m%d%H%M%S'), points,
                             sorted(path for camera, path in videos if camera == 'rear'),
                             sorted(path for camera, path in videos if camera == 'front')))
    return sorted(entries, key=lambda entry: entry.points[0]['timestamp'])


def _epoch_second(timestamp):
    """Whole-second key of a naive UTC timestamp (rounded to the nearest second)."""
    return int(round((timestamp - _EPOCH).total_seconds()))


def _best_shift(points, nmea_points):
    """Shift ``s`` (seconds, -180..180) such that NMEA at ``t`` sits where the trajectory was at ``t + s``.

    Returns ``None`` if there are no moving NMEA points or no shift matches within
    ``CLOCK_MAX_MEDIAN_M`` metres (median distance over the sampled points).
    """
    by_second = {}
    for point in points:
        by_second.setdefault(_epoch_second(point['timestamp']), point)
    # NMEA archives can reach far past the trip: sample only points a shift could match.
    first = min(by_second) - CLOCK_MAX_SHIFT_S if by_second else 0
    last = max(by_second) + CLOCK_MAX_SHIFT_S if by_second else -1
    moving = [p for p in nmea_points if (p.get('speed_kmh') or 0) > CLOCK_MIN_SPEED_KMH
              and first <= _epoch_second(p['timestamp']) <= last]
    if len(moving) > CLOCK_MAX_SAMPLES:
        step = len(moving) / CLOCK_MAX_SAMPLES
        moving = [moving[int(i * step)] for i in range(CLOCK_MAX_SAMPLES)]
    samples = [(_epoch_second(p['timestamp']), p['lat'], p['lon']) for p in moving]
    best = None
    for shift in range(-CLOCK_MAX_SHIFT_S, CLOCK_MAX_SHIFT_S + 1):
        distances = []
        for second, lat, lon in samples:
            other = by_second.get(second + shift)
            if other is not None:
                distances.append(haversine_distance(lat, lon, other['lat'], other['lon']) * 1000.0)
        if len(distances) < CLOCK_MIN_MATCHES:
            continue
        error = median(distances)
        if best is None or error < best[0]:
            best = (error, shift)
    if best is None or best[0] >= CLOCK_MAX_MEDIAN_M:
        return None
    return best[1]


def check_clock(points, nmea_points, default_offset_s):
    """Measure the trajectory clock offset against the NMEA track and compare with the default.

    Trajectory ``ts`` follows the camera clock, NMEA carries true GPS time, and the camera
    shows the same place in NMEA a few tens of seconds after the trajectory. So the
    trajectory-minus-camera offset is ``(NMEA - camera) + shift``, where ``shift`` is the
    time shift that best aligns the two paths. Returns a calibration dict (keys of
    ``estimate_clock_calibration`` for ``build_video_sync``) plus ``clock_check``
    (``'nmea'``/``'none'``) and ``clock_check_delta_s`` (measured - default, or ``None``).
    Without a usable NMEA track the default offset is kept with ``medium`` confidence.
    """
    nmea_calibration = estimate_clock_calibration(nmea_points) if nmea_points else None
    shift = None
    if nmea_calibration and nmea_calibration['offset_s'] is not None:
        shift = _best_shift(points, nmea_points)
    if shift is None:
        return {'offset_s': default_offset_s, 'offset_spread_s': None,
                'offset_typical_spread_s': None, 'offset_outlier_segments': 0,
                'offset_samples': 0, 'confidence': 'medium',
                'clock_check': 'none', 'clock_check_delta_s': None}
    measured = nmea_calibration['offset_s'] + shift
    delta = measured - default_offset_s
    if abs(delta) <= CLOCK_HIGH_MAX_DELTA_S:
        confidence = 'high'
    elif abs(delta) <= CLOCK_MEDIUM_MAX_DELTA_S:
        confidence = 'medium'
    else:
        confidence = 'low'
        print("AVISO: o relógio da trajetória difere %.1f s do padrão (medido %.1f s, padrão %.1f s). "
              "Se a câmera usa outro fuso que o computador, defina %s (em segundos)."
              % (delta, measured, default_offset_s, CAMERA_OFFSET_ENV))
    return {'offset_s': measured,
            'offset_spread_s': nmea_calibration['offset_spread_s'],
            'offset_typical_spread_s': nmea_calibration['offset_typical_spread_s'],
            'offset_outlier_segments': nmea_calibration['offset_outlier_segments'],
            'offset_samples': nmea_calibration['offset_samples'],
            'confidence': confidence,
            'clock_check': 'nmea', 'clock_check_delta_s': delta}
