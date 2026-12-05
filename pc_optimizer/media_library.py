"""Local screenshot and recording index; originals are never moved or uploaded."""
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from . import steam_library

IMAGES = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tga'}
VIDEOS = {'.mp4', '.mkv', '.webm', '.avi', '.mov'}


@dataclass
class MediaItem:
    path: str
    game: str
    captured_at: float
    kind: str
    source: str
    size: int = 0


def capture_time(path):
    match = re.search(r'(20\d{12})', path.stem)
    if match:
        try:
            return datetime.strptime(match[1], '%Y%m%d%H%M%S').timestamp()
        except ValueError:
            pass
    return path.stat().st_mtime


def discover_media(roots=None, extra_roots=()):
    roots = steam_library.steam_roots() if roots is None else roots
    games = steam_library.installed_games(roots)
    names = {'4000': "Garry's Mod", '730': 'Counter-Strike 2', '438100': 'VRChat'}
    names.update({k: v['name'] for k, v in games.items()})
    items, seen = [], set()
    def add(path, game, source, kind=None):
        try:
            resolved = path.resolve()
            key = os.path.normcase(str(resolved))
            if key in seen or path.is_symlink():
                return
            stat = path.stat()
            if not kind and (not path.is_file() or path.suffix.lower() not in IMAGES | VIDEOS):
                return
            seen.add(key)
            items.append(MediaItem(str(resolved), game, capture_time(path),
                                   kind or ('Screenshot' if path.suffix.lower() in IMAGES else 'Recording'),
                                   source, stat.st_size if path.is_file() else 0))
        except OSError:
            pass
    for root in roots:
        for remote in (Path(root)/'userdata').glob('*/760/remote'):
            for app in remote.iterdir():
                for p in (app/'screenshots').glob('*'):
                    add(p, names.get(app.name, 'Steam '+app.name), 'Steam')
        for recordings in (Path(root)/'userdata').glob('*/gamerecordings'):
            for folder in ('clips', 'video'):
                base = recordings/folder
                if base.is_dir():
                    for p in base.iterdir():
                        if p.is_dir():
                            match = re.search(r'(?:clip|bg|recording|video)[_-](\d+)', p.name)
                            appid = match[1] if match else ''
                            add(p, names.get(appid, 'Steam '+appid if appid else 'Steam recording'), 'Steam Game Recording', 'Steam recording bundle')
                        else:
                            add(p, 'Steam recording', 'Steam Game Recording')
    scan = []
    for game in games.values():
        for folder in (game['path']/'screenshots', game['path']/'garrysmod/screenshots'):
            scan.append((folder, game['name'], 'Game folder'))
    for entry in extra_roots:
        if isinstance(entry, dict):
            scan.append((Path(entry['path']), entry.get('game') or 'Other captures', 'Custom folder'))
        else:
            scan.append((Path(entry), 'Other captures', 'Custom folder'))
    if roots == steam_library.steam_roots():
        scan.extend([(Path.home()/'Videos/Captures', 'Windows Captures', 'Windows'),
                     (Path.home()/'Videos/NVIDIA', 'NVIDIA', 'NVIDIA')])
    for folder, game, source in scan:
        if folder.is_dir():
            for base, dirs, files in os.walk(folder, followlinks=False):
                dirs[:] = [d for d in dirs if d.lower() not in ('thumbnails', '.cache') and not (Path(base)/d).is_symlink()]
                for filename in files:
                    add(Path(base)/filename, game, source)
    return sorted(items, key=lambda x: x.captured_at, reverse=True)


def save_index(items, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps([asdict(x) for x in items], ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def open_path(path, reveal=False):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError('This capture was moved or deleted. Refresh the gallery.')
    if sys.platform == 'win32':
        if reveal and path.is_file():
            subprocess.Popen(['explorer.exe', '/select,', str(path)])
        else:
            os.startfile(str(path))
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', '-R', str(path)] if reveal else ['open', str(path)])
    else:
        subprocess.Popen(['xdg-open', str(path.parent if reveal else path)])


def copy_files(paths):
    """Windows CF_HDROP clipboard format supports Paste in Explorer/chat apps."""
    if sys.platform != 'win32':
        raise OSError('Native file copy is available on Windows; use Copy path here.')
    import ctypes
    from ctypes import wintypes
    paths = [str(Path(p).resolve()) for p in paths if Path(p).exists()]
    if not paths:
        raise FileNotFoundError('No selected files exist')
    class DROPFILES(ctypes.Structure):
        _fields_ = [('pFiles', wintypes.DWORD), ('pt', wintypes.POINT), ('fNC', wintypes.BOOL), ('fWide', wintypes.BOOL)]
    header = DROPFILES(ctypes.sizeof(DROPFILES), wintypes.POINT(), False, True)
    data = bytes(header) + ('\0'.join(paths)+'\0\0').encode('utf-16-le')
    kernel, user = ctypes.windll.kernel32, ctypes.windll.user32
    kernel.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]; kernel.GlobalAlloc.restype = ctypes.c_void_p
    kernel.GlobalLock.argtypes = [ctypes.c_void_p]; kernel.GlobalLock.restype = ctypes.c_void_p
    kernel.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel.GlobalFree.argtypes = [ctypes.c_void_p]
    user.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]; user.SetClipboardData.restype = ctypes.c_void_p
    handle = kernel.GlobalAlloc(0x42, len(data))
    if not handle:
        raise OSError('Clipboard allocation failed')
    opened = False
    try:
        pointer = kernel.GlobalLock(handle)
        if not pointer:
            raise OSError('Clipboard memory lock failed')
        ctypes.memmove(pointer, data, len(data)); kernel.GlobalUnlock(handle)
        opened = bool(user.OpenClipboard(None))
        if not opened:
            raise OSError('Clipboard is busy; try again')
        user.EmptyClipboard()
        if not user.SetClipboardData(15, handle):
            raise OSError('Could not copy selected files')
        handle = None
    finally:
        if opened:
            user.CloseClipboard()
        if handle:
            kernel.GlobalFree(handle)
