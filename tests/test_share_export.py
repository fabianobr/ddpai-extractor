import copy
import json
import unittest

from src.sharing.export import (
    TRIP_FIELDS,
    build_private_index,
    data_key,
    entry_document,
    index_item,
    sanitize_trip,
    video_key,
)

SID = 'AbCdEfGhIjKlMnOpQrStUv'


def full_trip():
    return {
        'id': '20261201080000',
        'label': 'Subida da serra',
        'date': '2026-12-01',
        'duration_min': 42.5,
        'distance_km': 18.3,
        'max_speed': 96.0,
        'avg_speed': 41.2,
        'points': [
            {'lat': -10.001, 'lon': -20.001, 'alt': 100.0, 'speed': 0.0},
            {'lat': -10.002, 'lon': -20.002, 'alt': 105.0, 'speed': 55.0},
            {'lat': -10.003, 'lon': -20.003, 'alt': 110.0, 'speed': 60.0},
        ],
        'video_front': 'merged_videos/20261201080000_front.mp4',
        'video_rear': 'merged_videos/20261201080000_rear.mp4',
        'video_status': 'ok',
        'video_notes': ['arquivo 3 corrompido'],
        'idle_segments': [{'start_index': 0, 'end_index': 0, 'duration_s': 310, 'distance_km': 0.0}],
        'video_duration_s': 2520.0,
        'start_timestamp': '2026-12-01T08:00:00',
        'gps_points_count': 1200,
        'video_duration_status': 'ok',
        'video_sync': {
            'status': 'ok',
            'confidence': 'high',
            'front': [{'point': 0, 'second': 0.0}, {'point': 1, 'second': 60.0}],
            'rear': [{'point': 0, 'second': 1.5}, {'point': 2, 'second': 90.0}],
        },
        'sparse_timestamps': False,
        'kind': 'trip',
        'position_source': 'gps',
        'estimated_points': 0,
    }


def entry(visibility='open', cameras=('front', 'rear'), title=None, share_id=SID, trip_id='20261201080000'):
    return {
        'trip_id': trip_id,
        'share_id': share_id,
        'visibility': visibility,
        'cameras': list(cameras),
        'title': title,
    }


def trip_at(start_timestamp):
    trip = full_trip()
    trip['start_timestamp'] = start_timestamp
    trip.pop('kind')  # missing kind must default to 'trip' in the index
    return trip


class TestShareExport(unittest.TestCase):
    def test_trip_fields_tuple_is_exact(self):
        self.assertEqual(TRIP_FIELDS, (
            'label', 'date', 'duration_min', 'distance_km', 'max_speed', 'avg_speed', 'points',
            'idle_segments', 'video_duration_s', 'start_timestamp', 'video_sync', 'video_status',
            'kind', 'position_source', 'estimated_points',
        ))

    def test_keys_for_share_files(self):
        self.assertEqual(data_key(entry(visibility='open')), f'a/{SID}.json')
        self.assertEqual(data_key(entry(visibility='private')), f'p/{SID}.json')
        self.assertEqual(video_key(entry(visibility='private'), 'rear'), f'p/v/{SID}_rear.mp4')

    def test_sanitize_keeps_only_allowed_fields_and_replaces_id(self):
        out = sanitize_trip(full_trip(), entry(visibility='private', cameras=['front', 'rear']))
        self.assertEqual(out['id'], SID)
        self.assertEqual(set(out) - set(TRIP_FIELDS), {'id', 'video_front', 'video_rear'})
        for leaked in ('video_notes', 'gps_points_count', 'sparse_timestamps', 'video_duration_status'):
            self.assertNotIn(leaked, out)
        blob = json.dumps(out)
        self.assertNotIn('20261201080000', blob)  # original id
        self.assertNotIn('merged_videos', blob)  # original paths

    def test_video_paths_point_to_share_keys(self):
        out = sanitize_trip(full_trip(), entry(visibility='open', cameras=['front', 'rear']))
        self.assertEqual(out['video_front'], f'a/v/{SID}_front.mp4')
        self.assertEqual(out['video_rear'], f'a/v/{SID}_rear.mp4')

    def test_omitted_camera_is_null_everywhere(self):
        out = sanitize_trip(full_trip(), entry(cameras=['front']))
        self.assertIsNone(out['video_rear'])
        self.assertIsNone(out['video_sync']['rear'])
        self.assertEqual(out['video_sync']['front'], full_trip()['video_sync']['front'])
        self.assertEqual(out['video_status'], 'no_rear')
        self.assertEqual(sanitize_trip(full_trip(), entry(cameras=['rear']))['video_status'], 'no_front')
        self.assertEqual(sanitize_trip(full_trip(), entry(cameras=[]))['video_status'], 'no_videos')
        self.assertEqual(sanitize_trip(full_trip(), entry(cameras=['front', 'rear']))['video_status'], 'ok')

    def test_absent_video_sync_stays_absent(self):
        trip = full_trip()
        del trip['video_sync']
        out = sanitize_trip(trip, entry(cameras=['front']))
        self.assertNotIn('video_sync', out)

    def test_title_overrides_label(self):
        self.assertEqual(sanitize_trip(full_trip(), entry(title='Serra'))['label'], 'Serra')
        self.assertEqual(sanitize_trip(full_trip(), entry(title=None))['label'], 'Subida da serra')

    def test_input_trip_not_mutated(self):
        trip = full_trip()
        before = copy.deepcopy(trip)
        out = sanitize_trip(trip, entry(cameras=['front']))
        out['video_sync']['front'].append({'point': 9})
        self.assertEqual(trip, before)

    def test_entry_document_has_trips_list_shape(self):
        doc = entry_document(full_trip(), entry(cameras=['front', 'rear']))
        self.assertEqual(doc['version'], 1)
        self.assertEqual(doc['trips'], [sanitize_trip(full_trip(), entry(cameras=['front', 'rear']))])
        json.dumps(doc)  # plain JSON-serializable

    def test_entry_document_carries_expires_at_only_when_the_entry_has_one(self):
        stamp = '2026-12-09T15:00:00Z'
        doc = entry_document(full_trip(), dict(entry(visibility='open'), expires_at=stamp))
        self.assertEqual(doc['expires_at'], stamp)
        self.assertEqual(doc['trips'], [sanitize_trip(full_trip(), entry(visibility='open'))])
        self.assertNotIn('expires_at', entry_document(full_trip(), entry(visibility='open')))
        self.assertNotIn('expires_at', doc['trips'][0])

    def test_index_item_never_carries_expires_at(self):
        item = index_item(full_trip(), dict(entry(visibility='open'), expires_at='2026-12-09T15:00:00Z'))
        self.assertNotIn('expires_at', item)

    def test_index_item_keys_and_values(self):
        item = index_item(full_trip(), entry(visibility='private', cameras=['rear'], title='Serra'))
        self.assertEqual(set(item), {
            'id', 'visibility', 'data', 'label', 'date', 'start_timestamp',
            'duration_min', 'distance_km', 'kind', 'cameras', 'title',
        })
        self.assertEqual(item['id'], SID)
        self.assertEqual(item['data'], f'p/{SID}.json')
        self.assertEqual(item['label'], 'Serra')
        self.assertEqual(item['title'], 'Serra')
        self.assertEqual(item['kind'], 'trip')
        self.assertEqual(item['cameras'], ['rear'])
        json.dumps(item)

    def test_private_index_lists_both_visibilities_newest_first(self):
        entry_open = entry(visibility='open', share_id='OpenShareIdAAAAAAAAAA', trip_id='1')
        entry_private = entry(visibility='private', share_id='PrivShareIdBBBBBBBBBB', trip_id='2')
        idx = build_private_index([
            (trip_at('2026-12-01T08:00:00'), entry_open),
            (trip_at('2026-12-02T08:00:00'), entry_private),
        ])
        self.assertEqual(idx['version'], 1)
        self.assertEqual([t['visibility'] for t in idx['trips']], ['private', 'open'])
        self.assertEqual(idx['trips'][1]['data'], f'a/{entry_open["share_id"]}.json')
        self.assertEqual(idx['trips'][0]['kind'], 'trip')  # missing kind defaults to 'trip'

    def test_private_index_missing_timestamp_sorts_last(self):
        no_ts = trip_at(None)
        idx = build_private_index([
            (no_ts, entry(share_id='NoTimeShareIdCCCCCCCC', trip_id='3')),
            (trip_at('2026-12-01T08:00:00'), entry(share_id='WithTimeShareIdDDDDDDD', trip_id='4')),
        ])
        self.assertEqual([t['id'] for t in idx['trips']], ['WithTimeShareIdDDDDDDD', 'NoTimeShareIdCCCCCCCC'])

    def test_title_is_exported_when_set(self):
        doc = sanitize_trip(full_trip(), entry(title='Serra do Rio do Rastro'))
        self.assertEqual(doc['title'], 'Serra do Rio do Rastro')
        self.assertEqual(index_item(full_trip(), entry(title='Serra do Rio do Rastro'))['title'], 'Serra do Rio do Rastro')

    def test_title_absent_when_not_set(self):
        self.assertNotIn('title', sanitize_trip(full_trip(), entry(title=None)))
        self.assertNotIn('title', index_item(full_trip(), entry(title=None)))
        self.assertNotIn('title', sanitize_trip(full_trip(), entry(title='')))
        self.assertNotIn('title', index_item(full_trip(), entry(title='')))


if __name__ == '__main__':
    unittest.main()
