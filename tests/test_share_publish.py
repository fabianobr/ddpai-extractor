import unittest
import unittest.mock

from src.sharing import publish
from src.sharing.config import ROOT
from src.sharing.publish import PublishError
from src.sharing.stage import plan_publish

SID = 'A' * 22
OLD = 'B' * 22
NEW = 'C' * 22
CONFIG = {'bucket': 'trips-bucket', 'rclone_remote': 'r2share'}


class FakeRunner:
    def __init__(self, codes=None, error=None):
        self.codes = list(codes or [])
        self.error = error
        self.calls = []

    def __call__(self, cmd, cwd):
        self.calls.append((list(cmd), cwd))
        if self.error:
            raise self.error
        return self.codes.pop(0) if self.codes else 0


def desired_for(*keys):
    return {k: {'path': '/stage/' + k, 'digest': 'd-' + k, 'size': 1} for k in keys}


class OrderTest(unittest.TestCase):
    def test_order_deletes_first_index_last(self):
        plan = {
            'upload': ['p/index.json', 'p/{}.json'.format(SID), 'p/v/{}_front.mp4'.format(SID)],
            'delete': ['a/v/{}_rear.mp4'.format(OLD), 'a/{}.json'.format(OLD)],
            'unchanged': [],
        }
        self.assertEqual(publish.order_operations(plan), [
            ('delete', 'a/{}.json'.format(OLD)),
            ('delete', 'a/v/{}_rear.mp4'.format(OLD)),
            ('upload', 'p/v/{}_front.mp4'.format(SID)),
            ('upload', 'p/{}.json'.format(SID)),
            ('upload', 'p/index.json'),
        ])

    def test_order_rejects_key_outside_allowlist(self):
        for bad in ('a/../x', 'data/trips.json', '/p/index.json', 'p/index.json/'):
            plan = {'upload': ['p/{}.json'.format(SID)], 'delete': [bad], 'unchanged': []}
            with self.assertRaises(PublishError):
                publish.order_operations(plan)
        plan = {'upload': ['p/../x', 'p/{}.json'.format(SID)], 'delete': [], 'unchanged': []}
        with self.assertRaises(PublishError):
            publish.order_operations(plan)

    def test_allowed_key(self):
        self.assertTrue(publish.allowed_key('p/index.json'))
        self.assertTrue(publish.allowed_key('a/v/{}_rear.mp4'.format(SID)))
        self.assertFalse(publish.allowed_key('a/index.json'))
        self.assertFalse(publish.allowed_key('a/{}.json\n'.format(SID)))

    def test_remote_path_and_rclone_command(self):
        self.assertEqual(publish.remote_path(CONFIG, 'a/x.json'), 'r2share:trips-bucket/a/x.json')
        with unittest.mock.patch.dict(publish.os.environ, {'RCLONE': '/opt/rclone'}):
            self.assertEqual(publish.rclone_command(), '/opt/rclone')
        env = {k: v for k, v in publish.os.environ.items() if k != 'RCLONE'}
        with unittest.mock.patch.dict(publish.os.environ, env, clear=True):
            self.assertEqual(publish.rclone_command(), 'rclone')


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.saves = 0

    def save(self):
        self.saves += 1

    def test_upload_command(self):
        key = 'p/{}.json'.format(SID)
        desired = desired_for(key)
        manifest = {'published': {}}
        runner = FakeRunner()
        result = publish.publish([('upload', key)], desired, manifest, self.save, CONFIG, runner)
        self.assertEqual(result, {'uploaded': 1, 'deleted': 0})
        self.assertEqual(runner.calls, [(
            [publish.rclone_command(), 'copyto', '--s3-no-check-bucket', '--s3-no-head',
             desired[key]['path'], 'r2share:trips-bucket/' + key], ROOT)])
        self.assertEqual(manifest['published'][key], desired[key]['digest'])
        self.assertEqual(self.saves, 2)

    def test_upload_with_expiry_adds_the_metadata_header(self):
        key = 'a/{}.json'.format(SID)
        desired = desired_for(key)
        desired[key]['expires_at'] = '2026-12-09T15:00:00Z'
        runner = FakeRunner()
        publish.publish([('upload', key)], desired, {'published': {}}, self.save, CONFIG, runner)
        self.assertEqual(runner.calls[0][0], [
            publish.rclone_command(), 'copyto', '--s3-no-check-bucket', '--s3-no-head',
            '--header-upload', 'X-Amz-Meta-Expires-At: 2026-12-09T15:00:00Z',
            desired[key]['path'], 'r2share:trips-bucket/' + key])

    def test_malformed_expiry_is_refused_before_running_anything(self):
        key = 'a/{}.json'.format(SID)
        other = 'p/index.json'
        for bad in ('amanhã', '2026-12-09T15:00:00Z\nX-Evil: 1', '2026-12-09', '',
                    '2026-13-45T99:99:99Z', '\u0662\u0660\u0662\u0666-12-09T15:00:00Z'):
            desired = desired_for(other, key)
            desired[key]['expires_at'] = bad
            runner = FakeRunner()
            manifest = {'published': {}}
            with self.assertRaises(PublishError):
                publish.publish([('upload', other), ('upload', key)], desired, manifest, self.save,
                                CONFIG, runner)
            self.assertEqual(runner.calls, [], bad)
            self.assertEqual(manifest['published'], {}, bad)

    def test_upload_without_expiry_has_no_header(self):
        key = 'a/v/{}_front.mp4'.format(SID)
        runner = FakeRunner()
        publish.publish([('upload', key)], desired_for(key), {'published': {}}, self.save, CONFIG, runner)
        self.assertNotIn('--header-upload', runner.calls[0][0])

    def test_delete_command(self):
        key = 'a/{}.json'.format(OLD)
        manifest = {'published': {key: 'old', 'p/index.json': 'x'}}
        runner = FakeRunner()
        result = publish.publish([('delete', key)], {}, manifest, self.save, CONFIG, runner)
        self.assertEqual(result, {'uploaded': 0, 'deleted': 1})
        self.assertEqual(runner.calls[0][0],
                         [publish.rclone_command(), 'delete', 'r2share:trips-bucket/' + key])
        self.assertEqual(manifest['published'], {'p/index.json': 'x'})
        self.assertEqual(self.saves, 1)

    def test_delete_missing_object_counts_as_done(self):
        key = 'a/{}.json'.format(OLD)
        manifest = {'published': {key: 'old'}}
        publish.publish([('delete', key)], {}, manifest, self.save, CONFIG, FakeRunner(codes=[4]))
        self.assertNotIn(key, manifest['published'])

    def test_upload_exit_4_is_failure(self):
        key = 'p/{}.json'.format(SID)
        manifest = {'published': {}}
        with self.assertRaises(PublishError):
            publish.publish([('upload', key)], desired_for(key), manifest, self.save, CONFIG,
                            FakeRunner(codes=[4]))
        self.assertEqual(manifest['published'], {key: ''})
        self.assertEqual(self.saves, 1)

    def test_failure_stops_and_keeps_progress(self):
        keys = ['p/v/{}_front.mp4'.format(SID), 'p/{}.json'.format(SID), 'p/index.json']
        desired = desired_for(*keys)
        manifest = {'published': {}}
        runner = FakeRunner(codes=[0, 0, 1])
        with self.assertRaises(PublishError) as ctx:
            publish.publish([('upload', k) for k in keys], desired, manifest, self.save, CONFIG, runner)
        self.assertIn('p/index.json', str(ctx.exception))
        self.assertEqual(manifest['published'],
                         {keys[0]: 'd-' + keys[0], keys[1]: 'd-' + keys[1], keys[2]: ''})
        self.assertEqual(self.saves, 5)
        self.assertEqual(len(runner.calls), 3)

    def test_upload_records_intent_before_running_rclone(self):
        key = 'a/{}.json'.format(SID)
        manifest = {'published': {}}
        seen = []
        saved = []

        def save():
            saved.append(dict(manifest['published']))

        def runner(cmd, cwd):
            seen.append(list(saved[-1].items()))
            return 0

        publish.publish([('upload', key)], desired_for(key), manifest, save, CONFIG, runner)
        self.assertEqual(seen, [[(key, '')]])
        self.assertEqual(saved, [{key: ''}, {key: 'd-' + key}])

    def test_reupload_of_published_key_keeps_old_digest_until_success(self):
        key = 'p/{}.json'.format(SID)
        manifest = {'published': {key: 'old'}}
        saved = []
        publish.publish([('upload', key)], desired_for(key), manifest,
                        lambda: saved.append(dict(manifest['published'])), CONFIG, FakeRunner())
        self.assertEqual(saved, [{key: 'd-' + key}])

    def test_failed_new_upload_is_deleted_after_removal(self):
        key = 'a/{}.json'.format(OLD)
        manifest = {'published': {}}
        with self.assertRaises(PublishError):
            publish.publish([('upload', key)], desired_for(key), manifest, self.save, CONFIG,
                            FakeRunner(codes=[1]))
        plan = plan_publish({}, manifest['published'])
        self.assertEqual(plan['delete'], [key])
        plan = plan_publish(desired_for(key), manifest['published'])
        self.assertEqual(plan['upload'], [key])

    def test_rclone_not_found(self):
        key = 'p/{}.json'.format(SID)
        with self.assertRaises(PublishError) as ctx:
            publish.publish([('upload', key)], desired_for(key), {'published': {}}, self.save, CONFIG,
                            FakeRunner(error=OSError(2, 'No such file')))
        self.assertIn('rclone', str(ctx.exception))

    def test_publish_rejects_disallowed_key(self):
        runner = FakeRunner()
        with self.assertRaises(PublishError):
            publish.publish([('delete', 'data/trips.json')], {}, {'published': {}}, self.save, CONFIG, runner)
        self.assertEqual(runner.calls, [])


if __name__ == '__main__':
    unittest.main()
