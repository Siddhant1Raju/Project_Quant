"""Dataset and unused custom instrument deletion helpers."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from api.routes_data_preview import ACTIVE_STATUSES, SOURCE_LABELS
from quant_engine.data import (
    delete_manifest_entries,
    load_data_manifest,
    load_universe_snapshots,
    manifest_lock,
    validate_timeframe,
    validate_venue_symbol,
)
from quant_engine.db.models import (
    DataManifestRow,
    FillRow,
    Instrument,
    OrderRow,
    PositionRow,
    UniverseSnapshotRow,
)


def _prune_empty_dirs(path: Path, stop_at: Path) -> None:
    cur = path
    while cur != stop_at and cur.exists():
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def delete_dataset_payload(
    session_factory: sessionmaker[Session],
    data_dir: Path,
    venue: str,
    venue_symbol: str,
    *,
    interval: str | None = None,
) -> dict[str, Any]:
    """Delete raw + cleaned Parquet caches + manifest rows for (venue, venue_symbol[, interval])."""
    if venue not in SOURCE_LABELS:
        raise HTTPException(status_code=400, detail=f"Unsupported venue '{venue}'")
    try:
        tf = validate_timeframe(interval) if interval else None
        sym = validate_venue_symbol(venue_symbol, venue=venue)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    candles_base = (data_dir / "candles").resolve()
    cleaned_root = (data_dir / "cleaned").resolve()
    removed_files = 0

    with manifest_lock(data_dir):
        removed_entries, _, _ = delete_manifest_entries(data_dir, venue, sym, interval=tf)

        candles_root = (candles_base / venue / sym).resolve()
        if candles_root.is_relative_to(candles_base):
            target_dirs = [candles_root / tf] if tf else [candles_root]
            for tdir in target_dirs:
                resolved = tdir.resolve()
                if resolved.is_relative_to(candles_base) and resolved.exists():
                    removed_files += sum(1 for p in resolved.rglob("*.parquet"))
                    shutil.rmtree(resolved)
                    _prune_empty_dirs(resolved.parent, candles_base)

        if cleaned_root.exists():
            for version_dir in cleaned_root.iterdir():
                if not version_dir.is_dir():
                    continue
                ctarget = (
                    version_dir / venue / sym / tf if tf else version_dir / venue / sym
                ).resolve()
                if ctarget.is_relative_to(cleaned_root) and ctarget.exists():
                    shutil.rmtree(ctarget)
                    _prune_empty_dirs(ctarget.parent, cleaned_root)

        remaining_manifest = load_data_manifest(data_dir)
        has_remaining = any(
            e.venue == venue and e.venue_symbol == sym and e.status in ACTIVE_STATUSES
            for e in remaining_manifest.entries.values()
        )
        snapshots = load_universe_snapshots(data_dir)

    with session_factory() as session:
        stmt = delete(DataManifestRow).where(
            DataManifestRow.venue == venue, DataManifestRow.venue_symbol == sym
        )
        if tf is not None:
            stmt = stmt.where(DataManifestRow.interval == tf)
        session.execute(stmt)
        session.execute(delete(UniverseSnapshotRow).where(UniverseSnapshotRow.venue == venue))
        for snap in snapshots.snapshots.values():
            if snap.venue != venue:
                continue
            for snap_sym in snap.venue_symbols:
                session.add(
                    UniverseSnapshotRow(month=snap.month, venue=snap.venue, venue_symbol=snap_sym)
                )
        inst = session.get(Instrument, f"{venue}:{sym}")
        deactivated = False
        if inst is not None and inst.is_custom and not has_remaining:
            inst.is_active = False
            deactivated = True
        session.commit()

    return {
        "venue": venue,
        "venue_symbol": sym,
        "interval": tf,
        "removed_months": len(removed_entries),
        "removed_files": removed_files,
        "instrument_deactivated": deactivated,
    }


def remove_custom_instrument_payload(
    session_factory: sessionmaker[Session],
    data_dir: Path,
    venue: str,
    venue_symbol: str,
) -> dict[str, Any]:
    """Explicitly delete an unused is_custom=True Instrument row (never runs on dataset delete)."""
    sym = venue_symbol.strip().upper()
    inst_id = f"{venue}:{sym}"
    manifest = load_data_manifest(data_dir)
    if any(e.venue == venue and e.venue_symbol == sym for e in manifest.entries.values()):
        raise HTTPException(
            status_code=409,
            detail="Delete all downloaded data for this symbol before removing the instrument.",
        )

    with session_factory() as session:
        inst = session.get(Instrument, inst_id)
        if inst is None:
            raise HTTPException(status_code=404, detail=f"Instrument '{inst_id}' not found")
        if not inst.is_custom:
            raise HTTPException(
                status_code=400,
                detail="Only custom uploaded instruments can be removed.",
            )
        has_order = session.execute(
            select(OrderRow.id).where(OrderRow.instrument_id == inst_id).limit(1)
        ).first()
        has_fill = session.execute(
            select(FillRow.id).where(FillRow.instrument_id == inst_id).limit(1)
        ).first()
        has_pos = session.execute(
            select(PositionRow.id).where(PositionRow.instrument_id == inst_id).limit(1)
        ).first()
        if has_order or has_fill or has_pos:
            raise HTTPException(
                status_code=409,
                detail="Instrument is referenced by trading history and cannot be deleted.",
            )
        session.delete(inst)
        session.commit()

    return {"removed_instrument_id": inst_id}
