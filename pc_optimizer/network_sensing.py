"""Read only game endpoint, WiFi, and cellular capability evidence.

The WiFi path uses the current Native WiFi connection only. It never requests a
wireless scan, enables location, changes an adapter, or converts percentages to
invented RSSI values. Cellular radio metrics require a supported modem provider.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import ipaddress
import sys
import threading
import time
from typing import Any, Optional

import psutil

from . import hardware


PHY_TYPES = {
    1: "802.11 FHSS", 2: "802.11 DSSS", 3: "802.11 infrared", 4: "802.11a",
    5: "802.11b", 6: "802.11g", 7: "802.11n", 8: "802.11ac",
    10: "802.11ax", 11: "802.11be",
}


def endpoint_scope(address: str) -> str:
    """Classify an address without calling it a confirmed game server."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return "invalid"
    if ip.is_loopback:
        return "loopback"
    if ip.is_private:
        return "private"
    if ip.is_global:
        return "public"
    return "other"


def discover_endpoints(pid: Optional[int]) -> dict[str, Any]:
    """Return process attributed socket candidates, including UDP when exposed."""
    rows: list[dict[str, Any]] = []
    error = None
    if not pid:
        return {"status": "no_process", "endpoints": [], "error": None}
    try:
        process = psutil.Process(int(pid))
        for connection in process.net_connections(kind="inet"):
            if not connection.raddr:
                continue
            address = str(connection.raddr.ip)
            scope = endpoint_scope(address)
            if scope in ("invalid", "loopback", "other"):
                continue
            protocol = "TCP" if connection.type == 1 else "UDP" if connection.type == 2 else str(connection.type)
            rows.append({
                "address": address, "port": int(connection.raddr.port), "protocol": protocol,
                "scope": scope, "status": str(connection.status or "datagram"),
                "identity": "Process attributed remote socket candidate, not confirmed game server",
            })
    except (psutil.Error, OSError, AttributeError) as exc:
        error = str(exc)[:300]
    unique = list({(row["protocol"], row["address"], row["port"]): row for row in rows}.values())
    unique.sort(key=lambda row: (row["scope"] != "public", row["protocol"], row["address"], row["port"]))
    return {
        "timestamp": datetime.now().astimezone().isoformat(), "pid": int(pid),
        "status": "candidates" if unique else "unavailable", "candidates": unique[:32],
        "source": "psutil process socket inventory",
        "udp_limit": "Windows socket inventory often omits UDP remote addresses. PID scoped Kernel Network ETW is required for those flows and is not active in this release.",
        "error": error,
    }


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class _DOT11_SSID(ctypes.Structure):
    _fields_ = [("uSSIDLength", wintypes.ULONG), ("ucSSID", ctypes.c_ubyte * 32)]


class _WLAN_ASSOCIATION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("dot11Ssid", _DOT11_SSID), ("dot11BssType", ctypes.c_int),
        ("ucDot11Bssid", ctypes.c_ubyte * 6), ("dot11PhyType", ctypes.c_int),
        ("uDot11PhyIndex", wintypes.ULONG), ("wlanSignalQuality", wintypes.ULONG),
        ("ulRxRate", wintypes.ULONG), ("ulTxRate", wintypes.ULONG),
    ]


class _WLAN_SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("bSecurityEnabled", wintypes.BOOL), ("bOneXEnabled", wintypes.BOOL),
                ("dot11AuthAlgorithm", ctypes.c_int), ("dot11CipherAlgorithm", ctypes.c_int)]


class _WLAN_CONNECTION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("isState", ctypes.c_int), ("wlanConnectionMode", ctypes.c_int),
        ("strProfileName", wintypes.WCHAR * 256),
        ("wlanAssociationAttributes", _WLAN_ASSOCIATION_ATTRIBUTES),
        ("wlanSecurityAttributes", _WLAN_SECURITY_ATTRIBUTES),
    ]


class _WLAN_INTERFACE_INFO(ctypes.Structure):
    _fields_ = [("InterfaceGuid", _GUID), ("strInterfaceDescription", wintypes.WCHAR * 256),
                ("isState", ctypes.c_int)]


class _WLAN_INTERFACE_INFO_LIST(ctypes.Structure):
    _fields_ = [("dwNumberOfItems", wintypes.DWORD), ("dwIndex", wintypes.DWORD),
                ("InterfaceInfo", _WLAN_INTERFACE_INFO * 1)]


def _native_wifi() -> list[dict[str, Any]]:
    """Query connected interfaces through wlanapi without SSID or BSSID retention."""
    if sys.platform != "win32":
        return []
    wlan = ctypes.WinDLL("wlanapi", use_last_error=True)
    # Explicit native signatures preserve handles and pointers on Windows x64.
    wlan.WlanOpenHandle.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.HANDLE)]
    wlan.WlanEnumInterfaces.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(_WLAN_INTERFACE_INFO_LIST))]
    wlan.WlanQueryInterface.argtypes = [wintypes.HANDLE, ctypes.POINTER(_GUID), ctypes.c_int, ctypes.c_void_p,
                                       ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
    wlan.WlanCloseHandle.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    wlan.WlanFreeMemory.argtypes = [ctypes.c_void_p]
    wlan.WlanFreeMemory.restype = None
    for name in ("WlanOpenHandle", "WlanEnumInterfaces", "WlanQueryInterface", "WlanCloseHandle"):
        getattr(wlan, name).restype = wintypes.DWORD
    handle = wintypes.HANDLE()
    negotiated = wintypes.DWORD()
    if wlan.WlanOpenHandle(2, None, ctypes.byref(negotiated), ctypes.byref(handle)) != 0:
        return []
    rows = []
    try:
        listing = ctypes.POINTER(_WLAN_INTERFACE_INFO_LIST)()
        if wlan.WlanEnumInterfaces(handle, None, ctypes.byref(listing)) != 0 or not listing:
            return []
        try:
            infos = ctypes.cast(
                ctypes.addressof(listing.contents) + _WLAN_INTERFACE_INFO_LIST.InterfaceInfo.offset,
                ctypes.POINTER(_WLAN_INTERFACE_INFO * listing.contents.dwNumberOfItems),
            ).contents
            for info in infos:
                row = {
                    "adapter": info.strInterfaceDescription, "connected": info.isState == 1,
                    "signal_percent": None, "rssi_dbm": None, "channel": None,
                    "receive_mbps": None, "transmit_mbps": None, "band": None,
                    "phy_type": None, "source": "Windows Native WiFi current connection",
                }
                if info.isState == 1:
                    size = wintypes.DWORD()
                    value_type = wintypes.DWORD()
                    connection = ctypes.c_void_p()
                    result = wlan.WlanQueryInterface(
                        handle, ctypes.byref(info.InterfaceGuid), 7, None,
                        ctypes.byref(size), ctypes.byref(connection), ctypes.byref(value_type),
                    )
                    if result == 0 and connection.value:
                        try:
                            if size.value < ctypes.sizeof(_WLAN_CONNECTION_ATTRIBUTES):
                                raise ValueError("Windows returned incomplete WiFi connection attributes")
                            attributes = ctypes.cast(connection, ctypes.POINTER(_WLAN_CONNECTION_ATTRIBUTES)).contents
                            association = attributes.wlanAssociationAttributes
                            row.update({
                                "signal_percent": int(association.wlanSignalQuality),
                                "receive_mbps": round(association.ulRxRate / 1000, 1),
                                "transmit_mbps": round(association.ulTxRate / 1000, 1),
                                "phy_type": PHY_TYPES.get(association.dot11PhyType, f"PHY code {association.dot11PhyType}"),
                            })
                        finally:
                            wlan.WlanFreeMemory(connection)
                    for opcode, field, valid in (
                        (8, "channel", lambda value: 0 < value < 1000),
                        (0x10000102, "rssi_dbm", lambda value: -130 <= value < 0),
                    ):
                        data = ctypes.c_void_p()
                        result = wlan.WlanQueryInterface(
                            handle, ctypes.byref(info.InterfaceGuid), opcode, None,
                            ctypes.byref(size), ctypes.byref(data), ctypes.byref(value_type),
                        )
                        if result == 0 and data.value:
                            try:
                                if size.value < ctypes.sizeof(ctypes.c_long):
                                    continue
                                measured = int(ctypes.cast(data, ctypes.POINTER(ctypes.c_long)).contents.value)
                                if valid(measured):
                                    row[field] = measured
                            finally:
                                wlan.WlanFreeMemory(data)
                rows.append(row)
        finally:
            wlan.WlanFreeMemory(listing)
    finally:
        wlan.WlanCloseHandle(handle, None)
    return rows


def get_wifi_snapshot() -> dict[str, Any]:
    """Return current WiFi metrics with no network scan and no location request."""
    try:
        rows = _native_wifi()
        return {
            "timestamp": datetime.now().astimezone().isoformat(),
            "status": "measured" if any(row["connected"] for row in rows) else "unavailable",
            "interfaces": rows,
            "limits": "Current connection only. Signal percent is not converted to dBm. Channel alone does not establish the exact band. No scan, SSID, BSSID, or location is retained.",
        }
    except (OSError, AttributeError, ValueError) as exc:
        return {"timestamp": datetime.now().astimezone().isoformat(), "status": "unavailable",
                "interfaces": [], "error": str(exc)[:300]}


def get_cellular_snapshot() -> dict[str, Any]:
    """Detect possible adapters while leaving restricted modem metrics unavailable."""
    payload = hardware._run_ps_json(
        "Get-CimInstance Win32_NetworkAdapter | Where-Object { $_.PhysicalAdapter -eq $true } | "
        "Select-Object Name,NetEnabled | ConvertTo-Json"
    )
    rows = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
    # Match whole technology tokens so Realtek Ethernet is never mistaken for LTE.
    tokens = ("wwan", "mobile broadband", "cellular", "lte", "5g", "fibocom", "quectel")
    def is_cellular(row: dict[str, Any]) -> bool:
        name = str(row.get("Name", "")).lower()
        words = set(__import__("re").findall(r"[a-z0-9]+", name))
        return any(token in words if token.isalnum() else token in name for token in tokens)
    adapters = [{"name": str(row.get("Name") or "Mobile broadband adapter"), "enabled": row.get("NetEnabled")}
                for row in rows if is_cellular(row)]
    return {
        "timestamp": datetime.now().astimezone().isoformat(),
        "status": "adapter_detected_metrics_unavailable" if adapters else "no_supported_adapter",
        "adapters": adapters, "data_class": None, "provider": None,
        "rsrp_dbm": None, "rsrq_db": None, "sinr_db": None, "rssi_dbm": None,
        "source": "Windows network adapter inventory only",
        "limits": "RSRP, RSRQ, SINR, serving cell, and tower details require a supported MBIM or vendor provider. Ordinary phone tethering does not expose these metrics. No barrier or line of sight conclusion is inferred.",
    }


def placement_observation(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare repeated placements without claiming physical obstacle detection."""
    valid = [row for row in samples if isinstance(row.get("signal_percent"), (int, float))]
    if len(valid) < 3:
        return {"status": "insufficient", "detail": "Record at least three samples at each marked placement."}
    signals = [float(row["signal_percent"]) for row in valid]
    return {
        "status": "observation", "minimum_signal_percent": min(signals),
        "maximum_signal_percent": max(signals), "signal_range_percent": max(signals) - min(signals),
        "detail": "Signal variation can guide repeat placement tests. It cannot identify a wall, tower location, interference source, or line of sight by itself.",
    }


class WirelessSensorCache:
    """Throttle current connection queries, primarily for benchmark sampling."""

    def __init__(self, interval_seconds: float = 15.0):
        self.interval_seconds = interval_seconds
        self._last_at = 0.0
        self._last: dict[str, Any] = {"status": "not_collected", "interfaces": []}
        self._lock = threading.Lock()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if now - self._last_at >= self.interval_seconds:
                self._last = get_wifi_snapshot()
                self._last_at = now
            return self._last
