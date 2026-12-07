"""Builds the published app shell: the web files plus a generated share-config.js."""
import errno
import shutil
from pathlib import Path

SHELL_FILES = ('index.html', 'trip-model.js', 'video-sync.js', 'share-mode.js', 'favicon.ico', 'favicon.png')
SHARE_CONFIG_JS = 'window.SHARE_CONFIG = {"mode": "share"};\n'


def build_shell(web_dir: Path, shell_dir: Path) -> None:
    """Replace shell_dir with exactly SHELL_FILES copied from web_dir plus a fresh share-config.js.

    web/share-config.js (the local-mode stub) is never copied. Every source is checked before
    shell_dir is touched, so a missing file does not destroy the previous shell.
    """
    sources = [Path(web_dir) / name for name in SHELL_FILES]
    for source in sources:
        if not source.is_file():
            raise FileNotFoundError(errno.ENOENT, 'arquivo do app ausente', str(source))
    shell_dir = Path(shell_dir)
    if shell_dir.exists():
        shutil.rmtree(str(shell_dir))
    shell_dir.mkdir(parents=True)
    for source in sources:
        shutil.copyfile(str(source), str(shell_dir / source.name))
    (shell_dir / 'share-config.js').write_text(SHARE_CONFIG_JS, encoding='utf-8')
