import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from src.sharing import share

TRIP_ID = '20261201080000'
OLD_ID = '20261130090000'
STOP_ID = '20261202100000'
NO_VIDEO_ID = '20261203110000'


def make_trip(trip_id, cameras=('front', 'rear'), kind=None, date='2026-12-01'):
    trip = {
        'id': trip_id,
        'label': 'Viagem de teste',
        'date': date,
        'duration_min': 10.0,
        'distance_km': 5.5,
        'max_speed': 80.0,
        'avg_speed': 40.0,
        'points': [{'lat': -10.5, 'lon': -20.5, 'alt': 1.0, 'speed': 10.0}],
        'video_front': None,
        'video_rear': None,
        'video_status': 'ok',
        'video_notes': [],
        'idle_segments': [],
        'video_duration_s': 600.0,
        'start_timestamp': '2026-12-01T08:00:00',
    }
    if kind:
        trip['kind'] = kind
    for camera in cameras:
        trip['video_' + camera] = 'merged_videos/{}_{}.mp4'.format(trip_id, camera)
    return trip


def fake_transcoder(src, cache_dir):
    cache_dir.mkdir(parents=True, exist_ok=True)
    dst = cache_dir / (src.stem + '.mp4')
    shutil.copyfile(str(src), str(dst))
    return dst, 'k-' + src.stem


def missing_ffmpeg_transcoder(src, cache_dir):
    raise FileNotFoundError(2, 'No such file or directory', 'ffmpeg')


NOW = datetime(2026, 12, 8, 15, 0, 0, tzinfo=timezone.utc)


def fixed_now():
    return NOW


def local_text(stamp, fmt):
    parsed = datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    return parsed.astimezone().strftime(fmt)


VALID_CONFIG = {
    'hostname': 'share.example.net',
    'account_id': '0' * 32,
    'bucket': 'trips-bucket',
    'rclone_remote': 'r2share',
    'access_team_domain': 'team.cloudflareaccess.com',
    'access_aud': 'a' * 64,
}


class ShareCliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.root = base / 'repo'
        self.root.mkdir()
        self.pasta = base / 'share'
        self._cwd_dir = base / 'cwd'
        self._cwd_dir.mkdir()
        self.index = base / 'trips.json'
        trips = [
            make_trip(OLD_ID, date='2026-11-30'),
            make_trip(TRIP_ID),
            make_trip(STOP_ID, cameras=('front',), kind='stop', date='2026-12-02'),
            make_trip(NO_VIDEO_ID, cameras=(), kind='video', date='2026-12-03'),
        ]
        self.index.write_text(json.dumps({'trips': trips}), encoding='utf-8')
        for trip in trips:
            for camera in ('front', 'rear'):
                rel = trip.get('video_' + camera)
                if rel:
                    path = self.root / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'fake-video-' + camera.encode('ascii') * 10)
        patcher = mock.patch.object(share, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.manifest_path = self.pasta / 'manifest.json'
        web = self.root / 'web'
        web.mkdir()
        for name in ('index.html', 'trip-model.js', 'video-sync.js', 'share-mode.js', 'favicon.ico', 'favicon.png'):
            (web / name).write_text('x', encoding='utf-8')
        self.rendered = self.root / 'deploy' / 'share-worker' / 'wrangler.toml'
        patcher = mock.patch.object(share, 'RENDERED_PATH', self.rendered)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = []
        self.exit_code = 0

    def invoke(self, *args, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        argv = list(args) + ['--indice', str(self.index), '--pasta', str(self.pasta)]
        kwargs.setdefault('now', fixed_now)
        code = share.main(argv, out=out, err=err, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def run_code(self, *args, **kwargs):
        return self.invoke(*args, **kwargs)[0]

    def run_out(self, *args, **kwargs):
        return self.invoke(*args, **kwargs)[1]

    def manifest(self):
        with open(str(self.manifest_path), encoding='utf-8') as f:
            return json.load(f)

    def test_add_requires_visibility(self):
        self.assertEqual(self.run_code('adicionar', TRIP_ID), 2)
        self.assertFalse(self.manifest_path.exists())

    def test_visibility_flags_are_mutually_exclusive(self):
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--aberta', '--privada'), 2)

    def test_add_defaults_to_every_camera_with_video(self):
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--aberta'), 0)
        entry = self.manifest()['entries'][0]
        self.assertEqual(entry['trip_id'], TRIP_ID)
        self.assertEqual(entry['visibility'], 'open')
        self.assertEqual(sorted(entry['cameras']), ['front', 'rear'])

    def test_add_list_alter_remove_flow(self):
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--privada', '--cameras', 'dianteira'), 0)
        entry = self.manifest()['entries'][0]
        self.assertEqual(entry['visibility'], 'private')
        self.assertEqual(entry['cameras'], ['front'])
        listing = self.run_out('listar')
        self.assertIn('privada', listing)
        old_share_id = entry['share_id']
        out = self.run_out('alterar', TRIP_ID, '--aberta')
        self.assertIn('O link antigo deixa de funcionar.', out)
        entry = self.manifest()['entries'][0]
        self.assertEqual(entry['visibility'], 'open')
        self.assertNotEqual(entry['share_id'], old_share_id)
        self.assertEqual(self.run_code('remover', TRIP_ID), 0)
        self.assertEqual(self.manifest()['entries'], [])

    def test_alter_without_visibility_change_keeps_link(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        share_id = self.manifest()['entries'][0]['share_id']
        out = self.run_out('alterar', TRIP_ID, '--titulo', 'Passeio', '--cameras', 'traseira')
        self.assertNotIn('O link antigo', out)
        entry = self.manifest()['entries'][0]
        self.assertEqual(entry['share_id'], share_id)
        self.assertEqual(entry['title'], 'Passeio')
        self.assertEqual(entry['cameras'], ['rear'])

    def test_title_is_stored_on_add(self):
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--aberta', '--titulo', 'Serra'), 0)
        self.assertEqual(self.manifest()['entries'][0]['title'], 'Serra')

    def test_list_shows_kinds_newest_first_and_state(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        lines = [l for l in self.run_out('listar').splitlines() if l.strip()]
        ids = [next(i for i in (OLD_ID, TRIP_ID, STOP_ID, NO_VIDEO_ID) if i in l) for l in lines]
        self.assertEqual(ids, [NO_VIDEO_ID, STOP_ID, TRIP_ID, OLD_ID])
        by_id = dict(zip(ids, lines))
        self.assertIn('vídeo sem GPS', by_id[NO_VIDEO_ID])
        self.assertIn('parada', by_id[STOP_ID])
        self.assertIn('viagem', by_id[TRIP_ID])
        self.assertIn('aberta', by_id[TRIP_ID])
        self.assertIn('—', by_id[OLD_ID])
        self.assertIn('2026-12-01', by_id[TRIP_ID])
        self.assertIn('5.5', by_id[TRIP_ID])

    def test_list_survives_null_distance_and_non_dict_trips(self):
        trips = json.loads(self.index.read_text(encoding='utf-8'))['trips']
        trips[1]['distance_km'] = None
        del trips[0]['distance_km']
        trips.extend([None, 'lixo', 7, ['x']])
        self.index.write_text(json.dumps({'trips': trips}), encoding='utf-8')
        code, out, err = self.invoke('listar')
        self.assertEqual(code, 0, err)
        lines = [l for l in out.splitlines() if l.strip()]
        self.assertEqual(len(lines), 4)
        by_id = {i: l for i in (OLD_ID, TRIP_ID, STOP_ID, NO_VIDEO_ID) for l in lines if i in l}
        self.assertIn('—', by_id[TRIP_ID])
        self.assertIn('km', by_id[TRIP_ID])
        self.assertNotIn('None', out)
        self.assertNotIn('?', by_id[OLD_ID].split(' km')[0].split('2026-11-30')[-1])

    def test_list_reports_manifest_entries_missing_from_index(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        self.run_code('adicionar', OLD_ID, '--privada')
        trips = [t for t in json.loads(self.index.read_text(encoding='utf-8'))['trips'] if t['id'] != OLD_ID]
        self.index.write_text(json.dumps({'trips': trips}), encoding='utf-8')
        out = self.run_out('listar')
        orphans = [l for l in out.splitlines() if OLD_ID in l]
        self.assertEqual(len(orphans), 1)
        self.assertIn('no manifesto, mas fora do índice (use remover)', orphans[0])
        self.assertIn('privada', orphans[0])
        self.assertEqual(len([l for l in out.splitlines() if 'fora do índice' in l]), 1)

    def test_visibility_help_matches_the_visibility_model(self):
        for command in ('adicionar', 'alterar'):
            out = io.StringIO()
            with self.assertRaises(SystemExit):
                with mock.patch('sys.stdout', out):
                    share.build_parser().parse_args([command, '--help'])
            text = ' '.join(out.getvalue().split())
            self.assertIn('sem login', text, command)
            self.assertIn('convidados', text, command)
            self.assertNotIn('listado na página inicial', text)
            self.assertNotIn('só quem tem o link', text)
        text = ' '.join(self.invoke('adicionar', '--help')[1].split())
        self.assertIn('sem login', text)
        self.assertIn('convidados', text)

    def test_unknown_id_exits_2_with_message(self):
        code, _, err = self.invoke('adicionar', '999', '--aberta')
        self.assertEqual(code, 2)
        self.assertIn('999', err)
        code, _, err = self.invoke('alterar', '999', '--aberta')
        self.assertEqual(code, 2)
        self.assertIn('999', err)
        code, _, err = self.invoke('remover', '999')
        self.assertEqual(code, 2)
        self.assertIn('999', err)

    def test_add_twice_exits_2(self):
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--aberta'), 0)
        code, _, err = self.invoke('adicionar', TRIP_ID, '--privada')
        self.assertEqual(code, 2)
        self.assertTrue(err.strip())

    def test_camera_without_video_exits_2(self):
        code, _, err = self.invoke('adicionar', STOP_ID, '--aberta', '--cameras', 'traseira')
        self.assertEqual(code, 2)
        self.assertTrue(err.strip())

    def test_camera_names_are_portuguese(self):
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--aberta', '--cameras', 'front'), 2)
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--aberta', '--cameras', 'dianteira,rear'), 2)

    def test_unreadable_index_exits_2(self):
        self.index.write_text('{nao e json', encoding='utf-8')
        code, _, err = self.invoke('listar')
        self.assertEqual(code, 2)
        self.assertIn(str(self.index), err)

    def test_missing_index_exits_2(self):
        self.index.unlink()
        self.assertEqual(self.run_code('listar'), 2)

    def test_corrupt_manifest_exits_2(self):
        self.pasta.mkdir(parents=True)
        self.manifest_path.write_text('{nope', encoding='utf-8')
        code, _, err = self.invoke('listar')
        self.assertEqual(code, 2)
        self.assertTrue(err.strip())

    def test_no_subcommand_and_help(self):
        self.assertEqual(share.main([], out=io.StringIO(), err=io.StringIO()), 2)
        self.assertEqual(share.main(['--help'], out=io.StringIO(), err=io.StringIO()), 0)

    def test_global_options_accepted_before_subcommand(self):
        out, err = io.StringIO(), io.StringIO()
        code = share.main(['--indice', str(self.index), '--pasta', str(self.pasta), 'listar'], out=out, err=err)
        self.assertEqual(code, 0)
        self.assertIn(TRIP_ID, out.getvalue())

    def test_prepare_builds_staging_and_leaves_manifest_unchanged(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        before = self.manifest_path.read_bytes()
        code, out, err = self.invoke('preparar', transcoder=fake_transcoder)
        self.assertEqual(code, 0, err)
        self.assertTrue((self.pasta / 'staging' / 'p' / 'index.json').is_file())
        self.assertTrue((self.pasta / 'cache').is_dir())
        self.assertEqual(self.manifest_path.read_bytes(), before)
        self.assertIn('enviar', out.lower())

    def test_prepare_without_entries_still_builds_index(self):
        code, out, err = self.invoke('preparar', transcoder=fake_transcoder)
        self.assertEqual(code, 0, err)
        self.assertTrue((self.pasta / 'staging' / 'p' / 'index.json').is_file())

    def test_prepare_missing_video_exits_2(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        (self.root / 'merged_videos' / (TRIP_ID + '_front.mp4')).unlink()
        code, _, err = self.invoke('preparar', transcoder=fake_transcoder)
        self.assertEqual(code, 2)
        self.assertIn(TRIP_ID, err)

    def test_prepare_trip_missing_from_index_exits_2(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        self.index.write_text(json.dumps({'trips': []}), encoding='utf-8')
        code, _, err = self.invoke('preparar', transcoder=fake_transcoder)
        self.assertEqual(code, 2)
        self.assertIn(TRIP_ID, err)

    def test_prepare_missing_ffmpeg_exits_2_in_portuguese(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        before = self.manifest_path.read_bytes()
        code, _, err = self.invoke('preparar', transcoder=missing_ffmpeg_transcoder)
        self.assertEqual(code, 2)
        self.assertIn('ffmpeg', err)
        self.assertNotIn('Traceback', err)
        self.assertEqual(self.manifest_path.read_bytes(), before)

    def test_prepare_transcode_error_exits_2(self):
        from src.sharing.transcode import TranscodeError

        def failing(src, cache_dir):
            raise TranscodeError('falhou')

        self.run_code('adicionar', TRIP_ID, '--aberta')
        code, _, err = self.invoke('preparar', transcoder=failing)
        self.assertEqual(code, 2)
        self.assertIn('falhou', err)

    def test_visualizar_requires_staging(self):
        code, out, err = self.invoke('visualizar')
        self.assertEqual(code, 2)
        self.assertIn('Rode "preparar" antes de visualizar.', err)
        self.assertFalse((self.pasta / 'shell').exists())

    def test_no_command_message_lists_visualizar(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(share.main([], out=out, err=err), 2)
        self.assertIn('visualizar', err.getvalue())

    def runner(self, cmd, cwd):
        self.calls.append((list(cmd), cwd))
        return self.exit_code

    def write_config(self):
        self.pasta.mkdir(parents=True, exist_ok=True)
        (self.pasta / 'config.json').write_text(json.dumps(VALID_CONFIG), encoding='utf-8')

    def test_implantar_renders_and_deploys(self):
        self.write_config()
        code, out, err = self.invoke('implantar', runner=self.runner)
        self.assertEqual(code, 0, err)
        self.assertTrue((self.pasta / 'shell' / 'index.html').is_file())
        self.assertTrue((self.pasta / 'shell' / 'share-config.js').is_file())
        text = self.rendered.read_text(encoding='utf-8')
        self.assertIn('pattern = "share.example.net"', text)
        self.assertEqual(self.calls, [(
            share.wrangler_command() + ['deploy', '--config', str(self.rendered)],
            self.root / 'deploy' / 'share-worker',
        )])
        self.assertIn('https://share.example.net/', out)

    def test_implantar_simular_uses_dry_run(self):
        self.write_config()
        code, out, err = self.invoke('implantar', '--simular', runner=self.runner)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.calls[0][0][-4:], ['deploy', '--config', str(self.rendered), '--dry-run'])
        self.assertIn('nada foi implantado', out)

    def test_implantar_without_config_exits_2(self):
        code, out, err = self.invoke('implantar', runner=self.runner)
        self.assertEqual(code, 2)
        self.assertIn('config.json', err)
        self.assertEqual(self.calls, [])

    def test_implantar_propagates_failure(self):
        self.write_config()
        self.exit_code = 1
        code, out, err = self.invoke('implantar', runner=self.runner)
        self.assertEqual(code, 2)
        self.assertIn('wrangler', err)

    def asker(self, answer):
        self.questions = []

        def ask(prompt):
            self.questions.append(prompt)
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return ask

    def prepare_share(self):
        self.write_config()
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--privada'), 0)
        self.assertEqual(self.run_code('adicionar', OLD_ID, '--aberta'), 0)

    def test_publicar_simular_does_nothing(self):
        self.prepare_share()
        before = self.manifest()
        code, out, err = self.invoke('publicar', '--simular', transcoder=fake_transcoder,
                                     runner=self.runner, ask=self.asker('s'))
        self.assertEqual(code, 0, err)
        self.assertIn('Plano de publicação', out)
        self.assertIn('Simulação: nada foi enviado.', out)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.questions, [])
        self.assertEqual(self.manifest(), before)

    def test_publicar_asks_and_aborts_on_no(self):
        self.prepare_share()
        for answer in ('n', '', 'talvez', EOFError()):
            code, out, err = self.invoke('publicar', transcoder=fake_transcoder,
                                         runner=self.runner, ask=self.asker(answer))
            self.assertEqual(code, 0, err)
            self.assertIn('Nada foi publicado.', out)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.manifest()['published'], {})
        self.assertIn('trips-bucket', self.questions[0])

    def test_publicar_accepts_yes_answers(self):
        self.prepare_share()
        code, out, err = self.invoke('publicar', transcoder=fake_transcoder,
                                     runner=self.runner, ask=self.asker('  SIM '))
        self.assertEqual(code, 0, err)
        self.assertTrue(self.calls)

    def test_publicar_sim_skips_question_and_updates_manifest(self):
        self.prepare_share()
        ask = self.asker('n')
        code, out, err = self.invoke('publicar', '--sim', transcoder=fake_transcoder,
                                     runner=self.runner, ask=ask)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.questions, [])
        published = self.manifest()['published']
        self.assertTrue(published)
        self.assertIn('p/index.json', published)
        uploaded = {cmd[-1].split('trips-bucket/', 1)[1] for cmd, _ in self.calls}
        self.assertEqual(uploaded, set(published))
        for key, digest in published.items():
            self.assertTrue(digest, key)
        self.assertEqual(self.calls[-1][0][-1], 'r2share:trips-bucket/p/index.json')
        self.assertIn('Enviado(s): {}'.format(len(published)), out)
        self.assertIn('conferir', out)

    def test_publicar_nothing_to_do(self):
        self.prepare_share()
        self.assertEqual(self.run_code('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                       ask=self.asker('s')), 0)
        self.calls = []
        code, out, err = self.invoke('publicar', transcoder=fake_transcoder, runner=self.runner,
                                     ask=self.asker('s'))
        self.assertEqual(code, 0, err)
        self.assertIn('Nada a publicar.', out)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.questions, [])

    def test_publicar_deletes_what_left_the_manifest(self):
        self.prepare_share()
        self.assertEqual(self.run_code('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                       ask=self.asker('s')), 0)
        self.assertEqual(self.run_code('remover', OLD_ID), 0)
        self.calls = []
        code, out, err = self.invoke('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                     ask=self.asker('s'))
        self.assertEqual(code, 0, err)
        verbs = [cmd[1] for cmd, _ in self.calls]
        self.assertIn('delete', verbs)
        self.assertEqual(verbs[-1], 'copyto')
        self.assertTrue(all(k.startswith('p/') for k in self.manifest()['published']))
        self.assertIn('removido(s)', out)

    def test_publicar_with_relative_pasta_sends_absolute_source_paths(self):
        self.prepare_share()
        relative = os.path.relpath(str(self.pasta), str(self._cwd_dir))
        previous = os.getcwd()
        os.chdir(str(self._cwd_dir))
        try:
            out, err = io.StringIO(), io.StringIO()
            code = share.main(['publicar', '--sim', '--indice', str(self.index), '--pasta', relative],
                              out=out, err=err, transcoder=fake_transcoder, runner=self.runner,
                              ask=self.asker('s'))
        finally:
            os.chdir(previous)
        self.assertEqual(code, 0, err.getvalue())
        uploads = [cmd for cmd, _ in self.calls if cmd[1] == 'copyto']
        self.assertTrue(uploads)
        for cmd in uploads:
            self.assertTrue(os.path.isabs(cmd[-2]), cmd)

    def test_publicar_failure_exits_2_and_keeps_progress(self):
        self.prepare_share()
        self.exit_code = 1
        code, out, err = self.invoke('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                     ask=self.asker('s'))
        self.assertEqual(code, 2)
        self.assertIn('rode publicar de novo', err)
        published = self.manifest()['published']
        self.assertEqual(len(published), 1)
        self.assertEqual(list(published.values()), [''])

    def test_publicar_without_config_exits_2(self):
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--privada'), 0)
        code, out, err = self.invoke('publicar', '--sim', transcoder=fake_transcoder,
                                     runner=self.runner, ask=self.asker('s'))
        self.assertEqual(code, 2)
        self.assertIn('config.json', err)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.pasta / 'staging').exists())

    def conferir_fetch(self, fail=False):
        sid = json.loads(self.manifest_path.read_text(encoding='utf-8'))['entries'][0]['share_id']
        base = 'https://share.example.net'
        headers = {
            'content-security-policy': "frame-ancestors 'none'",
            'x-robots-tag': 'noindex',
            'strict-transport-security': 'max-age=1',
            'x-content-type-options': 'nosniff',
        }
        login = (302, {'location': 'https://team.cloudflareaccess.com/cdn-cgi/access/login'}, b'')
        responses = {
            base + '/': (200, headers, b''),
            base + '/share-config.js': (200, {}, b'window.SHARE_CONFIG = {"mode": "share"};'),
            base + '/robots.txt': (200, {}, b''),
            base + '/nao-existe': (404, {}, b''),
            base + '/p/index.json': (200, {}, b'') if fail else login,
            base + '/p/entrar?volta=': login,
            base + '/p/{}.json'.format(sid): login,
        }
        return lambda url, hdrs: responses[url]

    def test_conferir_exit_codes(self):
        self.write_config()
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--privada'), 0)
        sid = self.manifest()['entries'][0]['share_id']
        data = self.manifest()
        data['published'] = {'p/{}.json'.format(sid): 'digest', 'p/index.json': 'digest2'}
        share.save_manifest(self.manifest_path, data)
        code, out, err = self.invoke('conferir', fetch=self.conferir_fetch())
        self.assertEqual(code, 0, err)
        self.assertIn('OK ', out)
        self.assertNotIn('FALHOU', out)
        self.assertIn('Tudo certo.', out)
        code, out, err = self.invoke('conferir', fetch=self.conferir_fetch(fail=True))
        self.assertEqual(code, 1)
        self.assertTrue(any(line.startswith('FALHOU') for line in out.splitlines()), out)
        self.assertIn('1 verificação(ões) falharam.', out)

    def test_conferir_without_config_exits_2(self):
        code, out, err = self.invoke('conferir', fetch=self.conferir_fetch)
        self.assertEqual(code, 2)
        self.assertIn('config.json', err)

    def test_no_command_message_lists_conferir(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(share.main([], out=out, err=err), 2)
        self.assertIn('conferir', err.getvalue())

    def entry(self, trip_id=TRIP_ID):
        return next(e for e in self.manifest()['entries'] if e['trip_id'] == trip_id)

    def set_expiry(self, trip_id, stamp):
        data = self.manifest()
        for e in data['entries']:
            if e['trip_id'] == trip_id:
                e['expires_at'] = stamp
        share.save_manifest(self.manifest_path, data)

    def test_add_open_defaults_to_one_day(self):
        code, out, err = self.invoke('adicionar', TRIP_ID, '--aberta')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.entry()['expires_at'], '2026-12-09T15:00:00Z')
        self.assertIn('Válido até ' + local_text('2026-12-09T15:00:00Z', '%d/%m/%Y %H:%M'), out)

    def test_add_with_explicit_validity(self):
        for text, stamp in (('3d', '2026-12-11T15:00:00Z'), ('12h', '2026-12-09T03:00:00Z')):
            if self.manifest_path.exists():
                self.manifest_path.unlink()
            self.assertEqual(self.run_code('adicionar', TRIP_ID, '--aberta', '--valido', text), 0)
            self.assertEqual(self.entry()['expires_at'], stamp, text)

    def test_add_validity_sempre_has_no_expiry(self):
        code, out, err = self.invoke('adicionar', TRIP_ID, '--aberta', '--valido', 'sempre')
        self.assertEqual(code, 0, err)
        self.assertNotIn('expires_at', self.entry())
        self.assertIn('Sem prazo de validade.', out)
        self.assertNotIn('Válido até', out)

    def test_add_invalid_validity_exits_2(self):
        code, out, err = self.invoke('adicionar', TRIP_ID, '--aberta', '--valido', '1w')
        self.assertEqual(code, 2)
        self.assertIn('Validade inválida: use por exemplo 12h, 1d, 3d ou sempre', err)
        self.assertFalse(self.manifest_path.exists())

    def test_add_private_never_has_expiry(self):
        code, out, err = self.invoke('adicionar', TRIP_ID, '--privada')
        self.assertEqual(code, 0, err)
        self.assertNotIn('expires_at', self.entry())
        self.assertNotIn('Válido até', out)
        self.assertNotIn('Sem prazo', out)

    def test_add_private_with_validity_exits_2(self):
        for text in ('3d', 'sempre'):
            code, out, err = self.invoke('adicionar', TRIP_ID, '--privada', '--valido', text)
            self.assertEqual(code, 2, text)
            self.assertIn('A validade só vale para entradas abertas', err)
            self.assertFalse(self.manifest_path.exists())

    def test_alter_validity_keeps_share_id(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        sid = self.entry()['share_id']
        code, out, err = self.invoke('alterar', TRIP_ID, '--valido', '3d')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.entry()['share_id'], sid)
        self.assertEqual(self.entry()['expires_at'], '2026-12-11T15:00:00Z')
        self.assertNotIn('O link antigo', out)
        self.assertIn('Válido até ' + local_text('2026-12-11T15:00:00Z', '%d/%m/%Y %H:%M'), out)
        code, out, err = self.invoke('alterar', TRIP_ID, '--valido', 'sempre')
        self.assertEqual(code, 0, err)
        self.assertNotIn('expires_at', self.entry())
        self.assertIn('Sem prazo de validade.', out)

    def test_alter_revives_an_expired_entry_with_the_same_link(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        self.set_expiry(TRIP_ID, '2026-12-01T00:00:00Z')
        sid = self.entry()['share_id']
        self.assertEqual(self.run_code('alterar', TRIP_ID, '--valido', '1d'), 0)
        self.assertEqual(self.entry()['share_id'], sid)
        self.assertEqual(self.entry()['expires_at'], '2026-12-09T15:00:00Z')

    def test_alter_to_open_without_validity_defaults_to_one_day(self):
        self.run_code('adicionar', TRIP_ID, '--privada')
        code, out, err = self.invoke('alterar', TRIP_ID, '--aberta')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.entry()['expires_at'], '2026-12-09T15:00:00Z')
        self.assertIn('O link antigo deixa de funcionar.', out)
        self.assertEqual(self.run_code('alterar', TRIP_ID, '--privada'), 0)
        self.assertEqual(self.run_code('alterar', TRIP_ID, '--aberta', '--valido', 'sempre'), 0)
        self.assertNotIn('expires_at', self.entry())

    def test_alter_to_private_clears_expiry(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        self.assertEqual(self.run_code('alterar', TRIP_ID, '--privada'), 0)
        self.assertNotIn('expires_at', self.entry())

    def test_alter_open_without_validity_keeps_current_expiry(self):
        self.run_code('adicionar', TRIP_ID, '--aberta', '--valido', '3d')
        self.assertEqual(self.run_code('alterar', TRIP_ID, '--aberta', '--titulo', 'x'), 0)
        self.assertEqual(self.entry()['expires_at'], '2026-12-11T15:00:00Z')

    def test_alter_private_entry_with_validity_exits_2(self):
        self.run_code('adicionar', TRIP_ID, '--privada')
        for extra in ([], ['--privada']):
            code, out, err = self.invoke('alterar', TRIP_ID, '--valido', '3d', *extra)
            self.assertEqual(code, 2)
            self.assertIn('A validade só vale para entradas abertas', err)
        self.assertNotIn('expires_at', self.entry())

    def test_alter_new_link_rotates_the_share_id_and_keeps_the_rest(self):
        self.write_config()
        for visibility in ('--aberta', '--privada'):
            if self.manifest_path.exists():
                self.manifest_path.unlink()
            self.run_code('adicionar', TRIP_ID, visibility, '--cameras', 'dianteira', '--titulo', 'Passeio')
            before = dict(self.entry())
            code, out, err = self.invoke('alterar', TRIP_ID, '--novo-link')
            self.assertEqual(code, 0, err)
            after = self.entry()
            self.assertNotEqual(after['share_id'], before['share_id'])
            for field in ('visibility', 'cameras', 'title', 'expires_at'):
                self.assertEqual(after.get(field), before.get(field), field)
            self.assertIn('O link antigo deixa de funcionar.', out)
            self.assertIn('Novo código do link: ' + after['share_id'], out)
            self.assertIn('Link: https://share.example.net/#', out)
            self.assertIn(after['share_id'], out)

    def test_alter_new_link_then_publicar_swaps_the_objects(self):
        self.write_config()
        self.run_code('adicionar', TRIP_ID, '--aberta', '--valido', 'sempre')
        self.assertEqual(self.run_code('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                       ask=self.asker('s')), 0)
        old = self.entry()['share_id']
        self.assertEqual(self.run_code('alterar', TRIP_ID, '--novo-link'), 0)
        new = self.entry()['share_id']
        self.calls = []
        code, out, err = self.invoke('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                     ask=self.asker('s'))
        self.assertEqual(code, 0, err)
        deleted = {cmd[-1].split('trips-bucket/', 1)[1] for cmd, _ in self.calls if cmd[1] == 'delete'}
        uploaded = {cmd[-1].split('trips-bucket/', 1)[1] for cmd, _ in self.calls if cmd[1] == 'copyto'}
        self.assertEqual(deleted, {'a/{}.json'.format(old), 'a/v/{}_front.mp4'.format(old),
                                   'a/v/{}_rear.mp4'.format(old)})
        self.assertTrue({'a/{}.json'.format(new), 'a/v/{}_front.mp4'.format(new),
                         'a/v/{}_rear.mp4'.format(new)} <= uploaded)

    def test_alter_new_link_counts_as_something_to_change(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        code, out, err = self.invoke('alterar', TRIP_ID)
        self.assertEqual(code, 2)
        self.assertIn('--novo-link', err)

    def test_add_validity_empty_string_is_an_error(self):
        code, out, err = self.invoke('adicionar', TRIP_ID, '--aberta', '--valido', '')
        self.assertEqual(code, 2)
        self.assertIn('Validade inválida', err)
        self.assertFalse(self.manifest_path.exists())

    def test_alter_nothing_message_mentions_validity(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        code, out, err = self.invoke('alterar', TRIP_ID)
        self.assertEqual(code, 2)
        self.assertIn('--valido', err)

    def test_add_and_alter_print_the_link_when_config_is_valid(self):
        self.write_config()
        out = self.run_out('adicionar', TRIP_ID, '--aberta')
        sid = self.entry()['share_id']
        self.assertIn('Link: https://share.example.net/#a-' + sid, out)
        out = self.run_out('alterar', TRIP_ID, '--valido', '3d')
        self.assertIn('Link: https://share.example.net/#a-' + sid, out)
        out = self.run_out('alterar', TRIP_ID, '--privada')
        self.assertIn('Link: https://share.example.net/#p-' + self.entry()['share_id'], out)

    def test_no_link_line_without_valid_config(self):
        code, out, err = self.invoke('adicionar', TRIP_ID, '--aberta')
        self.assertEqual(code, 0, err)
        self.assertNotIn('Link:', out)
        self.assertIn(self.entry()['share_id'], out)
        (self.pasta / 'config.json').write_text('{"hostname": 1}', encoding='utf-8')
        code, out, err = self.invoke('alterar', TRIP_ID, '--titulo', 'x')
        self.assertEqual(code, 0, err)
        self.assertNotIn('Link:', out)
        self.assertEqual(err, '')

    def test_list_state_column_shows_expiry(self):
        self.run_code('adicionar', TRIP_ID, '--aberta')
        self.run_code('adicionar', OLD_ID, '--aberta', '--valido', 'sempre')
        self.run_code('adicionar', STOP_ID, '--aberta')
        self.set_expiry(STOP_ID, '2026-12-08T15:00:00Z')
        lines = self.run_out('listar').splitlines()
        by_id = {i: l for i in (OLD_ID, TRIP_ID, STOP_ID) for l in lines if i in l}
        self.assertIn('aberta até ' + local_text('2026-12-09T15:00:00Z', '%d/%m %H:%M'), by_id[TRIP_ID])
        self.assertTrue(by_id[OLD_ID].rstrip().endswith('aberta'), by_id[OLD_ID])
        self.assertIn('aberta (expirada)', by_id[STOP_ID])

    def expired_share(self):
        self.write_config()
        self.assertEqual(self.run_code('adicionar', TRIP_ID, '--aberta', '--valido', '12h'), 0)
        self.assertEqual(self.run_code('adicionar', OLD_ID, '--aberta', '--valido', 'sempre'), 0)
        sids = {e['trip_id']: e['share_id'] for e in self.manifest()['entries']}
        self.assertEqual(self.run_code('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                       ask=self.asker('s')), 0)
        return sids

    def test_publicar_sends_the_expiry_metadata_for_open_documents(self):
        self.write_config()
        self.run_code('adicionar', TRIP_ID, '--aberta')
        self.assertEqual(self.run_code('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                       ask=self.asker('s')), 0)
        sid = self.entry()['share_id']
        by_key = {cmd[-1].split('trips-bucket/', 1)[1]: cmd for cmd, _ in self.calls}
        doc = by_key['a/{}.json'.format(sid)]
        self.assertEqual(doc[doc.index('--header-upload') + 1], 'X-Amz-Meta-Expires-At: 2026-12-09T15:00:00Z')
        self.assertNotIn('--header-upload', by_key['a/v/{}_front.mp4'.format(sid)])
        self.assertNotIn('--header-upload', by_key['p/index.json'])

    def test_publicar_takes_expired_entries_off_the_site_but_keeps_them_in_the_manifest(self):
        sids = self.expired_share()
        self.calls = []
        later = lambda: datetime(2026, 12, 9, 3, 0, 0, tzinfo=timezone.utc)
        code, out, err = self.invoke('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                     ask=self.asker('s'), now=later)
        self.assertEqual(code, 0, err)
        self.assertIn('Expirada(s), tirada(s) do site: ' + TRIP_ID, out)
        deleted = {cmd[-1].split('trips-bucket/', 1)[1] for cmd, _ in self.calls if cmd[1] == 'delete'}
        self.assertEqual(deleted, {'a/{}.json'.format(sids[TRIP_ID]), 'a/v/{}_front.mp4'.format(sids[TRIP_ID]),
                                   'a/v/{}_rear.mp4'.format(sids[TRIP_ID])})
        data = self.manifest()
        self.assertEqual([e['trip_id'] for e in data['entries']], [TRIP_ID, OLD_ID])
        self.assertTrue(all(not k.startswith('a/') or sids[OLD_ID] in k for k in data['published']))
        self.assertIn('p/index.json', data['published'])

    def test_publicar_without_expired_entries_prints_no_expired_line(self):
        self.expired_share()
        code, out, err = self.invoke('publicar', '--sim', transcoder=fake_transcoder, runner=self.runner,
                                     ask=self.asker('s'))
        self.assertNotIn('Expirada(s)', out)

    def test_publicar_simular_also_reports_expired(self):
        self.expired_share()
        later = lambda: datetime(2026, 12, 9, 3, 0, 0, tzinfo=timezone.utc)
        code, out, err = self.invoke('publicar', '--simular', transcoder=fake_transcoder, runner=self.runner,
                                     ask=self.asker('s'), now=later)
        self.assertEqual(code, 0, err)
        self.assertIn('Expirada(s), tirada(s) do site: ' + TRIP_ID, out)

    def test_conferir_expects_expired_open_keys_to_be_gone(self):
        sids = self.expired_share()
        sid = sids[TRIP_ID]
        base = 'https://share.example.net'
        inner = self.conferir_fetch_all()

        def fetch(url, headers):
            path = url[len(base):]
            if sid in path:
                return 410, {}, b''
            return inner(url, headers)

        later = lambda: datetime(2026, 12, 9, 3, 0, 0, tzinfo=timezone.utc)
        code, out, err = self.invoke('conferir', fetch=fetch, now=later)
        self.assertEqual(code, 0, out + err)
        self.assertIn('a/{}.json (aberto, expirado) bloqueado'.format(sid), out)
        self.assertIn('a/{}.json (aberto) acessível'.format(sids[OLD_ID]), out)
        # not yet expired: the same 410 is now a failure
        code, out, err = self.invoke('conferir', fetch=fetch)
        self.assertEqual(code, 1)
        self.assertIn('a/{}.json (aberto) acessível'.format(sid), out)

    def test_conferir_checks_the_expiry_header_of_open_documents(self):
        sids = self.expired_share()
        base = 'https://share.example.net'
        inner = self.conferir_fetch_all()
        doc = '/a/{}.json'.format(sids[TRIP_ID])
        stamp = self.entry()['expires_at']

        def make(header_for_trip, header_for_old=None):
            def fetch(url, headers):
                status, hdrs, body = inner(url, headers)
                if url == base + doc and header_for_trip is not None:
                    hdrs = dict(hdrs, **{'X-Link-Expires-At': header_for_trip})  # case-insensitive lookup
                if url == base + '/a/{}.json'.format(sids[OLD_ID]) and header_for_old is not None:
                    hdrs = dict(hdrs, **{'x-link-expires-at': header_for_old})
                return status, hdrs, body
            return fetch

        code, out, err = self.invoke('conferir', fetch=make(stamp))
        self.assertEqual(code, 0, out + err)
        code, out, err = self.invoke('conferir', fetch=make(None))
        self.assertEqual(code, 1)
        self.assertIn('validade no site difere do manifesto (site: ausente, manifesto: {})'.format(stamp), out)
        code, out, err = self.invoke('conferir', fetch=make('2030-01-01T00:00:00Z'))
        self.assertEqual(code, 1)
        self.assertIn('site: 2030-01-01T00:00:00Z', out)
        code, out, err = self.invoke('conferir', fetch=make(stamp, header_for_old=stamp))
        self.assertEqual(code, 1)
        self.assertIn('manifesto: sem prazo', out)

    def conferir_fetch_all(self):
        base = 'https://share.example.net'
        headers = {
            'content-security-policy': "frame-ancestors 'none'",
            'x-robots-tag': 'noindex',
            'strict-transport-security': 'max-age=1',
            'x-content-type-options': 'nosniff',
        }
        login = (302, {'location': 'https://team.cloudflareaccess.com/cdn-cgi/access/login'}, b'')

        def fetch(url, hdrs):
            path = url[len(base):]
            if path == '/':
                return 200, headers, b''
            if path == '/share-config.js':
                return 200, {}, b'window.SHARE_CONFIG = {"mode": "share"};'
            if path == '/robots.txt':
                return 200, {}, b''
            if path == '/nao-existe':
                return 404, {}, b''
            if path.startswith('/p/'):
                return login
            if path.endswith('.mp4'):
                return 206, {'content-range': 'bytes 0-1/10'}, b''
            return 200, {}, b''
        return fetch

    def test_wrangler_command(self):
        with mock.patch.dict(share.os.environ, {'WRANGLER': '/x/wrangler --flag'}):
            self.assertEqual(share.wrangler_command(), ['/x/wrangler', '--flag'])
        env = {k: v for k, v in share.os.environ.items() if k != 'WRANGLER'}
        with mock.patch.dict(share.os.environ, env, clear=True):
            with mock.patch.object(share.shutil, 'which', return_value='/bin/wrangler'):
                self.assertEqual(share.wrangler_command(), ['wrangler'])
            with mock.patch.object(share.shutil, 'which', return_value=None):
                self.assertEqual(share.wrangler_command(), ['npx', '--yes', 'wrangler@4'])

    def test_run_command_missing_binary_is_cli_error(self):
        with self.assertRaises(share.CliError) as ctx:
            share.run_command(['definitely-not-a-real-binary-xyz'], self.root)
        self.assertIn('definitely-not-a-real-binary-xyz', str(ctx.exception))

    def test_run_command_returns_exit_code(self):
        self.assertEqual(share.run_command(['python3', '-c', 'import sys; sys.exit(3)'], self.root), 3)


if __name__ == '__main__':
    unittest.main()

