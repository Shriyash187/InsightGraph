   # InsightGraph — News Data Analytics Platform

   InsightGraph is an integrated news data analytics platform built around a straightforward local workflow:

   **Upload Data → Process Data → Explore Insights**

   Upload single or multiple GDELT GKG 2.1 batch archives (or CSV/JSON/JSONL news datasets), validate and transform records into deduplicated Apache Parquet storage, and explore historical trends, themes, publishers, and entities in an interactive Streamlit dashboard—all without external databases or automatic network downloads.

   ---

   ## Architecture

   ```text
   Uploaded Input (GDELT GKG 2.1 .zip/.gz/.tsv/.gkg  OR  Generic .csv/.json/.jsonl)
         │
         ▼
   [1. Extract]     modules/loader.py (+ modules/gkg.py)
                  - GKG 2.1 tab-separated 27-field & .zip/.gz decompression support
                  - Case-insensitive format detection, encoding fallback & large-field handling
                  - Malformed record capture & empty-file checks
         │
         ▼
   [2. Schema]      modules/schema.py
                  - Dedicated 27-field GKG 2.1 schema (preserves GKGRECORDID & all raw fields)
                  - Generic alias mapping & usable-text check for CSV/JSON/JSONL
         │
         ▼
   [3. Validate]    modules/validation.py + modules/gkg.py
                  - Valid vs. Unusual-but-valid (flagged, retained) vs. Invalid classification
                  - Duplicate detection (by GKGRECORDID for GKG; by text for generic datasets)
                  - Record-level rejection split & structured validation reports
         │
         ▼
   [4. Transform]   modules/cleaning.py + modules/transformation.py + modules/gkg.py
                  - GKG multi-value parsing (V2Themes, V2Locations, V2Persons, V2Organizations, etc.)
                  - Distinct GKG batch timestamp (UTC), GDELT V2.1DATE (naive), & ETL UTC timestamps
                  - V2Tone numeric parsing; SHA-256 article_id generation for generic datasets
         │
         ▼
   [5. Store &      modules/storage.py + modules/etl.py + modules/analysis.py
      Analyze]     - data/raw/                (preserved uploaded input files)
                  - data/processed/batches/  (per-batch Parquet with incremental GKGRECORDID dedup)
                  - data/processed/          (standalone generic/single-file Parquets)
                  - data/metadata/           (JSON batch_registry.json)
                  - data/rejected/           (rejected & duplicate CSV records)
                  - data/reports/            (JSON + TXT ETL reports and etl.log)
   ```

   ---

   ## Project Structure

   ```text
   InsightGraph/
   │
   ├── app.py                     # Unified single-page Streamlit app (Upload, Results, Analytics, History)
   ├── modules/
   │   ├── __init__.py
   │   ├── gkg.py                 # GDELT GKG 2.1 schema, timestamp extraction & multi-value parsers
   │   ├── loader.py              # GKG 2.1 (.zip/.gz/.tsv), CSV, JSON, and JSONL ingestion
   │   ├── schema.py              # GKG 2.1 & generic schema detection
   │   ├── validation.py          # Data quality checks, outlier flagging & validation reports
   │   ├── cleaning.py            # Text, date, category, source, URL, country cleaners
   │   ├── transformation.py      # Deduplication, dtype enforcement & GKG/generic transforms
   │   ├── storage.py             # Parquet storage, batch registry, combined queries & reports
   │   ├── etl.py                 # Single-file run_etl() & batch-aware ingest_gkg_batch/batches()
   │   ├── analysis.py            # Historical & single-dataset analytics and record filtering
   │   └── logging_config.py      # Structured logging configuration
   │
   ├── data/
   │   ├── raw/                   # Preserved original uploaded files
   │   ├── processed/
   │   │   ├── batches/           # Per-batch processed Parquet files (gkg_<batch_id>.parquet)
   │   │   └── *.parquet          # Standalone processed Parquet datasets
   │   ├── metadata/              # Lightweight JSON batch metadata (batch_registry.json)
   │   ├── rejected/              # Rejected, within-batch & cross-batch duplicate CSVs
   │   └── reports/               # ETL processing reports (.json, .txt) and etl.log
   │
   ├── tests/
   │   ├── test_analysis.py
   │   ├── test_cleaning.py
   │   ├── test_etl.py
   │   ├── test_gkg.py
   │   ├── test_loader.py
   │   ├── test_phase3.py
   │   ├── test_schema.py
   │   ├── test_transformation.py
   │   └── test_validation.py
   │
   ├── TIMESTAMP_COVERAGE_AUDIT.md # Real-data GKG 2.1 timestamp semantics & coverage findings
   ├── graph.html                  # Sample PyVis graph artifact
   ├── test_loader.py              # Legacy manual test script
   ├── pytest.ini
   ├── requirements.txt
   ├── .gitignore
   └── README.md
   ```

   ---

   ## Installation & Setup

   1. Navigate to the project directory:
      ```bash
      cd InsightGraph
      ```
   2. Create and activate a virtual environment:
      ```bash
      python -m venv .venv
      # Windows PowerShell:
      .venv\Scripts\Activate.ps1
      # macOS / Linux:
      source .venv/bin/activate
      ```
   3. Install dependencies:
      ```bash
      pip install -r requirements.txt
      ```

   ---

   ## Running the Application

   Start the Streamlit application:

   ```bash
   streamlit run app.py
   ```

   *(Optional: set `INSIGHTGRAPH_DATA_DIR` to use an isolated directory instead of `data/`.)*

   ### Application Workflow

   InsightGraph runs on a single, full-width continuous page organized into four sequential sections (no permanent sidebar and no tab switching):

   1. **Upload Datasets**
      - Upload one or more GDELT GKG 2.1 batch archives (`.zip`, `.gz`, `.tsv`, `.gkg`) or generic news files (`.csv`, `.json`, `.jsonl`).
      - Uses **Auto-detect** format detection by default, with an optional collapsed **Advanced Upload Options (Format Detection)** override (`Auto-detect`, `GDELT GKG 2.1`, or `Generic News`) and a fixed `20`-row UI preview (never limiting processed records).
      - Review selected filenames, detected format hints, sizes, raw preview, schema mapping, and validation metrics, then click **Process Uploaded Data**.
   2. **Processing Results**
      - Review ETL run status, processed/skipped/failed counts, unique records written, duplicates removed, and processing reports.
      - Download generated **Processed Parquet**, **ETL Report (.txt / .json)**, and **Rejected Records (.csv)** (when present) for both new runs and idempotently skipped batches (`skipped_existing`).
   3. **Analytics Dashboard**
      - Automatically updates after processing and reads processed Parquet files directly from `data/processed/` without re-running ETL.
      - Analyze **Combined Historical Dataset** (with optional Batch UTC and `V2.1DATE` filters) or a **Single Dataset** across five sections:
      - **Dataset Overview**: unique records, processed batches, publishers, themes, people, organizations, temporal range, and `V2.1DATE == GKGRECORDID[:14]` equality diagnostics.
      - **Temporal Analysis**: Batch-Time timeline (`15`-minute gap detection) and `V2.1DATE` breakdown; automatically avoids displaying duplicate clocks when `V2.1DATE` matches the GKG batch timestamp across all comparable records, and withholds multi-period charts when only one period exists.
      - **Theme Exploration**: deduplicated per-record theme counts, interactive theme selector with matching record inspection, and GKG theme taxonomy groups.
      - **Publisher Analysis**: publisher record counts, percentage contribution, theme breadth, and record inspection (without treating volume as publisher credibility).
      - **Entity Analysis**: deduplicated person and organization mentions, interactive entity inspection, and GDELT automated-extraction caveats.
   4. **Data History**
      - Inspect uploaded/processed batch status, record counts, duplicate counts, and archived ETL processing reports at the bottom of the page.

   ---

   ## Programmatic Usage

   ### Single-File & Multi-Batch ETL

   ```python
   from modules.etl import discover_raw_gkg_batches, ingest_gkg_batches, run_etl
   from modules.storage import load_combined_batches
   from modules.analysis import run_full_analysis

   # Single generic or GKG file
   single_result = run_etl("path/to/news_dataset.csv", output_directory="data")
   print(single_result.format_summary())

   # Multi-batch GKG ingestion with cross-batch deduplication
   raw_files = discover_raw_gkg_batches("data/raw")
   summary = ingest_gkg_batches(raw_files, output_directory="data")

   # Combined historical analytics
   combined_df, info = load_combined_batches("data")
   results = run_full_analysis(combined_df, top_n=15, freq="D")
   ```

   ---

   ## Supported Formats & Schemas

   | Format | Extensions | Notes |
   | --- | --- | --- |
   | **GDELT GKG 2.1** | `.gkg`, `.tsv`, `.gkg.csv`, `.gkg.csv.zip`, `.gkg.csv.gz`, `.txt` (GKG mode) | Tab-separated (`\t`) 27-field format per the official [GDELT GKG 2.1 Codebook](https://data.gdeltproject.org/documentation/GDELT-Global_Knowledge_Graph_Codebook-V2.1.pdf); supports headerless files, headered exports, `.zip`/`.gz`, and oversized `Extras` fields. |
   | **CSV** | `.csv` | Captures column-mismatch rows cleanly; falls back across UTF-8-SIG, UTF-8, CP1252, Latin-1. |
   | **JSON / JSONL** | `.json`, `.jsonl` | Supports arrays, objects, container keys (`articles`, `data`, `records`, `items`, `results`, `news`), and line-by-line JSONL fallback. |

   ### Timestamp Semantics

   InsightGraph keeps three timestamps strictly separate (see [TIMESTAMP_COVERAGE_AUDIT.md](TIMESTAMP_COVERAGE_AUDIT.md)):

   1. **GKG Batch Timestamp (`gkg_batch_timestamp_utc`)**: Extracted from the first 14 digits (`YYYYMMDDHHMMSS`) of `GKGRECORDID` in UTC (`15`-minute GDELT export cycle).
   2. **GDELT Document/Update Timestamp (`V2.1DATE` → `gkg_publication_date` & compatibility alias `gkg_date`, naive)**: Parsed from `V2.1DATE` (`YYYYMMDDHHMMSS` or `0` for special collections). In five audited live GDELT Web-feed batches (`2026-12-11 14:00`–`15:00 UTC`, `6,353` records), `V2.1DATE` matched `GKGRECORDID[:14]` on `100%` of records (`6,353 / 6,353`) even when URLs carried other dates (`24 / 1,038` dated URLs), so `V2.1DATE` must **not** be interpreted as original newsroom article publication time (other GDELT collections may behave differently).
   3. **ETL Processing Timestamp (`etl_processed_at_utc`)**: Recorded in UTC when InsightGraph processed the dataset.

   ### Storage & Deduplication

   - **Cross-batch deduplication**: `GKGRECORDID` is checked incrementally via PyArrow column projection against prior processed batch Parquets, keeping earliest-batch provenance and logging duplicates to `data/rejected/`.
   - **Atomic metadata**: `data/metadata/batch_registry.json` and Parquet outputs write via temporary files swapped with `os.replace()`.
   - **No modifications to raw fields**: All `27` original GKG 2.1 columns are preserved untouched alongside parsed/typed columns; statistical `V2Tone`/word-count outliers are flagged and retained rather than altered or dropped.

   ---

   ## Testing

   Run the full automated test suite:

   ```bash
   python -m pytest -v
   ```

   ---

   ## Known Limitations

   - **Original article publication time is not reliably established**: In standard live GKG 2.1 Web feeds, `V2.1DATE` reflects GDELT's 15-minute update timestamp rather than newsroom publish timestamps.
   - **No full article text in GKG 2.1**: Record inspection displays available GDELT fields without inventing titles or body content.
   - **Audited live batch sample scope**: Real-data batch verification covered five consecutive Web-feed batches (`6,353` records spanning `1` hour on `2026-12-11`); multi-day historical behavior relies on uploaded multi-day batches and synthetic test fixtures.
   - **Single-writer registry updates**: `batch_registry.json` uses atomic file replacement without cross-process locking; avoid running concurrent ingestion writers against the same data directory.
   - **Excluded exploratory views**: Geographic coverage, V2Tone charts, keyword extraction, and TF-IDF/KMeans clustering are intentionally omitted from the UI while all raw GKG columns remain preserved in Parquet.
   - Legacy `test_loader.py` in the repository root references missing `data/gdelt_sample.csv`, `data/huffpost.json`, and `modules/visualize.py`.
