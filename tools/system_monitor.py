"""How the PC is doing: RAM, CPU, GPU and video memory, battery, disk space, and the apps using the most memory.

Read-only. psutil for the PC, nvidia-smi (comes with the NVIDIA driver) for the GPU, run hidden with a
short time limit. Nothing here can end a process: closing apps stays a direct command of yours.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from core.tool_registry import Args, Tool, ToolResult

log = logging.getLogger(__name__)

GB = 1024 ** 3
MB = 1024 ** 2
NOT_APPS = {"system idle process", "system", "registry", "memory compression", "secure system", "idle"}


@dataclass(frozen=True)
class Gpu:
    name: str
    util: int
    used_mb: int
    total_mb: int


def _gb(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".")


def _size(n: float) -> str:
    return f"{_gb(n / GB)} GB" if n >= GB else f"{round(n / MB)} MB"


def gpu_info(run: Callable = subprocess.run) -> Gpu | None:
    """The first NVIDIA GPU, or None if no driver answers."""
    try:
        done = run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                    "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        log.debug("nvidia-smi: %s", e)
        return None
    if done.returncode != 0 or not done.stdout:
        return None
    try:
        name, util, used, total = [x.strip() for x in done.stdout.strip().splitlines()[0].split(",")]
        return Gpu(name, int(float(util)), int(float(used)), int(float(total)))
    except (ValueError, IndexError):
        return None


def say_ram(vm: Any) -> str:
    used = (vm.total - vm.available) / GB
    return f"RAM: {_gb(used)} of {_gb(vm.total / GB)} GB used ({round(vm.percent)}%)."


def say_cpu(percent: float) -> str:
    return f"CPU: {round(percent)}%."


def _vram(g: Gpu) -> str:
    return f"{_gb(g.used_mb / 1024)} of {_gb(g.total_mb / 1024)} GB used, {_gb((g.total_mb - g.used_mb) / 1024)} GB free"


def say_gpu(g: Gpu | None) -> str:
    if g is None:
        return "I can't read the GPU (no NVIDIA driver answered)."
    return f"GPU: {g.util}% busy, video memory {_vram(g)}."


def say_vram(g: Gpu | None) -> str:
    if g is None:
        return say_gpu(None)
    return f"Video memory: {_vram(g)}."


def say_battery(b: Any) -> str:
    if b is None:
        return "This PC has no battery."
    pct = round(b.percent)
    if b.power_plugged:                   # Windows can't say if it's charging (a charge limit holds it at 80%)
        return f"Battery: {pct}%, plugged in."
    if b.secsleft is None or b.secsleft < 0:
        return f"Battery: {pct}%, on battery."
    h, m = divmod(int(b.secsleft) // 60, 60)
    left = " ".join(p for p in (f"{h} hour{'s' * (h != 1)}" if h else "", f"{m} minute{'s' * (m != 1)}" if m else "") if p)
    return f"Battery: {pct}%, about {left or 'a minute'} left."


def say_disks(parts: list[tuple[str, float, float]]) -> str:
    if not parts:
        return "I couldn't read any drives."
    return "Free space: " + ", ".join(f"{mount.rstrip(chr(92)).rstrip(':')}: {_size(free)} of {round(total / GB)} GB"
                                      for mount, free, total in parts) + "."


def top_apps(process_iter: Callable, limit: int = 8) -> list[tuple[str, int]]:
    """Programs by memory, all their processes together (Chrome's many processes are one Chrome)."""
    use: dict[str, int] = {}
    for p in process_iter(["name", "memory_info"]):
        name, mem = p.info.get("name"), p.info.get("memory_info")
        if not name or mem is None:
            continue
        if name.lower().endswith(".exe"):
            name = name[:-4]
        if name.lower() in NOT_APPS:
            continue
        use[name] = use.get(name, 0) + int(mem.rss)
    return sorted(((n, b) for n, b in use.items() if b > 0), key=lambda x: -x[1])[:limit]


def say_apps(apps: list[tuple[str, int]]) -> str:
    if not apps:
        return "I couldn't see any running apps."
    return "Using the most memory: " + ", ".join(f"{n} {_size(b)}" for n, b in apps) + "."


def _read_disks() -> list[tuple[str, float, float]]:
    import psutil
    out = []
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts or not part.fstype:
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
        except OSError:                       # a card reader with no card, a locked drive
            continue
        out.append((part.mountpoint, u.free, u.total))
    return out


def _psutil(name: str) -> Callable:
    def call(*a, **k):
        import psutil
        return getattr(psutil, name)(*a, **k)
    return call


@dataclass
class SystemReader:
    vm: Callable[[], Any] = field(default_factory=lambda: _psutil("virtual_memory"))
    cpu: Callable[[], float] = field(default_factory=lambda: (lambda: _psutil("cpu_percent")(interval=0.4)))
    gpu: Callable[[], Gpu | None] = gpu_info
    battery: Callable[[], Any] = field(default_factory=lambda: _psutil("sensors_battery"))
    disks: Callable[[], list] = _read_disks
    apps: Callable[[], list] = field(default_factory=lambda: (lambda: top_apps(_psutil("process_iter"))))


class StatusArgs(Args):
    what: Literal["all", "ram", "cpu", "gpu", "vram", "battery", "disk", "apps"] = "all"


def build_monitor_tools(reader: SystemReader | None = None) -> list[Tool]:
    r = reader or SystemReader()

    def answer(what: str) -> str:
        parts = {
            "ram": lambda: say_ram(r.vm()),
            "cpu": lambda: say_cpu(r.cpu()),
            "gpu": lambda: say_gpu(r.gpu()),
            "vram": lambda: say_vram(r.gpu()),
            "battery": lambda: say_battery(r.battery()),
            "disk": lambda: say_disks(r.disks()),
            "apps": lambda: say_apps(r.apps()),
        }
        if what != "all":
            return parts[what]()
        return " ".join(parts[k]() for k in ("cpu", "ram", "gpu", "battery"))

    async def system_status(a: StatusArgs) -> ToolResult:
        try:
            return ToolResult(True, await asyncio.to_thread(answer, a.what))
        except Exception as e:                  # a reading that fails is said, never raised
            log.warning("system status %s failed: %s", a.what, e)
            return ToolResult(False, f"I couldn't read that: {e}")

    return [Tool("system_status",
                 "How the PC is doing: RAM, CPU, GPU and video memory (VRAM), battery, free disk space, "
                 "or the apps using the most memory ('apps'). 'all' gives CPU, RAM, GPU and battery.",
                 StatusArgs, system_status, summary=lambda a: f"Check the PC's {a.what}", timeout=10.0)]
