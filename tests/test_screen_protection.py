import json
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from pc_optimizer import screen_protection as sp, display_manager as dm, store, perf_overlay


def monitor(name,primary,x,y,w,h):
    return dm.DisplayMonitor(name,primary,x,y,x+w,y+h,x,y,x+w,y+h)

MAIN=monitor('main',True,0,0,1920,1080)
LEFT=monitor('left',False,-1080,-400,1080,1880)
RIGHT=monitor('right',False,1920,-300,1080,1880)


@pytest.mark.parametrize('monitors,preference,blocked,expected',[
    ([MAIN,LEFT,RIGHT],'right',[],'right'),
    ([MAIN,LEFT,RIGHT],'left',[],'left'),
    ([MAIN,LEFT,RIGHT],'right',[sp.bounds(RIGHT)],'left'),
    ([MAIN,LEFT,RIGHT],'auto',[sp.bounds(LEFT),sp.bounds(RIGHT)],None),
    ([MAIN],'auto',[],None),([],None,[],None),
])
def test_safe_secondary_selection(monitors,preference,blocked,expected):
    side=sp.select_side(monitors,preference,blocked)
    assert (side.device if side else None)==expected
    if side:assert not side.primary


@pytest.mark.parametrize('side',[LEFT,RIGHT,monitor('small',False,1920,0,200,100)])
def test_geometry_is_contained_even_with_negative_origins_and_small_displays(side):
    rect=sp.placed_rect(side,2000,2000)
    assert sp.contains(sp.bounds(side),rect)
    overlay=sp.overlay_rect([MAIN,side],'auto',560,110)
    x,y,w,h=overlay
    assert sp.contains(sp.bounds(side),(x,y,x+w,y+h))
    assert not sp.overlaps((x,y,x+w,y+h),sp.bounds(MAIN))


def test_no_main_display_fallback_for_warning():
    assert sp.overlay_rect([MAIN],'right',560,110) is None


def test_external_controller_game_status_is_read_from_fresh_state(monkeypatch,tmp_path):
    path=tmp_path/'state.json';monkeypatch.setattr(store,'GAME_STATE_FILE',path)
    path.write_text(json.dumps({'heartbeat_epoch':100,'game_active':True,'games':[{'pid':10}]}))
    monkeypatch.setattr(sp.psutil,'Process',lambda pid:SimpleNamespace(pid=pid,name=lambda:'cs2.exe'))
    assert sp.active_game_ids(SimpleNamespace(active_games=[],external_controller=True),now=105)=={10}
    assert sp.active_game_ids(None,now=130)==set()
    monkeypatch.setattr(sp.psutil,'Process',lambda pid:SimpleNamespace(pid=pid,name=lambda:'unrelated.exe'))
    assert sp.active_game_ids(None,now=105)==set()


def window(hwnd,pid,name='brave.exe',exe=r'C:\Apps\brave.exe',rect=(10,10,510,410),owned=False):
    return {'hwnd':hwnd,'pid':pid,'identity':(pid,100,name,exe),'process':name,'exe':exe,'rect':rect,'owned':owned}


def guard(monkeypatch,windows,foreground=10,move=(True,'placement_verified')):
    api=Mock(windows=Mock(return_value=windows),foreground=Mock(return_value=foreground),move=Mock(return_value=move))
    monkeypatch.setattr(dm,'get_all_monitors',lambda:[MAIN,LEFT,RIGHT])
    monkeypatch.setattr(sp,'active_game_ids',lambda booster=None:{10})
    return sp.SideDisplayGuard(api=api),api


def test_routes_background_only_and_protects_game_os_and_foreground(monkeypatch):
    rows=[window(10,10,'cs2.exe'),window(20,20),window(30,30,'consent.exe'),
          window(40,40,'engine.exe',r'D:\SteamLibrary\steamapps\common\Example\engine.exe'),
          window(50,50,'tool.exe',r'C:\Windows\tool.exe')]
    g,api=guard(monkeypatch,rows,foreground=20)
    g._check_and_route_new_windows();api.move.assert_not_called()
    api.foreground.return_value=10
    g._check_and_route_new_windows()
    assert api.move.call_count==1
    assert api.move.call_args.args[0]['pid']==20
    assert g.get_routed_history()[0]['verified']


def test_owned_popup_menus_are_never_routed(monkeypatch):
    # A just-spawned Chromium context menu: an owned popup on the primary,
    # not the foreground window. It must stay exactly where it spawned.
    rows=[window(20,20,owned=True),window(21,21)]
    g,api=guard(monkeypatch,rows,foreground=99)
    g._check_and_route_new_windows()
    moved_pids=[c.args[0]['pid'] for c in api.move.call_args_list]
    assert 20 not in moved_pids and 21 in moved_pids

def test_rejected_move_retries_with_backoff_and_never_claims_success(monkeypatch):
    row=window(20,20);g,api=guard(monkeypatch,[row],move=(False,'placement_unverified'))
    clock=[100];monkeypatch.setattr(sp.time,'monotonic',lambda:clock[0])
    g._check_and_route_new_windows();g._check_and_route_new_windows()
    assert api.move.call_count==1 and not g.get_routed_history()
    clock[0]=106;api.move.return_value=(True,'placement_verified')
    g._check_and_route_new_windows()
    assert api.move.call_count==2 and len(g.get_routed_history())==1


def test_disconnected_secondary_never_routes_to_main(monkeypatch):
    g,api=guard(monkeypatch,[window(20,20)])
    monkeypatch.setattr(dm,'get_all_monitors',lambda:[MAIN])
    g._check_and_route_new_windows();api.move.assert_not_called()
    assert g._status['status']=='deferred_no_safe_secondary'


@pytest.mark.parametrize('foreground,minimized,maximized,changed,accepted,moved,expected',[
    (20,False,False,False,True,True,'foreground_deferred'),
    (10,True,False,False,True,True,'window_state_deferred'),
    (10,False,True,False,True,True,'window_state_deferred'),
    (10,False,False,True,True,True,'identity_changed'),
    (10,False,False,False,False,False,'move_rejected'),
    (10,False,False,False,True,False,'placement_unverified'),
    (10,False,False,False,True,True,'placement_verified'),
])
def test_native_move_requires_identity_focus_and_actual_readback(foreground,minimized,maximized,changed,accepted,moved,expected):
    row=window(20,20);api=sp.NativeWindows.__new__(sp.NativeWindows)
    api.identity=Mock(return_value=(99,100,'other.exe','x') if changed else row['identity'])
    api.foreground=Mock(return_value=foreground)
    positions=[row['rect']]
    api.rect=lambda hwnd:positions[0]
    def move(hwnd,z,x,y,w,h,flags):
        assert flags & 0x0010 and flags & 0x0004
        assert not flags & 0x0040
        if moved:positions[0]=(x,y,x+w,y+h)
        return accepted
    api.u=SimpleNamespace(IsIconic=lambda hwnd:minimized,IsZoomed=lambda hwnd:maximized,SetWindowPos=Mock(side_effect=move))
    ok,reason=api.move(row,RIGHT)
    assert reason==expected and ok==(expected=='placement_verified')
    if expected in ['foreground_deferred','window_state_deferred','identity_changed']:api.u.SetWindowPos.assert_not_called()


def test_overlay_defers_before_window_creation_without_secondary(monkeypatch,tmp_path):
    overlay=perf_overlay.PerfWarningOverlay.__new__(perf_overlay.PerfWarningOverlay)
    overlay._position_lower_right=Mock(return_value=None)
    overlay.hide=Mock();overlay._ensure_window=Mock()
    overlay.update_from_state({'active':True,'headline':'warning'})
    overlay._ensure_window.assert_not_called();overlay.hide.assert_called_once()
    saved=json.loads((store.DATA_DIR/'perf-overlay-ui.json').read_text())
    assert saved['visible'] is False and saved['placement_revision']==sp.REVISION


@pytest.mark.parametrize('allowed',[False,True])
def test_hidden_root_activation_preserves_other_styles(monkeypatch,allowed):
    from pc_optimizer import native_overlay
    styles={10:0x80|0x08000000,20:0x80|0x08000000}
    api=SimpleNamespace(
        GetAncestor=Mock(return_value=20),
        GetWindowLongPtrW=Mock(side_effect=lambda hwnd,index:styles[hwnd]),
        SetWindowLongPtrW=Mock(side_effect=lambda hwnd,index,value:styles.__setitem__(hwnd,value)),
        SetWindowPos=Mock(return_value=True))
    monkeypatch.setattr(native_overlay.ctypes,'WinDLL',lambda *a,**k:api)
    root=SimpleNamespace(winfo_id=lambda:10,attributes=Mock())
    native_overlay.set_tk_activation_allowed(root,allowed)
    root.attributes.assert_called_once_with('-disabled',not allowed)
    assert all(bool(value&0x08000000) is not allowed for value in styles.values())
    assert all(value&0x80 for value in styles.values())
    assert all(call.args[-1]&0x0010 and not call.args[-1]&0x0040 for call in api.SetWindowPos.call_args_list)
