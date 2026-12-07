import json
import os
import re
import secrets
from pathlib import Path
from typing import List, Optional

CAMERAS = ('front', 'rear')
VISIBILITIES = ('open', 'private')
PREFIX = {'open': 'a', 'private': 'p'}
SHARE_ID_RE = re.compile(r'[A-Za-z0-9_-]{22}')


class ManifestError(ValueError):
    pass


def new_share_id() -> str:
    return secrets.token_urlsafe(16)[:22]


def empty_manifest() -> dict:
    return {'version': 1, 'entries': [], 'published': {}}


def load_manifest(path: Path) -> dict:
    try:
        data = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return empty_manifest()
    try:
        manifest = json.loads(data)
    except json.JSONDecodeError as e:
        raise ManifestError(f'Erro ao ler manifesto em {path}: {e}')
    if not isinstance(manifest, dict) or manifest.get('version') != 1:
        raise ManifestError(f'Erro ao ler manifesto em {path}: versão inválida')
    entries = manifest.setdefault('entries', [])
    if not isinstance(entries, list):
        raise ManifestError(f'Erro ao ler manifesto em {path}: entradas inválidas')
    published = manifest.setdefault('published', {})
    if not isinstance(published, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in published.items()):
        raise ManifestError(f'Erro ao ler manifesto em {path}: publicados inválidos')
    trip_ids = set()
    share_ids = set()
    for entry in entries:
        required_keys = {'trip_id', 'share_id', 'visibility', 'cameras', 'title'}
        if not isinstance(entry, dict) or not required_keys.issubset(entry.keys()):
            raise ManifestError(f'Erro ao ler manifesto em {path}: entrada inválida')
        if not isinstance(entry['trip_id'], str):
            raise ManifestError(f'Erro ao ler manifesto em {path}: trip_id inválido')
        if not isinstance(entry['share_id'], str) or not SHARE_ID_RE.fullmatch(entry['share_id']):
            raise ManifestError(f'Erro ao ler manifesto em {path}: share_id inválido')
        if entry['visibility'] not in VISIBILITIES:
            raise ManifestError(f'Erro ao ler manifesto em {path}: visibilidade inválida')
        if not isinstance(entry['cameras'], list):
            raise ManifestError(f'Erro ao ler manifesto em {path}: câmera inválida')
        for camera in entry['cameras']:
            if camera not in CAMERAS:
                raise ManifestError(f'Erro ao ler manifesto em {path}: câmera inválida')
        if not entry['cameras']:
            raise ManifestError(f'Erro ao ler manifesto em {path}: entrada sem câmera')
        if entry['trip_id'] in trip_ids:
            raise ManifestError(f'Erro ao ler manifesto em {path}: trip_id duplicado')
        if entry['share_id'] in share_ids:
            raise ManifestError(f'Erro ao ler manifesto em {path}: share_id duplicado')
        trip_ids.add(entry['trip_id'])
        share_ids.add(entry['share_id'])
    return manifest


def save_manifest(path: Path, manifest: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + '.tmp')
    try:
        with open(temp_path, 'w', encoding='utf-8') as f:
            json.dump(manifest, f, indent=2, ensure_ascii=False)
        os.replace(temp_path, path)
    except Exception:
        if temp_path.exists():
            temp_path.unlink()
        raise


def find_entry(manifest: dict, trip_id: str) -> Optional[dict]:
    for entry in manifest['entries']:
        if entry['trip_id'] == trip_id:
            return entry
    return None


def add_entry(manifest: dict, trip: dict, visibility: str, cameras: List[str], title: Optional[str] = None) -> dict:
    trip_id = str(trip['id'])
    if find_entry(manifest, trip_id):
        raise ManifestError('Viagem já adicionada')
    if visibility not in VISIBILITIES:
        raise ManifestError('Visibilidade inválida')
    if not cameras:
        raise ManifestError('Escolha pelo menos uma câmera')
    for camera in cameras:
        if camera not in CAMERAS:
            raise ManifestError('Câmera inválida')
        if not trip.get(f'video_{camera}'):
            raise ManifestError('Vídeo ausente para câmera')
    share_id = new_share_id()
    entry = {
        'trip_id': trip_id,
        'share_id': share_id,
        'visibility': visibility,
        'cameras': list(cameras),
        'title': title,
    }
    manifest['entries'].append(entry)
    return entry


def update_entry(manifest: dict, trip: dict, visibility: Optional[str] = None, cameras: Optional[List[str]] = None, title: Optional[str] = None) -> dict:
    trip_id = str(trip['id'])
    entry = find_entry(manifest, trip_id)
    if not entry:
        raise ManifestError('Viagem não encontrada')
    if visibility is not None and visibility not in VISIBILITIES:
        raise ManifestError('Visibilidade inválida')
    if cameras is not None:
        if not cameras:
            raise ManifestError('Escolha pelo menos uma câmera')
        for camera in cameras:
            if camera not in CAMERAS:
                raise ManifestError('Câmera inválida')
            if not trip.get(f'video_{camera}'):
                raise ManifestError('Vídeo ausente para câmera')
    old_visibility = entry['visibility']
    if visibility is not None and visibility != old_visibility:
        entry['share_id'] = new_share_id()
        entry['visibility'] = visibility
    if cameras is not None:
        entry['cameras'] = list(cameras)
    if title is not None:
        entry['title'] = title
    return entry


def remove_entry(manifest: dict, trip_id: str) -> dict:
    entry = find_entry(manifest, trip_id)
    if not entry:
        raise ManifestError('Viagem não encontrada')
    manifest['entries'].remove(entry)
    return manifest
