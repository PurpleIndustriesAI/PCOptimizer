from pc_optimizer import store

def test_automatic_incident_does_not_drop_older_history(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'BENCHMARKS_FILE',tmp_path/'benchmarks.json')
    old=[{'session_id':str(i),'date':'2026-11-01','game_name':'fixture','fps_source':'unavailable'} for i in range(60)]
    assert store.save_benchmarks(old)
    assert store.append_benchmark({'session_id':'new','date':'2026-11-09','game_name':'fixture','fps_source':'unavailable'})
    saved=store.load_benchmarks()
    assert len(saved)==61
    assert {r['session_id'] for r in saved}=={'new'}|{str(i) for i in range(60)}

def test_file_lock_releases_after_error(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'BENCHMARKS_FILE',tmp_path/'benchmarks.json')
    try:
        with store.benchmark_file_lock():
            raise ValueError('fixture')
    except ValueError:
        pass
    assert store.append_benchmark({'session_id':'after','fps_source':'unavailable'})
