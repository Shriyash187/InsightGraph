"""Schema detection and normalization mapping for heterogeneous news datasets."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional

import pandas as pd

from modules.gkg import GKG_21_COLUMNS, GKG_21_HEADER_ALIASES
from modules.logging_config import get_logger

logger = get_logger(__name__)

STANDARD_SCHEMA_FIELDS: tuple[str, ...] = (
    "article_id",
    "title",
    "content",
    "published_at",
    "category",
    "source",
    "url",
    "country",
)

TEXT_REQUIRED_FIELDS: tuple[str, ...] = ("title", "content")
OPTIONAL_SCHEMA_FIELDS: tuple[str, ...] = (
    "article_id",
    "published_at",
    "category",
    "source",
    "url",
    "country",
)

# Ordered by priority when multiple aliases exist in the same dataset.
DEFAULT_SCHEMA_ALIASES: dict[str, tuple[str, ...]] = {
    "article_id": (
        "article_id",
        "id",
        "news_id",
        "doc_id",
        "record_id",
        "globaleventid",
        "global_event_id",
    ),
    "title": (
        "title",
        "headline",
        "article_title",
        "news_title",
        "head_line",
    ),
    "content": (
        "content",
        "description",
        "short_description",
        "text",
        "article",
        "article_text",
        "body",
        "summary",
        "full_text",
    ),
    "published_at": (
        "published_at",
        "date",
        "publish_date",
        "published_date",
        "timestamp",
        "pub_date",
        "created_at",
        "sqldate",
    ),
    "category": (
        "category",
        "section",
        "topic",
        "news_category",
        "themes",
        "theme",
    ),
    "source": (
        "source",
        "publisher",
        "news_source",
        "source_name",
        "sourcecommonname",
        "outlet",
        "domain",
    ),
    "url": (
        "url",
        "link",
        "article_url",
        "sourceurl",
        "source_url",
        "web_url",
    ),
    "country": (
        "country",
        "country_name",
        "location",
        "actiongeo_countrycode",
        "actiongeo_fullname",
    ),
}


def normalize_column_name(name: object) -> str:
    """Normalize a column name for case-insensitive exact alias matching."""
    text = str(name).strip().lower()
    text = re.sub(r"[\s\-./]+", "_", text)
    text = re.sub(r"_+", "_", text)
    return text.strip("_")


def build_schema_aliases(
    custom_mappings: Optional[Mapping[str, Iterable[str]]] = None,
) -> dict[str, list[str]]:
    """Build extensible schema alias table merging defaults with custom overrides."""
    merged: dict[str, list[str]] = {
        field_name: [normalize_column_name(alias) for alias in aliases]
        for field_name, aliases in DEFAULT_SCHEMA_ALIASES.items()
    }
    if custom_mappings:
        for target_field, aliases in custom_mappings.items():
            target_norm = normalize_column_name(target_field)
            if target_norm not in merged:
                merged[target_norm] = []
            for alias in aliases:
                alias_norm = normalize_column_name(alias)
                if alias_norm and alias_norm not in merged[target_norm]:
                    merged[target_norm].append(alias_norm)
    return merged


@dataclass
class SchemaDetectionResult:
    """Structured result of mapping dataset columns to InsightGraph's schema."""

    column_mapping: dict[str, str]
    reverse_mapping: dict[str, str]
    unmapped_columns: list[str]
    missing_fields: list[str]
    has_usable_text: bool
    schema_type: str = "generic"
    primary_id_field: str = "article_id"
    ambiguous_mappings: dict[str, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_type": self.schema_type,
            "primary_id_field": self.primary_id_field,
            "column_mapping": dict(self.column_mapping),
            "reverse_mapping": dict(self.reverse_mapping),
            "unmapped_columns": list(self.unmapped_columns),
            "missing_fields": list(self.missing_fields),
            "has_usable_text": self.has_usable_text,
            "ambiguous_mappings": {k: list(v) for k, v in self.ambiguous_mappings.items()},
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }

    def format_summary(self) -> str:
        lines = [
            f"Schema Detection Summary (type={self.schema_type}, primary_id={self.primary_id_field})",
            "",
            "Mapped Columns:",
        ]
        if self.reverse_mapping:
            for target, source in self.reverse_mapping.items():
                lines.append(f"- {target} <- '{source}'")
        else:
            lines.append("- (none)")

        lines.append("")
        if self.schema_type == "gkg_2_1":
            lines.append(f"Valid GKG 2.1 Core Structure: {self.has_usable_text}")
        else:
            lines.append(f"Has Usable Text (title or content): {self.has_usable_text}")
        if self.ambiguous_mappings:
            lines.append("")
            lines.append("Ambiguous Mappings:")
            for key, candidates in self.ambiguous_mappings.items():
                lines.append(f"- {key}: {candidates}")
        if self.missing_fields:
            lines.append("")
            lines.append(f"Missing Standard Fields: {', '.join(self.missing_fields)}")
        if self.unmapped_columns:
            lines.append(
                f"Preserved Extra Columns: {', '.join(self.unmapped_columns)}"
            )
        if self.errors:
            lines.append("")
            lines.append("Errors:")
            for err in self.errors:
                lines.append(f"- {err}")
        return "\n".join(lines)


def is_gkg_21_columns(columns: Iterable[object]) -> bool:
    """Return True if column names match the GDELT GKG 2.1 codebook schema."""
    norm_cols = {str(col).strip().lower() for col in columns}
    if "gkgrecordid" in norm_cols and (
        "v2.1date" in norm_cols or "documentidentifier" in norm_cols or "v2tone" in norm_cols
    ):
        return True
    matched_gkg = sum(1 for c in norm_cols if c in GKG_21_HEADER_ALIASES)
    return matched_gkg >= 20


def _detect_gkg_21_schema(original_columns: list[str]) -> SchemaDetectionResult:
    """Build a dedicated GKG 2.1 SchemaDetectionResult preserving all 27 GKG fields."""
    column_mapping: dict[str, str] = {}
    reverse_mapping: dict[str, str] = {}
    ambiguous_mappings: dict[str, list[str]] = {}
    warnings: list[str] = []

    for orig in original_columns:
        target = GKG_21_HEADER_ALIASES.get(orig.strip().lower())
        if target is None:
            continue
        if target in reverse_mapping:
            ambiguous_mappings.setdefault(target, [reverse_mapping[target]]).append(orig)
            warnings.append(
                f"Duplicate GKG 2.1 column for '{target}': '{orig}'; retaining '{reverse_mapping[target]}'."
            )
            continue
        reverse_mapping[target] = orig
        column_mapping[orig] = target

    unmapped_columns = [c for c in original_columns if c not in column_mapping]
    missing_fields = [c for c in GKG_21_COLUMNS if c not in reverse_mapping]

    errors: list[str] = []
    for required_field in ("GKGRECORDID", "V2.1DATE"):
        if required_field not in reverse_mapping:
            errors.append(
                f"Missing required GKG 2.1 column '{required_field}'. "
                f"Found columns: {original_columns}."
            )

    if missing_fields and not errors:
        warnings.append(
            f"GKG 2.1 dataset is missing {len(missing_fields)} column(s): {', '.join(missing_fields)}."
        )

    has_core_gkg = len(errors) == 0
    logger.info(
        "Detected GKG 2.1 schema: mapped=%d/%d, unmapped=%d, valid_core=%s",
        len(reverse_mapping),
        len(GKG_21_COLUMNS),
        len(unmapped_columns),
        has_core_gkg,
    )

    return SchemaDetectionResult(
        column_mapping=column_mapping,
        reverse_mapping=reverse_mapping,
        unmapped_columns=unmapped_columns,
        missing_fields=missing_fields,
        has_usable_text=has_core_gkg,
        schema_type="gkg_2_1",
        primary_id_field="GKGRECORDID",
        ambiguous_mappings=ambiguous_mappings,
        errors=errors,
        warnings=warnings,
    )


def detect_schema(
    columns: Iterable[object],
    custom_mappings: Optional[Mapping[str, Iterable[str]]] = None,
    *,
    dataset_format: Optional[str] = None,
) -> SchemaDetectionResult:
    """Detect mappings from input dataset columns to GKG 2.1 or the standard article schema.

    Uses exact normalized alias lookup so unrelated columns with similar
    substrings (e.g., 'valid' or 'video_id') are never falsely mapped.
    """
    original_columns = [str(col) for col in columns]

    if dataset_format == "gkg_2_1" or (
        dataset_format != "generic" and is_gkg_21_columns(original_columns)
    ):
        return _detect_gkg_21_schema(original_columns)

    aliases_by_target = build_schema_aliases(custom_mappings)

    # Reverse index: normalized alias -> list of target fields that claim it
    alias_to_targets: dict[str, list[str]] = {}
    for target, aliases in aliases_by_target.items():
        for alias in aliases:
            alias_to_targets.setdefault(alias, []).append(target)

    # Collect candidates per target field and detect cross-target collisions
    candidates_per_target: dict[str, list[str]] = {}
    ambiguous_mappings: dict[str, list[str]] = {}
    warnings: list[str] = []

    for orig_col in original_columns:
        norm_col = normalize_column_name(orig_col)
        matched_targets = alias_to_targets.get(norm_col, [])
        if len(matched_targets) > 1:
            ambiguous_mappings[f"column:{orig_col}"] = list(matched_targets)
            warnings.append(
                f"Column '{orig_col}' matches multiple target fields {matched_targets}; "
                f"selected '{matched_targets[0]}'."
            )
        if matched_targets:
            chosen_target = matched_targets[0]
            candidates_per_target.setdefault(chosen_target, []).append(orig_col)

    # Resolve multiple incoming columns competing for the same target field
    column_mapping: dict[str, str] = {}
    reverse_mapping: dict[str, str] = {}

    for target, candidates in candidates_per_target.items():
        if len(candidates) == 1:
            chosen = candidates[0]
        else:
            priority_list = aliases_by_target.get(target, [])
            chosen = min(
                candidates,
                key=lambda col: (
                    priority_list.index(normalize_column_name(col))
                    if normalize_column_name(col) in priority_list
                    else len(priority_list)
                ),
            )
            ambiguous_mappings[target] = list(candidates)
            warnings.append(
                f"Multiple columns {candidates} map to '{target}'; "
                f"selected '{chosen}' and preserved others as metadata."
            )
        reverse_mapping[target] = chosen
        column_mapping[chosen] = target

    unmapped_columns = [col for col in original_columns if col not in column_mapping]
    missing_fields = [
        field_name
        for field_name in STANDARD_SCHEMA_FIELDS
        if field_name not in reverse_mapping
    ]

    has_title = "title" in reverse_mapping
    has_content = "content" in reverse_mapping
    has_usable_text = has_title or has_content

    errors: list[str] = []
    if not original_columns:
        errors.append("Dataset has no columns to map.")
    elif not has_usable_text:
        errors.append(
            "Dataset cannot be processed for news analysis because neither a usable "
            "'title' (e.g., headline, title) nor 'content' (e.g., description, text, "
            "short_description) column was detected. "
            f"Found columns: {original_columns}."
        )

    if has_usable_text and (not has_title or not has_content):
        missing_text_field = "title" if not has_title else "content"
        warnings.append(
            f"Only '{'title' if has_title else 'content'}' column was mapped; "
            f"'{missing_text_field}' is absent."
        )

    logger.info(
        "Schema detection complete: mapped=%s, unmapped=%d, usable_text=%s, ambiguous=%d",
        list(reverse_mapping.keys()),
        len(unmapped_columns),
        has_usable_text,
        len(ambiguous_mappings),
    )

    return SchemaDetectionResult(
        column_mapping=column_mapping,
        reverse_mapping=reverse_mapping,
        unmapped_columns=unmapped_columns,
        missing_fields=missing_fields,
        has_usable_text=has_usable_text,
        ambiguous_mappings=ambiguous_mappings,
        errors=errors,
        warnings=warnings,
    )


def apply_schema_mapping(
    df: pd.DataFrame,
    schema_result: SchemaDetectionResult,
) -> pd.DataFrame:
    """Create a new DataFrame with standardized schema columns plus preserved extra columns.

    For GKG 2.1 datasets, preserves all 27 official GKG columns without inventing
    generic title or content columns. Does not modify the input DataFrame in place.
    """
    source_df = df.copy(deep=True)
    target_fields = (
        GKG_21_COLUMNS if schema_result.schema_type == "gkg_2_1" else STANDARD_SCHEMA_FIELDS
    )
    standardized_data: dict[str, pd.Series] = {}

    for target_field in target_fields:
        source_col = schema_result.reverse_mapping.get(target_field)
        if source_col is not None and source_col in source_df.columns:
            standardized_data[target_field] = source_df[source_col]
        else:
            standardized_data[target_field] = pd.Series(
                [None] * len(source_df), index=source_df.index, dtype=object
            )

    result_df = pd.DataFrame(standardized_data, index=source_df.index)

    # Preserve additional unmapped columns (including secondary ambiguous candidates)
    for col in schema_result.unmapped_columns:
        if col in source_df.columns and col not in result_df.columns:
            result_df[col] = source_df[col]

    return result_df
