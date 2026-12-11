# InsightGraph — Phase 2 Implementation Report (Refined Exploratory Analytics)

## 1. Executive Summary

Phase 2 builds focused exploratory analytics and underlying record inspection on top of the Phase 1 Parquet ETL pipeline. Following analytics cleanup, the Phase 2 dashboard and [analysis.py](file:///c:/Users/Shriyash%20Kothe/OneDrive/Desktop/Shriyash/InsightGraph/modules/analysis.py) concentrate strictly on five well-verified analytical views—**Dataset Overview**, **Temporal Analysis**, **Theme Exploration**, **Publisher Analysis**, and **Entity Analysis** (plus GKG theme taxonomy grouping)—while keeping all Phase 1 ETL outputs and all 27 original GKG 2.1 columns intact in Parquet.

---

## 2. Implemented Functionality

### `modules/analysis.py`

1. **Parquet Loading & Record Lookup Helpers**
   - `list_processed_datasets(processed_dir)` — lists `*.parquet` files sorted newest-first.
   - `load_processed_parquet(path)` — reads processed Parquet directly via PyArrow without re-running ETL.
   - `detect_analysis_schema(df)` — detects `gkg_2_1`, `generic`, or `empty`.
   - `filter_records_by_theme(df, theme, limit=100)` — returns matching records containing a selected theme with available metadata (`record_id`, `date_time`, `publisher`, `url`, `themes`, `persons`, `organizations`; plus `title` only if present in generic schemas).
   - `filter_records_by_source(df, source, limit=100)` — returns matching records for a selected publisher (including `"Unknown"` for missing sources).
   - `filter_records_by_entity(df, entity, entity_type="all", limit=100)` — returns matching records mentioning a selected person or organization (case- and whitespace-normalized).
2. **A. Dataset Overview (`compute_dataset_overview`)**
   - Total records, unique named publishers, missing publisher count, unique themes, records with themes, unique people, records with people, unique organizations, records with organizations, date/time coverage (`earliest_date`, `latest_date`, `unique_timestamps_count`, `date_column_used`).
   - Deliberately excludes tone and geographic statistics.
3. **B. Temporal Analysis (`analyze_time_trends`, `analyze_coverage_over_time`)**
   - Checks `unique_timestamps_count` and produces a `batches` summary table (`timestamp`, `record_count`, `unique_sources`).
   - When `is_single_timestamp_batch=True`, withholds misleading daily/weekly/monthly trend charts in the UI and displays the single batch timestamp and record count cleanly.
   - Remains structured to compute Daily (`D`), Weekly (`W`), and Monthly (`M`) aggregations and period-over-period `%` changes as soon as multi-batch Parquet datasets are supplied.
4. **C. Theme Exploration (`analyze_themes`, `analyze_topics`)**
   - Deduplicates themes per record (`parsed_Themes` + `parsed_V2Themes`, or `category` for generic datasets) so multi-offset occurrences in a single article never inflate article counts.
   - Provides `all_themes`, `top_themes`, `theme_distribution`, `selected_theme_comparison`, `theme_by_source`, and `non_mutually_exclusive_note`.
   - `analyze_topics()` retains GKG theme taxonomy prefix grouping (`TAX_FNCACT`, `WB`, `CRISISLEX`, `EPU`, `UNGP`, `USPEC`, `GENERAL`, `SOC`, `TAX_ETHNICITY`, etc.) without unverified TF-IDF/KMeans clustering.
5. **D. Publisher Analysis (`analyze_sources`)**
   - Computes `article_count`, `contribution_pct`, `unique_themes_count`, `all_sources`, and `source_activity_over_time`.
   - Labels missing publishers as `"Unknown"` while reporting `missing_source_records` separately, and includes `volume_disclaimer` noting that record volume does not measure publisher quality or credibility.
6. **E. Entity Analysis (`analyze_entities`)**
   - Deduplicates person and organization mentions per record using whitespace/lowercase normalization while preserving canonical V2 display casing.
   - Includes `extraction_note` explaining that GDELT's automated extraction can occasionally misclassify entities and represents extracted mentions rather than independently verified classifications.
7. **Orchestrator (`run_full_analysis`)**
   - Executes `overview`, `time_trends`, `themes`, `sources`, `entities`, and `topics`.

---

## 3. Sections Removed During Cleanup

To keep Phase 2 focused and verifiable:
- **Geographic Analysis** removed from the dashboard UI and `modules/analysis.py`.
- **Tone Analysis (`V2Tone` charts/stats)** removed from the dashboard UI, overview, and `modules/analysis.py`.
- **Keyword Extraction (spaCy/NLP)** removed from the dashboard UI and `modules/analysis.py`.
- **TF-IDF / KMeans Topic Clustering** removed from `analyze_topics()` and the dashboard UI.
- **Preserved data**: All original geographic (`Locations`, `V2Locations`), `V2Tone`, `Extras`, and `Quotations` columns—plus all Phase 1 `parsed_*` columns—remain completely intact in the processed Parquet files and Phase 1 ETL pipeline.

---

## 4. Streamlit Integration (`app.py`)

- **Tab 1 (`Phase 1: Ingestion & ETL`)**: Unchanged Phase 1 upload, schema detection, validation, ETL execution, and download workflow.
- **Tab 2 (`Phase 2: Exploratory Analytics & NLP`)**: Organized into the five sections:
  1. Dataset Overview
  2. Temporal Analysis
  3. Theme Exploration (interactive theme selector + matching records + Top-N/taxonomy expander)
  4. Publisher Analysis (top publishers chart/table + interactive publisher selector + matching records)
  5. Entity Analysis (top people/organizations + interactive entity selector + matching records)

---

## 5. Verification on Real GDELT GKG 2.1 Parquet Dataset

Verified on `data/processed/gkg_sample_20261211_072452_1fe5a2.parquet` (`1,031` records, `63` columns):

- **Overview**: `1,031` records, `208` unique publishers (`0` missing), `1,934` unique themes, `2,063` unique people, `1,453` unique organizations.
- **Temporal Analysis**: Correctly detected single 15-minute batch (`2026-12-11 02:30:00`, `1,031` records, `1` distinct timestamp); no misleading daily/weekly/monthly trend chart rendered.
- **Top Themes (deduplicated per record)**: `TAX_FNCACT` (`805`), `EPU_POLICY` (`400`), `CRISISLEX_CRISISLEXREC` (`356`), `WB_696_PUBLIC_SECTOR_MANAGEMENT` (`335`), `TAX_ETHNICITY` (`327`).
- **Top Publishers**: `iheart.com` (`89`, `8.63%`), `moneycontrol.com` (`36`, `3.49%`), `indiatimes.com` (`32`, `3.10%`), `dailypioneer.com` (`25`, `2.42%`), `wcvb.com` (`19`, `1.84%`).
- **Top People / Organizations**: `Donald Trump` (`82`), `Don Mclean` (`45`), `Buddy Holly` (`40`); `United States` (`109`), `Associated Press` (`61`), `Instagram` (`41`).

---

## 6. Test Results

- **`python -m pytest -v`**: **47 passed, 0 failed** in `14.59s` across all Phase 1 and Phase 2 test suites, including `test_streamlit_app_tabs_and_removed_sections` verifying both Streamlit tabs, single-batch display, record exploration, and absence of removed UI sections.

---

## 7. Known Limitations & Deliberately Deferred Features

- **Current Single-Batch Limitation**: Longitudinal (multi-day, weekly, monthly) analysis is **not** yet complete on the bundled real dataset because `gkg_sample_20261211_072452_1fe5a2.parquet` represents a single 15-minute GKG batch (`2026-12-11 02:30:00`). Multi-batch Parquet combination is needed for true longitudinal trends.
- **No Full Article Text in GKG 2.1**: GKG 2.1 records do not provide article headlines or body prose in standard fields; record tables display available metadata (`record_id`, `date_time`, `publisher`, `url`, `themes`, `persons`, `organizations`) without inventing titles or content.
- **Deliberately Deferred to Phase 3**:
  - Multi-batch longitudinal dashboard & cross-filtering.
  - Deeper article-level drill-down and optional quotation/extras reader.
  - Interactive entity–theme relationship graph visualization (NetworkX / PyVis).
  - Re-evaluated geographic, tone, or NLP analyses only where empirically justified.
