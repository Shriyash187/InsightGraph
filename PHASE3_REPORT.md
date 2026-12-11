# InsightGraph — Phase 3 Implementation Report (Multi-Batch GDELT Ingestion & Longitudinal Analytics)

## 1. Executive Summary

Phase 3 extends **InsightGraph** from single-file GDELT ingestion and analytics into a multi-batch, incremental Parquet pipeline with official manifest-driven downloading, strict separation of batch/publication/processing timestamps, cross-batch `GKGRECORDID` deduplication, atomic JSON batch metadata tracking, longitudinal historical analytics, and Streamlit multi-batch management—all built strictly on Python, Pandas, PyArrow, Parquet, and Streamlit without introducing any database.

---

## 2. Timestamp Semantics Correction

Three distinct timestamps are explicitly separated and preserved across [gkg.py](file:///c:/Users/Shriyash%20Kothe/OneDrive/Desktop/Shriyash/InsightGraph/modules/gkg.py), [storage.py](file:///c:/Users/Shriyash%20Kothe/OneDrive/Desktop/Shriyash/InsightGraph/modules/storage.py), and [analysis.py](file:///c:/Users/Shriyash%20Kothe/OneDrive/Desktop/Shriyash/InsightGraph/modules/analysis.py):

1. **GKG Batch Timestamp (`gkg_batch_id` & `gkg_batch_timestamp_utc`)**:
   - Extracted from the first 14 digits (`YYYYMMDDHHMMSS`) of `GKGRECORDID` via `extract_gkg_batch_timestamp()`.
   - Parsed as UTC (`datetime64[ns, UTC]`) per the official GKG 2.1 specification for `GKGRECORDID`.
   - Used for batch identification, ingestion tracking, missing-batch gap detection, and batch-time analytics.
2. **Source Publication Timestamp (`gkg_publication_date` & backward-compatible alias `gkg_date`)**:
   - Parsed from `V2.1DATE` via `parse_gkg_date()` (timezone-naive `datetime64[ns]`, accepting `"0"` for special collections without inventing dates).
   - Used for source publication-time analytics and document-level temporal filtering.
3. **ETL Processing Timestamp (`etl_processed_at_utc`)**:
   - UTC timestamp (`pd.Timestamp.now(tz="UTC")`) recording when InsightGraph processed the batch.
   - Used for pipeline monitoring, provenance, and audit reports.

---

## 3. Automated GDELT Downloader (`modules/gkg_downloader.py`)

- **Official Manifests**: Parses `https://data.gdeltproject.org/gdeltv2/lastupdate.txt` and `https://data.gdeltproject.org/gdeltv2/masterfilelist.txt` (or local manifest file paths) using `<size_bytes> <md5_hex> <url>` format.
- **Exact GKG Filtering**: Selects only `<YYYYMMDDHHMMSS>.gkg.csv.zip` entries and uses the exact manifest URL rather than constructing URLs manually, excluding `.export.CSV.zip` and `.mentions.CSV.zip`.
- **Selection & Integrity**: Supports `recent_n`, `start_time`, and `end_time` filtering; downloads atomically via `.part` temp files into `data/raw/`; verifies byte size, MD5 checksum, and ZIP container integrity (`zipfile.ZipFile.testzip()`).
- **Resilience & Idempotency**: Handles timeouts, HTTP errors, and retries (`max_retries`, `backoff_seconds`); skips already-downloaded valid files (`status="skipped_existing"`); writes structured JSON download reports to `data/reports/download_<run_id>.json`.
- **No Auto-Downloads**: Never runs live downloads on module import, dashboard startup, or inside unit tests.

---

## 4. Batch Ingestion, Cross-Batch Deduplication & Parquet Storage

### Storage Layout

```text
data/
├── raw/                       # Original compressed GKG batch archives (<batch_id>.gkg.csv.zip)
├── processed/
│   ├── batches/               # Individual batch Parquets (gkg_<batch_id>.parquet)
│   └── *.parquet              # Standalone single-file Phase 1 Parquets
├── metadata/
│   └── batch_registry.json    # Atomic JSON batch status, counts, checksums, and provenance
├── rejected/                  # Per-run rejected & cross-batch duplicate CSVs
└── reports/                   # JSON/TXT ETL reports, download reports, and etl.log
```

### Batch Pipeline (`modules/etl.py`, `modules/storage.py`)

- **Atomic Registry & Parquet Writes**: `save_batch_registry()` and `save_batch_parquet()` write to temporary files and swap via `os.replace()`. Interrupted runs remain `"in_progress"` or `"failed"` and are never marked `"success"`.
- **Idempotency & Recovery**: `ingest_gkg_batch()` skips batches already marked `"success"`/`"partial_success"` (`status="skipped_existing"`) unless `force=True`, and retries `"failed"` batches when `retry_failed=True`.
- **Incremental Cross-Batch Deduplication**: `get_existing_gkg_ids()` scans only the `GKGRECORDID` column from already-processed batch Parquets via PyArrow without reloading historical raw archives. Cross-batch duplicates are excluded from the new batch Parquet, logged in `data/rejected/` with `"Cross-batch duplicate GKGRECORDID (first seen in batch <id>)"`, and raw files remain untouched.
- **Historical Combining**: `load_combined_batches()` combines selected batch Parquets (with optional `batch_start`/`batch_end`, `pub_start`/`pub_end`, column pruning, missing/corrupt Parquet skipping, and defensive `GKGRECORDID` deduplication preserving earliest batch provenance).

---

## 5. Longitudinal Analytics & Streamlit Integration

- **Analytics (`modules/analysis.py`)**:
  - `compute_dataset_overview()` adds `total_batches`, `earliest_batch_date`, `latest_batch_date`, `unique_batch_timestamps_count`, `earliest_publication_date`, `latest_publication_date`, and `total_unique_entities` (without reintroducing geographic, tone, keyword, or clustering sections).
  - `analyze_coverage_over_time()` provides **Publication-Time Analysis** (`daily`/`weekly`/`monthly`) alongside **Batch-Time Analysis** (`batch_timeline` with 15-minute gap detection, `batch_daily`, `missing_batch_gaps_count`), withholding misleading trend charts when `< 2` distinct timestamps exist.
  - Record drill-down tables (`filter_records_by_theme`, `filter_records_by_source`, `filter_records_by_entity`) include `batch_id` provenance when available.
- **Streamlit UI (`app.py`)**:
  - **Tab 1 (`Phase 1: Ingestion & ETL`)**: Preserved intact.
  - **Tab 2 (`Phase 2: Exploratory Analytics & NLP`)**: Supports `"Single Processed Parquet"` vs `"Combined Historical Batches"`, batch/publication date filters, and separated Publication-Time vs Batch-Time views across the five retained analytical sections.
  - **Tab 3 (`Phase 3: Multi-Batch Ingestion & History`)**: Displays batch registry status, discovers raw batches in `data/raw/` for manual ingestion/retry, inspects processing/download reports, and provides an opt-in manual GDELT manifest downloader.

---

## 6. Verification & Test Results

- **`python -m pytest -v`**: **52 passed, 0 failed** (1 third-party `anyio` warning) in `25.54s`:
  - All `40` Phase 1 tests passed.
  - All `7` Phase 2 tests in [test_analysis.py](file:///c:/Users/Shriyash%20Kothe/OneDrive/Desktop/Shriyash/InsightGraph/tests/test_analysis.py) passed (including real 1,031-record Parquet and Streamlit `AppTest`).
  - All `5` Phase 3 test suites in [test_phase3.py](file:///c:/Users/Shriyash%20Kothe/OneDrive/Desktop/Shriyash/InsightGraph/tests/test_phase3.py) passed using mocked HTTP responses and synthetic multi-batch fixtures (no live GDELT downloads were executed).

---

## 7. Current Limitations & Future Improvements

- **Real multi-batch data not yet downloaded**: Only the single 1,031-record batch (`gkg_sample_20261211_072452_1fe5a2.parquet`) is processed on disk; live multi-batch downloading remains to be run manually outside tests.
- **In-memory Pandas combination**: Very large historical archives spanning months of 15-minute batches would benefit from PyArrow partitioned dataset predicates or pre-aggregated summary Parquets.
- **Local `masterfilelist.txt` size**: Full `masterfilelist.txt` is >120 MB; streaming line parsing keeps memory bounded, though querying only recent batches is faster via `lastupdate.txt`.
