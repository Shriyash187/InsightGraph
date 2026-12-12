"""InsightGraph modules package."""

from modules.analysis import (
    analyze_coverage_over_time,
    analyze_entities,
    analyze_sources,
    analyze_themes,
    analyze_time_trends,
    analyze_topics,
    compute_dataset_overview,
    filter_records_by_entity,
    filter_records_by_source,
    filter_records_by_theme,
    list_processed_datasets,
    load_processed_parquet,
    run_full_analysis,
)
from modules.etl import (
    BatchIngestionResult,
    ETLResult,
    MultiBatchIngestionSummary,
    discover_raw_gkg_batches,
    ingest_gkg_batch,
    ingest_gkg_batches,
    run_etl,
)
from modules.gkg import GKG_21_COLUMNS, GKGValidationConfig, extract_gkg_batch_timestamp
from modules.loader import (
    DataIngestionError,
    EmptyDatasetError,
    LoadResult,
    MalformedFileError,
    UnsupportedFileFormatError,
    load_dataset,
)
from modules.schema import SchemaDetectionResult, detect_schema
from modules.storage import (
    list_processed_batches,
    load_batch_parquet,
    load_combined_batches,
)
from modules.validation import ValidationReport, validate_dataset

__all__ = [
    "BatchIngestionResult",
    "DataIngestionError",
    "EmptyDatasetError",
    "ETLResult",
    "GKG_21_COLUMNS",
    "GKGValidationConfig",
    "LoadResult",
    "MalformedFileError",
    "MultiBatchIngestionSummary",
    "SchemaDetectionResult",
    "UnsupportedFileFormatError",
    "ValidationReport",
    "analyze_coverage_over_time",
    "analyze_entities",
    "analyze_sources",
    "analyze_themes",
    "analyze_time_trends",
    "analyze_topics",
    "compute_dataset_overview",
    "detect_schema",
    "discover_raw_gkg_batches",
    "extract_gkg_batch_timestamp",
    "filter_records_by_entity",
    "filter_records_by_source",
    "filter_records_by_theme",
    "ingest_gkg_batch",
    "ingest_gkg_batches",
    "list_processed_batches",
    "list_processed_datasets",
    "load_batch_parquet",
    "load_combined_batches",
    "load_dataset",
    "load_processed_parquet",
    "run_etl",
    "run_full_analysis",
    "validate_dataset",
]
