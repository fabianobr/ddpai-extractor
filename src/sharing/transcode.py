import hashlib
import math
import os
import subprocess
from pathlib import Path
from typing import List, Tuple

from src.extraction.build_database import OUTPUT_HEIGHT, VIDEO_CRF, VIDEO_PRESET

TRANSCODE_VERSION = 3
DURATION_TOLERANCE_S = 1.0
MAXRATE = '2500k'
BUFSIZE = '5000k'


class TranscodeError(RuntimeError):
    pass


def cache_key(src: Path) -> str:
    stat = os.stat(src)
    size = stat.st_size
    mtime_ns = stat.st_mtime_ns
    key_str = '{}|{}|{}|{}|{}|{}|{}|{}|{}'.format(
        src.resolve(), size, mtime_ns, TRANSCODE_VERSION, OUTPUT_HEIGHT, VIDEO_CRF, VIDEO_PRESET,
        MAXRATE, BUFSIZE
    )
    return hashlib.sha256(key_str.encode('utf-8')).hexdigest()[:32]


def transcode_command(src: Path, dst: Path) -> List[str]:
    cmd = [
        'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-nostats', '-y', '-i', str(src),
        '-map', '0:v:0',
        '-an',
        '-c:v', 'libx264',
        '-crf', str(VIDEO_CRF),
        '-preset', VIDEO_PRESET,
        '-maxrate', MAXRATE,
        '-bufsize', BUFSIZE,
        '-vf', f'scale=-2:{OUTPUT_HEIGHT}:out_range=tv',
        '-pix_fmt', 'yuv420p',
        '-color_range', 'tv',
        # libx264 omits the VUI range flag for limited range, so ffprobe reports "unknown"; tag it explicitly
        '-bsf:v', 'h264_metadata=video_full_range_flag=0',
        '-movflags', '+faststart',
        '-f', 'mp4',
        str(dst)
    ]
    return cmd


def probe_duration(path: Path, runner=subprocess.run) -> float:
    cmd = ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(path)]
    result = runner(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode != 0:
        raise TranscodeError('Não foi possível medir a duração de {}: {}'.format(path, result.stderr.strip()))
    text = result.stdout.strip()
    try:
        duration = float(text)
    except ValueError:
        duration = float('nan')
    if not math.isfinite(duration) or duration <= 0:
        raise TranscodeError('Duração inválida para {}: {!r}'.format(path, text))
    return duration


def ensure_transcoded(src: Path, cache_dir: Path, runner=subprocess.run, probe=probe_duration, notify=print) -> Tuple[Path, str]:
    key = cache_key(src)
    final = cache_dir / (key + '.mp4')
    part = cache_dir / (key + '.mp4.part')

    if final.exists():
        return (final, key)

    cache_dir.mkdir(parents=True, exist_ok=True)
    notify('Convertendo {} para 720p (sem áudio)...'.format(src.name))

    try:
        cmd = transcode_command(src, part)
        result = runner(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        if result.returncode != 0:
            raise TranscodeError('Transcoding failed: {}'.format(result.stderr.strip()[-200:] if result.stderr else 'Unknown error'))

        src_duration = probe(src)
        part_duration = probe(part)

        for name, value in (('origem', src_duration), ('saída', part_duration)):
            if not math.isfinite(value) or value <= 0:
                raise TranscodeError('Duração inválida ({}): {}'.format(name, value))
        if abs(part_duration - src_duration) > DURATION_TOLERANCE_S:
            raise TranscodeError(
                'Duration mismatch: source {}s, output {}s'.format(src_duration, part_duration)
            )

        os.replace(str(part), str(final))
        notify('Conversão concluída: {}'.format(src.name))
        return (final, key)

    except BaseException:
        if part.exists():
            part.unlink()
        raise
