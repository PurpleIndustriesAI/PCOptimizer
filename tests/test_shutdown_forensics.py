"""Shutdown and crash classification must follow the evidence: no 'power loss' without proof."""
from datetime import datetime, timedelta, timezone

import pytest

from pc_optimizer import shutdown_forensics as sf

T0 = datetime(2026, 10, 29, 1, 8, tzinfo=timezone.utc)


def kp41(**data):
    base = dict(BugcheckCode='0', PowerButtonTimestamp='0', SleepInProgress='0', LongPowerButtonPressDetected='false')
    base.update(data)
    return dict(id=41, provider='Microsoft-Windows-Kernel-Power', time=T0, data=base)


# ---------- Windows ----------

@pytest.mark.parametrize('data,kind,confidence', [
    (dict(PowerButtonTimestamp='134377347217351710'), 'forced_power_button', 'high'),
    (dict(LongPowerButtonPressDetected='true'), 'forced_power_button', 'high'),
    (dict(BugcheckCode='278'), 'crash_bugcheck', 'high'),
    (dict(SleepInProgress='4'), 'failed_resume_from_sleep', 'medium'),
    (dict(), 'power_loss_or_hard_reset', 'medium'),
])
def test_kernel_power_41_classification(data, kind, confidence):
    incident = sf.classify_windows(kp41(**data), [])
    assert incident['kind'] == kind and incident['confidence'] == confidence
    assert incident['evidence']


def test_bugcheck_code_is_shown_in_hex_with_its_name():
    incident = sf.classify_windows(kp41(BugcheckCode='278'), [])
    assert '0x116' in incident['detail'] and 'VIDEO_TDR_FAILURE' in incident['detail']


def test_power_loss_estimates_real_time_from_last_event_before_boot():
    before = [dict(id=7036, provider='Service Control Manager', time=T0 - timedelta(minutes=40)),
              dict(id=10016, provider='DCOM', time=T0 - timedelta(minutes=12))]
    incident = sf.classify_windows(kp41(), before)
    assert incident['last_alive'] == (T0 - timedelta(minutes=12)).isoformat()


def test_planned_shutdowns_are_never_incidents():
    events = [dict(id=1074, provider='User32', time=T0, data={'param5': 'Restart'}),
              dict(id=13, provider='Microsoft-Windows-Kernel-General', time=T0)]
    assert sf.incidents_windows(events) == []


def test_whea_errors_are_counted_and_attached():
    events = [kp41()] + [dict(id=17, provider='Microsoft-Windows-WHEA-Logger', time=T0 - timedelta(hours=1))] * 3
    found = sf.incidents_windows(events)
    assert len(found) == 1 and found[0]['context']['whea_corrected_24h'] == 3


def test_windows_xml_is_parsed_without_assumptions():
    xml = ('<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System>'
           '<Provider Name="Microsoft-Windows-Kernel-Power"/><EventID>41</EventID>'
           '<TimeCreated SystemTime="2026-10-29T01:08:12.1234567Z"/></System><EventData>'
           '<Data Name="BugcheckCode">0</Data><Data Name="PowerButtonTimestamp">5</Data></EventData></Event>')
    event = sf.parse_event_xml(xml)
    assert event['id'] == 41 and event['data']['PowerButtonTimestamp'] == '5'
    assert event['time'] == datetime(2026, 10, 29, 1, 8, 12, 123456, tzinfo=timezone.utc)


# ---------- Linux ----------

def journal(*lines):
    return [dict(MESSAGE=m, _COMM=c) for c, m in lines]


def test_linux_clean_shutdown():
    tail = journal(('systemd', 'Reached target System Power Off.'), ('systemd-journald', 'Journal stopped'))
    assert sf.classify_linux_boot('b1', tail, [])['kind'] == 'clean'


def test_linux_kernel_panic_and_oops():
    assert sf.classify_linux_boot('b1', journal(('kernel', 'Kernel panic - not syncing: Fatal exception')), [])['kind'] == 'crash_kernel_panic'
    assert sf.classify_linux_boot('b1', journal(('kernel', 'BUG: unable to handle page fault')), [])['kind'] == 'crash_kernel_panic'


def test_linux_abrupt_end_is_not_called_a_power_loss_without_proof():
    incident = sf.classify_linux_boot('b1', journal(('NetworkManager', 'dhcp4 lease renewed')), [])
    assert incident['kind'] == 'abrupt_end_unknown_cause' and incident['confidence'] == 'low'


def test_linux_pstore_panic_upgrades_confidence():
    incident = sf.classify_linux_boot('b1', journal(('cron', 'x')), ['dmesg-ramoops-0'])
    assert incident['kind'] == 'crash_kernel_panic' and incident['confidence'] == 'high'


def test_linux_power_key_logind():
    tail = journal(('systemd-logind', 'Power key pressed short.'), ('systemd-logind', 'Powering off...'))
    assert sf.classify_linux_boot('b1', tail, [])['kind'] == 'clean'


# ---------- macOS ----------

@pytest.mark.parametrize('code,kind', [(5, 'clean'), (3, 'forced_power_button'), (0, 'power_loss'),
                                        (-128, 'unknown_code'), (-60, 'unknown_code')])
def test_mac_shutdown_cause_codes(code, kind):
    assert sf.classify_mac_cause(code, T0)['kind'] == kind


def test_mac_log_lines_are_parsed():
    out = ('2026-10-29 01:08:12.000000+0000 0x1 Default 0x0 0 0 kernel: Previous shutdown cause: 3\n'
           '2026-10-28 09:00:00.000000+0000 0x1 Default 0x0 0 0 kernel: Previous shutdown cause: 5\n')
    causes = sf.parse_mac_causes(out)
    assert [c for _, c in causes] == [3, 5]


# ---------- report ----------

def test_report_counts_and_never_mislabels():
    incidents = [sf.classify_windows(kp41(PowerButtonTimestamp='9'), []), sf.classify_windows(kp41(), [])]
    summary = sf.summarize(incidents)
    assert summary['forced_power_button'] == 1 and summary['power_loss_or_hard_reset'] == 1
    html = sf.render_html(incidents, summary, dict(host='test', platform='windows', days=14))
    assert '<svg' in html and 'forced' in html.lower() and 'http' not in html.split('<body')[0]
