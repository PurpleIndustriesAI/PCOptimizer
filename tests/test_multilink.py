"""Multi-link networking: detection, metrics, planning, journal restore and status feeds.

Nothing here touches the real network stack: every probe, PowerShell call and HTTP
request is a test double.
"""
import json
from pathlib import Path
import sys

import pytest

from pc_optimizer import netlinks, netmetrics, netpolicy, service_status


@pytest.fixture(autouse=True)
def documentation_addresses(monkeypatch):
    # RFC 5737 example addresses stand in for public game servers in these tests only.
    monkeypatch.setattr(netpolicy, 'ALLOW_DOCUMENTATION', True)


ROWS = [
    {"InterfaceAlias": "Ethernet", "InterfaceIndex": 9, "InterfaceDescription": "Realtek PCIe GbE Family Controller",
     "MediaType": "802.3", "PhysicalMediaType": "802.3", "Status": "Up", "LinkSpeed": 1000000000,
     "IPv4Address": "192.168.0.161", "PrefixLength": 24, "IPv4DefaultGateway": "192.168.0.1",
     "InterfaceMetric": 25, "AutomaticMetric": "Enabled"},
    {"InterfaceAlias": "Wi-Fi", "InterfaceIndex": 19, "InterfaceDescription": "Intel(R) Wi-Fi 6 AX201 160MHz",
     "MediaType": "Native 802.11", "PhysicalMediaType": "Native 802.11", "Status": "Up", "LinkSpeed": 1200000000,
     "IPv4Address": "192.168.1.20", "PrefixLength": 24, "IPv4DefaultGateway": "192.168.1.1",
     "InterfaceMetric": 25, "AutomaticMetric": "Enabled"},
    {"InterfaceAlias": "Ethernet 4", "InterfaceIndex": 14, "InterfaceDescription": "Realtek Gaming USB 2.5GbE",
     "MediaType": "802.3", "PhysicalMediaType": "802.3", "Status": "Disconnected", "LinkSpeed": 0,
     "IPv4Address": "169.254.43.31", "PrefixLength": 16, "IPv4DefaultGateway": None,
     "InterfaceMetric": 5, "AutomaticMetric": "Enabled"},
]


def links():
    return netlinks.parse_links(ROWS)


# ---------- detection ----------

def test_parse_keeps_only_routable_links_with_a_gateway():
    found = links()
    assert [l.alias for l in found] == ["Ethernet", "Wi-Fi"]
    assert found[0].kind == "ethernet" and found[1].kind == "wifi"
    assert found[0].automatic_metric is True and found[0].metric == 25


@pytest.mark.parametrize("description,media,kind", [
    ("Remote NDIS based Internet Sharing Device", "802.3", "cellular"),
    ("Apple Mobile Device Ethernet", "802.3", "cellular"),
    ("Generic Mobile Broadband Adapter", "Wireless WAN", "cellular"),
    ("Intel Wi-Fi 6E AX211", "Native 802.11", "wifi"),
    ("Intel I225-V", "802.3", "ethernet"),
    ("Tailscale Tunnel", "", "virtual"),
])
def test_adapter_kind(description, media, kind):
    assert netlinks.adapter_kind(description, media) == kind


def test_same_router_and_different_isp_detection():
    eth, wifi = links()
    assert netlinks.same_router(eth, eth)
    assert not netlinks.same_router(eth, wifi)
    assert netlinks.relationship(eth, wifi, {"Ethernet": "1.2.3.4", "Wi-Fi": "1.2.3.4"}) == "same_isp_egress"
    assert netlinks.relationship(eth, wifi, {"Ethernet": "1.2.3.4", "Wi-Fi": "5.6.7.8"}) == "different_egress"
    assert netlinks.relationship(eth, eth, {}) == "same_router"


@pytest.mark.parametrize("evidence,label", [
    ({"kind": "ethernet", "rdns": "7.sub-192-0-2.myvzw.com"}, "5G/LTE"),
    ({"kind": "cellular"}, "5G/LTE"),
    ({"kind": "ethernet", "rdns": "customer.sttlwax1.pop.starlinkisp.net"}, "Starlink"),
    ({"kind": "ethernet", "hop_ips": ["192.168.1.1", "100.64.0.1"], "median_ms": 38, "jitter_ms": 9}, "Starlink"),
    ({"kind": "ethernet", "hop_ips": ["192.168.1.1", "100.64.0.1"], "median_ms": 12, "jitter_ms": 1}, "CGNAT"),
    ({"kind": "ethernet", "rdns": "pool-1-2-3-4.fios.verizon.net"}, "Fiber"),
    ({"kind": "ethernet", "rdns": "adsl-1-2-3-4.dsl.att.net"}, "DSL"),
    ({"kind": "ethernet", "rdns": "c-1-2-3-4.hsd1.wa.comcast.net"}, "Cable"),
    ({"kind": "ethernet"}, "Unknown"),
])
def test_access_classification(evidence, label):
    result = netlinks.classify_access(evidence)
    assert result["label"] == label
    assert result["reasons"]


def test_discover_runs_hidden_powershell_and_parses_json():
    calls = []
    def run(cmd):
        calls.append(cmd)
        return json.dumps(ROWS)
    found = netlinks.discover(run=run)
    assert len(found) == 2 and "-NoProfile" in calls[0]


# ---------- metrics ----------

def test_stats_loss_jitter_percentiles():
    s = netmetrics.stats([10, 12, None, 14, 10, None])
    assert s["sent"] == 6 and s["received"] == 4
    assert s["loss_pct"] == pytest.approx(33.3, abs=0.1)
    assert s["median_ms"] == 11
    assert s["jitter_ms"] == pytest.approx(3.0)  # |12-10|,|14-10|... only adjacent received pairs: (10,12),(14,10)
    assert netmetrics.stats([])["received"] == 0


def test_score_prefers_stable_over_fast_but_jittery():
    stable = netmetrics.stats([30, 31, 30, 31, 30])
    jittery = netmetrics.stats([15, 60, 14, 70, 16])
    lossy = netmetrics.stats([10, None, 10, None, 10])
    assert netmetrics.score(stable) < netmetrics.score(jittery)
    assert netmetrics.score(stable) < netmetrics.score(lossy)
    assert netmetrics.score(netmetrics.stats([None, None])) == float("inf")


def test_rate_limiter_blocks_bursts():
    clock = [0.0]
    limiter = netmetrics.RateLimiter(per_second=2, burst=2, clock=lambda: clock[0])
    assert limiter.allow() and limiter.allow() and not limiter.allow()
    clock[0] += 0.5
    assert limiter.allow()


def test_ping_from_uses_source_address_and_validates():
    seen = []
    def run(cmd):
        seen.append(cmd)
        return "Reply from 1.1.1.1: bytes=32 time=23ms TTL=57"
    assert netmetrics.ping_from("192.168.0.161", "1.1.1.1", run=run) == 23.0
    assert "-S" in seen[0] and "192.168.0.161" in seen[0]
    with pytest.raises(ValueError):
        netmetrics.ping_from("192.168.0.161", "1.1.1.1; calc", run=run)
    assert netmetrics.ping_from("192.168.0.161", "1.1.1.1", run=lambda c: "Request timed out.") is None


def test_download_is_bounded():
    with pytest.raises(ValueError):
        netmetrics.download_from("192.168.0.161", max_bytes=10 ** 9)


class FakeConn:
    def __init__(self, ip, port, status="ESTABLISHED"):
        self.raddr = type("A", (), {"ip": ip, "port": port})()
        self.status = status


def test_game_endpoints_only_public_and_never_rac_or_lan():
    conns = [FakeConn("203.0.113.5", 27015), FakeConn("192.168.0.50", 27015), FakeConn("100.100.1.2", 41641),
             FakeConn("198.51.100.7", 48765), FakeConn("8.8.8.8", 443, "TIME_WAIT")]
    # 203.0.113.0/24 and 198.51.100.0/24 are documentation ranges; treat them as public for this test.
    got = netmetrics.public_endpoints(conns, allow_documentation=True)
    assert got == ["203.0.113.5"]


# ---------- planning ----------

def metrics_for(eth_score_samples, wifi_samples):
    return {"Ethernet": netmetrics.stats(eth_score_samples), "Wi-Fi": netmetrics.stats(wifi_samples)}


def settings(**kw):
    base = dict(netpolicy.DEFAULTS, multilink_enabled=True)
    base.update(kw)
    return base


def test_off_plans_nothing():
    plan = netpolicy.plan(links(), metrics_for([20] * 5, [30] * 5), settings(multilink_enabled=False), {}, {})
    assert plan["metrics"] == {} and plan["routes"] == []


def test_auto_pins_games_to_most_stable_link_and_bulk_to_other_on_different_isps():
    m = metrics_for([25, 60, 24, 80, 26], [32, 33, 32, 33, 32])  # Ethernet is jittery here
    plan = netpolicy.plan(links(), m, settings(), {"cs2.exe": ["203.0.113.5"]},
                          {"steam.exe": ["198.51.100.9"]}, relationship="different_egress")
    assert plan["game_link"] == "Wi-Fi" and plan["bulk_link"] == "Ethernet"
    assert plan["metrics"][19] < plan["metrics"][9]  # new flows default to the game link
    routes = {(r["prefix"], r["if_index"]) for r in plan["routes"]}
    assert ("203.0.113.5/32", 19) in routes and ("198.51.100.9/32", 9) in routes


def test_same_router_does_not_claim_bandwidth_and_adds_no_bulk_routes():
    plan = netpolicy.plan(links(), metrics_for([20] * 5, [30] * 5), settings(), {"cs2.exe": ["203.0.113.5"]},
                          {"steam.exe": ["198.51.100.9"]}, relationship="same_router")
    assert all(r["prefix"] != "198.51.100.9/32" for r in plan["routes"])
    assert any("does not add internet bandwidth" in n for n in plan["notes"])


def test_prefer_wired_mode():
    plan = netpolicy.plan(links(), metrics_for([40, 90, 40], [20, 20, 20]), settings(multilink_mode="prefer_wired"),
                          {}, {}, relationship="different_egress")
    assert plan["game_link"] == "Ethernet"


def test_per_app_choice_overrides():
    plan = netpolicy.plan(links(), metrics_for([20] * 5, [30] * 5),
                          settings(multilink_mode="per_app", multilink_app_links={"vrchat.exe": "Wi-Fi"}),
                          {"vrchat.exe": ["203.0.113.8"]}, {}, relationship="different_egress")
    assert {"prefix": "203.0.113.8/32", "if_index": 19, "next_hop": "192.168.1.1", "app": "vrchat.exe"} in plan["routes"]


def test_failover_needs_consecutive_bad_windows_and_respects_cooldown():
    fo = netpolicy.Failover(bad_windows=3, cooldown_s=60, clock=lambda: 0)
    bad = netmetrics.stats([None, None, 30, None])
    good = netmetrics.stats([30, 30, 30, 30])
    assert fo.update("Ethernet", bad, "Wi-Fi", good) is None
    assert fo.update("Ethernet", bad, "Wi-Fi", good) is None
    assert fo.update("Ethernet", bad, "Wi-Fi", good) == "Wi-Fi"
    assert fo.update("Wi-Fi", bad, "Ethernet", good) is None  # cooldown holds


def test_script_is_injection_safe_and_uses_active_store():
    plan = {"metrics": {9: 50, 19: 10}, "routes": [{"prefix": "203.0.113.5/32", "if_index": 19, "next_hop": "192.168.1.1", "app": "cs2.exe"}],
            "dscp_apps": ["cs2.exe"]}
    script = netpolicy.apply_script(plan)
    assert "-PolicyStore ActiveStore" in script and "Set-NetIPInterface -InterfaceIndex 9 -AddressFamily IPv4 -InterfaceMetric 50" in script
    assert "PCOptimizer MultiLink cs2.exe" in script and "-DSCPAction 46" in script
    with pytest.raises(ValueError):
        netpolicy.apply_script({"metrics": {"9; rm": 1}, "routes": [], "dscp_apps": []})
    with pytest.raises(ValueError):
        netpolicy.apply_script({"metrics": {}, "routes": [{"prefix": "0.0.0.0/0", "if_index": 9, "next_hop": "192.168.0.1", "app": "x.exe"}], "dscp_apps": []})
    with pytest.raises(ValueError):
        netpolicy.apply_script({"metrics": {}, "routes": [], "dscp_apps": ["a'; Remove-Item C:\\ -r'.exe"]})


def test_journal_records_original_once_and_restores_exactly(tmp_path):
    journal = netpolicy.Journal(tmp_path / "state.json")
    journal.record_originals(links())
    journal.record_originals([netlinks.Link(**{**links()[0].__dict__, "metric": 50, "automatic_metric": False})])
    plan = {"metrics": {9: 50}, "routes": [{"prefix": "203.0.113.5/32", "if_index": 19, "next_hop": "192.168.1.1", "app": "cs2.exe"}],
            "dscp_apps": ["cs2.exe"]}
    journal.record_pending(plan)
    journal.record_applied(plan)
    reloaded = netpolicy.Journal(tmp_path / "state.json")
    script = reloaded.restore_script()
    assert "Set-NetIPInterface -InterfaceIndex 9 -AddressFamily IPv4 -AutomaticMetric Enabled" in script
    assert "Remove-NetRoute -DestinationPrefix '203.0.113.5/32' -InterfaceIndex 19" in script
    assert "Remove-NetQosPolicy -Name 'PCOptimizer MultiLink cs2.exe'" in script
    # Policies that the app did not create are never named in a restore.
    assert "PCOptimizer Game" not in script


def test_restore_of_manual_metric():
    journal = netpolicy.Journal(None)
    journal.record_originals([netlinks.Link(**{**links()[0].__dict__, "metric": 15, "automatic_metric": False})])
    journal.record_pending({"metrics": {9: 50}, "routes": [], "dscp_apps": []})
    assert "Set-NetIPInterface -InterfaceIndex 9 -AddressFamily IPv4 -InterfaceMetric 15" in journal.restore_script()


def test_elevation_goes_through_labeled_wrapper(tmp_path, monkeypatch):
    wrapper = tmp_path / "Invoke-LabeledElevation.ps1"
    wrapper.write_text("")
    seen = []
    def fake_run(cmd):
        seen.append(cmd)
        script = Path(cmd[cmd.index('-Script') + 1])
        assert script.read_text(encoding='utf-8-sig').count('Write-Output 1') == 1
        with open(script.with_suffix('.log'), 'a', encoding='utf-8') as log:
            log.write('RESULT: OK\n')
        return 0
    ok, message = netpolicy.run_elevated("Write-Output 1", "Apply multilink plan", wrapper=wrapper,
                                         work_dir=tmp_path, run=fake_run)
    assert ok and not list(tmp_path.glob('ml-*'))  # script and log are removed afterwards
    joined = " ".join(seen[0])
    assert "-App" in joined and "PC Optimizer" in joined and "-Reason" in joined and "-Wait" in joined
    assert "RunAs" not in joined
    ok, message = netpolicy.run_elevated("x", "y", wrapper=wrapper, work_dir=tmp_path, run=lambda c: 1)
    assert not ok and "declined" in message
    ok, message = netpolicy.run_elevated("x", "y", wrapper=tmp_path / "missing.ps1", work_dir=tmp_path, run=lambda c: 0)
    assert not ok and "helper" in message


# ---------- A/B proof ----------

def test_ab_verdict_requires_measured_gain():
    single = {"loaded_ping": netmetrics.stats([40, 120, 45, 200, 50]), "download_mbit_s": 80}
    dual = {"loaded_ping": netmetrics.stats([30, 32, 31, 33, 30]), "download_mbit_s": 140}
    verdict = netmetrics.ab_verdict(single, dual)
    assert verdict["gain"] is True and verdict["ping_p95_delta_ms"] < 0
    worse = netmetrics.ab_verdict(dual, single)
    assert worse["gain"] is False
    assert netmetrics.ab_verdict(single, None)["gain"] is False


def test_benchmark_refuses_while_game_runs():
    result = netmetrics.ab_benchmark(links(), game_running=lambda: True)
    assert result["status"] == "skipped" and "game" in result["reason"].lower()


def test_benchmark_single_link_reports_no_dual_result():
    result = netmetrics.ab_benchmark(links()[:1], game_running=lambda: False,
                                     ping=lambda src, dst, timeout_ms=800: 30.0,
                                     download=lambda src, max_bytes, timeout=20: 50.0, samples=4, wait=lambda s: None)
    assert result["dual"] is None and result["verdict"]["gain"] is False
    assert "second link" in result["verdict"]["reason"]


# ---------- status feeds and diagnosis ----------

def test_statuspage_and_riot_parsing():
    sp = service_status.parse_statuspage({"status": {"indicator": "major", "description": "Partial outage"}})
    assert sp == {"state": "major", "detail": "Partial outage"}
    riot = service_status.parse_riot({"incidents": [{"titles": [{"locale": "en_US", "content": "Login issues"}]}], "maintenances": []})
    assert riot["state"] == "incident" and "Login issues" in riot["detail"]
    assert service_status.parse_riot({"incidents": [], "maintenances": []})["state"] == "none"


def test_fetch_all_is_cached_and_errors_are_reported(tmp_path):
    calls = []
    def fetch(url, timeout):
        calls.append(url)
        if "discord" in url:
            raise OSError("offline")
        return {"status": {"indicator": "none", "description": "All Systems Operational"}, "incidents": [], "maintenances": []}
    feed = service_status.StatusFeed(cache_path=tmp_path / "s.json", fetch=fetch, clock=lambda: 1000)
    first = feed.refresh()
    n = len(calls)
    feed.refresh()
    assert len(calls) == n  # cached within TTL
    assert any(r["state"] == "error" for r in first.values())


def test_social_feed_needs_owner_token():
    assert service_status.x_recent("steam down", token_reader=lambda: None)["state"] == "not_configured"


@pytest.mark.parametrize("server,neutral,statuses,expect", [
    (netmetrics.stats([150, 160, 155]), netmetrics.stats([20, 21, 20]), {}, "server_or_route"),
    (netmetrics.stats([150, 160, 155]), netmetrics.stats([140, 150, 145]), {}, "local_link"),
    (netmetrics.stats([150, 160, 155]), netmetrics.stats([20, 21, 20]), {"Steam": {"state": "major"}}, "provider_outage"),
    (netmetrics.stats([30, 31, 30]), netmetrics.stats([20, 21, 20]), {}, "healthy"),
])
def test_diagnosis_compares_game_server_to_neutral(server, neutral, statuses, expect):
    assert service_status.diagnose(server, neutral, statuses)["verdict"] == expect


# ---------- controller ----------

class StubSampler:
    def __init__(self, table):
        self.table = table
    def link_stats(self, alias, targets=None):
        return netmetrics.stats(self.table.get(alias, []))
    def start(self):
        pass


def manager(tmp_path, game=False, elevated=None, table=None, links_fn=links):
    from pc_optimizer import multilink
    calls = elevated if elevated is not None else []
    m = multilink.MultiLinkManager(
        settings=dict(netpolicy.DEFAULTS, multilink_enabled=True), discover=links_fn,
        elevate=lambda script, reason: (calls.append((script, reason)) or (True, 'ok')),
        game_running=lambda: game, endpoints=lambda names: {}, clock=lambda: 10_000,
        journal_path=tmp_path / 'state.json',
        sampler=StubSampler(table or {'Ethernet': [20] * 5, 'Wi-Fi': [30] * 5}))
    m.refresh_links(probe_egress=False)
    return m, calls


def test_controller_never_prompts_mid_match(tmp_path):
    m, calls = manager(tmp_path, game=True)
    assert m.tick() is None and calls == []


def test_controller_applies_then_restores_exactly(tmp_path):
    m, calls = manager(tmp_path)
    assert m.tick() is True
    assert "Set-NetIPInterface -InterfaceIndex 9 -AddressFamily IPv4 -InterfaceMetric 10" in calls[0][0]
    ok, _ = m.restore()
    assert ok and "-AutomaticMetric Enabled" in calls[1][0]
    assert not netpolicy.Journal(tmp_path / 'state.json').active


def test_controller_fails_over_when_game_link_disappears(tmp_path):
    m, calls = manager(tmp_path)
    m.tick()
    m.discover = lambda: links()[1:]
    m.refresh_links(probe_egress=False)
    before = len(calls)
    assert m.tick() is True
    # Windows drops the lost link's default route itself, so no UAC prompt is needed.
    assert len(calls) == before and m.last_plan["game_link"] == "Wi-Fi"
    assert m.tick() is None or len(calls) == before


# ---------- UI ----------

def test_network_links_tab_builds_and_renders(tmp_path):
    import tkinter as tk
    from pc_optimizer import netlink_ui
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('No display')
    root.withdraw(); root.geometry('+1960+40')
    try:
        m, _ = manager(tmp_path)
        m.sampler.snapshot = lambda: {}
        tab = netlink_ui.NetworkLinks(root, manager=m)
        tab.render({'Discord': {'state': 'none', 'detail': 'ok'}})
        assert len(tab.tree.get_children()) == 2
        assert 'Wi-Fi' in tab.link_choice.cget('values')
    finally:
        root.destroy()


def test_format_ab_reports_both_cases():
    from pc_optimizer import netlink_ui
    s = netmetrics.stats([30] * 4)
    text = netlink_ui.format_ab(dict(status='measured', single=dict(link='Ethernet', idle_ping=s, loaded_ping=s, download_mbit_s=50),
                                     dual=dict(game_link='Ethernet', bulk_link='Wi-Fi', loaded_ping=s, download_mbit_s=90),
                                     verdict=dict(gain=False, reason='x')))
    assert 'A (single link Ethernet)' in text and 'B (games on Ethernet' in text and 'NO GAIN' in text
    assert 'skipped' in netlink_ui.format_ab(dict(status='skipped', reason='game'))


# ---------- review fixes ----------

def test_sampler_shares_budget_across_links():
    probes = []
    sampler = netmetrics.Sampler(links, lambda: ["1.1.1.1", "8.8.8.8", "192.168.0.1"],
                                 ping=lambda src, dst: probes.append(src) or 20.0)
    sampler.limiter = netmetrics.RateLimiter(per_second=0, burst=2)
    sampler.sample_once()
    sampler.limiter = netmetrics.RateLimiter(per_second=0, burst=2)
    sampler.sample_once()
    assert {"192.168.0.161", "192.168.1.20"} <= set(probes)


def test_link_stats_do_not_treat_target_mix_as_jitter():
    sampler = netmetrics.Sampler(links, lambda: [], ping=None)
    from collections import deque
    sampler.history = {("Ethernet", "192.168.0.1"): deque([1, 1, 1]), ("Ethernet", "1.1.1.1"): deque([40, 40, 40])}
    assert sampler.link_stats("Ethernet")["jitter_ms"] == 0


def test_no_change_until_both_links_are_measured():
    plan = netpolicy.plan(links(), metrics_for([20] * 2, [30] * 5), settings(), {}, {}, relationship="different_egress")
    assert plan["metrics"] == {} and plan["game_link"] is None


def test_routes_are_capped():
    many = [f"203.0.113.{n}" for n in range(1, 200)]
    plan = netpolicy.plan(links(), metrics_for([20] * 5, [30] * 5), settings(), {}, {"qbittorrent.exe": many, "chrome.exe": many},
                          relationship="different_egress")
    assert len(plan["routes"]) <= netpolicy.MAX_ROUTES_PER_APP * 2 <= netpolicy.MAX_ROUTES


def test_declined_uac_backs_off_then_pauses(tmp_path):
    from pc_optimizer import multilink
    clock = [0.0]
    calls = []
    m = multilink.MultiLinkManager(settings=dict(netpolicy.DEFAULTS, multilink_enabled=True), discover=links,
                                   elevate=lambda s, r: calls.append(r) or (False, 'declined'), game_running=lambda: False,
                                   endpoints=lambda names: {}, clock=lambda: clock[0], journal_path=tmp_path / 's.json',
                                   sampler=StubSampler({'Ethernet': [20] * 5, 'Wi-Fi': [30] * 5}))
    m.refresh_links(probe_egress=False)
    m.tick(); m.tick()
    assert len(calls) == 1  # no retry inside the back off window
    clock[0] += multilink.APPLY_GAP_S * 2
    m.tick()
    clock[0] += 10 ** 6
    m.tick()
    assert len(calls) == 2 and "paused" in m.message


def test_partial_apply_is_journaled_before_elevating(tmp_path):
    seen = {}
    m, _ = manager(tmp_path)
    m.endpoints = lambda names: {"cs2.exe": ["203.0.113.5"]} if "cs2.exe" in names else {}
    def elevate(script, reason):
        seen["routes"] = list(netpolicy.Journal(tmp_path / 'state.json').state["routes"])
        return False, "fail"
    m.elevate = elevate
    m.tick()
    assert seen["routes"] == [{"prefix": "203.0.113.5/32", "if_index": 9}]


def test_failed_restore_keeps_the_record(tmp_path):
    m, calls = manager(tmp_path)
    m.tick()
    m.elevate = lambda s, r: (False, "declined")
    ok, message = m.restore()
    assert not ok and netpolicy.Journal(tmp_path / 'state.json').network_active and "retried" in message


def test_journal_tolerates_tampering(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"originals": {"9; rm": {"metric": 1}, "9": {"metric": 25, "automatic": True}},
                                "routes": [{"prefix": "0.0.0.0/0", "if_index": 9}, "junk", {"prefix": "203.0.113.5/32", "if_index": 9}],
                                "policies": ["Other Policy", "PCOptimizer MultiLink a'b.exe", "PCOptimizer MultiLink cs2.exe"]}))
    journal = netpolicy.Journal(path)
    script = journal.restore_script()
    assert "0.0.0.0" not in script and "Other Policy" not in script and "a'b" not in script
    assert "203.0.113.5/32" in script and "PCOptimizer MultiLink cs2.exe" in script
    path.write_text("[1, 2]")
    assert netpolicy.Journal(path).state["routes"] == []


def test_only_changed_interfaces_are_recorded():
    journal = netpolicy.Journal(None)
    journal.record_originals(links(), changed_indexes={9})
    assert list(journal.state["originals"]) == ["9"]


def test_exe_and_gateway_validation_edges():
    with pytest.raises(ValueError):
        netpolicy._exe("cs2.exe\n")
    with pytest.raises(ValueError):
        netpolicy._gateway("127.0.0.1")
    assert netpolicy._gateway("100.64.0.1") == "100.64.0.1"
    assert netpolicy.label("a\"b'c\\d\n") == "abcd"


def test_download_guard_script_and_exact_restore(tmp_path):
    script = netpolicy.guard_script(20, 60)
    assert "DOMaxBackgroundDownloadBandwidth' -Type DWord -Value 2500" in script
    assert "DOMaxForegroundDownloadBandwidth' -Type DWord -Value 7500" in script
    assert "PCOptimizer Guard onedrive.exe" in script and "-ThrottleRateActionBitsPerSecond 20000000" in script
    journal = netpolicy.Journal(tmp_path / "s.json")
    journal.record_guard({"DOMaxBackgroundDownloadBandwidth": None, "DOMaxForegroundDownloadBandwidth": 900})
    restore = journal.restore_script(network=False, guard=True)
    assert "Remove-ItemProperty -Path" in restore and "-Name 'DOMaxBackgroundDownloadBandwidth'" in restore
    assert "-Name 'DOMaxForegroundDownloadBandwidth' -Type DWord -Value 900" in restore
    assert "Remove-NetQosPolicy -Name 'PCOptimizer Guard onedrive.exe'" in restore
    assert "Set-NetIPInterface" not in restore


def test_guard_through_manager(tmp_path):
    m, calls = manager(tmp_path)
    m.read_do_policy = lambda: {"DOMaxBackgroundDownloadBandwidth": None, "DOMaxForegroundDownloadBandwidth": None}
    ok, message = m.set_download_guard(True)
    assert ok and "Download guard on" in message and m.journal.guard_active
    ok, _ = m.set_download_guard(False)
    assert ok and not m.journal.guard_active and "Remove-ItemProperty" in calls[-1][0]


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows share modes')
def test_locked_script_cannot_be_replaced(tmp_path):
    target = tmp_path / "x.ps1"
    target.write_text("original")
    lock = netpolicy._LockedFile(target)
    try:
        with pytest.raises(OSError):
            target.write_text("swapped")
        with pytest.raises(OSError):
            target.unlink()
        assert target.read_text() == "original"
    finally:
        lock.close()


def test_x_token_never_follows_redirects():
    from pc_optimizer import service_status
    opener_handlers = service_status._NoRedirect().redirect_request(None, None, 302, "Found", {}, "http://evil.example/")
    assert opener_handlers is None
