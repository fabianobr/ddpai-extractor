#!/usr/bin/env python3
"""Manage which trips are shared and prepare the tree to publish (nothing is uploaded here)."""
import argparse
import contextlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.sharing import preview
from src.sharing.manifest import (
    CAMERAS,
    ManifestError,
    add_entry,
    find_entry,
    load_manifest,
    remove_entry,
    save_manifest,
    update_entry,
)
from src.sharing.shell import build_shell
from src.sharing.stage import StagingError, build_staging, format_plan, plan_publish, resolve_entries
from src.sharing.transcode import TranscodeError, ensure_transcoded

ROOT = Path(__file__).resolve().parents[2]

CAMERA_NAMES = {'dianteira': 'front', 'traseira': 'rear'}
CAMERA_LABELS = {'front': 'dianteira', 'rear': 'traseira'}
VISIBILITY_LABELS = {'open': 'aberta', 'private': 'privada'}
DEFAULT_PREVIEW_PORT = 8766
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
        description='Escolhe quais viagens compartilhar e prepara a pasta a publicar (não envia nada).',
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

    p = command('adicionar', 'adiciona uma entrada ao compartilhamento (a visibilidade é obrigatória)')
    p.add_argument('id', metavar='ID')
    add_entry_options(p, required_visibility=True)

    p = command('alterar', 'altera visibilidade, câmeras ou título de uma entrada')
    p.add_argument('id', metavar='ID')
    add_entry_options(p, required_visibility=False)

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
    return parser


def sort_key(trip: Dict[str, Any]) -> str:
    return str(trip.get('id'))


def cmd_listar(args, paths, out) -> int:
    trips = load_trips(paths['indice'])
    manifest = load_manifest(paths['manifest'])
    state = {e['trip_id']: VISIBILITY_LABELS[e['visibility']] for e in manifest['entries']}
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
                entry['trip_id'], VISIBILITY_LABELS[entry['visibility']]), file=out)
    return 0


def cmd_adicionar(args, paths, out) -> int:
    trip = find_trip(load_trips(paths['indice']), args.id)
    manifest = load_manifest(paths['manifest'])
    cameras = args.cameras if args.cameras is not None else cameras_with_video(trip)
    if not cameras:
        raise CliError('A entrada {} não tem vídeo para compartilhar.'.format(args.id))
    entry = add_entry(manifest, trip, args.visibilidade, cameras, title=args.titulo)
    save_manifest(paths['manifest'], manifest)
    print('Adicionada {} ({}; câmeras: {}). Código do link: {}'.format(
        args.id, VISIBILITY_LABELS[entry['visibility']],
        ', '.join(CAMERA_LABELS[c] for c in entry['cameras']), entry['share_id']), file=out)
    return 0


def cmd_alterar(args, paths, out) -> int:
    if args.visibilidade is None and args.cameras is None and args.titulo is None:
        raise CliError('Nada a alterar: informe --aberta, --privada, --cameras ou --titulo.')
    trip = find_trip(load_trips(paths['indice']), args.id)
    manifest = load_manifest(paths['manifest'])
    if not find_entry(manifest, args.id):
        raise CliError('Viagem {} não está no compartilhamento.'.format(args.id))
    before = find_entry(manifest, args.id)['share_id']
    entry = update_entry(manifest, trip, visibility=args.visibilidade, cameras=args.cameras, title=args.titulo)
    save_manifest(paths['manifest'], manifest)
    print('Alterada {} ({}; câmeras: {}).'.format(
        args.id, VISIBILITY_LABELS[entry['visibility']],
        ', '.join(CAMERA_LABELS[c] for c in entry['cameras'])), file=out)
    if entry['share_id'] != before:
        print('O link antigo deixa de funcionar.', file=out)
        print('Novo código do link: {}'.format(entry['share_id']), file=out)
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


def describe_os_error(exc: OSError) -> str:
    name = getattr(exc, 'filename', None)
    if isinstance(exc, FileNotFoundError) and name in ('ffmpeg', 'ffprobe'):
        return '{} não encontrado: instale o FFmpeg (ffmpeg e ffprobe) e tente de novo.'.format(name)
    return 'Erro de arquivo: {}'.format(exc)


def main(argv: Optional[List[str]] = None, out=sys.stdout, err=sys.stderr, transcoder=ensure_transcoded) -> int:
    parser = build_parser()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else (0 if code is None else 2)
    if args.comando is None:
        parser.print_usage(err)
        print('erro: informe um comando (listar, adicionar, alterar, remover, preparar, visualizar)', file=err)
        return 2

    pasta = Path(args.pasta) if args.pasta else ROOT / 'working_data' / 'share'
    paths = {
        'indice': Path(args.indice) if args.indice else ROOT / 'data' / 'trips.json',
        'manifest': pasta / 'manifest.json',
        'staging': pasta / 'staging',
        'cache': pasta / 'cache',
        'shell': pasta / 'shell',
    }
    try:
        if args.comando == 'listar':
            return cmd_listar(args, paths, out)
        if args.comando == 'adicionar':
            return cmd_adicionar(args, paths, out)
        if args.comando == 'alterar':
            return cmd_alterar(args, paths, out)
        if args.comando == 'remover':
            return cmd_remover(args, paths, out)
        if args.comando == 'visualizar':
            return cmd_visualizar(args, paths, out)
        return cmd_preparar(args, paths, out, transcoder)
    except (CliError, ManifestError, StagingError, TranscodeError) as exc:
        print('Erro: {}'.format(exc), file=err)
        return 2
    except OSError as exc:
        print('Erro: {}'.format(describe_os_error(exc)), file=err)
        return 2


if __name__ == '__main__':
    sys.exit(main())
