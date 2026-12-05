"""Sensors that do not exist must read as unavailable, never as an invented number."""
import subprocess

from pc_optimizer import hardware


def no_sensor(monkeypatch):
    monkeypatch.setattr(hardware.sys, 'platform', 'win32')
    monkeypatch.setattr(hardware, '_run_ps_json', lambda *a, **k: None)


def test_cpu_temperature_is_unavailable_without_a_sensor(monkeypatch):
    no_sensor(monkeypatch)
    value, source = hardware._get_cpu_temperature()
    assert value is None
    assert 'unavailable' in source.lower()


def test_cpu_specs_report_unavailable_status(monkeypatch):
    no_sensor(monkeypatch)
    cpu = hardware.get_cpu_specs()
    assert cpu['temperature_c'] is None
    assert 'unavailable' in cpu['temp_status'].lower()


def test_acpi_zone_is_not_mislabeled_as_cpu(monkeypatch):
    monkeypatch.setattr(hardware.sys, 'platform', 'win32')
    monkeypatch.setattr(hardware, '_run_ps_json', lambda *a, **k: {'CurrentTemperature': 3232})
    assert hardware._get_cpu_temperature()[0] is None


def test_gpu_values_are_unavailable_when_nvidia_smi_fails(monkeypatch):
    def fail(*a, **k):
        raise FileNotFoundError('nvidia-smi')
    monkeypatch.setattr(hardware.subprocess, 'check_output', fail)
    gpu = hardware.get_gpu_specs()
    assert gpu['temperature_c'] is None and gpu['power_watts'] is None and gpu['core_clock_mhz'] is None
    assert 'unavailable' in gpu['status'].lower()


def test_drive_temperature_and_health_come_from_windows(monkeypatch):
    monkeypatch.setattr(hardware.sys, 'platform', 'win32')
    disks = [{'DeviceId': 0, 'FriendlyName': 'NVMe Disk', 'BusType': 17, 'MediaType': 4, 'Size': 512 * 1024 ** 3,
              'HealthStatus': 'Warning', 'OperationalStatus': 'Degraded'}]
    monkeypatch.setattr(hardware, '_run_ps_json', lambda cmd, *a, **k: disks if 'Get-PhysicalDisk' in cmd else None)
    drive = hardware.get_storage_specs()[0]
    assert drive['temperature_c'] is None
    assert 'Warning' in drive['health']


def test_all_temperatures_mark_missing_sensors(monkeypatch):
    no_sensor(monkeypatch)
    monkeypatch.setattr(hardware.subprocess, 'check_output', lambda *a, **k: (_ for _ in ()).throw(subprocess.SubprocessError()))
    temps = hardware.get_all_temperatures()
    cpu = next(t for t in temps if 'CPU' in t['component'])
    assert cpu['temperature_c'] is None and cpu['status'] == 'Unavailable'


def test_format_helpers():
    assert hardware.format_temp(None) == 'unavailable'
    assert hardware.format_temp(47) == '47°C'
    assert hardware.format_value(None, ' W') == 'unavailable'
    assert hardware.format_value(55.4, ' W', '{:.0f}') == '55 W'
