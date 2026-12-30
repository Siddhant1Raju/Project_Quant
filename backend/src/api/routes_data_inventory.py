"""Local Parquet coverage and inventory aggregation helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from api.data_download_jobs import DownloadJobRegistry
from api.market_cache import resolve_instrument
from api.routes_data_preview import ACTIVE_STATUSES, SOURCE_LABELS
from quant_engine.data import (
    VENUE_BINANCE_SPOT,
    VENUE_CUSTOM_UPLOAD,
    VENUE_YAHOO,
    load_data_manifest,
)
from quant_engine.data.calendars import resolve_exchange_profile
from quant_engine.db.models import Instrument


def build_data_coverage(
    session_factory: sessionmaker[Session],
    data_dir: Path,
    symbol: str,
    venue: str | None = None,
) -> dict[str, Any]:
    """Downloaded local Parquet coverage (per interval, ready/partial months) for one symbol."""
    with session_factory() as session:
        inst = resolve_instrument(session, symbol.strip(), venue=venue)
    if inst is None:
        raise HTTPException(status_code=404, detail=f"Unknown symbol '{symbol}'")
    manifest = load_data_manifest(data_dir)
    grouped: dict[str, list[Any]] = {}
    for entry in manifest.entries.values():
        if (
            entry.venue != inst.venue
            or entry.venue_symbol != inst.venue_symbol
            or entry.status not in ACTIVE_STATUSES
            or entry.bar_count <= 0
        ):
            continue
        grouped.setdefault(entry.interval, []).append(entry)

    downloads: list[dict[str, Any]] = []
    for interval in sorted(grouped):
        entries = sorted(grouped[interval], key=lambda e: e.month)
        downloads.append(
            {
                "interval": interval,
                "months": [e.month for e in entries],
                "bar_count": sum(e.bar_count for e in entries),
                "first_ts": min(
                    (e.first_bar_ts for e in entries if e.first_bar_ts is not None), default=None
                ),
                "last_ts": max(
                    (e.last_bar_ts for e in entries if e.last_bar_ts is not None), default=None
                ),
                "has_partial": any(e.status == "partial" for e in entries),
            }
        )
    return {
        "symbol": inst.display_symbol,
        "venue": inst.venue,
        "venue_symbol": inst.venue_symbol,
        "downloads": downloads,
    }


def build_data_inventory(
    session_factory: sessionmaker[Session],
    data_dir: Path,
    registry: DownloadJobRegistry,
    *,
    search: str = "",
    asset_class: str = "",
) -> dict[str, Any]:
    """List all downloaded/uploaded datasets grouped by (venue, venue_symbol)."""
    manifest = load_data_manifest(data_dir)
    failures = registry.latest_failures_by_key()

    with session_factory() as session:
        inst_rows = session.execute(select(Instrument)).scalars().all()
    inst_by_key = {(r.venue, r.venue_symbol): r for r in inst_rows}

    grouped: dict[tuple[str, str], dict[str, list[Any]]] = {}
    for entry in manifest.entries.values():
        if entry.status not in ACTIVE_STATUSES or entry.bar_count <= 0:
            continue
        grouped.setdefault((entry.venue, entry.venue_symbol), {}).setdefault(
            entry.interval, []
        ).append(entry)

    q = search.strip().lower()
    ac_filter = asset_class.strip().lower()
    items: list[dict[str, Any]] = []

    for (venue, sym), by_tf in sorted(grouped.items()):
        inst = inst_by_key.get((venue, sym))
        display_symbol = inst.display_symbol if inst is not None else sym
        ac = (
            inst.asset_class
            if inst is not None
            else ("crypto" if venue == VENUE_BINANCE_SPOT else "equities")
        )
        extra = dict(inst.extra_json or {}) if inst is not None else {}
        profile = str(
            extra.get("calendar_profile")
            or resolve_exchange_profile(sym, asset_class=ac, venue=venue)
        )
        price_adj = str(
            extra.get("price_adjustment") or ("split_adjusted" if venue == VENUE_YAHOO else "raw")
        )
        source_label = SOURCE_LABELS.get(venue, venue)

        if ac_filter and ac_filter != "all":
            if ac_filter == "custom" and venue != VENUE_CUSTOM_UPLOAD:
                continue
            elif ac_filter != "custom" and ac.lower() != ac_filter:
                continue

        tf_summaries: list[dict[str, Any]] = []
        all_first: list[int] = []
        all_last: list[int] = []
        total_bars = 0
        total_gaps = 0
        failed_months = 0
        has_partial = False

        for tf in sorted(by_tf):
            entries = sorted(by_tf[tf], key=lambda e: e.month)
            f_ts = min(
                (e.first_bar_ts for e in entries if e.first_bar_ts is not None), default=None
            )
            l_ts = max((e.last_bar_ts for e in entries if e.last_bar_ts is not None), default=None)
            bars = sum(e.bar_count for e in entries)
            gaps = sum(e.gap_count for e in entries)
            partial = any(e.status == "partial" for e in entries)
            if f_ts is not None:
                all_first.append(f_ts)
            if l_ts is not None:
                all_last.append(l_ts)
            total_bars += bars
            total_gaps += gaps
            failed_months += failures.get((venue, sym, tf), 0)
            has_partial = has_partial or partial
            tf_summaries.append(
                {
                    "interval": tf,
                    "months": [e.month for e in entries],
                    "bar_count": bars,
                    "gap_count": gaps,
                    "first_ts": f_ts,
                    "last_ts": l_ts,
                    "has_partial": partial,
                }
            )

        if q:
            hay = (
                f"{display_symbol} {sym} {venue} {source_label} {ac} {' '.join(by_tf.keys())}"
            ).lower()
            if q not in hay:
                continue

        items.append(
            {
                "key": f"{venue}:{sym}",
                "venue": venue,
                "venue_symbol": sym,
                "display_symbol": display_symbol,
                "source_label": source_label,
                "asset_class": ac,
                "calendar_profile": profile,
                "price_adjustment": price_adj,
                "first_ts": min(all_first) if all_first else None,
                "last_ts": max(all_last) if all_last else None,
                "total_bars": total_bars,
                "total_gaps": total_gaps,
                "failed_months": failed_months,
                "has_partial": has_partial,
                "intervals": tf_summaries,
            }
        )
    return {"items": items, "total": len(items)}
