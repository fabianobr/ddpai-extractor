import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')

# Viagem sintética no formato da fonte "trajeto": câmeras já sobrescritas, sem vídeo algum.
NO_VIDEO_TRIP = r'''
const assert = require('assert');
const M = require('./web/trip-model.js');
const S = require('./web/video-sync.js');
const n = 40;
const points = Array.from({length: n}, (_, i) => [0.0001 * i, 0.0002 * i, i === 20 ? 90 : 30, 10 + i % 5, 0, i * 10]);
const nulls = points.map(() => null);
const trip = {
  id: '20260101120000', label: 'Teste', date: '2026-01-01', duration_min: 6.5, distance_km: 5, max_speed: 90, avg_speed: 40,
  points, video_rear: null, video_front: null, video_status: 'no_videos', video_notes: 'No video files found for either camera',
  idle_segments: [], video_duration_s: null, video_duration_status: 'no_video', start_timestamp: '2026-01-01T15:00:00',
  gps_points_count: n,
  video_sync: {rear: nulls, front: nulls.slice(), status: 'unavailable', clock_offset_s: 10800, confidence: 'medium',
               clock_source: 'trajectory', clock_check: 'none'}
};
'''


def run_node(body):
    return subprocess.run(['node', '-e', NO_VIDEO_TRIP + body], cwd=ROOT, capture_output=True, text=True)


@unittest.skipUnless(shutil.which('node'), 'Node.js necessário para validar o JavaScript')
class TestTripWithoutVideoModel(unittest.TestCase):
    def check(self, body):
        result = run_node(body)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_time_and_geometry_work_from_gps_alone(self):
        self.check(r'''
assert.strictEqual(M.elapsedAt(trip, 20), 200);
assert.strictEqual(M.wallClockAt(trip, 0), Date.UTC(2026, 0, 1, 15, 0, 0));
assert.strictEqual(M.indexAtElapsed(trip, 95), 9);
const km = M.cumulativeKm(trip.points);
assert.strictEqual(km.length, n);
assert.ok(km[n - 1] > 0);
assert.ok(M.routeThumbPath(trip.points, 72, 48, 60).length > 0);
assert.ok(M.tripTitle(trip).length > 0);
''')

    def test_chapters_have_no_camera_gaps_and_do_not_crash(self):
        self.check(r'''
assert.strictEqual(M.hasFineSync(trip), false);
assert.deepStrictEqual(M.cameraGaps(trip, 'front'), []);
assert.deepStrictEqual(M.cameraGaps(trip, 'rear'), []);
const chapters = M.deriveChapters(trip);
assert.strictEqual(chapters[0].type, 'start');
assert.strictEqual(chapters[chapters.length - 1].type, 'end');
assert.ok(chapters.some(c => c.type === 'max' && c.index === 20));
assert.ok(!chapters.some(c => c.type === 'gap'));
''')

    def test_transport_nudges_by_real_clock_time(self):
        self.check(r'''
assert.strictEqual(M.nudgeIndex(trip, 0, 10), 1);
assert.strictEqual(M.nudgeIndex(trip, 10, 60), 16);
assert.strictEqual(M.nudgeIndex(trip, 0, -10), 0);
assert.strictEqual(M.nudgeIndex(trip, 39, 10), 39);
''')

    def test_video_mapping_returns_null_for_every_point(self):
        self.check(r'''
assert.strictEqual(S.timeForPoint(trip, 'front', 3), null);
assert.strictEqual(S.pointAtVideoTime(trip, 'rear', 30), null);
assert.strictEqual(S.timeForPoint({...trip, video_sync: null}, 'rear', 3), null);
''')

    def test_trip_has_video_helper(self):
        self.check(r'''
assert.strictEqual(M.tripHasVideo(trip), false);
assert.strictEqual(M.tripHasVideo({...trip, video_front: 'merged_videos/x_front.mp4'}), true);
assert.strictEqual(M.tripHasVideo({...trip, video_rear: 'merged_videos/x_rear.mp4'}), true);
assert.strictEqual(M.tripHasVideo({video_status: 'no_videos'}), false);
''')


class TestNoVideoPage(unittest.TestCase):
    def function_body(self, name):
        m = re.search(r'function %s\(' % re.escape(name), HTML)
        self.assertIsNotNone(m, name)
        nxt = re.search(r'\n\s*(?:async\s+)?function [A-Za-z_$][\w$]*\(', HTML[m.end():])
        return HTML[m.start():m.end() + nxt.start() if nxt else len(HTML)]

    def test_empty_stage_state_exists_and_is_toggled(self):
        self.assertIn('id="stage-empty"', HTML)
        self.assertIn('Viagem sem vídeo', HTML)
        body = self.function_body('loadTripVideos')
        self.assertIn("$('stage-empty').hidden = anyVideo", body)
        self.assertIn("$('stage').hidden = !anyVideo", body)

    def test_transport_and_shortcuts_are_guarded_without_video(self):
        self.assertIn('!anyVideo', self.function_body('updatePlayButton'))
        self.assertIn('lazySrc', self.function_body('togglePlay'))
        self.assertIn('hasVideo(other)', self.function_body('swapCamera'))

    def test_quality_pill_says_no_video_instead_of_sync_estimate(self):
        body = self.function_body('qualityFor')
        self.assertIn('TripModel.tripHasVideo(trip)', body)
        self.assertLess(body.index('TripModel.tripHasVideo(trip)'), body.index('Sem sincronização fina'))
        self.assertIn("label: 'Sem vídeo'", body)

    def test_technical_details_show_clock_source(self):
        body = self.function_body('renderTechDetails')
        self.assertIn('clock_source', body)
        self.assertIn('clock_check', body)


if __name__ == '__main__':
    unittest.main()
