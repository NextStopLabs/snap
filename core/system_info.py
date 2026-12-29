"""System-level metrics (disk, RAM per Java engine) via psutil."""
import os

import psutil


def disk_summary(path: str = "/") -> dict:
    usage = psutil.disk_usage(path)
    return {
        "path": path,
        "total_gb": round(usage.total / 1024**3, 1),
        "used_gb": round(usage.used / 1024**3, 1),
        "free_gb": round(usage.free / 1024**3, 1),
        "used_percent": round(usage.percent, 1),
    }


def disk_free_gb(path: str = "/") -> float:
    return shutil_free_gb(path)


def shutil_free_gb(path: str = "/") -> float:
    usage = psutil.disk_usage(path)
    return round(usage.free / 1024**3, 1)


def java_processes_for_jar(jar_path: str) -> list:
    """Find running java processes whose command line contains this jar."""
    target = os.path.basename(jar_path)
    matches = []
    for proc in psutil.process_iter(["pid", "cmdline", "memory_info"]):
        try:
            cmdline = " ".join(proc.info["cmdline"] or [])
            if target and target in cmdline and "java" in cmdline:
                matches.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError):
            continue
    return matches


def ram_mb_for_jar(jar_path: str) -> float:
    total_rss = 0.0
    for proc in java_processes_for_jar(jar_path):
        try:
            mem = proc.memory_info()
            total_rss += mem.rss / 1024**2
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return round(total_rss, 1)


def memory_summary() -> dict:
    vm = psutil.virtual_memory()
    return {
        "total_gb": round(vm.total / 1024**3, 1),
        "used_gb": round(vm.used / 1024**3, 1),
        "used_percent": round(vm.percent, 1),
    }
