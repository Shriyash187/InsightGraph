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
from modules.etl import ETLResult, run_etl
from modules.gkg import GKG_21_COLUMNS, GKGValidationConfig
from modules.loader import (
    DataIngestionError,
    EmptyDatasetError,
    LoadResult,
    MalformedFileError,
    UnsupportedFileFormatError,
    load_dataset,
)
from modules.schema import SchemaDetectionResult, detect_schema
from modules.validation import ValidationReport, validate_dataset

__all__ = [
    "DataIngestionError",
    "EmptyDatasetError",
    "ETLResult",
    "GKG_21_COLUMNS",
    "GKGValidationConfig",
    "LoadResult",
    "MalformedFileError",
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
    "filter_records_by_entity",
    "filter_records_by_source",
    "filter_records_by_theme",
    "list_processed_datasets",
    "load_dataset",
    "load_processed_parquet",
    "run_etl",
    "run_full_analysis",
    "validate_dataset",
]
