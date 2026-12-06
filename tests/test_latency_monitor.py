"""Internet latency monitor: pure classification, config resolution, log read."""
from pc_optimizer import latency_monitor as lm


def test_classify_down_when_no_replies():
    assert lm.classify({}, 120) == "down"
    assert lm.classify({"received": 0}, 120) == "down"


def test_classify_ok_warn_bad_by_threshold():
    assert lm.classify({"received": 5, "median_ms": 30, "p95_ms": 40, "loss_pct": 0}, 120) == "ok"
    assert lm.classify({"received": 5, "median_ms": 150, "p95_ms": 150, "loss_pct": 0}, 120) == "warn"
    assert lm.classify({"received": 5, "median_ms": 300, "p95_ms": 300, "loss_pct": 0}, 120, 240) == "bad"


def test_classify_loss_dominates():
    # Any loss is at least a warn; heavy loss is bad even at low latency.
    assert lm.classify({"received": 4, "median_ms": 20, "p95_ms": 20, "loss_pct": 5}, 120) == "warn"
    assert lm.classify({"received": 4, "median_ms": 20, "p95_ms": 20, "loss_pct": 20}, 120) == "bad"


def test_read_config_defaults():
    c = lm.read_config({})
    assert c["enabled"] is True
    assert c["target"] == "1.1.1.1"
    assert c["warn_ms"] == 120.0
    assert c["bad_ms"] == 240.0
    assert c["interval_s"] == 15.0
    assert c["samples"] == 5


def test_read_config_overrides_and_clamps():
    c = lm.read_config({
        "latency_monitor_enabled": False,
        "latency_target": "8.8.8.8",
        "latency_warn_ms": 80,
        "latency_interval_s": 1,     # clamped up to 2.0
        "latency_samples": 99,       # clamped down to 30
    })
    assert c["enabled"] is False
    assert c["target"] == "8.8.8.8"
    assert c["warn_ms"] == 80.0
    assert c["interval_s"] == 2.0
    assert c["samples"] == 30


def test_recent_handles_missing_log(tmp_path, monkeypatch):
    monkeypatch.setattr(lm, "LOG_PATH", tmp_path / "absent.jsonl")
    assert lm.recent() == []


def test_recent_reads_lines(tmp_path, monkeypatch):
    log = tmp_path / "latency.jsonl"
    log.write_text('{"status":"ok"}\n{"status":"bad"}\n', encoding="utf-8")
    monkeypatch.setattr(lm, "LOG_PATH", log)
    assert [e["status"] for e in lm.recent(limit=5)] == ["ok", "bad"]
