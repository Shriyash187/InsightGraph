"""Local data storage management for raw, processed Parquet, rejected, and report files."""

from __future__ import annotations

import json
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Union

import pandas as pd

from modules.gkg import GKG_21_COLUMNS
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
    """Ensure the standard Phase 1 local storage directory tree exists."""
    base = Path(base_dir)
    dirs = {
        "base": base,
        "raw": base / "raw",
        "processed": base / "processed",
        "rejected": base / "rejected",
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
        if col in ("published_at", "etl_processed_at_utc"):
            safe_df[col] = pd.to_datetime(safe_df[col], utc=True, errors="coerce")
        elif col == "gkg_date":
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
