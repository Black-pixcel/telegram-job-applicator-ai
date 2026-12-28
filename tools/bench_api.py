"""Trace the first page of the in-process API using a synthetic listing projection."""
from pathlib import Path
import json
import platform
import sqlite3
from statistics import median
import sys
from time import perf_counter

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vacancy_pipeline.server import app


def measure():
    measurements = []
    trace = []
    with TestClient(app, base_url="http://127.0.0.1") as client:
        def fill(size):
            db = app.state.workspace.store.db
            with db:
                db.execute("DELETE FROM listings")
                db.executemany("INSERT INTO listings VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
                    (f"test-{n}", "Data Engineer", f"Example {n}", "Berlin", "remote",
                     40 + n % 61, "suitable" if n % 61 >= 30 else "needs_review",
                     "2025-04-01", "", 1, "{}", "Synthetic") for n in range(size)
                ))
            db.set_trace_callback(trace.append)

        for size in (100, 1000, 10000):
            client.portal.call(fill, size)
            samples, counts = [], []
            for i in range(6):
                trace.clear()
                started = perf_counter()
                response = client.get("/api/vacancies?limit=40")
                elapsed = 1000 * (perf_counter() - started)
                data = response.json()
                assert response.status_code == 200 and len(data["items"]) == 40 and data["total"] == size
                if i:
                    samples.append(round(elapsed, 3))
                    counts.append(len(trace))
            measurements.append(dict(size=size, sql=counts, times_ms=samples, median_ms=median(samples)))
    return dict(arch=platform.machine(), system=platform.system(), python=platform.python_version(),
                sqlite=sqlite3.sqlite_version, page_size=40, warmups=1, repeats=5, measurements=measurements)


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
