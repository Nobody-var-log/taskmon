"""Linux metric collection straight from /proc and /sys (standard library only)."""

from __future__ import annotations

import glob
import os
import pwd
import time
from collections import deque
from dataclasses import dataclass

CLK_TCK = os.sysconf("SC_CLK_TCK")
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
SECTOR_SIZE = 512


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _printable(text: str) -> str:
    return text if text.isprintable() else "".join(c if c.isprintable() else "?" for c in text)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Snapshot:
    cpu_percent: float
    per_core: tuple
    cpu_total_delta: int
    freq_mhz: float | None
    freq_max_mhz: float | None
    load_avg: tuple | None
    temp_c: float | None
    mem_total: int
    mem_used: int
    mem_available: int
    mem_percent: float
    swap_total: int
    swap_used: int
    swap_percent: float
    disk_read_bps: float
    disk_write_bps: float
    disk_read_total: int
    disk_write_total: int
    net_down_bps: float
    net_up_bps: float
    net_recv_total: int
    net_sent_total: int
    uptime_s: float


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    name: str
    user: str
    cpu_percent: float
    rss: int
    mem_percent: float
    threads: int
    state: str
    cmdline: str


# ---------------------------------------------------------------------------
# Static machine facts
# ---------------------------------------------------------------------------


def cpu_model() -> str:
    for line in (_read("/proc/cpuinfo") or "").splitlines():
        if line.lower().startswith(("model name", "hardware", "cpu model")):
            return line.split(":", 1)[1].strip()
    return os.uname().machine


def core_counts() -> tuple:
    """Return ``(physical or None, logical)`` core counts."""
    logical = os.cpu_count() or 1
    pairs = set()
    physical_id = core_id = None
    for line in (_read("/proc/cpuinfo") or "").splitlines() + [""]:
        if not line.strip():
            if core_id is not None:
                pairs.add((physical_id, core_id))
            physical_id = core_id = None
        elif line.startswith("physical id"):
            physical_id = line.split(":")[1].strip()
        elif line.startswith("core id"):
            core_id = line.split(":")[1].strip()
    return (len(pairs) or None), logical


# ---------------------------------------------------------------------------
# /proc readers
# ---------------------------------------------------------------------------


def read_cpu_times() -> list:
    """``[(total, idle), ...]`` with the aggregate line first, then each core."""
    out = []
    for line in (_read("/proc/stat") or "").splitlines():
        if not line.startswith("cpu"):
            break
        nums = [int(v) for v in line.split()[1:9]]
        nums += [0] * (8 - len(nums))
        out.append((sum(nums), nums[3] + nums[4]))
    return out


def read_meminfo() -> dict:
    info = {}
    for line in (_read("/proc/meminfo") or "").splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts:
            info[key] = int(parts[0]) * 1024
    return info


def whole_disks() -> set:
    skip = ("loop", "ram", "zram", "dm-", "md", "sr", "fd", "nbd")
    try:
        return {d for d in os.listdir("/sys/block") if not d.startswith(skip)}
    except OSError:
        return set()


def read_disk_totals(disks: set) -> tuple:
    read = write = 0
    for line in (_read("/proc/diskstats") or "").splitlines():
        parts = line.split()
        if len(parts) > 9 and parts[2] in disks:
            read += int(parts[5]) * SECTOR_SIZE
            write += int(parts[9]) * SECTOR_SIZE
    return read, write


def read_net_totals() -> tuple:
    recv = sent = 0
    for line in (_read("/proc/net/dev") or "").splitlines()[2:]:
        name, _, rest = line.partition(":")
        fields = rest.split()
        if name.strip() != "lo" and len(fields) >= 9:
            recv += int(fields[0])
            sent += int(fields[8])
    return recv, sent


def _discover_temp_files() -> list:
    preferred, others = [], []
    for zone in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
        kind = (_read(zone + "/type") or "").strip().lower()
        wanted = any(k in kind for k in ("x86_pkg", "cpu", "core", "k10temp", "soc"))
        (preferred if wanted else others).append(zone + "/temp")
    for hwmon in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        if (_read(hwmon + "/name") or "").strip() in ("coretemp", "k10temp", "zenpower"):
            preferred.extend(sorted(glob.glob(hwmon + "/temp*_input")))
    return preferred or others


def _read_ints(paths: list) -> list:
    values = []
    for path in paths:
        raw = _read(path)
        if raw and raw.strip().lstrip("-").isdigit():
            values.append(int(raw))
    return values


# ---------------------------------------------------------------------------
# Samplers
# ---------------------------------------------------------------------------


class Sampler:
    """Produces :class:`Snapshot` objects and derives per-second rates."""

    def __init__(self) -> None:
        self._cpu_prev = read_cpu_times()
        self._disks = whole_disks()
        self._disk_prev = read_disk_totals(self._disks)
        self._net_prev = read_net_totals()
        self._time_prev = time.monotonic()
        cpu_dirs = "/sys/devices/system/cpu/cpu[0-9]*/cpufreq/"
        self._freq_files = sorted(glob.glob(cpu_dirs + "scaling_cur_freq"))
        self._fmax_files = sorted(glob.glob(cpu_dirs + "cpuinfo_max_freq"))
        self._temp_files = _discover_temp_files()

    def _frequency(self) -> tuple:
        current = [v / 1000 for v in _read_ints(self._freq_files)]
        if not current:  # fall back to /proc/cpuinfo (works in more environments)
            for line in (_read("/proc/cpuinfo") or "").splitlines():
                if line.lower().startswith("cpu mhz"):
                    try:
                        current.append(float(line.split(":")[1]))
                    except ValueError:
                        pass
        maxima = [v / 1000 for v in _read_ints(self._fmax_files)]
        return (
            sum(current) / len(current) if current else None,
            max(maxima) if maxima else None,
        )

    def _temperature(self) -> float | None:
        values = [v / 1000 for v in _read_ints(self._temp_files)]
        values = [v for v in values if 0 < v < 150]
        return max(values) if values else None

    def sample(self) -> Snapshot:
        now = time.monotonic()
        elapsed = max(now - self._time_prev, 1e-3)
        self._time_prev = now

        cur = read_cpu_times()
        percents = []
        for (t1, i1), (t0, i0) in zip(cur, self._cpu_prev):
            dt = t1 - t0
            percents.append(0.0 if dt <= 0 else 100.0 * (dt - (i1 - i0)) / dt)
        total_delta = cur[0][0] - self._cpu_prev[0][0] if cur and self._cpu_prev else 0
        self._cpu_prev = cur
        overall = percents[0] if percents else 0.0
        per_core = tuple(percents[1:])

        mem = read_meminfo()
        total = mem.get("MemTotal", 0)
        available = mem.get("MemAvailable", mem.get("MemFree", 0))
        swap_total = mem.get("SwapTotal", 0)
        swap_used = swap_total - mem.get("SwapFree", 0)

        disk = read_disk_totals(self._disks)
        net = read_net_totals()
        d_read = max(0.0, (disk[0] - self._disk_prev[0]) / elapsed)
        d_write = max(0.0, (disk[1] - self._disk_prev[1]) / elapsed)
        n_down = max(0.0, (net[0] - self._net_prev[0]) / elapsed)
        n_up = max(0.0, (net[1] - self._net_prev[1]) / elapsed)
        self._disk_prev, self._net_prev = disk, net

        try:
            load = os.getloadavg()
        except OSError:
            load = None
        uptime = float((_read("/proc/uptime") or "0").split()[0])
        freq, freq_max = self._frequency()

        return Snapshot(
            cpu_percent=overall,
            per_core=per_core,
            cpu_total_delta=total_delta,
            freq_mhz=freq,
            freq_max_mhz=freq_max,
            load_avg=load,
            temp_c=self._temperature(),
            mem_total=total,
            mem_used=total - available,
            mem_available=available,
            mem_percent=100.0 * (total - available) / total if total else 0.0,
            swap_total=swap_total,
            swap_used=swap_used,
            swap_percent=100.0 * swap_used / swap_total if swap_total else 0.0,
            disk_read_bps=d_read,
            disk_write_bps=d_write,
            disk_read_total=disk[0],
            disk_write_total=disk[1],
            net_down_bps=n_down,
            net_up_bps=n_up,
            net_recv_total=net[0],
            net_sent_total=net[1],
            uptime_s=uptime,
        )


class ProcessCollector:
    """Lists processes; CPU is normalised so all processes sum to at most 100 %."""

    def __init__(self) -> None:
        self._ticks: dict = {}
        self._static: dict = {}  # pid -> (starttime, user, cmdline)
        self._users: dict = {}

    def _user(self, uid: int) -> str:
        if uid not in self._users:
            try:
                self._users[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                self._users[uid] = str(uid)
        return self._users[uid]

    @staticmethod
    def _parse_stat(pid: int):
        raw = _read(f"/proc/{pid}/stat")
        if not raw:
            return None
        left, right = raw.find("("), raw.rfind(")")
        rest = raw[right + 2 :].split()
        if left < 0 or right < 0 or len(rest) < 22:
            return None
        return (
            raw[left + 1 : right],
            rest[0],
            int(rest[11]) + int(rest[12]),  # utime + stime
            int(rest[17]),  # threads
            int(rest[19]),  # starttime
            int(rest[21]),  # rss (pages)
        )

    def collect(self, total_delta: int, mem_total: int) -> list:
        procs = []
        ticks = {}
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            parsed = self._parse_stat(pid)
            if parsed is None:
                continue
            name, state, used, threads, start, rss_pages = parsed
            name = _printable(name)

            cached = self._static.get(pid)
            if cached is None or cached[0] != start:
                try:
                    user = self._user(os.stat(f"/proc/{pid}").st_uid)
                except OSError:
                    user = "?"
                cmd = (_read(f"/proc/{pid}/cmdline") or "").replace("\0", " ").strip()
                cached = (start, user, _printable(cmd) or f"[{name}]")
                self._static[pid] = cached

            previous = self._ticks.get(pid)
            ticks[pid] = used
            cpu = 0.0
            if previous is not None and total_delta > 0:
                cpu = min(100.0, max(0.0, 100.0 * (used - previous) / total_delta))
            rss = rss_pages * PAGE_SIZE
            procs.append(
                ProcessInfo(
                    pid=pid,
                    name=name,
                    user=cached[1],
                    cpu_percent=cpu,
                    rss=rss,
                    mem_percent=100.0 * rss / mem_total if mem_total else 0.0,
                    threads=threads,
                    state=state,
                    cmdline=cached[2],
                )
            )
        self._ticks = ticks
        for gone in set(self._static) - set(ticks):
            del self._static[gone]
        return procs


SERIES = ("cpu", "cpu_freq", "memory", "swap", "disk_read", "disk_write", "net_down", "net_up")


class History:
    """Fixed-size ring buffers holding the recent past of every metric."""

    def __init__(self, capacity: int = 120) -> None:
        if capacity < 2:
            raise ValueError("capacity must be at least 2")
        self.series = {name: deque(maxlen=capacity) for name in SERIES}

    def push(self, s: Snapshot) -> None:
        values = {
            "cpu": s.cpu_percent,
            "cpu_freq": s.freq_mhz or 0.0,
            "memory": s.mem_percent,
            "swap": s.swap_percent,
            "disk_read": s.disk_read_bps,
            "disk_write": s.disk_write_bps,
            "net_down": s.net_down_bps,
            "net_up": s.net_up_bps,
        }
        for name, value in values.items():
            self.series[name].append(value)

    def get(self, name: str) -> list:
        return list(self.series[name])


def send_signal(pid: int, *, force: bool = False) -> str:
    """SIGTERM (or SIGKILL if ``force``). Raises OSError subclasses unchanged."""
    import signal

    name = (_read(f"/proc/{pid}/comm") or str(pid)).strip()
    os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
    return name
