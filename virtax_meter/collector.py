"""Collectors: a deterministic fake cluster (demo/tests) and the real
virtax Python SDK adapter.

The adapter is defensive on purpose: it reads fields by several plausible
names and *fails loudly* listing what it actually saw, instead of silently
metering zeroes if an SDK release renames a field. It was written against
the documented SDK surface (docs.virtax.dev/reference/python-sdk:
``client.machine.list()``, ``client.machine.hibernate()``) and has not yet
been run against a live cluster — see README "Status".
"""
from __future__ import annotations

import random
import time
from typing import Any, Iterable, Protocol

from .core import GiB, MachineSnapshot, tenant_of


class Collector(Protocol):
    def poll(self, now: float | None = None) -> list[MachineSnapshot]: ...


class FakeCluster:
    """Deterministic simulated cluster: 3 tenants, resizes, a hibernation,
    a stopped machine whose disks still cost money."""

    def __init__(self, seed: int = 7):
        self.rng = random.Random(seed)
        self.tick = 0

    def poll(self, now: float | None = None) -> list[MachineSnapshot]:
        now = time.time() if now is None else now
        t = self.tick
        self.tick += 1
        rows = [
            # id, name, phase, cpus, mem GiB, disk GiB
            ("mch_ci01", "acme--ci-runner", "running", 4, 8, 40),
            ("mch_ci02", "acme--ci-runner-2",
             "hibernated" if t >= 6 else "running", 4, 8, 40),
            ("mch_web1", "globex--web", "running", 2, 4, 20),
            ("mch_db01", "globex--postgres", "running",
             8 if t >= 4 else 4, 32 if t >= 4 else 16, 200),
            ("mch_ai01", "initech--sandbox", "running", 2, 8, 30),
            ("mch_old1", "initech--legacy", "stopped", 1, 2, 500),
        ]
        return [MachineSnapshot(mid, name, tenant_of(name), phase, float(cpu),
                                int(mem * GiB), int(disk * GiB), now)
                for mid, name, phase, cpu, mem, disk in rows]

    def history(self, *, start: float, polls: int = 13,
                step_seconds: float = 3600.0) -> list[MachineSnapshot]:
        out: list[MachineSnapshot] = []
        for i in range(polls):
            out.extend(self.poll(start + i * step_seconds))
        return out


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(obj, dict) and obj.get(name) is not None:
            return obj[name]
        value = getattr(obj, name, None)
        if value is not None and not callable(value):
            return value
    return default


def snapshot_from_sdk(machine: Any, now: float) -> MachineSnapshot:
    mid = _get(machine, "id", "machine_id", "machineId")
    name = _get(machine, "name", default=str(mid))
    phase = str(_get(machine, "phase", "state", "status", default="")).lower()
    cpus = _get(machine, "cpus", "cpu", "processors", "vcpus")
    memory = _get(machine, "memory", "memory_bytes", "memoryBytes", "ram")
    disks = _get(machine, "disks", default=[]) or []
    disk_bytes = 0
    for disk in disks:
        size = _get(disk, "size", "size_bytes", "bytes", "capacity")
        if size is not None:
            disk_bytes += int(size)
    if mid is None or cpus is None or memory is None or not phase:
        seen = (sorted(machine) if isinstance(machine, dict)
                else [a for a in dir(machine) if not a.startswith("_")])
        raise RuntimeError(
            "virtax SDK machine object is missing fields virtax-meter "
            f"needs (id={mid!r} phase={phase!r} cpus={cpus!r} "
            f"memory={memory!r}); attributes seen: {seen}. "
            "Adjust snapshot_from_sdk() for this SDK version.")
    labels = _get(machine, "labels", default={}) or {}
    return MachineSnapshot(str(mid), str(name), tenant_of(str(name), labels),
                           phase, float(cpus), int(memory), disk_bytes, now)


class VirtaxCollector:
    """Polls a real cluster through the official Python SDK (PyPI: virtax).
    Reads VIRTAX_API / VIRTAX_API_KEY, same variables as ``vx``."""

    def __init__(self, client: Any = None):
        if client is None:
            try:
                import virtax  # type: ignore
            except ImportError as exc:
                raise RuntimeError(
                    "the virtax Python SDK is not installed; "
                    "run: pip install virtax") from exc
            client = virtax.Client()
        self.client = client

    def poll(self, now: float | None = None) -> list[MachineSnapshot]:
        now = time.time() if now is None else now
        machines: Iterable[Any] = self.client.machine.list()
        return [snapshot_from_sdk(m, now) for m in machines]

    def hibernate(self, machine_id: str) -> None:
        self.client.machine.hibernate(machine_id)
