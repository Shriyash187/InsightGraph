# InsightGraph — Phase 1 Implementation Report

## 1. Executive Summary

Phase 1 establishes the **Data Engineering Foundation** for InsightGraph: a modular, Streamlit-independent ingestion, schema detection, validation, cleaning, transformation, ETL orchestration, Parquet persistence, logging, and automated testing stack.

---

## 2. What Was Implemented

1. **Data Ingestion (`modules/loader.py`)**:
   - Unified `load_dataset()` supporting `.csv`, `.json`, and `.jsonl` (case-insensitive extensions) from file paths or in-memory streams (`BytesIO` / Streamlit `UploadedFile`).
   - Encoding fallback across `utf-8-sig`, `utf-8`, `cp1252`, and `latin-1`.
   - Automatic JSON Lines detection when a `.json` file contains JSONL records (such as HuffPost JSONL datasets).
   - Graceful malformed-record tracking for both CSV (via `csv.reader` column-count checks) and JSON/JSONL, without crashing on partial bad rows.
   - Removal of the previous 50-row arbitrary limit and preservation of raw inputs without mutation.
2. **Schema Detection & Mapping (`modules/schema.py`)**:
   - `detect_schema()` maps heterogeneous incoming column names to the 8-field canonical schema (`article_id`, `title`, `content`, `published_at`, `category`, `source`, `url`, `country`).
   - Exact normalized alias lookup (`normalize_column_name`) prevents false-positive substring matches on unrelated columns (e.g., `valid`, `video_id`, `published_flag`).
   - Reports ambiguous mappings, preserves extra unmapped metadata columns, allows custom mapping extensions, and enforces that at least one usable text column (`title` or `content`) exists.
3. **Data Validation (`modules/validation.py`)**:
   - `validate_dataset()` checks empty datasets, missing required text columns, missing/whitespace-only title and content, missing/invalid dates, invalid URLs, unexpected non-scalar data types (`dict`/`list`), and duplicate records.
   - Preserves records missing optional fields (`published_at`, `category`, `source`, `url`, `country`, or one of title/content when the other is present) with warnings rather than discarding them.
   - Separates invalid and duplicate rows into `rejected_df` with `rejection_reason` and generates a readable `Dataset Validation Report`.
4. **Data Cleaning & Transformation (`modules/cleaning.py`, `modules/transformation.py`)**:
   - HTML entity unescaping, simple HTML tag stripping, NFKC Unicode normalization, control-character removal, and whitespace collapse.
   - Date standardization to `datetime64[ns, UTC]` supporting ISO-8601, standard date strings, and numeric GDELT `YYYYMMDD` / `YYYYMMDDHHMMSS` formats.
   - Category, source, URL, and country normalization plus explicit missing-value handling (`Uncategorized`, `Unknown`).
   - Deterministic `article_id` generation (`art_<16-hex-sha256>`) via `generate_deterministic_article_id()` and detailed transformation statistics without mutating input DataFrames.
5. **Local Storage, Logging & ETL Orchestration (`modules/storage.py`, `modules/logging_config.py`, `modules/etl.py`)**:
   - `run_etl(input_file, output_directory)` connects Extract → Schema → Validate → Transform → Load independently of Streamlit.
   - Writes collision-free, run-ID-stamped artifacts under `data/raw/`, `data/processed/` (PyArrow Parquet), `data/rejected/` (CSV), and `data/reports/` (JSON, TXT, and `etl.log`).
6. **Streamlit Integration (`app.py`)**:
   - Refactored to delegate ingestion, schema detection, validation, and ETL execution to `modules/`.
   - Supports `Auto-detect`, `GDELT GKG 2.1 (Tab-Separated)`, and `Generic News (CSV / JSON / JSONL)` modes, `.zip`/`.gz` GKG archives, outlier counts, rejected-record inspection, and Parquet/report/rejected downloads.
7. **GDELT GKG 2.1 Integration (`modules/gkg.py`)**:
   - Dedicated 27-column codebook schema (`GKGRECORDID` through `Extras`), headerless and headered TSV parsing (`quoting=csv.QUOTE_NONE`), nested multi-value field parsers (`parsed_*`), `V2.1DATE` -> `gkg_date_utc` distinct from `etl_processed_at_utc`, `V2Tone` numeric validation, Tukey IQR & domain outlier flagging without data alteration, and `GKGRECORDID`-based deduplication.

---

## 3. What Existing Code Was Reused / Preserved

- **`app.py`**: Preserved as the Streamlit entry point and updated in place; the existing NLP/Graph rendering logic (`apply_ner`, `apply_keywords`, `build_interactive_graph` + `graph.html` embedding) was preserved inside `_render_phase2_nlp_tab()` behind a safe `try ... except ImportError` guard so Phase 2 modules can be plugged back in without breaking Phase 1.
- **`test_loader.py` & `graph.html`**: Preserved untouched in the repository root.
- **`README.md`**: Updated incrementally to document Phase 1 architecture, setup, schema, storage, and testing alongside existing project context.

---

## 4. Files Added or Modified

### Created
- `AUDIT_REPORT.md`
- `PHASE1_REPORT.md`
- `requirements.txt`
- `.gitignore`
- `pytest.ini`
- `modules/__init__.py`
- `modules/gkg.py`
- `modules/logging_config.py`
- `modules/loader.py`
- `modules/schema.py`
- `modules/cleaning.py`
- `modules/validation.py`
- `modules/transformation.py`
- `modules/storage.py`
- `modules/etl.py`
- `data/raw/.gitkeep`, `data/processed/.gitkeep`, `data/rejected/.gitkeep`, `data/reports/.gitkeep`
- `tests/test_gkg.py`
- `tests/test_loader.py`
- `tests/test_schema.py`
- `tests/test_validation.py`
- `tests/test_cleaning.py`
- `tests/test_transformation.py`
- `tests/test_etl.py`

### Modified
- `app.py`
- `README.md`

---

## 5. Architecture Decisions

- **Pure-Python `csv.reader` over `pd.read_csv(..., index_col=False)`**: During testing, Pandas `read_csv` with `index_col=False` silently truncated extra columns on malformed CSV rows instead of triggering `on_bad_lines`, and without `index_col=False` shifted fields into a MultiIndex. Using `csv.reader` guarantees exact line-number tracking and clean malformed-row capture.
- **Exact Normalized Alias Lookup for Schema Mapping**: Prevents false positives on similar column names while remaining extensible via `custom_mappings`.
- **Run-ID Timestamped Artifacts**: Using `<stem>_<YYYYMMDD_HHMMSS>_<uid>` prevents repeated runs or similarly named datasets from overwriting prior outputs.
- **UI-Independent ETL Core**: All business logic lives in `modules/`, enabling CLI/batch/API use as well as automated `pytest` verification without Streamlit.

---

## 6. Testing Performed & Actual Results

1. **Automated Unit & Integration Suite (`python -m pytest -v`)**:
   - Executed after final code edits.
   - **Result**: **36 passed, 0 failed** in 2.67s (`tests/test_cleaning.py`, `tests/test_etl.py`, `tests/test_gkg.py`, `tests/test_loader.py`, `tests/test_schema.py`, `tests/test_transformation.py`, `tests/test_validation.py`).
2. **Streamlit Application Smoke Test (`streamlit.testing.v1.AppTest`)**:
   - Executed `AppTest.from_file('app.py').run(timeout=15)` after final edits to `app.py`.
   - **Result**: **Passed** with 0 exceptions (`AppTest passed: ['InsightGraph — News Data Analytics Platform'] selectboxes: ['Dataset Format Mode']`).
3. **Not Executed**:
   - Legacy `test_loader.py` in the repository root was **not** executed because `data/gdelt_sample.csv`, `data/huffpost.json`, `modules/visualize.py`, and `modules/analysis.py` do not exist in the repository (documented in `AUDIT_REPORT.md`).
   - Live real-world GDELT GKG 2.1 / HuffPost file integration tests were **not** executed because no real sample datasets are present in the repository; all GKG 2.1 tests use representative synthetic fixtures modeled from the official GKG 2.1 codebook. Real-world GKG file compatibility has therefore not yet been verified against an actual GDELT download.

---

## 7. Remaining Issues / Next Steps for Phase 2

1. Implement Phase 2 NLP & Graph modules (`modules/ner.py`, `modules/keyword.py`, `modules/graph.py`) reading directly from `data/processed/*.parquet`.
2. Implement Phase 2 analytics & visualization modules (`modules/analysis.py`, `modules/visualize.py`) if retaining compatibility with legacy `test_loader.py` or building the Phase 2 analytics dashboard.
3. Add real sample datasets (or a download script) if integration testing against full HuffPost / GDELT dumps is desired.
