# InsightGraph — News Data Analytics Platform

InsightGraph is a modular news intelligence and analytics platform designed to ingest heterogeneous news datasets, validate and standardize article records into a unified Parquet-backed schema, and power downstream NLP and entity–relationship graph analytics.

> **Current Milestones: Phase 1 (ETL Foundation), Phase 2 (Focused Exploratory Analytics) & Phase 3 (Multi-Batch Ingestion & Longitudinal History)**
> Phase 1 establishes UI-independent data ingestion, schema mapping, validation, cleaning, transformation, ETL orchestration, Parquet storage, and testing. Phase 2 provides focused exploratory analytics and record inspection across five analytical sections. Phase 3 adds official manifest-based GDELT downloading, batch/publication/ETL timestamp separation, incremental cross-batch `GKGRECORDID` deduplication, atomic JSON batch metadata, and longitudinal multi-batch analytics over Parquet.

---

## Phase 1 Architecture

```text
Input File (GDELT GKG 2.1 .tsv/.gkg/.csv/.zip/.gz  OR  Generic .csv/.json/.jsonl)
        │
        ▼
[1. Extract]     modules/loader.py (+ modules/gkg.py)
                 - GKG 2.1 tab-separated 27-field & .zip/.gz decompression support
                 - Case-insensitive format detection & encoding fallback
                 - Malformed record capture, empty-file checks, no 50-row limit
        │
        ▼
[2. Schema]      modules/schema.py
                 - Dedicated 27-field GKG 2.1 schema (preserves GKGRECORDID & all source fields)
                 - Generic alias mapping & usable-text check for CSV/JSON/JSONL
        │
        ▼
[3. Validate]    modules/validation.py + modules/gkg.py
                 - Valid vs. Unusual-but-valid (flagged, retained) vs. Invalid classification
                 - Duplicate detection (by GKGRECORDID for GKG; by text for generic)
                 - Record-level rejection split & readable Dataset Validation Report
        │
        ▼
[4. Transform]   modules/cleaning.py + modules/transformation.py + modules/gkg.py
                 - GKG multi-value parsing (V2Themes, V2Locations, V2Persons, V2Organizations, etc.)
                 - UTC source timestamps (gkg_date_utc) distinct from etl_processed_at_utc
                 - V2Tone numeric parsing; SHA-256 article_id only for generic datasets
        │
        ▼
[5. Load]        modules/storage.py + modules/etl.py + modules/logging_config.py
                 - data/raw/        (original file backup, including compressed GKG)
                 - data/processed/  (PyArrow Parquet output)
                 - data/rejected/   (rejected & duplicate CSV records)
                 - data/reports/    (JSON + TXT ETL reports and etl.log)
```

---

## Project Structure

```text
InsightGraph/
│
├── app.py                     # Streamlit Phase 1 ETL, Phase 2 Analytics & Phase 3 Batch UI
├── modules/
│   ├── __init__.py
│   ├── gkg.py                 # GDELT GKG 2.1 schema, batch/pub timestamps & parsers
│   ├── gkg_downloader.py      # Official GDELT manifest parser & MD5-verified downloader
│   ├── loader.py              # GKG 2.1 (.zip/.gz/.tsv), CSV, JSON, and JSONL ingestion
│   ├── schema.py              # Dedicated GKG 2.1 & generic schema detection
│   ├── validation.py          # Data quality checks, outlier flagging & validation reports
│   ├── cleaning.py            # Text, date, category, source, URL, country cleaners
│   ├── transformation.py      # Deduplication, dtype enforcement, GKG/generic transforms
│   ├── storage.py             # Raw, batch/combined Parquet, registry, rejected & reports
│   ├── etl.py                 # Single-file run_etl() & batch-aware ingest_gkg_batches()
│   ├── analysis.py            # Phase 2/3 longitudinal analytics & record-lookup module
│   └── logging_config.py      # Structured logging configuration
│
├── data/
│   ├── raw/                   # Preserved original input files & downloaded GKG .zip batches
│   ├── processed/
│   │   ├── batches/           # Per-batch processed Parquet files (gkg_<batch_id>.parquet)
│   │   └── *.parquet          # Standalone processed Parquet datasets
│   ├── metadata/              # Lightweight JSON batch registry (batch_registry.json)
│   ├── rejected/              # Rejected, within-batch & cross-batch duplicate CSVs
│   └── reports/               # ETL/download reports (.json, .txt) and etl.log
│
├── tests/
│   ├── test_phase3.py
│   ├── test_analysis.py
│   ├── test_gkg.py
│   ├── test_loader.py
│   ├── test_schema.py
│   ├── test_validation.py
│   ├── test_cleaning.py
│   ├── test_transformation.py
│   └── test_etl.py
│
├── AUDIT_REPORT.md            # Pre-Phase 1 project audit
├── PHASE1_REPORT.md           # Phase 1 implementation & verification report
├── PHASE2_REPORT.md           # Phase 2 exploratory analytics report
├── PHASE3_REPORT.md           # Phase 3 multi-batch & longitudinal analytics report
├── graph.html                 # Preserved sample PyVis graph artifact
├── test_loader.py             # Legacy manual test script (preserved)
├── pytest.ini
├── requirements.txt
├── .gitignore
└── README.md
```

---

## Installation & Dependency Setup

1. Clone or navigate to the project directory:
   ```bash
   cd InsightGraph
   ```
2. (Recommended) Create and activate a virtual environment:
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

### Streamlit Data Ingestion & ETL Interface

```bash
streamlit run app.py
```

In the UI, you can:
- Choose `Dataset Format Mode` (`Auto-detect`, `GDELT GKG 2.1 (Tab-Separated)`, or `Generic News (CSV / JSON / JSONL)`).
- Upload a GDELT GKG 2.1 file (`.tsv`, `.gkg`, `.csv`, `.txt`, `.zip`, `.gz`) or a generic `.csv`, `.json`, or `.jsonl` dataset.
- View the detected format, encoding, compression details, and raw record count.
- Preview the raw dataset and inspect the detected schema mapping.
- View the Dataset Validation Report, outlier flags, and rejected/duplicate rows.
- Execute the ETL pipeline (`Run ETL Pipeline`) and download the resulting `.parquet` dataset, `.txt` processing report, or rejected CSV.

### Programmatic ETL Execution (Independent of Streamlit)

```python
from modules.etl import run_etl

# GDELT GKG 2.1 (auto-detected or explicit)
gkg_result = run_etl("path/to/20260408120000.gkg.csv.zip", output_directory="data", dataset_format="gkg_2_1")
print(gkg_result.format_summary())

# Generic CSV / JSON / JSONL
result = run_etl("path/to/news_dataset.csv", output_directory="data")
print(result.format_summary())
```

---

## Supported File Formats

| Format | Extensions | Notes |
| --- | --- | --- |
| **GDELT GKG 2.1** | `.gkg`, `.tsv`, `.gkg.csv`, `.gkg.csv.zip`, `.gkg.csv.gz`, `.txt` (with GKG mode) | Tab-separated (`\t`) 27-field format per the official GKG 2.1 Codebook; supports headerless raw files, headered exports, and `.zip`/`.gz` compression. |
| CSV | `.csv` (case-insensitive) | Captures column-mismatch rows without crashing; tries UTF-8-SIG, UTF-8, CP1252, Latin-1. |
| Standard JSON | `.json` (case-insensitive) | Supports JSON arrays of objects, single objects, or container keys (`articles`, `data`, `records`, `items`, `results`, `news`). Automatically falls back to JSONL if `.json` contains JSON Lines. |
| JSON Lines | `.jsonl` (case-insensitive) | Line-by-line parsing; skips malformed lines while logging line numbers and raw snippets. |

---

## GDELT GKG 2.1 Input & Schema Details

InsightGraph follows the official [GDELT Global Knowledge Graph Codebook V2.1](https://data.gdeltproject.org/documentation/GDELT-Global_Knowledge_Graph_Codebook-V2.1.pdf) 27-field tab-delimited specification:

1. `GKGRECORDID` (primary document identifier, `YYYYMMDDHHMMSS-X` / `-TX`)
2. `V2.1DATE` (`YYYYMMDDHHMMSS` or `0` for special collections, preserved raw and parsed into timezone-naive `gkg_publication_date` / `gkg_date`, distinct from UTC `gkg_batch_timestamp_utc` extracted from `GKGRECORDID` and UTC `etl_processed_at_utc`)
3. `SourceCollectionIdentifier` (`1`–`6+`, parsed to `source_collection_id_int` + `source_collection_label`)
4. `SourceCommonName`
5. `DocumentIdentifier` (checked as HTTP/HTTPS URL when `SourceCollectionIdentifier == 1` or HTTP-prefixed)
6. `Counts` / 7. `V2Counts` (`;`-delimited, `#`-separated subfields)
8. `Themes` / 9. `V2Themes` (`;`-delimited; `V2Themes` carries `Theme,Offset`)
10. `Locations` / 11. `V2Locations` (`;`-delimited, `#`-separated geographic components + lat/lon bounds check)
12. `Persons` / 13. `V2Persons` (`;`-delimited; `V2Persons` carries `Name,Offset`)
14. `Organizations` / 15. `V2Organizations` (`;`-delimited; `V2Organizations` carries `Organization,Offset`)
16. `V2Tone` (7 comma-separated numeric values parsed into `v2tone_tone`, `v2tone_positive`, `v2tone_negative`, `v2tone_polarity`, `v2tone_activity_density`, `v2tone_self_group_density`, `v2tone_word_count`)
17. `Dates` (`;`-delimited date components)
18. `GCAM` (`,`-delimited `key:value` metrics)
19. `SharingImage` / 20. `RelatedImages` / 21. `SocialImageEmbeds` / 22. `SocialVideoEmbeds`
23. `Quotations` (`#`-delimited blocks, `|`-separated `Offset|Length|Verb|Quote`)
24. `AllNames` (`;`-delimited `Name,Offset`)
25. `Amounts` (`;`-delimited `Amount,Object,Offset`)
26. `TranslationInfo` (key-value tags such as `srclc:fra`)
27. `Extras` (XML metadata extensions)

Key GKG 2.1 rules:
- All 27 original raw fields are preserved untouched alongside JSON-serialized `parsed_*` columns and typed numeric/datetime columns.
- `GKGRECORDID` is preserved as-is and used for duplicate detection (distinct records sharing `SourceCommonName` or `Themes` are never merged).
- Unusual numeric values (e.g., `|V2Tone| > 20` within `[-100, 100]` as a configurable warning threshold, or `v2tone_word_count > Q3 + 3*IQR` when `n >= 10`) are flagged in `outlier_flags` and retained without modification.

---

## Standardized Generic Article Schema

Every processed dataset is mapped to the following canonical schema (preserving any extra input columns as metadata):

| Field | Role | Example Incoming Aliases |
| --- | --- | --- |
| `article_id` | Optional (deterministically generated if absent) | `article_id`, `id`, `news_id`, `GlobalEventID` |
| `title` | Core text (at least `title` or `content` required) | `title`, `headline`, `article_title`, `news_title` |
| `content` | Core text (at least `title` or `content` required) | `content`, `description`, `short_description`, `text`, `article`, `body` |
| `published_at` | Optional (standardized to UTC timestamp) | `published_at`, `date`, `timestamp`, `publish_date`, `SQLDATE` |
| `category` | Optional (Title Case; defaults to `Uncategorized`) | `category`, `section`, `topic`, `themes` |
| `source` | Optional (normalized name/domain; defaults to `Unknown`) | `source`, `publisher`, `news_source`, `SourceCommonName` |
| `url` | Optional (validated HTTP/HTTPS) | `url`, `link`, `article_url`, `SOURCEURL` |
| `country` | Optional (ISO code/Title Case; defaults to `Unknown`) | `country`, `location`, `country_name`, `ActionGeo_CountryCode` |

---

## Data Storage Structure

All ETL runs write collision-free, timestamped artifacts (`<dataset_stem>_<YYYYMMDD_HHMMSS>_<uid>`) under `data/`:

- `data/raw/` — Preserved copy of the original input file.
- `data/processed/` — Standardized, cleaned, deduplicated Parquet file (`*.parquet`).
- `data/rejected/` — Rejected and duplicate records with `rejection_reason` (`*_rejected.csv`).
- `data/reports/` — Structured JSON summary (`*_report.json`), human-readable text report (`*_report.txt`), and execution log (`etl.log`).

---

## Testing

Run the automated `pytest` test suite from the `InsightGraph` directory:

```bash
python -m pytest -v
```

Test coverage includes GDELT GKG 2.1 codebook-based fixtures (tab-separated headerless/headered loading, `.zip`/`.gz` decompression, 27-field mapping, multi-value field parsing, UTC date & `V2Tone` numeric validation, outlier retention, and `GKGRECORDID` deduplication), as well as generic CSV/JSON/JSONL loading, encoding fallback, malformed records, empty datasets, schema mapping, validation reporting, text/date cleaning, deterministic `article_id` generation, Parquet round-trip persistence, and failed ETL scenarios.

---

## Phase 2 Exploratory Data Analytics

`modules/analysis.py` reads processed Parquet files from `data/processed/` directly and powers the **Phase 2: Exploratory Analytics & NLP** tab in `app.py`:

```python
from modules.analysis import (
    filter_records_by_theme,
    load_processed_parquet,
    run_full_analysis,
)

df = load_processed_parquet("data/processed/gkg_sample_20261211_072452_1fe5a2.parquet")
results = run_full_analysis(df, top_n=15, freq="D")
matches = filter_records_by_theme(df, results["themes"]["all_themes"][0])
```

Implemented capabilities:
- **Dataset Overview** (`compute_dataset_overview`): record count, unique publishers, unique themes, unique people, unique organizations, and date/time coverage (without tone or geographic metrics).
- **Temporal Analysis** (`analyze_time_trends`, `analyze_coverage_over_time`): detects single-batch vs. multi-timestamp datasets; displays exact batch timestamp and count for single 15-minute GKG batches rather than misleading daily/weekly/monthly trend charts, while remaining ready for multi-batch Parquet data.
- **Theme Exploration** (`analyze_themes`, `analyze_topics`, `filter_records_by_theme`): deduplicated per-record theme counts (noting non-mutually-exclusive multi-theme records), interactive theme selection with matching record inspection, and GKG theme taxonomy grouping (without unverified clustering).
- **Publisher Analysis** (`analyze_sources`, `filter_records_by_source`): publisher record counts, percentage share, unique theme breadth, and matching record inspection (without equating volume with credibility).
- **Entity Analysis** (`analyze_entities`, `filter_records_by_entity`): deduplicated person and organization mentions with case/whitespace normalization, matching record inspection, and explicit automated-extraction caveats.

---

## Phase 3 Multi-Batch Downloading, Ingestion & Longitudinal Analytics

### Manual GDELT GKG 2.1 Downloader

`modules/gkg_downloader.py` parses official GDELT v2 manifests (`lastupdate.txt` or `masterfilelist.txt`) for exact `.gkg.csv.zip` URLs, verifies byte size, MD5 checksum, and ZIP integrity, and skips valid existing files:

```bash
# Download the latest 15-minute batch from lastupdate.txt
python -m modules.gkg_downloader --manifest https://data.gdeltproject.org/gdeltv2/lastupdate.txt --output-dir data --recent 1

# Download the 4 most recent batches from masterfilelist.txt
python -m modules.gkg_downloader --manifest https://data.gdeltproject.org/gdeltv2/masterfilelist.txt --output-dir data --recent 4
```

### Batch Ingestion & Combined Historical Loading

```python
from modules.etl import discover_raw_gkg_batches, ingest_gkg_batches
from modules.storage import load_combined_batches
from modules.analysis import run_full_analysis

raw_files = discover_raw_gkg_batches("data/raw")
summary = ingest_gkg_batches(raw_files, output_directory="data")
combined_df, info = load_combined_batches("data")
results = run_full_analysis(combined_df, top_n=15, freq="D")
```

- **Timestamp separation**: `gkg_batch_timestamp_utc` (from `GKGRECORDID` first 14 digits, UTC), `gkg_publication_date` / `gkg_date` (from `V2.1DATE`, naive), and `etl_processed_at_utc` (ETL processing UTC).
- **Incremental cross-batch deduplication**: `GKGRECORDID` is checked via PyArrow column projection against prior batches in `data/metadata/batch_registry.json`, preserving earliest batch provenance and logging cross-batch duplicates to `data/rejected/`.
- **Longitudinal dashboard**: Tab 2 supports both `"Single Processed Parquet"` and `"Combined Historical Batches"` with separate **Publication-Time Analysis** and **Batch-Time Analysis**; Tab 3 (`Phase 3: Multi-Batch Ingestion & History`) manages batch processing, reports, and opt-in downloads.

---

## Known Limitations & Deferred Work

- **Live multi-batch data not bundled**: Automated tests use mocked HTTP responses and synthetic multi-batch fixtures; real-world multi-batch ingestion requires running the manual downloader commands above.
- **No full article text in GKG 2.1**: GKG 2.1 does not redistribute article titles or body text in all records; record inspection displays available fields without inventing titles or content.
- **Deliberately excluded from Phase 2/3 UI**: Geographic analysis, V2Tone analysis, keyword extraction, and TF-IDF/KMeans clustering remain removed from the dashboard (while all original GKG columns remain preserved in Parquet).
- Legacy `test_loader.py` references missing `data/gdelt_sample.csv`, `data/huffpost.json`, and `modules/visualize.py`.
