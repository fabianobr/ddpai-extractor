import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from src.sharing.export import (
    build_private_index,
    data_key,
    entry_document,
    video_key,
)
from src.sharing.transcode import ensure_transcoded

FREE_TIER_BYTES = 10 * 10**9
INDEX_KEY = 'p/index.json'

Pair = Tuple[Dict[str, Any], Dict[str, Any]]


class StagingError(ValueError):
    pass


def resolve_entries(manifest: Dict[str, Any], trips: List[Dict[str, Any]]) -> List[Pair]:
    """Pair each manifest entry with its trip, in manifest order."""
    by_id = {str(trip['id']): trip for trip in trips}
    missing = [e['trip_id'] for e in manifest['entries'] if e['trip_id'] not in by_id]
    if missing:
        raise StagingError(
            'Viagens do manifesto não encontradas no índice: {}'.format(', '.join(missing))
        )
    return [(by_id[e['trip_id']], e) for e in manifest['entries']]


def _json_bytes(document: Dict[str, Any]) -> bytes:
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return text.encode('utf-8')


def _is_inside(path: Path, parent: Path) -> bool:
    """True when path is parent itself or lies under it."""
    path_s = os.path.realpath(str(path))
    parent_s = os.path.realpath(str(parent))
    return path_s == parent_s or path_s.startswith(parent_s.rstrip(os.sep) + os.sep)


def _check_staging_dir(staging_dir: Path, root: Path, cache_dir: Path) -> None:
    # staging_dir is deleted wholesale: never let it be, or contain, anything else we care about.
    for other in (root, cache_dir):
        if _is_inside(other, staging_dir):
            raise StagingError(
                'Diretório de staging inválido (contém {}): {}'.format(other, staging_dir)
            )


def _check_videos(pairs: List[Pair], root: Path) -> Dict[Tuple[str, str], Path]:
    sources = {}  # type: Dict[Tuple[str, str], Path]
    errors = []  # type: List[str]
    for trip, entry in pairs:
        for camera in entry['cameras']:
            rel = trip.get('video_' + camera)
            if not rel:
                errors.append(
                    'viagem {}: câmera {} sem vídeo no índice (reimportada?)'.format(entry['trip_id'], camera)
                )
                continue
            path = root / rel
            if not path.is_file():
                errors.append(
                    'viagem {}: vídeo da câmera {} não encontrado: {}'.format(entry['trip_id'], camera, path)
                )
                continue
            sources[(entry['trip_id'], camera)] = path
    if errors:
        raise StagingError('Vídeos ausentes:\n  ' + '\n  '.join(errors))
    return sources


def _place_video(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(str(src), str(dst))
    except OSError:
        shutil.copy2(str(src), str(dst))


def build_staging(
    pairs: List[Pair],
    root: Path,
    staging_dir: Path,
    cache_dir: Path,
    transcoder: Callable[..., Tuple[Path, str]] = ensure_transcoded,
) -> Dict[str, Dict[str, Any]]:
    """Build the tree to publish under staging_dir and describe it.

    Returns {key: {'path': str, 'digest': str, 'size': int}}. staging_dir is
    replaced wholesale; a failure leaves the previous tree untouched.
    """
    _check_staging_dir(staging_dir, root, cache_dir)
    sources = _check_videos(pairs, root)

    transcoded = {}  # type: Dict[Tuple[str, str], Tuple[Path, str]]
    for trip_camera, src in sources.items():
        transcoded[trip_camera] = transcoder(src, cache_dir)

    tmp_dir = staging_dir.with_name(staging_dir.name + '.tmp')
    if tmp_dir.exists():
        shutil.rmtree(str(tmp_dir))
    desired = {}  # type: Dict[str, Dict[str, Any]]
    try:
        tmp_dir.mkdir(parents=True)

        def write_json(key: str, document: Dict[str, Any]) -> None:
            data = _json_bytes(document)
            target = tmp_dir / key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            desired[key] = {
                'path': str(staging_dir / key),
                'digest': hashlib.sha256(data).hexdigest(),
                'size': len(data),
            }

        for trip, entry in pairs:
            write_json(data_key(entry), entry_document(trip, entry))
            if entry.get('expires_at') is not None:
                desired[data_key(entry)]['expires_at'] = entry['expires_at']
            for camera in entry['cameras']:
                cached, digest = transcoded[(entry['trip_id'], camera)]
                key = video_key(entry, camera)
                _place_video(cached, tmp_dir / key)
                desired[key] = {
                    'path': str(staging_dir / key),
                    'digest': digest,
                    'size': (tmp_dir / key).stat().st_size,
                }
        write_json(INDEX_KEY, build_private_index(pairs))

        if staging_dir.exists():
            shutil.rmtree(str(staging_dir))
        staging_dir.parent.mkdir(parents=True, exist_ok=True)
        os.replace(str(tmp_dir), str(staging_dir))
    except BaseException:
        if tmp_dir.exists():
            shutil.rmtree(str(tmp_dir))
        raise
    return desired


def plan_publish(desired: Dict[str, Dict[str, Any]], published: Dict[str, str]) -> Dict[str, List[str]]:
    upload = sorted(k for k, obj in desired.items() if published.get(k) != obj['digest'])
    delete = sorted(k for k in published if k not in desired)
    unchanged = sorted(k for k, obj in desired.items() if published.get(k) == obj['digest'])
    return {'upload': upload, 'delete': delete, 'unchanged': unchanged}


def _fmt_size(size: float) -> str:
    if size >= 10**9:
        return '{:.2f} GB'.format(size / 10**9)
    if size >= 10**6:
        return '{:.1f} MB'.format(size / 10**6)
    if size >= 10**3:
        return '{:.1f} kB'.format(size / 10**3)
    return '{} B'.format(int(size))


def format_plan(plan: Dict[str, List[str]], desired: Dict[str, Dict[str, Any]]) -> str:
    upload_size = sum(desired[k]['size'] for k in plan['upload'])
    unchanged_size = sum(desired[k]['size'] for k in plan['unchanged'])
    total = sum(obj['size'] for obj in desired.values())
    lines = [
        'Plano de publicação',
        '  Enviar: {} arquivo(s), {}'.format(len(plan['upload']), _fmt_size(upload_size)),
    ]
    lines.extend('    + {}'.format(k) for k in plan['upload'])
    lines.append('  Apagar: {} arquivo(s)'.format(len(plan['delete'])))
    lines.extend('    - {}'.format(k) for k in plan['delete'])
    lines.append('  Sem mudança: {} arquivo(s), {}'.format(len(plan['unchanged']), _fmt_size(unchanged_size)))
    lines.append('  Total publicado: {}'.format(_fmt_size(total)))
    if total > FREE_TIER_BYTES:
        lines.append(
            'ATENÇÃO: o total ({}) está acima dos 10 GB gratuitos do armazenamento.'.format(_fmt_size(total))
        )
    return '\n'.join(lines)
