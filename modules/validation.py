"""Dataset validation module with record-level rejection and readable reporting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd

from modules.cleaning import (
    clean_text,
    is_missing_value,
    is_unexpected_container,
    is_valid_url,
    parse_date_value,
)
from modules.gkg import (
    GKG_RECORD_ID_RE,
    GKGValidationConfig,
    detect_gkg_outliers,
    parse_gkg_date,
    parse_gkg_locations,
    parse_gkg_v2tone,
    validate_document_identifier,
)
from modules.logging_config import get_logger
from modules.schema import STANDARD_SCHEMA_FIELDS, SchemaDetectionResult, apply_schema_mapping

logger = get_logger(__name__)


@dataclass
class ValidationReport:
    """Comprehensive validation output with summary counts, warnings, and split DataFrames."""

    total_records: int
    valid_records: int
    invalid_records: int
    duplicate_records: int
    is_valid_dataset: bool
    missing_required_columns: list[str] = field(default_factory=list)
    missing_dates_count: int = 0
    invalid_dates_count: int = 0
    missing_categories_count: int = 0
    missing_titles_count: int = 0
    empty_content_count: int = 0
    missing_sources_count: int = 0
    missing_urls_count: int = 0
    invalid_urls_count: int = 0
    unexpected_type_count: int = 0
    malformed_records_count: int = 0
    schema_type: str = "generic"
    outlier_records_count: int = 0
    distribution_stats: dict[str, dict[str, float]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    valid_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    invalid_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    duplicates_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    rejected_df: pd.DataFrame = field(default_factory=pd.DataFrame)

    def format_report(self) -> str:
        """Render a clean human-readable Dataset Validation Report."""
        lines = [
            f"Dataset Validation Report (schema={self.schema_type})",
            "",
            f"Total Records: {self.total_records:,}",
            f"Valid Records: {self.valid_records:,}",
            f"Invalid Records: {self.invalid_records:,}",
            f"Duplicate Records: {self.duplicate_records:,}",
        ]
        if self.outlier_records_count > 0:
            lines.append(
                f"Flagged Unusual Records (retained): {self.outlier_records_count:,}"
            )

        if self.distribution_stats:
            lines.append("")
            lines.append("Observed Numeric Distributions (Outlier Inspection):")
            for col_name, stats in self.distribution_stats.items():
                summary = ", ".join(f"{k}={v:.2f}" for k, v in stats.items())
                lines.append(f"- {col_name}: {summary}")

        if self.errors:
            lines.append("")
            lines.append("Errors:")
            for err in self.errors:
                lines.append(f"- {err}")

        if self.warnings:
            lines.append("")
            lines.append("Warnings:")
            for warning in self.warnings:
                lines.append(f"- {warning}")

        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        """Serialize summary metrics and messages without large DataFrames."""
        return {
            "schema_type": self.schema_type,
            "total_records": self.total_records,
            "valid_records": self.valid_records,
            "invalid_records": self.invalid_records,
            "duplicate_records": self.duplicate_records,
            "outlier_records_count": self.outlier_records_count,
            "distribution_stats": dict(self.distribution_stats),
            "is_valid_dataset": self.is_valid_dataset,
            "missing_required_columns": list(self.missing_required_columns),
            "missing_dates_count": self.missing_dates_count,
            "invalid_dates_count": self.invalid_dates_count,
            "missing_categories_count": self.missing_categories_count,
            "missing_titles_count": self.missing_titles_count,
            "empty_content_count": self.empty_content_count,
            "missing_sources_count": self.missing_sources_count,
            "missing_urls_count": self.missing_urls_count,
            "invalid_urls_count": self.invalid_urls_count,
            "unexpected_type_count": self.unexpected_type_count,
            "malformed_records_count": self.malformed_records_count,
            "warnings": list(self.warnings),
            "errors": list(self.errors),
        }


def _build_duplicate_key(row_title: Any, row_content: Any) -> Optional[tuple[str, str]]:
    """Build canonical duplicate key from normalized title and content."""
    norm_title = (clean_text(row_title) or "").lower()
    norm_content = (clean_text(row_content) or "").lower()
    if not norm_title and not norm_content:
        return None
    return (norm_title, norm_content)


def _validate_gkg_21(
    working_df: pd.DataFrame,
    schema_result: SchemaDetectionResult,
    gkg_config: Optional[GKGValidationConfig] = None,
) -> ValidationReport:
    """Validate GDELT GKG 2.1 records without discarding missing optional fields or outliers."""
    cfg = gkg_config or GKGValidationConfig()
    total_records = len(working_df)
    errors: list[str] = []
    warnings: list[str] = list(schema_result.warnings)

    if not schema_result.has_usable_text:
        errors.extend(schema_result.errors)
        rejected = working_df.copy()
        rejected["rejection_reason"] = "; ".join(schema_result.errors)
        return ValidationReport(
            schema_type="gkg_2_1",
            total_records=total_records,
            valid_records=0,
            invalid_records=total_records,
            duplicate_records=0,
            is_valid_dataset=False,
            missing_required_columns=list(schema_result.missing_fields),
            malformed_records_count=total_records,
            warnings=warnings,
            errors=errors,
            invalid_df=rejected,
            rejected_df=rejected,
        )

    std_df = apply_schema_mapping(working_df, schema_result)

    missing_dates_count = 0
    invalid_dates_count = 0
    missing_sources_count = 0
    missing_urls_count = 0
    invalid_urls_count = 0
    invalid_tone_count = 0
    invalid_coord_count = 0
    invalid_id_count = 0
    malformed_records_count = 0

    invalid_indices: list[Any] = []
    invalid_reasons: dict[Any, str] = {}
    candidate_indices: list[Any] = []
    row_validation_notes: dict[Any, list[str]] = {}
    tone_values_for_outliers: dict[Any, Optional[float]] = {}
    wc_values_for_outliers: dict[Any, Optional[float]] = {}

    for idx, row in std_df.iterrows():
        reasons: list[str] = []
        notes: list[str] = []

        raw_id = row["GKGRECORDID"]
        rec_id = None if is_missing_value(raw_id) else str(raw_id).strip()
        if rec_id is None:
            invalid_id_count += 1
            malformed_records_count += 1
            reasons.append("Missing GKGRECORDID")
        elif not GKG_RECORD_ID_RE.match(rec_id):
            invalid_id_count += 1
            msg = f"Invalid GKGRECORDID format '{rec_id}'"
            if cfg.reject_invalid_record_id:
                malformed_records_count += 1
                reasons.append(msg)
            else:
                notes.append(msg)

        # V2.1DATE validation
        raw_date = row["V2.1DATE"]
        if is_missing_value(raw_date):
            missing_dates_count += 1
        else:
            _, date_err = parse_gkg_date(raw_date)
            if date_err is not None:
                invalid_dates_count += 1
                notes.append(date_err)
                if cfg.reject_invalid_dates:
                    reasons.append(date_err)

        if is_missing_value(row["SourceCommonName"]):
            missing_sources_count += 1

        # DocumentIdentifier validation respects SourceCollectionIdentifier semantics
        raw_doc = row["DocumentIdentifier"]
        sci_raw = row["SourceCollectionIdentifier"]
        is_doc_ok, _, _, doc_issue = validate_document_identifier(raw_doc, sci_raw)
        if is_doc_ok is None:
            missing_urls_count += 1
        elif not is_doc_ok:
            invalid_urls_count += 1
            msg = doc_issue or "Invalid DocumentIdentifier URL"
            notes.append(msg)
            if cfg.reject_invalid_urls:
                reasons.append(msg)

        # V2Tone field-level validation (never rejects entire record merely for bad optional tone)
        parsed_tone, tone_issues = parse_gkg_v2tone(row["V2Tone"])
        if tone_issues:
            invalid_tone_count += 1
            notes.extend(tone_issues)
        else:
            tone_values_for_outliers[idx] = parsed_tone.get("v2tone_tone")
            wc_values_for_outliers[idx] = parsed_tone.get("v2tone_word_count")

        # Location coordinate bounds check (empty Locations / V2Locations are valid per GKG 2.1)
        _, _, v1_loc_issues = parse_gkg_locations(row["Locations"], v2=False)
        _, _, v2_loc_issues = parse_gkg_locations(row["V2Locations"], v2=True)
        loc_issues = v1_loc_issues + [i for i in v2_loc_issues if i not in v1_loc_issues]
        if loc_issues:
            invalid_coord_count += len(loc_issues)
            notes.extend(loc_issues)

        row_validation_notes[idx] = notes
        if reasons:
            invalid_indices.append(idx)
            invalid_reasons[idx] = "; ".join(reasons)
        else:
            candidate_indices.append(idx)

    # Duplicate detection strictly by GKGRECORDID (never merge different documents)
    seen_gkg_ids: set[str] = set()
    valid_indices: list[Any] = []
    duplicate_indices: list[Any] = []

    for idx in candidate_indices:
        rec_id = str(std_df.loc[idx, "GKGRECORDID"]).strip()
        if rec_id in seen_gkg_ids:
            duplicate_indices.append(idx)
        else:
            seen_gkg_ids.add(rec_id)
            valid_indices.append(idx)

    # Outlier detection over valid non-duplicate records (retained untouched, flagged only)
    valid_df = std_df.loc[valid_indices].copy() if valid_indices else std_df.iloc[0:0].copy()
    outlier_flags_col: list[str] = []
    distribution_stats: dict[str, dict[str, float]] = {}
    outlier_records_count = 0

    if not valid_df.empty:
        outlier_probe_df = pd.DataFrame(
            {
                "v2tone_tone": [tone_values_for_outliers.get(i) for i in valid_indices],
                "v2tone_word_count": [wc_values_for_outliers.get(i) for i in valid_indices],
            },
            index=valid_indices,
        )
        row_outliers, distribution_stats = detect_gkg_outliers(outlier_probe_df, config=cfg)
        for idx in valid_indices:
            flags = row_outliers.get(idx, [])
            if flags:
                outlier_records_count += 1
            outlier_flags_col.append("; ".join(flags) if flags else "")
        valid_df["outlier_flags"] = pd.Series(
            outlier_flags_col, index=valid_df.index, dtype="string"
        )
        valid_df["validation_issues"] = pd.Series(
            ["; ".join(row_validation_notes.get(i, [])) for i in valid_indices],
            index=valid_df.index,
            dtype="string",
        )

    if invalid_id_count > 0:
        warnings.append(f"{invalid_id_count:,} records have missing or invalid GKGRECORDID.")
    if missing_dates_count > 0:
        warnings.append(f"{missing_dates_count:,} records have missing V2.1DATE values.")
    if invalid_dates_count > 0:
        warnings.append(f"{invalid_dates_count:,} records have invalid V2.1DATE values.")
    if missing_sources_count > 0:
        warnings.append(f"{missing_sources_count:,} records have missing SourceCommonName.")
    if invalid_urls_count > 0:
        warnings.append(f"{invalid_urls_count:,} records have invalid DocumentIdentifier URLs.")
    if invalid_tone_count > 0:
        warnings.append(f"{invalid_tone_count:,} records have malformed or out-of-range V2Tone.")
    if invalid_coord_count > 0:
        warnings.append(f"{invalid_coord_count:,} location coordinate value(s) are out of bounds.")
    if outlier_records_count > 0:
        warnings.append(
            f"{outlier_records_count:,} valid record(s) flagged with unusual-value warnings "
            f"(retained unmodified; configurable thresholds: |V2Tone|>{cfg.tone_unusual_abs_threshold} "
            f"within valid [-100, 100], and Tukey {cfg.iqr_multiplier}*IQR fence when n>={cfg.min_samples_for_iqr})."
        )
    wc_stats = distribution_stats.get("v2tone_word_count")
    if wc_stats and wc_stats.get("iqr_applied", 0.0) == 0.0:
        warnings.append(
            f"Word-count IQR outlier detection skipped: valid sample size "
            f"(n={int(wc_stats['count'])}) is below min_samples_for_iqr={cfg.min_samples_for_iqr}."
        )

    invalid_df = std_df.loc[invalid_indices].copy() if invalid_indices else std_df.iloc[0:0].copy()
    if not invalid_df.empty:
        invalid_df["rejection_reason"] = [invalid_reasons[i] for i in invalid_indices]

    duplicates_df = (
        std_df.loc[duplicate_indices].copy() if duplicate_indices else std_df.iloc[0:0].copy()
    )
    if not duplicates_df.empty:
        duplicates_df["rejection_reason"] = "Duplicate GKGRECORDID"

    rejected_parts = [part for part in (invalid_df, duplicates_df) if not part.empty]
    if rejected_parts:
        rejected_df = pd.concat(rejected_parts, ignore_index=False)
    else:
        rejected_df = std_df.iloc[0:0].copy()
        rejected_df["rejection_reason"] = pd.Series(dtype="string")

    valid_count = len(valid_df)
    invalid_count = len(invalid_df)
    duplicate_count = len(duplicates_df)
    is_valid_dataset = valid_count > 0
    if valid_count == 0:
        errors.append("No valid GKG 2.1 records remained after validation.")

    logger.info(
        "GKG 2.1 validation complete: total=%d, valid=%d, invalid=%d, duplicates=%d, outliers=%d",
        total_records,
        valid_count,
        invalid_count,
        duplicate_count,
        outlier_records_count,
    )

    return ValidationReport(
        schema_type="gkg_2_1",
        total_records=total_records,
        valid_records=valid_count,
        invalid_records=invalid_count,
        duplicate_records=duplicate_count,
        outlier_records_count=outlier_records_count,
        distribution_stats=distribution_stats,
        is_valid_dataset=is_valid_dataset,
        missing_required_columns=[],
        missing_dates_count=missing_dates_count,
        invalid_dates_count=invalid_dates_count,
        missing_sources_count=missing_sources_count,
        missing_urls_count=missing_urls_count,
        invalid_urls_count=invalid_urls_count,
        malformed_records_count=malformed_records_count,
        warnings=warnings,
        errors=errors,
        valid_df=valid_df,
        invalid_df=invalid_df,
        duplicates_df=duplicates_df,
        rejected_df=rejected_df,
    )


def validate_dataset(
    df: pd.DataFrame,
    schema_result: SchemaDetectionResult,
    *,
    reject_invalid_dates: bool = False,
    reject_invalid_urls: bool = False,
    gkg_config: Optional[GKGValidationConfig] = None,
) -> ValidationReport:
    """Validate an ingested dataset against standardized schema and data quality rules.

    Dispatches to dedicated GKG 2.1 validation when `schema_result.schema_type == 'gkg_2_1'`.
    Records missing optional fields are preserved with warnings rather than discarded.
    """
    working_df = df.copy(deep=True)
    total_records = len(working_df)
    errors: list[str] = []
    warnings: list[str] = list(schema_result.warnings)

    # 1. Check empty dataset
    if working_df.empty or total_records == 0:
        errors.append("Dataset is empty (0 records).")
        logger.warning("Validation failed: dataset has 0 records.")
        return ValidationReport(
            schema_type=schema_result.schema_type,
            total_records=0,
            valid_records=0,
            invalid_records=0,
            duplicate_records=0,
            is_valid_dataset=False,
            missing_required_columns=list(schema_result.missing_fields),
            warnings=warnings,
            errors=errors,
            valid_df=working_df,
        )

    if schema_result.schema_type == "gkg_2_1":
        cfg = gkg_config or GKGValidationConfig(
            reject_invalid_dates=reject_invalid_dates,
            reject_invalid_urls=reject_invalid_urls,
        )
        return _validate_gkg_21(working_df, schema_result, gkg_config=cfg)

    # 2. Check required usable text columns
    if not schema_result.has_usable_text:
        errors.extend(schema_result.errors)
        missing_req = ["title", "content"]
        rejected = working_df.copy()
        rejected["rejection_reason"] = "Missing required text columns (title/content)"
        logger.error("Validation failed: missing required title/content columns.")
        return ValidationReport(
            total_records=total_records,
            valid_records=0,
            invalid_records=total_records,
            duplicate_records=0,
            is_valid_dataset=False,
            missing_required_columns=missing_req,
            malformed_records_count=total_records,
            warnings=warnings,
            errors=errors,
            invalid_df=rejected,
            rejected_df=rejected,
        )

    std_df = apply_schema_mapping(working_df, schema_result)

    missing_dates_count = 0
    invalid_dates_count = 0
    missing_categories_count = 0
    missing_titles_count = 0
    empty_content_count = 0
    missing_sources_count = 0
    missing_urls_count = 0
    invalid_urls_count = 0
    unexpected_type_count = 0
    malformed_records_count = 0

    invalid_indices: list[Any] = []
    invalid_reasons: dict[Any, str] = {}
    candidate_indices: list[Any] = []

    fields_to_type_check = [
        f for f in STANDARD_SCHEMA_FIELDS if f in schema_result.reverse_mapping
    ]

    for idx, row in std_df.iterrows():
        reasons: list[str] = []

        # Unexpected container types (dict/list/set/tuple) in standardized fields
        has_unexpected_type = False
        for field_name in fields_to_type_check:
            val = row[field_name]
            if is_unexpected_container(val):
                has_unexpected_type = True
                break

        if has_unexpected_type:
            unexpected_type_count += 1
            malformed_records_count += 1
            reasons.append("Unexpected non-scalar data type in standard field")

        raw_title = row["title"]
        raw_content = row["content"]

        title_clean = clean_text(raw_title) if not is_unexpected_container(raw_title) else None
        content_clean = (
            clean_text(raw_content) if not is_unexpected_container(raw_content) else None
        )

        if title_clean is None:
            missing_titles_count += 1
        if content_clean is None:
            empty_content_count += 1

        if title_clean is None and content_clean is None:
            malformed_records_count += 1
            reasons.append("Missing both title and content (empty or whitespace-only text)")

        # Publication date checks
        raw_date = row["published_at"]
        if is_missing_value(raw_date):
            missing_dates_count += 1
        elif not is_unexpected_container(raw_date) and parse_date_value(raw_date) is None:
            invalid_dates_count += 1
            if reject_invalid_dates:
                reasons.append("Invalid publication date format")

        # Optional field checks
        if is_missing_value(row["category"]):
            missing_categories_count += 1
        if is_missing_value(row["source"]):
            missing_sources_count += 1

        raw_url = row["url"]
        if is_missing_value(raw_url):
            missing_urls_count += 1
        elif not is_unexpected_container(raw_url) and not is_valid_url(raw_url):
            invalid_urls_count += 1
            if reject_invalid_urls:
                reasons.append("Invalid URL format")

        if reasons:
            invalid_indices.append(idx)
            invalid_reasons[idx] = "; ".join(reasons)
        else:
            candidate_indices.append(idx)

    # Duplicate detection across non-invalid candidate records
    seen_keys: set[tuple[str, str]] = set()
    seen_ids: set[str] = set()
    valid_indices: list[Any] = []
    duplicate_indices: list[Any] = []

    for idx in candidate_indices:
        row = std_df.loc[idx]
        dup_key = _build_duplicate_key(row["title"], row["content"])
        raw_id = clean_text(row["article_id"], strip_html=False)

        is_dup = False
        if dup_key is not None and dup_key in seen_keys:
            is_dup = True
        elif raw_id is not None and raw_id in seen_ids and dup_key is None:
            is_dup = True

        if is_dup:
            duplicate_indices.append(idx)
        else:
            valid_indices.append(idx)
            if dup_key is not None:
                seen_keys.add(dup_key)
            if raw_id is not None:
                seen_ids.add(raw_id)

    # Human-readable warnings (real counts only)
    if missing_titles_count > 0:
        warnings.append(f"{missing_titles_count:,} records have missing titles.")
    if empty_content_count > 0:
        warnings.append(f"{empty_content_count:,} records have empty article content.")
    if missing_dates_count > 0:
        warnings.append(f"{missing_dates_count:,} records have missing publication dates.")
    if invalid_dates_count > 0:
        warnings.append(f"{invalid_dates_count:,} records have invalid publication dates.")
    if missing_categories_count > 0:
        warnings.append(f"{missing_categories_count:,} records have missing categories.")
    if missing_sources_count > 0:
        warnings.append(f"{missing_sources_count:,} records have missing sources.")
    if invalid_urls_count > 0:
        warnings.append(f"{invalid_urls_count:,} records have invalid URLs.")
    if unexpected_type_count > 0:
        warnings.append(
            f"{unexpected_type_count:,} records contain unexpected non-scalar data types."
        )

    valid_df = std_df.loc[valid_indices].copy() if valid_indices else std_df.iloc[0:0].copy()

    invalid_df = std_df.loc[invalid_indices].copy() if invalid_indices else std_df.iloc[0:0].copy()
    if not invalid_df.empty:
        invalid_df["rejection_reason"] = [invalid_reasons[i] for i in invalid_indices]

    duplicates_df = (
        std_df.loc[duplicate_indices].copy() if duplicate_indices else std_df.iloc[0:0].copy()
    )
    if not duplicates_df.empty:
        duplicates_df["rejection_reason"] = "Duplicate record"

    rejected_parts = [part for part in (invalid_df, duplicates_df) if not part.empty]
    if rejected_parts:
        rejected_df = pd.concat(rejected_parts, ignore_index=False)
    else:
        rejected_df = std_df.iloc[0:0].copy()
        rejected_df["rejection_reason"] = pd.Series(dtype="string")

    valid_count = len(valid_df)
    invalid_count = len(invalid_df)
    duplicate_count = len(duplicates_df)
    is_valid_dataset = valid_count > 0

    if valid_count == 0:
        errors.append("No valid records remained after validation.")

    logger.info(
        "Validation complete: total=%d, valid=%d, invalid=%d, duplicates=%d",
        total_records,
        valid_count,
        invalid_count,
        duplicate_count,
    )

    return ValidationReport(
        total_records=total_records,
        valid_records=valid_count,
        invalid_records=invalid_count,
        duplicate_records=duplicate_count,
        is_valid_dataset=is_valid_dataset,
        missing_required_columns=[],
        missing_dates_count=missing_dates_count,
        invalid_dates_count=invalid_dates_count,
        missing_categories_count=missing_categories_count,
        missing_titles_count=missing_titles_count,
        empty_content_count=empty_content_count,
        missing_sources_count=missing_sources_count,
        missing_urls_count=missing_urls_count,
        invalid_urls_count=invalid_urls_count,
        unexpected_type_count=unexpected_type_count,
        malformed_records_count=malformed_records_count,
        warnings=warnings,
        errors=errors,
        valid_df=valid_df,
        invalid_df=invalid_df,
        duplicates_df=duplicates_df,
        rejected_df=rejected_df,
    )
