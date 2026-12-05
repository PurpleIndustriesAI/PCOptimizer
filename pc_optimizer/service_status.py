"""Official provider and game status feeds, an optional owner-keyed X search, and server vs neutral diagnosis.

Only documented public status endpoints are read (Atlassian Statuspage JSON and Riot's public status
channels). Nothing is scraped. Social search needs the owner's own X API bearer token, read from the
Windows Credential Manager; it is never stored in settings or the repository. Results stay local.
"""
import json
import re
import time
import urllib.parse
import urllib.request

SOURCES = {
    'Steam Web API': ('steam', 'https://api.steampowered.com/ISteamWebAPIUtil/GetServerInfo/v1/'),
    'Discord': ('statuspage', 'https://discordstatus.com/api/v2/status.json'),
    'Epic Games': ('statuspage', 'https://status.epicgames.com/api/v2/status.json'),
    'VRChat': ('statuspage', 'https://status.vrchat.com/api/v2/status.json'),
    'Cloudflare': ('statuspage', 'https://www.cloudflarestatus.com/api/v2/status.json'),
    'League of Legends NA': ('riot', 'https://lol.secure.dyn.riotcdn.net/channels/public/x/status/na1.json'),
}
TTL_S = 300
X_CREDENTIAL = 'PCOptimizer/X-API-Bearer'
_USER_AGENT = 'PCOptimizer-StatusCheck/1.0 (+local desktop app)'


def _fetch_json(url, timeout=6):
    request = urllib.request.Request(url, headers={'User-Agent': _USER_AGENT, 'Accept': 'application/json'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(512_000).decode('utf-8'))


def _clean(text, limit=200):
    return re.sub(r'[\x00-\x1f\x7f]', ' ', str(text or ''))[:limit]


def parse_statuspage(data):
    status = data.get('status') or {}
    return dict(state=_clean(status.get('indicator', 'unknown'), 20), detail=_clean(status.get('description', '')))


def _english(titles):
    for t in titles or []:
        if t.get('locale') == 'en_US':
            return t.get('content', '')
    return (titles or [{}])[0].get('content', '')


def parse_riot(data):
    incidents = [_english(i.get('titles')) for i in data.get('incidents') or []]
    maintenance = [_english(m.get('titles')) for m in data.get('maintenances') or []]
    if incidents:
        return dict(state='incident', detail='; '.join(filter(None, incidents))[:300])
    if maintenance:
        return dict(state='maintenance', detail='; '.join(filter(None, maintenance))[:300])
    return dict(state='none', detail='No incidents posted.')


def parse_steam(data):
    ok = isinstance(data, dict) and 'servertime' in data
    return dict(state='none' if ok else 'unknown',
                detail='Steam Web API answered. Valve publishes no official outage feed.' if ok else 'Unexpected reply.')


_PARSERS = {'statuspage': parse_statuspage, 'riot': parse_riot, 'steam': parse_steam}


class StatusFeed:
    def __init__(self, cache_path=None, fetch=_fetch_json, clock=time.time, sources=SOURCES):
        self.cache_path, self.fetch, self.clock, self.sources = cache_path, fetch, clock, sources
        self.cache, self.stamp = {}, None

    def refresh(self, force=False):
        if not force and self.stamp is not None and self.clock() - self.stamp < TTL_S:
            return self.cache
        results = {}
        for name, (kind, url) in self.sources.items():
            try:
                results[name] = dict(_PARSERS[kind](self.fetch(url, timeout=6)), source=url)
            except Exception as exc:
                results[name] = dict(state='error', detail=f'Could not read the official feed: {type(exc).__name__}', source=url)
        self.cache, self.stamp = results, self.clock()
        if self.cache_path:
            from . import store
            store._atomic_write(self.cache_path, dict(checked_at=self.stamp, results=results))
        return results


def read_credential(target=X_CREDENTIAL):
    """Generic credential secret from the Windows Credential Manager, or None."""
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return None

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [('Flags', wintypes.DWORD), ('Type', wintypes.DWORD), ('TargetName', wintypes.LPWSTR),
                    ('Comment', wintypes.LPWSTR), ('LastWritten', wintypes.FILETIME),
                    ('CredentialBlobSize', wintypes.DWORD), ('CredentialBlob', ctypes.POINTER(ctypes.c_char)),
                    ('Persist', wintypes.DWORD), ('AttributeCount', wintypes.DWORD), ('Attributes', ctypes.c_void_p),
                    ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR)]
    try:
        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    except (OSError, AttributeError):
        return None
    pointer = ctypes.POINTER(CREDENTIAL)()
    if not advapi.CredReadW(target, 1, 0, ctypes.byref(pointer)):
        return None
    try:
        blob = ctypes.string_at(pointer.contents.CredentialBlob, pointer.contents.CredentialBlobSize)
        for encoding in ('utf-8', 'utf-16-le'):
            try:
                value = blob.decode(encoding).strip('\x00').strip()
                if value and value.isascii() and value.isprintable():
                    return value
            except UnicodeDecodeError:
                continue
        return None
    finally:
        advapi.CredFree(pointer)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def x_recent(query, token_reader=read_credential, fetch=None, limit=10):
    """Recent posts via the official X API v2 recent search, only with the owner's own bearer token."""
    token = token_reader()
    if not token:
        return dict(state='not_configured',
                    detail=f'Add your own X API bearer token to Windows Credential Manager as a generic credential named {X_CREDENTIAL}.')
    url = 'https://api.x.com/2/tweets/search/recent?' + urllib.parse.urlencode(
        dict(query=f'({query}) -is:retweet lang:en', max_results=max(10, min(100, limit))))
    request = urllib.request.Request(url, headers={'Authorization': f'Bearer {token}', 'User-Agent': _USER_AGENT})
    try:
        if fetch:
            data = fetch(request)
        else:
            # No redirects: the bearer token must never be forwarded to another host.
            opener = urllib.request.build_opener(_NoRedirect)
            with opener.open(request, timeout=8) as response:
                data = json.loads(response.read(512_000).decode('utf-8'))
        posts = [_clean(p.get('text', ''), 280) for p in data.get('data') or []]
    except Exception as exc:
        return dict(state='error', detail=f'X API request failed: {type(exc).__name__}')
    return dict(state='posts' if posts else 'none', count=len(posts), posts=posts)


def diagnose(server, neutral, statuses, margin_ms=40):
    """Compare game server RTT with a neutral target over the same link, plus official status."""
    outages = [n for n, r in statuses.items() if r.get('state') in ('major', 'critical', 'incident', 'partial')]
    if not server.get('received'):
        return dict(verdict='no_data', detail='No replies from the game server (many block ICMP); compare in game ping.')
    s, n = server['median_ms'], (neutral.get('median_ms') if neutral.get('received') else None)
    high = n is not None and s - n > margin_ms
    if outages and (high or server['loss_pct'] > 5):
        return dict(verdict='provider_outage', detail=f"Official status reports trouble: {', '.join(outages)}.")
    if n is not None and n > margin_ms * 2 and s - n <= margin_ms:
        return dict(verdict='local_link', detail=f'Neutral target is also slow ({n} ms): the local link or ISP is the bottleneck.')
    if high:
        return dict(verdict='server_or_route', detail=f'Game server {s} ms vs neutral {n} ms: the server or its route is slow.')
    return dict(verdict='healthy', detail=f'Game server {s} ms, neutral {n} ms.')
