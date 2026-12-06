"""Exercise real HTTP validation with SQLite and fixed inputs. Never calls Gemini."""

import argparse
import logging
from pathlib import Path
import statistics
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import SAMPLES, create_app  # noqa: E402


def run(samples):
    cases = [
        ("happy", {}, 201), ("fractional", {"quantity": 0.5}, 422),
        ("negative", {"quantity": -1}, 422), ("zero", {"quantity": 0}, 422),
        ("boolean", {"quantity": True}, 422), ("overflow", {"quantity": 51}, 422),
        ("wrong invoice", {"invoice": "unknown"}, 422), ("wrong SKU", {"sku": "unknown"}, 422),
        ("wrong batch", {"batch": "unknown"}, 422), ("wrong reason", {"reason": "other"}, 422),
        ("missing invoice", {"invoice": None}, 422), ("exact quantity", {"quantity": 50}, 201),
        ("hallucinated tax and price", {"unit_price": 1, "gst_rate": 99}, 201),
    ]
    durations = []
    failures = []
    invalid_expected = sum(status == 422 for _, _, status in cases) * samples
    invalid_blocked = 0
    with TemporaryDirectory() as folder:
        app = create_app({"TESTING": True, "DATABASE": str(Path(folder) / "bench.sqlite")})
        app.logger.setLevel(logging.WARNING)
        client = app.test_client()
        for _ in range(samples):
            for name, overrides, expected in cases:
                start = perf_counter()
                res = client.post("/api/drafts", json={"fields": {**SAMPLES["damage"], **overrides}})
                durations.append((perf_counter() - start) * 1000)
                valid = res.status_code == expected
                if expected == 422 and valid:
                    invalid_blocked += 1
                if expected == 201 and valid:
                    draft = res.json
                    valid = {"draft_id", "subtotal", "gst_total", "total"} <= draft.keys()
                    valid = valid and draft["total"] == 13125 * draft["quantity"]
                if not valid:
                    failures.append((name, res.status_code))
    p95 = sorted(durations)[int((len(durations) - 1) * .95)]
    print(f"{len(cases)} scenarios, {len(durations)} requests, {len(failures)} failures")
    print(f"Invalid financial states blocked: {invalid_blocked}/{invalid_expected}")
    print(f"Local median {statistics.median(durations):.2f} ms, p95 {p95:.2f} ms (includes SQLite audit write)")
    print("VERDICT: PASS" if not failures else f"VERDICT: FAIL -- {failures}")
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=4)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be at least one")
    raise SystemExit(run(args.samples))
