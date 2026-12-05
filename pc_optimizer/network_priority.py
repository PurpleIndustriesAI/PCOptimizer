"""Verified, reversible game network prioritization.

Windows QoS marks game packets DSCP 46 when an elevated policy can be created.
This requests preferential handling; it cannot guarantee latency or override the
game server's/ISP's behavior. Background rclone throttling is reported separately.
"""
import base64
import json
import logging
import subprocess
import sys
import time
import urllib.request
import psutil
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)
POLICY_PREFIX = "PCOptimizer Game "
# A failed policy (usually: not elevated) is not retried for this long, so the
# game cycle does not spawn a failing PowerShell every few seconds.
QOS_FAILURE_BACKOFF_S = 600.0
SENSITIVE_GAME_SUBSTRINGS = (
    "reclaimer",
    "reach",
    "mcc-win64-shipping",
    "halo",
)


def _is_sensitive_multiplayer_game(executable: str) -> bool:
    if not executable:
        return False
    exe_lower = executable.lower()
    return any(sub in exe_lower for sub in SENSITIVE_GAME_SUBSTRINGS)


def _is_elevated() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (OSError, AttributeError):
        return False


class NetworkPriorityManager:
    def __init__(self, runner=None, is_elevated=None):
        self._run = runner or self._run_powershell
        # The elevation precheck only exists to avoid starting a real PowerShell that will fail;
        # an injected runner (tests, dry runs) is always called.
        self._is_elevated = is_elevated or (_is_elevated if runner is None else (lambda: True))
        self._failed_until: Dict[int, float] = {}
        self.active_policy: Optional[str] = None
        self._active_pid: Optional[int] = None
        self._active_executable: Optional[str] = None
        self._last_verify = 0.0
        self._restore_retry_at = 0.0
        self._restore_result = {}
        self._rclone_original_rate: Optional[str] = None
        self._rclone_retry_at = 0.0
        self._rclone_result: Dict[str, Any] = {"status": "inactive"}
        self.last_result: Dict[str, Any] = {"status": "inactive"}

    @staticmethod
    def _run_powershell(script: str) -> subprocess.CompletedProcess:
        script = "$ProgressPreference='SilentlyContinue'; " + script
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        return subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True, text=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )

    @staticmethod
    def _ps_quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def apply(self, pid: int, executable: str) -> Dict[str, Any]:
        if not executable:
            return self._record({"status": "unavailable", "qos_applied": False,
                                 "reason": "Game executable path is unavailable."})
        if sys.platform != "win32":
            return self._record({"status": "unsupported", "qos_applied": False,
                                 "reason": "Windows QoS policies require Windows."})
        if _is_sensitive_multiplayer_game(executable):
            self.restore_qos()
            data = {"status": "bypassed_sensitive_game", "qos_applied": False,
                    "game_pid": pid, "dscp": 0,
                    "reason": "DSCP packet header modification bypassed to protect game netcode and server anti-cheat."}
            if self._active_pid != pid:
                log.info("Game network QoS bypassed for sensitive anti-cheat game: PID=%s executable=%s", pid, executable)
            self._active_pid = pid
            self._active_executable = executable
            data["rclone"] = self._set_rclone_limit("250k")
            return self._record(data)
        if time.monotonic() < self._failed_until.get(pid, 0.0):
            return self.last_result
        if not self._is_elevated():
            self._failed_until[pid] = time.monotonic() + QOS_FAILURE_BACKOFF_S
            data = {"status": "skipped", "qos_applied": False, "game_pid": pid,
                    "reason": "Windows QoS policies need an elevated PC Optimizer; skipped without starting PowerShell.",
                    "action": "Run PC Optimizer elevated to create the Windows QoS policy."}
            log.info("Game network QoS skipped for PID %s: not elevated (next check in %.0f s)", pid, QOS_FAILURE_BACKOFF_S)
            data["rclone"] = self._set_rclone_limit("250k")
            return self._record(data)
        restoration = self.restore_qos()
        if restoration.get("status") == "restore_failed":
            return self._record({**restoration, "qos_applied": False, "game_pid": pid})
        name = f"{POLICY_PREFIX}{pid}"
        script = (
            "$ErrorActionPreference='Stop'; "
            f"$prefix = {self._ps_quote(POLICY_PREFIX)}; "
            f"$current = {self._ps_quote(name)}; "
            "Get-NetQosPolicy -ErrorAction SilentlyContinue | "
            "Where-Object { $_.Name.StartsWith($prefix) -and $_.Name -ne $current } | "
            "Remove-NetQosPolicy -Confirm:$false -ErrorAction Stop; "
            # A crashed controller can leave the same scoped policy behind.
            # Remove only our exact PID-scoped policy before recreating it.
            f"Get-NetQosPolicy -Name {self._ps_quote(name)} -ErrorAction SilentlyContinue | "
            "Remove-NetQosPolicy -Confirm:$false -ErrorAction Stop; "
            f"New-NetQosPolicy -Name {self._ps_quote(name)} "
            f"-AppPathNameMatchCondition {self._ps_quote(executable)} -DSCPAction 46 | Out-Null; "
            f"$p=Get-NetQosPolicy -Name {self._ps_quote(name)}; "
            "if ($null -eq $p -or $p.DSCPAction -ne 46) { throw 'QoS policy verification failed' }; "
            "'applied'"
        )
        try:
            result = self._run(script)
            if result.returncode != 0:
                reason = (result.stderr or result.stdout or "Windows QoS policy failed").strip()[:1000]
                raise RuntimeError(reason)
            self.active_policy = name
            self._active_pid = pid
            self._active_executable = executable
            self._last_verify = time.monotonic()
            data = {"status": "applied", "qos_applied": True, "policy": name,
                    "dscp": 46, "game_pid": pid,
                    "limits": "DSCP requests priority; it does not guarantee lower ping."}
            log.info("Game network QoS verified: PID=%s DSCP=46 executable=%s", pid, executable)
        except Exception as exc:
            data = {"status": "failed", "qos_applied": False, "game_pid": pid,
                    "reason": str(exc), "action": "Run PC Optimizer elevated to create the Windows QoS policy."}
            self._failed_until[pid] = time.monotonic() + QOS_FAILURE_BACKOFF_S
            log.error("Game network QoS failed for PID %s (retry in %.0f s): %s", pid, QOS_FAILURE_BACKOFF_S, exc)
        data["rclone"] = self._set_rclone_limit("250k")
        return self._record(data)

    def verify(self) -> Dict[str, Any]:
        """Read back the active policy periodically and repair unexpected removal."""
        if not self.active_policy:
            return self.last_result
        if time.monotonic() < self._failed_until.get(self._active_pid, 0.0):
            return self.last_result
        if time.monotonic() - self._last_verify < 300:
            return self.last_result
        self._last_verify = time.monotonic()
        script = (
            f"$p=Get-NetQosPolicy -Name {self._ps_quote(self.active_policy)} -ErrorAction Stop; "
            "if ($null -eq $p -or $p.DSCPAction -ne 46) { throw 'QoS policy verification failed' }; 'verified'"
        )
        try:
            result = self._run(script)
            if result.returncode != 0 or "verified" not in result.stdout:
                raise RuntimeError((result.stderr or result.stdout or "QoS policy was not verified").strip()[:1000])
            return self._record({**self.last_result, "status": "verified", "qos_applied": True,
                                 "last_readback": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        except subprocess.TimeoutExpired as exc:
            # A timeout means unknown state, not evidence that the policy vanished.
            self._failed_until[self._active_pid] = time.monotonic() + QOS_FAILURE_BACKOFF_S
            log.warning("Game QoS readback timed out; retained policy, retry in %.0f s", QOS_FAILURE_BACKOFF_S)
            return self._record({**self.last_result, "status": "unverified", "qos_applied": False,
                                 "reason": "Policy readback timed out. Existing policy retained without rebuilding.",
                                 "retry_seconds": QOS_FAILURE_BACKOFF_S})
        except Exception as exc:
            log.error("Game QoS readback failed; reapplying: %s", exc)
            if self._active_pid and self._active_executable:
                return self.apply(self._active_pid, self._active_executable)
            return self._record({"status": "failed", "qos_applied": False, "reason": str(exc)})

    def restore_qos(self) -> Dict[str, Any]:
        if not self.active_policy:
            return {"status": "inactive", "qos_applied": False}
        if time.monotonic() < self._restore_retry_at:
            return dict(self._restore_result)
        name = self.active_policy
        self.active_policy = None
        script = f"Remove-NetQosPolicy -Name {self._ps_quote(name)} -Confirm:$false -ErrorAction Stop"
        try:
            result = self._run(script)
            if result.returncode != 0:
                raise RuntimeError((result.stderr or result.stdout).strip()[:1000])
            self._restore_retry_at = 0.0
            self._restore_result = {}
            log.info("Removed game network QoS policy %s", name)
            return {"status": "restored", "qos_applied": False, "policy": name}
        except Exception as exc:
            self.active_policy = name
            log.error("Could not remove game network QoS policy %s: %s", name, exc)
            self._restore_retry_at = time.monotonic() + QOS_FAILURE_BACKOFF_S
            self._restore_result = {"status": "restore_failed", "qos_applied": False, "policy": name, "reason": str(exc)}
            return dict(self._restore_result)

    def restore(self) -> Dict[str, Any]:
        qos = self.restore_qos()
        self._active_pid = None
        self._active_executable = None
        rclone = self._restore_rclone()
        failed = qos.get("status") == "restore_failed" or rclone.get("status") == "restore_failed"
        return self._record({"qos": qos, "rclone": rclone, "status": "restore_failed" if failed else "restored"})

    def _rclone_request(self, rate: Optional[str] = None) -> Dict[str, Any]:
        # rclone's core/bwlimit is POST-only, including reads with no rate.
        body = json.dumps({"rate": rate} if rate is not None else {}).encode("utf-8")
        request = urllib.request.Request("http://127.0.0.1:5572/core/bwlimit", data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        # Loopback control must never pass through a system HTTP proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=1.0) as response:
            payload = response.read().decode("utf-8")
        return json.loads(payload) if payload else {}

    def _set_rclone_limit(self, rate: str) -> Dict[str, Any]:
        now = time.monotonic()
        if now < self._rclone_retry_at:
            return dict(self._rclone_result)
        self._rclone_retry_at = now + 30.0
        if not self._rclone_available():
            self._rclone_result = {"status": "inactive", "reason": "No local rclone upload process is running"}
            return dict(self._rclone_result)
        try:
            if self._rclone_original_rate is None:
                current = self._rclone_request()
                current_rate = str(current.get("rate", "2.2M"))
                normalize = lambda value: value.lower().replace("i", "")
                # A controller restart during an existing clamp must not treat
                # that temporary 250k value as the user's normal upload rate.
                if normalize(current_rate) == normalize(rate):
                    current_rate = "2.2M"
                self._rclone_original_rate = current_rate
            self._rclone_request(rate)
            log.info("Background rclone upload limited to %s during gameplay", rate)
            self._rclone_result = {"status": "applied", "rate": rate, "previous_rate": self._rclone_original_rate}
        except Exception as exc:
            log.info("Rclone bandwidth control unavailable: %s", exc)
            self._rclone_result = {"status": "unavailable", "reason": str(exc)}
        return dict(self._rclone_result)

    @staticmethod
    def _rclone_available() -> bool:
        return any((p.info.get('name') or '').lower() == 'rclone.exe'
                   for p in psutil.process_iter(['name']))

    def _restore_rclone(self) -> Dict[str, Any]:
        self._rclone_retry_at = 0.0
        self._rclone_result = {"status": "inactive"}
        if self._rclone_original_rate is None:
            return {"status": "inactive"}
        rate = self._rclone_original_rate
        self._rclone_original_rate = None
        try:
            self._rclone_request(rate)
            log.info("Restored rclone upload rate to %s", rate)
            return {"status": "restored", "rate": rate}
        except Exception as exc:
            self._rclone_original_rate = rate
            log.error("Could not restore rclone upload rate %s: %s", rate, exc)
            return {"status": "restore_failed", "rate": rate, "reason": str(exc)}

    def _record(self, data: Dict[str, Any]) -> Dict[str, Any]:
        self.last_result = data
        return data
