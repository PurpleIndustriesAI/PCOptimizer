"""Read-only Steam library and KeyValues discovery shared by game tools."""
import os
from pathlib import Path
import re
import sys


def parse_vdf(text):
    tokens = re.findall(r'"((?:\\.|[^"\\])*)"|([{}])', re.sub(r'(?m)^\s*//.*$', '', text))
    items = [b if b else a.replace('\\\\', '\\').replace('\\"', '"') for a, b in tokens]
    index = 0
    def block():
        nonlocal index
        result = {}
        while index < len(items):
            key = items[index]; index += 1
            if key == '}':
                return result
            if index >= len(items):
                break
            value = items[index]; index += 1
            result[key] = block() if value == '{' else value
        return result
    return block()


def read_vdf(path):
    try:
        return parse_vdf(Path(path).read_text(encoding='utf-8-sig', errors='replace'))
    except OSError:
        return {}


def steam_roots():
    candidates = []
    if sys.platform == 'win32':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam') as k:
                candidates.append(Path(winreg.QueryValueEx(k, 'SteamPath')[0]))
        except OSError:
            pass
        candidates.append(Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')) / 'Steam')
    else:
        candidates.extend([Path.home()/'.steam/steam', Path.home()/'.local/share/Steam', Path.home()/'Library/Application Support/Steam'])
    return list(dict.fromkeys(p.resolve() for p in candidates if p.is_dir()))


def libraries(roots=None):
    result = list(steam_roots() if roots is None else roots)
    for root in list(result):
        data = read_vdf(Path(root)/'steamapps/libraryfolders.vdf').get('libraryfolders', {})
        for entry in data.values():
            value = entry.get('path') if isinstance(entry, dict) else entry
            if value and Path(value).is_dir():
                result.append(Path(value))
    return list(dict.fromkeys(Path(p).resolve() for p in result))


def installed_games(roots=None):
    games = {}
    for lib in libraries(roots):
        for manifest in (lib/'steamapps').glob('appmanifest_*.acf'):
            data = read_vdf(manifest).get('AppState', {})
            appid, folder = data.get('appid'), data.get('installdir')
            if appid and folder:
                games[appid] = {'name': data.get('name', f'Steam {appid}'),
                                'path': lib/'steamapps/common'/folder, 'library': lib}
    return games
