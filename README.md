# virtax-meter

Usage metering, per-tenant billing and idle-machine hibernation for
[virtax](https://virtax.dev) clusters. Built for the virtax holiday
hackathon (21 Dec 2026 – 2 Jan 2027), in the "integration points:
metering" direction from the hackathon ideas list.

virtax gives you machines, disks, networks and points under one API, and
is built for running thousands of machines at once: sandboxes, AI agents,
CI jobs. The moment more than one team shares a cluster, the operator
needs answers virtax itself does not bill for:

- **Who used what?** vCPU-hours, memory GiB-hours and disk GiB-hours per
  tenant, with a price attached.
- **Who is over budget?** Alerts at 80% and 100% of a tenant budget.
- **What is idle?** Running machines nobody has touched for hours, ready
  to hibernate (virtax hibernate/wake makes this cheap and reversible),
  so idle sandboxes stop holding a worker.

## How it works

```
virtax cluster ──Python SDK──▶ collector ──▶ SQLite samples ──▶ integrate()
   (or fake cluster)            poll 60s      idempotent        left-step
                                                                 │
                          report / invoice CSV / JSON / Prometheus / dashboard
                          idle detection ──▶ machine.hibernate() (opt-in)
```

- **Collector** polls `client.machine.list()` through the official Python
  SDK (`pip install virtax`, reads `VIRTAX_API` / `VIRTAX_API_KEY`, the
  same variables as `vx`). The field mapping is defensive: if an SDK
  release renames a field, collection fails loudly listing the attributes
  it saw, instead of silently metering zeroes.
- **Accounting** is left-step integration over samples: a machine is
  charged its earlier size for each interval, so resizes take effect at
  the next poll and a retried poll never double-charges (samples are
  keyed by machine + timestamp). Compute is charged only in billable
  phases (`running`, `starting`, `resuming`, `moving`); disks are
  charged in every phase, because a stopped machine's disks still occupy
  the pool.
- **Tenants** come from a `tenant` label if present, else the
  `<tenant>--<name>` naming convention, else `unassigned` — so metering
  works on a cluster where nobody set labels yet.
- **Idle detection** is conservative: any resize or phase change resets
  the clock. `--apply` hibernates candidates through the SDK; without it,
  nothing is touched.
- **Core is pure Python 3.10+ stdlib.** No dependencies; the SDK is only
  imported for real-cluster collection. It runs on a host, in a virtax
  machine of its own, or anywhere that can reach the cluster API.

## Try it (no cluster needed)

```sh
python3 -m virtax_meter --db demo.db demo
```

Seeds a simulated cluster (6 machines, 3 tenants, 12 hours: a resize, a
hibernation, a stopped machine with a 500 GiB disk) and prints:

```
tenant           machines      cpu-h   mem GiB-h  disk GiB-h       cost
acme                    2      72.00      144.00      960.00     2.2080
globex                  2     104.00      368.00     2640.00     4.0800
initech                 2      24.00       96.00     6360.00     2.1360
TOTAL                                                            8.4240 USD
budget EXCEEDED: acme spent 2.208 of 1.5 (147%)
idle >=6h (hibernate candidates): acme--ci-runner, globex--postgres, ...
```

## Run it against a real cluster

```sh
pip install virtax
export VIRTAX_API=https://api.example.com
export VIRTAX_API_KEY=...        # vx key create
python3 -m virtax_meter collect --watch --interval 60
python3 -m virtax_meter report --budgets '{"acme": 50, "globex": 200}'
python3 -m virtax_meter report --format csv > invoice.csv
python3 -m virtax_meter idle --hours 6            # list candidates
python3 -m virtax_meter idle --hours 6 --apply    # hibernate them
python3 -m virtax_meter serve --port 8787         # /, /api/report.json, /metrics
```

Rates are flags: `--cpu-rate`, `--memory-rate`, `--disk-rate`,
`--currency`. `deploy_on_virtax.py` shows running the meter inside a
virtax machine of its own, created from an OCI image through the SDK.

## Tests

```sh
python3 -m unittest discover -s tests -v   # 14 tests
```

Covering integration maths (resize, stopped-disk-only, duplicate polls),
tenant bills, budget thresholds, idle rules, the SDK field mapping and
the SQLite store.

## Status — honest limits

Built during the hackathon. Everything above the SDK adapter is tested
and demoed end to end. The adapter itself is written against the
documented SDK surface but has **not yet been run against a live
cluster**: the author had no Linux server with KVM (virtax needs kernel
6.17+ and `/dev/kvm`) during the hackathon window, so the demo video
shows the simulated cluster, clearly labelled. First run on a real
cluster may need a field-name adjustment in
`virtax_meter/collector.py:snapshot_from_sdk` — by design it will say
exactly what it saw if so.

## License

MIT. virtax is a trademark of its owners; this is an independent
hackathon entry, not affiliated with boxd.
