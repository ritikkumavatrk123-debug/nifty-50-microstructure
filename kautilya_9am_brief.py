"""Kautilya 09:00 AM IST Daily Constitutional Morning Runner.

Executes all free official pre-market & morning checks in sequence:
  1. `fetch_quant_edge.py`   -> Multi-index OC v3, fo_secban.csv, combineoi.zip (MWPL), Pre-Open, VIX IVR, Shareholding, Rebalancing
  2. `filings_nlp.py`        -> Fresh SEBI Reg 30 corporate announcements & PDF extraction
  3. `cost_and_sizing.py`    -> Refresh Market Regime Gate, Attribution telemetry & statutory rates check
  4. `live_free_stream.py`   -> Single live exchange pulse check
Logs status to `data/kautilya_9am_log.json`.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_PATH = BASE_DIR / "data" / "kautilya_9am_log.json"

STEPS = [
    ["fetch_quant_edge.py"],
    ["filings_nlp.py"],
    ["cost_and_sizing.py"],
    ["live_free_stream.py", "--once"],
]


def main() -> None:
    report = {
        "run_at_ist": dt.datetime.now().strftime("%d-%b-%Y %H:%M:%S IST"),
        "steps": [],
        "all_ok": True,
    }
    for cmd in STEPS:
        try:
            r = subprocess.run([sys.executable, *cmd], cwd=BASE_DIR, capture_output=True, text=True, timeout=180)
            ok = r.returncode == 0
            report["steps"].append({
                "cmd": " ".join(cmd),
                "ok": ok,
                "exit_code": r.returncode,
                "tail": (r.stdout or "").strip().splitlines()[-3:],
                "err_tail": (r.stderr or "").strip().splitlines()[-2:] if not ok else [],
            })
            if not ok:
                report["all_ok"] = False
        except Exception as e:
            report["all_ok"] = False
            report["steps"].append({"cmd": " ".join(cmd), "ok": False, "error": str(e)})
    LOG_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
