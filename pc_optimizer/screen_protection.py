"""Verified background window placement without input or focus control."""
import ctypes
from ctypes import wintypes as wt
import json
import os
import threading
import time
import psutil

from . import store

REVISION = "20261130.1"
# Win32 constants for popup/menu detection. Owned popups are context menus,
# tooltips and dropdowns: they are placed by their owner at the cursor and
# must never be routed to a side display, or the menu visibly detaches from
# where the user clicked it (reported 2026-11-30: browser context menus
# teleporting to the right portrait display while a game ran).
GW_OWNER = 4
GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_POPUP = 0x80000000
WS_EX_TOOLWINDOW = 0x00000080
MENU_CLASS = "#32768"
PROTECTED = {"consent.exe", "logonui.exe", "lockapp.exe", "authsentinel.exe",
             "applicationframehost.exe", "systemsettings.exe", "explorer.exe",
             "shellexperiencehost.exe", "startmenuexperiencehost.exe", "dwm.exe",
             "searchhost.exe", "textinputhost.exe", "taskmgr.exe", "sechealthui.exe",
             "securityhealthsystray.exe", "smartscreen.exe", "credentialuibroker.exe",
             "msiexec.exe"}


def overlaps(a, b):
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def contains(outer, inner):
    return outer[0] <= inner[0] < inner[2] <= outer[2] and outer[1] <= inner[1] < inner[3] <= outer[3]


def bounds(monitor):
    return monitor.work_left, monitor.work_top, monitor.work_right, monitor.work_bottom


def select_side(monitors, preference="auto", blocked=()):
    candidates = [m for m in monitors if not m.primary and m.work_width > 0 and m.work_height > 0
                  and not any(overlaps(bounds(m), rect) for rect in blocked)]
    pref = (preference or "auto").lower()
    def rank(m):
        match = (m.device.lower() == pref or (pref == "right" and m.work_left >= 0)
                 or (pref == "left" and m.work_right <= 0))
        return (not match, m.work_left < 0, m.device.lower())
    return min(candidates, key=rank) if candidates else None


def placed_rect(side, width, height, margin=16):
    area = bounds(side)
    w = max(1, min(int(width), max(1, side.work_width - margin * 2)))
    h = max(1, min(int(height), max(1, side.work_height - margin * 2)))
    x, y = area[0] + (side.work_width - w)//2, area[1] + (side.work_height - h)//2
    return x, y, x+w, y+h


def overlay_rect(monitors, preference, width, height, blocked=(), alignment="left"):
    side = select_side(monitors, preference, blocked)
    if side is None:
        return None
    rect = placed_rect(side, width, height)
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    if (alignment or "left").lower() == "left":
        x = side.work_left + 16
    else:
        x = max(side.work_left, side.work_right - w - 16)
    y = max(side.work_top, side.work_bottom - h - 16)
    return x, y, w, h


def active_game_ids(booster=None, now=None):
    from .game_booster import is_game_process
    now = time.time() if now is None else now
    games = list(getattr(booster, 'active_games', ()) or ())
    try:
        state = json.loads(store.GAME_STATE_FILE.read_text(encoding='utf-8-sig'))
        stamp = state.get('heartbeat_epoch')
        if type(stamp) in (int, float) and 0 <= now-stamp <= 20 and state.get('game_active'):
            games += state.get('games') or []
    except (OSError, ValueError, TypeError):
        pass
    valid=set()
    for game in games:
        try:
            p=psutil.Process(int(game['pid']))
            if is_game_process(p.name()): valid.add(p.pid)
        except (psutil.Error, KeyError, ValueError, TypeError): pass
    return valid


class NativeWindows:
    def __init__(self):
        self.u=ctypes.WinDLL('user32',use_last_error=True)
        signatures={
            'GetForegroundWindow':([],wt.HWND),
            'IsWindow':([wt.HWND],wt.BOOL), 'IsWindowVisible':([wt.HWND],wt.BOOL),
            'IsIconic':([wt.HWND],wt.BOOL), 'IsZoomed':([wt.HWND],wt.BOOL),
            'GetWindowRect':([wt.HWND,ctypes.POINTER(wt.RECT)],wt.BOOL),
            'GetWindowThreadProcessId':([wt.HWND,ctypes.POINTER(wt.DWORD)],wt.DWORD),
            'SetWindowPos':([wt.HWND,wt.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wt.UINT],wt.BOOL),
            'EnumWindows':([ctypes.c_void_p,wt.LPARAM],wt.BOOL),
            'GetWindow':([wt.HWND,wt.UINT],wt.HWND),
            'GetClassNameW':([wt.HWND,wt.LPCWSTR],ctypes.c_int),
            'GetWindowLongW':([wt.HWND,ctypes.c_int],ctypes.c_long),
        }
        for name,(args,result) in signatures.items():
            fn=getattr(self.u,name);fn.argtypes=args;fn.restype=result

    def foreground(self): return int(self.u.GetForegroundWindow() or 0)

    def identity(self,hwnd):
        if not self.u.IsWindow(hwnd): raise OSError('Window no longer exists')
        pid=wt.DWORD();self.u.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        p=psutil.Process(pid.value)
        return pid.value,p.create_time(),p.name().lower(),p.exe()

    def rect(self,hwnd):
        rect=wt.RECT()
        if not self.u.GetWindowRect(hwnd,ctypes.byref(rect)):raise OSError('Window position unavailable')
        return rect.left,rect.top,rect.right,rect.bottom

    def owned_or_menu(self,hwnd):
        """True for owned popups and native menus: context menus, tooltips,
        combobox dropdowns. Chromium/Brave render their context menus as owned
        popup HWNDs, so without this check the router swept a just-spawned
        menu off the primary display mid-game."""
        if not self.u.IsWindow(hwnd):return False
        if int(self.u.GetWindow(hwnd,GW_OWNER) or 0):return True
        buf=ctypes.create_unicode_buffer(64)
        if self.u.GetClassNameW(hwnd,buf,64) and buf.value==MENU_CLASS:return True
        style=self.u.GetWindowLongW(hwnd,GWL_STYLE);exstyle=self.u.GetWindowLongW(hwnd,GWL_EXSTYLE)
        return bool(style&WS_POPUP and exstyle&WS_EX_TOOLWINDOW)

    def windows(self):
        result=[]
        @ctypes.WINFUNCTYPE(wt.BOOL,wt.HWND,wt.LPARAM)
        def visit(hwnd,_):
            try:
                if self.u.IsWindowVisible(hwnd) and not self.u.IsIconic(hwnd):
                    identity=self.identity(hwnd);rect=self.rect(hwnd)
                    if rect[2]>rect[0] and rect[3]>rect[1]:
                        result.append({'hwnd':int(hwnd),'pid':identity[0],'identity':identity,'process':identity[2],
                                       'exe':identity[3],'rect':rect,'maximized':bool(self.u.IsZoomed(hwnd)),
                                       'owned':self.owned_or_menu(hwnd)})
            except (psutil.Error,OSError):pass
            return True
        if not self.u.EnumWindows(visit,0):raise OSError('Window enumeration failed')
        return result

    def move(self,row,side):
        hwnd=row['hwnd']
        if self.identity(hwnd)!=row['identity']:return False,'identity_changed'
        if self.foreground()==hwnd:return False,'foreground_deferred'
        if self.u.IsIconic(hwnd) or self.u.IsZoomed(hwnd):return False,'window_state_deferred'
        old=self.rect(hwnd)
        target=placed_rect(side,old[2]-old[0],old[3]-old[1])
        # Recheck immediately before the sole mutation. Never restore or activate.
        if self.identity(hwnd)!=row['identity'] or self.foreground()==hwnd:return False,'identity_or_focus_changed'
        accepted=self.u.SetWindowPos(hwnd,0,target[0],target[1],target[2]-target[0],target[3]-target[1],0x0010|0x0004|0x0200|0x4000)
        if not accepted:return False,'move_rejected'
        actual=self.rect(hwnd)
        if self.identity(hwnd)!=row['identity']:return False,'identity_changed_after_move'
        if not contains(bounds(side),actual):return False,'placement_unverified'
        return True,'placement_verified'


class SideDisplayGuard:
    def __init__(self,booster=None,preference='auto',enabled=True,only_when_gaming=True,
                 poll_interval=1.0,on_routed_callback=None,api=None):
        self.booster,self.preference,self.enabled=booster,preference,enabled
        self.only_when_gaming,self.poll_interval=only_when_gaming,max(0.5,float(poll_interval))
        self.on_routed,self.api=on_routed_callback,api
        self._running=False;self._thread=None;self._stop=threading.Event()
        self._history=[];self._history_lock=threading.Lock();self._mutex=None
        self._deferred={};self._status={};self._last_persist=0

    def start(self):
        if self._running:return
        if os.name=='nt':
            k=ctypes.WinDLL('kernel32',use_last_error=True)
            k.CreateMutexW.argtypes=[ctypes.c_void_p,wt.BOOL,wt.LPCWSTR];k.CreateMutexW.restype=wt.HANDLE
            k.CloseHandle.argtypes=[wt.HANDLE];k.CloseHandle.restype=wt.BOOL
            h=k.CreateMutexW(None,False,'Local\\PCOptimizerSideRoutingV2')
            if not h or ctypes.get_last_error()==183:
                if h:k.CloseHandle(h)
                self._status={'status':'managed_by_existing_router'};return
            self._mutex=(k,h)
        self._running=True;self._stop.clear()
        self._thread=threading.Thread(target=self._loop,daemon=True,name='ScreenProtection')
        self._thread.start()

    def stop(self):
        self._running=False;self._stop.set()
        if self._thread and self._thread.is_alive():self._thread.join(2)
        if self._mutex and not(self._thread and self._thread.is_alive()):
            self._mutex[0].CloseHandle(self._mutex[1]);self._mutex=None

    def is_alive(self):return bool(self._running and self._thread and self._thread.is_alive())
    def set_enabled(self,value):self.enabled=bool(value)
    def set_preference(self,value):self.preference=value
    def set_only_when_gaming(self,value):self.only_when_gaming=bool(value)
    def get_routed_history(self):
        with self._history_lock:return list(self._history)

    def get_status(self):
        from . import display_manager as dm
        monitors=dm.get_all_monitors();side=select_side(monitors,self.preference)
        return {**self._status,'revision':REVISION,'router_enabled':self.enabled,'router_running':self.is_alive(),
                'preference':self.preference,'only_when_gaming':self.only_when_gaming,
                'is_gaming_active':bool(active_game_ids(self.booster)),'active_game':None,
                'primary_monitor':next((m.to_dict() for m in monitors if m.primary),None),
                'preferred_side_display':side.to_dict() if side else None,'total_monitors':len(monitors),
                'all_monitors':[m.to_dict() for m in monitors], 'total_windows_routed':len(self._history),
                'recent_routed_windows':self.get_routed_history()[-5:]}

    def _loop(self):
        while not self._stop.is_set():
            if time.time()-self._last_persist>=5:
                try:
                    settings=store.load_settings()
                    self.enabled=settings.get('side_display_routing',self.enabled)
                    self.preference=settings.get('side_display_preference',self.preference)
                    self.only_when_gaming=settings.get('side_display_only_when_gaming',self.only_when_gaming)
                except (OSError,ValueError):pass
            try:self._check_and_route_new_windows()
            except Exception as exc:self._status={'status':'unavailable','reason':type(exc).__name__}
            now=time.time()
            if now-self._last_persist>=5:
                self._last_persist=now
                try:store._atomic_write(store.DATA_DIR/'screen-protection-status.json',{'epoch':now,'pid':os.getpid(),**self.get_status()})
                except Exception:pass
            self._stop.wait(self.poll_interval)

    def _check_and_route_new_windows(self):
        from . import display_manager as dm
        from .game_booster import is_game_process
        if not self.enabled:self._status={'status':'disabled'};return
        games=active_game_ids(self.booster)
        if self.only_when_gaming and not games:self._status={'status':'waiting_for_game'};return
        api=self.api or NativeWindows();self.api=api
        monitors=dm.get_all_monitors();windows=api.windows()
        blocked=[bounds(m) for m in monitors if m.primary]+[w['rect'] for w in windows if w['pid'] in games]
        side=select_side(monitors,self.preference,blocked)
        if side is None:self._status={'status':'deferred_no_safe_secondary'};return
        primary=next((m for m in monitors if m.primary),None)
        if primary is None:self._status={'status':'unavailable_primary'};return
        results=[];now=time.monotonic();live=set()
        for row in windows:
            identity=(row['hwnd'],row['pid'],row['identity'][1]);live.add(identity)
            name=row['process']
            if (name in PROTECTED or row['pid'] in games or is_game_process(name,row['exe'])
                    or row['exe'].lower().startswith(os.environ.get('SystemRoot',r'C:\Windows').lower()+'\\')):continue
            # Never route owned popups/menus: a relocated context menu detaches
            # from the click point and lands on the side display.
            if row.get('owned'):continue
            if not overlaps(row['rect'],bounds(primary)):continue
            if row['hwnd']==api.foreground():results.append({'pid':row['pid'],'status':'foreground_deferred'});continue
            if self._deferred.get(identity,0)>now:continue
            ok,reason=api.move(row,side)
            event={'timestamp':time.strftime('%Y-%m-%d %H:%M:%S'),'hwnd':row['hwnd'],'pid':row['pid'],
                   'process':name,'title':name,'to_display':side.device,'status':reason,'verified':ok}
            results.append(event)
            if ok:
                self._deferred.pop(identity,None)
                with self._history_lock:self._history=(self._history+[event])[-100:]
                if self.on_routed:
                    try:self.on_routed(event)
                    except Exception:pass
            else:self._deferred[identity]=now+5
        self._deferred={k:v for k,v in self._deferred.items() if k in live}
        self._status={'status':'active','results':results[-20:],
                      'limits':'Background windows only. Foreground, maximized, protected and secure windows are deferred. External windows can appear before observation.'}
