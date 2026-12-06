"""Writer for synthetic 205trajectory folders (same layout as the camera's real files)."""
import gzip
import json
import os
from datetime import datetime, timezone


def _ms(moment):
    return int(moment.replace(tzinfo=timezone.utc).timestamp() * 1000)


def _per_point(value, n):
    """A scalar applies to every point; a list gives one value per point."""
    return list(value) if isinstance(value, (list, tuple)) else [value] * n


def write_segment(folder, index, ts_ms, coordinates, speed, course, hdop, sat):
    """Write one ``seg_NNNNNN.geojson.gz`` (gzip of a GeoJSON FeatureCollection) and return its path."""
    collection = {
        'type': 'FeatureCollection',
        'properties': {
            'tripId': os.path.basename(folder), 'segIndex': index, 'uuid': 'test-device',
            'timeBase': 'UTC', 'startTs': ts_ms[0], 'endTs': ts_ms[-1], 'crs': 'WGS84',
            'pointCount': len(ts_ms),
        },
        'features': [{
            'type': 'Feature',
            'geometry': {'type': 'LineString', 'coordinates': coordinates},
            'properties': {
                'ts': ts_ms, 'speed': speed, 'course': course, 'hdop': hdop, 'sat': sat,
                'event': [0] * len(ts_ms),
            },
        }],
    }
    path = os.path.join(folder, 'seg_%06d.geojson.gz' % index)
    with gzip.open(path, 'wt', encoding='utf-8') as handle:
        json.dump(collection, handle)
    return path


def write_trajectory(root, name, start, n, step_deg=0.0002, speed=50.0, alt=10.0,
                     segment_size=600, hdop=1.0, sat=10):
    """Create ``root/name/seg_*.geojson.gz`` with ``n`` points, 1 point/s from ``start`` (naive UTC).

    Points start at lat 0 / lon 0 and move north by ``step_deg`` per second (0.0002 deg ~ 22 m).
    ``speed``, ``hdop`` and ``sat`` are a scalar or a list with one value per point.
    Returns the folder path.
    """
    folder = os.path.join(str(root), name)
    os.makedirs(folder, exist_ok=True)
    speeds, hdops, sats = _per_point(speed, n), _per_point(hdop, n), _per_point(sat, n)
    base_ms = _ms(start)
    for index, first in enumerate(range(0, n, segment_size)):
        rows = range(first, min(first + segment_size, n))
        write_segment(
            folder, index,
            [base_ms + i * 1000 for i in rows],
            [[0.0, round(i * step_deg, 6), alt] for i in rows],
            [speeds[i] for i in rows],
            [90.0] * len(rows),
            [hdops[i] for i in rows],
            [sats[i] for i in rows],
        )
    return folder
