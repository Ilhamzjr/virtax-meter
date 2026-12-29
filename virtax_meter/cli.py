"""virtax-meter CLI: demo | collect | report | invoice | idle | serve."""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from .collector import FakeCluster, VirtaxCollector
from .core import (Rates, bills_by_tenant, budget_alerts, idle_candidates,
                   integrate)
from .store import Store


def _rates(args) -> Rates:
    return Rates(args.cpu_rate, args.memory_rate, args.disk_rate, args.currency)


def _report_dict(store: Store, rates: Rates, budgets: dict) -> dict:
    usage = integrate(store.load())
    bills = bills_by_tenant(usage)
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "currency": rates.currency,
        "rates": {"cpu_hour": rates.cpu_hour,
                  "memory_gib_hour": rates.memory_gib_hour,
                  "disk_gib_hour": rates.disk_gib_hour},
        "total_cost": round(sum(b.cost(rates) for b in bills), 6),
        "tenants": [b.to_dict(rates) for b in bills],
        "budget_alerts": [
            {"tenant": a.tenant, "spent": round(a.spent, 4),
             "budget": a.budget, "fraction": round(a.fraction, 4),
             "exceeded": a.exceeded}
            for a in budget_alerts(bills, rates, budgets)],
    }


def _print_table(report: dict) -> None:
    print(f"{'tenant':<16} {'machines':>8} {'cpu-h':>10} {'mem GiB-h':>11} "
          f"{'disk GiB-h':>11} {'cost':>10}")
    for t in report["tenants"]:
        print(f"{t['tenant']:<16} {t['machine_count']:>8} "
              f"{t['cpu_hours']:>10.2f} {t['memory_gib_hours']:>11.2f} "
              f"{t['disk_gib_hours']:>11.2f} {t['cost']:>10.4f}")
    print(f"{'TOTAL':<16} {'':>8} {'':>10} {'':>11} {'':>11} "
          f"{report['total_cost']:>10.4f} {report['currency']}")
    for a in report["budget_alerts"]:
        level = "EXCEEDED" if a["exceeded"] else "warning"
        print(f"budget {level}: {a['tenant']} spent {a['spent']} of "
              f"{a['budget']} ({a['fraction']:.0%})")


def _csv(report: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["tenant", "machine_id", "name", "cpu_hours",
                "memory_gib_hours", "disk_gib_hours", "running_seconds",
                "cost", "currency"])
    for t in report["tenants"]:
        for m in t["machines"]:
            w.writerow([t["tenant"], m["machine_id"], m["name"],
                        m["cpu_hours"], m["memory_gib_hours"],
                        m["disk_gib_hours"], m["running_seconds"],
                        m["cost"], m["currency"]])
    return buf.getvalue()


def _prometheus(report: dict) -> str:
    lines = ["# HELP virtax_meter_cost Cost accrued per tenant.",
             "# TYPE virtax_meter_cost gauge"]
    for t in report["tenants"]:
        lines.append(f'virtax_meter_cost{{tenant="{t["tenant"]}"}} {t["cost"]}')
        lines.append(f'virtax_meter_cpu_hours{{tenant="{t["tenant"]}"}} '
                     f'{t["cpu_hours"]}')
    return "\n".join(lines) + "\n"


def cmd_demo(args) -> int:
    store = Store(args.db)
    fake = FakeCluster()
    start = time.time() - 12 * 3600
    store.add(fake.history(start=start))
    print(f"demo: seeded {store.count()} samples "
          f"(6 machines, 3 tenants, 12 simulated hours)")
    _print_table(_report_dict(store, _rates(args), {"acme": 1.50}))
    idle = idle_candidates(store.load(), now=start + 12 * 3600,
                           idle_after_seconds=6 * 3600)
    print("idle >=6h (hibernate candidates):",
          ", ".join(s.name for s in idle) or "none")
    return 0


def cmd_collect(args) -> int:
    store = Store(args.db)
    collector = FakeCluster() if args.fake else VirtaxCollector()
    while True:
        snaps = collector.poll()
        store.add(snaps)
        print(f"collected {len(snaps)} machines; store has {store.count()} samples")
        if not args.watch:
            return 0
        time.sleep(args.interval)


def cmd_report(args) -> int:
    report = _report_dict(Store(args.db), _rates(args),
                          json.loads(args.budgets))
    if args.format == "json":
        print(json.dumps(report, indent=2))
    elif args.format == "csv":
        print(_csv(report), end="")
    else:
        _print_table(report)
    return 0


def cmd_idle(args) -> int:
    store = Store(args.db)
    snaps = store.load()
    now = max((s.observed_at for s in snaps), default=time.time())
    candidates = idle_candidates(snaps, now=now,
                                 idle_after_seconds=args.hours * 3600)
    for s in candidates:
        print(f"{s.name} ({s.machine_id}) tenant={s.tenant} "
              f"{s.cpus:g} cpu, phase={s.phase}")
    if not candidates:
        print("no idle candidates")
    if args.apply:
        if not candidates:
            return 0
        collector = VirtaxCollector()
        for s in candidates:
            collector.hibernate(s.machine_id)
            print(f"hibernated {s.name}")
    return 0


def cmd_serve(args) -> int:
    rates, budgets, db = _rates(args), json.loads(args.budgets), args.db

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            report = _report_dict(Store(db), rates, budgets)
            if self.path == "/api/report.json":
                body, ctype = json.dumps(report, indent=2), "application/json"
            elif self.path == "/metrics":
                body, ctype = _prometheus(report), "text/plain"
            elif self.path == "/":
                rows = "".join(
                    f"<tr><td>{t['tenant']}</td><td>{t['machine_count']}</td>"
                    f"<td>{t['cpu_hours']}</td><td>{t['cost']}</td></tr>"
                    for t in report["tenants"])
                body = ("<h1>virtax-meter</h1><table border=1>"
                        "<tr><th>tenant<th>machines<th>cpu-hours<th>cost</tr>"
                        f"{rows}</table><p>total {report['total_cost']} "
                        f"{report['currency']}</p>")
                ctype = "text/html"
            else:
                self.send_response(404); self.end_headers(); return
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):  # keep stdout clean
            pass

    print(f"serving on http://{args.host}:{args.port} "
          "(/, /api/report.json, /metrics)")
    HTTPServer((args.host, args.port), Handler).serve_forever()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="virtax-meter", description=__doc__)
    p.add_argument("--db", default="virtax-meter.db")
    p.add_argument("--cpu-rate", type=float, default=Rates.cpu_hour)
    p.add_argument("--memory-rate", type=float, default=Rates.memory_gib_hour)
    p.add_argument("--disk-rate", type=float, default=Rates.disk_gib_hour)
    p.add_argument("--currency", default="USD")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("demo", help="seed a simulated cluster and report")
    c = sub.add_parser("collect", help="poll the cluster into the store")
    c.add_argument("--fake", action="store_true", help="use simulated cluster")
    c.add_argument("--watch", action="store_true")
    c.add_argument("--interval", type=float, default=60.0)
    r = sub.add_parser("report", help="per-tenant usage and cost")
    r.add_argument("--format", choices=["table", "json", "csv"],
                   default="table")
    r.add_argument("--budgets", default="{}", help='JSON, e.g. {"acme": 50}')
    i = sub.add_parser("idle", help="list (or hibernate) idle machines")
    i.add_argument("--hours", type=float, default=6.0)
    i.add_argument("--apply", action="store_true",
                   help="actually hibernate via the SDK (real cluster)")
    s = sub.add_parser("serve", help="dashboard + JSON + Prometheus metrics")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8787)
    s.add_argument("--budgets", default="{}")

    args = p.parse_args(argv)
    return {"demo": cmd_demo, "collect": cmd_collect, "report": cmd_report,
            "idle": cmd_idle, "serve": cmd_serve}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
