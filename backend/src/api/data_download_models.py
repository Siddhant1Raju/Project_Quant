"""State models and Postgres manifest sync helper for download jobs."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from quant_engine.data import VENUE_BINANCE_SPOT, VENUE_DUKASCOPY, VENUE_YAHOO
from quant_engine.data.alpaca_writer import ensure_alpaca_instrument
from quant_engine.data.contracts import VENUE_ALPACA_STOCKS
from quant_engine.data.dukascopy_data import ensure_dukascopy_instrument
from quant_engine.data.manifests import DataManifestEntry
from quant_engine.data.yahoo_writer import ensure_yahoo_instrument
from quant_engine.db import import_manifests_to_db, session_scope

logger = logging.getLogger(__name__)
MAX_DOWNLOAD_WORKERS = 2


@dataclass
class MonthState:
    month: str
    status: str = "pending"
    bar_count: int = 0
    gap_count: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "month": self.month,
            "status": self.status,
            "bar_count": self.bar_count,
            "gap_count": self.gap_count,
            "error": self.error,
        }


@dataclass
class DownloadJob:
    job_id: str
    venue_symbol: str
    interval: str
    months: list[MonthState]
    venue: str = VENUE_BINANCE_SPOT
    status: str = "running"
    done: int = 0
    skipped: int = 0
    failed: int = 0
    error: str | None = None
    sync_warning: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    total: int = field(init=False)

    def __post_init__(self) -> None:
        self.total = len(self.months)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "venue": self.venue,
            "venue_symbol": self.venue_symbol,
            "interval": self.interval,
            "status": self.status,
            "total": self.total,
            "done": self.done,
            "skipped": self.skipped,
            "failed": self.failed,
            "error": self.error,
            "sync_warning": self.sync_warning,
            "months": [m.to_dict() for m in self.months],
        }


def sync_download_db(
    job: DownloadJob,
    lock: threading.Lock,
    data_dir: Path,
    session_factory: sessionmaker[Session],
) -> None:
    """Ensure instrument row exists and mirror local manifests into Postgres."""
    try:
        with session_scope(session_factory) as session:
            if job.venue == VENUE_YAHOO:
                ensure_yahoo_instrument(session, job.venue_symbol)
            elif job.venue == VENUE_ALPACA_STOCKS:
                ensure_alpaca_instrument(session, job.venue_symbol)
            elif job.venue == VENUE_DUKASCOPY:
                ensure_dukascopy_instrument(session, job.venue_symbol)
            import_manifests_to_db(session, data_dir)
    except Exception as exc:
        logger.exception("Failed syncing manifest to Postgres for job %s", job.job_id)
        with lock:
            job.sync_warning = f"Files saved, DB sync failed: {exc}"


def finalize_range_job(
    job: DownloadJob,
    lock: threading.Lock,
    written: list[DataManifestEntry],
    skipped: int,
    data_dir: Path,
    session_factory: sessionmaker[Session],
    label: str,
) -> None:
    """Record per-month outcomes, sync manifests to Postgres, and set terminal job status."""
    by_month = {e.month: e for e in written}
    for ms in job.months:
        entry = by_month.get(ms.month)
        with lock:
            if entry is not None:
                ms.status = entry.status
                ms.bar_count = entry.bar_count
                ms.gap_count = entry.gap_count
                job.done += 1
            else:
                ms.status = "skipped"
                ms.error = "No bars returned"
                job.skipped += 1
    with lock:
        if skipped > 0 and job.skipped == 0:
            job.skipped = skipped
    if written:
        sync_download_db(job, lock, data_dir, session_factory)
    with lock:
        if job.cancel_event.is_set():
            job.status = "cancelled"
        elif not written and skipped == 0:
            job.status = "failed"
            job.error = f"No closed {label} bars for {job.venue_symbol} {job.interval}"
        else:
            job.status = "succeeded"
