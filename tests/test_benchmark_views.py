"""Exercise real widgets with local fixture data and every background action disabled."""
import gc
from types import SimpleNamespace
from pc_optimizer import app as ui, store


def test_lite_history_views_target_and_popout(monkeypatch):
    monkeypatch.setattr(ui.PCOptimizerApp, '_start_ipc_server', lambda self: None)
    monkeypatch.setattr(ui.shortcuts,'ensure_start_menu_and_desktop_shortcuts',lambda:None)
    monkeypatch.setattr(ui.display_manager,'position_tk_window_on_side_display',lambda *a,**k:None)
    for cls in (ui.telemetry.TelemetryCollector,ui.game_booster.GameBooster,
                ui.display_manager.SideDisplayRouter,ui.TrayIconManager):
        monkeypatch.setattr(cls,'start',lambda self:None)
    record={'session_id':'abcdef01','game_name':'gmod.exe','recording_mode':'lite_incident',
            'fps_source':'unavailable','avg_fps':None,'avg_ping_ms':None,'samples':[],
            'target_fps':60,'ai_review_required':True,'trigger_reasons':['user_marked_stutter']}
    store.save_benchmarks([record])
    root=ui.PCOptimizerApp(start_in_tray=True)
    try:
        assert root.notebook.tab(root.tab_disks, 'text') == 'Disk Safety'
        assert callable(root.tab_disks.auto_observe)
        root._refresh_benchmark_tab()
        assert len(root.bench_tree.get_children())==1
        root._current_selected_bench_id='abcdef01'
        for view in root.bench_view_combo['values']:
            root.bench_view_var.set(view);root._render_selected_benchmark_detail()
            assert 'N/A' in root.bench_detail_text.get('1.0','end')
        assert root.bench_detail_status_badge['text']=='NEEDS RCA / AI REVIEW'
        root.fps_target.set('144');root._save_fps_target()
        assert store.load_settings()['target_fps']==144
        assert root.booster.settings['target_fps']==144
        root._open_benchmark_dialog()
        # Verify stopping retains the monitor until its worker actually exits.
        stopped=__import__('threading').Event()
        monitor=SimpleNamespace(stop_event=stopped,status='',stop=lambda:None)
        root.lite_monitor=monitor;root._stop_lite()
        assert root.lite_monitor is monitor and stopped.is_set()
    finally:
        for child in root.winfo_children():
            if isinstance(child,ui.tk.Toplevel):child.destroy()
        # Cancel scheduled Tcl events without deleting child-owned commands;
        # each widget's destroy owns its registered callback commands.
        for event in root.tk.call('after','info'):
            root.tk.call('after','cancel',event)
        root.destroy();root=None;gc.collect()
