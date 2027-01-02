"""Keeps the judge's start-up calibration in the database, so each language's empty-program
time is measured once per toolchain and computer instead of at every start."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from backend.app.database import get_db

from . import judge as J


class DatabaseCalibrationStore:
    def load(self, key: str) -> Optional[J.Calibration]:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM code_calibrations WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        return J.Calibration(row["startup_cpu_ms"], row["startup_memory_kb"], json.loads(row["samples"]))

    def save(self, key: str, cal: J.Calibration) -> None:
        with get_db() as conn:
            conn.execute("INSERT INTO code_calibrations (key, startup_cpu_ms, startup_memory_kb, samples, measured_at) "
                         "VALUES (?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET startup_cpu_ms = excluded.startup_cpu_ms, "
                         "startup_memory_kb = excluded.startup_memory_kb, samples = excluded.samples, "
                         "measured_at = excluded.measured_at",
                         (key, cal.startup_cpu_ms, cal.startup_memory_kb, json.dumps(cal.samples),
                          datetime.now(timezone.utc).isoformat()))

    def clear(self) -> None:
        with get_db() as conn:
            conn.execute("DELETE FROM code_calibrations")
        with J._calibration_lock:
            J._calibrations.clear()


def install() -> None:
    J.calibration_store = DatabaseCalibrationStore()
