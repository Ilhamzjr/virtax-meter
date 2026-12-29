import unittest

from virtax_meter.collector import FakeCluster, snapshot_from_sdk
from virtax_meter.core import (GiB, MachineSnapshot, Rates, bills_by_tenant,
                               budget_alerts, idle_candidates, integrate,
                               tenant_of)
from virtax_meter.store import Store


def snap(mid="m1", name="acme--web", phase="running", cpu=2, mem=4,
         disk=10, t=0.0):
    return MachineSnapshot(mid, name, tenant_of(name), phase, float(cpu),
                           int(mem * GiB), int(disk * GiB), t)


class IntegrateTests(unittest.TestCase):
    def test_running_charges_compute_and_disk(self):
        u = integrate([snap(t=0), snap(t=3600)])["m1"]
        self.assertEqual((u.cpu_hours, u.memory_gib_hours, u.disk_gib_hours),
                         (2.0, 4.0, 10.0))

    def test_stopped_charges_disk_only(self):
        u = integrate([snap(phase="stopped", t=0),
                       snap(phase="stopped", t=7200)])["m1"]
        self.assertEqual(u.cpu_hours, 0.0)
        self.assertEqual(u.disk_gib_hours, 20.0)

    def test_resize_charges_earlier_size(self):
        u = integrate([snap(cpu=2, t=0), snap(cpu=8, t=3600),
                       snap(cpu=8, t=7200)])["m1"]
        self.assertEqual(u.cpu_hours, 10.0)  # 2h-size for 1h, then 8 for 1h

    def test_duplicate_poll_never_double_charges(self):
        u = integrate([snap(t=0), snap(t=0), snap(t=3600)])["m1"]
        self.assertEqual(u.cpu_hours, 2.0)

    def test_single_sample_charges_nothing(self):
        self.assertEqual(integrate([snap(t=0)])["m1"].cpu_hours, 0.0)

    def test_cost_and_tenant_bills(self):
        usage = integrate([snap(t=0), snap(t=3600),
                           snap("m2", "globex--db", t=0),
                           snap("m2", "globex--db", t=3600)])
        bills = bills_by_tenant(usage)
        self.assertEqual([b.tenant for b in bills], ["acme", "globex"])
        self.assertAlmostEqual(bills[0].cost(Rates()), 2 * .02 + 4 * .004 + 10 * .0002)

    def test_budget_alert_thresholds(self):
        bills = bills_by_tenant(integrate([snap(t=0), snap(t=3600)]))
        self.assertEqual(budget_alerts(bills, Rates(), {"acme": 100}), [])
        alerts = budget_alerts(bills, Rates(), {"acme": 0.05})
        self.assertEqual(len(alerts), 1)
        self.assertTrue(alerts[0].exceeded)


class IdleTests(unittest.TestCase):
    def test_unchanged_running_machine_is_idle(self):
        snaps = [snap(t=h * 3600) for h in range(8)]
        got = idle_candidates(snaps, now=7 * 3600, idle_after_seconds=6 * 3600)
        self.assertEqual([s.machine_id for s in got], ["m1"])

    def test_recent_resize_resets_clock(self):
        snaps = [snap(cpu=2, t=h * 3600) for h in range(7)]
        snaps.append(snap(cpu=4, t=7 * 3600))
        self.assertEqual(idle_candidates(
            snaps, now=7 * 3600, idle_after_seconds=6 * 3600), [])

    def test_stopped_and_exempt_never_idle(self):
        snaps = [snap(phase="stopped", t=h * 3600) for h in range(8)]
        self.assertEqual(idle_candidates(
            snaps, now=7 * 3600, idle_after_seconds=3600), [])
        snaps = [snap(t=h * 3600) for h in range(8)]
        self.assertEqual(idle_candidates(
            snaps, now=7 * 3600, idle_after_seconds=3600,
            exempt_tenants=["acme"]), [])


class CollectorAndStoreTests(unittest.TestCase):
    def test_tenant_of(self):
        self.assertEqual(tenant_of("acme--web"), "acme")
        self.assertEqual(tenant_of("web", {"tenant": "globex"}), "globex")
        self.assertEqual(tenant_of("web"), "unassigned")

    def test_fake_cluster_history_integrates(self):
        usage = integrate(FakeCluster().history(start=0))
        self.assertEqual(len(usage), 6)
        self.assertGreater(usage["mch_db01"].cpu_hours, 4 * 12)  # resized up
        self.assertEqual(usage["mch_old1"].cpu_hours, 0.0)       # stopped
        self.assertGreater(usage["mch_old1"].disk_gib_hours, 0)   # disk costs

    def test_sdk_snapshot_mapping_and_loud_failure(self):
        machine = {"id": "mch_x", "name": "acme--web", "phase": "running",
                   "cpus": 2, "memory": 4 * GiB,
                   "disks": [{"size": 10 * GiB}, {"size": 5 * GiB}]}
        s = snapshot_from_sdk(machine, now=0)
        self.assertEqual((s.tenant, s.disk_bytes), ("acme", 15 * GiB))
        with self.assertRaises(RuntimeError):
            snapshot_from_sdk({"id": "mch_y"}, now=0)

    def test_store_roundtrip_idempotent(self):
        store = Store(":memory:")
        rows = FakeCluster().history(start=0, polls=3)
        store.add(rows)
        store.add(rows)  # retry must not duplicate
        self.assertEqual(store.count(), len(rows))
        self.assertEqual(len(store.load()), len(rows))


if __name__ == "__main__":
    unittest.main()
