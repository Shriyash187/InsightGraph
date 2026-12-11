"""Reusable, UI-independent ETL pipeline orchestrating Extract, Transform, and Load."""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Iterable, Mapping, Optional, Union

import pandas as pd

from modules.gkg import GKGValidationConfig
from modules.loader import DataIngestionError, LoadResult, load_dataset
from modules.logging_config import get_logger, setup_logging
from modules.schema import SchemaDetectionResult, detect_schema
from modules.storage import (
    ensure_storage_dirs,
    make_run_id,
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
