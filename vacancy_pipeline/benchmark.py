"""Measure complete local runs with new SQLite files and validate each output."""
import argparse
import json
import platform
import sqlite3
from statistics import median
from time import perf_counter

from .demo import run_demo


def measure(copies, repeats):
    samples = []
    reference = run_demo(copies)
    totals = reference["totals"]
    expected = {"total_posts": 6, "unique_vacancies": 3, "relevant_vacancies": 1,
                "manual_review_vacancies": 1, "analyses": 4}
    if totals != {key: count * copies for key, count in expected.items()}:
        raise RuntimeError(f"Unexpected workload totals: {totals}")
    for _ in range(repeats):
        start = perf_counter()
        result = run_demo(copies)
        samples.append(perf_counter() - start)
        if result != reference:
            raise RuntimeError("A repeat returned different data")
    return {
        "python": platform.python_version(), "os": platform.system(), "arch": platform.machine(),
        "sqlite": sqlite3.sqlite_version, "warmups": 1, "repeats": repeats, "totals": totals,
        "seconds": [round(s, 6) for s in samples], "median_seconds": round(median(samples), 6),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copies", type=int, default=10, help="Groups of six posts")
    parser.add_argument("--repeats", type=int, default=5, help="Measured runs after one warm-up")
    args = parser.parse_args()
    if not 1 <= args.copies <= 100 or not 1 <= args.repeats <= 30:
        parser.error("Use 1–100 copies and 1–30 repeats")
    print(json.dumps(measure(args.copies, args.repeats), indent=2))
