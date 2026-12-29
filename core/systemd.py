"""Thin wrappers around `systemctl` used to control ORR / GraphHopper."""
import shutil
import subprocess
from datetime import datetime

SYSTEMCTL_TIMEOUT = 60


def _systemctl(*args):
    if shutil.which("systemctl") is None:
        return False, "systemctl not available on this host"
    try:
        proc = subprocess.run(
            ["systemctl", *args],
            capture_output=True,
            text=True,
            timeout=SYSTEMCTL_TIMEOUT,
        )
        return proc.returncode == 0, (proc.stdout + proc.stderr).strip()
    except (subprocess.TimeoutExpired, OSError) as exc:
        return False, str(exc)


def service_state(service_name: str) -> str:
    if shutil.which("systemctl") is None:
        return "unknown"  # non-systemd host (e.g. local dev machine)
    ok, out = _systemctl("is-active", service_name)
    state = (out or "").splitlines()
    state = state[-1].strip() if state else ""
    if not ok and state in ("active", "activating"):
        state = "unknown"
    return state or "unknown"


def service_uptime_seconds(service_name: str):
    """Seconds since the service last entered 'active' state, or None."""
    ok, out = _systemctl(
        "show", service_name, "-p", "ActiveEnterTimestamp", "--value"
    )
    if not ok or not out.strip():
        return None
    try:
        entered = datetime.strptime(out.strip(), "%a %Y-%m-%d %H:%M:%S %Z")
        delta = datetime.utcnow() - entered
        return max(0, int(delta.total_seconds()))
    except ValueError:
        return None


def start_service(service_name: str):
    return _systemctl("start", service_name)


def stop_service(service_name: str):
    return _systemctl("stop", service_name)


def restart_service(service_name: str):
    return _systemctl("restart", service_name)
