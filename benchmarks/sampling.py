"""CPU time and memory of process trees and of the database container, read from Linux."""

import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Self

_TICKS_PER_SECOND = os.sysconf("SC_CLK_TCK")
_INTERVAL_SECONDS = 0.5


def process_tree(root: int) -> list[int]:
    found = [root]
    for pid in found:
        try:
            for children in Path(f"/proc/{pid}/task").glob("*/children"):
                found.extend(int(child) for child in children.read_text().split())
        except OSError:
            continue  # It ended meanwhile.
    return found


def cpu_seconds(pids: list[int]) -> float:
    """CPU time of these processes and of the children that they have already collected."""
    ticks = 0
    for pid in pids:
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
        except OSError:
            continue
        ticks += sum(int(value) for value in fields[11:15])
    return ticks / _TICKS_PER_SECOND


def memory_mib(pids: list[int]) -> float:
    """Proportional memory: a page that several processes share counts once in total."""
    kib = 0
    for pid in pids:
        try:
            lines = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
        except OSError:
            continue
        kib += sum(int(line.split()[1]) for line in lines if line.startswith("Pss:"))
    return kib / 1024


def clock_mhz() -> float | None:
    """The average clock of all processors. Laptops lower it under sustained load."""
    clocks = []
    for path in Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_cur_freq"):
        try:
            clocks.append(int(path.read_text()) / 1000)
        except OSError:
            continue
    return sum(clocks) / len(clocks) if clocks else None


def machine_cpu_seconds() -> float:
    """CPU time that the whole computer has spent on anything."""
    fields = [int(value) for value in Path("/proc/stat").read_text().split("\n")[0].split()[1:9]]
    user, nice, system, _idle, _iowait, irq, softirq, _steal = fields
    return (user + nice + system + irq + softirq) / _TICKS_PER_SECOND


class ContainerUsage:
    def __init__(self, container: str) -> None:
        pid = subprocess.run(  # noqa: S603
            ["docker", "inspect", "--format", "{{.State.Pid}}", container],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        group = Path(f"/proc/{pid}/cgroup").read_text().strip().rpartition("::")[2]
        self._directory = Path("/sys/fs/cgroup") / group.lstrip("/")

    def _values(self, name: str) -> dict[str, int]:
        lines = (self._directory / name).read_text().splitlines()
        return {key: int(value) for key, value in (line.split() for line in lines)}

    def cpu_seconds(self) -> float:
        return self._values("cpu.stat")["usage_usec"] / 1e6

    def memory_mib(self) -> float:
        """Without the page cache, which grows into whatever memory is free."""
        values = self._values("memory.stat")
        return (values["anon"] + values["shmem"]) / 2**20


@dataclass
class _Group:
    cpu_at_start: float = 0.0
    cpu_now: float = 0.0
    peak_mib: float = 0.0


@dataclass
class ResourceSampler:
    """Average CPU use in cores and peak memory of each group while the block runs."""

    groups: dict[str, list[int]]
    container: ContainerUsage
    _state: dict[str, _Group] = field(default_factory=dict)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None
    _started: float = 0.0
    seconds: float = 0.0
    _clocks: list[float] = field(default_factory=list)
    _machine_at_start: float = 0.0
    _machine_at_end: float = 0.0

    def _sample(self, *, memory: bool) -> None:
        for name, roots in self.groups.items():
            pids = [pid for root in roots for pid in process_tree(root)]
            group = self._state[name]
            # A child that is just being collected can be missing for a moment.
            group.cpu_now = max(group.cpu_now, cpu_seconds(pids))
            if memory:
                group.peak_mib = max(group.peak_mib, memory_mib(pids))
        database = self._state["database"]
        database.cpu_now = self.container.cpu_seconds()
        database.peak_mib = max(database.peak_mib, self.container.memory_mib())

    def _run(self) -> None:
        tick = 0
        while not self._stop.wait(_INTERVAL_SECONDS):
            tick += 1
            self._sample(memory=tick % 4 == 0)
            if (clock := clock_mhz()) is not None:
                self._clocks.append(clock)

    def __enter__(self) -> Self:
        self._state = {name: _Group() for name in (*self.groups, "database")}
        self._sample(memory=True)
        for group in self._state.values():
            group.cpu_at_start = group.cpu_now
        self._machine_at_start = machine_cpu_seconds()
        self._started = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="sampler", daemon=True)
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        self._sample(memory=True)
        self.seconds = time.monotonic() - self._started
        self._machine_at_end = machine_cpu_seconds()

    def machine(self) -> dict[str, float]:
        """The conditions of the measurement. ``cpu_cores`` includes everything that ran."""
        busy = (self._machine_at_end - self._machine_at_start) / self.seconds
        result = {"cpu_cores": round(busy, 2)}
        if self._clocks:
            result["clock_mhz"] = round(sum(self._clocks) / len(self._clocks))
        return result

    def usage(self) -> dict[str, dict[str, float]]:
        return {
            name: {
                "cpu_cores": round((group.cpu_now - group.cpu_at_start) / self.seconds, 3),
                "peak_memory_mib": round(group.peak_mib, 1),
            }
            for name, group in self._state.items()
        }
