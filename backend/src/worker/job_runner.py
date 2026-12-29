"""Isolated child subprocess runner executing a claimed backtest without DB/broker secrets."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from quant_engine.backtest import save_backtest_artifacts
from worker.research_runner import run_research_payload


def _run_payload(payload: dict[str, Any]) -> dict[str, Any]:
    job_type = str(payload.get("job_type", "backtest"))
    if job_type in ("monte_carlo", "efficient_frontier"):
        return run_research_payload(payload)

    engine = str(payload.get("engine", "nautilus"))
    if engine != "nautilus":
        raise ValueError(f"Unsupported backtest engine '{engine}' (legacy engine removed)")

    data_dir = Path(str(payload["data_dir"]))
    script_id = str(payload["script_id"])
    source_code = str(payload["source_code"])
    mode = str(payload.get("mode", "on_bar"))
    venue = str(payload["venue"])
    venue_symbol = str(payload["venue_symbol"])
    interval = str(payload["interval"])
    start_ts = datetime.fromisoformat(str(payload["start_ts"])).astimezone(UTC)
    end_ts = datetime.fromisoformat(str(payload["end_ts"])).astimezone(UTC)
    params = dict(payload.get("params", {}))
    initial_cash = Decimal(str(payload.get("initial_cash", "10000")))

    import nautilus_trader

    from nt_engine.runner import run_nautilus_backtest

    nt_result = run_nautilus_backtest(payload)
    metadata: dict[str, Any] = {
        "script_id": script_id,
        "mode": mode,
        "venue": venue,
        "venue_symbol": venue_symbol,
        "interval": interval,
        "start_ts": start_ts.isoformat(),
        "end_ts": end_ts.isoformat(),
        "params": params,
        "initial_cash": str(initial_cash),
        "engine": "nautilus",
        "nt_version": nautilus_trader.__version__,
        "funding_model": nt_result.funding_model,
        "corporate_actions_model": nt_result.corporate_actions_model,
        "liquidation_model": "none",
    }
    save_backtest_artifacts(data_dir, nt_result, strategy_source=source_code, metadata=metadata)
    return {"metrics": asdict(nt_result.metrics)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Isolated backtest job runner")
    parser.add_argument("--input", required=True, help="Input job JSON path")
    parser.add_argument("--output", required=True, help="Output metrics JSON path")
    args = parser.parse_args()

    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    out = _run_payload(payload)
    Path(args.output).write_text(json.dumps(out, allow_nan=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
