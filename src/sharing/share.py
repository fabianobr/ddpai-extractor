#!/usr/bin/env python3
"""Manage which trips are shared, prepare the tree to publish, publish it to the bucket and check the live site.

Only `publicar` (rclone) and `implantar` (wrangler) send anything to Cloudflare; the other commands are local."""
import argparse
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.sharing import check, preview
from src.sharing.config import (
    RENDERED_PATH,
    TEMPLATE_PATH,
    ConfigError,
    load_config,
    render_wrangler,
)
from src.sharing.export import data_key, video_key
from src.sharing.manifest import (
    CAMERAS,
    EXPIRES_FORMAT,
    EXPIRY_OPEN_ONLY,
    KEEP,
    ManifestError,
    add_entry,
    expiry_from,
    find_entry,
    is_expired,
    load_manifest,
    parse_validity,
    remove_entry,
    save_manifest,
    update_entry,
)
from src.sharing.publish import PublishError, order_operations, publish
from src.sharing.shell import build_shell
from src.sharing.stage import StagingError, build_staging, format_plan, plan_publish, resolve_entries
from src.sharing.transcode import TranscodeError, ensure_transcoded

ROOT = Path(__file__).resolve().parents[2]

CAMERA_NAMES = {'dianteira': 'front', 'traseira': 'rear'}
CAMERA_LABELS = {'front': 'dianteira', 'rear': 'traseira'}
VISIBILITY_LABELS = {'open': 'aberta', 'private': 'privada'}
DEFAULT_PREVIEW_PORT = 8766
DEFAULT_VALIDITY = '1d'
KIND_LABELS = {'trip': 'viagem', 'stop': 'parada', 'video': 'vídeo sem GPS'}


class CliError(Exception):
    """A user-facing failure: message on stderr, exit code 2."""


def load_trips(path: Path) -> List[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise CliError('Não foi possível ler o índice {}: {}'.format(path, exc))
    if not isinstance(data, dict) or not isinstance(data.get('trips'), list):
        raise CliError('Índice {} com formato inesperado (esperado objeto com lista "trips").'.format(path))
    return [trip for trip in data['trips'] if isinstance(trip, dict)]


def find_trip(trips: List[Dict[str, Any]], trip_id: str) -> Dict[str, Any]:
    for trip in trips:
        if str(trip.get('id')) == trip_id:
            return trip
    raise CliError('Viagem {} não encontrada no índice.'.format(trip_id))


def cameras_with_video(trip: Dict[str, Any]) -> List[str]:
    return [camera for camera in CAMERAS if trip.get('video_' + camera)]


def camera_list(value: str) -> List[str]:
    cameras = []  # type: List[str]
    for name in value.split(','):
        name = name.strip()
        if name not in CAMERA_NAMES:
            raise argparse.ArgumentTypeError(
                "câmera inválida: '{}' (use dianteira, traseira ou dianteira,traseira)".format(name)
            )
        camera = CAMERA_NAMES[name]
        if camera not in cameras:
            cameras.append(camera)
    return cameras


def build_parser() -> argparse.ArgumentParser:
    # Global options are accepted both before and after the subcommand; the
    # subparsers use SUPPRESS so a value given before the subcommand is kept.
    parser = argparse.ArgumentParser(
        prog='python3 -m src.sharing.share',
        description='Escolhe quais viagens compartilhar, prepara, publica e confere o site compartilhado.',
    )

    def add_globals(p: argparse.ArgumentParser, suppress: bool) -> None:
        default_indice = argparse.SUPPRESS if suppress else None
        default_pasta = argparse.SUPPRESS if suppress else None
        p.add_argument('--indice', metavar='ARQUIVO', default=default_indice,
                       help='índice de viagens (padrão: data/trips.json)')
        p.add_argument('--pasta', metavar='PASTA', default=default_pasta,
                       help='pasta de trabalho do compartilhamento, com manifest.json, staging/ e cache/ '
                            '(padrão: working_data/share)')

    add_globals(parser, suppress=False)
    sub = parser.add_subparsers(dest='comando', metavar='COMANDO')

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        add_globals(p, suppress=True)
        return p

    command('listar', 'lista as entradas do índice e o que já está compartilhado')

    def add_entry_options(p: argparse.ArgumentParser, required_visibility: bool) -> None:
        group = p.add_mutually_exclusive_group(required=required_visibility)
        group.add_argument('--aberta', dest='visibilidade', action='store_const', const='open',
                           help='qualquer pessoa com o link vê, sem login; não aparece em listas públicas')
        group.add_argument('--privada', dest='visibilidade', action='store_const', const='private',
                           help='só amigos convidados, depois de entrar')
        p.add_argument('--cameras', type=camera_list, metavar='LISTA',
                       help='câmeras a compartilhar: dianteira, traseira ou dianteira,traseira')
        p.add_argument('--titulo', metavar='TEXTO', help='título mostrado ao compartilhar')
        p.add_argument('--valido', metavar='PRAZO',
                       help='validade do link aberto: 12h, 1d, 3d... ou sempre (padrão ao abrir: {}); '
                            'depois do prazo o link deixa de funcionar'.format(DEFAULT_VALIDITY))

    p = command('adicionar', 'adiciona uma entrada ao compartilhamento (a visibilidade é obrigatória)')
    p.add_argument('id', metavar='ID')
    add_entry_options(p, required_visibility=True)

    p = command('alterar', 'altera visibilidade, câmeras, título, validade ou o link de uma entrada')
    p.add_argument('id', metavar='ID')
    add_entry_options(p, required_visibility=False)
    p.add_argument('--novo-link', action='store_true',
                   help='emite um link novo (o antigo deixa de funcionar depois de publicar), '
                        'mantendo visibilidade, câmeras, título e validade')

    p = command('remover', 'remove uma entrada do compartilhamento')
    p.add_argument('id', metavar='ID')

    command('preparar', 'transcodifica os vídeos, monta a pasta staging/ e mostra o plano de publicação '
                        '(não altera o manifesto)')

    p = command('visualizar', 'abre um servidor local com a pasta staging/ para experimentar o modo '
                              'compartilhado antes de publicar')
    p.add_argument('--porta', type=int, default=DEFAULT_PREVIEW_PORT, metavar='N',
                   help='porta do servidor local (padrão: {})'.format(DEFAULT_PREVIEW_PORT))
    p.add_argument('--sem-login', action='store_true',
                   help='simula um visitante sem login: o que é privado (/p/) responde 403')

    p = command('implantar', 'monta o app (shell) e implanta o Worker na Cloudflare com o wrangler')
    p.add_argument('--simular', action='store_true',
                   help='só valida com wrangler deploy --dry-run')

    p = command('publicar', 'envia ao R2 o que mudou desde a última publicação e remove o que saiu')
    p.add_argument('--simular', action='store_true', help='só mostra o plano; não envia nada')
    p.add_argument('--sim', action='store_true', help='não pergunta antes de publicar')

    command('conferir', 'confere o site publicado: cabeçalhos, privadas bloqueadas sem login e abertas acessíveis')
    return parser


def sort_key(trip: Dict[str, Any]) -> str:
    return str(trip.get('id'))


def local_stamp(expires_at: str, fmt: str) -> str:
    """An expires_at (UTC) as local time of the host."""
    expires = datetime.strptime(expires_at, EXPIRES_FORMAT).replace(tzinfo=timezone.utc)
    return expires.astimezone().strftime(fmt)


def state_label(entry: Dict[str, Any], now: datetime) -> str:
    label = VISIBILITY_LABELS[entry['visibility']]
    if entry.get('expires_at') is None:
        return label
    if is_expired(entry, now):
        return label + ' (expirada)'
    return '{} até {}'.format(label, local_stamp(entry['expires_at'], '%d/%m %H:%M'))


def print_share_details(entry: Dict[str, Any], paths, out) -> None:
    """Validity of an open entry and, when the local config is valid, the full link."""
    if entry['visibility'] == 'open':
        if entry.get('expires_at') is None:
            print('Sem prazo de validade.', file=out)
        else:
            print('Válido até {}'.format(local_stamp(entry['expires_at'], '%d/%m/%Y %H:%M')), file=out)
    try:
        config = load_config(paths['config'])
    except ConfigError:
        return
    prefix = 'a' if entry['visibility'] == 'open' else 'p'
    print('Link: https://{}/#{}-{}'.format(config['hostname'], prefix, entry['share_id']), file=out)


def cmd_listar(args, paths, out, now) -> int:
    trips = load_trips(paths['indice'])
    manifest = load_manifest(paths['manifest'])
    current = now()
    state = {e['trip_id']: state_label(e, current) for e in manifest['entries']}
    ordered = sorted(trips, key=sort_key, reverse=True)
    for number, trip in enumerate(ordered, 1):
        trip_id = str(trip.get('id'))
        cameras = ', '.join(CAMERA_LABELS[c] for c in cameras_with_video(trip)) or 'sem vídeo'
        distance = trip.get('distance_km')
        print('{:>3}  {}  {:<13}  {}  {:>7} km  {}  {}'.format(
            number,
            trip_id,
            KIND_LABELS.get(trip.get('kind') or 'trip', str(trip.get('kind'))),
            trip.get('date', '?'),
            '—' if distance is None else distance,
            cameras,
            state.get(trip_id, '—'),
        ), file=out)
    in_index = {str(t.get('id')) for t in trips}
    for entry in manifest['entries']:
        if entry['trip_id'] not in in_index:
            print('{}  {}  no manifesto, mas fora do índice (use remover)'.format(
                entry['trip_id'], state_label(entry, current)), file=out)
    return 0


def cmd_adicionar(args, paths, out, now) -> int:
    trip = find_trip(load_trips(paths['indice']), args.id)
    manifest = load_manifest(paths['manifest'])
    cameras = args.cameras if args.cameras is not None else cameras_with_video(trip)
    if not cameras:
        raise CliError('A entrada {} não tem vídeo para compartilhar.'.format(args.id))
    expires_at = None
    if args.visibilidade == 'private':
        if args.valido is not None:
            raise CliError(EXPIRY_OPEN_ONLY + '.')
    else:
        expires_at = expiry_from(parse_validity(args.valido if args.valido is not None else DEFAULT_VALIDITY), now())
    entry = add_entry(manifest, trip, args.visibilidade, cameras, title=args.titulo, expires_at=expires_at)
    save_manifest(paths['manifest'], manifest)
    print('Adicionada {} ({}; câmeras: {}). Código do link: {}'.format(
        args.id, VISIBILITY_LABELS[entry['visibility']],
        ', '.join(CAMERA_LABELS[c] for c in entry['cameras']), entry['share_id']), file=out)
    print_share_details(entry, paths, out)
    return 0


def cmd_alterar(args, paths, out, now) -> int:
    if (args.visibilidade is None and args.cameras is None and args.titulo is None
            and args.valido is None and not args.novo_link):
        raise CliError('Nada a alterar: informe --aberta, --privada, --cameras, --titulo, --valido ou --novo-link.')
    trip = find_trip(load_trips(paths['indice']), args.id)
    manifest = load_manifest(paths['manifest'])
    if not find_entry(manifest, args.id):
        raise CliError('Viagem {} não está no compartilhamento.'.format(args.id))
    current = find_entry(manifest, args.id)
    before = current['share_id']
    becomes_open = (args.visibilidade or current['visibility']) == 'open'
    if args.valido is not None:
        if not becomes_open:
            raise CliError(EXPIRY_OPEN_ONLY + '.')
        expires_at = expiry_from(parse_validity(args.valido), now())
    elif args.visibilidade == 'open' and current['visibility'] != 'open':
        expires_at = expiry_from(parse_validity(DEFAULT_VALIDITY), now())
    else:
        expires_at = KEEP
    entry = update_entry(manifest, trip, visibility=args.visibilidade, cameras=args.cameras, title=args.titulo,
                         expires_at=expires_at, new_link=args.novo_link)
    save_manifest(paths['manifest'], manifest)
    print('Alterada {} ({}; câmeras: {}).'.format(
        args.id, VISIBILITY_LABELS[entry['visibility']],
        ', '.join(CAMERA_LABELS[c] for c in entry['cameras'])), file=out)
    if entry['share_id'] != before:
        print('O link antigo deixa de funcionar.', file=out)
        print('Novo código do link: {}'.format(entry['share_id']), file=out)
    print_share_details(entry, paths, out)
    return 0


def cmd_remover(args, paths, out) -> int:
    manifest = load_manifest(paths['manifest'])
    if not find_entry(manifest, args.id):
        raise CliError('Viagem {} não está no compartilhamento.'.format(args.id))
    remove_entry(manifest, args.id)
    save_manifest(paths['manifest'], manifest)
    print('Removida {}. O que já foi publicado só some na próxima publicação.'.format(args.id), file=out)
    return 0


def cmd_preparar(args, paths, out, transcoder) -> int:
    trips = load_trips(paths['indice'])
    manifest = load_manifest(paths['manifest'])
    pairs = resolve_entries(manifest, trips)
    desired = build_staging(pairs, ROOT, paths['staging'], paths['cache'], transcoder=transcoder)
    plan = plan_publish(desired, manifest.get('published', {}))
    print(format_plan(plan, desired), file=out)
    print('Pasta preparada em {}'.format(paths['staging']), file=out)
    return 0


def cmd_visualizar(args, paths, out) -> int:
    if not paths['staging'].is_dir():
        raise CliError('Rode "preparar" antes de visualizar.')
    if not 1 <= args.porta <= 65535:
        raise CliError('Porta inválida: {}.'.format(args.porta))
    build_shell(ROOT / 'web', paths['shell'])
    print('Visualização em http://127.0.0.1:{}/ (Ctrl+C para parar)'.format(args.porta), file=out)
    if args.sem_login:
        print('Simulando visitante sem login: /p/ responde 403.', file=out)
    out.flush()
    try:
        preview.serve(paths['shell'], paths['staging'], args.porta, logged_in=not args.sem_login)
    except OSError as exc:
        raise CliError('Não foi possível iniciar o servidor na porta {}: {}'.format(args.porta, exc))
    return 0


def wrangler_command() -> List[str]:
    """The wrangler invocation: env WRANGLER, else wrangler on the PATH, else npx."""
    env = os.environ.get('WRANGLER')
    if env:
        return shlex.split(env)
    if shutil.which('wrangler'):
        return ['wrangler']
    return ['npx', '--yes', 'wrangler@4']


def run_command(cmd: List[str], cwd: Path) -> int:
    """Run cmd in cwd with inherited stdout/stderr and return its exit code."""
    try:
        return subprocess.call(cmd, cwd=str(cwd))
    except OSError as exc:
        raise CliError('Não foi possível executar {}: {}'.format(cmd[0], exc))


def cmd_implantar(args, paths, out, runner) -> int:
    try:
        config = load_config(paths['config'])
        build_shell(ROOT / 'web', paths['shell'])
        assets_dir = os.path.relpath(str(paths['shell']), str(RENDERED_PATH.parent))
        text = render_wrangler(TEMPLATE_PATH.read_text(encoding='utf-8'), config, assets_dir)
    except ConfigError as exc:
        raise CliError(str(exc))
    RENDERED_PATH.parent.mkdir(parents=True, exist_ok=True)
    RENDERED_PATH.write_text(text, encoding='utf-8')
    cmd = wrangler_command() + ['deploy', '--config', str(RENDERED_PATH)]
    if args.simular:
        cmd.append('--dry-run')
    out.flush()
    code = runner(cmd, RENDERED_PATH.parent)
    if code != 0:
        raise CliError('wrangler terminou com código {}.'.format(code))
    if args.simular:
        print('Simulação do wrangler concluída (nada foi implantado).', file=out)
    else:
        print('Worker implantado em https://{}/'.format(config['hostname']), file=out)
    return 0


YES_ANSWERS = ('s', 'sim', 'y', 'yes')


def cmd_publicar(args, paths, out, transcoder, runner, ask, now) -> int:
    try:
        config = load_config(paths['config'])
    except ConfigError as exc:
        raise CliError(str(exc))
    trips = load_trips(paths['indice'])
    manifest = load_manifest(paths['manifest'])
    # Expired entries stay in the manifest but are left out of the staging, so their objects are deleted.
    expired = [e['trip_id'] for e in manifest['entries'] if is_expired(e, now())]
    live = dict(manifest, entries=[e for e in manifest['entries'] if e['trip_id'] not in expired])
    pairs = resolve_entries(live, trips)
    desired = build_staging(pairs, ROOT, paths['staging'], paths['cache'], transcoder=transcoder)
    plan = plan_publish(desired, manifest.get('published', {}))
    print(format_plan(plan, desired), file=out)
    if expired:
        print('Expirada(s), tirada(s) do site: {}'.format(', '.join(expired)), file=out)
    if args.simular:
        print('Simulação: nada foi enviado.', file=out)
        return 0
    if not plan['upload'] and not plan['delete']:
        print('Nada a publicar.', file=out)
        return 0
    if not args.sim:
        out.flush()
        try:
            answer = ask('Publicar no bucket {}? [s/N] '.format(config['bucket']))
        except EOFError:
            answer = ''
        if answer.strip().lower() not in YES_ANSWERS:
            print('Nada foi publicado.', file=out)
            return 0
    try:
        operations = order_operations(plan)
        out.flush()
        done = publish(operations, desired, manifest, lambda: save_manifest(paths['manifest'], manifest),
                       config, runner)
    except PublishError as exc:
        raise CliError(str(exc))
    print('Enviado(s): {}; removido(s): {}.'.format(done['uploaded'], done['deleted']), file=out)
    print('Confira o site com: python3 -m src.sharing.share conferir', file=out)
    return 0


def cmd_conferir(args, paths, out, fetch, now) -> int:
    try:
        config = load_config(paths['config'])
    except ConfigError as exc:
        raise CliError(str(exc))
    manifest = load_manifest(paths['manifest'])
    published = manifest.get('published', {})
    expired_keys = set()
    for entry in manifest['entries']:
        if entry['visibility'] == 'open' and is_expired(entry, now()):
            expired_keys.add(data_key(entry))
            expired_keys.update(video_key(entry, camera) for camera in entry['cameras'])
    expired_keys = frozenset(k for k in published if k in expired_keys)
    # What the site must echo in X-Link-Expires-At for each published open document that is still live.
    expected_expiry = {}
    for entry in manifest['entries']:
        key = data_key(entry)
        if entry['visibility'] == 'open' and key in published and key not in expired_keys:
            expected_expiry[key] = entry.get('expires_at')
    results = check.run_checks(config['hostname'], published, fetch, expired_keys=expired_keys,
                               expected_expiry=expected_expiry)
    failed = 0
    for ok, description, detail in results:
        if ok:
            print('OK      {}'.format(description), file=out)
        else:
            failed += 1
            print('FALHOU  {}: {}'.format(description, detail), file=out)
    if failed:
        print('{} verificação(ões) falharam.'.format(failed), file=out)
        return 1
    print('Tudo certo.', file=out)
    return 0


def describe_os_error(exc: OSError) -> str:
    name = getattr(exc, 'filename', None)
    if isinstance(exc, FileNotFoundError) and name in ('ffmpeg', 'ffprobe'):
        return '{} não encontrado: instale o FFmpeg (ffmpeg e ffprobe) e tente de novo.'.format(name)
    return 'Erro de arquivo: {}'.format(exc)


def main(argv: Optional[List[str]] = None, out=sys.stdout, err=sys.stderr, transcoder=ensure_transcoded,
         runner: Callable[[List[str], Path], int] = run_command, ask=input,
         fetch=check.http_fetch, now: Optional[Callable[[], datetime]] = None) -> int:
    if now is None:
        def now() -> datetime:
            return datetime.now(timezone.utc)
    parser = build_parser()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else (0 if code is None else 2)
    if args.comando is None:
        parser.print_usage(err)
        print('erro: informe um comando (listar, adicionar, alterar, remover, preparar, visualizar, implantar, publicar, conferir)', file=err)
        return 2

    # Absolute: rclone runs with cwd=ROOT, so the staged file paths must not depend on the caller's cwd.
    pasta = Path(args.pasta).resolve() if args.pasta else ROOT / 'working_data' / 'share'
    paths = {
        'indice': Path(args.indice) if args.indice else ROOT / 'data' / 'trips.json',
        'manifest': pasta / 'manifest.json',
        'staging': pasta / 'staging',
        'cache': pasta / 'cache',
        'shell': pasta / 'shell',
        'config': pasta / 'config.json',
    }
    try:
        if args.comando == 'listar':
            return cmd_listar(args, paths, out, now)
        if args.comando == 'adicionar':
            return cmd_adicionar(args, paths, out, now)
        if args.comando == 'alterar':
            return cmd_alterar(args, paths, out, now)
        if args.comando == 'remover':
            return cmd_remover(args, paths, out)
        if args.comando == 'visualizar':
            return cmd_visualizar(args, paths, out)
        if args.comando == 'implantar':
            return cmd_implantar(args, paths, out, runner)
        if args.comando == 'publicar':
            return cmd_publicar(args, paths, out, transcoder, runner, ask, now)
        if args.comando == 'conferir':
            return cmd_conferir(args, paths, out, fetch, now)
        return cmd_preparar(args, paths, out, transcoder)
    except (CliError, ManifestError, StagingError, TranscodeError) as exc:
        print('Erro: {}'.format(exc), file=err)
        return 2
    except OSError as exc:
        print('Erro: {}'.format(describe_os_error(exc)), file=err)
        return 2


if __name__ == '__main__':
    sys.exit(main())
