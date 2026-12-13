"""Local data storage management for raw, processed Parquet, rejected, and report files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Union

import pandas as pd

from modules.gkg import GKG_21_COLUMNS, extract_gkg_batch_timestamp
from modules.logging_config import get_logger
from modules.schema import STANDARD_SCHEMA_FIELDS

logger = get_logger(__name__)

_SAFE_STEM_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def make_run_id() -> str:
    """Create a collision-resistant timestamped run identifier."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    short_uid = uuid.uuid4().hex[:6]
    return f"{stamp}_{short_uid}"


def sanitize_filename_stem(filename: str | Path) -> str:
    """Return a filesystem-safe stem derived from a dataset filename."""
    stem = Path(str(filename)).stem
    cleaned = _SAFE_STEM_RE.sub("_", stem).strip("_")
    return cleaned or "dataset"


def ensure_storage_dirs(base_dir: Union[str, Path] = "data") -> dict[str, Path]:
    """Ensure the standard local storage directory tree (Phase 1 + Phase 3 batches/metadata) exists."""
    base = Path(base_dir)
    dirs = {
        "base": base,
        "raw": base / "raw",
        "processed": base / "processed",
        "batches": base / "processed" / "batches",
        "rejected": base / "rejected",
        "metadata": base / "metadata",
        "reports": base / "reports",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return dirs


def save_raw_file(
    source: Union[str, Path, bytes],
    original_filename: str,
    raw_dir: Union[str, Path],
    run_id: str,
) -> Path:
    """Preserve a copy of the original uploaded/input file without overwriting prior runs."""
    raw_path = Path(raw_dir)
    raw_path.mkdir(parents=True, exist_ok=True)

    stem = sanitize_filename_stem(original_filename)
    ext = Path(original_filename).suffix.lower() or ".dat"
    dest = raw_path / f"{stem}_{run_id}{ext}"

    if isinstance(source, (str, Path)):
        shutil.copy2(Path(source), dest)
    elif isinstance(source, (bytes, bytearray)):
        dest.write_bytes(bytes(source))
    else:
        raise TypeError(f"Unsupported source type for raw backup: {type(source).__name__}")

    logger.info("Preserved raw file at '%s'", dest)
    return dest


def _prepare_parquet_safe_df(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure all columns (generic or GKG 2.1 + metadata) serialize cleanly to Parquet."""
    safe_df = df.copy(deep=True)
    for col in safe_df.columns:
        if col in ("published_at", "etl_processed_at_utc", "gkg_batch_timestamp_utc"):
            safe_df[col] = pd.to_datetime(safe_df[col], utc=True, errors="coerce")
        elif col in ("gkg_date", "gkg_publication_date"):
            safe_df[col] = pd.to_datetime(safe_df[col], errors="coerce")
        elif col in STANDARD_SCHEMA_FIELDS or col in GKG_21_COLUMNS:
            safe_df[col] = safe_df[col].astype("string")
        elif safe_df[col].dtype == object:
            serialized: list[Optional[str]] = []
            for val in safe_df[col]:
                if val is None:
                    serialized.append(None)
                elif isinstance(val, (dict, list)):
                    serialized.append(json.dumps(val, ensure_ascii=False))
                else:
                    try:
                        if pd.isna(val):
                            serialized.append(None)
                        else:
                            serialized.append(str(val))
                    except (TypeError, ValueError):
                        serialized.append(str(val))
            safe_df[col] = pd.Series(serialized, index=safe_df.index, dtype="string")
    return safe_df


def save_processed_parquet(
    df: pd.DataFrame,
    dataset_name: str,
    processed_dir: Union[str, Path],
    run_id: str,
) -> Path:
    """Persist processed records as a Parquet file using PyArrow."""
    out_dir = Path(processed_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    stem = sanitize_filename_stem(dataset_name)
    out_path = out_dir / f"{stem}_{run_id}.parquet"

    parquet_df = _prepare_parquet_safe_df(df)
    parquet_df.to_parquet(out_path, engine="pyarrow", index=False)

    logger.info(
        "Saved %d processed record(s) to Parquet: '%s'",
        len(parquet_df),
        out_path,
    )
    return out_path


def save_rejected_records(
    rejected_df: pd.DataFrame,
    dataset_name: str,
    rejected_dir: Union[str, Path],
    run_id: str,
) -> Optional[Path]:
    """Persist rejected/duplicate records to CSV for inspection, if any exist."""
    if rejected_df is None or rejected_df.empty:
        return None

    out_dir = Path(rejected_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    stem = sanitize_filename_stem(dataset_name)
    out_path = out_dir / f"{stem}_{run_id}_rejected.csv"
    rejected_df.to_csv(out_path, index=False, encoding="utf-8")

    logger.info(
        "Saved %d rejected/duplicate record(s) to '%s'",
        len(rejected_df),
        out_path,
    )
    return out_path


def save_processing_report(
    report_data: dict[str, Any],
    report_text: str,
    dataset_name: str,
    reports_dir: Union[str, Path],
    run_id: str,
) -> tuple[Path, Path]:
    """Save structured JSON and readable text processing reports for an ETL run."""
    out_dir = Path(reports_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    stem = sanitize_filename_stem(dataset_name)
    json_path = out_dir / f"{stem}_{run_id}_report.json"
    text_path = out_dir / f"{stem}_{run_id}_report.txt"

    json_path.write_text(
        json.dumps(report_data, indent=2, default=str),
        encoding="utf-8",
    )
    text_path.write_text(report_text, encoding="utf-8")

    logger.info("Saved ETL processing reports to '%s' and '%s'", json_path, text_path)
    return json_path, text_path


# ---------------------------------------------------------------------------
# Phase 3: Batch Metadata Registry & Multi-Batch Parquet Storage
# ---------------------------------------------------------------------------

BATCH_REGISTRY_FILENAME = "batch_registry.json"


def compute_file_md5(path: Union[str, Path]) -> str:
    """Compute hexadecimal MD5 digest for an on-disk file without loading it all at once."""
    digest = hashlib.md5()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def load_batch_registry(metadata_dir: Union[str, Path]) -> dict[str, Any]:
    """Load the lightweight JSON batch registry (returns empty structure if absent)."""
    reg_path = Path(metadata_dir) / BATCH_REGISTRY_FILENAME
    if not reg_path.exists():
        return {"version": 1, "batches": {}}
    try:
        data = json.loads(reg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("batches"), dict):
            return data
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to read batch registry '%s': %s", reg_path, exc)
    return {"version": 1, "batches": {}}


def save_batch_registry(registry: dict[str, Any], metadata_dir: Union[str, Path]) -> Path:
    """Persist the JSON batch registry atomically so interrupted runs do not corrupt metadata."""
    reg_path = Path(metadata_dir) / BATCH_REGISTRY_FILENAME
    payload = {
        "version": registry.get("version", 1),
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "batches": registry.get("batches", {}),
    }
    _atomic_write_text(reg_path, json.dumps(payload, indent=2, default=str))
    return reg_path


def save_batch_parquet(
    df: pd.DataFrame,
    batch_id: str,
    batches_dir: Union[str, Path],
) -> Path:
    """Atomically write an individual processed GKG batch Parquet file (`gkg_<batch_id>.parquet`)."""
    out_dir = Path(batches_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_id = sanitize_filename_stem(batch_id)
    dest = out_dir / f"gkg_{safe_id}.parquet"
    tmp_dest = out_dir / f"gkg_{safe_id}.{uuid.uuid4().hex[:6]}.tmp.parquet"

    parquet_df = _prepare_parquet_safe_df(df)
    try:
        parquet_df.to_parquet(tmp_dest, engine="pyarrow", index=False)
        os.replace(tmp_dest, dest)
    except Exception:
        if tmp_dest.exists():
            tmp_dest.unlink(missing_ok=True)
        raise

    logger.info("Saved batch '%s' (%d records) to '%s'", batch_id, len(parquet_df), dest)
    return dest


def get_existing_gkg_ids(
    base_dir: Union[str, Path] = "data",
    *,
    exclude_batch_id: Optional[str] = None,
) -> dict[str, str]:
    """Incrementally gather known GKGRECORDID -> source_batch_id from processed batch Parquets.

    Reads only the GKGRECORDID (and gkg_batch_id) columns via PyArrow without
    reloading or reprocessing historical raw files.
    """
    dirs = ensure_storage_dirs(base_dir)
    registry = load_batch_registry(dirs["metadata"])
    seen_ids: dict[str, str] = {}

    batches = registry.get("batches", {})
    for batch_id in sorted(batches.keys()):
        if exclude_batch_id is not None and batch_id == exclude_batch_id:
            continue
        meta = batches[batch_id]
        if meta.get("status") not in ("success", "partial_success"):
            continue
        pq_raw = meta.get("parquet_path")
        if not pq_raw:
            continue
        pq_path = Path(pq_raw)
        if not pq_path.exists():
            continue
        try:
            id_df = pd.read_parquet(pq_path, columns=["GKGRECORDID"], engine="pyarrow")
        except Exception as exc:
            logger.warning("Skipping unreadable batch Parquet '%s' during ID scan: %s", pq_path, exc)
            continue
        for rec_id in id_df["GKGRECORDID"].dropna().astype(str):
            cleaned = rec_id.strip()
            if cleaned and cleaned not in seen_ids:
                seen_ids[cleaned] = batch_id

    return seen_ids


def list_processed_batches(
    base_dir: Union[str, Path] = "data",
    *,
    include_standalone: bool = True,
) -> pd.DataFrame:
    """List processed batch records from the registry plus optional standalone Parquets."""
    dirs = ensure_storage_dirs(base_dir)
    registry = load_batch_registry(dirs["metadata"])
    rows: list[dict[str, Any]] = []
    known_paths: set[Path] = set()

    for batch_id, meta in sorted(registry.get("batches", {}).items()):
        pq_path = Path(meta["parquet_path"]) if meta.get("parquet_path") else None
        if pq_path is not None:
            known_paths.add(pq_path.resolve())
        rows.append(
            {
                "batch_id": batch_id,
                "batch_timestamp_utc": meta.get("batch_timestamp_utc"),
                "status": meta.get("status"),
                "source_file": meta.get("source_file"),
                "parquet_path": str(pq_path) if pq_path else None,
                "parquet_exists": bool(pq_path and pq_path.exists()),
                "raw_record_count": meta.get("raw_record_count", 0),
                "processed_count": meta.get("processed_count", 0),
                "invalid_count": meta.get("invalid_count", 0),
                "within_batch_duplicates": meta.get("within_batch_duplicates", 0),
                "cross_batch_duplicates": meta.get("cross_batch_duplicates", 0),
                "etl_processed_at_utc": meta.get("etl_processed_at_utc"),
                "error": meta.get("error"),
                "is_standalone": False,
            }
        )

    # Also surface any batch Parquet in batches/ not yet listed in registry
    for pq in sorted(dirs["batches"].glob("*.parquet")):
        if pq.resolve() in known_paths:
            continue
        known_paths.add(pq.resolve())
        bid = pq.stem.removeprefix("gkg_")
        _, b_ts = extract_gkg_batch_timestamp(f"{bid}-0")
        rows.append(
            {
                "batch_id": bid,
                "batch_timestamp_utc": b_ts.isoformat() if b_ts is not None else None,
                "status": "unregistered",
                "source_file": None,
                "parquet_path": str(pq),
                "parquet_exists": True,
                "raw_record_count": None,
                "processed_count": None,
                "invalid_count": None,
                "within_batch_duplicates": None,
                "cross_batch_duplicates": None,
                "etl_processed_at_utc": None,
                "error": None,
                "is_standalone": False,
            }
        )

    if include_standalone:
        for pq in sorted(dirs["processed"].glob("*.parquet")):
            if pq.resolve() in known_paths:
                continue
            rows.append(
                {
                    "batch_id": pq.stem,
                    "batch_timestamp_utc": None,
                    "status": "standalone_parquet",
                    "source_file": None,
                    "parquet_path": str(pq),
                    "parquet_exists": True,
                    "raw_record_count": None,
                    "processed_count": None,
                    "invalid_count": None,
                    "within_batch_duplicates": None,
                    "cross_batch_duplicates": None,
                    "etl_processed_at_utc": None,
                    "error": None,
                    "is_standalone": True,
                }
            )

    cols = [
        "batch_id",
        "batch_timestamp_utc",
        "status",
        "source_file",
        "parquet_path",
        "parquet_exists",
        "raw_record_count",
        "processed_count",
        "invalid_count",
        "within_batch_duplicates",
        "cross_batch_duplicates",
        "etl_processed_at_utc",
        "error",
        "is_standalone",
    ]
    if not rows:
        return pd.DataFrame(columns=cols)
    return pd.DataFrame(rows, columns=cols)


def load_batch_parquet(
    batch_id_or_path: Union[str, Path],
    base_dir: Union[str, Path] = "data",
) -> pd.DataFrame:
    """Load a single processed batch Parquet by batch ID or explicit file path."""
    candidate = Path(batch_id_or_path)
    if candidate.exists() and candidate.is_file():
        return pd.read_parquet(candidate, engine="pyarrow")

    dirs = ensure_storage_dirs(base_dir)
    registry = load_batch_registry(dirs["metadata"])
    batch_str = str(batch_id_or_path).strip()
    meta = registry.get("batches", {}).get(batch_str)
    if meta and meta.get("parquet_path") and Path(meta["parquet_path"]).exists():
        return pd.read_parquet(meta["parquet_path"], engine="pyarrow")

    direct_batch = dirs["batches"] / f"gkg_{sanitize_filename_stem(batch_str)}.parquet"
    if direct_batch.exists():
        return pd.read_parquet(direct_batch, engine="pyarrow")

    raise FileNotFoundError(f"Processed batch '{batch_id_or_path}' not found under '{base_dir}'.")


def _coerce_utc_bound(val: Any, *, end_of_day_if_date_only: bool = False) -> Optional[pd.Timestamp]:
    if val is None or (isinstance(val, str) and not val.strip()):
        return None
    ts = pd.to_datetime(val, utc=True, errors="coerce")
    if pd.isna(ts):
        return None
    if end_of_day_if_date_only and isinstance(val, str) and len(val.strip()) <= 10:
        ts = ts + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
    return ts


def _coerce_naive_bound(val: Any, *, end_of_day_if_date_only: bool = False) -> Optional[pd.Timestamp]:
    """Normalize a pub_start/pub_end filter bound to timezone-naive Timestamp for V2.1DATE filtering.

    Because `gkg_publication_date` / `gkg_date` are stored timezone-naive (special collections do
    not guarantee UTC), timezone-naive bounds are compared directly (`>=` / `<=`), whereas
    timezone-aware inputs are normalized to UTC and stripped of `tzinfo` before comparison.
    Date-only strings (length <= 10) expand to `23:59:59.999999` when `end_of_day_if_date_only=True`.
    """
    if val is None or (isinstance(val, str) and not val.strip()):
        return None
    ts = pd.to_datetime(val, errors="coerce")
    if pd.isna(ts):
        return None
    if getattr(ts, "tzinfo", None) is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    if end_of_day_if_date_only and isinstance(val, str) and len(val.strip()) <= 10:
        ts = ts + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
    return ts


def load_combined_batches(
    base_dir: Union[str, Path] = "data",
    *,
    batch_ids: Optional[Iterable[str]] = None,
    include_standalone: bool = False,
    batch_start: Optional[Any] = None,
    batch_end: Optional[Any] = None,
    pub_start: Optional[Any] = None,
    pub_end: Optional[Any] = None,
    columns: Optional[list[str]] = None,
    deduplicate: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Combine multiple processed Parquet batches into a single historical DataFrame.

    Supports inclusive filtering by batch timestamp (`batch_start`/`batch_end`, UTC) and
    `V2.1DATE` (`pub_start`/`pub_end`, timezone-naive comparison; aware bounds normalize to UTC).
    The file-level pre-filter retains standalone/registry entries whose file metadata lacks a
    batch timestamp so row-level `gkg_batch_timestamp_utc` can be inspected after backfilling
    from `GKGRECORDID`; at row level, records with `NaT` `gkg_batch_timestamp_utc` are excluded
    whenever `batch_start` or `batch_end` is specified.
    Skips missing/corrupted Parquet files with warnings and deduplicates `GKGRECORDID` keeping
    earliest-batch provenance.
    """
    batches_df = list_processed_batches(base_dir, include_standalone=include_standalone)
    info: dict[str, Any] = {
        "batches_loaded": 0,
        "batch_ids_loaded": [],
        "skipped_missing_or_corrupt": [],
        "raw_combined_rows": 0,
        "cross_batch_duplicates_removed": 0,
        "final_rows": 0,
    }
    if batches_df.empty:
        return pd.DataFrame(), info

    target_df = batches_df[batches_df["status"] != "failed"].copy()
    if batch_ids is not None:
        allowed = {str(b).strip() for b in batch_ids}
        target_df = target_df[target_df["batch_id"].isin(allowed)]

    # Pre-filter registered batches by metadata batch timestamp range.
    # Entries with `NaT` file-level batch_timestamp_utc (e.g. standalone Parquets) are
    # kept here so they can be opened, backfilled from GKGRECORDID, and filtered row-by-row below.
    b_start_ts = _coerce_utc_bound(batch_start)
    b_end_ts = _coerce_utc_bound(batch_end, end_of_day_if_date_only=True)
    if not target_df.empty and (b_start_ts is not None or b_end_ts is not None):
        parsed_bts = pd.to_datetime(target_df["batch_timestamp_utc"], utc=True, errors="coerce")
        in_range = pd.Series(True, index=target_df.index)
        if b_start_ts is not None:
            in_range &= parsed_bts >= b_start_ts
        if b_end_ts is not None:
            in_range &= parsed_bts <= b_end_ts
        keep = parsed_bts.isna() | in_range
        target_df = target_df[keep]

    p_start_ts = _coerce_naive_bound(pub_start)
    p_end_ts = _coerce_naive_bound(pub_end, end_of_day_if_date_only=True)
    need_pub_filter = p_start_ts is not None or p_end_ts is not None
    extra_pub_cols_loaded: set[str] = set()

    frames: list[pd.DataFrame] = []
    for _, row in target_df.iterrows():
        pq_raw = row["parquet_path"]
        bid = str(row["batch_id"])
        if pq_raw is None or pd.isna(pq_raw) or not str(pq_raw).strip():
            info["skipped_missing_or_corrupt"].append({"batch_id": bid, "reason": "Missing Parquet file"})
            continue
        pq_path = Path(str(pq_raw))
        if not pq_path.exists():
            info["skipped_missing_or_corrupt"].append({"batch_id": bid, "reason": "Missing Parquet file"})
            continue
        try:
            if columns is not None:
                import pyarrow.parquet as pq

                schema_names = set(pq.ParquetFile(pq_path).schema_arrow.names)
                read_cols = [c for c in list(dict.fromkeys(list(columns) + ["GKGRECORDID"])) if c in schema_names]
                if need_pub_filter:
                    for pub_cand in ("gkg_publication_date", "gkg_date"):
                        if pub_cand in schema_names and pub_cand not in read_cols:
                            read_cols.append(pub_cand)
                            if pub_cand not in columns:
                                extra_pub_cols_loaded.add(pub_cand)
                part = pd.read_parquet(pq_path, columns=read_cols or None, engine="pyarrow")
            else:
                part = pd.read_parquet(pq_path, engine="pyarrow")
        except Exception as exc:
            logger.warning("Skipping corrupted/unreadable Parquet '%s': %s", pq_raw, exc)
            info["skipped_missing_or_corrupt"].append({"batch_id": bid, "reason": str(exc)})
            continue

        if part.empty:
            continue

        # Backfill provenance columns if loading an older Phase 1 standalone Parquet
        if "gkg_batch_id" not in part.columns and "GKGRECORDID" in part.columns:
            b_ids, b_ts_list = zip(*(extract_gkg_batch_timestamp(v) for v in part["GKGRECORDID"]))
            part["gkg_batch_id"] = pd.Series(b_ids, index=part.index, dtype="string")
            part["gkg_batch_timestamp_utc"] = pd.to_datetime(list(b_ts_list), utc=True)
        if "source_batch_id" not in part.columns:
            part["source_batch_id"] = pd.Series([bid] * len(part), index=part.index, dtype="string")

        frames.append(part)
        info["batches_loaded"] += 1
        info["batch_ids_loaded"].append(bid)

    if not frames:
        return pd.DataFrame(), info

    combined = pd.concat(frames, ignore_index=True)
    info["raw_combined_rows"] = len(combined)

    # Row-level batch timestamp filter
    if (b_start_ts is not None or b_end_ts is not None) and "gkg_batch_timestamp_utc" in combined.columns:
        bts = pd.to_datetime(combined["gkg_batch_timestamp_utc"], utc=True, errors="coerce")
        mask = bts.notna()
        if b_start_ts is not None:
            mask &= bts >= b_start_ts
        if b_end_ts is not None:
            mask &= bts <= b_end_ts
        combined = combined.loc[mask].reset_index(drop=True)

    # Row-level GKG document/update timestamp (V2.1DATE) filter
    if need_pub_filter:
        pub_col = (
            "gkg_publication_date"
            if "gkg_publication_date" in combined.columns
            else ("gkg_date" if "gkg_date" in combined.columns else None)
        )
        if pub_col is not None:
            pts = pd.to_datetime(combined[pub_col], errors="coerce")
            mask = pts.notna()
            if p_start_ts is not None:
                mask &= pts >= p_start_ts
            if p_end_ts is not None:
                mask &= pts <= p_end_ts
            combined = combined.loc[mask].reset_index(drop=True)
        drop_extra = [c for c in extra_pub_cols_loaded if c in combined.columns]
        if drop_extra:
            combined = combined.drop(columns=drop_extra)

    # Cross-batch deduplication keeping earliest batch provenance
    if deduplicate and "GKGRECORDID" in combined.columns and not combined.empty:
        sort_cols = [c for c in ("gkg_batch_timestamp_utc", "etl_processed_at_utc") if c in combined.columns]
        if sort_cols:
            combined = combined.sort_values(sort_cols, kind="mergesort", na_position="last")
        before = len(combined)
        combined["_gkg_id_norm"] = combined["GKGRECORDID"].astype("string").str.strip()
        combined = combined.drop_duplicates(subset=["_gkg_id_norm"], keep="first").drop(
            columns=["_gkg_id_norm"]
        )
        combined = combined.reset_index(drop=True)
        info["cross_batch_duplicates_removed"] = before - len(combined)

    info["final_rows"] = len(combined)
    return combined, info
