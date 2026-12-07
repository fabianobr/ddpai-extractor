#!/usr/bin/env python3
"""Discover dashcam trips and run the existing database builder."""
import argparse
from datetime import date, datetime, timedelta, timezone
import glob
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from src.extraction import build_database as builder
from src.extraction import trajectory as traj

ROOT = Path(__file__).resolve().parents[2]
GPS_DIR = 'DCIM/203gps/tar'
TRAJECTORY_DIR = 'DCIM/205trajectory'


class IndexUnreadable(Exception):
    """data/trips.json exists but cannot be parsed as a trip index."""


def _remember(unreadable, errors):
    for path, _ in errors:
        if unreadable is not None and path not in unreadable:
            unreadable.append(path)


def group_points(group, unreadable=None):
    """GPS points of every archive in a group; unreadable archives are added to `unreadable`."""
    points = []
    for path in group:
        errors = []
        points.extend(builder.extract_gps_from_tar(path, errors=errors))
        _remember(unreadable, errors)
    return points


def choose_groups(groups, day, zone=None, unreadable=None):
    """Keep complete trips overlapping the local day, using GPS UTC when available."""
    selected = []
    for group in groups:
        start, end = local_trip_bounds(group, zone, unreadable=unreadable)
        if start.date() <= day <= end.date():
            selected.append(group)
    return selected


def local_trip_bounds(group, zone=None, points=None, unreadable=None):
    if points is None:
        points = group_points(group, unreadable)
    timestamps = [point['timestamp'] for point in points if isinstance(point.get('timestamp'), datetime)]
    if timestamps:
        return tuple(stamp.replace(tzinfo=timezone.utc).astimezone(zone) for stamp in (min(timestamps), max(timestamps)))
    start, _ = builder.parse_tar_filename(group[0])
    end, duration = builder.parse_tar_filename(group[-1])
    return (start.replace(tzinfo=timezone.utc).astimezone(zone),
            (end + timedelta(seconds=duration)).replace(tzinfo=timezone.utc).astimezone(zone))


def discover_groups(files, day, zone=None):
    """Trip groups of the local day plus every archive that could not be read.

    Returns (groups, parking_files, unreadable). Unreadable archives are classified as
    parked by the builder, but are reported separately so they are never dropped silently.
    """
    unreadable = []
    groups, _, parking = builder.detect_trip_groups(files, unreadable=unreadable)
    groups = choose_groups(groups, day, zone, unreadable=unreadable)
    return groups, parking, unreadable


def warn_unreadable(paths, out=None):
    paths = list(dict.fromkeys(paths))
    if not paths:
        return
    out = out or sys.stderr
    print("AVISO: {} arquivo(s) GPS ilegível(is) ou truncado(s). Eles NÃO são arquivos 'parados': "
          "o que deu para ler foi aproveitado e o resto se perdeu, então pode haver viagem ou pontos faltando. "
          "Verifique o cartão/arquivos:".format(len(paths)), file=out)
    for path in paths:
        print('  - {}'.format(path), file=out)


def parse_selection(value, count):
    if value.strip().lower() in ('t', 'todas', 'todos'):
        return list(range(count))
    try:
        indices = sorted(set(int(part.strip()) - 1 for part in value.split(',')))
    except ValueError:
        raise ValueError('Digite números separados por vírgulas ou T.')
    if not indices or any(index < 0 or index >= count for index in indices):
        raise ValueError('Seleção fora da lista.')
    return indices


def find_disks():
    roots = glob.glob('/run/media/*/*') + glob.glob('/media/*/*') + glob.glob('/Volumes/*')
    return sorted(set(Path(root) for root in roots
                      if any((Path(root) / folder).is_dir() for folder in (GPS_DIR, TRAJECTORY_DIR))))


def choose_source(disk, requested):
    """'trajeto' or 'gps'. `auto` prefers the camera trajectory tracks when the disk has them.

    An explicitly requested source must have its folder on the disk, otherwise ValueError.
    """
    disk = Path(disk)
    folders = {'trajeto': disk / TRAJECTORY_DIR, 'gps': disk / GPS_DIR}
    if requested == 'auto':
        return 'trajeto' if folders['trajeto'].is_dir() else 'gps'
    if requested not in folders:
        raise ValueError('Fonte desconhecida: {}'.format(requested))
    if not folders[requested].is_dir():
        raise ValueError('O disco não tem a pasta {} exigida pela fonte "{}".'.format(folders[requested], requested))
    return requested


def trajectory_bounds(group, zone=None):
    """Local (start, end) of a group of trajectories, from the UTC time of its first and last point."""
    points = traj.trip_points(group)
    return tuple(points[i]['timestamp'].replace(tzinfo=timezone.utc).astimezone(zone) for i in (0, -1))


def discover_trajectory_trips(root, day, zone=None):
    """Trajectory trips overlapping the local day plus every segment that could not be read.

    Returns (trips, unreadable): trips are lists of Trajectory (start or end date == day,
    like `choose_groups`); unreadable are the paths of segments that failed to parse.
    """
    errors = []
    trips = []
    for group in traj.group_trajectories(traj.load_trajectories(str(root), errors=errors)):
        start, end = trajectory_bounds(group, zone)
        if start.date() <= day <= end.date():
            trips.append(group)
    unreadable = []
    _remember(unreadable, errors)
    return trips, unreadable


def discover_trajectory_entries(root, day, rear_dir, front_dir, zone=None):
    """Archive entries (trips, stops with video, video without GPS) of the local day.

    Returns (entries, folders, unreadable): ``traj.Entry`` items whose local start or end date is
    ``day``; every trajectory folder of the card (the builder needs all of them so that a stop never
    takes a video of another trip); paths of segments that failed to parse.
    """
    errors = []
    trajectories = traj.load_trajectories(str(root), errors=errors)
    entries = []
    for entry in traj.plan_entries(trajectories, str(rear_dir), str(front_dir)):
        start, end = entry_bounds(entry, zone)
        if start.date() <= day <= end.date():
            entries.append(entry)
    unreadable = []
    _remember(unreadable, errors)
    return entries, [t.folder for t in trajectories], unreadable


def entry_bounds(entry, zone=None):
    """Local (start, end) of an entry, from the UTC time of its first and last point."""
    return tuple(entry.points[i]['timestamp'].replace(tzinfo=timezone.utc).astimezone(zone) for i in (0, -1))


def entry_video_label(entry):
    """'com vídeo', 'só dianteira', 'só traseira' or 'sem vídeo' from the entry's planned videos."""
    if entry.front and entry.rear:
        return 'com vídeo'
    if entry.front:
        return 'só dianteira'
    return 'só traseira' if entry.rear else 'sem vídeo'


ENTRY_KIND_LABELS = {'trip': 'viagem', 'stop': 'parada', 'video': 'vídeo sem GPS'}


def warn_unreadable_trajectories(paths, out=None):
    paths = list(dict.fromkeys(paths))
    if not paths:
        return
    out = out or sys.stderr
    print("AVISO: {} segmento(s) de trajetória ilegível(is) ou truncado(s). O que deu para ler foi "
          "aproveitado e o resto se perdeu, então pode haver pontos faltando. "
          "Verifique o cartão/arquivos:".format(len(paths)), file=out)
    for path in paths:
        print('  - {}'.format(path), file=out)


def trajectory_video_label(group, rear_dir, front_dir):
    """What the footage of the disk covers for a trip: 'com vídeo' (both cameras), 'só dianteira',
    'só traseira' or 'sem vídeo' (camera-clock window of the trip, like the builder)."""
    points = traj.trip_points(group)
    # One offset for the whole trip, as build_from_trajectory does (it may later refine it with
    # the NMEA clock check, so this label is an estimate when the default offset is wrong).
    offset = timedelta(seconds=traj.camera_offset_s(points[0]['timestamp']))
    start_cam, end_cam = points[0]['timestamp'] - offset, points[-1]['timestamp'] - offset
    has_front = bool(traj.select_videos(str(front_dir), start_cam, end_cam))
    has_rear = bool(traj.select_videos(str(rear_dir), start_cam, end_cam))
    if has_front and has_rear:
        return 'com vídeo'
    if has_front:
        return 'só dianteira'
    return 'só traseira' if has_rear else 'sem vídeo'


def load_index(path):
    """Parsed index, None if the file does not exist; IndexUnreadable if it is not a valid index."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise IndexUnreadable('{}: {}'.format(path, exc))
    if not isinstance(data, dict) or not isinstance(data.get('trips'), list):
        raise IndexUnreadable('{}: formato inesperado (esperado objeto com lista "trips")'.format(path))
    return data


def merge_index(old, new):
    """Trips of `new` replace same-id trips of `old`; all others are kept, ordered by id (UTC start)."""
    if old is None:
        merged = dict(new)
    else:
        merged = dict(new)
        merged.update({key: value for key, value in old.items() if key not in ('trips', 'generated_at')})
    by_id = {t['id']: t for t in (old or {}).get('trips', [])}
    by_id.update({t['id']: t for t in new['trips']})
    merged['trips'] = [by_id[key] for key in sorted(by_id)]
    return merged


def _parse_utc(value):
    """Naive UTC datetime of an ISO timestamp (optional fraction / 'Z' / offset), None if unusable."""
    if not isinstance(value, str):
        return None
    match = re.match(r'^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$', value.strip())
    if not match:
        return None
    try:
        moment = datetime.strptime(match.group(1) + ' ' + match.group(2), '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return None
    if match.group(3):
        moment += timedelta(microseconds=int(match.group(3)[:6].ljust(6, '0')))
    zone = match.group(4)
    if zone and zone != 'Z':
        sign = -1 if zone[0] == '-' else 1
        digits = zone[1:].replace(':', '')
        moment -= sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return moment


def _trip_window(trip):
    """(start, end) naive UTC of a trip from start_timestamp + duration_min, None if unknown."""
    start = _parse_utc(trip.get('start_timestamp'))
    minutes = trip.get('duration_min')
    if start is None or isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes < 0:
        return None
    return start, start + timedelta(minutes=minutes)


def _cameras(trip):
    """How many cameras of a trip have merged video."""
    return sum(1 for key in ('video_front', 'video_rear') if trip.get(key))


def _is_drive(trip):
    return trip.get('kind', 'trip') == 'trip'


def _comparable(trip_a, trip_b):
    """Drives are only duplicates of drives; stop/video entries only of stop/video entries."""
    return _is_drive(trip_a) == _is_drive(trip_b)


def _overlaps(trip_a, trip_b):
    a, b = _trip_window(trip_a), _trip_window(trip_b)
    return a is not None and b is not None and a[0] < b[1] and b[0] < a[1]


def resolve_overlaps(old, new):
    """``(superseded_old, rejected_new)``: which old trips the new ones replace and which new ones are dropped.

    Video comes first. Same id: a new copy without any video never replaces an old one with video
    (the camera overwrote the footage since). Other ids with overlapping windows (the same drive
    from another GPS source, or the same stop/footage under another id): an old entry is replaced
    only if every new entry overlapping it has video for at least as many cameras; otherwise it
    stays and the overlapping new entries with fewer cameras are dropped. Drives are only compared
    with drives, and stop/video entries only with stop/video entries (``kind``). Entries without
    a usable window never overlap; touching windows do not overlap either.
    """
    old_trips = (old or {}).get('trips', [])
    old_by_id = {t['id']: t for t in old_trips}
    new_ids = {t['id'] for t in new['trips']}
    rejected = [n for n in new['trips']
                if n['id'] in old_by_id and _cameras(n) == 0 and _cameras(old_by_id[n['id']]) > 0]
    candidates = [t for t in old_trips if t['id'] not in new_ids]
    superseded = []
    for o in candidates:
        overlapping = [n for n in new['trips'] if _comparable(o, n) and _overlaps(o, n)]
        if overlapping and all(_cameras(n) >= _cameras(o) for n in overlapping):
            superseded.append(o)
    superseded_ids = {t['id'] for t in superseded}
    kept_old = [o for o in candidates if o['id'] not in superseded_ids]
    rejected += [n for n in new['trips'] if n not in rejected
                 and any(_comparable(o, n) and _overlaps(o, n) and _cameras(o) > _cameras(n) for o in kept_old)]
    return superseded, rejected


def superseded_trips(old, new):
    """Trips of `old` replaced by trips of `new` (see resolve_overlaps)."""
    return resolve_overlaps(old, new)[0]


def _describe_superseded(trips):
    parts = []
    for old_trip in trips:
        videos = [old_trip[key] for key in ('video_front', 'video_rear') if old_trip.get(key)]
        parts.append('{} ({})'.format(old_trip['id'], ', '.join(videos) if videos else 'sem vídeo'))
    return '; '.join(parts)


_MARKER = re.compile(r'^' + re.escape(builder.REPORT_TRIP_MARKER) + r'(\S+)\s*$')
_SECTION = re.compile(r'^(REAR|FRONT) CAMERA - Merging \d+ videos:')


def _split_report(text, trip_ids):
    """(header_lines, {trip_id: block_lines}) or None when sections cannot be tied to trips.

    Reports written by the current builder tag each trip with a `TRIP: <id>` line. Older reports
    (no tags) carry two sections per trip in index order, which is how refresh_video_sync reads them.
    """
    lines = text.splitlines()
    marks = [i for i, line in enumerate(lines) if _MARKER.match(line)]
    if marks:
        blocks = {}
        for n, start in enumerate(marks):
            end = marks[n + 1] if n + 1 < len(marks) else len(lines)
            blocks[_MARKER.match(lines[start]).group(1)] = lines[start:end]
        return lines[:marks[0]], blocks
    firsts = [i for i, line in enumerate(lines) if _SECTION.match(line)]
    if not firsts:
        # Header only: the trips in this import have no video, so they have no block.
        return lines, {}
    kinds = [_SECTION.match(lines[i]).group(1) for i in firsts]
    if len(firsts) != 2 * len(trip_ids) or kinds != ['REAR', 'FRONT'] * len(trip_ids):
        return None
    starts = []
    for i in firsts:
        start = i - 1 if i >= 1 and set(lines[i - 1]) == {'='} else i
        starts.append(start - 1 if start >= 1 and lines[start - 1] == '' else start)
    starts.append(len(lines))
    blocks = {}
    for n, trip_id in enumerate(trip_ids):
        blocks[trip_id] = [builder.report_trip_marker(trip_id)] + lines[starts[2 * n]:starts[2 * n + 2]]
    return lines[:starts[0]], blocks


def merge_reports(old_text, old_ids, new_text, new_ids, merged_ids, old_video_ids=()):
    """Merge two merge reports so sections follow the merged index order; None if impossible.

    ``old_video_ids`` are the old trips that have merged video: an old report without any section
    cannot describe them, so it is refused instead of silently dropping their sections.
    """
    old = _split_report(old_text, old_ids)
    new = _split_report(new_text, new_ids)
    if old is None or new is None:
        return None
    if not old[1] and old_video_ids:
        return None
    blocks = dict(old[1])
    blocks.update(new[1])
    lines = list(new[0])
    for trip_id in merged_ids:
        lines.extend(blocks.get(trip_id, []))
    return '\n'.join(lines)


def _atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=str(path.parent), delete=False) as temp:
        try:
            temp.write(text)
            temp.flush()
            os.fsync(temp.fileno())
        except Exception:
            os.unlink(temp.name)
            raise
    os.replace(temp.name, str(path))


def _backup(path, backup_dir, prefix, stamp):
    backup = Path(backup_dir) / '{}-{}{}'.format(prefix, stamp, Path(path).suffix)
    Path(backup_dir).mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(path), str(backup))
    return backup


def import_trips(paths, rear, front, root=ROOT, runner=subprocess.call, replace_unreadable_index=False, notify=print,
                 source='gps', nmea_dir=None, ids=None):
    """Build the given GPS archives (or trajectory folders) and MERGE the result into root/data (never replace it).

    With source='trajeto', `paths` are trajectory folders and `nmea_dir` (optional) holds the NMEA
    archives used to check the trajectory clock; `ids` (optional) are the entries to build.
    """
    root = Path(root)
    index_path = root / 'data/trips.json'
    report_path = root / 'data/merge_report.txt'
    try:
        old = load_index(index_path)
    except IndexUnreadable as exc:
        if not replace_unreadable_index:
            notify('ERRO: índice existente ilegível, nada foi alterado: {}\n'
                   'Corrija/restaure o arquivo ou repita com --substituir-indice-ilegivel '
                   '(uma cópia dele será guardada em working_data/backups).'.format(exc))
            return 2
        notify('AVISO: índice ilegível será substituído (cópia guardada): {}'.format(exc))
        old = None
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup_dir = root / 'working_data/backups'
    if index_path.exists():
        notify('Índice anterior salvo em {}'.format(_backup(index_path, backup_dir, 'trips', stamp)))
    if report_path.exists():
        _backup(report_path, backup_dir, 'merge_report', stamp)
    with tempfile.TemporaryDirectory(prefix='ddpai-import-') as tmp:
        tar_dir = os.path.join(tmp, 'traj' if source == 'trajeto' else 'tar')
        out_dir = os.path.join(tmp, 'out')
        os.makedirs(tar_dir)
        os.makedirs(os.path.join(out_dir, 'data'))
        # The builder rewrites data/ from scratch; keep that in a scratch dir and merge afterwards,
        # while the merged videos still land in the real merged_videos/ through a link.
        (root / 'merged_videos').mkdir(exist_ok=True)
        os.symlink(str(root / 'merged_videos'), os.path.join(out_dir, 'merged_videos'))
        for path in paths:
            os.symlink(os.path.abspath(path), os.path.join(tar_dir, os.path.basename(path)))
        if source == 'trajeto' and ids:
            notify('Gerando GPS e vídeos para {} entrada(s)...'.format(len(ids)))
        else:
            notify('Gerando GPS e vídeos para {} {}...'.format(len(paths), 'trajeto(s)' if source == 'trajeto' else 'arquivo(s)'))
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        if source == 'trajeto':
            command = [sys.executable, '-m', 'src.extraction.build_from_trajectory', tar_dir,
                       str(nmea_dir) if nmea_dir else '-', str(rear), str(front), out_dir]
            if ids:
                command += ['--ids', ','.join(ids)]
        else:
            command = [str(root / 'build.sh'), tar_dir, str(rear), str(front), out_dir]
        rc = runner(command, cwd=str(root), env=env)
        if rc:
            return rc
        try:
            new = load_index(os.path.join(out_dir, 'data/trips.json'))
        except IndexUnreadable as exc:
            new = None
            notify('ERRO: a geração não produziu um índice válido: {}'.format(exc))
        if new is None:
            return 1
        new_report_ids = [t['id'] for t in new['trips']]
        superseded, rejected = resolve_overlaps(old, new)
        if rejected:
            rejected_ids = {t['id'] for t in rejected}
            superseded_ids = {t['id'] for t in superseded}
            kept = sorted({o['id'] for o in old['trips'] if o['id'] not in superseded_ids
                           for n in rejected if o['id'] == n['id'] or (_comparable(o, n) and _overlaps(o, n))})
            new = dict(new, trips=[t for t in new['trips'] if t['id'] not in rejected_ids])
            notify('AVISO: {} viagem(ns) desta importação não entrou(aram) no índice: o mesmo período já está lá '
                   'com vídeo de mais câmeras (provavelmente o mesmo trajeto, antes de a câmera sobrescrever as '
                   'gravações): {}. Viagens mantidas: {}. Vídeos gerados para as descartadas continuam no disco '
                   '(fora do índice); apague-os se não precisar.'
                   .format(len(rejected), _describe_superseded(rejected), ', '.join(kept)))
        old_by_id = {t['id']: t for t in (old or {}).get('trips', [])}
        lost = [old_by_id[t['id']]['video_' + camera] for t in new['trips'] if t['id'] in old_by_id
                for camera in ('front', 'rear') if old_by_id[t['id']].get('video_' + camera) and not t.get('video_' + camera)]
        if lost:
            notify('AVISO: a nova versão de viagem(ns) já importada(s) não tem vídeo de uma câmera que a anterior '
                   'tinha. Esses arquivos continuam no disco, fora do índice: {}.'.format(', '.join(lost)))
        if superseded:
            dropped = {t['id'] for t in superseded}
            merged = merge_index(dict(old, trips=[t for t in old['trips'] if t['id'] not in dropped]), new)
            notify('AVISO: {} viagem(ns) anterior(es) com o mesmo período foi(ram) substituída(s) por esta importação '
                   '(provavelmente o mesmo trajeto vindo de outra fonte de GPS): {}. Os arquivos de vídeo antigos '
                   'NÃO foram apagados; apague-os se não precisar mais. O índice anterior está em working_data/backups.'
                   .format(len(superseded), _describe_superseded(superseded)))
        else:
            merged = merge_index(old, new)
        new_report_path = os.path.join(out_dir, 'data/merge_report.txt')
        new_report = Path(new_report_path).read_text(encoding='utf-8') if os.path.exists(new_report_path) else ''
        report_text = new_report
        if old is not None and old['trips']:
            if not report_path.exists():
                merged_report = None
            else:
                merged_report = merge_reports(report_path.read_text(encoding='utf-8'), [t['id'] for t in old['trips']],
                                              new_report, new_report_ids, [t['id'] for t in merged['trips']],
                                              old_video_ids=[t['id'] for t in old['trips'] if _cameras(t)])
            if merged_report is None:
                notify('AVISO: relatório de junção anterior ausente ou sem como associar suas seções às viagens; '
                       'o novo relatório cobre só esta importação (o anterior está em working_data/backups). '
                       'tools/refresh_video_sync.py recusará o índice até o relatório ser restaurado.')
            else:
                report_text = merged_report
        _atomic_write(report_path, report_text)
        _atomic_write(index_path, json.dumps(merged))
        notify('Índice mesclado: {} viagem(ns) no total ({} desta importação).'.format(len(merged['trips']), len(new['trips'])))
    return 0


def main():
    parser = argparse.ArgumentParser(description='Seleciona e processa viagens de um disco DDPAI.')
    parser.add_argument('--disco', help='Caminho do disco, se a detecção automática não funcionar')
    parser.add_argument('--data', help='Data local no formato AAAA-MM-DD (padrão: ontem)')
    parser.add_argument('--todas', action='store_true', help='Processa todas as viagens encontradas sem perguntar')
    parser.add_argument('--substituir-indice-ilegivel', action='store_true',
                        help='Se data/trips.json existir mas estiver corrompido, guarda uma cópia e começa um índice novo')
    parser.add_argument('--fonte', choices=('auto', 'trajeto', 'gps'), default='auto',
                        help='Origem do GPS: trajetória da câmera, arquivos NMEA (.git) ou auto (trajetória se existir)')
    args = parser.parse_args()
    try:
        day = datetime.strptime(args.data, '%Y-%m-%d').date() if args.data else date.today() - timedelta(days=1)
    except ValueError:
        parser.error('Data inválida; use AAAA-MM-DD.')
    disks = [Path(args.disco)] if args.disco else find_disks()
    if not disks:
        parser.error('Nenhum disco DDPAI encontrado. Conecte-o ou use --disco CAMINHO.')
    if len(disks) > 1:
        print('Discos encontrados:')
        for i, disk in enumerate(disks, 1):
            print('  {}. {}'.format(i, disk))
        try:
            disk_number = int(input('Escolha o disco: '))
            if disk_number < 1 or disk_number > len(disks):
                raise ValueError('Disco inválido')
            disk = disks[disk_number - 1]
        except (ValueError, IndexError):
            parser.error('Disco inválido.')
    else:
        disk = disks[0]
    try:
        source = choose_source(disk, args.fonte)
    except ValueError as exc:
        parser.error(str(exc))
    gps = disk / GPS_DIR
    trajectories = disk / TRAJECTORY_DIR
    rear = disk / 'DCIM/200video/rear'
    front = disk / 'DCIM/200video/front'
    source_dir = trajectories if source == 'trajeto' else gps
    if not all(path.is_dir() for path in (source_dir, rear, front)):
        parser.error('Disco incompleto: são necessárias as pastas de GPS ({}), vídeo traseiro e dianteiro.'.format(
            'trajetória' if source == 'trajeto' else 'NMEA'))
    try:
        load_index(ROOT / 'data/trips.json')
    except IndexUnreadable as exc:
        if not args.substituir_indice_ilegivel:
            print('ERRO: índice existente ilegível, nada foi alterado: {}\n'
                  'Corrija/restaure o arquivo ou use --substituir-indice-ilegivel.'.format(exc), file=sys.stderr)
            return 2
    if source == 'trajeto':
        try:
            traj.camera_offset_s(datetime.now(timezone.utc).replace(tzinfo=None))  # valida DDPAI_CAMERA_UTC_OFFSET_S
        except traj.CameraOffsetError as exc:
            print('ERRO: {}'.format(exc), file=sys.stderr)
            return 2
        print('Disco: {}\nAnalisando trajetórias da câmera para {}...'.format(disk, day), flush=True)
        trips, folders, unreadable = discover_trajectory_entries(str(trajectories), day, rear, front)
        warn_unreadable_trajectories(unreadable)
        if not trips:
            print('Nenhuma viagem detectada para essa data nas trajetórias.')
            if args.fonte == 'auto' and gps.is_dir():
                print('Dica: este disco também tem os arquivos GPS NMEA; tente --fonte gps para usá-los.')
            return 1
        try:
            imported = {t['id']: t.get('kind', 'trip') for t in (load_index(ROOT / 'data/trips.json') or {}).get('trips', [])}
        except IndexUnreadable:
            imported = {}
        # Same id, other kind (e.g. a footage entry named like an NMEA trip): building it would
        # overwrite that entry's merged videos, which share the file names.
        clashing = [entry for entry in trips if entry.id in imported and imported[entry.id] != entry.kind]
        for entry in clashing:
            print('AVISO: {} ({}) não será importada: o índice já tem uma entrada "{}" com o mesmo id, '
                  'e os vídeos dela seriam sobrescritos.'.format(entry.id, ENTRY_KIND_LABELS[entry.kind],
                                                                  ENTRY_KIND_LABELS.get(imported[entry.id], imported[entry.id])))
        trips = [entry for entry in trips if entry not in clashing]
        if not trips:
            return 1
        print('\nViagens detectadas (horário local):')
        for index, entry in enumerate(trips, 1):
            start, end = entry_bounds(entry)
            stats = builder.compute_trip_stats(entry.points)
            kind = '' if entry.kind == 'trip' else ENTRY_KIND_LABELS[entry.kind] + ' | '
            print('  {}. {} → {} | {}{:.1f} km | {}{}'.format(
                index, start.strftime('%d/%m %H:%M'), end.strftime('%d/%m %H:%M'), kind, stats['distance_km'],
                entry_video_label(entry), ' | já no índice' if entry.id in imported else ''))
        print('Observação: trechos parados ou curtos só aparecem (como "parada") quando têm vídeo; '
              '"vídeo sem GPS" é gravação sem trajeto, posicionada no ponto conhecido mais próximo.')
        items = trips
    else:
        files = sorted(str(path) for path in gps.glob('*.git'))
        print('Disco: {}\nAnalisando {} arquivos GPS para {}...'.format(disk, len(files), day), flush=True)
        groups, parking, unreadable = discover_groups(files, day)
        warn_unreadable(unreadable)
        if not groups:
            print('Nenhuma viagem detectada para essa data; {} arquivos foram classificados como parados ou sem GPS{}.'.format(
                len(parking), ' (incluindo {} ilegível(is), veja o aviso acima)'.format(len(set(unreadable))) if unreadable else ''))
            return 1
        print('\nViagens detectadas (horário local):')
        for index, group in enumerate(groups, 1):
            points = group_points(group)
            start, end = local_trip_bounds(group, points=points)
            stats = builder.compute_trip_stats(points)
            print('  {}. {} → {} | {:.1f} km | {} arquivo(s)'.format(index, start.strftime('%d/%m %H:%M'), end.strftime('%d/%m %H:%M'), stats['distance_km'], len(group)))
        print('Observação: arquivos classificados como parados ou sem GPS são excluídos.')
        items = groups
    if args.todas:
        selected = list(range(len(items)))
    else:
        while True:
            choice = input('Escolha números separados por vírgula, T para todas ou Q para sair: ').strip()
            if choice.lower() == 'q':
                return 0
            try:
                selected = parse_selection(choice, len(items))
                break
            except ValueError as exc:
                print(exc)
    if source == 'trajeto':
        return import_trips(folders, rear, front, replace_unreadable_index=args.substituir_indice_ilegivel,
                            source='trajeto', nmea_dir=gps if gps.is_dir() else None,
                            ids=[items[index].id for index in selected])
    paths = [path for index in selected for path in items[index]]
    return import_trips(paths, rear, front, replace_unreadable_index=args.substituir_indice_ilegivel)


if __name__ == '__main__':
    sys.exit(main())
