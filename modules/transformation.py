"""Data transformation, standardization, deduplication, and deterministic ID generation."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd

from modules.cleaning import (
    clean_text,
    normalize_category,
    normalize_country,
    normalize_source,
    normalize_url,
    parse_date_value,
)
from modules.gkg import (
    GKG_21_COLUMNS,
    detect_gkg_outliers,
    parse_gkg_dataframe,
)
from modules.logging_config import get_logger
from modules.schema import STANDARD_SCHEMA_FIELDS, SchemaDetectionResult, apply_schema_mapping

logger = get_logger(__name__)


@dataclass
class TransformationResult:
    """Output of the transformation pipeline along with detailed change statistics."""

    df: pd.DataFrame
    duplicates_df: pd.DataFrame
    stats: dict[str, int] = field(default_factory=dict)


def generate_deterministic_article_id(
    title: Optional[str],
    content: Optional[str],
    published_at: Optional[str] = None,
    url: Optional[str] = None,
) -> str:
    """Generate a stable, deterministic article ID from normalized article attributes.

    Uses SHA-256 over canonicalized lowercase title, content, and date/url fallback so
    repeated ETL runs on the same article always yield the exact same identifier.
    """
    norm_title = (title or "").strip().lower()
    norm_content = (content or "").strip().lower()
    norm_date = (published_at or "").strip()
    norm_url = (url or "").strip().lower()

    payload = f"{norm_title}||{norm_content}||{norm_date}||{norm_url}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"art_{digest}"


def _clean_text_series(series: pd.Series) -> tuple[pd.Series, int]:
    cleaned_values: list[Optional[str]] = []
    changed_count = 0
    for val in series:
        cleaned = clean_text(val)
        if val is not None and not (isinstance(val, float) and pd.isna(val)):
            if str(val) != (cleaned or ""):
                changed_count += 1
        cleaned_values.append(cleaned)
    return pd.Series(cleaned_values, index=series.index, dtype="string"), changed_count


def _transform_gkg_21(
    df: pd.DataFrame,
    schema_result: SchemaDetectionResult,
) -> TransformationResult:
    """Transform a GDELT GKG 2.1 dataset while preserving all 27 original source fields.

    Preserves GKGRECORDID without generating SHA-256 replacement IDs, deduplicates
    strictly by GKGRECORDID, parses multi-value/date/numeric fields, and retains
    unusual values untouched.
    """
    working_df = df.copy(deep=True)
    if any(col not in working_df.columns for col in GKG_21_COLUMNS):
        working_df = apply_schema_mapping(working_df, schema_result)

    input_count = len(working_df)
    if working_df.empty:
        enriched, gkg_stats, _ = parse_gkg_dataframe(working_df)
        stats = {
            "input_records": 0,
            "duplicates_removed": 0,
            "ids_generated": 0,
            "output_records": 0,
            **gkg_stats,
        }
        return TransformationResult(
            df=enriched,
            duplicates_df=enriched.iloc[0:0].copy(),
            stats=stats,
        )

    # Normalize whitespace on GKGRECORDID only for deterministic duplicate comparison
    working_df["GKGRECORDID"] = working_df["GKGRECORDID"].apply(
        lambda v: None if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()
    )

    seen_ids: set[str] = set()
    keep_mask: list[bool] = []
    for rec_id in working_df["GKGRECORDID"]:
        if rec_id is not None and rec_id != "" and rec_id in seen_ids:
            keep_mask.append(False)
        else:
            keep_mask.append(True)
            if rec_id is not None and rec_id != "":
                seen_ids.add(rec_id)

    keep_series = pd.Series(keep_mask, index=working_df.index)
    duplicates_df = working_df.loc[~keep_series].copy()
    if not duplicates_df.empty:
        duplicates_df["rejection_reason"] = "Duplicate GKGRECORDID"

    dedup_df = working_df.loc[keep_series].copy().reset_index(drop=True)
    enriched_df, gkg_stats, _ = parse_gkg_dataframe(dedup_df)

    # Ensure outlier_flags column exists even when transform_dataset is called standalone
    if "outlier_flags" not in enriched_df.columns:
        row_outliers, _ = detect_gkg_outliers(enriched_df)
        enriched_df["outlier_flags"] = pd.Series(
            ["; ".join(row_outliers[i]) if i in row_outliers else "" for i in enriched_df.index],
            index=enriched_df.index,
            dtype="string",
        )

    # Ensure consistent string dtype for preserved raw GKG source columns
    for col in GKG_21_COLUMNS:
        if col in enriched_df.columns:
            enriched_df[col] = enriched_df[col].astype("string")

    # Canonical column order: 27 raw GKG columns first, then parsed/derived fields
    ordered_cols = [c for c in GKG_21_COLUMNS if c in enriched_df.columns] + [
        c for c in enriched_df.columns if c not in GKG_21_COLUMNS
    ]
    enriched_df = enriched_df[ordered_cols].reset_index(drop=True)

    stats = {
        "input_records": input_count,
        "duplicates_removed": int((~keep_series).sum()),
        "ids_generated": 0,
        "output_records": len(enriched_df),
        **gkg_stats,
    }

    logger.info(
        "GKG 2.1 transformation complete: input=%d, output=%d, duplicates_removed=%d",
        stats["input_records"],
        stats["output_records"],
        stats["duplicates_removed"],
    )
    return TransformationResult(
        df=enriched_df,
        duplicates_df=duplicates_df,
        stats=stats,
    )


def transform_dataset(
    df: pd.DataFrame,
    schema_result: Optional[SchemaDetectionResult] = None,
    *,
    fill_missing_category: str = "Uncategorized",
    fill_missing_source: str = "Unknown",
    fill_missing_country: str = "Unknown",
) -> TransformationResult:
    """Standardize, clean, deduplicate, and enforce consistent dtypes on a dataset.

    Dispatches to `_transform_gkg_21` when `schema_result.schema_type == 'gkg_2_1'`.
    Never modifies the input DataFrame in place.
    """
    if schema_result is not None and schema_result.schema_type == "gkg_2_1":
        return _transform_gkg_21(df, schema_result)

    working_df = df.copy(deep=True)

    if schema_result is not None and any(
        col not in working_df.columns for col in STANDARD_SCHEMA_FIELDS
    ):
        working_df = apply_schema_mapping(working_df, schema_result)
    else:
        for col in STANDARD_SCHEMA_FIELDS:
            if col not in working_df.columns:
                working_df[col] = pd.Series(
                    [None] * len(working_df), index=working_df.index, dtype=object
                )

    stats: dict[str, int] = {
        "input_records": len(working_df),
        "titles_cleaned": 0,
        "contents_cleaned": 0,
        "dates_standardized": 0,
        "dates_invalid_nullified": 0,
        "categories_normalized": 0,
        "categories_filled": 0,
        "sources_normalized": 0,
        "sources_filled": 0,
        "urls_invalid_nullified": 0,
        "countries_normalized": 0,
        "countries_filled": 0,
        "ids_generated": 0,
        "duplicates_removed": 0,
        "output_records": 0,
    }

    if working_df.empty:
        working_df["published_at"] = pd.Series(dtype="datetime64[ns, UTC]")
        for str_col in ("article_id", "title", "content", "category", "source", "url", "country"):
            working_df[str_col] = working_df[str_col].astype("string")
        return TransformationResult(
            df=working_df,
            duplicates_df=working_df.iloc[0:0].copy(),
            stats=stats,
        )

    # 1. Text normalization & whitespace cleanup
    working_df["title"], stats["titles_cleaned"] = _clean_text_series(working_df["title"])
    working_df["content"], stats["contents_cleaned"] = _clean_text_series(working_df["content"])

    # 2. Date standardization to datetime64[ns, UTC]
    parsed_dates: list[Any] = []
    for val in working_df["published_at"]:
        ts = parse_date_value(val)
        if ts is not None:
            stats["dates_standardized"] += 1
            parsed_dates.append(ts)
        else:
            if val is not None and not (isinstance(val, float) and pd.isna(val)) and str(val).strip():
                stats["dates_invalid_nullified"] += 1
            parsed_dates.append(pd.NaT)
    working_df["published_at"] = pd.to_datetime(parsed_dates, utc=True)

    # 3. Category normalization & missing-value handling
    norm_categories: list[str] = []
    for val in working_df["category"]:
        norm = normalize_category(val)
        if norm is None:
            stats["categories_filled"] += 1
            norm_categories.append(fill_missing_category)
        else:
            if str(val).strip() != norm:
                stats["categories_normalized"] += 1
            norm_categories.append(norm)
    working_df["category"] = pd.Series(norm_categories, index=working_df.index, dtype="string")

    # 4. Source normalization & missing-value handling
    norm_sources: list[str] = []
    for val in working_df["source"]:
        norm = normalize_source(val)
        if norm is None:
            stats["sources_filled"] += 1
            norm_sources.append(fill_missing_source)
        else:
            if str(val).strip() != norm:
                stats["sources_normalized"] += 1
            norm_sources.append(norm)
    working_df["source"] = pd.Series(norm_sources, index=working_df.index, dtype="string")

    # 5. URL cleanup
    norm_urls: list[Optional[str]] = []
    for val in working_df["url"]:
        norm = normalize_url(val)
        if norm is None and val is not None and not (isinstance(val, float) and pd.isna(val)) and str(val).strip():
            stats["urls_invalid_nullified"] += 1
        norm_urls.append(norm)
    working_df["url"] = pd.Series(norm_urls, index=working_df.index, dtype="string")

    # 6. Country normalization & missing-value handling
    norm_countries: list[str] = []
    for val in working_df["country"]:
        norm = normalize_country(val)
        if norm is None:
            stats["countries_filled"] += 1
            norm_countries.append(fill_missing_country)
        else:
            if str(val).strip() != norm:
                stats["countries_normalized"] += 1
            norm_countries.append(norm)
    working_df["country"] = pd.Series(norm_countries, index=working_df.index, dtype="string")

    # 7. Duplicate detection & removal (on cleaned title + content)
    dedup_keys: list[tuple[str, str]] = []
    for _, row in working_df.iterrows():
        t_val = "" if pd.isna(row["title"]) else str(row["title"]).lower()
        c_val = "" if pd.isna(row["content"]) else str(row["content"]).lower()
        dedup_keys.append((t_val, c_val))

    seen: set[tuple[str, str]] = set()
    keep_mask: list[bool] = []
    for key in dedup_keys:
        if key != ("", "") and key in seen:
            keep_mask.append(False)
        else:
            keep_mask.append(True)
            if key != ("", ""):
                seen.add(key)

    keep_series = pd.Series(keep_mask, index=working_df.index)
    duplicates_df = working_df.loc[~keep_series].copy()
    if not duplicates_df.empty:
        duplicates_df["rejection_reason"] = "Duplicate record"
    stats["duplicates_removed"] = int((~keep_series).sum())

    cleaned_df = working_df.loc[keep_series].copy()

    # 8. Deterministic article_id generation / normalization
    final_ids: list[str] = []
    used_ids: set[str] = set()
    for _, row in cleaned_df.iterrows():
        existing_id = clean_text(row["article_id"], strip_html=False)
        if existing_id is not None and existing_id not in used_ids:
            final_id = existing_id
        else:
            pub_iso = (
                row["published_at"].strftime("%Y-%m-%dT%H:%M:%SZ")
                if pd.notna(row["published_at"])
                else None
            )
            title_arg = None if pd.isna(row["title"]) else str(row["title"])
            content_arg = None if pd.isna(row["content"]) else str(row["content"])
            url_arg = None if pd.isna(row["url"]) else str(row["url"])
            final_id = generate_deterministic_article_id(
                title=title_arg,
                content=content_arg,
                published_at=pub_iso,
                url=url_arg,
            )
            stats["ids_generated"] += 1
        used_ids.add(final_id)
        final_ids.append(final_id)

    cleaned_df["article_id"] = pd.Series(final_ids, index=cleaned_df.index, dtype="string")

    # Enforce consistent column order: standard schema columns first, extra metadata preserved after
    ordered_cols = list(STANDARD_SCHEMA_FIELDS) + [
        col for col in cleaned_df.columns if col not in STANDARD_SCHEMA_FIELDS
    ]
    cleaned_df = cleaned_df[ordered_cols].reset_index(drop=True)
    stats["output_records"] = len(cleaned_df)

    logger.info(
        "Transformation complete: input=%d, output=%d, duplicates_removed=%d, ids_generated=%d",
        stats["input_records"],
        stats["output_records"],
        stats["duplicates_removed"],
        stats["ids_generated"],
    )

    return TransformationResult(
        df=cleaned_df,
        duplicates_df=duplicates_df,
        stats=stats,
    )
