"""System health, process monitor, and network latency diagnostics for NUVOS."""

from __future__ import annotations

from collections import defaultdict
import os
import socket
import time

import psutil

from tools.registry import ToolDefinition


def _format_uptime() -> str:
    boot_ts = psutil.boot_time()
    secs = max(0, int(time.time() - boot_ts))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{mins}m")
    return " ".join(parts)


def get_system_health() -> str:
    """Return a concise snapshot of CPU, RAM, disk, battery, and system uptime."""
    cpu_pct = psutil.cpu_percent(interval=0.2)
    mem = psutil.virtual_memory()
    used_gb = mem.used / (1024**3)
    total_gb = mem.total / (1024**3)

    drive_root = os.environ.get("SystemDrive", "C:") + "\\"
    disk = psutil.disk_usage(drive_root)
    free_gb = disk.free / (1024**3)
    disk_total_gb = disk.total / (1024**3)

    batt = psutil.sensors_battery()
    if batt is not None:
        batt_str = f"Battery {round(batt.percent)}% ({'charging' if batt.power_plugged else 'on battery'})"
    else:
        batt_str = "AC power"

    return (
        f"System health: CPU {cpu_pct:.0f}%, RAM {used_gb:.1f}/{total_gb:.1f} GB ({mem.percent:.0f}%), "
        f"{drive_root} has {free_gb:.1f} GB free of {disk_total_gb:.0f} GB ({disk.percent:.0f}% used), "
        f"{batt_str}, uptime {_format_uptime()}."
    )


def get_top_processes(sort_by: str = "memory", limit: int = 5) -> str:
    """List top resource-consuming processes grouped by process name."""
    mode = (sort_by or "memory").strip().lower()
    cap = max(1, min(15, int(limit or 5)))

    grouped_mem_mb: dict[str, float] = defaultdict(float)
    grouped_cpu: dict[str, float] = defaultdict(float)
    grouped_count: dict[str, int] = defaultdict(int)

    for proc in psutil.process_iter(["name", "memory_info"]):
        try:
            name = (proc.info.get("name") or "").strip()
            if not name or name.lower() in {"system idle process", "idle"}:
                continue
            mem_info = proc.info.get("memory_info")
            rss_mb = (mem_info.rss / (1024**2)) if mem_info else 0.0
            cpu = proc.cpu_percent(interval=None)
            grouped_mem_mb[name] += rss_mb
            grouped_cpu[name] += cpu
            grouped_count[name] += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    key_fn = (
        (lambda n: grouped_cpu[n])
        if mode in {"cpu", "processor"}
        else (lambda n: grouped_mem_mb[n])
    )
    ranked = sorted(grouped_mem_mb.keys(), key=key_fn, reverse=True)[:cap]
    if not ranked:
        return "No active user processes could be inspected."

    items = [
        f"{n}" + (f" (x{grouped_count[n]})" if grouped_count[n] > 1 else "") + f": {grouped_mem_mb[n]:.0f} MB RAM"
        for n in ranked
    ]
    return f"Top {len(ranked)} processes by {'CPU' if mode in {'cpu', 'processor'} else 'RAM'}: " + "; ".join(items) + "."


def check_network_status() -> str:
    """Check local LAN IP, DNS resolution, and TCP latency to Cloudflare/Google DNS."""
    local_ip = "unknown"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 80))
            local_ip = s.getsockname()[0]
    except OSError:
        try:
            local_ip = socket.gethostbyname(socket.gethostname())
        except OSError:
            pass

    dns_ok = False
    resolved_ip = ""
    try:
        resolved_ip = socket.gethostbyname("google.com")
        dns_ok = bool(resolved_ip)
    except OSError:
        dns_ok = False

    latency_ms: float | None = None
    target_host = "1.1.1.1"
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53)):
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=2.5):
                latency_ms = (time.perf_counter() - t0) * 1000.0
                target_host = host
                break
        except OSError:
            continue

    if latency_ms is None:
        return f"Network appears offline (local IP {local_ip}, DNS {'ok' if dns_ok else 'failed'})."
    dns_txt = f"DNS ok ({resolved_ip})" if dns_ok else "DNS resolution failed"
    return f"Network online: local IP {local_ip}, {dns_txt}, TCP latency {latency_ms:.0f} ms to {target_host}."


def build_diagnostics_tools() -> list[ToolDefinition]:
    """Build ToolDefinition list for system & network diagnostics."""
    return [
        ToolDefinition(
            name="get_system_health",
            description="Check live CPU load, RAM usage, free C: disk space, battery, and system uptime.",
            parameters={"type": "object", "properties": {}},
            handler=get_system_health,
        ),
        ToolDefinition(
            name="get_top_processes",
            description="List top applications/processes using the most RAM or CPU on Windows.",
            parameters={
                "type": "object",
                "properties": {
                    "sort_by": {
                        "type": "string",
                        "enum": ["memory", "cpu"],
                        "description": "Sort by 'memory' (default) or 'cpu'.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Number of top process names to list (default 5).",
                    },
                },
            },
            handler=get_top_processes,
        ),
        ToolDefinition(
            name="check_network_status",
            description="Test internet connectivity, DNS resolution, local IP, and latency in milliseconds.",
            parameters={"type": "object", "properties": {}},
            handler=check_network_status,
        ),
    ]
