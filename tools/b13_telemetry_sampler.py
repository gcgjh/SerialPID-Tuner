#!/usr/bin/env python3
"""Sample SP/PV/OUT/ERR from the running soak API for B-13 analysis.

The soak CSV deliberately stores only resource/link counters.  This probe keeps
the control-loop observations in a sidecar CSV so the four-segment B-13
criterion can be recomputed after a long run without changing the soak schema.

Usage (while `tools/soak_test.py --api ...` is running):
    python tools/b13_telemetry_sampler.py --duration 7200 --out docs/soak/x.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import time
import urllib.request

CONFIG = {
    "url": "http://127.0.0.1:8399",
    "token": "soak-token",
}
FIELDS = (
    "t_s", "wall", "connected", "sp", "pv", "out", "err",
    "kp", "ki", "kd", "samples", "error",
)


def read_status(base: str, token: str) -> dict:
    req = urllib.request.Request(
        base.rstrip("/") + "/api/status",
        headers={"X-Token": token} if token else {},
    )
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=CONFIG["url"])
    parser.add_argument("--token", default=CONFIG["token"])
    parser.add_argument("--interval", type=float, default=10.0)
    parser.add_argument("--duration", type=float, default=0.0,
                        help="seconds; 0 means until Ctrl-C")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    started = time.monotonic()
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        fh.flush()
        while True:
            t_s = time.monotonic() - started
            if args.duration > 0 and t_s >= args.duration:
                break
            row = {key: "" for key in FIELDS}
            row["t_s"] = f"{t_s:.3f}"
            row["wall"] = time.strftime("%Y-%m-%d %H:%M:%S")
            try:
                status = read_status(args.url, args.token)
                params = status.get("params") or {}
                sample = status.get("last_sample") or {}
                row.update({
                    "connected": int(bool(status.get("connected"))),
                    "sp": sample.get("sp", ""),
                    "pv": sample.get("pv", ""),
                    "out": sample.get("out", ""),
                    "err": sample.get("err", ""),
                    "kp": params.get("kp", ""),
                    "ki": params.get("ki", ""),
                    "kd": params.get("kd", ""),
                    "samples": status.get("samples", ""),
                })
            except Exception as exc:  # noqa: BLE001 - a probe must survive the run
                row["error"] = f"{type(exc).__name__}: {exc}"
            writer.writerow(row)
            fh.flush()
            time.sleep(max(0.1, args.interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
