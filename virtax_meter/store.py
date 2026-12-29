"""SQLite sample store. One row per machine per poll; idempotent inserts."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

from .core import MachineSnapshot

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
  machine_id TEXT NOT NULL,
  observed_at REAL NOT NULL,
  name TEXT NOT NULL,
  tenant TEXT NOT NULL,
  phase TEXT NOT NULL,
  cpus REAL NOT NULL,
  memory_bytes INTEGER NOT NULL,
  disk_bytes INTEGER NOT NULL,
  PRIMARY KEY (machine_id, observed_at)
);
CREATE INDEX IF NOT EXISTS samples_time ON samples(observed_at);
CREATE INDEX IF NOT EXISTS samples_tenant ON samples(tenant, observed_at);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.db = sqlite3.connect(self.path)
        self.db.executescript(SCHEMA)

    def add(self, snapshots: Iterable[MachineSnapshot]) -> int:
        rows = [(s.machine_id, s.observed_at, s.name, s.tenant, s.phase,
                 s.cpus, s.memory_bytes, s.disk_bytes) for s in snapshots]
        cur = self.db.executemany(
            "INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?,?,?,?)", rows)
        self.db.commit()
        return cur.rowcount

    def load(self, since: float | None = None,
             until: float | None = None) -> list[MachineSnapshot]:
        sql, args = "SELECT * FROM samples WHERE 1=1", []
        if since is not None:
            sql += " AND observed_at >= ?"; args.append(since)
        if until is not None:
            sql += " AND observed_at <= ?"; args.append(until)
        sql += " ORDER BY observed_at, machine_id"
        return [MachineSnapshot(machine_id=r[0], observed_at=r[1], name=r[2],
                                tenant=r[3], phase=r[4], cpus=r[5],
                                memory_bytes=r[6], disk_bytes=r[7])
                for r in self.db.execute(sql, args)]

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM samples").fetchone()[0]

    def close(self) -> None:
        self.db.close()
