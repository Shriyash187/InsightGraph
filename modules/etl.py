"""Reusable, UI-independent ETL pipeline orchestrating Extract, Transform, and Load."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Iterable, Mapping, Optional, Union

import pandas as pd

from modules.gkg import GKGValidationConfig, extract_gkg_batch_timestamp
from modules.loader import DataIngestionError, LoadResult, load_dataset
from modules.logging_config import get_logger, setup_logging
from modules.schema import SchemaDetectionResult, detect_schema
from modules.storage import (
    compute_file_md5,
    ensure_storage_dirs,
    get_existing_gkg_ids,
    load_batch_registry,
    make_run_id,
    sanitize_filename_stem,
    save_batch_parquet,
    save_batch_registry,
    save_processed_parquet,
    save_processing_report,
    save_raw_file,
    save_rejected_records,
)
from modules.transformation import transform_dataset
from modules.validation import ValidationReport, validate_dataset

logger = get_logger(__name__)


@dataclass
class ETLResult:
    """Structured summary and artifacts produced by an ETL pipeline execution."""

    status: str
    run_id: str
    dataset_name: str
    detected_format: Optional[str] = None
    schema_type: Optional[str] = None
    encoding: Optional[str] = None
    loaded_count: int = 0
    valid_count: int = 0
    invalid_count: int = 0
    duplicate_count: int = 0
    outlier_count: int = 0
    malformed_load_count: int = 0
    processed_count: int = 0
    output_path: Optional[Path] = None
    raw_backup_path: Optional[Path] = None
    rejected_path: Optional[Path] = None
    report_path: Optional[Path] = None
    report_json_path: Optional[Path] = None
    schema_result: Optional[SchemaDetectionResult] = None
    validation_report: Optional[ValidationReport] = None
    transformation_stats: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    processed_df: Optional[pd.DataFrame] = None
    rejected_df: Optional[pd.DataFrame] = None

    def format_summary(self) -> str:
        """Render a human-readable ETL processing summary report."""
        lines = [
            "InsightGraph ETL Processing Report",
            "==================================",
            f"Run ID: {self.run_id}",
            f"Dataset: {self.dataset_name}",
            f"Detected Format: {self.detected_format or 'unknown'}",
            f"Schema Type: {self.schema_type or 'unknown'}",
            f"Status: {self.status.upper()}",
            "",
            f"Loaded Records: {self.loaded_count:,}",
            f"Valid Records: {self.valid_count:,}",
            f"Invalid Records: {self.invalid_count:,}",
            f"Duplicate Records: {self.duplicate_count:,}",
            f"Flagged Outlier Records (retained): {self.outlier_count:,}",
            f"Malformed Raw Records Skipped at Load: {self.malformed_load_count:,}",
            f"Processed Records Written: {self.processed_count:,}",
            "",
            "Output Locations:",
            f"- Processed Parquet: {self.output_path or 'None'}",
            f"- Raw Backup: {self.raw_backup_path or 'None'}",
            f"- Rejected Records: {self.rejected_path or 'None'}",
            f"- Report File: {self.report_path or 'None'}",
        ]

        if self.transformation_stats:
            lines.append("")
            lines.append("Transformation Statistics:")
            for key, val in self.transformation_stats.items():
                lines.append(f"- {key}: {val:,}")

        if self.validation_report is not None:
            lines.append("")
            lines.append(self.validation_report.format_report())
        elif self.warnings:
            lines.append("")
            lines.append("Warnings:")
            for w in self.warnings:
                lines.append(f"- {w}")

        if self.errors:
            lines.append("")
            lines.append("Errors:")
            for err in self.errors:
                lines.append(f"- {err}")

        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        """Convert ETL result metadata to a JSON-serializable dictionary."""
        return {
            "status": self.status,
            "run_id": self.run_id,
            "dataset_name": self.dataset_name,
            "detected_format": self.detected_format,
            "schema_type": self.schema_type,
            "encoding": self.encoding,
            "loaded_count": self.loaded_count,
            "valid_count": self.valid_count,
            "invalid_count": self.invalid_count,
            "duplicate_count": self.duplicate_count,
            "outlier_count": self.outlier_count,
            "malformed_load_count": self.malformed_load_count,
            "processed_count": self.processed_count,
            "output_path": str(self.output_path) if self.output_path else None,
            "raw_backup_path": str(self.raw_backup_path) if self.raw_backup_path else None,
            "rejected_path": str(self.rejected_path) if self.rejected_path else None,
            "report_path": str(self.report_path) if self.report_path else None,
            "report_json_path": str(self.report_json_path) if self.report_json_path else None,
            "schema": self.schema_result.to_dict() if self.schema_result else None,
            "validation": self.validation_report.to_dict() if self.validation_report else None,
            "transformation_stats": dict(self.transformation_stats),
            "warnings": list(self.warnings),
            "errors": list(self.errors),
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        }


def _snapshot_stream_bytes(
    input_file: Union[str, Path, BinaryIO, io.BytesIO, io.StringIO],
) -> Optional[bytes]:
    """Read bytes from an in-memory stream for raw backup while resetting its cursor."""
    if isinstance(input_file, (str, Path)):
        return None
    if hasattr(input_file, "seek"):
        try:
            input_file.seek(0)
        except OSError:
            pass
    raw = input_file.read()
    if hasattr(input_file, "seek"):
        try:
            input_file.seek(0)
        except OSError:
            pass
    if isinstance(raw, str):
        return raw.encode("utf-8")
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    return None


def run_etl(
    input_file: Union[str, Path, BinaryIO, io.BytesIO, io.StringIO],
    output_directory: Union[str, Path] = "data",
    *,
    filename: Optional[str] = None,
    dataset_format: Optional[str] = None,
    custom_schema_mappings: Optional[Mapping[str, Iterable[str]]] = None,
    save_raw: bool = True,
    reject_invalid_dates: bool = False,
    reject_invalid_urls: bool = False,
    gkg_config: Optional[GKGValidationConfig] = None,
) -> ETLResult:
    """Execute the full Phase 1 Extract-Transform-Load pipeline on a dataset.

    Works independently of Streamlit and persists Parquet output, rejected records,
    raw backups, and structured processing reports to `output_directory`.
    """
    run_id = make_run_id()
    dirs = ensure_storage_dirs(output_directory)
    setup_logging(log_file=dirs["reports"] / "etl.log")

    resolved_name = filename or (
        Path(input_file).name
        if isinstance(input_file, (str, Path))
        else getattr(input_file, "name", "uploaded_dataset")
    )

    logger.info("Starting ETL run '%s' for '%s'", run_id, resolved_name)

    result = ETLResult(
        status="failed",
        run_id=run_id,
        dataset_name=str(resolved_name),
    )

    try:
        # Preserve raw source before extraction if requested
        raw_bytes_snapshot: Optional[bytes] = None
        if save_raw:
            if isinstance(input_file, (str, Path)) and Path(input_file).is_file():
                result.raw_backup_path = save_raw_file(
                    input_file, str(resolved_name), dirs["raw"], run_id
                )
            else:
                raw_bytes_snapshot = _snapshot_stream_bytes(input_file)

        # 1. EXTRACT
        load_res: LoadResult = load_dataset(
            input_file,
            filename=filename,
            dataset_format=dataset_format,
        )
        result.dataset_name = load_res.source_name
        result.detected_format = load_res.file_format
        result.encoding = load_res.encoding
        result.loaded_count = load_res.raw_record_count
        result.malformed_load_count = len(load_res.malformed_records)
        result.warnings.extend(load_res.warnings)

        if save_raw and result.raw_backup_path is None and raw_bytes_snapshot is not None:
            result.raw_backup_path = save_raw_file(
                raw_bytes_snapshot, load_res.source_name, dirs["raw"], run_id
            )

        # 2. SCHEMA DETECTION
        schema_hint = load_res.metadata.get("schema_hint")
        effective_format = dataset_format or (
            "gkg_2_1" if schema_hint == "gkg_2_1" else None
        )
        schema_res = detect_schema(
            load_res.df.columns,
            custom_mappings=custom_schema_mappings,
            dataset_format=effective_format,
        )
        result.schema_result = schema_res
        result.schema_type = schema_res.schema_type

        # 3. VALIDATION
        val_report = validate_dataset(
            load_res.df,
            schema_res,
            reject_invalid_dates=reject_invalid_dates,
            reject_invalid_urls=reject_invalid_urls,
            gkg_config=gkg_config,
        )
        result.validation_report = val_report
        result.valid_count = val_report.valid_records
        result.invalid_count = val_report.invalid_records
        result.duplicate_count = val_report.duplicate_records
        result.outlier_count = val_report.outlier_records_count
        result.warnings.extend(
            w for w in val_report.warnings if w not in result.warnings
        )
        result.errors.extend(val_report.errors)

        rejected_frames: list[pd.DataFrame] = []
        if not val_report.rejected_df.empty:
            rejected_frames.append(val_report.rejected_df)

        if load_res.malformed_records:
            malformed_df = pd.DataFrame(load_res.malformed_records)
            malformed_df["rejection_reason"] = malformed_df["error"].apply(
                lambda err: f"Malformed raw record at load: {err}"
            )
            rejected_frames.append(malformed_df)

        # 4. TRANSFORMATION & DEDUPLICATION
        if val_report.is_valid_dataset and not val_report.valid_df.empty:
            trans_res = transform_dataset(
                val_report.valid_df,
                schema_result=schema_res,
            )
            result.processed_df = trans_res.df
            result.transformation_stats = trans_res.stats
            result.processed_count = len(trans_res.df)

            if not trans_res.duplicates_df.empty:
                rejected_frames.append(trans_res.duplicates_df)
                result.duplicate_count += len(trans_res.duplicates_df)
                result.valid_count = len(trans_res.df)

            # 5. LOAD (PARQUET)
            if not trans_res.df.empty:
                result.output_path = save_processed_parquet(
                    trans_res.df,
                    load_res.source_name,
                    dirs["processed"],
                    run_id,
                )

            has_issues = (
                result.invalid_count > 0
                or result.duplicate_count > 0
                or result.malformed_load_count > 0
            )
            result.status = "partial_success" if has_issues else "success"
        else:
            result.status = "failed"
            result.processed_df = pd.DataFrame()

        if rejected_frames:
            combined_rejected = pd.concat(rejected_frames, ignore_index=True)
            result.rejected_df = combined_rejected
            result.rejected_path = save_rejected_records(
                combined_rejected,
                load_res.source_name,
                dirs["rejected"],
                run_id,
            )
        else:
            result.rejected_df = pd.DataFrame()

    except (DataIngestionError, FileNotFoundError, OSError, ValueError) as exc:
        logger.error("ETL run '%s' failed: %s", run_id, exc)
        result.status = "failed"
        result.errors.append(str(exc))

    # Always write processing reports for traceability
    json_path, text_path = save_processing_report(
        result.to_dict(),
        result.format_summary(),
        result.dataset_name,
        dirs["reports"],
        run_id,
    )
    result.report_json_path = json_path
    result.report_path = text_path

    logger.info(
        "Finished ETL run '%s' with status='%s' (loaded=%d, processed=%d, invalid=%d, duplicates=%d)",
        run_id,
        result.status,
        result.loaded_count,
        result.processed_count,
        result.invalid_count,
        result.duplicate_count,
    )
    return result


# ---------------------------------------------------------------------------
# Phase 3: Batch-Aware GKG Ingestion & Cross-Batch Deduplication
# ---------------------------------------------------------------------------

_BATCH_PREFIX_RE = re.compile(r"^(\d{14})(?:[._-]|$)")
_DOWNLOADED_BATCH_FILE_RE = re.compile(
    r"^\d{14}\.gkg\.(?:csv\.zip|zip|csv\.gz|gz|tsv|csv)$", re.IGNORECASE
)


@dataclass
class BatchIngestionResult:
    """Result of ingesting a single GDELT GKG 2.1 batch into data/processed/batches/."""

    batch_id: str
    run_id: str
    source_file: Path
    status: str  # "success", "partial_success", "skipped_existing", "skipped_failed", "failed"
    batch_timestamp_utc: Optional[str] = None
    parquet_path: Optional[Path] = None
    rejected_path: Optional[Path] = None
    report_json_path: Optional[Path] = None
    report_path: Optional[Path] = None
    raw_record_count: int = 0
    valid_count: int = 0
    invalid_count: int = 0
    within_batch_duplicates: int = 0
    cross_batch_duplicates: int = 0
    malformed_load_count: int = 0
    processed_count: int = 0
    etl_processed_at_utc: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "run_id": self.run_id,
            "source_file": str(self.source_file),
            "status": self.status,
            "batch_timestamp_utc": self.batch_timestamp_utc,
            "parquet_path": str(self.parquet_path) if self.parquet_path else None,
            "rejected_path": str(self.rejected_path) if self.rejected_path else None,
            "report_json_path": str(self.report_json_path) if self.report_json_path else None,
            "report_path": str(self.report_path) if self.report_path else None,
            "raw_record_count": self.raw_record_count,
            "valid_count": self.valid_count,
            "invalid_count": self.invalid_count,
            "within_batch_duplicates": self.within_batch_duplicates,
            "cross_batch_duplicates": self.cross_batch_duplicates,
            "malformed_load_count": self.malformed_load_count,
            "processed_count": self.processed_count,
            "etl_processed_at_utc": self.etl_processed_at_utc,
            "warnings": list(self.warnings),
            "errors": list(self.errors),
        }


@dataclass
class MultiBatchIngestionSummary:
    """Aggregated outcome across multiple sequential batch ingestions."""

    total_files: int = 0
    processed_batches: int = 0
    skipped_batches: int = 0
    failed_batches: int = 0
    total_records_written: int = 0
    total_cross_batch_duplicates: int = 0
    total_within_batch_duplicates: int = 0
    total_invalid_records: int = 0
    results: list[BatchIngestionResult] = field(default_factory=list)


def _infer_batch_id(input_path: Path, df: Optional[pd.DataFrame] = None) -> str:
    match = _BATCH_PREFIX_RE.match(input_path.name)
    if match:
        return match.group(1)
    if df is not None and not df.empty and "GKGRECORDID" in df.columns:
        for val in df["GKGRECORDID"]:
            b_id, _ = extract_gkg_batch_timestamp(val)
            if b_id:
                return b_id
    return sanitize_filename_stem(input_path.name)


def discover_raw_gkg_batches(
    raw_dir: Union[str, Path] = "data/raw",
    *,
    downloaded_only: bool = True,
) -> list[Path]:
    """Discover raw GKG batch files under `data/raw/`, sorted chronologically."""
    base = Path(raw_dir)
    if not base.exists() or not base.is_dir():
        return []
    candidates: list[Path] = []
    for path in base.iterdir():
        if not path.is_file():
            continue
        if path.name.endswith((".part", ".tmp")) or path.name.startswith("."):
            continue
        if downloaded_only:
            if _DOWNLOADED_BATCH_FILE_RE.match(path.name):
                candidates.append(path)
        elif path.suffix.lower() in {".zip", ".gz", ".gkg", ".tsv", ".csv"}:
            candidates.append(path)
    candidates.sort(key=lambda p: p.name)
    return candidates


def ingest_gkg_batch(
    input_file: Union[str, Path],
    output_directory: Union[str, Path] = "data",
    *,
    batch_id: Optional[str] = None,
    force: bool = False,
    retry_failed: bool = True,
    gkg_config: Optional[GKGValidationConfig] = None,
) -> BatchIngestionResult:
    """Process a single raw GKG 2.1 batch into `data/processed/batches/` with cross-batch dedup.

    - Preserves original raw file untouched.
    - Tracks status and provenance in `data/metadata/batch_registry.json`.
    - Skips already-processed batches idempotently unless `force=True`.
    - Supports retrying failed batches when `retry_failed=True`.
    - Deduplicates `GKGRECORDID` incrementally against previously processed batches.
    """
    src_path = Path(input_file)
    dirs = ensure_storage_dirs(output_directory)
    setup_logging(log_file=dirs["reports"] / "etl.log")
    run_id = make_run_id()

    resolved_batch_id = batch_id or _infer_batch_id(src_path)
    _, inferred_batch_ts = extract_gkg_batch_timestamp(f"{resolved_batch_id}-0")
    batch_ts_iso = inferred_batch_ts.isoformat() if inferred_batch_ts is not None else None

    registry = load_batch_registry(dirs["metadata"])
    existing_meta = registry.get("batches", {}).get(resolved_batch_id)

    if existing_meta:
        prev_status = existing_meta.get("status")
        prev_pq = existing_meta.get("parquet_path")
        if prev_status in ("success", "partial_success") and not force:
            if prev_pq and Path(prev_pq).exists():
                logger.info(
                    "Skipping batch '%s' (already processed with status='%s').",
                    resolved_batch_id,
                    prev_status,
                )
                return BatchIngestionResult(
                    batch_id=resolved_batch_id,
                    run_id=run_id,
                    source_file=src_path,
                    status="skipped_existing",
                    batch_timestamp_utc=existing_meta.get("batch_timestamp_utc") or batch_ts_iso,
                    parquet_path=Path(prev_pq),
                    rejected_path=(
                        Path(existing_meta["rejected_path"])
                        if existing_meta.get("rejected_path")
                        else None
                    ),
                    report_json_path=(
                        Path(existing_meta["report_json_path"])
                        if existing_meta.get("report_json_path")
                        else None
                    ),
                    report_path=(
                        Path(existing_meta["report_path"])
                        if existing_meta.get("report_path")
                        else None
                    ),
                    raw_record_count=int(existing_meta.get("raw_record_count") or 0),
                    valid_count=int(existing_meta.get("valid_count") or 0),
                    invalid_count=int(existing_meta.get("invalid_count") or 0),
                    within_batch_duplicates=int(existing_meta.get("within_batch_duplicates") or 0),
                    cross_batch_duplicates=int(existing_meta.get("cross_batch_duplicates") or 0),
                    malformed_load_count=int(existing_meta.get("malformed_load_count") or 0),
                    processed_count=int(existing_meta.get("processed_count") or 0),
                    etl_processed_at_utc=existing_meta.get("etl_processed_at_utc"),
                )
        if prev_status == "failed" and not retry_failed and not force:
            return BatchIngestionResult(
                batch_id=resolved_batch_id,
                run_id=run_id,
                source_file=src_path,
                status="skipped_failed",
                batch_timestamp_utc=batch_ts_iso,
                errors=[str(existing_meta.get("error") or "Previously failed batch skipped.")],
            )

    # Mark in_progress atomically so interrupted processing is never mistaken for success
    registry.setdefault("batches", {})[resolved_batch_id] = {
        "batch_id": resolved_batch_id,
        "batch_timestamp_utc": batch_ts_iso,
        "status": "in_progress",
        "source_file": str(src_path),
        "run_id": run_id,
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    save_batch_registry(registry, dirs["metadata"])

    res = BatchIngestionResult(
        batch_id=resolved_batch_id,
        run_id=run_id,
        source_file=src_path,
        status="failed",
        batch_timestamp_utc=batch_ts_iso,
    )

    try:
        if not src_path.exists() or not src_path.is_file():
            raise FileNotFoundError(f"Raw batch file not found: {src_path}")

        raw_md5 = compute_file_md5(src_path)
        load_res = load_dataset(src_path, dataset_format="gkg_2_1")
        res.raw_record_count = load_res.raw_record_count
        res.malformed_load_count = len(load_res.malformed_records)
        res.warnings.extend(load_res.warnings)

        # Refine batch_id from GKGRECORDID if filename did not carry a 14-digit prefix
        if batch_id is None and not _BATCH_PREFIX_RE.match(src_path.name):
            resolved_batch_id = _infer_batch_id(src_path, load_res.df)
            res.batch_id = resolved_batch_id
            _, inferred_ts = extract_gkg_batch_timestamp(f"{resolved_batch_id}-0")
            batch_ts_iso = inferred_ts.isoformat() if inferred_ts is not None else batch_ts_iso
            res.batch_timestamp_utc = batch_ts_iso

        schema_res = detect_schema(load_res.df.columns, dataset_format="gkg_2_1")
        val_report = validate_dataset(
            load_res.df,
            schema_res,
            gkg_config=gkg_config,
        )
        res.invalid_count = val_report.invalid_records
        res.within_batch_duplicates = val_report.duplicate_records
        res.warnings.extend(w for w in val_report.warnings if w not in res.warnings)
        res.errors.extend(val_report.errors)

        rejected_frames: list[pd.DataFrame] = []
        if not val_report.rejected_df.empty:
            rejected_frames.append(val_report.rejected_df)
        if load_res.malformed_records:
            malformed_df = pd.DataFrame(load_res.malformed_records)
            malformed_df["rejection_reason"] = malformed_df["error"].apply(
                lambda err: f"Malformed raw record at load: {err}"
            )
            rejected_frames.append(malformed_df)

        if not val_report.is_valid_dataset or val_report.valid_df.empty:
            raise ValueError(
                "; ".join(val_report.errors) or "No valid GKG 2.1 records found in batch."
            )

        # Cross-batch deduplication against previously processed batches
        existing_ids = get_existing_gkg_ids(output_directory, exclude_batch_id=resolved_batch_id)
        valid_df = val_report.valid_df
        keep_mask: list[bool] = []
        cross_dup_reasons: list[str] = []
        for raw_id in valid_df["GKGRECORDID"]:
            norm_id = "" if raw_id is None else str(raw_id).strip()
            if norm_id and norm_id in existing_ids:
                keep_mask.append(False)
                cross_dup_reasons.append(
                    f"Cross-batch duplicate GKGRECORDID (first seen in batch {existing_ids[norm_id]})"
                )
            else:
                keep_mask.append(True)

        keep_series = pd.Series(keep_mask, index=valid_df.index)
        cross_dup_df = valid_df.loc[~keep_series].copy()
        if not cross_dup_df.empty:
            cross_dup_df["rejection_reason"] = cross_dup_reasons
            rejected_frames.append(cross_dup_df)
        res.cross_batch_duplicates = len(cross_dup_df)

        unique_valid_df = valid_df.loc[keep_series].copy().reset_index(drop=True)
        trans_res = transform_dataset(unique_valid_df, schema_result=schema_res)
        processed_df = trans_res.df
        if not trans_res.duplicates_df.empty:
            rejected_frames.append(trans_res.duplicates_df)
            res.within_batch_duplicates += len(trans_res.duplicates_df)

        # Attach batch ingestion provenance alongside GKG record-level batch timestamps
        processed_df["source_batch_id"] = pd.Series(
            [resolved_batch_id] * len(processed_df), index=processed_df.index, dtype="string"
        )
        processed_df["source_batch_file"] = pd.Series(
            [src_path.name] * len(processed_df), index=processed_df.index, dtype="string"
        )

        res.processed_count = len(processed_df)
        res.valid_count = len(processed_df)
        res.parquet_path = save_batch_parquet(processed_df, resolved_batch_id, dirs["batches"])

        if rejected_frames:
            combined_rejected = pd.concat(rejected_frames, ignore_index=True)
            res.rejected_path = save_rejected_records(
                combined_rejected,
                f"gkg_{resolved_batch_id}",
                dirs["rejected"],
                run_id,
            )

        has_issues = (
            res.invalid_count > 0
            or res.within_batch_duplicates > 0
            or res.cross_batch_duplicates > 0
            or res.malformed_load_count > 0
        )
        res.status = "partial_success" if has_issues else "success"
        res.etl_processed_at_utc = datetime.now(timezone.utc).isoformat()

        summary_text = (
            f"InsightGraph GKG Batch Report\n"
            f"Batch ID: {resolved_batch_id}\n"
            f"Status: {res.status.upper()}\n"
            f"Source File: {src_path}\n"
            f"Raw Records: {res.raw_record_count:,}\n"
            f"Processed Unique Records: {res.processed_count:,}\n"
            f"Invalid Records: {res.invalid_count:,}\n"
            f"Within-Batch Duplicates: {res.within_batch_duplicates:,}\n"
            f"Cross-Batch Duplicates: {res.cross_batch_duplicates:,}\n"
            f"Parquet Path: {res.parquet_path}\n"
        )
        j_path, t_path = save_processing_report(
            res.to_dict(),
            summary_text,
            f"batch_{resolved_batch_id}",
            dirs["reports"],
            run_id,
        )
        res.report_json_path = j_path
        res.report_path = t_path

        registry = load_batch_registry(dirs["metadata"])
        registry.setdefault("batches", {})[resolved_batch_id] = {
            "batch_id": resolved_batch_id,
            "batch_timestamp_utc": batch_ts_iso,
            "status": res.status,
            "source_file": str(src_path),
            "raw_md5": raw_md5,
            "parquet_path": str(res.parquet_path),
            "rejected_path": str(res.rejected_path) if res.rejected_path else None,
            "report_json_path": str(j_path),
            "report_path": str(t_path),
            "raw_record_count": res.raw_record_count,
            "valid_count": res.valid_count,
            "invalid_count": res.invalid_count,
            "within_batch_duplicates": res.within_batch_duplicates,
            "cross_batch_duplicates": res.cross_batch_duplicates,
            "malformed_load_count": res.malformed_load_count,
            "processed_count": res.processed_count,
            "etl_processed_at_utc": res.etl_processed_at_utc,
            "run_id": run_id,
            "error": None,
        }
        save_batch_registry(registry, dirs["metadata"])
    except (DataIngestionError, FileNotFoundError, OSError, ValueError) as exc:
        err_msg = str(exc)
        logger.error("Batch '%s' ingestion failed: %s", resolved_batch_id, err_msg)
        res.status = "failed"
        res.errors.append(err_msg)
        res.etl_processed_at_utc = datetime.now(timezone.utc).isoformat()

        j_path, t_path = save_processing_report(
            res.to_dict(),
            f"InsightGraph GKG Batch Report (FAILED)\nBatch ID: {resolved_batch_id}\nError: {err_msg}\n",
            f"batch_{resolved_batch_id}",
            dirs["reports"],
            run_id,
        )
        res.report_json_path = j_path
        res.report_path = t_path

        registry = load_batch_registry(dirs["metadata"])
        registry.setdefault("batches", {})[resolved_batch_id] = {
            "batch_id": resolved_batch_id,
            "batch_timestamp_utc": batch_ts_iso,
            "status": "failed",
            "source_file": str(src_path),
            "parquet_path": None,
            "report_json_path": str(j_path),
            "report_path": str(t_path),
            "raw_record_count": res.raw_record_count,
            "processed_count": 0,
            "etl_processed_at_utc": res.etl_processed_at_utc,
            "run_id": run_id,
            "error": err_msg,
        }
        save_batch_registry(registry, dirs["metadata"])

    return res


def ingest_gkg_batches(
    raw_files: Iterable[Union[str, Path]],
    output_directory: Union[str, Path] = "data",
    *,
    force: bool = False,
    retry_failed: bool = True,
    gkg_config: Optional[GKGValidationConfig] = None,
) -> MultiBatchIngestionSummary:
    """Process multiple raw GKG 2.1 batch files sequentially in chronological order."""
    sorted_files = sorted((Path(p) for p in raw_files), key=lambda p: p.name)
    summary = MultiBatchIngestionSummary(total_files=len(sorted_files))

    for path in sorted_files:
        res = ingest_gkg_batch(
            path,
            output_directory=output_directory,
            force=force,
            retry_failed=retry_failed,
            gkg_config=gkg_config,
        )
        summary.results.append(res)
        if res.status in ("success", "partial_success"):
            summary.processed_batches += 1
            summary.total_records_written += res.processed_count
            summary.total_cross_batch_duplicates += res.cross_batch_duplicates
            summary.total_within_batch_duplicates += res.within_batch_duplicates
            summary.total_invalid_records += res.invalid_count
        elif res.status in ("skipped_existing", "skipped_failed"):
            summary.skipped_batches += 1
        else:
            summary.failed_batches += 1

    return summary
