import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta

from src.extraction.trajectory import check_clock

START = datetime(2026, 1, 1, 13, 0, 0)  # synthetic trajectory timestamp (naive UTC)
SPEED_MS = 15.0
METERS_PER_DEG = 111320.0
DEFAULT_OFFSET = 10800.0
NMEA_LAG_S = 49  # the same place shows up this many seconds later in NMEA


def _trajectory(seconds=600):
    return [{'lat': 0.0, 'lon': SPEED_MS * i / METERS_PER_DEG, 'speed_kmh': SPEED_MS * 3.6,
             'altitude': 0.0, 'heading': 90.0, 'timestamp': START + timedelta(seconds=i)}
            for i in range(seconds)]


def _nmea(offset_s, speed_kmh=SPEED_MS * 3.6, seconds=600):
    """NMEA points on the same path, +NMEA_LAG_S late; camera_segment gives offset_s."""
    points = []
    for i in range(seconds):
        stamp = START + timedelta(seconds=i + NMEA_LAG_S)
        minute_start = START + timedelta(seconds=NMEA_LAG_S + (i // 60) * 60)
        segment = (minute_start - timedelta(seconds=offset_s)).strftime('%Y%m%d%H%M%S')
        points.append({'lat': 0.0, 'lon': SPEED_MS * i / METERS_PER_DEG, 'speed_kmh': speed_kmh,
                       'altitude': 0.0, 'heading': 90.0, 'timestamp': stamp,
                       'camera_segment': segment})
    return points


class CheckClockTests(unittest.TestCase):
    def test_agreeing_clock_is_high(self):
        result = check_clock(_trajectory(), _nmea(10849), DEFAULT_OFFSET)
        self.assertEqual(result['confidence'], 'high')
        self.assertEqual(result['offset_s'], 10800)
        self.assertEqual(result['clock_check'], 'nmea')
        self.assertEqual(result['clock_check_delta_s'], 0)
        self.assertEqual(result['offset_samples'], 10)
        for key in ('offset_spread_s', 'offset_typical_spread_s', 'offset_outlier_segments'):
            self.assertIn(key, result)

    def test_far_nmea_points_do_not_crowd_out_the_trip(self):
        # NMEA archives may reach far beyond the trip; only points near it may be sampled.
        far = []
        for point in _nmea(10849, seconds=6000):
            segment = datetime.strptime(point['camera_segment'], '%Y%m%d%H%M%S') + timedelta(hours=2)
            far.append(dict(point, timestamp=point['timestamp'] + timedelta(hours=2), lat=1.0,
                            camera_segment=segment.strftime('%Y%m%d%H%M%S')))
        result = check_clock(_trajectory(), far + _nmea(10849, seconds=40), DEFAULT_OFFSET)
        self.assertEqual(result['clock_check'], 'nmea')
        self.assertEqual(result['offset_s'], 10800)

    def test_disagreeing_clock_is_low(self):
        out = io.StringIO()
        with redirect_stdout(out):
            result = check_clock(_trajectory(), _nmea(10869), DEFAULT_OFFSET)
        self.assertEqual(result['confidence'], 'low')
        self.assertEqual(result['clock_check_delta_s'], 20)
        self.assertEqual(result['offset_s'], 10820)
        self.assertTrue(out.getvalue().strip())  # a warning was printed

    def test_medium_band(self):
        result = check_clock(_trajectory(), _nmea(10849), DEFAULT_OFFSET - 7)
        self.assertEqual(result['confidence'], 'medium')
        self.assertEqual(result['clock_check_delta_s'], 7)
        self.assertEqual(result['offset_s'], 10800)

    def test_no_nmea_is_medium_default(self):
        result = check_clock(_trajectory(), [], DEFAULT_OFFSET)
        self.assertEqual(result['offset_s'], DEFAULT_OFFSET)
        self.assertEqual(result['confidence'], 'medium')
        self.assertEqual(result['clock_check'], 'none')
        self.assertIsNone(result['clock_check_delta_s'])
        self.assertEqual(result['offset_samples'], 0)
        self.assertEqual(result['offset_outlier_segments'], 0)
        self.assertIsNone(result['offset_spread_s'])
        self.assertIsNone(result['offset_typical_spread_s'])

    def test_stationary_nmea_falls_back(self):
        result = check_clock(_trajectory(), _nmea(10849, speed_kmh=0.0), DEFAULT_OFFSET)
        self.assertEqual(result['offset_s'], DEFAULT_OFFSET)
        self.assertEqual(result['confidence'], 'medium')
        self.assertEqual(result['clock_check'], 'none')

    def test_unrelated_path_falls_back(self):
        far = [dict(p, lat=1.0) for p in _nmea(10849)]  # ~111 km away: no shift matches
        result = check_clock(_trajectory(), far, DEFAULT_OFFSET)
        self.assertEqual(result['clock_check'], 'none')
        self.assertEqual(result['offset_s'], DEFAULT_OFFSET)


if __name__ == '__main__':
    unittest.main()
