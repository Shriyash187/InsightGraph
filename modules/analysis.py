"""Phase 2 Exploratory Data Analytics module for InsightGraph.

Operates directly on processed Parquet datasets (GDELT GKG 2.1 and generic
standardized news DataFrames) independently of Streamlit.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Union

import pandas as pd

from modules.cleaning import clean_whitespace, is_missing_value
from modules.gkg import (
    extract_gkg_batch_timestamp,
    parse_gkg_date,
    parse_gkg_name_offset_list,
    parse_gkg_v1_list,
)
from modules.logging_config import get_logger

logger = get_logger(__name__)

NON_MUTUALLY_EXCLUSIVE_THEME_NOTE = (
    "One record can contain multiple themes; theme counts are deduplicated per record "
    "and are not mutually exclusive."
)

PUBLISHER_VOLUME_DISCLAIMER = (
    "Publisher record counts reflect coverage volume in this dataset only, "
    "not publisher quality or credibility."
)

ENTITY_EXTRACTION_NOTE = (
    "GDELT's automated extraction can occasionally misclassify entities (for example, "
    "places appearing in person/organization lists). These are extracted mentions, not "
    "independently verified classifications."
)


# ---------------------------------------------------------------------------
# Dataset loading, schema detection, and shared parsing helpers
# ---------------------------------------------------------------------------


def list_processed_datasets(processed_dir: Union[str, Path] = "data/processed") -> list[Path]:
    """Return available processed Parquet files sorted newest-modified first."""
    base = Path(processed_dir)
    if not base.exists() or not base.is_dir():
        return []
    files = [p for p in base.glob("*.parquet") if p.is_file()]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def load_processed_parquet(path: Union[str, Path]) -> pd.DataFrame:
    """Read a processed Parquet file directly using PyArrow without re-running ETL."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"Processed Parquet file not found: {target}")
    return pd.read_parquet(target, engine="pyarrow")


def _compute_v21date_batch_equality_stats(
    dt_series: pd.Series,
    batch_ts_series: pd.Series,
) -> dict[str, Any]:
    """Compare valid V2.1DATE values dynamically against GKGRECORDID batch timestamps (UTC).

    Safely handles missing/invalid values and never assumes equality across collections.
    """
    if len(dt_series) == 0 or len(batch_ts_series) == 0:
        return {
            "v21date_batch_comparable_records": 0,
            "v21date_equals_batch_records": 0,
            "v21date_equals_batch_pct": None,
            "v21date_matches_batch_all": False,
        }

    pub_dt = pd.to_datetime(dt_series, errors="coerce")
    if getattr(pub_dt.dt, "tz", None) is not None:
        pub_dt = pub_dt.dt.tz_convert("UTC").dt.tz_localize(None)

    batch_utc = pd.to_datetime(batch_ts_series, utc=True, errors="coerce")
    batch_naive = batch_utc.dt.tz_convert("UTC").dt.tz_localize(None)

    comparable_mask = pub_dt.notna() & batch_naive.notna()
    comparable_count = int(comparable_mask.sum())
    if comparable_count == 0:
        return {
            "v21date_batch_comparable_records": 0,
            "v21date_equals_batch_records": 0,
            "v21date_equals_batch_pct": None,
            "v21date_matches_batch_all": False,
        }

    matched_count = int((pub_dt.loc[comparable_mask] == batch_naive.loc[comparable_mask]).sum())
    return {
        "v21date_batch_comparable_records": comparable_count,
        "v21date_equals_batch_records": matched_count,
        "v21date_equals_batch_pct": round((matched_count / comparable_count) * 100.0, 2),
        "v21date_matches_batch_all": matched_count == comparable_count,
    }


def detect_analysis_schema(df: pd.DataFrame) -> str:
    """Detect whether a DataFrame follows GKG 2.1 or generic InsightGraph schema."""
    if df is None or len(df.columns) == 0:
        return "empty"
    cols = set(df.columns)
    gkg_markers = {
        "GKGRECORDID",
        "V2.1DATE",
        "V2Themes",
        "parsed_V2Themes",
        "parsed_Themes",
        "V2Tone",
        "v2tone_tone",
    }
    if cols & gkg_markers:
        return "gkg_2_1"
    return "generic"


def _resolve_date_series(df: pd.DataFrame) -> tuple[pd.Series, Optional[str]]:
    """Return a clean timezone-naive GKG document/update datetime64[ns] Series and column name.

    For GKG 2.1 datasets this resolves `gkg_publication_date` / `gkg_date` / `V2.1DATE`
    (keeping the stored column names intact for compatibility).
    """
    if df.empty:
        return pd.Series(dtype="datetime64[ns]", index=df.index), None

    for candidate in ("gkg_publication_date", "gkg_date", "gkg_date_utc", "published_at"):
        if candidate in df.columns:
            dt = pd.to_datetime(df[candidate], errors="coerce")
            if getattr(dt.dt, "tz", None) is not None:
                dt = dt.dt.tz_convert("UTC").dt.tz_localize(None)
            return dt, candidate

    if "V2.1DATE" in df.columns:
        parsed = [parse_gkg_date(v)[0] for v in df["V2.1DATE"]]
        dt = pd.to_datetime(parsed, errors="coerce")
        return pd.Series(dt, index=df.index), "V2.1DATE"

    return pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns]"), None


def _resolve_batch_series(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Return (batch_id_series, batch_timestamp_utc_series) from GKG columns or GKGRECORDID."""
    if df.empty:
        return (
            pd.Series(dtype="string", index=df.index),
            pd.Series(dtype="datetime64[ns, UTC]", index=df.index),
        )

    if "gkg_batch_timestamp_utc" in df.columns and "gkg_batch_id" in df.columns:
        b_id = df["gkg_batch_id"].astype("string")
        b_ts = pd.to_datetime(df["gkg_batch_timestamp_utc"], utc=True, errors="coerce")
        return b_id, b_ts

    if "GKGRECORDID" in df.columns:
        extracted = [extract_gkg_batch_timestamp(v) for v in df["GKGRECORDID"]]
        b_ids = [pair[0] for pair in extracted]
        b_tss = [pair[1] if pair[1] is not None else pd.NaT for pair in extracted]
        return (
            pd.Series(b_ids, index=df.index, dtype="string"),
            pd.Series(pd.to_datetime(b_tss, utc=True), index=df.index),
        )

    if "source_batch_id" in df.columns:
        b_id = df["source_batch_id"].astype("string")
        return b_id, pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns, UTC]")

    return (
        pd.Series([None] * len(df), index=df.index, dtype="string"),
        pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns, UTC]"),
    )


def _coerce_naive_timestamp(val: Any) -> Optional[pd.Timestamp]:
    if val is None or (isinstance(val, str) and not val.strip()):
        return None
    ts = pd.to_datetime(val, errors="coerce")
    if pd.isna(ts):
        return None
    if getattr(ts, "tzinfo", None) is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts


def _filter_by_date_range(
    df: pd.DataFrame,
    start_date: Optional[Any] = None,
    end_date: Optional[Any] = None,
) -> pd.DataFrame:
    """Filter DataFrame rows to [start_date, end_date] inclusive when bounds are supplied."""
    if df.empty or (start_date is None and end_date is None):
        return df

    start_ts = _coerce_naive_timestamp(start_date)
    end_ts = _coerce_naive_timestamp(end_date)
    if start_ts is None and end_ts is None:
        return df

    if end_ts is not None and isinstance(end_date, str) and len(end_date.strip()) <= 10:
        end_ts = end_ts + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)

    dt_series, _ = _resolve_date_series(df)
    mask = dt_series.notna()
    if start_ts is not None:
        mask &= dt_series >= start_ts
    if end_ts is not None:
        mask &= dt_series <= end_ts
    return df.loc[mask]


def _resolve_source_series(df: pd.DataFrame) -> tuple[pd.Series, int]:
    """Return normalized source series (missing labeled 'Unknown') and missing count."""
    if df.empty:
        return pd.Series(dtype="string", index=df.index), 0

    col = (
        "SourceCommonName"
        if "SourceCommonName" in df.columns
        else ("source" if "source" in df.columns else None)
    )
    if col is None:
        return pd.Series(["Unknown"] * len(df), index=df.index, dtype="string"), len(df)

    raw = df[col].astype("string").str.strip()
    missing_mask = raw.isna() | (raw == "") | (raw.str.lower().isin(["none", "nan", "null"]))
    missing_count = int(missing_mask.sum())
    cleaned = raw.mask(missing_mask, "Unknown")
    return cleaned, missing_count


def _parse_json_cell(val: Any) -> list[Any]:
    """Safely decode a JSON-serialized list cell into a Python list."""
    if isinstance(val, list):
        return val
    if is_missing_value(val):
        return []
    if isinstance(val, str):
        text = val.strip()
        if not text or text == "[]":
            return []
        try:
            decoded = json.loads(text)
            return decoded if isinstance(decoded, list) else []
        except (json.JSONDecodeError, TypeError, ValueError):
            return []
    return []


def _parse_list_column(
    df: pd.DataFrame,
    parsed_col: str,
    raw_col: Optional[str] = None,
    raw_parser: Optional[Callable[[Any], list[Any]]] = None,
) -> list[list[Any]]:
    """Load a list-valued column from pre-parsed JSON or fall back to raw parsing."""
    n = len(df)
    if n == 0:
        return []
    if parsed_col in df.columns:
        return [_parse_json_cell(v) for v in df[parsed_col].tolist()]
    if raw_col and raw_col in df.columns and raw_parser is not None:
        return [raw_parser(v) for v in df[raw_col].tolist()]
    return [[] for _ in range(n)]


def _extract_record_themes(df: pd.DataFrame) -> list[list[str]]:
    """Extract unique theme identifiers per record without double-counting multi-offset hits."""
    n = len(df)
    if n == 0:
        return []

    v1_lists = _parse_list_column(df, "parsed_Themes", "Themes", parse_gkg_v1_list)
    v2_lists = _parse_list_column(
        df,
        "parsed_V2Themes",
        "V2Themes",
        lambda raw: parse_gkg_name_offset_list(raw, key_name="theme")[0],
    )

    has_v1 = "parsed_Themes" in df.columns or "Themes" in df.columns
    has_v2 = "parsed_V2Themes" in df.columns or "V2Themes" in df.columns

    if not has_v1 and not has_v2:
        if "category" in df.columns:
            out: list[list[str]] = []
            for val in df["category"].tolist():
                if is_missing_value(val):
                    out.append([])
                else:
                    out.append([clean_whitespace(str(val))])
            return out
        return [[] for _ in range(n)]

    result: list[list[str]] = []
    for i in range(n):
        seen: set[str] = set()
        themes: list[str] = []
        for item in v1_lists[i]:
            name = clean_whitespace(str(item)) if item is not None else ""
            if name and name not in seen:
                seen.add(name)
                themes.append(name)
        for item in v2_lists[i]:
            raw_name = item.get("theme") if isinstance(item, dict) else item
            name = clean_whitespace(str(raw_name)) if raw_name is not None else ""
            if name and name not in seen:
                seen.add(name)
                themes.append(name)
        result.append(themes)
    return result


def _extract_record_entities(
    df: pd.DataFrame,
    kind: str,
) -> tuple[list[list[tuple[str, str]]], dict[str, str]]:
    """Extract deduplicated (normalized_key, display_name) pairs per record for persons/orgs.

    Preserves V2 casing when available and merges any V1-only names without merging
    distinct entities. Returns (per_record_entities, canonical_display_map).
    """
    n = len(df)
    if n == 0:
        return [], {}

    if kind == "persons":
        v2_parsed, v2_raw, item_key = "parsed_V2Persons", "V2Persons", "person"
        v1_parsed, v1_raw = "parsed_Persons", "Persons"
    elif kind == "organizations":
        v2_parsed, v2_raw, item_key = "parsed_V2Organizations", "V2Organizations", "organization"
        v1_parsed, v1_raw = "parsed_Organizations", "Organizations"
    else:
        raise ValueError(f"Unsupported entity kind: {kind}")

    v2_lists = _parse_list_column(
        df, v2_parsed, v2_raw, lambda raw: parse_gkg_name_offset_list(raw, key_name=item_key)[0]
    )
    v1_lists = _parse_list_column(df, v1_parsed, v1_raw, parse_gkg_v1_list)

    display_candidates: dict[str, Counter[str]] = {}
    per_record_keys: list[list[str]] = []

    for i in range(n):
        seen_keys: set[str] = set()
        record_keys: list[str] = []

        for item in v2_lists[i]:
            raw_name = item.get(item_key) if isinstance(item, dict) else item
            cleaned = clean_whitespace(str(raw_name)) if raw_name is not None else ""
            if not cleaned:
                continue
            norm_key = cleaned.lower()
            display_candidates.setdefault(norm_key, Counter())[cleaned] += 1
            if norm_key not in seen_keys:
                seen_keys.add(norm_key)
                record_keys.append(norm_key)

        for item in v1_lists[i]:
            cleaned = clean_whitespace(str(item)) if item is not None else ""
            if not cleaned:
                continue
            norm_key = cleaned.lower()
            display_candidates.setdefault(norm_key, Counter())[cleaned] += 1
            if norm_key not in seen_keys:
                seen_keys.add(norm_key)
                record_keys.append(norm_key)

        per_record_keys.append(record_keys)

    canonical_display: dict[str, str] = {}
    for norm_key, counts in display_candidates.items():
        non_lower = [(c, cnt) for c, cnt in counts.items() if not c.islower()]
        if non_lower:
            canonical_display[norm_key] = max(non_lower, key=lambda x: x[1])[0]
        else:
            canonical_display[norm_key] = norm_key.title()

    per_record_entities = [
        [(k, canonical_display[k]) for k in keys] for keys in per_record_keys
    ]
    return per_record_entities, canonical_display


# ---------------------------------------------------------------------------
# A. Dataset Overview (no tone or geographic statistics)
# ---------------------------------------------------------------------------


def compute_dataset_overview(
    df: pd.DataFrame,
    *,
    start_date: Optional[Any] = None,
    end_date: Optional[Any] = None,
) -> dict[str, Any]:
    """Compute high-level dataset statistics across records, sources, themes, entities, and dates."""
    scoped = _filter_by_date_range(df, start_date=start_date, end_date=end_date)
    total_records = len(scoped)
    schema_type = detect_analysis_schema(scoped)

    if total_records == 0:
        return {
            "schema_type": schema_type,
            "total_records": 0,
            "total_batches": 0,
            "total_unique_sources": 0,
            "missing_source_records": 0,
            "total_unique_themes": 0,
            "records_with_themes": 0,
            "total_unique_people": 0,
            "records_with_persons": 0,
            "total_unique_organizations": 0,
            "records_with_organizations": 0,
            "total_unique_entities": 0,
            "earliest_date": None,
            "latest_date": None,
            "earliest_publication_date": None,
            "latest_publication_date": None,
            "earliest_batch_date": None,
            "latest_batch_date": None,
            "date_column_used": None,
            "unique_timestamps_count": 0,
            "unique_batch_timestamps_count": 0,
            "valid_date_records": 0,
            "missing_date_records": 0,
            "v21date_batch_comparable_records": 0,
            "v21date_equals_batch_records": 0,
            "v21date_equals_batch_pct": None,
            "v21date_matches_batch_all": False,
        }

    sources, missing_sources = _resolve_source_series(scoped)
    named_sources = sources[sources != "Unknown"]
    unique_sources = int(named_sources.nunique())

    themes_per_rec = _extract_record_themes(scoped)
    records_with_themes = int(sum(1 for tlist in themes_per_rec if tlist))
    unique_themes = len({t for tlist in themes_per_rec for t in tlist})

    persons_per_rec, _ = _extract_record_entities(scoped, "persons")
    records_with_persons = int(sum(1 for plist in persons_per_rec if plist))
    unique_people = len({k for plist in persons_per_rec for k, _ in plist})

    orgs_per_rec, _ = _extract_record_entities(scoped, "organizations")
    records_with_organizations = int(sum(1 for olist in orgs_per_rec if olist))
    unique_orgs = len({k for olist in orgs_per_rec for k, _ in olist})

    dt_series, date_col = _resolve_date_series(scoped)
    valid_dt = dt_series.dropna()
    earliest_pub = valid_dt.min() if not valid_dt.empty else None
    latest_pub = valid_dt.max() if not valid_dt.empty else None

    batch_ids, batch_ts = _resolve_batch_series(scoped)
    valid_batch_ids = batch_ids.dropna()
    valid_batch_ts = batch_ts.dropna()
    if "source_batch_id" in scoped.columns and scoped["source_batch_id"].notna().any():
        total_batches = int(scoped["source_batch_id"].dropna().nunique())
    elif not valid_batch_ids.empty:
        total_batches = int(valid_batch_ids.nunique())
    else:
        total_batches = 1

    equality_stats = _compute_v21date_batch_equality_stats(dt_series, batch_ts)

    return {
        "schema_type": schema_type,
        "total_records": int(total_records),
        "total_batches": total_batches,
        "total_unique_sources": unique_sources,
        "missing_source_records": missing_sources,
        "total_unique_themes": int(unique_themes),
        "records_with_themes": records_with_themes,
        "total_unique_people": int(unique_people),
        "records_with_persons": records_with_persons,
        "total_unique_organizations": int(unique_orgs),
        "records_with_organizations": records_with_organizations,
        "total_unique_entities": int(unique_people + unique_orgs),
        "earliest_date": earliest_pub,
        "latest_date": latest_pub,
        "earliest_publication_date": earliest_pub,
        "latest_publication_date": latest_pub,
        "earliest_batch_date": valid_batch_ts.min() if not valid_batch_ts.empty else None,
        "latest_batch_date": valid_batch_ts.max() if not valid_batch_ts.empty else None,
        "date_column_used": date_col,
        "unique_timestamps_count": int(valid_dt.nunique()),
        "unique_batch_timestamps_count": int(valid_batch_ts.nunique()),
        "valid_date_records": int(len(valid_dt)),
        "missing_date_records": int(dt_series.isna().sum()),
        **equality_stats,
    }


# ---------------------------------------------------------------------------
# B. Temporal Analysis
# ---------------------------------------------------------------------------


def _format_period_series(dt_series: pd.Series, freq: str) -> tuple[pd.Series, pd.Series]:
    """Convert valid datetime series into human-readable period labels and sortable timestamps."""
    norm_freq = freq.upper()
    if norm_freq == "D":
        period_start = dt_series.dt.floor("D")
        labels = period_start.dt.strftime("%Y-%m-%d")
    elif norm_freq == "W":
        period_start = dt_series.dt.to_period("W-MON").dt.start_time
        labels = period_start.dt.strftime("%Y-%m-%d (Week)")
    elif norm_freq in ("M", "ME"):
        period_start = dt_series.dt.to_period("M").dt.start_time
        labels = period_start.dt.strftime("%Y-%m")
    elif norm_freq in ("H", "15MIN", "T"):
        floor_unit = "h" if norm_freq == "H" else "15min"
        period_start = dt_series.dt.floor(floor_unit)
        labels = period_start.dt.strftime("%Y-%m-%d %H:%M")
    else:
        raise ValueError(f"Unsupported aggregation frequency '{freq}'. Use 'D', 'W', 'M', or 'H'.")
    return labels, period_start


def analyze_time_trends(
    df: pd.DataFrame,
    *,
    freq: str = "D",
    start_date: Optional[Any] = None,
    end_date: Optional[Any] = None,
) -> pd.DataFrame:
    """Aggregate article counts, unique sources, and period-over-period change."""
    cols = ["period", "period_start", "article_count", "unique_sources", "pct_change"]
    scoped = _filter_by_date_range(df, start_date=start_date, end_date=end_date)
    if scoped.empty:
        return pd.DataFrame(columns=cols)

    dt_series, _ = _resolve_date_series(scoped)
    valid_mask = dt_series.notna()
    if not valid_mask.any():
        return pd.DataFrame(columns=cols)

    valid_df = scoped.loc[valid_mask]
    valid_dt = dt_series.loc[valid_mask]
    labels, period_start = _format_period_series(valid_dt, freq)
    sources, _ = _resolve_source_series(valid_df)

    agg_frame = pd.DataFrame(
        {
            "period": labels,
            "period_start": period_start,
            "source": sources,
        },
        index=valid_df.index,
    )

    grouped = (
        agg_frame.groupby(["period", "period_start"], as_index=False)
        .agg(
            article_count=("source", "size"),
            unique_sources=("source", lambda s: int(s[s != "Unknown"].nunique())),
        )
        .sort_values("period_start")
        .reset_index(drop=True)
    )
    grouped["pct_change"] = grouped["article_count"].pct_change() * 100.0
    return grouped


def analyze_coverage_over_time(
    df: pd.DataFrame,
    *,
    start_date: Optional[Any] = None,
    end_date: Optional[Any] = None,
) -> dict[str, Any]:
    """Compute V2.1DATE temporal aggregation and GDELT batch-time ingestion coverage."""
    scoped = _filter_by_date_range(df, start_date=start_date, end_date=end_date)
    dt_series, date_col = _resolve_date_series(scoped)
    valid_mask = dt_series.notna()
    valid_dt = dt_series.loc[valid_mask]
    missing_dates = int(dt_series.isna().sum())
    unique_ts = int(valid_dt.nunique())
    is_single_pub = len(valid_dt) > 0 and unique_ts == 1

    if not valid_dt.empty:
        sources, _ = _resolve_source_series(scoped.loc[valid_mask])
        pub_frame = pd.DataFrame({"timestamp": valid_dt, "source": sources})
        batches = (
            pub_frame.groupby("timestamp", as_index=False)
            .agg(
                record_count=("source", "size"),
                unique_sources=("source", lambda s: int(s[s != "Unknown"].nunique())),
            )
            .sort_values("timestamp")
            .reset_index(drop=True)
        )
    else:
        batches = pd.DataFrame(columns=["timestamp", "record_count", "unique_sources"])

    # Batch-time analysis (from GKGRECORDID batch timestamp, UTC)
    batch_ids, batch_ts_series = _resolve_batch_series(scoped)
    equality_stats = _compute_v21date_batch_equality_stats(dt_series, batch_ts_series)

    note = ""
    if len(valid_dt) == 0:
        note = "No valid V2.1DATE timestamps are available for document/update temporal analysis."
    elif is_single_pub:
        note = (
            f"All {len(valid_dt):,} dated records share a single GDELT document/update timestamp "
            f"(V2.1DATE: {valid_dt.iloc[0]}), which does not establish individual newsroom publish times. "
            "Period trend charts are withheld until multiple distinct timestamps are available."
        )
    elif equality_stats["v21date_matches_batch_all"]:
        note = (
            f"In 100.0% ({equality_stats['v21date_equals_batch_records']:,}/"
            f"{equality_stats['v21date_batch_comparable_records']:,}) of comparable records, "
            "V2.1DATE equals the GKG batch timestamp (GKGRECORDID prefix) rather than independent "
            "article-level publish time."
        )
    valid_b_mask = batch_ts_series.notna()
    valid_b_ts = batch_ts_series.loc[valid_b_mask]
    unique_batch_ts = int(valid_b_ts.nunique())
    is_single_batch_ts = len(valid_b_ts) > 0 and unique_batch_ts == 1

    if not valid_b_ts.empty:
        b_sources, _ = _resolve_source_series(scoped.loc[valid_b_mask])
        b_frame = pd.DataFrame(
            {
                "batch_id": batch_ids.loc[valid_b_mask].fillna(""),
                "batch_timestamp_utc": valid_b_ts,
                "source": b_sources,
            }
        )
        batch_timeline = (
            b_frame.groupby(["batch_id", "batch_timestamp_utc"], as_index=False)
            .agg(
                record_count=("source", "size"),
                unique_sources=("source", lambda s: int(s[s != "Unknown"].nunique())),
            )
            .sort_values("batch_timestamp_utc")
            .reset_index(drop=True)
        )
        diffs = batch_timeline["batch_timestamp_utc"].diff().dt.total_seconds() / 60.0
        batch_timeline["gap_minutes_from_prev"] = diffs
        batch_timeline["missing_15min_slots"] = (
            ((diffs / 15.0) - 1.0).clip(lower=0).fillna(0).round().astype(int)
        )
        batch_timeline["is_gap_detected"] = batch_timeline["missing_15min_slots"] > 0
        missing_gaps_count = int(batch_timeline["is_gap_detected"].sum())

        b_naive = valid_b_ts.dt.tz_convert("UTC").dt.tz_localize(None)
        b_labels, b_pstart = _format_period_series(b_naive, "D")
        b_daily_frame = pd.DataFrame(
            {
                "period": b_labels,
                "period_start": b_pstart,
                "batch_id": batch_ids.loc[valid_b_mask],
                "source": b_sources,
            }
        )
        batch_daily = (
            b_daily_frame.groupby(["period", "period_start"], as_index=False)
            .agg(
                batch_count=("batch_id", "nunique"),
                article_count=("source", "size"),
                unique_sources=("source", lambda s: int(s[s != "Unknown"].nunique())),
            )
            .sort_values("period_start")
            .reset_index(drop=True)
        )
    else:
        batch_timeline = pd.DataFrame(
            columns=[
                "batch_id",
                "batch_timestamp_utc",
                "record_count",
                "unique_sources",
                "gap_minutes_from_prev",
                "missing_15min_slots",
                "is_gap_detected",
            ]
        )
        batch_daily = pd.DataFrame(
            columns=["period", "period_start", "batch_count", "article_count", "unique_sources"]
        )
        missing_gaps_count = 0

    batch_note = ""
    if len(valid_b_ts) == 0:
        batch_note = "No GKG batch timestamps (GKGRECORDID prefixes) are available in this dataset."
    elif is_single_batch_ts:
        batch_note = (
            f"This dataset contains a single 15-minute GDELT batch ({valid_b_ts.iloc[0]}) "
            f"with {len(valid_b_ts):,} records. Batch-time trend charts are withheld until "
            "multiple GDELT batches are combined."
        )

    return {
        "daily": analyze_time_trends(scoped, freq="D"),
        "weekly": analyze_time_trends(scoped, freq="W"),
        "monthly": analyze_time_trends(scoped, freq="M"),
        "batches": batches,
        "date_column_used": date_col,
        "unique_timestamps_count": unique_ts,
        "valid_date_records": int(len(valid_dt)),
        "missing_date_records": missing_dates,
        "earliest_date": valid_dt.min() if not valid_dt.empty else None,
        "latest_date": valid_dt.max() if not valid_dt.empty else None,
        "is_single_timestamp_batch": is_single_pub,
        "note": note,
        **equality_stats,
        # Batch-time perspective
        "batch_timeline": batch_timeline,
        "batch_daily": batch_daily,
        "unique_batch_timestamps_count": unique_batch_ts,
        "is_single_batch_timestamp": is_single_batch_ts,
        "missing_batch_gaps_count": missing_gaps_count,
        "earliest_batch_date": valid_b_ts.min() if not valid_b_ts.empty else None,
        "latest_batch_date": valid_b_ts.max() if not valid_b_ts.empty else None,
        "batch_note": batch_note,
    }


# ---------------------------------------------------------------------------
# C. Theme Exploration
# ---------------------------------------------------------------------------


def analyze_themes(
    df: pd.DataFrame,
    *,
    top_n: int = 20,
    selected_themes: Optional[Iterable[str]] = None,
    freq: str = "D",
    start_date: Optional[Any] = None,
    end_date: Optional[Any] = None,
) -> dict[str, Any]:
    """Analyze deduplicated per-record theme frequencies, distributions, and source coverage."""
    scoped = _filter_by_date_range(df, start_date=start_date, end_date=end_date)
    total_records = len(scoped)

    empty_result = {
        "total_records": total_records,
        "total_themed_records": 0,
        "total_unique_themes": 0,
        "all_themes": [],
        "top_themes": pd.DataFrame(
            columns=["theme", "record_count", "pct_of_records", "pct_of_themed_records"]
        ),
        "theme_distribution": pd.DataFrame(
            columns=["theme", "record_count", "pct_of_records", "pct_of_themed_records"]
        ),
        "themes_over_time": pd.DataFrame(columns=["period", "period_start", "theme", "record_count"]),
        "selected_theme_comparison": pd.DataFrame(
            columns=["theme", "record_count", "pct_of_records", "unique_sources"]
        ),
        "theme_by_source": pd.DataFrame(columns=["source", "theme", "record_count"]),
        "non_mutually_exclusive_note": NON_MUTUALLY_EXCLUSIVE_THEME_NOTE,
    }
    if scoped.empty:
        return empty_result

    themes_per_rec = _extract_record_themes(scoped)
    total_themed_records = int(sum(1 for tlist in themes_per_rec if tlist))
    if total_themed_records == 0:
        return empty_result

    sources, _ = _resolve_source_series(scoped)
    dt_series, _ = _resolve_date_series(scoped)

    base_df = pd.DataFrame(
        {"theme": themes_per_rec, "source": sources, "dt": dt_series},
        index=scoped.index,
    )
    exploded = base_df.explode("theme").dropna(subset=["theme"])
    exploded = exploded[exploded["theme"].astype(str) != ""]

    if exploded.empty:
        return empty_result

    dist = (
        exploded.groupby("theme", as_index=False)
        .agg(record_count=("theme", "size"))
        .sort_values(["record_count", "theme"], ascending=[False, True])
        .reset_index(drop=True)
    )
    dist["pct_of_records"] = (dist["record_count"] / total_records) * 100.0
    dist["pct_of_themed_records"] = (dist["record_count"] / total_themed_records) * 100.0
    top_themes_df = dist.head(top_n).copy()

    focus_themes = (
        [t for t in selected_themes if t]
        if selected_themes is not None
        else top_themes_df["theme"].head(5).tolist()
    )
    focus_df = exploded[exploded["theme"].isin(focus_themes)]

    if not focus_df.empty:
        comparison = (
            focus_df.groupby("theme", as_index=False)
            .agg(
                record_count=("theme", "size"),
                unique_sources=("source", lambda s: int(s[s != "Unknown"].nunique())),
            )
            .sort_values(["record_count", "theme"], ascending=[False, True])
            .reset_index(drop=True)
        )
        comparison["pct_of_records"] = (comparison["record_count"] / total_records) * 100.0
        comparison = comparison[["theme", "record_count", "pct_of_records", "unique_sources"]]
    else:
        comparison = empty_result["selected_theme_comparison"]

    dated_focus = focus_df[focus_df["dt"].notna()].copy()
    if not dated_focus.empty:
        labels, p_start = _format_period_series(dated_focus["dt"], freq)
        dated_focus["period"] = labels
        dated_focus["period_start"] = p_start
        themes_over_time = (
            dated_focus.groupby(["period", "period_start", "theme"], as_index=False)
            .agg(record_count=("theme", "size"))
            .sort_values(["period_start", "record_count"], ascending=[True, False])
            .reset_index(drop=True)
        )
    else:
        themes_over_time = empty_result["themes_over_time"]

    top_sources_list = sources[sources != "Unknown"].value_counts().head(10).index.tolist()
    src_theme_df = exploded[
        exploded["source"].isin(top_sources_list) & exploded["theme"].isin(focus_themes)
    ]
    if not src_theme_df.empty:
        theme_by_source = (
            src_theme_df.groupby(["source", "theme"], as_index=False)
            .agg(record_count=("theme", "size"))
            .sort_values(["record_count", "source", "theme"], ascending=[False, True, True])
            .reset_index(drop=True)
        )
    else:
        theme_by_source = empty_result["theme_by_source"]

    return {
        "total_records": total_records,
        "total_themed_records": total_themed_records,
        "total_unique_themes": int(len(dist)),
        "all_themes": dist["theme"].tolist(),
        "top_themes": top_themes_df,
        "theme_distribution": dist,
        "themes_over_time": themes_over_time,
        "selected_theme_comparison": comparison,
        "theme_by_source": theme_by_source,
        "non_mutually_exclusive_note": NON_MUTUALLY_EXCLUSIVE_THEME_NOTE,
    }


# ---------------------------------------------------------------------------
# D. Publisher Analysis
# ---------------------------------------------------------------------------


def analyze_sources(
    df: pd.DataFrame,
    *,
    top_n: int = 20,
    freq: str = "D",
    start_date: Optional[Any] = None,
    end_date: Optional[Any] = None,
) -> dict[str, Any]:
    """Analyze publisher activity, contribution percentage, and unique theme breadth."""
    scoped = _filter_by_date_range(df, start_date=start_date, end_date=end_date)
    total_records = len(scoped)

    empty_summary = pd.DataFrame(
        columns=["source", "article_count", "contribution_pct", "unique_themes_count"]
    )
    if scoped.empty:
        return {
            "total_records": 0,
            "total_unique_sources": 0,
            "missing_source_records": 0,
            "all_sources": [],
            "top_sources": empty_summary,
            "source_summary": empty_summary,
            "source_activity_over_time": pd.DataFrame(
                columns=["period", "period_start", "source", "article_count"]
            ),
            "volume_disclaimer": PUBLISHER_VOLUME_DISCLAIMER,
        }

    sources, missing_count = _resolve_source_series(scoped)
    themes_per_rec = _extract_record_themes(scoped)
    dt_series, _ = _resolve_date_series(scoped)

    work = pd.DataFrame(
        {"source": sources, "dt": dt_series, "themes": themes_per_rec},
        index=scoped.index,
    )

    theme_exp = work[["source", "themes"]].explode("themes").dropna(subset=["themes"])
    theme_exp = theme_exp[theme_exp["themes"].astype(str) != ""]
    unique_themes_by_src = (
        theme_exp.groupby("source")["themes"].nunique()
        if not theme_exp.empty
        else pd.Series(dtype="int64")
    )

    summary = (
        work.groupby("source", as_index=False)
        .agg(article_count=("source", "size"))
        .sort_values(["article_count", "source"], ascending=[False, True])
        .reset_index(drop=True)
    )
    summary["contribution_pct"] = (summary["article_count"] / total_records) * 100.0
    summary["unique_themes_count"] = (
        summary["source"].map(unique_themes_by_src).fillna(0).astype(int)
    )
    summary = summary[
        ["source", "article_count", "contribution_pct", "unique_themes_count"]
    ]

    top_sources_df = summary.head(top_n).copy()
    top_source_names = top_sources_df["source"].head(10).tolist()

    dated = work[work["dt"].notna() & work["source"].isin(top_source_names)].copy()
    if not dated.empty:
        labels, p_start = _format_period_series(dated["dt"], freq)
        dated["period"] = labels
        dated["period_start"] = p_start
        activity_over_time = (
            dated.groupby(["period", "period_start", "source"], as_index=False)
            .agg(article_count=("source", "size"))
            .sort_values(["period_start", "article_count"], ascending=[True, False])
            .reset_index(drop=True)
        )
    else:
        activity_over_time = pd.DataFrame(
            columns=["period", "period_start", "source", "article_count"]
        )

    unique_named_sources = int((summary["source"] != "Unknown").sum())

    return {
        "total_records": total_records,
        "total_unique_sources": unique_named_sources,
        "missing_source_records": missing_count,
        "all_sources": summary["source"].tolist(),
        "top_sources": top_sources_df,
        "source_summary": summary,
        "source_activity_over_time": activity_over_time,
        "volume_disclaimer": PUBLISHER_VOLUME_DISCLAIMER,
    }


# ---------------------------------------------------------------------------
# E. Entity Analysis
# ---------------------------------------------------------------------------


def analyze_entities(
    df: pd.DataFrame,
    *,
    top_n: int = 20,
    selected_themes: Optional[Iterable[str]] = None,
    freq: str = "D",
    start_date: Optional[Any] = None,
    end_date: Optional[Any] = None,
) -> dict[str, Any]:
    """Analyze deduplicated person and organization mentions, trends, and theme links."""
    scoped = _filter_by_date_range(df, start_date=start_date, end_date=end_date)
    total_records = len(scoped)

    empty_res = {
        "total_records": total_records,
        "records_with_persons": 0,
        "records_with_organizations": 0,
        "total_unique_persons": 0,
        "total_unique_organizations": 0,
        "all_persons": [],
        "all_organizations": [],
        "top_persons": pd.DataFrame(columns=["person", "normalized_key", "record_count", "pct_of_records"]),
        "top_organizations": pd.DataFrame(
            columns=["organization", "normalized_key", "record_count", "pct_of_records"]
        ),
        "persons_over_time": pd.DataFrame(columns=["period", "period_start", "person", "record_count"]),
        "organizations_over_time": pd.DataFrame(
            columns=["period", "period_start", "organization", "record_count"]
        ),
        "entities_by_theme": pd.DataFrame(columns=["theme", "entity_type", "entity", "record_count"]),
        "extraction_note": ENTITY_EXTRACTION_NOTE,
    }
    if scoped.empty:
        return empty_res

    persons_per_rec, _ = _extract_record_entities(scoped, "persons")
    orgs_per_rec, _ = _extract_record_entities(scoped, "organizations")
    themes_per_rec = _extract_record_themes(scoped)
    dt_series, _ = _resolve_date_series(scoped)

    def _build_entity_tables(
        entity_lists: list[list[tuple[str, str]]],
        col_label: str,
    ) -> tuple[pd.DataFrame, pd.DataFrame, int, int]:
        rows: list[dict[str, Any]] = []
        rec_with_entity = 0
        for pos, (rec_idx, elist) in enumerate(zip(scoped.index, entity_lists)):
            if not elist:
                continue
            rec_with_entity += 1
            rec_dt = dt_series.iloc[pos]
            for norm_k, disp in elist:
                rows.append(
                    {
                        "record_idx": rec_idx,
                        "normalized_key": norm_k,
                        col_label: disp,
                        "dt": rec_dt,
                    }
                )
        if not rows:
            return (
                pd.DataFrame(columns=[col_label, "normalized_key", "record_count", "pct_of_records"]),
                pd.DataFrame(columns=["period", "period_start", col_label, "record_count"]),
                0,
                0,
            )
        edf = pd.DataFrame(rows)
        freq_df = (
            edf.groupby(["normalized_key", col_label], as_index=False)
            .agg(record_count=("record_idx", "nunique"))
            .sort_values(["record_count", col_label], ascending=[False, True])
            .reset_index(drop=True)
        )
        freq_df["pct_of_records"] = (freq_df["record_count"] / total_records) * 100.0
        freq_df = freq_df[[col_label, "normalized_key", "record_count", "pct_of_records"]]

        top_names = freq_df[col_label].head(10).tolist()
        dated_e = edf[edf["dt"].notna() & edf[col_label].isin(top_names)].copy()
        if not dated_e.empty:
            labels, p_start = _format_period_series(dated_e["dt"], freq)
            dated_e["period"] = labels
            dated_e["period_start"] = p_start
            over_time = (
                dated_e.groupby(["period", "period_start", col_label], as_index=False)
                .agg(record_count=("record_idx", "nunique"))
                .sort_values(["period_start", "record_count"], ascending=[True, False])
                .reset_index(drop=True)
            )
        else:
            over_time = pd.DataFrame(columns=["period", "period_start", col_label, "record_count"])

        return freq_df, over_time, rec_with_entity, len(freq_df)

    person_freq, person_time, rec_p, uniq_p = _build_entity_tables(persons_per_rec, "person")
    org_freq, org_time, rec_o, uniq_o = _build_entity_tables(orgs_per_rec, "organization")

    focus_themes = list(selected_themes) if selected_themes is not None else None
    if focus_themes is None:
        all_t = Counter(t for tlist in themes_per_rec for t in tlist)
        focus_themes = [t for t, _ in all_t.most_common(5)]

    theme_entity_rows: list[dict[str, Any]] = []
    if focus_themes:
        focus_set = set(focus_themes)
        for pos, rec_idx in enumerate(scoped.index):
            matched_themes = [t for t in themes_per_rec[pos] if t in focus_set]
            if not matched_themes:
                continue
            for t in matched_themes:
                for _, disp in persons_per_rec[pos]:
                    theme_entity_rows.append(
                        {"record_idx": rec_idx, "theme": t, "entity_type": "Person", "entity": disp}
                    )
                for _, disp in orgs_per_rec[pos]:
                    theme_entity_rows.append(
                        {"record_idx": rec_idx, "theme": t, "entity_type": "Organization", "entity": disp}
                    )

    if theme_entity_rows:
        tedf = pd.DataFrame(theme_entity_rows)
        entities_by_theme = (
            tedf.groupby(["theme", "entity_type", "entity"], as_index=False)
            .agg(record_count=("record_idx", "nunique"))
            .sort_values(["theme", "record_count", "entity"], ascending=[True, False, True])
            .reset_index(drop=True)
        )
    else:
        entities_by_theme = empty_res["entities_by_theme"]

    return {
        "total_records": total_records,
        "records_with_persons": rec_p,
        "records_with_organizations": rec_o,
        "total_unique_persons": uniq_p,
        "total_unique_organizations": uniq_o,
        "all_persons": person_freq["person"].tolist(),
        "all_organizations": org_freq["organization"].tolist(),
        "top_persons": person_freq.head(top_n).copy(),
        "top_organizations": org_freq.head(top_n).copy(),
        "persons_over_time": person_time,
        "organizations_over_time": org_time,
        "entities_by_theme": entities_by_theme.head(top_n * 2).copy(),
        "extraction_note": ENTITY_EXTRACTION_NOTE,
    }


# ---------------------------------------------------------------------------
# F. GKG Theme Taxonomy Analysis (without unverified clustering)
# ---------------------------------------------------------------------------


def _theme_group_prefix(theme: str) -> str:
    """Derive high-level GDELT theme taxonomy prefix (e.g., TAX_FNCACT_SINGER -> TAX_FNCACT)."""
    if theme.startswith("TAX_") and theme.count("_") >= 1:
        parts = theme.split("_", 2)
        return f"{parts[0]}_{parts[1]}"
    if "_" in theme:
        return theme.split("_", 1)[0]
    return theme


def analyze_topics(
    df: pd.DataFrame,
    *,
    top_n: int = 15,
    start_date: Optional[Any] = None,
    end_date: Optional[Any] = None,
) -> dict[str, Any]:
    """Summarize high-level GKG theme taxonomy prefixes (without unverified clustering)."""
    scoped = _filter_by_date_range(df, start_date=start_date, end_date=end_date)
    themes_per_rec = _extract_record_themes(scoped)

    empty_groups = pd.DataFrame(
        columns=["topic_group", "record_count", "pct_of_records", "unique_subthemes", "top_subthemes"]
    )
    if scoped.empty or not any(themes_per_rec):
        return {
            "primary_method": "GKG Theme Taxonomy Grouping (derived from V1/V2 Themes)",
            "topic_groups": empty_groups,
        }

    total_records = len(scoped)
    group_rows: list[dict[str, Any]] = []
    for rec_idx, tlist in zip(scoped.index, themes_per_rec):
        for theme in tlist:
            group_rows.append(
                {
                    "record_idx": rec_idx,
                    "topic_group": _theme_group_prefix(theme),
                    "theme": theme,
                }
            )

    gdf = pd.DataFrame(group_rows)
    group_stats = (
        gdf.groupby("topic_group", as_index=False)
        .agg(record_count=("record_idx", "nunique"))
    )
    subtheme_counts = (
        gdf.groupby(["topic_group", "theme"], as_index=False)
        .agg(cnt=("record_idx", "nunique"))
        .sort_values(["topic_group", "cnt", "theme"], ascending=[True, False, True])
    )
    unique_sub = subtheme_counts.groupby("topic_group")["theme"].nunique().to_dict()
    top_sub = (
        subtheme_counts.groupby("topic_group")["theme"]
        .apply(lambda s: ", ".join(s.head(3).tolist()))
        .to_dict()
    )

    topic_groups = (
        group_stats.sort_values(["record_count", "topic_group"], ascending=[False, True])
        .head(top_n)
        .reset_index(drop=True)
    )
    topic_groups["pct_of_records"] = (topic_groups["record_count"] / total_records) * 100.0
    topic_groups["unique_subthemes"] = topic_groups["topic_group"].map(unique_sub).fillna(0).astype(int)
    topic_groups["top_subthemes"] = topic_groups["topic_group"].map(top_sub).fillna("")
    topic_groups = topic_groups[
        ["topic_group", "record_count", "pct_of_records", "unique_subthemes", "top_subthemes"]
    ]

    return {
        "primary_method": "GKG Theme Taxonomy Grouping (derived from V1/V2 Themes)",
        "topic_groups": topic_groups,
    }


# ---------------------------------------------------------------------------
# G. Underlying Record Exploration Helpers (Theme, Publisher, Entity)
# ---------------------------------------------------------------------------


def _format_matching_records(
    df: pd.DataFrame,
    mask: list[bool],
    *,
    limit: int = 100,
    themes_per_rec: Optional[list[list[str]]] = None,
    persons_per_rec: Optional[list[list[tuple[str, str]]]] = None,
    orgs_per_rec: Optional[list[list[tuple[str, str]]]] = None,
) -> pd.DataFrame:
    """Build a clean record inspection table without inventing unavailable titles or content."""
    cols = ["record_id", "date_time", "publisher", "url", "themes", "persons", "organizations"]
    if df.empty or not any(mask):
        return pd.DataFrame(columns=cols)

    dt_series, _ = _resolve_date_series(df)
    sources, _ = _resolve_source_series(df)
    themes_lists = themes_per_rec if themes_per_rec is not None else _extract_record_themes(df)
    persons_lists = (
        persons_per_rec if persons_per_rec is not None else _extract_record_entities(df, "persons")[0]
    )
    orgs_lists = (
        orgs_per_rec if orgs_per_rec is not None else _extract_record_entities(df, "organizations")[0]
    )

    id_col = (
        "GKGRECORDID"
        if "GKGRECORDID" in df.columns
        else ("article_id" if "article_id" in df.columns else None)
    )
    batch_col = (
        "source_batch_id"
        if "source_batch_id" in df.columns
        else ("gkg_batch_id" if "gkg_batch_id" in df.columns else None)
    )
    url_col = (
        "DocumentIdentifier"
        if "DocumentIdentifier" in df.columns
        else ("url" if "url" in df.columns else None)
    )
    has_title = "title" in df.columns

    rows: list[dict[str, Any]] = []
    for pos, keep in enumerate(mask):
        if not keep:
            continue
        rec_id = df[id_col].iloc[pos] if id_col else df.index[pos]
        raw_url = df[url_col].iloc[pos] if url_col else None
        url_val = None if is_missing_value(raw_url) else str(raw_url).strip()
        dt_val = dt_series.iloc[pos]
        row_dict: dict[str, Any] = {
            "record_id": None if is_missing_value(rec_id) else str(rec_id),
            "date_time": None if pd.isna(dt_val) else dt_val,
            "publisher": str(sources.iloc[pos]),
            "url": url_val,
            "themes": ", ".join(themes_lists[pos]),
            "persons": ", ".join(disp for _, disp in persons_lists[pos]),
            "organizations": ", ".join(disp for _, disp in orgs_lists[pos]),
        }
        if batch_col:
            raw_bid = df[batch_col].iloc[pos]
            row_dict["batch_id"] = None if is_missing_value(raw_bid) else str(raw_bid)
        if has_title:
            raw_title = df["title"].iloc[pos]
            row_dict["title"] = None if is_missing_value(raw_title) else str(raw_title)
        rows.append(row_dict)
        if len(rows) >= limit:
            break

    out = pd.DataFrame(rows)
    if not out.empty:
        base_cols = ["record_id"]
        if batch_col:
            base_cols.append("batch_id")
        base_cols.extend(["date_time", "publisher"])
        if has_title:
            base_cols.append("title")
        base_cols.extend(["url", "themes", "persons", "organizations"])
        out = out[[c for c in base_cols if c in out.columns]]
    return out


def filter_records_by_theme(
    df: pd.DataFrame,
    theme: str,
    *,
    limit: int = 100,
) -> pd.DataFrame:
    """Return matching records containing `theme` with available metadata."""
    if df.empty or not theme or not str(theme).strip():
        return _format_matching_records(df, [])
    target = clean_whitespace(str(theme))
    themes_per_rec = _extract_record_themes(df)
    mask = [target in tlist for tlist in themes_per_rec]
    return _format_matching_records(df, mask, limit=limit, themes_per_rec=themes_per_rec)


def filter_records_by_source(
    df: pd.DataFrame,
    source: str,
    *,
    limit: int = 100,
) -> pd.DataFrame:
    """Return matching records published by `source` (including 'Unknown' for missing)."""
    if df.empty or not source or not str(source).strip():
        return _format_matching_records(df, [])
    target = str(source).strip()
    sources, _ = _resolve_source_series(df)
    mask = (sources == target).tolist()
    return _format_matching_records(df, mask, limit=limit)


def filter_records_by_entity(
    df: pd.DataFrame,
    entity: str,
    *,
    entity_type: str = "all",
    limit: int = 100,
) -> pd.DataFrame:
    """Return matching records mentioning a person and/or organization (case/whitespace-normalized)."""
    if df.empty or not entity or not str(entity).strip():
        return _format_matching_records(df, [])

    norm_target = clean_whitespace(str(entity)).lower()
    kind = entity_type.strip().lower()
    persons_per_rec, _ = _extract_record_entities(df, "persons")
    orgs_per_rec, _ = _extract_record_entities(df, "organizations")

    mask: list[bool] = []
    for plist, olist in zip(persons_per_rec, orgs_per_rec):
        has_person = any(k == norm_target for k, _ in plist)
        has_org = any(k == norm_target for k, _ in olist)
        if kind == "person":
            mask.append(has_person)
        elif kind == "organization":
            mask.append(has_org)
        else:
            mask.append(has_person or has_org)

    return _format_matching_records(
        df,
        mask,
        limit=limit,
        persons_per_rec=persons_per_rec,
        orgs_per_rec=orgs_per_rec,
    )


# ---------------------------------------------------------------------------
# Full Phase 2 Analytics Orchestrator
# ---------------------------------------------------------------------------


def run_full_analysis(
    df: pd.DataFrame,
    *,
    top_n: int = 20,
    freq: str = "D",
    start_date: Optional[Any] = None,
    end_date: Optional[Any] = None,
    selected_themes: Optional[Iterable[str]] = None,
) -> dict[str, Any]:
    """Run the focused Phase 2 analytical pipeline on a processed DataFrame."""
    scoped = _filter_by_date_range(df, start_date=start_date, end_date=end_date)
    return {
        "overview": compute_dataset_overview(scoped),
        "time_trends": analyze_coverage_over_time(scoped),
        "themes": analyze_themes(scoped, top_n=top_n, selected_themes=selected_themes, freq=freq),
        "sources": analyze_sources(scoped, top_n=top_n, freq=freq),
        "entities": analyze_entities(scoped, top_n=top_n, selected_themes=selected_themes, freq=freq),
        "topics": analyze_topics(scoped, top_n=min(top_n, 15)),
    }
