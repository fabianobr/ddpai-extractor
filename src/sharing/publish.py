"""Upload and delete objects in the R2 bucket with rclone, recording what was published per object.

Only keys that match the object-key allowlist ever reach rclone. The manifest's ``published`` map
({key: digest}) is saved after every operation, so an interrupted run can be resumed by running
publish again. Before uploading a key that is not in the map yet, it is recorded with the empty
digest ``''`` ("upload started, not confirmed"): if the process dies after rclone stored the object,
the key is still known, so a later publish re-uploads it or, once the entry is removed, deletes it.
"""
import os
from typing import Any, Callable, Dict, List, Tuple

from src.sharing.config import ROOT
from src.sharing.manifest import EXPIRES_RE
from src.sharing.preview import KEY_RE
from src.sharing.stage import INDEX_KEY

# rclone flags, verified against the real R2 bucket (rclone 1.60.1):
# - --s3-no-head: after a PUT, rclone would HEAD key?versionId=..., which R2 answers with 501
#   Not Implemented (an ERROR log, success only on retry). Integrity still comes from Content-MD5.
# - `delete` (not `deletefile`): exits 0 when the object does not exist; `deletefile` exits 1 then,
#   which would make a never-uploaded key impossible to clean up.
RCLONE_FILE_NOT_FOUND = 4


class PublishError(Exception):
    """Publishing failed or was refused before touching the bucket."""


def allowed_key(key: str) -> bool:
    return isinstance(key, str) and (key == INDEX_KEY or KEY_RE.fullmatch(key) is not None)


def order_operations(plan: Dict[str, List[str]]) -> List[Tuple[str, str]]:
    """Deletes first, then videos, then entry documents, and the private index last."""
    for key in list(plan['delete']) + list(plan['upload']):
        if not allowed_key(key):
            raise PublishError('Chave fora da lista permitida, nada foi enviado: {!r}'.format(key))
    uploads = sorted(plan['upload'])
    videos = [k for k in uploads if '/v/' in k]
    documents = [k for k in uploads if '/v/' not in k and k != INDEX_KEY]
    operations = [('delete', k) for k in sorted(plan['delete'])]
    operations.extend(('upload', k) for k in videos)
    operations.extend(('upload', k) for k in documents)
    if INDEX_KEY in uploads:
        operations.append(('upload', INDEX_KEY))
    return operations


def remote_path(config: Dict[str, str], key: str) -> str:
    return '{}:{}/{}'.format(config['rclone_remote'], config['bucket'], key)


def rclone_command() -> str:
    return os.environ.get('RCLONE') or 'rclone'


def publish(operations: List[Tuple[str, str]], desired: Dict[str, Dict[str, Any]], manifest: Dict[str, Any],
            save: Callable[[], None], config: Dict[str, str],
            runner: Callable[[List[str], Any], int]) -> Dict[str, int]:
    for action, key in operations:
        if not allowed_key(key):
            raise PublishError('Chave fora da lista permitida, nada foi enviado: {!r}'.format(key))
        expires_at = desired.get(key, {}).get('expires_at') if action == 'upload' else None
        if expires_at is not None and not (isinstance(expires_at, str) and EXPIRES_RE.fullmatch(expires_at)):
            raise PublishError('Validade inválida para {}, nada foi enviado: {!r}'.format(key, expires_at))
    published = manifest.setdefault('published', {})
    done = {'uploaded': 0, 'deleted': 0}
    for action, key in operations:
        if action == 'upload':
            if key not in published:
                published[key] = ''
                save()
            cmd = [rclone_command(), 'copyto', '--s3-no-check-bucket', '--s3-no-head']
            if desired[key].get('expires_at') is not None:
                # Stored by R2 as object metadata `expires-at`; the Worker refuses the link after it.
                cmd += ['--header-upload', 'X-Amz-Meta-Expires-At: ' + desired[key]['expires_at']]
            cmd += [desired[key]['path'], remote_path(config, key)]
            verb, ok_codes = 'enviar', (0,)
        elif action == 'delete':
            cmd = [rclone_command(), 'delete', remote_path(config, key)]
            verb, ok_codes = 'remover', (0, RCLONE_FILE_NOT_FOUND)
        else:
            raise PublishError('Operação desconhecida: {!r}'.format(action))
        try:
            code = runner(cmd, ROOT)
        except OSError as exc:
            raise PublishError('rclone não encontrado ou não executável ({}). Instale o rclone '
                               'ou aponte a variável RCLONE para ele.'.format(exc))
        if code not in ok_codes:
            raise PublishError('Falha ao {} {} (rclone saiu com código {}). O que já foi feito ficou '
                               'registrado; rode publicar de novo.'.format(verb, key, code))
        if action == 'upload':
            published[key] = desired[key]['digest']
            done['uploaded'] += 1
        else:
            published.pop(key, None)
            done['deleted'] += 1
        save()
    return done
