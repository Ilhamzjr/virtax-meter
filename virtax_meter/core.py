"""Core metering maths for virtax-meter. Pure stdlib, no cluster needed.

Model
-----
A collector polls a virtax cluster and yields ``MachineSnapshot`` rows.
Between two consecutive polls of the same machine we charge the *earlier*
snapshot's size for the elapsed interval (left-step integration). That is
the same convention most cloud billers use for sampled metering, and it
never charges for time before the first observation or after the last.

Only machines in a billable phase accrue compute charges. Disk bytes are
charged in every phase (a stopped machine's disks still occupy the pool),
which matches how virtax disks outlive machines.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping

GiB = 1024 ** 3
BILLABLE_PHASES = frozenset({"running", "starting", "resuming", "moving"})
KNOWN_PHASES = BILLABLE_PHASES | {
    "stopped", "paused", "hibernated", "stopping", "creating", "removing",
}


@dataclass(frozen=True)
class MachineSnapshot:
    machine_id: str
    name: str
    tenant: str
    phase: str
    cpus: float
    memory_bytes: int
    disk_bytes: int
    observed_at: float  # epoch seconds

    def __post_init__(self) -> None:
        if self.cpus < 0 or self.memory_bytes < 0 or self.disk_bytes < 0:
            raise ValueError(f"negative size on {self.machine_id}")
        if self.phase not in KNOWN_PHASES:
            raise ValueError(f"unknown phase {self.phase!r} on {self.machine_id}")

    @property
    def billable(self) -> bool:
        return self.phase in BILLABLE_PHASES


@dataclass(frozen=True)
class Rates:
    """Prices per unit-hour. Currency is whatever the operator bills in."""

    cpu_hour: float = 0.02        # per vCPU-hour
    memory_gib_hour: float = 0.004
    disk_gib_hour: float = 0.0002
    currency: str = "USD"

    def __post_init__(self) -> None:
        if min(self.cpu_hour, self.memory_gib_hour, self.disk_gib_hour) < 0:
            raise ValueError("rates must not be negative")


@dataclass
class Usage:
    machine_id: str
    name: str
    tenant: str
    cpu_hours: float = 0.0
    memory_gib_hours: float = 0.0
    disk_gib_hours: float = 0.0
    running_seconds: float = 0.0
    observed_seconds: float = 0.0
    last_phase: str = ""
    last_seen: float = 0.0
    samples: int = 0

    def cost(self, rates: Rates) -> float:
        return (
            self.cpu_hours * rates.cpu_hour
            + self.memory_gib_hours * rates.memory_gib_hour
            + self.disk_gib_hours * rates.disk_gib_hour
        )

    def to_dict(self, rates: Rates) -> dict:
        return {
            "machine_id": self.machine_id,
            "name": self.name,
            "tenant": self.tenant,
            "cpu_hours": round(self.cpu_hours, 6),
            "memory_gib_hours": round(self.memory_gib_hours, 6),
            "disk_gib_hours": round(self.disk_gib_hours, 6),
            "running_seconds": round(self.running_seconds, 1),
            "observed_seconds": round(self.observed_seconds, 1),
            "last_phase": self.last_phase,
            "samples": self.samples,
            "cost": round(self.cost(rates), 6),
            "currency": rates.currency,
        }


def tenant_of(name: str, labels: Mapping[str, str] | None = None) -> str:
    """Tenant = ``tenant`` label if present, else ``<tenant>--<rest>`` name
    prefix, else ``unassigned``. Keeps metering usable on clusters where
    nobody set labels yet."""
    if labels and labels.get("tenant"):
        return str(labels["tenant"])
    if "--" in name:
        head = name.split("--", 1)[0].strip()
        if head:
            return head
    return "unassigned"


def integrate(snapshots: Iterable[MachineSnapshot]) -> dict[str, Usage]:
    """Fold snapshots (any order) into per-machine usage.

    Duplicate timestamps for one machine collapse to the last row seen, so
    a retried poll never double-charges. A gap longer than the samples
    around it is still charged at the earlier size: the collector being
    down does not make the machines free, and operators can cap gaps with
    ``max_gap_seconds`` in the collector if they disagree.
    """
    by_machine: dict[str, dict[float, MachineSnapshot]] = {}
    for snap in snapshots:
        by_machine.setdefault(snap.machine_id, {})[snap.observed_at] = snap

    out: dict[str, Usage] = {}
    for machine_id, rows in by_machine.items():
        ordered = [rows[t] for t in sorted(rows)]
        first = ordered[0]
        usage = Usage(machine_id, first.name, first.tenant, samples=len(ordered))
        for prev, cur in zip(ordered, ordered[1:]):
            dt = cur.observed_at - prev.observed_at
            if dt <= 0:
                continue
            hours = dt / 3600.0
            usage.observed_seconds += dt
            usage.disk_gib_hours += prev.disk_bytes / GiB * hours
            if prev.billable:
                usage.running_seconds += dt
                usage.cpu_hours += prev.cpus * hours
                usage.memory_gib_hours += prev.memory_bytes / GiB * hours
            usage.name, usage.tenant = cur.name, cur.tenant
        last = ordered[-1]
        usage.last_phase, usage.last_seen = last.phase, last.observed_at
        out[machine_id] = usage
    return out


@dataclass
class TenantBill:
    tenant: str
    machines: list[Usage] = field(default_factory=list)

    def cost(self, rates: Rates) -> float:
        return sum(m.cost(rates) for m in self.machines)

    def to_dict(self, rates: Rates) -> dict:
        return {
            "tenant": self.tenant,
            "machine_count": len(self.machines),
            "cpu_hours": round(sum(m.cpu_hours for m in self.machines), 6),
            "memory_gib_hours": round(
                sum(m.memory_gib_hours for m in self.machines), 6),
            "disk_gib_hours": round(
                sum(m.disk_gib_hours for m in self.machines), 6),
            "cost": round(self.cost(rates), 6),
            "currency": rates.currency,
            "machines": [m.to_dict(rates) for m in
                         sorted(self.machines, key=lambda m: -m.cost(rates))],
        }


def bills_by_tenant(usage: Mapping[str, Usage]) -> list[TenantBill]:
    grouped: dict[str, TenantBill] = {}
    for item in usage.values():
        grouped.setdefault(item.tenant, TenantBill(item.tenant)).machines.append(item)
    return sorted(grouped.values(), key=lambda b: b.tenant)


@dataclass(frozen=True)
class BudgetAlert:
    tenant: str
    spent: float
    budget: float
    fraction: float

    @property
    def exceeded(self) -> bool:
        return self.fraction >= 1.0


def budget_alerts(bills: Iterable[TenantBill], rates: Rates,
                  budgets: Mapping[str, float],
                  warn_fraction: float = 0.8) -> list[BudgetAlert]:
    alerts = []
    for bill in bills:
        budget = budgets.get(bill.tenant)
        if not budget or budget <= 0:
            continue
        spent = bill.cost(rates)
        fraction = spent / budget
        if fraction >= warn_fraction:
            alerts.append(BudgetAlert(bill.tenant, spent, budget, fraction))
    return sorted(alerts, key=lambda a: -a.fraction)


def idle_candidates(snapshots: Iterable[MachineSnapshot], *,
                    now: float, idle_after_seconds: float,
                    exempt_tenants: Iterable[str] = ()) -> list[MachineSnapshot]:
    """Running machines whose size/phase never changed for the whole idle
    window. Deliberately conservative: any resize or phase change resets
    the clock, so a machine someone is actively working on is never a
    hibernation candidate. (virtax hibernate/wake makes this cheap to
    undo, which is the point: idle sandboxes stop holding a worker.)"""
    exempt = set(exempt_tenants)
    by_machine: dict[str, list[MachineSnapshot]] = {}
    for snap in snapshots:
        by_machine.setdefault(snap.machine_id, []).append(snap)

    out = []
    for rows in by_machine.values():
        rows.sort(key=lambda s: s.observed_at)
        last = rows[-1]
        if not last.billable or last.tenant in exempt:
            continue
        since = last.observed_at
        for snap in reversed(rows):
            if (snap.phase, snap.cpus, snap.memory_bytes) != (
                    last.phase, last.cpus, last.memory_bytes):
                break
            since = snap.observed_at
        if now - since >= idle_after_seconds and last.observed_at >= since:
            out.append(last)
    return sorted(out, key=lambda s: (s.tenant, s.name))
