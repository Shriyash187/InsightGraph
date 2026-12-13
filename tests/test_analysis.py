"""Unit, integration, and UI tests for refined Phase 2 modules.analysis and app.py."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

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


def _make_synthetic_gkg_df() -> pd.DataFrame:
    """Build a synthetic GKG 2.1 parsed DataFrame spanning multiple days, weeks, and months."""
    rows = [
        {
            "GKGRECORDID": "20260105120000-1",
            "V2.1DATE": "20260105120000",
            "SourceCommonName": "reuters.com",
            "DocumentIdentifier": "https://reuters.com/1",
            "gkg_date": pd.Timestamp("2026-01-05 12:00:00"),
            "parsed_Themes": json.dumps(["ECON_INFLATION", "TAX_FNCACT_BANKER"]),
            "parsed_V2Themes": json.dumps(
                [
                    {"theme": "ECON_INFLATION", "offset": 20},
                    {"theme": "ECON_INFLATION", "offset": 120},  # duplicate offset in same record
                    {"theme": "TAX_FNCACT_BANKER", "offset": 200},
                ]
            ),
            "parsed_Persons": json.dumps(["jane doe", "alice smith"]),
            "parsed_V2Persons": json.dumps(
                [
                    {"person": "Jane Doe", "offset": 10},
                    {"person": "Jane   Doe", "offset": 80},  # whitespace/duplicate variant
                ]
            ),
            "parsed_Organizations": json.dumps(["federal reserve"]),
            "parsed_V2Organizations": json.dumps(
                [
                    {"organization": "Federal Reserve", "offset": 50},
                    {"organization": "Federal Reserve", "offset": 150},
                ]
            ),
        },
        {
            "GKGRECORDID": "20260115120000-2",
            "V2.1DATE": "20260115120000",
            "SourceCommonName": "bbc.com",
            "DocumentIdentifier": "https://bbc.com/2",
            "gkg_date": pd.Timestamp("2026-01-15 12:00:00"),
            "parsed_Themes": json.dumps(["ECON_INFLATION", "ENV_CLIMATE"]),
            "parsed_V2Themes": json.dumps(
                [{"theme": "ECON_INFLATION", "offset": 30}, {"theme": "ENV_CLIMATE", "offset": 90}]
            ),
            "parsed_Persons": json.dumps(["jane doe"]),
            "parsed_V2Persons": json.dumps([{"person": "Jane Doe", "offset": 15}]),
            "parsed_Organizations": json.dumps(["bank of england"]),
            "parsed_V2Organizations": json.dumps([{"organization": "Bank of England", "offset": 45}]),
        },
        {
            "GKGRECORDID": "20260210120000-3",
            "V2.1DATE": "20260210120000",
            "SourceCommonName": None,  # missing source
            "DocumentIdentifier": "https://example.org/3",
            "gkg_date": pd.Timestamp("2026-02-10 12:00:00"),
            "parsed_Themes": json.dumps(["ENV_CLIMATE"]),
            "parsed_V2Themes": json.dumps([{"theme": "ENV_CLIMATE", "offset": 10}]),
            "parsed_Persons": json.dumps([]),
            "parsed_V2Persons": json.dumps([]),
            "parsed_Organizations": json.dumps(["united nations"]),
            "parsed_V2Organizations": json.dumps([{"organization": "United Nations", "offset": 20}]),
        },
    ]
    return pd.DataFrame(rows)


def test_overview_themes_sources_and_entities_synthetic() -> None:
    df = _make_synthetic_gkg_df()
    overview = compute_dataset_overview(df)

    assert overview["schema_type"] == "gkg_2_1"
    assert overview["total_records"] == 3
    assert overview["total_unique_sources"] == 2
    assert overview["missing_source_records"] == 1
    assert overview["total_unique_themes"] == 3
    assert overview["records_with_themes"] == 3
    assert overview["total_unique_people"] == 2  # Jane Doe + Alice Smith
    assert overview["records_with_persons"] == 2
    assert overview["total_unique_organizations"] == 3
    assert overview["records_with_organizations"] == 3
    assert overview["unique_timestamps_count"] == 3

    # Overview must not expose tone or geographic statistics
    assert "average_tone" not in overview
    assert "total_unique_countries" not in overview
    assert "total_unique_locations" not in overview

    # Theme counts must be deduplicated per record and note non-mutually-exclusive nature
    themes_res = analyze_themes(df, selected_themes=["ECON_INFLATION", "ENV_CLIMATE"])
    counts_map = dict(
        zip(themes_res["theme_distribution"]["theme"], themes_res["theme_distribution"]["record_count"])
    )
    assert counts_map == {"ECON_INFLATION": 2, "ENV_CLIMATE": 2, "TAX_FNCACT_BANKER": 1}
    assert "not mutually exclusive" in themes_res["non_mutually_exclusive_note"].lower()
    assert len(themes_res["selected_theme_comparison"]) == 2

    # Source stats handle missing source as "Unknown" and avoid quality/credibility claims
    src_res = analyze_sources(df)
    assert src_res["missing_source_records"] == 1
    assert src_res["source_summary"]["contribution_pct"].sum() == pytest.approx(100.0)
    assert "not publisher quality" in src_res["volume_disclaimer"].lower()
    reuters_row = src_res["source_summary"][src_res["source_summary"]["source"] == "reuters.com"].iloc[0]
    assert reuters_row["unique_themes_count"] == 2

    # Entities deduplicated per record with clean display casing and misclassification note
    ent_res = analyze_entities(df, selected_themes=["ECON_INFLATION"])
    jane_row = ent_res["top_persons"][ent_res["top_persons"]["normalized_key"] == "jane doe"].iloc[0]
    assert jane_row["record_count"] == 2
    assert jane_row["person"] == "Jane Doe"
    assert "misclassify" in ent_res["extraction_note"].lower()


def test_time_aggregations_single_batch_detection_and_date_filtering() -> None:
    df = _make_synthetic_gkg_df()
    cov = analyze_coverage_over_time(df)

    assert cov["is_single_timestamp_batch"] is False
    assert cov["unique_timestamps_count"] == 3
    assert len(cov["daily"]) == 3
    assert len(cov["weekly"]) == 3
    assert len(cov["monthly"]) == 2
    assert list(cov["monthly"]["period"]) == ["2026-01", "2026-02"]
    assert list(cov["monthly"]["article_count"]) == [2, 1]
    assert cov["monthly"].loc[1, "pct_change"] == pytest.approx(-50.0)

    jan_only = analyze_time_trends(df, freq="D", start_date="2026-01-01", end_date="2026-01-31")
    assert len(jan_only) == 2
    assert jan_only["article_count"].sum() == 2

    # Single-batch dataset: must detect single 15-minute batch and provide batch summary
    single_batch_df = pd.concat([df.iloc[[0]], df.iloc[[0]]], ignore_index=True)
    single_cov = analyze_coverage_over_time(single_batch_df)
    assert single_cov["is_single_timestamp_batch"] is True
    assert single_cov["unique_timestamps_count"] == 1
    assert len(single_cov["batches"]) == 1
    assert single_cov["batches"].loc[0, "record_count"] == 2
    assert "single gdelt document/update timestamp" in single_cov["note"].lower()
    assert single_cov["is_single_batch_timestamp"] is True
    assert "single 15-minute gdelt batch" in single_cov["batch_note"].lower()


def test_record_filtering_by_theme_publisher_and_entity() -> None:
    df = _make_synthetic_gkg_df()

    # Theme filtering
    matched_econ = filter_records_by_theme(df, "ECON_INFLATION")
    assert list(matched_econ["record_id"]) == ["20260105120000-1", "20260115120000-2"]
    assert "title" not in matched_econ.columns  # never invents missing GKG title
    assert "reuters.com" in list(matched_econ["publisher"])

    # Publisher filtering (including missing source mapped to Unknown)
    matched_unknown = filter_records_by_source(df, "Unknown")
    assert list(matched_unknown["record_id"]) == ["20260210120000-3"]
    assert matched_unknown.loc[0, "url"] == "https://example.org/3"

    # Entity filtering (case-insensitive + whitespace normalized)
    matched_person = filter_records_by_entity(df, "  jane   doe ", entity_type="person")
    assert list(matched_person["record_id"]) == ["20260105120000-1", "20260115120000-2"]

    matched_org = filter_records_by_entity(df, "Bank of England", entity_type="organization")
    assert list(matched_org["record_id"]) == ["20260115120000-2"]

    # Non-existent filter returns empty cleanly
    assert filter_records_by_theme(df, "DOES_NOT_EXIST").empty
    assert filter_records_by_source(df, "").empty
    assert filter_records_by_entity(df, "Nobody").empty


def test_topic_taxonomy_preserved_without_unverified_clustering() -> None:
    df = _make_synthetic_gkg_df()
    topics_res = analyze_topics(df)
    assert not topics_res["topic_groups"].empty
    assert "theme_clusters" not in topics_res
    assert set(topics_res["topic_groups"]["topic_group"]) == {"ECON", "ENV", "TAX_FNCACT"}


def test_empty_dataset_missing_values_malformed_json_and_generic_schema() -> None:
    empty_df = pd.DataFrame()
    full_empty = run_full_analysis(empty_df)
    assert full_empty["overview"]["total_records"] == 0
    assert full_empty["time_trends"]["daily"].empty
    assert full_empty["themes"]["top_themes"].empty
    assert set(full_empty.keys()) == {"overview", "time_trends", "themes", "sources", "entities", "topics"}

    malformed_df = pd.DataFrame(
        {
            "GKGRECORDID": ["20260101000000-1", "20260101000000-2"],
            "V2.1DATE": ["0", "bad_date"],
            "SourceCommonName": [None, ""],
            "gkg_date": [pd.NaT, pd.NaT],
            "parsed_Themes": ["{not-json", None],
            "parsed_V2Themes": ["[broken", ""],
            "parsed_Persons": [None, "{bad"],
            "parsed_Organizations": ["[]", None],
        }
    )
    res_bad = run_full_analysis(malformed_df)
    assert res_bad["overview"]["total_records"] == 2
    assert res_bad["overview"]["total_unique_themes"] == 0
    assert res_bad["sources"]["missing_source_records"] == 2
    assert not filter_records_by_source(malformed_df, "Unknown").empty

    generic_df = pd.DataFrame(
        {
            "article_id": ["art_1", "art_2"],
            "title": ["Solar Power Growth", "Battery Storage Breakthrough"],
            "content": ["Body 1", "Body 2"],
            "published_at": pd.to_datetime(["2026-03-01", "2026-03-02"], utc=True),
            "category": ["Energy", "Energy"],
            "source": ["reuters.com", "bbc.com"],
            "url": ["https://reuters.com/solar", "https://bbc.com/battery"],
        }
    )
    gen_res = run_full_analysis(generic_df)
    assert gen_res["overview"]["schema_type"] == "generic"
    assert gen_res["overview"]["total_records"] == 2
    assert gen_res["themes"]["top_themes"].loc[0, "theme"] == "Energy"
    gen_matches = filter_records_by_theme(generic_df, "Energy")
    assert "title" in gen_matches.columns
    assert list(gen_matches["title"]) == ["Solar Power Growth", "Battery Storage Breakthrough"]


def test_real_processed_gkg_parquet_dataset() -> None:
    processed_files = list_processed_datasets(Path("data/processed"))
    if not processed_files:
        pytest.skip("No processed Parquet dataset present in data/processed/")

    df = load_processed_parquet(processed_files[0])
    assert len(df) > 0

    res = run_full_analysis(df, top_n=10)
    overview = res["overview"]
    assert overview["schema_type"] == "gkg_2_1"
    assert overview["total_records"] == len(df)
    assert overview["total_unique_sources"] > 0
    assert overview["total_unique_themes"] > 0

    # Real 15-minute GKG batch should be identified cleanly without fabricating trends
    assert res["time_trends"]["is_single_timestamp_batch"] is True
    assert len(res["time_trends"]["batches"]) == 1

    top_theme = res["themes"]["all_themes"][0]
    theme_matches = filter_records_by_theme(df, top_theme, limit=10)
    assert not theme_matches.empty
    assert "title" not in theme_matches.columns

    top_source = res["sources"]["all_sources"][0]
    src_matches = filter_records_by_source(df, top_source, limit=10)
    assert not src_matches.empty

    top_person = res["entities"]["all_persons"][0]
    ent_matches = filter_records_by_entity(df, top_person, entity_type="person", limit=10)
    assert not ent_matches.empty


def test_streamlit_single_page_layout_and_removed_sections() -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file("app.py").run(timeout=45)
    assert not at.exception
    # No permanent sidebar, no Preview rows slider, and no separate navigation tabs
    assert len(at.sidebar) == 0
    assert len(at.tabs) == 0
    assert not any(s.label == "Preview rows" for s in at.slider)
    assert not any("Download Selected GKG Batches" in b.label for b in at.button)

    markdown_text = "\n".join(m.value for m in at.markdown)
    assert "## 1. Upload Datasets" in markdown_text
    assert "## 2. Processing Results" in markdown_text
    assert "## 3. Analytics Dashboard" in markdown_text
    assert "## 4. Data History" in markdown_text

    if not list_processed_datasets(Path("data/processed")):
        return

    # Analytics Dashboard renders all five sections directly (and explicit refresh button works)
    gen_btn = next(b for b in at.button if b.label == "Generate Analytical Summary")
    gen_btn.click().run(timeout=45)
    assert not at.exception

    markdown_text = "\n".join(m.value for m in at.markdown)
    assert "1. Dataset Overview" in markdown_text
    assert "2. Temporal Analysis" in markdown_text
    assert "3. Theme Exploration" in markdown_text
    assert "4. Publisher Analysis" in markdown_text
    assert "5. Entity Analysis" in markdown_text

    # Removed sections must not be rendered
    assert "Geographic Coverage" not in markdown_text
    assert "V2Tone Analysis" not in markdown_text
    assert "Keyword Extraction" not in markdown_text
    assert "Co-occurrence Clusters" not in markdown_text
